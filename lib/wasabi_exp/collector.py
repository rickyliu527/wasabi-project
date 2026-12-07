"""Direct cgroup-v2 collector (spec §2.5), runs on the (single) node.

resources.csv — one row per (sample, pod, container) plus one row with
container="POD" for the pod-level cgroup (includes pause + all containers).
Analysis sums EITHER container rows OR POD rows, never both (spec §3).

Columns (spec §12 + extras):
 timestamp,pod_uid,pod,service,container,ready,replicas,requested_cpu_cores,requested_memory_mib,
 limit_cpu_cores,limit_memory_mib,cpu_usage_cores,cpu_usage_usec_total,memory_current_mib,
 memory_working_set_mib,rss_mib,memory_peak_mib,cpu_throttled_seconds,nr_throttled,oom_count,oom_kill_count
autoscaler.csv — timestamp,service,revision,desired_scale,actual_scale (from PodAutoscaler status)
host.csv — timestamp,mem_total_mib,mem_available_mib,load1,client_cpu_pct
"""
from __future__ import annotations

import csv
import json
import os
import subprocess
import threading
import time
from pathlib import Path

from .common import ROOT, load_yaml

ENV = load_yaml(ROOT / "deployment" / "env.yaml")
CG = Path(ENV["cgroup_root"])
NS, CTX = ENV["namespace"], ENV["kube_context"]

RES_COLS = ["timestamp", "pod_uid", "pod", "service", "container", "ready", "replicas", "requested_cpu_cores",
            "requested_memory_mib", "limit_cpu_cores", "limit_memory_mib", "cpu_usage_cores", "cpu_usage_usec_total",
            "memory_current_mib", "memory_working_set_mib", "rss_mib", "memory_peak_mib", "cpu_throttled_seconds",
            "nr_throttled", "oom_count", "oom_kill_count"]


def parse_cpu(q: str | None) -> float | str:
    if not q:
        return "NA"
    q = str(q)
    return float(q[:-1]) / 1000.0 if q.endswith("m") else float(q)


def parse_mem_mib(q: str | None) -> float | str:
    if not q:
        return "NA"
    q = str(q)
    units = {"Ki": 1 / 1024, "Mi": 1, "Gi": 1024, "Ti": 1024 * 1024, "K": 1000 / 1048576, "M": 1e6 / 1048576,
             "G": 1e9 / 1048576}
    for u, f in units.items():
        if q.endswith(u):
            return float(q[: -len(u)]) * f
    return float(q) / 1048576


def _read_kv(p: Path) -> dict[str, int]:
    out = {}
    try:
        for line in p.read_text().splitlines():
            k, _, v = line.partition(" ")
            out[k] = int(v)
    except (OSError, ValueError):
        pass
    return out


def _read_int(p: Path) -> int | None:
    try:
        v = p.read_text().strip()
        return None if v == "max" else int(v)
    except (OSError, ValueError):
        return None


def pod_cgroup_dir(uid: str, qos: str) -> Path:
    u = uid.replace("-", "_")
    base = CG / ENV["kubepods_slice"]
    if qos == "Guaranteed":
        return base / f"kubepods-pod{u}.slice"
    q = qos.lower()
    return base / f"kubepods-{q}.slice" / f"kubepods-{q}-pod{u}.slice"


class Collector(threading.Thread):
    def __init__(self, out_dir: Path, interval_s: float = 1.0, selector: str = "wasabi-exp/managed=true"):
        super().__init__(daemon=True)
        self.out_dir, self.interval, self.selector = out_dir, interval_s, selector
        self._halt = threading.Event()
        self._pods: list[dict] = []
        self._kpa: list[dict] = []
        self._lock = threading.Lock()
        self._prev: dict[str, tuple[float, int]] = {}
        self.samples = 0

    # pod list refresher (kubectl is slow; separate thread)
    def _refresh(self) -> None:
        while not self._halt.is_set():
            try:
                pods = json.loads(subprocess.run(
                    ["kubectl", "--context", CTX, "-n", NS, "get", "pods", "-l", self.selector, "-o", "json"],
                    capture_output=True, text=True, timeout=20).stdout)["items"]
                kpa = json.loads(subprocess.run(
                    ["kubectl", "--context", CTX, "-n", NS, "get", "podautoscalers.autoscaling.internal.knative.dev",
                     "-o", "json"], capture_output=True, text=True, timeout=20).stdout)["items"]
                with self._lock:
                    self._pods, self._kpa = pods, kpa
            except Exception:
                pass
            self._halt.wait(self.interval)

    def run(self) -> None:
        self.out_dir.mkdir(parents=True, exist_ok=True)
        threading.Thread(target=self._refresh, daemon=True).start()
        fr = open(self.out_dir / "resources.csv", "w", newline="")
        fa = open(self.out_dir / "autoscaler.csv", "w", newline="")
        fh = open(self.out_dir / "host.csv", "w", newline="")
        wr = csv.DictWriter(fr, fieldnames=RES_COLS)
        wr.writeheader()
        wa = csv.writer(fa)
        wa.writerow(["timestamp", "service", "revision", "desired_scale", "actual_scale"])
        wh = csv.writer(fh)
        wh.writerow(["timestamp", "mem_total_mib", "mem_available_mib", "load1"])
        next_t = time.time()
        try:
            while not self._halt.is_set():
                ts = time.time()
                with self._lock:
                    pods, kpa = list(self._pods), list(self._kpa)
                self._sample(ts, pods, wr)
                for k in kpa:
                    st = k.get("status", {})
                    wa.writerow([f"{ts:.3f}", k["metadata"].get("labels", {}).get("serving.knative.dev/service", "NA"),
                                 k["metadata"]["name"], st.get("desiredScale", "NA"), st.get("actualScale", "NA")])
                mi = _meminfo()
                wh.writerow([f"{ts:.3f}", mi.get("MemTotal", "NA"), mi.get("MemAvailable", "NA"), os.getloadavg()[0]])
                fr.flush(); fa.flush(); fh.flush()
                self.samples += 1
                next_t += self.interval
                self._halt.wait(max(0.0, next_t - time.time()))
        finally:
            fr.close(); fa.close(); fh.close()

    def _sample(self, ts: float, pods: list[dict], wr: csv.DictWriter) -> None:
        ready_count: dict[str, int] = {}
        for p in pods:
            svc = p["metadata"].get("labels", {}).get("serving.knative.dev/service", "NA")
            conds = {c["type"]: c["status"] for c in p.get("status", {}).get("conditions", [])}
            if conds.get("Ready") == "True" and not p["metadata"].get("deletionTimestamp"):
                ready_count[svc] = ready_count.get(svc, 0) + 1
        for p in pods:
            md, st, sp = p["metadata"], p.get("status", {}), p["spec"]
            uid, qos = md["uid"], st.get("qosClass", "Burstable")
            svc = md.get("labels", {}).get("serving.knative.dev/service", "NA")
            conds = {c["type"]: c["status"] for c in st.get("conditions", [])}
            pdir = pod_cgroup_dir(uid, qos)
            if not pdir.exists():
                continue
            cids = {c["name"]: c.get("containerID", "").split("://")[-1] for c in st.get("containerStatuses", [])}
            pod_req_cpu = pod_req_mem = pod_lim_cpu = pod_lim_mem = 0.0
            entries = []
            for c in sp["containers"]:
                r = c.get("resources", {})
                rc, rm = parse_cpu(r.get("requests", {}).get("cpu")), parse_mem_mib(r.get("requests", {}).get("memory"))
                lc, lm = parse_cpu(r.get("limits", {}).get("cpu")), parse_mem_mib(r.get("limits", {}).get("memory"))
                pod_req_cpu += rc if rc != "NA" else 0
                pod_req_mem += rm if rm != "NA" else 0
                pod_lim_cpu += lc if lc != "NA" else 0
                pod_lim_mem += lm if lm != "NA" else 0
                cid = cids.get(c["name"])
                if cid:
                    entries.append((c["name"], pdir / f"cri-containerd-{cid}.scope", rc, rm, lc, lm))
            entries.append(("POD", pdir, pod_req_cpu, pod_req_mem, pod_lim_cpu, pod_lim_mem))
            for name, d, rc, rm, lc, lm in entries:
                wr.writerow(self._row(ts, uid, md["name"], svc, name, d, conds.get("Ready") == "True",
                                      ready_count.get(svc, 0), rc, rm, lc, lm))

    def _row(self, ts, uid, pod, svc, cname, d: Path, ready, replicas, rc, rm, lc, lm) -> dict:
        cpu = _read_kv(d / "cpu.stat")
        mem = _read_kv(d / "memory.stat")
        ev = _read_kv(d / "memory.events")
        cur = _read_int(d / "memory.current")
        peak = _read_int(d / "memory.peak")
        key = f"{uid}/{cname}"
        usage = cpu.get("usage_usec")
        cores = "NA"
        if usage is not None and key in self._prev:
            pt, pu = self._prev[key]
            if ts > pt:
                cores = round((usage - pu) / 1e6 / (ts - pt), 4)
        if usage is not None:
            self._prev[key] = (ts, usage)
        mib = lambda b: round(b / 1048576, 3) if b is not None else "NA"
        ws = cur - mem.get("inactive_file", 0) if cur is not None else None
        return {"timestamp": f"{ts:.3f}", "pod_uid": uid, "pod": pod, "service": svc, "container": cname,
                "ready": ready, "replicas": replicas, "requested_cpu_cores": rc, "requested_memory_mib": rm,
                "limit_cpu_cores": lc, "limit_memory_mib": lm, "cpu_usage_cores": cores,
                "cpu_usage_usec_total": usage if usage is not None else "NA",
                "memory_current_mib": mib(cur), "memory_working_set_mib": mib(ws),
                "rss_mib": mib(mem.get("anon")) if "anon" in mem else "NA", "memory_peak_mib": mib(peak),
                "cpu_throttled_seconds": round(cpu["throttled_usec"] / 1e6, 4) if "throttled_usec" in cpu else "NA",
                "nr_throttled": cpu.get("nr_throttled", "NA"), "oom_count": ev.get("oom", "NA"),
                "oom_kill_count": ev.get("oom_kill", "NA")}

    def stop(self) -> None:
        self._halt.set()
        self.join(timeout=10)


def _meminfo() -> dict[str, float]:
    out = {}
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            k, v = line.split(":", 1)
            out[k] = round(int(v.split()[0]) / 1024, 1)
    except OSError:
        pass
    return out


def thread_cgroups(pod_uid: str, qos: str = "Burstable") -> list[dict]:
    """Snapshot of WasmBox per-request threaded cgroups (Exp07 quota verification)."""
    pdir = pod_cgroup_dir(pod_uid, qos)
    out = []
    for scope in pdir.glob("cri-containerd-*.scope"):
        for sub in [p for p in scope.iterdir() if p.is_dir()]:
            rec = {"path": str(sub)}
            for f in ("cgroup.type", "cgroup.threads", "cpu.max", "cpu.weight", "cpu.stat"):
                try:
                    rec[f] = (sub / f).read_text().strip()
                except OSError as e:
                    rec[f] = f"ERR:{e.strerror}"
            out.append(rec)
    return out

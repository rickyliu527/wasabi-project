"""Exp07 — Noisy neighbour & CPU isolation.

Scenarios: I (B alone, shared WasmBox), II (shared, PER_REQUEST_CGROUP=false), III (shared, threaded
per-request cgroups with quotas), IV (separate containers, each limit = outer/2). Plus quota microbench
and a memory-aggressor supplement. NOTE: WasmBox quotas are per *invocation* (one threaded cgroup per
request), not per app — two concurrent A requests get 2 x quota (docs/upstream_analysis.md W5).
"""
from __future__ import annotations

import json
import math
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import stats, traces  # noqa: E402
from wasabi_exp.collector import pod_cgroup_dir, thread_cgroups  # noqa: E402
from wasabi_exp.harness import Experiment, case  # noqa: E402
from wasabi_exp.loadgen import Req, replay  # noqa: E402


class Exp07(Experiment):
    name = "exp07_isolation"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        out = [case(id="quota_microbench__S", group="S", family="microbench", per_request_cgroup=True),
               case(id="quota_microbench_nocg__S", group="S", family="microbench", per_request_cgroup=False),
               case(id="I__A000", group="S", family="noisy", scenario="I", level=0)]
        for sc, g in (("II", "S"), ("III", "S"), ("IV", "W")):
            for lvl in self.cfg["levels_pct"]:
                out.append(case(id=f"{sc}__A{lvl:03d}", group=g, family="noisy", scenario=sc, level=lvl))
        out.append(case(id="memaggr__III", group="S", family="memaggr", scenario="III"))
        return out

    # ------------------------------------------------------------------ deploy
    def _deploy(self, rd, kube, c):
        apps = [{"app_id": "appA", "kind": "prime"}, {"app_id": "appB", "kind": "prime"}]
        if c.get("family") == "memaggr":
            apps[0]["kind"] = "memory"
        mem = dict(self.cfg["pod_mem"])
        if c.get("family") == "memaggr":
            mem["mem_limit"] = self.cfg["memory_aggressor"]["pod_mem_limit"]
            mem["mem_request"] = "512Mi"
        if c["group"] == "W":     # IV: separate containers, each half of the outer budget
            cpu = self.cfg["outer_cpu_m"] // 2
        else:
            cpu = self.cfg["outer_cpu_m"]
        res = {"cpu_request": f"{cpu // 2}m", "cpu_limit": f"{cpu}m", **mem}
        per_req = c.get("per_request_cgroup", c.get("scenario") != "II")
        over = {"resources": res, "wasmbox": {"per_request_cgroup": per_req, "honor_resource_headers": True}}
        spec = self.group_spec(c["group"], apps, over, label=rd.run_id)
        routing = self.deploy(rd, kube, spec)
        rd.meta["isolation"] = {"scenario": c.get("scenario"), "per_request_cgroup": per_req, "pod_cpu_limit_m": cpu,
                                "quota_semantics": "per invocation"}
        rd.save_meta()
        return routing

    def _pods(self, kube, routing):
        out = {}
        for app, r in routing.items():
            p = kube.ready_pods(r["service"])[0]
            out[app] = {"uid": p["metadata"]["uid"], "qos": p["status"].get("qosClass", "Burstable"),
                        "cid": {c["name"]: c["containerID"].split("://")[-1] for c in p["status"]["containerStatuses"]}}
        return out

    # ------------------------------------------------------------------ evidence
    def _cgroup_snapshots(self, rd, pods, stop):
        uids = {v["uid"]: v["qos"] for v in pods.values()}
        with open(rd.path / "quota_verification.jsonl", "a", encoding="utf-8") as f:
            while not stop.is_set():
                for uid, qos in uids.items():
                    for rec in thread_cgroups(uid, qos):
                        f.write(json.dumps({"t": time.time(), "pod_uid": uid, **rec}) + "\n")
                stop.wait(self.cfg["cgroup_snapshot_interval_s"])

    def _perf(self, rd, pods, seconds):
        if not self.cfg["perf"]["enabled"] or not shutil.which("perf"):
            (rd.path / "perf.txt").write_text("perf unavailable on node (not installed); cpu.stat used instead\n")
            return None
        procs = []
        for app, v in pods.items():
            user = [n for n in v["cid"] if n != "queue-proxy"][0]
            d = pod_cgroup_dir(v["uid"], v["qos"]) / f"cri-containerd-{v['cid'][user]}.scope"
            try:
                pid = (d / "cgroup.procs").read_text().split()[0]
            except (OSError, IndexError):
                continue
            out = open(rd.path / f"perf-{app}.txt", "w")
            procs.append(subprocess.Popen(["perf", "stat", "-p", pid, "-e", self.cfg["perf"]["events"], "--",
                                           "sleep", str(int(seconds))], stdout=out, stderr=subprocess.STDOUT))
        return procs

    # ------------------------------------------------------------------ cases
    def execute(self, rd, c, kube):
        return getattr(self, "_" + c["family"])(rd, c, kube)

    def _microbench(self, rd, c, kube):
        routing = self._deploy(rd, kube, c)
        m = self.cfg["quota_microbench"]
        reqs, t = [], 0.0
        for q in m["quotas_mc"]:
            for i in range(m["repeats"]):
                reqs.append(Req(t, "appA", f"quota{q}", m["input"], 64, q))
                t += 4000.0          # sequential: one at a time, no contention
        pods = self._pods(kube, routing)
        stop = threading.Event()
        th = threading.Thread(target=self._cgroup_snapshots, args=(rd, pods, stop), daemon=True)
        th.start()
        s = replay(reqs, routing, rd.path, timeout_s=120)
        stop.set()
        th.join(5)
        return {"loadgen": s}

    def _a_service_time_ms(self, rd, routing) -> float:
        a = self.cfg["aggressor"]
        replay([Req(i * 3000.0, "appA", "calib", a["input"], a["memory_request"], self.cfg["quotas_mc"]["A"])
                for i in range(3)], routing, rd.path / "calibration", timeout_s=120)
        df = stats.load_requests(rd.path / "calibration" / "requests.csv")
        return float(df.loc[df["correct"], "latency_ms"].median())

    def _aggressor(self, rd, routing, level, svc_ms, stop):
        """level% of one core: k = ceil(level/100) closed-loop streams, each with duty = level/100/k
        (think time = svc*(1/duty-1)). Aggressor is background pressure, so closed loop is intended."""
        if level <= 0:
            return []
        a = self.cfg["aggressor"]
        k = math.ceil(level / 100)
        duty = level / 100 / k
        think = svc_ms * (1 / duty - 1) / 1000.0

        def stream(j):
            n = 0
            while not stop.is_set():
                replay([Req(0.0, "appA", "aggressor", a["input"], a["memory_request"], self.cfg["quotas_mc"]["A"])],
                       routing, rd.path / "aggressor" / f"s{j}" / f"{n:05d}", timeout_s=120)
                n += 1
                if think > 0:
                    stop.wait(think)
        ths = [threading.Thread(target=stream, args=(j,), daemon=True) for j in range(k)]
        for t in ths:
            t.start()
        return ths

    def _noisy(self, rd, c, kube):
        routing = self._deploy(rd, kube, c)
        pods = self._pods(kube, routing)
        svc_ms = self._a_service_time_ms(rd, routing)
        rd.meta["aggressor_service_ms"] = svc_ms
        v = self.cfg["victim"]
        stop = threading.Event()
        snap = threading.Thread(target=self._cgroup_snapshots, args=(rd, pods, stop), daemon=True)
        snap.start()
        ag = self._aggressor(rd, routing, c["level"], svc_ms, stop)
        replay([Req(float(t), "appB", "victim", v["input"], v["memory_request"], self.cfg["quotas_mc"]["B"])
                for t in traces.constant_arrivals(v["rps"], self.cfg["warmup_s"])], routing, rd.path / "warmup",
               timeout_s=self.cfg["request_timeout_s"])
        perf = self._perf(rd, pods, self.cfg["measure_s"])
        s = replay([Req(float(t), "appB", "victim", v["input"], v["memory_request"], self.cfg["quotas_mc"]["B"])
                    for t in traces.constant_arrivals(v["rps"], self.cfg["measure_s"])], routing, rd.path,
                   timeout_s=self.cfg["request_timeout_s"])
        stop.set()
        for t in ag:
            t.join(timeout=180)
        for p in perf or []:
            p.wait(timeout=30)
        snap.join(5)
        return {"loadgen": s, "aggressor_streams": len(ag), "perf": "collected" if perf else "unavailable"}

    def _memaggr(self, rd, c, kube):
        routing = self._deploy(rd, kube, c)
        pods = self._pods(kube, routing)
        m, v = self.cfg["memory_aggressor"], self.cfg["victim"]
        stop = threading.Event()

        def stream(j):
            n = 0
            while not stop.is_set():
                replay([Req(0.0, "appA", "mem_aggressor", m["input"], m["memory_request"], 500)], routing,
                       rd.path / "aggressor" / f"s{j}" / f"{n:05d}", timeout_s=120)
                n += 1
        ths = [threading.Thread(target=stream, args=(j,), daemon=True) for j in range(m["streams"])]
        for t in ths:
            t.start()
        s = replay([Req(float(t), "appB", "victim", v["input"], v["memory_request"], self.cfg["quotas_mc"]["B"])
                    for t in traces.constant_arrivals(v["rps"], self.cfg["measure_s"])], routing, rd.path,
                   timeout_s=self.cfg["request_timeout_s"])
        stop.set()
        for t in ths:
            t.join(timeout=180)
        return {"loadgen": s}


if __name__ == "__main__":
    sys.exit(Exp07().main())

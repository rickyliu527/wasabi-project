"""make pilot — calibrate BEFORE formal runs (spec §2.5, §3): per-input execution time, per-request CPU
time (thread-cgroup cpu.stat is deleted with the cgroup, so CPU time = Execution-Time under a 1-core quota
for single-threaded workloads, cross-checked against the pod's cpu.stat delta), memory peak (pod
memory.current high-water during isolated runs) and idle WasmBox overhead (→ Exp06 B).
Output: results/csv/pilot_workloads.csv, results/csv/pilot_overhead.csv, results/raw/pilot/<ts>/…
The values are reviewed and then frozen into workloads/inputs.yaml / experiment configs by a human
(documented in docs/runbook.md). Nothing here is used as an experiment result."""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from wasabi_exp import manifests, modules, stats  # noqa: E402
from wasabi_exp.collector import _read_int, _read_kv, pod_cgroup_dir  # noqa: E402
from wasabi_exp.common import CSV, CommandLog, load_yaml  # noqa: E402
from wasabi_exp.kube import Kube  # noqa: E402
from wasabi_exp.loadgen import Req, replay  # noqa: E402


def main() -> int:
    out = ROOT / "results" / "raw" / "pilot" / time.strftime("%Y%m%dT%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    kube = Kube(CommandLog(out / "commands.jsonl"))
    flavor = kube.kjson("get", "configmap", "wasabi-flavor", "-n", "knative-serving", ns=False)["data"]["flavor"]
    kube.ensure_cluster(flavor)
    kube.assert_no_leftovers()
    inputs = load_yaml(ROOT / "workloads" / "inputs.yaml")["inputs"]
    kinds = sorted({v["kind"] for v in inputs.values()})
    apps = [{"app_id": f"pilot-{k}", "kind": k} for k in kinds]
    g = "F" if flavor == "fork" else "S"
    spec = manifests.GroupSpec(group=g, apps=apps, run_label="pilot",
                               resources=manifests.Resources("2000m", "4000m", "2Gi", "4Gi"))
    if g == "F":
        spec.superpod = manifests.Superpod(4000, 8000, 10000)
        spec.scaling.metric = "memory"
    y, routing = manifests.build(spec)
    modules.ensure_apps(apps)
    kube.apply(y)
    svc = next(iter(routing.values()))["service"]
    kube.wait_ksvc_ready([svc])
    pod = kube.ready_pods(svc)[0]
    uid, qos = pod["metadata"]["uid"], pod["status"]["qosClass"]
    cid = {c["name"]: c["containerID"].split("://")[-1] for c in pod["status"]["containerStatuses"]}
    user = [n for n in cid if n != "queue-proxy"][0]
    pdir = pod_cgroup_dir(uid, qos)
    udir, qdir = pdir / f"cri-containerd-{cid[user]}.scope", pdir / f"cri-containerd-{cid['queue-proxy']}.scope"
    time.sleep(30)
    idle = []
    for _ in range(30):
        idle.append({"user_mib": _read_int(udir / "memory.current") / 1048576,
                     "qp_mib": _read_int(qdir / "memory.current") / 1048576})
        time.sleep(1)
    idf = pd.DataFrame(idle)
    overhead = {"flavor": flavor, "idle_wasmbox_mib_median": idf.user_mib.median(),
                "idle_wasmbox_mib_max": idf.user_mib.max(), "idle_queue_proxy_mib_median": idf.qp_mib.median()}
    def restarts() -> int:
        return sum(cs.get("restartCount", 0) for cs in kube.ready_pods(svc)[0]["status"]["containerStatuses"])
    rs_start = restarts()
    rows = []
    for iid, d in inputs.items():
        if "mib=300" in d["param"]:
            continue
        app = f"pilot-{d['kind']}"
        for rep in range(5):
            cpu0 = _read_kv(udir / "cpu.stat").get("usage_usec", 0)
            peak = [0]
            stop = threading.Event()

            def watch():
                while not stop.is_set():
                    peak[0] = max(peak[0], _read_int(udir / "memory.current") or 0)
                    time.sleep(0.01)
            th = threading.Thread(target=watch, daemon=True)
            th.start()
            replay([Req(0, app, iid, iid, 1000, 1000)], routing, out / iid / f"r{rep}", timeout_s=300)
            stop.set(); th.join(1)
            cpu1 = _read_kv(udir / "cpu.stat").get("usage_usec", 0)
            r = stats.load_requests(out / iid / f"r{rep}" / "requests.csv").iloc[0]
            rows.append({"input": iid, "kind": d["kind"], "target": d["target"], "rep": rep, "correct": r["correct"],
                         "latency_ms": r["latency_ms"], "exec_ms": r["server_exec_ms"], "call_ms": float(r["call_us"]) / 1000,
                         "module_load_ms": float(r["module_load_us"]) / 1000,
                         "container_cpu_ms": (cpu1 - cpu0) / 1000,
                         "peak_over_idle_mib": peak[0] / 1048576 - overhead["idle_wasmbox_mib_median"]})
            time.sleep(1)
        if restarts() != rs_start:   # cgroup paths/counters are stale after a restart: stop, do not calibrate on them
            (out / "ABORTED_container_restart.txt").write_text(f"restart during {iid}\n")
            raise SystemExit(f"pilot aborted: container restarted during {iid} (see {out})")
    kube.delete_run_resources()
    df = pd.DataFrame(rows)
    df.to_csv(out / "pilot_raw.csv", index=False)
    summ = df.groupby(["input", "kind", "target"]).agg(
        correct=("correct", "all"), exec_ms_median=("exec_ms", "median"), call_ms_median=("call_ms", "median"),
        cpu_ms_median=("container_cpu_ms", "median"), peak_over_idle_mib_max=("peak_over_idle_mib", "max"),
        module_load_ms_median=("module_load_ms", "median")).reset_index()
    CSV.mkdir(parents=True, exist_ok=True)
    summ.to_csv(CSV / "pilot_workloads.csv", index=False)
    lim = 4096
    overhead["suggested_exp06_B_mib"] = int(lim - overhead["idle_wasmbox_mib_max"] - 512)
    pd.DataFrame([overhead]).to_csv(CSV / "pilot_overhead.csv", index=False)
    (out / "pilot_summary.json").write_text(json.dumps({"overhead": overhead}, indent=2))
    print(summ.to_string(index=False))
    print(json.dumps(overhead, indent=2))
    return 0 if summ["correct"].all() else 1


if __name__ == "__main__":
    sys.exit(main())

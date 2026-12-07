"""Exp03 — Throughput & tail latency under a fixed aggregate budget."""
from __future__ import annotations

import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import traces  # noqa: E402
from wasabi_exp.harness import Experiment, case, INPUTS  # noqa: E402
from wasabi_exp.loadgen import Req, replay  # noqa: E402

# Offered rates at/above this are deep overload (server capacity ~35-130 RPS): tens of thousands of
# outstanding requests stall one asyncio loop (send lag > 1 s on the 2026-12-03 stock batch), so the
# schedule is sharded over one client process per taskset CPU. Lower rates keep one process
# (max send lag < 200 ms observed), so every group at a given rate uses the same client method.
MULTIPROC_MIN_RPS = 500


def client_procs(rps: float) -> int:
    return max(1, len(os.sched_getaffinity(0))) if rps >= MULTIPROC_MIN_RPS and hasattr(os, "sched_getaffinity") else 1


def budget_resources(group: str, n_apps: int, budget: dict, qp: dict) -> dict:
    """Split the aggregate LIMIT budget (incl. sidecars). Requests = limits/2 (Burstable)."""
    qp_cpu = int(qp["cpu_limit"].rstrip("m"))
    qp_mem = int(qp["mem_limit"].rstrip("Mi"))
    pods = n_apps if group in ("N", "W") else 1
    cpu = (budget["cpu_m"] - pods * qp_cpu) // pods
    mem = (budget["mem_mi"] - pods * qp_mem) // pods
    if cpu <= 0 or mem <= 0:
        raise ValueError(f"budget infeasible for {group} with {pods} pods (sidecars exceed budget)")
    return {"cpu_request": f"{cpu // 2}m", "cpu_limit": f"{cpu}m",
            "mem_request": f"{mem // 2}Mi", "mem_limit": f"{mem}Mi"}


class Exp03(Experiment):
    name = "exp03_throughput"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        return [case(id=f"{g}__{w}__rps{r:04d}", group=g, workload=w, rps=r)
                for g in self.cfg["groups_under_test"] for w in self.cfg["workloads"] for r in self.cfg["offered_rps"]]

    def classes(self):
        return {**INPUTS["classes"], **self.cfg["extra_classes"]}

    def schedule(self, apps, cls_names, rps, dur, start_ms=0.0):
        cl = self.classes()
        ts = traces.constant_arrivals(rps, dur, start_ms)
        out = []
        for t, app in traces.split_round_robin(ts, [a["app_id"] for a in apps]):
            c = cls_names[int(app[3:]) % len(cls_names)]
            out.append(Req(t, app, c, cl[c]["input"], cl[c]["memory_request"], cl[c]["cpu_quota"]))
        return out

    def execute(self, rd, c, kube):
        cls_names = self.cfg["workloads"][c["workload"]]["classes"]
        kinds = [INPUTS["inputs"][self.classes()[n]["input"]]["kind"] for n in cls_names]
        apps = [{"app_id": f"app{i:03d}", "kind": kinds[i % len(kinds)]} for i in range(self.cfg["n_apps"])]
        try:
            res = budget_resources(c["group"], len(apps), self.cfg["budget"], self.cfg["qp"])
        except ValueError as e:
            return {"validity": "infeasible", "invalid_reason": str(e)}
        spec = self.group_spec(c["group"], apps, {"resources": res}, label=rd.run_id)
        routing = self.deploy(rd, kube, spec)
        rd.meta["per_pod_resources"] = res
        rd.save_meta()
        # warmup: same rate, separate output (excluded from analysis)
        procs = client_procs(c["rps"])
        rd.meta["client_procs"] = procs
        replay(self.schedule(apps, cls_names, c["rps"], self.cfg["warmup_s"]), routing, rd.path / "warmup",
               procs=procs, timeout_s=self.cfg["request_timeout_s"])
        t_meas = time.time()
        s = replay(self.schedule(apps, cls_names, c["rps"], self.cfg["measure_s"]), routing, rd.path,
                   procs=procs, timeout_s=self.cfg["request_timeout_s"])
        rd.meta["measure_window_unix"] = [t_meas, time.time()]
        time.sleep(self.cfg["cooldown_s"])
        # client bottleneck check: generator lag must stay small, else the point is invalid
        if s["max_send_lag_ms"] is not None and s["max_send_lag_ms"] > 200 and s["dropped"] > 0:
            return {"validity": "invalid", "invalid_reason": f"client bottleneck: max lag {s['max_send_lag_ms']} ms",
                    "loadgen": s}
        return {"loadgen": s}


if __name__ == "__main__":
    sys.exit(Exp03().main())

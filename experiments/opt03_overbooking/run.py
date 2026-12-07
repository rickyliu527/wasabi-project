"""opt03 — dynamic overbooking v1 (formal rule) vs v2 (projected-peak guard), Exp06 workload, group F.

The controller is the Exp06 controller plus a per-window PEAK of memory.current (sampled every 0.5 s)
passed to the policy; v1 ignores it (guard=ewma), v2 blocks a raise when peak*(r+step)/r > 0.85.
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "exp06_overbooking"))
from run import Exp06  # noqa: E402
from wasabi_exp.collector import _read_int, _read_kv, pod_cgroup_dir  # noqa: E402
from wasabi_exp.harness import case  # noqa: E402
from wasabi_exp.policy import DynamicOverbooking, PolicyConfig  # noqa: E402
from wasabi_exp.queuepoll import get_capacity, set_capacity  # noqa: E402


class Opt03(Exp06):
    name = "opt03_overbooking"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        return [case(id=f"dynamic__{sc}__{v}", group="F", policy="dynamic", ratio=None, scenario=sc, depth="fixed",
                     version=v)
                for sc in self.cfg["scenarios"] for v in self.cfg["opt"]["versions"]]

    def execute(self, rd, c, kube):
        self._cur = c
        rd.meta["policy_version"] = {"name": c["version"], **self.cfg["opt"]["versions"][c["version"]]}
        return super().execute(rd, c, kube)

    def _controller(self, rd, kube, svc, ip, uid, B, stop):
        pc = PolicyConfig(budget_mib=B, **self.cfg["dynamic"], **self.cfg["opt"]["versions"][self._cur["version"]])
        pol = DynamicOverbooking(pc)
        lim = self.cfg["mem_limit_mib"] * 1048576
        pod = kube.ready_pods(svc)[0]
        cid = {c["name"]: c["containerID"].split("://")[-1] for c in pod["status"]["containerStatuses"]}
        user = [n for n in cid if n != "queue-proxy"][0]
        cdir = pod_cgroup_dir(uid, pod["status"].get("qosClass", "Burstable")) / f"cri-containerd-{cid[user]}.scope"
        last_oom = _read_kv(cdir / "memory.events").get("oom_kill", 0)
        last_restarts = 0
        f = open(rd.path / "policy_decisions.jsonl", "a", encoding="utf-8")
        set_capacity(ip, pol.cap_units(), "init")
        win_pressure, win_peak = False, 0
        t_next = time.time() + pc.period_s
        while not stop.is_set():
            try:
                q = get_capacity(ip)
                win_pressure |= q["inflight_units"] > q["running_units"]
            except Exception:
                pass
            win_peak = max(win_peak, _read_int(cdir / "memory.current") or 0)
            if time.time() < t_next:
                stop.wait(0.5)
                continue
            t_next += pc.period_s
            cur = _read_int(cdir / "memory.current") or 0
            win_peak = max(win_peak, cur)
            oom = _read_kv(cdir / "memory.events").get("oom_kill", 0)
            try:
                p = kube.ready_pods(svc)
                restarts = sum(cs.get("restartCount", 0) for x in p for cs in x["status"]["containerStatuses"])
            except Exception:
                restarts = last_restarts
            rec = pol.step(time.time(), cur / lim, win_pressure, oom > last_oom or restarts > last_restarts,
                           window_peak_frac=win_peak / lim)
            if restarts > last_restarts:
                try:
                    pod = kube.ready_pods(svc)[0]
                    cid = {x["name"]: x["containerID"].split("://")[-1] for x in pod["status"]["containerStatuses"]}
                    cdir = cdir.parent / f"cri-containerd-{cid[user]}.scope"
                    oom = _read_kv(cdir / "memory.events").get("oom_kill", 0)
                except Exception:
                    pass
            last_oom, last_restarts, win_pressure, win_peak = oom, restarts, False, 0
            try:
                rec["api"] = set_capacity(ip, rec["cap_units"], rec["reason"])
            except Exception as e:
                rec["api_error"] = repr(e)
            f.write(json.dumps(rec) + "\n")
            f.flush()
        f.close()


if __name__ == "__main__":
    sys.exit(Opt03().main())

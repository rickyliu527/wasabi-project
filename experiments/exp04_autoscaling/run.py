"""Exp04 — Burst traffic & autoscaling from zero, same aggregate quota for all groups."""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import numpy as np
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import traces  # noqa: E402
from wasabi_exp.harness import Experiment, case, INPUTS  # noqa: E402
from wasabi_exp import manifests  # noqa: E402
from wasabi_exp.loadgen import Req, replay  # noqa: E402


def burst_schedule(apps: list[str], phases: list[list[float]], stagger_s: float, cycles: int,
                   cls: dict, cls_name: str) -> tuple[list[Req], list[dict]]:
    """Aggregate phases split evenly over apps; in the high phase app i's window is shifted by
    i*stagger_s (wrapping inside the phase) so per-app counts stay equal across patterns."""
    n = len(apps)
    reqs, marks, t0 = [], [], 0.0
    for cyc in range(cycles):
        for pi, (dur, agg_rps) in enumerate(phases):
            per_app = agg_rps / n
            marks.append({"cycle": cyc, "phase": pi, "start_ms": t0, "dur_s": dur, "agg_rps": agg_rps})
            for i, a in enumerate(apps):
                ts = traces.constant_arrivals(per_app, dur, 0.0)
                shift = (i * stagger_s * 1000.0) % (dur * 1000.0) if agg_rps == max(p[1] for p in phases) else 0.0
                ts = (ts + shift) % (dur * 1000.0) + t0
                reqs += [Req(float(t), a, cls_name, cls["input"], cls["memory_request"], cls["cpu_quota"]) for t in ts]
            t0 += dur * 1000.0
    reqs.sort(key=lambda r: r.scheduled_ms)
    return reqs, marks


class Exp04(Experiment):
    name = "exp04_autoscaling"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        out = []
        for g in self.cfg["groups_under_test"]:
            for p in self.cfg["patterns"]:
                out.append(case(id=f"{g}__{p}", group=g, pattern=p, cycles=1))
            out.append(case(id=f"{g}__repeated{self.cfg['repeated_cycles']}", group=g, pattern="simultaneous",
                            cycles=self.cfg["repeated_cycles"]))
        return out

    def execute(self, rd, c, kube):
        q = {"apiVersion": "v1", "kind": "ResourceQuota",
             "metadata": {"name": "wasabi-budget", "labels": {"wasabi-exp/ephemeral": "true"}},
             "spec": {"hard": self.cfg["quota"]}}
        kube.apply(manifests.dump(q), rd.path / "manifests" / "quota.yaml")
        cls = INPUTS["classes"][self.cfg["class"]]
        kind = INPUTS["inputs"][cls["input"]]["kind"]
        apps = [{"app_id": f"app{i:03d}", "kind": kind} for i in range(self.cfg["n_apps"])]
        spec = self.group_spec(c["group"], apps, label=rd.run_id)
        routing = self.deploy(rd, kube, spec)
        services = sorted({r["service"] for r in routing.values()})
        for s in services:                                   # start from zero replicas (evidence)
            kube.wait_scaled_to_zero(s, 600)
        rd.meta["zero_replicas_confirmed_unix"] = time.time()
        sched, marks = burst_schedule([a["app_id"] for a in apps], self.cfg["phases"],
                                      self.cfg["patterns"][c["pattern"]]["stagger_s"], c["cycles"], cls,
                                      self.cfg["class"])
        t_load = time.time()
        s = replay(sched, routing, rd.path, timeout_s=self.cfg["request_timeout_s"])
        t_stop = time.time()
        # watch until every service is back to zero, or timeout → censored
        zero_at, deadline = {}, t_stop + self.cfg["post_monitor_timeout_s"]
        while time.time() < deadline and len(zero_at) < len(services):
            for sv in services:
                if sv not in zero_at and not kube.pods(f"serving.knative.dev/service={sv}"):
                    zero_at[sv] = time.time()
            time.sleep(2)
        (rd.path / "phases.json").write_text(json.dumps(
            {"load_start_unix": t_load, "load_stop_unix": t_stop, "phases": marks,
             "scale_to_zero_unix": zero_at, "censored_services": [x for x in services if x not in zero_at]},
            indent=2))
        return {"loadgen": s, "censored_scale_to_zero": len(services) - len(zero_at)}


if __name__ == "__main__":
    sys.exit(Exp04().main())

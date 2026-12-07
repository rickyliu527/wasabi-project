"""Exp01 — Cold start latency. Usage: python run.py [--dry-run] [--case X] [--runs N] [--rerun]"""
from __future__ import annotations

import json
import sys
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import modules  # noqa: E402
from wasabi_exp.harness import Experiment, case, INPUTS  # noqa: E402
from wasabi_exp.loadgen import Req, replay, merge_samples  # noqa: E402


class Exp01(Experiment):
    name = "exp01_cold_start"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        out = []
        for g in self.cfg["groups_under_test"]:
            for w in self.cfg["workloads"]:
                for m in self.cfg["modes"]:
                    if m == "new_module" and g not in ("S", "F"):
                        continue
                    out.append(case(id=f"{g}__{w}__{m}", group=g, workload=w, mode=m))
        return out

    def execute(self, rd, c, kube):
        kind = INPUTS["inputs"][c["workload"]]["kind"]
        apps = [{"app_id": "app000", "kind": kind}, {"app_id": "app001", "kind": kind}]
        over = {}
        if c["mode"] in ("warm", "new_module"):
            over = {"scaling": {"min_scale": 1, "initial_scale": 1}}
        spec = self.group_spec(c["group"], apps, over, label=rd.run_id)
        routing = self.deploy(rd, kube, spec)
        h = self.cfg["classes_for_headers"]
        n = int(self.cfg["samples_per_batch"])
        svc = routing["app000"]["service"]
        samples, evidence = [], []
        to = float(self.cfg["request_timeout_s"])

        def one(app_id: str, tag: str, routing_: dict) -> dict:
            out = rd.path / "samples" / tag
            s = replay([Req(0.0, app_id, c["workload"], c["workload"], h["memory_request"], h["cpu_quota"])],
                       routing_, out, timeout_s=to)
            return {"tag": tag, "summary": s, "csv": str(out / "requests.csv")}

        if c["mode"] == "pod_cold":
            for i in range(n):
                waited = kube.wait_scaled_to_zero(svc, float(self.cfg["scale_to_zero_timeout_s"]))
                pods_before = kube.pods(f"serving.knative.dev/service={svc}")
                ev = {"sample": i, "t_unix": time.time(), "waited_for_zero_s": round(waited, 2),
                      "pods_before": [p["metadata"]["uid"] for p in pods_before]}
                if pods_before:  # objective cold evidence failed → invalid sample, recorded
                    ev["valid"] = False
                else:
                    ev["valid"] = True
                    r = one("app000", f"cold-{i:03d}", routing)
                    ev.update(r)
                    after = kube.ready_pods(svc)
                    ev["pod_after"] = [p["metadata"]["uid"] for p in after]
                evidence.append(ev)
        elif c["mode"] == "warm":
            one("app000", "warmup", routing)          # bring the box up & touch module once
            uid0 = [p["metadata"]["uid"] for p in kube.ready_pods(svc)]
            for i in range(n):
                r = one("app000", f"warm-{i:03d}", routing)
                evidence.append({"sample": i, **r})
                time.sleep(self.cfg["warm_spacing_ms"] / 1000.0)
            uid1 = [p["metadata"]["uid"] for p in kube.ready_pods(svc)]
            restarts = sum(cs.get("restartCount", 0) for p in kube.ready_pods(svc)
                           for cs in p["status"].get("containerStatuses", []))
            evidence.append({"same_pod_throughout": uid0 == uid1, "pod_uids": uid1, "restarts": restarts})
            if uid0 != uid1 or restarts:
                return {"validity": "invalid", "invalid_reason": "warm pod changed/restarted", "evidence": evidence}
        elif c["mode"] == "new_module":
            one("app000", "box-warmup", routing)       # app A starts the outer pod
            uid0 = [p["metadata"]["uid"] for p in kube.ready_pods(svc)]
            for i in range(n):
                new_id = f"fresh-{rd.run_id}-{i:03d}-{uuid.uuid4().hex[:6]}"
                path = modules.fresh_module(kind, new_id)      # never-seen id, page cache evicted
                r_ = dict(routing)
                r_[new_id] = {**routing["app000"], "path": f"/{new_id}.cwasm"}
                r = one(new_id, f"newmod-{i:03d}", r_)
                uid = [p["metadata"]["uid"] for p in kube.ready_pods(svc)]
                evidence.append({"sample": i, "module": new_id, "page_cache_evicted": True,
                                 "same_pod": uid == uid0, "pod_uids": uid, **r})
                modules.remove_app(new_id)
                time.sleep(self.cfg["warm_spacing_ms"] / 1000.0)
        merge_samples(rd.path)
        (rd.path / "cold_evidence.jsonl").write_text("\n".join(json.dumps(e, default=str) for e in evidence),
                                                     encoding="utf-8")
        bad = [e for e in evidence if e.get("valid") is False or e.get("same_pod") is False]
        return {"n_samples": n, "n_bad_state_samples": len(bad)}


if __name__ == "__main__":
    sys.exit(Exp01().main())

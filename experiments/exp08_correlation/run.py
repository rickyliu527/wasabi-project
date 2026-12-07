"""Exp08 — replay identical traces on N/W/S/F with Exp04 autoscaling settings."""
from __future__ import annotations

import copy
import json
import sys
import time
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from wasabi_exp.common import ROOT, load_yaml  # noqa: E402
from wasabi_exp.harness import Experiment, case, INPUTS  # noqa: E402
from wasabi_exp import manifests  # noqa: E402
from wasabi_exp.loadgen import read_schedule, replay  # noqa: E402
from wasabi_exp.traces import file_sha256  # noqa: E402


class Exp08(Experiment):
    name = "exp08_correlation"
    exp_dir = HERE

    def __init__(self):
        super().__init__()
        e4 = load_yaml(ROOT / self.cfg["reuse_groups_from"])
        groups = copy.deepcopy(e4["groups"])
        for g, ov in (self.cfg.get("group_overrides") or {}).items():
            for k, v in ov.items():
                groups[g][k] = {**groups[g].get(k, {}), **v}
        self.cfg["groups"] = groups
        self.cfg["quota"] = e4["quota"]
        self.meta = json.loads((HERE / "trace_metadata.json").read_text()) if (HERE / "trace_metadata.json").exists() else {}

    def cases(self):
        return [case(id=f"{g}__{p}", group=g, pattern=p) for g in self.cfg["groups_under_test"]
                for p in self.cfg["patterns"]]

    def execute(self, rd, c, kube):
        pm = self.meta.get("patterns", {}).get(c["pattern"])
        if not pm or pm.get("status") == "BLOCKED":
            return {"validity": "blocked", "invalid_reason": f"trace {c['pattern']} unavailable — run make_traces.py"}
        tpath = HERE / "traces" / pm["file"]
        if file_sha256(tpath) != pm["sha256"]:
            return {"validity": "invalid", "invalid_reason": "trace checksum mismatch"}
        sched = read_schedule(tpath)
        app_ids = sorted({r.app_id for r in sched})
        apps = [{"app_id": a, "kind": INPUTS["inputs"][INPUTS["classes"][pm["app_class"][a]]["input"]]["kind"]}
                for a in app_ids]
        q = {"apiVersion": "v1", "kind": "ResourceQuota",
             "metadata": {"name": "wasabi-budget", "labels": {"wasabi-exp/ephemeral": "true"}},
             "spec": {"hard": self.cfg["quota"]}}
        kube.apply(manifests.dump(q), rd.path / "manifests" / "quota.yaml")
        routing = self.deploy(rd, kube, self.group_spec(c["group"], apps, label=rd.run_id))
        services = sorted({r["service"] for r in routing.values()})
        for s in services:
            kube.wait_scaled_to_zero(s, 600)
        rd.meta["trace"] = {"file": pm["file"], "sha256": pm["sha256"]}
        t0 = time.time()
        s = replay(sched, routing, rd.path, timeout_s=self.cfg["request_timeout_s"])
        t1 = time.time()
        zero_at, deadline = {}, t1 + self.cfg["post_monitor_timeout_s"]
        while time.time() < deadline and len(zero_at) < len(services):
            for sv in services:
                if sv not in zero_at and not kube.pods(f"serving.knative.dev/service={sv}"):
                    zero_at[sv] = time.time()
            time.sleep(2)
        (rd.path / "phases.json").write_text(json.dumps({"load_start_unix": t0, "load_stop_unix": t1,
                                                         "scale_to_zero_unix": zero_at}, indent=2))
        return {"loadgen": s}


if __name__ == "__main__":
    sys.exit(Exp08().main())

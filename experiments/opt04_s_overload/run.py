"""opt04 — configuration of the shared WasmBox on STOCK Knative (group S) under overload.

Formal Exp03 S (containerConcurrency 0 = unbounded, queue-proxy limit 64 MiB) collapsed because the
queue-proxy sidecar was OOM-killed. Variants: larger sidecar memory (256 MiB) or a concurrency bound
(cc=8). The queue-proxy limit is charged to the same 4 GiB budget, so the user container gets less.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "exp03_throughput"))
from run import Exp03  # noqa: E402
from wasabi_exp.harness import case  # noqa: E402

QP_MEM_ANN = "queue.sidecar.serving.knative.dev/memory-resource-limit"


class Opt04(Exp03):
    name = "opt04_s_overload"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        return [case(id=f"S__{v}__{w}__rps{r:04d}", group="S", variant=v, workload=w, rps=r)
                for v in self.cfg["opt"]["variants"] for w, r in self.cfg["opt"]["points"]]

    def execute(self, rd, c, kube):
        v = self.cfg["opt"]["variants"][c["variant"]]
        saved = copy.deepcopy(self.cfg)
        try:   # per-case view of the config (restored afterwards; the run's config hash is the file's)
            self.cfg["qp"] = {**self.cfg["qp"], "mem_limit": v["qp_mem_limit"]}
            self._variant = v
            rd.meta["s_variant"] = {"name": c["variant"], **v}
            return super().execute(rd, c, kube)
        finally:
            self.cfg = saved

    def group_spec(self, group, apps, overrides=None, label="run"):
        v = self._variant
        over = dict(overrides or {})
        ann = dict(self.cfg["groups"]["S"].get("annotations", {}))
        ann[QP_MEM_ANN] = v["qp_mem_limit"]
        over["annotations"] = ann
        over["scaling"] = {**over.get("scaling", {}), "container_concurrency": int(v["container_concurrency"])}
        return super().group_spec(group, apps, over, label)


if __name__ == "__main__":
    sys.exit(Opt04().main())

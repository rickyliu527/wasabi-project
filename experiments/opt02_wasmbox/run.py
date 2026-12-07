"""opt02 — WasmBox optimisations P6 (shared engine + module cache) and P7 (threaded-cgroup pool), group F.

Families (variant = base | cache | pool | cache_pool; base == formal configuration):
  latency     warm, effectively sequential requests (spacing 100 ms) -> per-request latency + server
              breakdown (engine / cgroup setup / cgroup release / exec, header Wasmbox-*)
  quota       quota microbenchmark (250/500/1000 m) -> CPU isolation must still be enforced with the pool
  throughput  Exp03 protocol (budget 4 cores / 4 GiB incl. queue-proxy) at selected (workload, RPS)
"""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "exp03_throughput"))
from run import Exp03  # noqa: E402
from wasabi_exp.harness import case, INPUTS  # noqa: E402
from wasabi_exp.loadgen import Req, replay  # noqa: E402


class Opt02(Exp03):
    name = "opt02_wasmbox"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        """OPT02_VARIANTS=a,b restricts the variants (the batch runs host-level *_fdm variants in a separate
        pass with the cgroup2 mount toggled)."""
        o = self.cfg["opt"]
        only = [x for x in os.environ.get("OPT02_VARIANTS", "").split(",") if x]
        out = []
        for v in o["variants"]:
            if only and v not in only:
                continue
            for w in o["latency"]["workloads"]:
                out.append(case(id=f"latency__{v}__{w}", group="F", family="latency", variant=v, workload_in=w))
            for w, r in o["throughput"]:
                out.append(case(id=f"tput__{v}__{w}__rps{r:04d}", group="F", family="throughput", variant=v,
                                workload=w, rps=r))
        for v in o["quota"]["variants"]:
            if only and v not in only:
                continue
            out.append(case(id=f"quota__{v}", group="F", family="quota", variant=v))
        return out

    def group_spec(self, group, apps, overrides=None, label="run"):
        over = dict(overrides or {})
        v = {k: x for k, x in self.cfg["opt"]["variants"][self._cur["variant"]].items() if k != "host_favordynmods"}
        over["wasmbox"] = {**over.get("wasmbox", {}), **v}
        return super().group_spec(group, apps, over, label)

    @staticmethod
    def host_favordynmods() -> bool:
        for line in open("/proc/mounts"):
            f = line.split()
            if len(f) > 3 and f[1] == "/sys/fs/cgroup" and f[2] == "cgroup2":
                return "favordynmods" in f[3].split(",")
        return False

    def execute(self, rd, c, kube):
        self._cur = c
        v = self.cfg["opt"]["variants"][c["variant"]]
        rd.meta["wasmbox_variant"] = {"name": c["variant"], **v}
        want = bool(v.get("host_favordynmods", False))
        have = self.host_favordynmods()
        rd.meta["host_cgroup2_favordynmods"] = have
        if have != want:
            return {"validity": "invalid",
                    "invalid_reason": f"host cgroup2 favordynmods={have}, variant needs {want} (batch toggles the mount)"}
        if c["family"] == "throughput":
            return super().execute(rd, c, kube)
        return getattr(self, "_" + c["family"])(rd, c, kube)

    def _latency(self, rd, c, kube):
        o = self.cfg["opt"]["latency"]
        kind = INPUTS["inputs"][c["workload_in"]]["kind"]
        apps = [{"app_id": "app000", "kind": kind}, {"app_id": "app001", "kind": kind}]
        spec = self.group_spec("F", apps, {"resources": {"cpu_request": "1000m", "cpu_limit": "2000m",
                                                         "mem_request": "1Gi", "mem_limit": "2Gi"}}, label=rd.run_id)
        routing = self.deploy(rd, kube, spec)

        def seq(n, start=0.0):
            return [Req(start + i * o["spacing_ms"], f"app00{i % 2}", c["workload_in"], c["workload_in"],
                        o["memory_request"], o["cpu_quota"]) for i in range(n)]
        replay(seq(o["warmup_n"]), routing, rd.path / "warmup", timeout_s=30)
        s = replay(seq(o["n"]), routing, rd.path, timeout_s=30)
        return {"loadgen": s}

    def _quota(self, rd, c, kube):
        o = self.cfg["opt"]["quota"]
        apps = [{"app_id": "appA", "kind": "prime"}]
        cpu = o["pod_cpu_m"]
        spec = self.group_spec("F", apps, {"resources": {"cpu_request": f"{cpu // 2}m", "cpu_limit": f"{cpu}m",
                                                         "mem_request": "1Gi", "mem_limit": "2Gi"}}, label=rd.run_id)
        routing = self.deploy(rd, kube, spec)
        replay([Req(0.0, "appA", "warm", o["input"], 64, 1000)], routing, rd.path / "warmup", timeout_s=120)
        reqs, t = [], 0.0
        for q in o["quotas_mc"]:
            for _ in range(o["repeats"]):
                reqs.append(Req(t, "appA", f"quota{q}", o["input"], 64, q))
                t += o["spacing_ms"]
        s = replay(reqs, routing, rd.path, timeout_s=120)
        return {"loadgen": s}


if __name__ == "__main__":
    sys.exit(Opt02().main())

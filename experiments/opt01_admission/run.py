"""opt01 — admission scheduling (fork patch F3) and CPU-gate recheck, measured with the Exp05 workload.

Cases (all fork flavor):
  replay  F-abl (gate off) x policy {legacy, fifo, firstfit, smallest} x (mix, level) from config
  replay  F (gate on, 3 cores) x {legacy, fifo} at high load  -> effect of the F3 gate recheck
  micro   admission invariant (F); queue order (barging vs FIFO) and big-request starvation (F-abl) per
          policy; CPU-gate probe (F) legacy vs fifo
The policy is set right after the pod is Ready (before warmup) through the queue-proxy admin API and
verified at the end of the run; a mismatch (e.g. queue-proxy restarted -> legacy) invalidates the run.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "exp05_queuing"))
from run import Exp05  # noqa: E402
from wasabi_exp.harness import case  # noqa: E402
from wasabi_exp.loadgen import Req, replay  # noqa: E402
from wasabi_exp.queuepoll import set_policy, get_capacity  # noqa: E402


class Opt01(Exp05):
    name = "opt01_admission"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        o = self.cfg["opt"]
        out = []
        for p in o["policies"]:
            out.append(case(id=f"micro_admission__F__{p}", group="F", family="micro_admission", policy=p))
            out.append(case(id=f"micro_order__F-abl__{p}", group="F-abl", family="micro_order", policy=p))
            out.append(case(id=f"micro_starve__F-abl__{p}", group="F-abl", family="micro_starve", policy=p))
            for lvl, mixes in o["replay"].items():
                for m in mixes:
                    out.append(case(id=f"F-abl__{m}__{lvl}__{p}", group="F-abl", variant="F-abl", family="replay",
                                    mix=m, level=lvl, policy=p))
        for p in o["gate_policies"]:
            out.append(case(id=f"micro_cpugate__F__{p}", group="F", family="micro_cpugate", policy=p))
            for m in o["replay"]["high"]:
                out.append(case(id=f"F__{m}__high__{p}", group="F", variant="F", family="replay", mix=m,
                                level="high", policy=p))
        return out

    def execute(self, rd, c, kube):
        self._cur = c
        self._policy_ip = None
        res = super().execute(rd, c, kube)
        try:
            end = get_capacity(self._policy_ip)
            rd.meta["admission_end"] = end
            if end.get("policy") != c["policy"]:
                res = dict(res or {})
                res.update(validity="invalid",
                           invalid_reason=f"policy at end of run is {end.get('policy')!r}, expected {c['policy']!r}")
        except Exception as e:
            res = dict(res or {})
            res.update(validity="invalid", invalid_reason=f"could not verify admission policy: {e!r}")
        return res

    def deploy(self, rd, kube, spec, timeout=900):
        routing = super().deploy(rd, kube, spec, timeout)
        svc = next(iter(routing.values()))["service"]
        pod = kube.ready_pods(svc)[0]
        ip = pod["status"]["podIP"]
        rd.meta["admission_policy_set"] = set_policy(ip, self._cur["policy"], self.cfg["opt"]["max_bypass_ms"])
        self._policy_ip = ip
        rd.save_meta()
        return routing

    # ------------------------------------------------------------------ order / starvation microtests
    def _fill_big(self, m):
        f, b = m["fill"], m["big"]
        reqs = [Req(i * 5.0, "app000", "fill", f["input"], f["memory_request"], 500) for i in range(f["n"])]
        reqs.append(Req(float(b["at_ms"]), "app002", "big", b["input"], b["memory_request"], 500))
        return reqs

    def _micro_order(self, rd, c, kube):
        m = self.cfg["opt"]["micro_order"]
        apps = [{"app_id": "app000", "kind": "memory"}, {"app_id": "app001", "kind": "prime"},
                {"app_id": "app002", "kind": "memory"}]
        routing = self.deploy(rd, kube, self._spec(c, apps, rd))
        sm = m["small"]
        reqs = self._fill_big(m) + [Req(sm["start_ms"] + i * sm["spacing_ms"], "app001", "small", sm["input"],
                                        sm["memory_request"], 500) for i in range(sm["n"])]
        return {"loadgen": self._with_poller(rd, c, kube, routing,
                                             lambda ip: replay(reqs, routing, rd.path, timeout_s=120))}

    def _micro_starve(self, rd, c, kube):
        m = self.cfg["opt"]["micro_starve"]
        apps = [{"app_id": "app000", "kind": "memory"}, {"app_id": "app001", "kind": "memory"},
                {"app_id": "app002", "kind": "memory"}]
        routing = self.deploy(rd, kube, self._spec(c, apps, rd))
        st = m["stream"]
        n = int(st["rps"] * st["duration_s"])
        reqs = self._fill_big(m) + [Req(st["start_ms"] + i * 1000.0 / st["rps"], "app001", "stream", st["input"],
                                        st["memory_request"], 500) for i in range(n)]
        return {"loadgen": self._with_poller(rd, c, kube, routing,
                                             lambda ip: replay(reqs, routing, rd.path, timeout_s=120))}


if __name__ == "__main__":
    sys.exit(Opt01().main())

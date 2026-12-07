"""Exp02 — Memory overhead & density. Two definitions, two case families:
  residency__<G>__n<N>   fixed replicas, idle 60 s then active 120 s
  sustainable__<G>       max apps under a fixed namespace quota (grow then bisect)
"""
from __future__ import annotations

import json
import sys
import time
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import stats, traces  # noqa: E402
from wasabi_exp.harness import Experiment, case  # noqa: E402
from wasabi_exp import manifests  # noqa: E402
from wasabi_exp.kube import NS  # noqa: E402
from wasabi_exp.loadgen import Req, replay  # noqa: E402


class Exp02(Experiment):
    name = "exp02_memory_density"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        out = [case(id=f"residency__{g}__n{n:03d}", group=g, family="residency", n_apps=n)
               for g in self.cfg["groups_under_test"] for n in self.cfg["app_counts"]]
        out += [case(id=f"sustainable__{g}", group=g, family="sustainable") for g in self.cfg["groups_under_test"]]
        return out

    # ------------------------------------------------------------------ helpers
    def _schedule(self, apps, duration_s, start_ms=0.0):
        a = self.cfg["active"]
        h = self.cfg["classes_for_headers"]
        reqs = []
        for i, app in enumerate(apps):
            period_ms = 1000.0 / a["per_app_rps"]
            # de-phase apps evenly inside one period so the aggregate is smooth
            ts = traces.constant_arrivals(a["per_app_rps"], duration_s, start_ms) + (i / len(apps)) * period_ms - period_ms / 2
            inp = a["inputs"][app["kind"]]
            reqs += [Req(float(t), app["app_id"], app["kind"], inp, h["memory_request"], h["cpu_quota"]) for t in ts]
        return sorted(reqs, key=lambda r: r.scheduled_ms)

    def _touch_all(self, rd, apps, routing, tag):
        """Invoke every app once (correctness + makes Wasm modules touched)."""
        h = self.cfg["classes_for_headers"]
        s = [Req(i * 20.0, a["app_id"], a["kind"], self.cfg["active"]["inputs"][a["kind"]], h["memory_request"],
                 h["cpu_quota"]) for i, a in enumerate(apps)]
        return replay(s, routing, rd.path / tag, timeout_s=60)

    def _phase_marks(self, rd, **marks):
        p = rd.path / "phases.json"
        d = json.loads(p.read_text()) if p.exists() else {}
        d.update({k: v for k, v in marks.items()})
        p.write_text(json.dumps(d, indent=2))

    # ------------------------------------------------------------------ cases
    def execute(self, rd, c, kube):
        return self._residency(rd, c, kube) if c["family"] == "residency" else self._sustainable(rd, c, kube)

    def _residency(self, rd, c, kube):
        apps = self.apps(c["n_apps"], self.cfg["app_kinds"])
        spec = self.group_spec(c["group"], apps, self.cfg["residency"][c["group"]], label=rd.run_id)
        routing = self.deploy(rd, kube, spec, timeout=1800)
        touch = self._touch_all(rd, apps, routing, "touch")
        time.sleep(self.cfg["settle_s"])
        self._phase_marks(rd, idle_start=time.time())
        time.sleep(self.cfg["idle_s"])
        self._phase_marks(rd, idle_end=time.time(), active_start=time.time())
        summ = replay(self._schedule(apps, self.cfg["active_s"]), routing, rd.path, timeout_s=30)
        self._phase_marks(rd, active_end=time.time())
        pods = kube.pods()
        # residency evidence: WasmBox has no module cache (docs/upstream_analysis.md W6) → modules are
        # loaded on demand per invocation; resident module memory is therefore NOT claimed.
        return {"touch": touch, "active": summ, "n_pods": len(pods),
                "module_residency": "on-demand (no in-process cache in pinned WasmBox)" if c["group"] != "N" else "native"}

    def _apply_quota(self, kube, rd):
        q = {"apiVersion": "v1", "kind": "ResourceQuota",
             "metadata": {"name": "wasabi-budget", "labels": {"wasabi-exp/ephemeral": "true"}},
             "spec": {"hard": self.cfg["budget"]["quota"]}}
        import yaml
        kube.apply(manifests.dump(q), rd.path / "manifests" / "quota.yaml")

    def _probe(self, rd, c, kube, n) -> dict:
        """Deploy n apps under the quota, active load, SLO check. Returns a probe record."""
        g = c["group"]
        apps = self.apps(n, self.cfg["app_kinds"])
        res = self.cfg["budget"]["per_app_pod"].get(g) or self.cfg["budget"]["shared_pod"][g]
        spec = self.group_spec(g, apps, {"resources": res}, label=f"{rd.run_id}-n{n}")
        tag = f"probe-n{n:04d}"
        rec = {"n_apps": n, "t_start": time.time()}
        try:
            routing = self.deploy(rd, kube, spec, timeout=900)
        except Exception as e:
            pend = [p["metadata"]["name"] for p in kube.pods() if p["status"].get("phase") == "Pending"]
            ev = kube.k("get", "events", "--field-selector", "reason=FailedCreate", check=False, quiet=True).stdout
            rec.update(feasible=False, reason=f"deploy_failed:{type(e).__name__}", pending=len(pend),
                       quota_events=ev.count("exceeded quota"))
            kube.k("delete", "ksvc", "-l", "wasabi-exp/managed=true", "--wait=true", "--timeout=600s", check=False)
            return rec
        self._touch_all(rd, apps, routing, tag + "-touch")
        time.sleep(10)
        s = replay(self._schedule(apps, self.cfg["active_s"]), routing, rd.path / tag, timeout_s=30)
        df = stats.load_requests(rd.path / tag / "requests.csv")
        rs = stats.run_summary(df, duration_s=self.cfg["active_s"])
        slo = self.cfg["slo"]
        ok = (rs["success_rate"] >= slo["success_rate"]) and (rs["p99"] <= slo["p99_ms"])
        rec.update(feasible=True, slo_ok=bool(ok), p99_ms=rs["p99"], success_rate=rs["success_rate"],
                   oom=sum(int(cs.get("lastState", {}).get("terminated", {}).get("reason") == "OOMKilled")
                           for p in kube.pods() for cs in p["status"].get("containerStatuses", [])),
                   t_end=time.time())
        kube.k("delete", "ksvc", "-l", "wasabi-exp/managed=true", "--wait=true", "--timeout=600s", check=False)
        return rec

    def _sustainable(self, rd, c, kube):
        self._apply_quota(kube, rd)
        sc = self.cfg["budget"]["search"]
        probes, lo, hi, n = [], 0, None, sc["start"]
        while n <= sc["max_apps"]:                        # grow phase
            r = self._probe(rd, c, kube, n)
            probes.append(r)
            if r.get("feasible") and r.get("slo_ok"):
                lo, n = n, int(n * sc["grow_factor"])
            else:
                hi = n
                break
        if hi is None:
            result = {"max_sustainable_apps": lo, "censored": f">= {lo} (safety cap max_apps={sc['max_apps']})"}
        else:
            while hi - lo > sc["bisect_resolution"]:      # bisect between last good and first bad
                mid = (lo + hi) // 2
                r = self._probe(rd, c, kube, mid)
                probes.append(r)
                if r.get("feasible") and r.get("slo_ok"):
                    lo = mid
                else:
                    hi = mid
            result = {"max_sustainable_apps": lo, "first_failing_apps": hi, "censored": None}
        (rd.path / "probes.json").write_text(json.dumps(probes, indent=2, default=str))
        kube.k("delete", "resourcequota", "wasabi-budget", check=False)
        return {**result, "n_probes": len(probes)}


if __name__ == "__main__":
    sys.exit(Exp02().main())

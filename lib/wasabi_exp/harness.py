"""Shared experiment lifecycle (spec §3, §12).

Subclasses implement `cases()` and `execute(rd, case)`. The harness provides:
--dry-run (lists cases, never marks anything complete), --case (substring filter),
--runs, resume (skip runs whose metadata has the same config hash and an end time),
--rerun (re-execute; old raw data is kept as *.attempt-<ts>), randomised order with
fixed seed, guards (context/flavor/leftovers), collector + pod watcher, state/log
capture and namespace-scoped cleanup on every exit path.
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import traceback
from pathlib import Path
from typing import Any

from . import manifests, modules
from .collector import Collector
from .common import ROOT, RunDir, load_yaml, now_iso, run_order, update_status
from .kube import Kube, PodWatcher

INPUTS = load_yaml(ROOT / "workloads" / "inputs.yaml")


class Case(dict):
    """A case is a dict with at least: id, group, flavor; plus experiment fields."""

    @property
    def id(self) -> str:
        return self["id"]


class Experiment:
    name = "expXX"
    exp_dir: Path

    def __init__(self) -> None:
        self.cfg = load_yaml(self.exp_dir / "config.yaml")
        self.seed = int(self.cfg.get("seed", 20260))
        self.args: argparse.Namespace | None = None

    # ------------------------------------------------------------- to override
    def cases(self) -> list[Case]:
        raise NotImplementedError

    def execute(self, rd: RunDir, case: Case, kube: Kube) -> dict:
        raise NotImplementedError

    # ------------------------------------------------------------- CLI
    def main(self, argv: list[str] | None = None) -> int:
        ap = argparse.ArgumentParser(prog=self.name)
        ap.add_argument("--dry-run", action="store_true")
        ap.add_argument("--case", default=None, help="substring filter on case id")
        ap.add_argument("--runs", type=int, default=int(self.cfg.get("repetitions", 3)))
        ap.add_argument("--rerun", action="store_true", help="re-execute even if a valid run exists")
        ap.add_argument("--group", default=None, help="only this group (N/W/S/F/F-abl)")
        ap.add_argument("--flavor", choices=("stock", "fork"), default=None,
                        help="only cases needing this Knative flavor (make all-stock / all-fork)")
        self.args = a = ap.parse_args(argv)
        cs = [c for c in self.cases() if (not a.case or a.case in c.id) and (not a.group or c["group"] == a.group)
              and (not a.flavor or c["flavor"] == a.flavor)]
        # order: group by flavor (stock first, then fork) to minimise Knative switches,
        # randomised within flavor by fixed seed (spec §3).
        plan = []
        for flavor in ("stock", "fork"):
            fc = [c for c in cs if c["flavor"] == flavor]
            for r in range(a.runs):
                for c in run_order(fc, self.seed + r):
                    plan.append((c, f"r{r + 1:02d}"))
        if a.dry_run:
            print(f"[{self.name}] DRY RUN — {len(plan)} runs ({len(cs)} cases x {a.runs}); nothing executed")
            for c, rid in plan:
                print(f"  {c['flavor']:5s} {c.id:60s} {rid}")
            return 0
        update_status(self.name, "RUNNING", f"{len(plan)} planned runs")
        n_ok = n_bad = n_skip = 0
        for c, rid in plan:
            rd = RunDir(self.name, c.id, rid, {"experiment_config": self.cfg, "case": dict(c)}, self.seed)
            if rd.done() and not a.rerun:
                n_skip += 1
                continue
            ok = self._one(rd, c)
            n_ok += ok
            n_bad += (not ok)
        note = f"valid={n_ok} invalid/failed={n_bad} skipped(resume)={n_skip}"
        print(f"[{self.name}] {note}")
        update_status(self.name, "PARTIAL" if n_bad else "RUNNING", note + " — run `make analyze` to evaluate PASS")
        return 0 if n_bad == 0 else 2

    def _one(self, rd: RunDir, case: Case) -> bool:
        rd.start({"case_params": dict(case)})
        kube = Kube(rd.cmdlog)
        col = watcher = None
        try:
            rd.meta["cluster"] = kube.ensure_cluster(case["flavor"])
            kube.assert_no_leftovers()
            watcher = PodWatcher(rd.path / "events.jsonl")
            watcher.start()
            col = Collector(rd.path, interval_s=float(self.cfg.get("sample_interval_s", 1.0)))
            col.start()
            result = self.execute(rd, case, kube) or {}
            validity = result.pop("validity", "valid")
            reason = result.pop("invalid_reason", None)
            if col.samples == 0:
                validity, reason = "invalid", (reason or "") + " collector produced no samples"
            rd.finish(validity, reason, result=result, collector_samples=col.samples)
            return validity == "valid"
        except Exception as e:  # environment failure: keep raw data, mark invalid (spec §3)
            (rd.path / "logs" / "exception.txt").write_text(traceback.format_exc(), encoding="utf-8")
            rd.finish("invalid", f"{type(e).__name__}: {e}")
            print(f"[{self.name}] {rd.case}/{rd.run_id} INVALID: {e}", file=sys.stderr)
            return False
        finally:
            if col:
                col.stop()
            try:
                kube.save_state(rd.path / "state")
                kube.save_pod_logs(rd.path / "logs" / "pods")
            except Exception:
                pass
            if watcher:
                watcher.stop()
            kube.delete_run_resources()

    # ------------------------------------------------------------- helpers
    def deploy(self, rd: RunDir, kube: Kube, spec: manifests.GroupSpec, timeout: float = 900) -> dict:
        y, routing = manifests.build(spec)
        rd.meta["module_sha256"] = modules.ensure_apps(spec.apps) if spec.group != "N" else {}
        kube.dry_run_server(y)   # server-side validation (spec §2.4)
        kube.apply(y, rd.path / "manifests" / "ksvc.yaml")
        names = sorted({r["service"] for r in routing.values()})
        kube.wait_ksvc_ready(names, timeout=timeout)
        rd.meta["services"] = names
        rd.meta["group_spec"] = spec.to_dict()
        rd.meta["routing"] = routing
        (rd.path / "routing.json").write_text(json.dumps(routing, indent=2), encoding="utf-8")
        rd.save_meta()
        return routing

    @staticmethod
    def apps(n: int, kinds: list[str]) -> list[dict]:
        return [{"app_id": f"app{i:03d}", "kind": kinds[i % len(kinds)]} for i in range(n)]

    def group_spec(self, group: str, apps: list[dict], overrides: dict | None = None, label: str = "run") -> manifests.GroupSpec:
        g = dict(self.cfg["groups"])
        if overrides:
            merged = dict(g.get(group, {}))
            for k, v in overrides.items():
                merged[k] = {**merged.get(k, {}), **v} if isinstance(v, dict) else v
            g[group] = merged
        return manifests.from_config(group, apps, g, label)


def case(**kw: Any) -> Case:
    kw.setdefault("flavor", manifests.FLAVOR[kw["group"]])
    return Case(kw)

"""opt05 kernel/image re-check: app B latency (Exp07 metric) and WasmBox cgroup-setup breakdown per run.

Writes results/csv/opt05_kernel_recheck_runs.csv and _summary.csv. Also includes the formal Exp07 II/III A=0%
runs (kernel 7.0.0-1013) as a reference row group.
"""
from __future__ import annotations

import glob
import json
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
RAW = ROOT / "results" / "raw"
OUT = ROOT / "results" / "csv"


def one(req: Path, label: str) -> dict:
    d = pd.read_csv(req, low_memory=False)
    col = "app_id" if "app_id" in d else "app"
    b = d[(d[col] == "appB") & (d["correct"] == True)]  # noqa: E712
    m = json.loads((req.parent / "metadata.json").read_text())
    rec = {"case": label, "run_id": req.parent.name, "validity": m.get("validity"),
           "kernel": m.get("kernel", "7.0.0-1013-oracle" if label.startswith("exp07") else ""),
           "image": "opt" if "opt" in label else "formal",
           "cache_pool": bool(m.get("wasmbox_cache_pool", False)),
           "favordynmods": bool(m.get("host_cgroup2_favordynmods", False)),
           "n_b": len(b), "b_p50_ms": b["latency_ms"].median(), "b_p99_ms": b["latency_ms"].quantile(0.99)}
    if "wasmbox_breakdown" in d and b["wasmbox_breakdown"].notna().any():
        x = b["wasmbox_breakdown"].dropna().astype(str).str.split("|", expand=True).apply(pd.to_numeric, errors="coerce")
        rec.update(cgroup_setup_us_p50=x[1].median(), cgroup_setup_us_p99=x[1].quantile(0.99),
                   cgroup_release_us_p50=x[2].median())
    return rec


def main() -> int:
    rows = []
    for req in sorted(RAW.glob("opt05_kernel_recheck/*/r[0-9][0-9]/requests.csv")):
        rows.append(one(req, req.parent.parent.name))
    for sc in ("II", "III"):
        for req in sorted(RAW.glob(f"exp07_isolation/{sc}__A000/r[0-9][0-9]/requests.csv")):
            rows.append(one(req, f"exp07_formal__{sc}__A000"))
    if not rows:
        print("no opt05 data")
        return 1
    r = pd.DataFrame(rows)
    r = r[r["validity"] == "valid"]
    r.to_csv(OUT / "opt05_kernel_recheck_runs.csv", index=False)
    mets = [c for c in ["b_p50_ms", "b_p99_ms", "cgroup_setup_us_p50", "cgroup_setup_us_p99", "cgroup_release_us_p50"]
            if c in r]
    s = r.groupby("case")[mets].median()
    s["n_runs"] = r.groupby("case").size()
    s.reset_index().to_csv(OUT / "opt05_kernel_recheck_summary.csv", index=False)
    print(s.round(2).to_string())
    return 0


if __name__ == "__main__":
    sys.exit(main())

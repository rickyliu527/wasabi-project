"""Analysis helpers: read ONLY real raw results, compute run-level stats, plot, and
decide experiment status from evidence completeness (spec §13: PASS only with valid evidence;
a refuted hypothesis is still PASS)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Iterator

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
import pandas as pd  # noqa: E402

from . import stats  # noqa: E402
from .common import CSV, FIG, RAW, update_status  # noqa: E402

# dataviz reference palette, slots in fixed order (validated: scripts/validate_palette.js, light mode).
# Contrast WARN for slots 2-4 → relief: distinct markers per group + legend + CSV table for every figure.
GROUP_STYLE = {
    "N": {"color": "#257de0", "marker": "o", "label": "N native"},
    "W": {"color": "#f47230", "marker": "s", "label": "W independent Wasm"},
    "S": {"color": "#00b894", "marker": "^", "label": "S shared WasmBox"},
    "F": {"color": "#f2a600", "marker": "D", "label": "F full Wasabi"},
    "F-abl": {"color": "#ee7fac", "marker": "v", "label": "F-abl (CPU gate off)"},
    "S-fair": {"color": "#6a4ce2", "marker": "P", "label": "S-fair (equal-resource count limit)"},
}
TEXT, TEXT2, GRID = "#191919", "#666666", "#e6e6e6"


def style() -> None:
    plt.rcParams.update({
        "figure.dpi": 150, "savefig.dpi": 150, "font.size": 9, "axes.edgecolor": TEXT2, "axes.labelcolor": TEXT,
        "xtick.color": TEXT2, "ytick.color": TEXT2, "axes.grid": True, "grid.color": GRID, "grid.linewidth": 0.6,
        "axes.spines.top": False, "axes.spines.right": False, "lines.linewidth": 2, "lines.markersize": 6,
        "legend.frameon": False, "axes.titlesize": 10, "axes.titleweight": "bold"})


def save(fig, exp: str, name: str, note: str) -> Path:
    """PNG (150 dpi) + SVG; every figure carries a source/units footnote."""
    d = FIG / exp
    d.mkdir(parents=True, exist_ok=True)
    fig.text(0.01, 0.005, note, fontsize=6.5, color=TEXT2, ha="left", va="bottom")
    fig.tight_layout(rect=(0, 0.04, 1, 1))
    p = d / f"{name}.png"
    fig.savefig(p)
    fig.savefig(d / f"{name}.svg")
    plt.close(fig)
    return p


def runs(exp: str, valid_only: bool = True) -> Iterator[tuple[str, str, dict, Path]]:
    base = RAW / exp
    if not base.exists():
        return
    for mp in sorted(base.glob("*/*/metadata.json")):
        if ".attempt-" in mp.parent.name:
            continue
        md = json.loads(mp.read_text(encoding="utf-8"))
        if valid_only and md.get("validity") != "valid":
            continue
        yield md["case"], md["run_id"], md, mp.parent


def run_table(exp: str) -> pd.DataFrame:
    """All runs incl. invalid ones (never discard failed runs; spec §3)."""
    rows = []
    for case, rid, md, p in runs(exp, valid_only=False):
        rows.append({"case": case, "run_id": rid, "validity": md.get("validity"),
                     "invalid_reason": md.get("invalid_reason"), "start": md.get("start"), "end": md.get("end"),
                     "path": str(p)})
    return pd.DataFrame(rows)


def request_runs(exp: str, measured_name: str = "requests.csv") -> pd.DataFrame:
    """One row per valid run with run-level summary of the measured requests.csv."""
    rows = []
    for case, rid, md, p in runs(exp):
        f = p / measured_name
        if not f.exists():
            continue
        df = stats.load_requests(f)
        dur = md.get("case_params", {}).get("measure_s")
        s = stats.run_summary(df, duration_s=dur)
        rows.append({"case": case, "run_id": rid, **md.get("case_params", {}), **s})
    return pd.DataFrame(rows)


def aggregate(df: pd.DataFrame, by: list[str], metrics: list[str]) -> pd.DataFrame:
    out = []
    for key, g in df.groupby(by, dropna=False):
        key = key if isinstance(key, tuple) else (key,)
        rec = dict(zip(by, key))
        for m in metrics:
            a = stats.across_runs(g[m].tolist())
            rec.update({f"{m}_median": a["median"], f"{m}_q1": a["q1"], f"{m}_q3": a["q3"],
                        f"{m}_ci_lo": a["ci_lo"], f"{m}_ci_hi": a["ci_hi"]})
        rec["n_runs"] = len(g)
        out.append(rec)
    return pd.DataFrame(out)


def write_csv(df: pd.DataFrame, name: str) -> Path:
    CSV.mkdir(parents=True, exist_ok=True)
    p = CSV / f"{name}.csv"
    df.to_csv(p, index=False, na_rep="NA")
    return p


def decide_status(exp: str, expected_cases: list[str], repetitions: int, extra_ok: bool = True,
                  extra_note: str = "") -> str:
    rt = run_table(exp)
    if rt.empty:
        blockers = Path(__file__).resolve().parents[2] / "docs" / "blockers.md"
        status = "BLOCKED" if blockers.exists() and exp in blockers.read_text(encoding="utf-8") else "NOT_RUN"
        update_status(exp, status, "no raw runs found" + (f"; {extra_note}" if extra_note else ""))
        return status
    valid = rt[rt["validity"] == "valid"].groupby("case").size()
    missing = [c for c in expected_cases if valid.get(c, 0) < repetitions]
    if not missing and extra_ok:
        status, note = "PASS", f"all {len(expected_cases)} cases have >= {repetitions} valid runs"
    elif valid.sum() == 0:
        status, note = "FAILED", f"{len(rt)} runs, none valid"
    else:
        status, note = "PARTIAL", f"{len(missing)}/{len(expected_cases)} cases lack valid runs: {missing[:6]}"
    update_status(exp, status, note + (f"; {extra_note}" if extra_note else ""))
    return status

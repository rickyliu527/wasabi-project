"""Run-level statistics (spec §3, §12).

* Latency quantiles are computed per run over SUCCESSFUL requests; failure,
  drop and timeout ratios over ALL offered requests.
* Across runs we report the median and IQR of the per-run quantiles and a
  bootstrap CI that resamples RUNS (not requests). We never average P99s and
  call it a pooled P99; `pooled_quantile` is provided separately and labelled.
"""
from __future__ import annotations

import math
from typing import Iterable, Sequence

import numpy as np
import pandas as pd

NA = float("nan")


def quantiles(x: Sequence[float], qs=(0.5, 0.95, 0.99)) -> dict[str, float]:
    a = np.asarray([v for v in x if v is not None and not (isinstance(v, float) and math.isnan(v))], dtype=float)
    if a.size == 0:
        return {f"p{int(q * 100)}": NA for q in qs}
    return {f"p{int(q * 100)}": float(np.quantile(a, q, method="linear")) for q in qs}


def load_requests(path) -> pd.DataFrame:
    df = pd.read_csv(path, na_values=["NA"], keep_default_na=True)
    for c in ("latency_ms", "scheduled_ms", "send_ms", "finish_ms"):
        if c in df:
            df[c] = pd.to_numeric(df[c], errors="coerce")
    df["correct"] = df["correct"].astype(str).str.lower().eq("true")
    df["error"] = df["error"].fillna("").astype(str)
    return df


def run_summary(df: pd.DataFrame, duration_s: float | None = None) -> dict:
    """Per-run metrics with the request conservation identity."""
    offered = len(df)
    dropped = int(df["error"].str.startswith("dropped:").sum())
    timeouts = int((df["error"] == "timeout").sum())
    transport = int(df["error"].str.startswith("transport:").sum())
    http_err = int(df["http_status"].notna().sum() - (df["http_status"] == 200).sum()) if "http_status" in df else 0
    ok = df[df["correct"]]
    wrong = int(((df.get("http_status") == 200) & ~df["correct"]).sum()) if "http_status" in df else 0
    q = quantiles(ok["latency_ms"].tolist())
    if duration_s is None and offered:
        duration_s = max((df["scheduled_ms"].max() - df["scheduled_ms"].min()) / 1000.0, 1e-9)
    out = {"offered": offered, "sent": offered - dropped, "dropped": dropped, "timeouts": timeouts,
           "transport_errors": transport, "http_errors": http_err, "wrong_output": wrong, "correct": len(ok),
           "success_rate": len(ok) / offered if offered else NA,
           "failure_rate": (offered - len(ok)) / offered if offered else NA,
           "drop_rate": dropped / offered if offered else NA,
           "goodput_rps": len(ok) / duration_s if duration_s else NA,
           "offered_rps": offered / duration_s if duration_s else NA, **q}
    out["conservation_ok"] = (out["sent"] == offered - dropped and
                              out["sent"] == len(ok) + wrong + http_err + timeouts + transport)
    return out


def across_runs(values: Iterable[float], n_boot: int = 2000, seed: int = 0) -> dict:
    v = np.asarray([x for x in values if x is not None and not math.isnan(x)], dtype=float)
    if v.size == 0:
        return {"n_runs": 0, "median": NA, "q1": NA, "q3": NA, "ci_lo": NA, "ci_hi": NA, "ci_note": "no data"}
    rng = np.random.default_rng(seed)
    res = {"n_runs": int(v.size), "median": float(np.median(v)), "q1": float(np.quantile(v, 0.25)),
           "q3": float(np.quantile(v, 0.75)), "min": float(v.min()), "max": float(v.max())}
    if v.size >= 2:
        boots = np.median(rng.choice(v, size=(n_boot, v.size), replace=True), axis=1)
        res.update(ci_lo=float(np.quantile(boots, 0.025)), ci_hi=float(np.quantile(boots, 0.975)),
                   ci_note="bootstrap over runs" + (" (n<5: CI unreliable)" if v.size < 5 else ""))
    else:
        res.update(ci_lo=NA, ci_hi=NA, ci_note="single run: no CI")
    return res


def pooled_quantile(dfs: list[pd.DataFrame], q: float = 0.99) -> float:
    """Explicitly *pooled* quantile over successful requests of several runs."""
    lat = pd.concat([d.loc[d["correct"], "latency_ms"] for d in dfs]) if dfs else pd.Series(dtype=float)
    return float(lat.quantile(q)) if len(lat) else NA


def ratio(baseline: float, wasabi: float) -> float:
    """Improvement factor baseline / wasabi; NA when undefined (spec §3)."""
    if wasabi is None or baseline is None or wasabi == 0 or math.isnan(wasabi) or math.isnan(baseline):
        return NA
    return baseline / wasabi


def saving(baseline: float, wasabi: float) -> float:
    if baseline is None or baseline == 0 or math.isnan(baseline) or wasabi is None or math.isnan(wasabi):
        return NA
    return 1.0 - wasabi / baseline


def integrate(ts: Sequence[float], values: Sequence[float]) -> float:
    """sum(value * interval) using the interval to the next sample (left Riemann);
    duplicate timestamps are collapsed (last value wins), NaNs contribute 0."""
    if len(ts) == 0:
        return 0.0
    s = pd.Series(list(values), index=list(ts), dtype=float)
    s = s[~s.index.duplicated(keep="last")].sort_index()
    t = s.index.to_numpy(dtype=float)
    v = np.nan_to_num(s.to_numpy(dtype=float))
    if t.size < 2:
        return 0.0
    return float(np.sum(v[:-1] * np.diff(t)))


def ecdf(x: Sequence[float]) -> tuple[np.ndarray, np.ndarray]:
    a = np.sort(np.asarray([v for v in x if not math.isnan(v)], dtype=float))
    return a, (np.arange(1, a.size + 1) / a.size) if a.size else np.array([])

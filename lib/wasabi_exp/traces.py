"""Trace generation (Exp08 §11) and schedule helpers used by all experiments.

Trace row: timestamp_ms,app_id,workload,input_id,memory_request,cpu_quota
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
from pathlib import Path

import numpy as np
import pandas as pd

TRACE_COLS = ["timestamp_ms", "app_id", "workload", "input_id", "memory_request", "cpu_quota"]


# --------------------------------------------------------------- arrival helpers
def constant_arrivals(rate_rps: float, duration_s: float, start_ms: float = 0.0) -> np.ndarray:
    """Deterministic evenly spaced arrivals (constant-arrival-rate, like k6)."""
    if rate_rps <= 0 or duration_s <= 0:
        return np.array([])
    n = int(round(rate_rps * duration_s))
    return start_ms + (np.arange(n) + 0.5) * (1000.0 / rate_rps)


def piecewise_arrivals(phases: list[tuple[float, float]]) -> np.ndarray:
    """phases = [(duration_s, rps), ...] → concatenated constant arrivals."""
    out, t = [], 0.0
    for dur, rps in phases:
        out.append(constant_arrivals(rps, dur, t))
        t += dur * 1000.0
    return np.concatenate(out) if out else np.array([])


def split_round_robin(times_ms: np.ndarray, apps: list[str]) -> list[tuple[float, str]]:
    return [(float(t), apps[i % len(apps)]) for i, t in enumerate(times_ms)]


# --------------------------------------------------------------- Exp08 synthetic
def per_app_burst_rate(cycle_s: float, burst_s: float, high: float, low: float, phase_s: float,
                       duration_s: float, bin_s: float = 1.0) -> np.ndarray:
    """Rate per bin for one app: high during [phase, phase+burst) mod cycle, low otherwise."""
    nb = int(round(duration_s / bin_s))
    t = (np.arange(nb) + 0.5) * bin_s
    in_burst = ((t - phase_s) % cycle_s) < burst_s
    return np.where(in_burst, high, low)


def rates_to_arrivals(rate_per_bin: np.ndarray, bin_s: float, target_count: int, rng: np.random.Generator) -> np.ndarray:
    """Turn a per-bin rate shape into EXACTLY `target_count` arrivals (systematic rounding of the
    cumulative expected count with a seeded offset, uniform jitter inside a bin). Guarantees equal
    per-app request counts across patterns (spec Exp08 step 1, boundary correction) and spreads
    fractional remainders evenly over time. (A largest-remainder scheme was used first; with equal
    remainders its stable tie-break starved the LAST bins — caught in the trace-validation figure,
    regression test: tests/test_lib.py::test_rates_to_arrivals_no_tail_starvation.)"""
    w = rate_per_bin * bin_s
    if w.sum() <= 0 or target_count <= 0:
        return np.array([])
    exact = w / w.sum() * target_count
    u0 = rng.random()
    cum = np.floor(np.cumsum(exact) + u0 + 1e-9)
    base = np.diff(np.concatenate([[np.floor(u0)], cum])).astype(int)
    base[-1] += target_count - base.sum()          # guard against float drift (|adj| <= 1)
    out = []
    for b, k in enumerate(base):
        if k:
            out.append((b + np.sort(rng.random(k))) * bin_s * 1000.0)
    return np.sort(np.concatenate(out)) if out else np.array([])


def synthetic_pattern(pattern: str, n_apps: int, duration_s: float, mean_rps_per_app: float,
                      burst_ratio: float, cycle_s: float, burst_s: float, seed: int) -> dict[str, np.ndarray]:
    """pattern ∈ {uniform, independent, correlated}. Same per-app count & mean RPS for all.
    burst_ratio = high/low rate. Low/high derived so the cycle mean equals mean_rps_per_app."""
    rng = np.random.default_rng(seed)
    count = int(round(mean_rps_per_app * duration_s))
    duty = burst_s / cycle_s
    low = mean_rps_per_app / (duty * burst_ratio + (1 - duty))
    high = low * burst_ratio
    apps = {}
    phases_rng = np.random.default_rng(seed + 1)
    for i in range(n_apps):
        if pattern == "uniform":
            rate = np.full(int(round(duration_s)), mean_rps_per_app)
        elif pattern == "independent":
            rate = per_app_burst_rate(cycle_s, burst_s, high, low, float(phases_rng.uniform(0, cycle_s)), duration_s)
        elif pattern == "correlated":
            rate = per_app_burst_rate(cycle_s, burst_s, high, low, 0.0, duration_s)
        else:
            raise ValueError(pattern)
        apps[f"app{i:03d}"] = rates_to_arrivals(rate, 1.0, count, rng)
    return apps


# --------------------------------------------------------------- Azure 2019
def azure_select(inv_csv: Path, hashapps: list[str] | None, n_apps: int, start_min: int, window_min: int,
                 seed: int, min_total: int = 1) -> tuple[pd.DataFrame, dict]:
    """Aggregate per-function minute counts to per-app counts for minutes
    [start_min, start_min+window_min) of one day file, then deterministically choose
    `n_apps` apps with activity in the window (preferring the authors' HashApp list).
    Missing minutes in the dataset are zero-filled ONLY because the dataset defines
    columns 1..1440 for every row (no gaps exist); rows with NaN are dropped and counted."""
    cols = [str(m) for m in range(start_min + 1, start_min + window_min + 1)]  # minute columns are 1-based
    df = pd.read_csv(inv_csv, usecols=["HashOwner", "HashApp", "HashFunction", "Trigger"] + cols)
    n_rows, n_nan = len(df), int(df[cols].isna().any(axis=1).sum())
    df = df.dropna(subset=cols)
    per_app = df.groupby("HashApp")[cols].sum()
    active = per_app[per_app.sum(axis=1) >= min_total]
    # need activity spread: at least 25% of minutes non-zero (usable continuous series)
    active = active[(active > 0).sum(axis=1) >= max(1, window_min // 4)]
    pool = [h for h in (hashapps or []) if h in active.index]
    rng = np.random.default_rng(seed)
    src = "authors_hashapp_list"
    if len(pool) < n_apps:
        extra = sorted(set(active.index) - set(pool))
        rng.shuffle(extra)
        pool = pool + extra[: n_apps - len(pool)]
        src = "authors_list+random_active_fill"
    pool = sorted(pool)
    rng.shuffle(pool)
    chosen = sorted(pool[:n_apps])
    info = {"rows_total": n_rows, "rows_with_nan_dropped": n_nan, "apps_active_in_window": int(len(active)),
            "selection_source": src, "chosen": chosen}
    return per_app.loc[chosen], info


def minute_counts_to_arrivals(counts: pd.DataFrame, scale: float, seed: int) -> dict[str, np.ndarray]:
    """Reconstructed arrivals: each minute's (scaled, rounded) count spread with uniform
    jitter inside that minute. NOT original ms timestamps (dataset is per-minute)."""
    rng = np.random.default_rng(seed)
    out = {}
    for i, (h, row) in enumerate(counts.iterrows()):
        ts = []
        for m, c in enumerate(row.to_numpy(dtype=float)):
            k = int(np.floor(c * scale + rng.random()))  # unbiased stochastic rounding, seeded
            if k > 0:
                ts.append((m + np.sort(rng.random(k))) * 60_000.0)
        out[f"az{i:03d}"] = np.sort(np.concatenate(ts)) if ts else np.array([])
    return out


# --------------------------------------------------------------- trace I/O + validation
def assign_workloads(apps: list[str], mix: list[dict], seed: int) -> dict[str, dict]:
    """Deterministic app→class map following mix weights [{class, weight}]."""
    rng = np.random.default_rng(seed)
    w = np.array([m["weight"] for m in mix], dtype=float)
    counts = np.floor(w / w.sum() * len(apps)).astype(int)
    counts[: len(apps) - counts.sum()] += 1
    classes = [m["class"] for m, c in zip(mix, counts) for _ in range(c)]
    rng.shuffle(classes)
    return {a: {"class": c} for a, c in zip(sorted(apps), classes)}


def write_trace(path: Path, arrivals: dict[str, np.ndarray], app_class: dict[str, dict], classes: dict) -> int:
    rows = []
    for a, ts in arrivals.items():
        c = classes[app_class[a]["class"]]
        for t in ts:
            rows.append((round(float(t), 3), a, app_class[a]["class"], c["input"], c["memory_request"], c["cpu_quota"]))
    rows.sort()
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")  # LF on every OS: trace sha256 must not depend on platform
        w.writerow(TRACE_COLS)
        w.writerows(rows)
    return len(rows)


def trace_stats(trace: pd.DataFrame, bin_s: float, duration_s: float) -> dict:
    nb = int(math.ceil(duration_s / bin_s))
    trace = trace.copy()
    trace["bin"] = np.minimum((trace["timestamp_ms"] // (bin_s * 1000)).astype(int), nb - 1)
    m = trace.pivot_table(index="bin", columns="app_id", values="timestamp_ms", aggfunc="count", fill_value=0)
    m = m.reindex(range(nb), fill_value=0)
    agg = m.sum(axis=1)
    corr = m.corr(method="pearson")  # constant columns → NaN (reported as NA)
    iu = np.triu_indices(len(corr), k=1)
    pair = corr.to_numpy()[iu]
    mean = float(agg.mean())
    return {
        "bin_s": bin_s, "n_apps": int(m.shape[1]), "total": int(len(trace)),
        "per_app_total": {k: int(v) for k, v in m.sum().items()},
        "aggregate_mean_rps": mean / bin_s, "aggregate_peak_rps": float(agg.max()) / bin_s,
        "sum_of_app_peaks_rps": float(m.max().sum()) / bin_s,
        "peak_multiplexing_gain": float(m.max().sum() / agg.max()) if agg.max() > 0 else float("nan"),
        "aggregate_cv": float(agg.std(ddof=0) / mean) if mean > 0 else float("nan"),
        "pairwise_pearson_mean": float(np.nanmean(pair)) if pair.size and not np.all(np.isnan(pair)) else float("nan"),
        "pairwise_pearson_na_pairs": int(np.isnan(pair).sum()),
    }


def file_sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()

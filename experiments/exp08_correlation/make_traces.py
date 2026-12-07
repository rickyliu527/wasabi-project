"""Build & validate Exp08 traces → experiments/exp08_correlation/traces/*.csv + trace_metadata.json
Deterministic (fixed seed). Re-running reproduces byte-identical traces.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from wasabi_exp import traces  # noqa: E402
from wasabi_exp.common import load_yaml, now_iso  # noqa: E402


def main() -> int:
    cfg = load_yaml(HERE / "config.yaml")
    classes = load_yaml(ROOT / "workloads" / "inputs.yaml")["classes"]
    out = HERE / "traces"
    out.mkdir(exist_ok=True)
    n, dur, seed, sy = cfg["n_apps"], cfg["duration_s"], cfg["seed"], cfg["synthetic"]
    meta = {"generated": now_iso(), "seed": seed, "n_apps": n, "duration_s": dur, "columns": traces.TRACE_COLS,
            "workload_mix": cfg["workload_mix"], "patterns": {}}
    for pat in ("uniform", "independent", "correlated"):
        arr = traces.synthetic_pattern(pat, n, dur, sy["mean_rps_per_app"], sy["burst_ratio"], sy["cycle_s"],
                                       sy["burst_s"], seed)
        amap = traces.assign_workloads(list(arr), cfg["workload_mix"], seed)
        p = out / f"{pat}.csv"
        cnt = traces.write_trace(p, arr, amap, classes)
        df = pd.read_csv(p)
        meta["patterns"][pat] = {"file": p.name, "sha256": traces.file_sha256(p), "requests": cnt,
                                 "app_class": {k: v["class"] for k, v in amap.items()},
                                 "stats_1s": traces.trace_stats(df, cfg["bins"]["synthetic_s"], dur),
                                 "stats_60s": traces.trace_stats(df, cfg["bins"]["azure_compare_s"], dur),
                                 "source": "synthetic", "params": sy}

    # ---- Azure Functions 2019 (real trace; per-minute counts → reconstructed arrivals)
    az = cfg["azure"]
    day = ROOT / az["dataset_dir"] / az["day_file"]
    try:
        hashapps = pd.read_csv(ROOT / az["hashapp_list"])["HashApp"].tolist()
        counts, info = traces.azure_select(day, hashapps, n, az["start_minute"], az["window_minutes"], seed,
                                           az["min_total_invocations"])
        target_total = n * sy["mean_rps_per_app"] * dur
        raw_total = float(counts.to_numpy().sum())
        scale = min(az["max_scale"], target_total / raw_total) if raw_total > 0 else 0.0
        arr = traces.minute_counts_to_arrivals(counts, scale, seed)
        amap = traces.assign_workloads(list(arr), cfg["workload_mix"], seed)
        p = out / "azure.csv"
        cnt = traces.write_trace(p, arr, amap, classes)
        df = pd.read_csv(p)
        archive = ROOT / "data" / "azure2019" / "SHA256SUMS.txt"
        meta["patterns"]["azure"] = {
            "file": p.name, "sha256": traces.file_sha256(p), "requests": cnt,
            "source": "Azure Functions Trace 2019 (CC-BY), invocations_per_function_md (per-minute counts)",
            "download_url": (ROOT / "data" / "azure2019" / "SOURCE_URL.txt").read_text().splitlines()[0],
            "archive_sha256": archive.read_text().split()[0] if archive.exists() else "NA",
            "day_file": az["day_file"], "day_file_sha256": traces.file_sha256(day),
            "window_minutes": [az["start_minute"], az["start_minute"] + az["window_minutes"]],
            "granularity": "60 s counts; arrivals reconstructed with seeded uniform jitter inside each minute "
                           "(NOT original millisecond timestamps)",
            "aggregation": "functions summed per HashApp", "scale_factor": scale,
            "raw_invocations_in_window": raw_total, "selection": info,
            "app_map": {f"az{i:03d}": h for i, h in enumerate(counts.index)},
            "app_class": {k: v["class"] for k, v in amap.items()},
            "cleaning": "rows with NaN in the window dropped (count recorded); no zero-imputation of missing minutes",
            "stats_1s": traces.trace_stats(df, cfg["bins"]["synthetic_s"], dur),
            "stats_60s": traces.trace_stats(df, cfg["bins"]["azure_compare_s"], dur)}
    except FileNotFoundError as e:
        meta["patterns"]["azure"] = {"status": "BLOCKED", "reason": f"dataset not available: {e}"}
    (HERE / "trace_metadata.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    for k, v in meta["patterns"].items():
        s = v.get("stats_1s", {})
        print(f"{k:12s} requests={v.get('requests')} agg_mean={s.get('aggregate_mean_rps', 0):.1f} "
              f"agg_peak={s.get('aggregate_peak_rps', 0):.0f} sum_peaks={s.get('sum_of_app_peaks_rps', 0):.0f} "
              f"cv={s.get('aggregate_cv', float('nan')):.3f} pearson={s.get('pairwise_pearson_mean', float('nan')):.3f}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

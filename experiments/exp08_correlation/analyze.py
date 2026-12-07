"""Exp08 analysis → results/csv/correlation.csv, correlation_traces.csv, figures/exp08_correlation/*

Trace validation figures are produced from the traces themselves (real inputs, available before any
cluster run); serving results only from raw runs."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parents[1] / "lib"))
from wasabi_exp import analysis as A, stats  # noqa: E402

EXP = "exp08_correlation"


def trace_figures(meta: dict, cfg: dict) -> None:
    import matplotlib.pyplot as plt
    A.style()
    rows = []
    pats = [p for p in cfg["patterns"] if meta["patterns"].get(p, {}).get("file")]
    fig, axes = plt.subplots(len(pats), 1, figsize=(9, 2.0 * len(pats)), sharex=True, squeeze=False)
    for ax, pat in zip(axes[:, 0], pats):
        pm = meta["patterns"][pat]
        t = pd.read_csv(HERE / "traces" / pm["file"])
        t["sec"] = (t.timestamp_ms // 1000).astype(int)
        m = t.pivot_table(index="sec", columns="app_id", values="timestamp_ms", aggfunc="count", fill_value=0)
        m = m.reindex(range(cfg["duration_s"]), fill_value=0)
        for col in m.columns[:5]:
            ax.plot(m.index, m[col], color="#c8c8c8", lw=0.6)
        ax.plot(m.index, m.sum(axis=1), color="#257de0", lw=1.4, label="aggregate")
        s = pm["stats_1s"]
        ax.set_title(f"{pat}: aggregate CV={s['aggregate_cv']:.2f}, mean Pearson="
                     f"{s['pairwise_pearson_mean'] if s['pairwise_pearson_mean'] == s['pairwise_pearson_mean'] else float('nan'):.2f}, "
                     f"Σpeaks/peak={s['peak_multiplexing_gain']:.2f}", fontsize=8)
        ax.set_ylabel("req/s")
        rows.append({"pattern": pat, **{k: v for k, v in s.items() if not isinstance(v, dict)},
                     **{f"60s_{k}": v for k, v in pm["stats_60s"].items() if not isinstance(v, dict)},
                     "requests": pm["requests"], "sha256": pm["sha256"]})
    axes[0, 0].legend(fontsize=7)
    axes[-1, 0].set_xlabel("seconds (grey: 5 individual apps; blue: aggregate of 20)")
    A.save(fig, EXP, "trace_validation", "Exp08 traces (1 s bins); azure = Azure Functions 2019 per-minute counts "
                                         "reconstructed with seeded jitter; source experiments/exp08_correlation/trace_metadata.json")
    A.write_csv(pd.DataFrame(rows), "correlation_traces")


def main() -> int:
    sys.path.insert(0, str(HERE))
    from run import Exp08
    exp = Exp08()
    meta = json.loads((HERE / "trace_metadata.json").read_text())
    trace_figures(meta, exp.cfg)
    rows = []
    for case, rid, md, p in A.runs(EXP):
        cp = md["case_params"]
        df = stats.load_requests(p / "requests.csv")
        s = stats.run_summary(df, exp.cfg["duration_s"])
        res = pd.read_csv(p / "resources.csv", na_values=["NA"])
        pod = res[res.container == "POD"].groupby("timestamp").agg(cpu=("requested_cpu_cores", "sum"),
                                                                    mem=("requested_memory_mib", "sum"),
                                                                    pods=("pod_uid", "nunique")).reset_index()
        ev = [json.loads(l) for l in open(p / "events.jsonl")] if (p / "events.jsonl").exists() else []
        tm = meta["patterns"][cp["pattern"]]["stats_1s"]
        rows.append({"group": cp["group"], "pattern": cp["pattern"], "run_id": rid, **s,
                     "cpu_core_seconds_alloc": stats.integrate(pod.timestamp, pod.cpu),
                     "mem_mib_seconds_alloc": stats.integrate(pod.timestamp, pod.mem),
                     "peak_pods": pod.pods.max(), "pod_creations": len({e["uid"] for e in ev if e.get("uid")}),
                     "aggregate_cv": tm["aggregate_cv"], "pairwise_pearson": tm["pairwise_pearson_mean"],
                     "peak_multiplexing_gain": tm["peak_multiplexing_gain"]})
    df = pd.DataFrame(rows)
    if df.empty:
        print(f"[{EXP}] no valid serving runs (trace validation written)")
        A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"],
                        extra_note="traces generated & validated (incl. Azure); serving runs pending")
        return 0
    A.write_csv(df, "correlation")
    agg = A.aggregate(df, ["group", "pattern"], ["mem_mib_seconds_alloc", "cpu_core_seconds_alloc", "p99", "failure_rate"])
    for base in ("N", "W"):
        for g in ("S", "F"):
            for pat in agg.pattern.unique():
                b = agg[(agg.group == base) & (agg.pattern == pat)]["mem_mib_seconds_alloc_median"]
                w = agg[(agg.group == g) & (agg.pattern == pat)]["mem_mib_seconds_alloc_median"]
                if len(b) and len(w):
                    agg.loc[(agg.group == g) & (agg.pattern == pat), f"mem_saving_vs_{base}"] = stats.saving(b.iloc[0], w.iloc[0])
    A.write_csv(agg, "correlation_summary")
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, 2, figsize=(10, 3.3))
    tr = pd.DataFrame([{"pattern": k, "cv": v["stats_1s"]["aggregate_cv"]} for k, v in meta["patterns"].items()
                       if "stats_1s" in v])
    for g in ["S", "F"]:
        col = "mem_saving_vs_N"
        if col not in agg:
            continue
        d = agg[agg.group == g].merge(tr, on="pattern")
        st = A.GROUP_STYLE[g]
        axes[0].scatter(d.cv, d[col], color=st["color"], marker=st["marker"], label=f"{st['label']} vs N", s=40)
        for _, r in d.iterrows():
            axes[0].annotate(r.pattern, (r.cv, r[col]), fontsize=6, color=A.TEXT2, xytext=(3, 3), textcoords="offset points")
    axes[0].set_xlabel("Aggregate CV of trace (1 s bins)"); axes[0].set_ylabel("Memory-allocation saving vs N")
    axes[0].legend(fontsize=7)
    for g in ["N", "W", "S", "F"]:
        d = agg[agg.group == g]
        st = A.GROUP_STYLE[g]
        axes[1].plot(range(len(d)), d.p99_median, color=st["color"], marker=st["marker"], label=st["label"])
        axes[1].set_xticks(range(len(d)), d.pattern, fontsize=7)
    axes[1].set_yscale("log"); axes[1].set_ylabel("P99 (ms)")
    A.save(fig, EXP, "saving_vs_correlation", "Exp08; savings = 1 - group/baseline of MiB·s allocation integral; "
                                              "source results/csv/correlation_summary.csv")
    A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Exp03 analysis → results/csv/throughput.csv (+summary), figures/exp03_throughput/*"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import analysis as A, stats  # noqa: E402

EXP = "exp03_throughput"


def main() -> int:
    sys.path.insert(0, str(Path(__file__).parent))
    from run import Exp03
    exp = Exp03()
    rows = []
    for case, rid, md, p in A.runs(EXP):
        cp = md["case_params"]
        df = stats.load_requests(p / "requests.csv")
        s = stats.run_summary(df, exp.cfg["measure_s"])
        res = pd.read_csv(p / "resources.csv", na_values=["NA"])
        t0, t1 = md.get("measure_window_unix", [res.timestamp.min(), res.timestamp.max()])
        w = res[(res.timestamp >= t0) & (res.timestamp <= t1)]
        pod = w[w.container == "POD"].groupby("timestamp")
        cpu = pod["cpu_usage_cores"].sum().median()
        lim = pod["limit_cpu_cores"].sum().median()
        thr = w[w.container == "POD"].groupby("pod_uid")["cpu_throttled_seconds"].agg(lambda x: x.max() - x.min()).sum()
        rows.append({"group": cp["group"], "workload": cp["workload"], "offered_rps_cfg": cp["rps"], "run_id": rid,
                     **s, "cpu_cores_used": cpu, "cpu_limit_cores": lim,
                     "cpu_utilization": cpu / lim if lim else float("nan"), "throttled_s": thr,
                     "goodput_per_core": s["goodput_rps"] / lim if lim else float("nan"),
                     "max_send_lag_ms": md.get("result", {}).get("loadgen", {}).get("max_send_lag_ms")})
    df = pd.DataFrame(rows)
    if df.empty:
        print(f"[{EXP}] no valid raw data")
        A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
        return 0
    A.write_csv(df, "throughput")
    mets = ["goodput_rps", "p50", "p95", "p99", "failure_rate", "drop_rate", "cpu_utilization", "goodput_per_core"]
    agg = A.aggregate(df, ["group", "workload", "offered_rps_cfg"], mets)
    slo = exp.cfg["slo"]
    # saturation (pre-registered): first offered point where goodput < 0.9*offered OR SLO violated
    agg["saturated"] = (agg["goodput_rps_median"] < 0.9 * agg["offered_rps_cfg"]) | \
                       (agg["p99_median"] > slo["p99_ms"]) | (agg["failure_rate_median"] > 1 - slo["success_rate"])
    A.write_csv(agg, "throughput_summary")
    A.style()
    import matplotlib.pyplot as plt
    for wl in sorted(agg.workload.unique()):
        fig, axes = plt.subplots(1, 4, figsize=(13, 3.3))
        for g in ["N", "W", "S", "F"]:
            d = agg[(agg.group == g) & (agg.workload == wl)].sort_values("offered_rps_cfg")
            if d.empty:
                continue
            st = A.GROUP_STYLE[g]
            kw = dict(color=st["color"], marker=st["marker"], label=st["label"])
            axes[0].plot(d.offered_rps_cfg, d.goodput_rps_median, **kw)
            axes[1].plot(d.offered_rps_cfg, d.p99_median, **kw)
            axes[2].plot(d.offered_rps_cfg, d.cpu_utilization_median, **kw)
            axes[3].plot(d.offered_rps_cfg, d.failure_rate_median, **kw)
        mx = agg.offered_rps_cfg.max()
        axes[0].plot([0, mx], [0, mx], color="#9c9c9c", lw=1, ls="--", label="goodput = offered")
        axes[1].axhline(slo["p99_ms"], color="#9c9c9c", lw=1, ls="--", label=f"SLO {slo['p99_ms']} ms")
        for ax, (t, y) in zip(axes, [("Goodput", "req/s"), ("P99 latency (successful)", "ms (log)"),
                                     ("CPU utilisation of limit", "fraction"), ("Failure+drop rate (all offered)", "fraction")]):
            ax.set_title(t); ax.set_ylabel(y); ax.set_xlabel("Offered RPS"); ax.set_xscale("log")
        axes[1].set_yscale("log")
        axes[0].legend(fontsize=6.5)
        A.save(fig, EXP, f"throughput_{wl}", f"Exp03 {wl}; 4 cores/4 GiB incl. sidecars; 10 apps; median of "
                                             f"{exp.cfg['repetitions']} runs; source results/csv/throughput_summary.csv")
    A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

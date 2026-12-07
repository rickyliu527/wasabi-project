"""Exp06 analysis → results/csv/overbooking.csv (+summary), figures/exp06_overbooking/*"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import analysis as A, stats  # noqa: E402

EXP = "exp06_overbooking"


def main() -> int:
    sys.path.insert(0, str(Path(__file__).parent))
    from run import Exp06
    exp = Exp06()
    rows, dyn = [], []
    for case, rid, md, p in A.runs(EXP, valid_only=False):        # partial safety-stop runs are reported too
        if md.get("validity") not in ("valid", "partial_safety_stop"):
            continue
        cp = md["case_params"]
        df = stats.load_requests(p / "requests.csv")
        s = stats.run_summary(df, exp.cfg["measure_s"])
        res = pd.read_csv(p / "resources.csv", na_values=["NA"])
        user = res[~res.container.isin(["POD", "queue-proxy"])]
        q = pd.DataFrame([json.loads(l) for l in open(p / "queue.jsonl") if '"capacity_units"' in l])
        rows.append({"policy": cp["policy"], "ratio": cp["ratio"], "scenario": cp["scenario"], "depth": cp["depth"],
                     "run_id": rid, "validity": md["validity"], **s,
                     "rejected_503": int((df["http_status"] == 503).sum()),
                     "wasm_traps_500": int((df["http_status"] == 500).sum()),
                     "oom_kills": (user["oom_kill_count"].max() - user["oom_kill_count"].min()) if len(user) else np.nan,
                     "memory_peak_mib": user["memory_peak_mib"].max(), "memory_current_max_mib": user["memory_current_mib"].max(),
                     "mean_running_units": q["running_units"].mean() if not q.empty else np.nan,
                     "mean_capacity_units": q["capacity_units"].mean() if not q.empty else np.nan,
                     "safety_stop": md.get("result", {}).get("safety_stop", {}).get("stopped")})
        if cp["policy"] == "dynamic" and (p / "policy_decisions.jsonl").exists():
            for l in open(p / "policy_decisions.jsonl"):
                dyn.append({"scenario": cp["scenario"], "run_id": rid, **json.loads(l)})
    df = pd.DataFrame(rows)
    if df.empty:
        print(f"[{EXP}] no raw data")
        A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
        return 0
    A.write_csv(df, "overbooking")
    if dyn:
        A.write_csv(pd.DataFrame(dyn), "overbooking_dynamic_decisions")
    agg = A.aggregate(df, ["policy", "ratio", "scenario", "depth"], ["goodput_rps", "p99", "failure_rate", "oom_kills",
                                                                     "memory_peak_mib"])
    slo = exp.cfg["slo"]
    agg["slo_ok"] = (agg["p99_median"] <= slo["p99_ms"]) & (agg["failure_rate_median"] <= 1 - slo["success_rate"]) & \
                    (agg["oom_kills_median"].fillna(0) == 0)
    A.write_csv(agg, "overbooking_summary")
    best = agg[(agg.policy == "static") & agg.slo_ok & (agg.depth == "2x")].groupby("scenario")["ratio"].max()
    A.write_csv(best.reset_index().rename(columns={"ratio": "max_slo_ratio"}), "overbooking_max_slo_ratio")
    A.style()
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, 3, figsize=(11, 3.3))
    colors = ["#257de0", "#f47230", "#00b894"]
    marks = ["o", "s", "^"]
    for k, sc in enumerate(exp.cfg["scenarios"]):
        d = agg[(agg.policy == "static") & (agg.scenario == sc) & (agg.depth == "2x")].sort_values("ratio")
        dd = agg[(agg.policy == "dynamic") & (agg.scenario == sc)]
        for ax, col in zip(axes, ["goodput_rps", "p99", "oom_kills"]):
            ax.plot(d.ratio, d[f"{col}_median"], color=colors[k], marker=marks[k], label=f"{sc} static")
            if not dd.empty:
                ax.axhline(dd[f"{col}_median"].iloc[0], color=colors[k], ls=":", lw=1.2, label=f"{sc} dynamic")
    for ax, t in zip(axes, ["Goodput (req/s)", "P99 (ms)", "OOM kills (user container)"]):
        ax.set_title(t); ax.set_xlabel("Overbooking ratio r (capacity = r·B)")
    axes[0].legend(fontsize=6)
    A.save(fig, EXP, "ratio_sweep", f"Exp06; B={exp.cfg['budget_B_mib']} MiB, outer limit {exp.cfg['mem_limit_mib']} MiB "
                                    "fixed; dotted = dynamic policy; source results/csv/overbooking_summary.csv")
    if dyn:
        dd = pd.DataFrame(dyn)
        fig, axes = plt.subplots(2, 1, figsize=(9, 4.5), sharex=True)
        for k, sc in enumerate(sorted(dd.scenario.unique())):
            d = dd[(dd.scenario == sc) & (dd.run_id == "r01")]
            t = d.t - d.t.min()
            axes[0].step(t, d.r_new, where="post", color=colors[k], label=sc)
            axes[1].plot(t, d.usage_frac, color=colors[k], marker=marks[k], ms=3)
        axes[0].set_ylabel("admission ratio r"); axes[1].set_ylabel("memory.current / limit")
        axes[1].axhline(exp.cfg["dynamic"]["high"], color="#9c9c9c", ls="--", lw=1)
        axes[1].axhline(exp.cfg["dynamic"]["low"], color="#9c9c9c", ls="--", lw=1)
        axes[1].set_xlabel("s since first decision (run r01)")
        axes[0].legend(fontsize=7)
        A.save(fig, EXP, "dynamic_cap_timeline", "Exp06 dynamic policy decisions; source results/csv/overbooking_dynamic_decisions.csv")
    A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"], extra_ok=bool(dyn),
                    extra_note="requires dynamic-policy decision log")
    return 0


if __name__ == "__main__":
    sys.exit(main())

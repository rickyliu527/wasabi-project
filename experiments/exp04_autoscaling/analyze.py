"""Exp04 analysis → results/csv/autoscaling.csv, autoscaling_timeseries.csv, figures/exp04_autoscaling/*"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import analysis as A, stats  # noqa: E402

EXP = "exp04_autoscaling"


def _ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else np.nan


def run_metrics(p: Path, md: dict, slo: dict) -> tuple[dict, pd.DataFrame]:
    ph = json.loads((p / "phases.json").read_text())
    t_load = ph["load_start_unix"] + 0.5
    burst = next(m for m in ph["phases"] if m["agg_rps"] == max(x["agg_rps"] for x in ph["phases"]))
    t_burst = t_load + burst["start_ms"] / 1000.0
    ev = [json.loads(l) for l in open(p / "events.jsonl", encoding="utf-8")] if (p / "events.jsonl").exists() else []
    uids = {e["uid"] for e in ev if e.get("uid")}
    ready = sorted({e["uid"]: min(_ts(x["ready"]) for x in ev if x["uid"] == e["uid"] and x.get("ready"))
                    for e in ev if e.get("ready")}.values())
    first_ready_after_burst = next((r - t_burst for r in ready if r >= t_burst), np.nan)
    res = pd.read_csv(p / "resources.csv", na_values=["NA"])
    pod = res[res.container == "POD"].groupby("timestamp").agg(
        cpu_alloc=("requested_cpu_cores", "sum"), mem_alloc=("requested_memory_mib", "sum"),
        cpu_used=("cpu_usage_cores", "sum"), mem_ws=("memory_working_set_mib", "sum"),
        pods=("pod_uid", "nunique")).reset_index()
    rq = stats.load_requests(p / "requests.csv")
    rq["t"] = t_load + rq["scheduled_ms"] / 1000.0
    rq["sec"] = np.floor(rq["t"] - t_load).astype(int)
    per_s = rq.groupby("sec").agg(offered=("request_id", "count"), good=("correct", "sum"),
                                  p99=("latency_ms", lambda x: np.nanquantile(x, 0.99) if x.notna().any() else np.nan))
    # time to stable goodput after burst start: first second from which 10 consecutive seconds have good>=0.95*offered
    b0 = int(burst["start_ms"] / 1000)
    b1 = b0 + int(burst["dur_s"])
    ok = (per_s["good"] >= 0.95 * per_s["offered"]).reindex(range(b0, b1), fill_value=False).to_numpy()
    stab = next((i for i in range(len(ok) - 9) if ok[i:i + 10].all()), None)
    zero = ph.get("scale_to_zero_unix", {})
    s = stats.run_summary(rq)
    m = {**s, "pod_creations": len(uids), "first_new_ready_after_burst_s": first_ready_after_burst,
         "time_to_stable_goodput_s": stab if stab is not None else np.nan,
         "stable_goodput_censored": stab is None,
         "scale_to_zero_after_stop_s": (max(zero.values()) - ph["load_stop_unix"]) if zero and not ph["censored_services"] else np.nan,
         "scale_to_zero_censored": bool(ph["censored_services"]),
         "cpu_core_seconds_alloc": stats.integrate(pod.timestamp, pod.cpu_alloc),
         "mem_mib_seconds_alloc": stats.integrate(pod.timestamp, pod.mem_alloc),
         "cpu_core_seconds_used": stats.integrate(pod.timestamp, pod.cpu_used),
         "mem_mib_seconds_ws": stats.integrate(pod.timestamp, pod.mem_ws),
         "peak_pods": pod.pods.max(), "slo_ok": s["p99"] <= slo["p99_ms"] and s["success_rate"] >= slo["success_rate"]}
    pod["t_rel"] = pod.timestamp - t_load
    ts = pod.merge(per_s.reset_index().rename(columns={"sec": "t_rel_s"}), how="left",
                   left_on=np.floor(pod["t_rel"]).astype(int), right_on="t_rel_s")
    return m, ts


def main() -> int:
    sys.path.insert(0, str(Path(__file__).parent))
    from run import Exp04
    exp = Exp04()
    rows, tss = [], []
    for case, rid, md, p in A.runs(EXP):
        cp = md["case_params"]
        m, ts = run_metrics(p, md, exp.cfg["slo"])
        rows.append({"group": cp["group"], "pattern": cp["pattern"], "cycles": cp["cycles"], "run_id": rid, **m})
        ts["group"], ts["case"], ts["run_id"] = cp["group"], case, rid
        tss.append(ts)
    df = pd.DataFrame(rows)
    if df.empty:
        print(f"[{EXP}] no valid raw data")
        A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
        return 0
    A.write_csv(df, "autoscaling")
    A.write_csv(pd.concat(tss), "autoscaling_timeseries")
    agg = A.aggregate(df, ["group", "pattern", "cycles"], ["pod_creations", "cpu_core_seconds_alloc",
                                                           "mem_mib_seconds_alloc", "p99", "failure_rate",
                                                           "first_new_ready_after_burst_s", "time_to_stable_goodput_s"])
    A.write_csv(agg, "autoscaling_summary")
    A.style()
    import matplotlib.pyplot as plt
    for pat in sorted(df.pattern.unique()):
        fig, axes = plt.subplots(4, 1, figsize=(9, 8), sharex=True)
        for g in ["N", "W", "S", "F"]:
            t = pd.concat(tss)
            t = t[(t.group == g) & (t.case == f"{g}__{pat}") & (t.run_id == "r01")]
            if t.empty:
                continue
            st = A.GROUP_STYLE[g]
            axes[0].plot(t.t_rel, t.offered, color=st["color"], lw=1, label=st["label"])
            axes[1].plot(t.t_rel, t.pods, color=st["color"], lw=1.5)
            axes[2].plot(t.t_rel, t.p99, color=st["color"], lw=1)
            axes[3].plot(t.t_rel, t.mem_alloc, color=st["color"], lw=1.5)
        for ax, y in zip(axes, ["Offered req/s", "Serving pods", "P99 per s (ms)", "Memory allocation (MiB)"]):
            ax.set_ylabel(y, fontsize=8)
        axes[2].set_yscale("log")
        axes[-1].set_xlabel("Seconds since load start (run r01)")
        axes[0].legend(fontsize=7, ncol=4)
        A.save(fig, EXP, f"timeseries_{pat}", f"Exp04 {pat}; run r01 shown; all runs in results/csv/autoscaling_timeseries.csv")
    fig, axes = plt.subplots(1, 3, figsize=(11, 3.2))
    sub = agg[agg.cycles == 1]
    for ax, col, t in zip(axes, ["pod_creations", "mem_mib_seconds_alloc", "p99"],
                          ["Pod creations (unique UIDs)", "Memory allocation integral (MiB·s)", "P99 (ms)"]):
        for i, g in enumerate(["N", "W", "S", "F"]):
            d = sub[sub.group == g]
            st = A.GROUP_STYLE[g]
            ax.bar(np.arange(len(d)) * 5 + i, d[f"{col}_median"], color=st["color"], label=st["label"],
                   yerr=[d[f"{col}_median"] - d[f"{col}_q1"], d[f"{col}_q3"] - d[f"{col}_median"]], capsize=2,
                   edgecolor="white", linewidth=1)
        ax.set_xticks(np.arange(len(sub.pattern.unique())) * 5 + 1.5, sorted(sub.pattern.unique()))
        ax.set_title(t)
    axes[0].legend(fontsize=7)
    A.save(fig, EXP, "summary_bars", "Exp04; median of runs, bars = IQR; source results/csv/autoscaling_summary.csv")
    A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Exp02 analysis → results/csv/density.csv, density_sustainable.csv, figures/exp02_memory_density/*"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import analysis as A, stats  # noqa: E402

EXP = "exp02_memory_density"


def window_totals(res: pd.DataFrame, t0: float, t1: float) -> dict:
    """Sum over pods of POD-level cgroup values per sample, then median over the window.
    Also user-container-only and queue-proxy-only splits (no double counting)."""
    w = res[(res.timestamp >= t0) & (res.timestamp <= t1)]
    out = {}
    for label, sel in (("pod", w.container == "POD"), ("user", ~w.container.isin(["POD", "queue-proxy"])),
                       ("sidecar", w.container == "queue-proxy")):
        g = w[sel].groupby("timestamp")
        out[f"{label}_working_set_mib"] = g["memory_working_set_mib"].sum().median()
        out[f"{label}_rss_mib"] = g["rss_mib"].sum().median()
        out[f"{label}_cpu_cores"] = g["cpu_usage_cores"].sum().median()
    pod = w[w.container == "POD"].groupby("timestamp")
    out["alloc_cpu_cores"] = pod["requested_cpu_cores"].sum().median()
    out["alloc_mem_mib"] = pod["requested_memory_mib"].sum().median()
    out["limit_mem_mib"] = pod["limit_memory_mib"].sum().median()
    out["n_pods"] = w[w.container == "POD"].groupby("timestamp")["pod_uid"].nunique().median()
    return out


def main() -> int:
    sys.path.insert(0, str(Path(__file__).parent))
    from run import Exp02
    exp = Exp02()
    rows, sus = [], []
    for case, rid, md, p in A.runs(EXP):
        cp = md["case_params"]
        if cp["family"] == "sustainable":
            r = md.get("result", {})
            probes = json.loads((p / "probes.json").read_text()) if (p / "probes.json").exists() else []
            sus.append({"group": cp["group"], "run_id": rid, "max_sustainable_apps": r.get("max_sustainable_apps"),
                        "first_failing_apps": r.get("first_failing_apps"), "censored": r.get("censored"),
                        "probes": len(probes),
                        "failure_modes": ";".join(sorted({str(x.get("reason") or ("slo" if not x.get("slo_ok") else ""))
                                                          for x in probes if not (x.get("feasible") and x.get("slo_ok"))}))})
            continue
        res = pd.read_csv(p / "resources.csv", na_values=["NA"])
        ph = json.loads((p / "phases.json").read_text())
        idle = window_totals(res, ph["idle_start"], ph["idle_end"])
        act = window_totals(res, ph["active_start"], ph["active_end"])
        rq = stats.run_summary(stats.load_requests(p / "requests.csv"), exp.cfg["active_s"])
        n = cp["n_apps"]
        rows.append({"group": cp["group"], "n_apps": n, "run_id": rid,
                     **{f"idle_{k}": v for k, v in idle.items()}, **{f"active_{k}": v for k, v in act.items()},
                     "idle_per_app_mib": idle["pod_working_set_mib"] / n, "active_per_app_mib": act["pod_working_set_mib"] / n,
                     "alloc_mem_per_app_mib": idle["alloc_mem_mib"] / n, "active_p99_ms": rq["p99"],
                     "active_success_rate": rq["success_rate"], "aggregate_rps": rq["offered_rps"],
                     "module_residency": md.get("result", {}).get("module_residency")})
    df = pd.DataFrame(rows)
    sdf = pd.DataFrame(sus)
    if df.empty and sdf.empty:
        print(f"[{EXP}] no valid raw data")
        A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
        return 0
    if not df.empty:
        A.write_csv(df, "density")
        agg = A.aggregate(df, ["group", "n_apps"], ["idle_pod_working_set_mib", "active_pod_working_set_mib",
                                                    "idle_alloc_mem_mib", "idle_n_pods", "idle_per_app_mib"])
        A.write_csv(agg, "density_summary")
        A.style()
        import matplotlib.pyplot as plt
        fig, axes = plt.subplots(1, 3, figsize=(11, 3.4))
        for ax, (col, title) in zip(axes, [("idle_pod_working_set_mib", "Idle working set (all pods)"),
                                           ("active_pod_working_set_mib", "Active working set (all pods)"),
                                           ("idle_alloc_mem_mib", "Memory allocation (sum of requests)")]):
            for g in ["N", "W", "S", "F"]:
                d = agg[agg.group == g].sort_values("n_apps")
                if d.empty:
                    continue
                st = A.GROUP_STYLE[g]
                ax.errorbar(d.n_apps, d[f"{col}_median"], yerr=[d[f"{col}_median"] - d[f"{col}_q1"],
                                                                d[f"{col}_q3"] - d[f"{col}_median"]],
                            color=st["color"], marker=st["marker"], label=st["label"], capsize=2)
            ax.set_xscale("log"); ax.set_yscale("log")
            ax.set_xlabel("Number of apps"); ax.set_ylabel("MiB"); ax.set_title(title)
        axes[0].legend(fontsize=7)
        A.save(fig, EXP, "memory_vs_apps", "Exp02 residency; median over runs, bars=IQR; incl. queue-proxy; "
                                           "source results/csv/density_summary.csv")
    if not sdf.empty:
        A.write_csv(sdf, "density_sustainable")
    A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

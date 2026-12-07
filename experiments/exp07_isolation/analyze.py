"""Exp07 analysis → results/csv/isolation.csv, isolation_quota_check.csv, figures/exp07_isolation/*"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import analysis as A, stats  # noqa: E402

EXP = "exp07_isolation"


def main() -> int:
    sys.path.insert(0, str(Path(__file__).parent))
    from run import Exp07
    exp = Exp07()
    rows, quota, micro = [], [], []
    for case, rid, md, p in A.runs(EXP):
        cp = md["case_params"]
        df = stats.load_requests(p / "requests.csv")
        if cp["family"] == "microbench":
            ok = df[df["correct"]].copy()
            ok["quota_mc"] = pd.to_numeric(ok["cpu_quota"])
            for q, d in ok.groupby("quota_mc"):
                micro.append({"case": case, "run_id": rid, "quota_mc": q, "exec_ms_median": pd.to_numeric(
                    d["server_exec_ms"], errors="coerce").median(), "latency_ms_median": d["latency_ms"].median()})
        else:
            s = stats.run_summary(df, exp.cfg["measure_s"])
            res = pd.read_csv(p / "resources.csv", na_values=["NA"])
            pod = res[res.container == "POD"]
            thr = pod.groupby("pod_uid").agg(thr=("cpu_throttled_seconds", lambda x: x.max() - x.min()),
                                             nthr=("nr_throttled", lambda x: x.max() - x.min()))
            a_files = list((p / "aggressor").rglob("requests.csv")) if (p / "aggressor").exists() else []
            a_ok = sum(stats.load_requests(f)["correct"].sum() for f in a_files)
            rows.append({"scenario": cp["scenario"], "level": cp.get("level"), "family": cp["family"], "run_id": rid,
                         **s, "aggressor_completed": int(a_ok),
                         "aggressor_throughput_rps": a_ok / exp.cfg["measure_s"],
                         "pod_throttled_s": thr["thr"].sum(), "pod_nr_throttled": thr["nthr"].sum(),
                         "aggressor_service_ms": md.get("aggressor_service_ms")})
        qv = p / "quota_verification.jsonl"
        if qv.exists():
            recs = [json.loads(l) for l in open(qv)]
            types = pd.Series([r.get("cgroup.type") for r in recs]).value_counts().to_dict()
            cmax = pd.Series([r.get("cpu.max") for r in recs]).value_counts().to_dict()
            quota.append({"case": case, "run_id": rid, "snapshots": len(recs), "cgroup_types": json.dumps(types),
                          "cpu_max_values": json.dumps(cmax),
                          "nonempty_thread_lists": sum(1 for r in recs if str(r.get("cgroup.threads", "")).strip()
                                                       and not str(r.get("cgroup.threads")).startswith("ERR"))})
    if not rows and not micro:
        print(f"[{EXP}] no valid raw data")
        A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
        return 0
    df, qdf, mdf = pd.DataFrame(rows), pd.DataFrame(quota), pd.DataFrame(micro)
    if not df.empty:
        base = df[(df.scenario == "I")]["p99"].median()
        df["b_p99_slowdown"] = df["p99"] / base if base and not np.isnan(base) else np.nan
        A.write_csv(df, "isolation")
        agg = A.aggregate(df[df.family == "noisy"], ["scenario", "level"],
                          ["p99", "b_p99_slowdown", "goodput_rps", "aggressor_throughput_rps", "pod_throttled_s"])
        A.write_csv(agg, "isolation_summary")
        A.style()
        import matplotlib.pyplot as plt
        sty = {"II": ("#f47230", "s", "II shared, no per-request cgroup"),
               "III": ("#00b894", "^", "III shared, threaded cgroups"),
               "IV": ("#257de0", "o", "IV separate containers")}
        fig, axes = plt.subplots(1, 3, figsize=(11, 3.3))
        for sc, (c, m, lab) in sty.items():
            d = agg[agg.scenario == sc].sort_values("level")
            axes[0].errorbar(d.level, d.b_p99_slowdown_median, yerr=[d.b_p99_slowdown_median - d.b_p99_slowdown_q1,
                             d.b_p99_slowdown_q3 - d.b_p99_slowdown_median], color=c, marker=m, label=lab, capsize=2)
            axes[1].plot(d.level, d.aggressor_throughput_rps_median, color=c, marker=m)
            axes[2].plot(d.level, d.pod_throttled_s_median, color=c, marker=m)
        axes[0].axhline(1, color="#9c9c9c", ls="--", lw=1)
        for ax, t in zip(axes, ["Victim B P99 slowdown (vs I)", "Aggressor A throughput (req/s)",
                                "CPU throttled time (s, pod cgroups)"]):
            ax.set_title(t); ax.set_xlabel("Aggressor demand (% of one core)")
        axes[0].legend(fontsize=7)
        A.save(fig, EXP, "noisy_neighbor", "Exp07; outer budget 2 cores; quotas per invocation; median of runs, bars=IQR; "
                                           "source results/csv/isolation_summary.csv")
    if not qdf.empty:
        A.write_csv(qdf, "isolation_quota_check")
    if not mdf.empty:
        A.write_csv(mdf, "isolation_quota_microbench")
    have_cg = not qdf.empty and qdf["cgroup_types"].str.contains("threaded").any()
    A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"], extra_ok=have_cg,
                    extra_note="requires threaded-cgroup evidence")
    return 0


if __name__ == "__main__":
    sys.exit(main())

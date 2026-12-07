"""Exp01 analysis → results/csv/cold_start.csv, cold_start_summary.csv, figures/exp01_cold_start/*"""
from __future__ import annotations

import json
import sys
from datetime import datetime
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import analysis as A, stats  # noqa: E402

EXP = "exp01_cold_start"


def _ts(s):
    return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp() if s else np.nan


def main() -> int:
    sys.path.insert(0, str(Path(__file__).parent))
    from run import Exp01
    exp = Exp01()
    rows = []
    for case, rid, md, p in A.runs(EXP):
        f = p / "requests.csv"
        if not f.exists():
            continue
        df = stats.load_requests(f)
        df = df[df["sample"].astype(str).str.match(r"^(cold|warm|newmod)-")]
        ev = [json.loads(l) for l in open(p / "events.jsonl", encoding="utf-8")] if (p / "events.jsonl").exists() else []
        cp = md["case_params"]
        for _, r in df.iterrows():
            send_unix = r["t0_unix"] + r["send_ms"] / 1000.0 if pd.notna(r["send_ms"]) else np.nan
            rec = {"group": cp["group"], "workload": cp["workload"], "mode": cp["mode"], "batch": rid,
                   "sample": r["sample"], "latency_ms": r["latency_ms"], "correct": r["correct"], "error": r["error"],
                   "module_load_ms": pd.to_numeric(r.get("module_load_us"), errors="coerce") / 1000,
                   "instantiate_ms": pd.to_numeric(r.get("instantiate_us"), errors="coerce") / 1000,
                   "call_ms": pd.to_numeric(r.get("call_us"), errors="coerce") / 1000, "pod": r.get("pod")}
            # Pod lifecycle around this cold request (first pod object created after send-5s)
            if cp["mode"] == "pod_cold" and ev:
                cand = [e for e in ev if e.get("created") and _ts(e["created"]) >= send_unix - 5]
                if cand:
                    e0 = min(cand, key=lambda e: _ts(e["created"]))
                    same = [e for e in ev if e["uid"] == e0["uid"]]
                    first = lambda k: min([_ts(e[k]) for e in same if e.get(k)], default=np.nan)
                    rec.update(pod_created_s=first("created") - send_unix, pod_scheduled_s=first("scheduled") - send_unix,
                               pod_ready_s=first("ready") - send_unix,
                               pod_ready_watch_s=min([e["recv_unix_ms"] / 1000 for e in same if e.get("ready")],
                                                     default=np.nan) - send_unix)
                ps = pd.to_numeric(r.get("server_proc_start_unix_us"), errors="coerce") / 1e6
                rec["proc_start_s"] = ps - send_unix
            rows.append(rec)
    df = pd.DataFrame(rows)
    if df.empty:
        print(f"[{EXP}] no valid raw data — nothing analysed")
        A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
        return 0
    A.write_csv(df, "cold_start")
    summ = []
    for (g, w, m), d in df.groupby(["group", "workload", "mode"]):
        ok = d[d["correct"]]
        q = stats.quantiles(ok["latency_ms"])
        summ.append({"group": g, "workload": w, "mode": m, "n_samples": len(d), "n_success": len(ok),
                     "failure_rate": 1 - len(ok) / len(d), **q,
                     "median_module_load_ms": ok["module_load_ms"].median(),
                     "median_pod_ready_s": d.get("pod_ready_s", pd.Series(dtype=float)).median(),
                     "note": "quantiles over independent cold samples (each sample = 1 cold event)"})
    sdf = pd.DataFrame(summ)
    A.write_csv(sdf, "cold_start_summary")

    A.style()
    import matplotlib.pyplot as plt
    for w in sorted(df["workload"].unique()):
        fig, axes = plt.subplots(1, 3, figsize=(11, 3.4), sharey=False)
        for ax, m in zip(axes, ["pod_cold", "new_module", "warm"]):
            for g in ["N", "W", "S", "F"]:
                d = df[(df.group == g) & (df.workload == w) & (df["mode"] == m) & df["correct"]]
                if d.empty:
                    continue
                x, y = stats.ecdf(d["latency_ms"].tolist())
                st = A.GROUP_STYLE[g]
                ax.plot(x, y, color=st["color"], label=f"{st['label']} (n={len(d)})", drawstyle="steps-post")
                ax.plot(x[-1:], y[-1:], marker=st["marker"], color=st["color"])
            ax.set_xscale("log")
            ax.set_title({"pod_cold": "Pod cold", "new_module": "Warm box, new module", "warm": "Warm"}[m])
            ax.set_xlabel("End-to-end latency (ms, log)")
            ax.legend(fontsize=7)
        axes[0].set_ylabel("ECDF (successful samples)")
        A.save(fig, EXP, f"ecdf_{w}", f"Exp01 {w}; source results/csv/cold_start.csv; batches={exp.cfg['repetitions']}")
        # P50/P95/P99 grouped bars
        fig, ax = plt.subplots(figsize=(8, 3.4))
        sub = sdf[sdf.workload == w].copy()
        sub["key"] = sub["group"] + "·" + sub["mode"]
        xs = np.arange(len(sub))
        for i, (q, a) in enumerate((("p50", 1.0), ("p95", 0.65), ("p99", 0.4))):
            ax.bar(xs + (i - 1) * 0.27, sub[q], width=0.25, color=[A.GROUP_STYLE[g]["color"] for g in sub.group],
                   alpha=a, label=q.upper(), edgecolor="white", linewidth=1)
        ax.set_xticks(xs, sub["key"], rotation=35, ha="right", fontsize=7)
        ax.set_yscale("log")
        ax.set_ylabel("Latency (ms, log)")
        ax.set_title(f"Cold/warm latency quantiles — {w} (bar opacity: P50 > P95 > P99)")
        ax.legend()
        A.save(fig, EXP, f"quantiles_{w}", "Exp01; source results/csv/cold_start_summary.csv")
    # startup timeline (median per group) for pod_cold
    pc = df[df["mode"] == "pod_cold"]
    if "pod_ready_s" in pc:
        fig, ax = plt.subplots(figsize=(8, 2.8))
        for i, g in enumerate(["N", "W", "S", "F"]):
            d = pc[pc.group == g]
            if d.empty:
                continue
            stages = [("created", d["pod_created_s"].median()), ("scheduled", d["pod_scheduled_s"].median()),
                      ("proc start", d.get("proc_start_s", pd.Series(dtype=float)).median()),
                      ("ready", d["pod_ready_watch_s"].median()), ("response", d["latency_ms"].median() / 1000)]
            xs = [v for _, v in stages if pd.notna(v)]
            ax.plot(xs, [i] * len(xs), color=A.GROUP_STYLE[g]["color"], marker=A.GROUP_STYLE[g]["marker"])
            for name, v in stages:
                if pd.notna(v):
                    ax.annotate(name, (v, i), textcoords="offset points", xytext=(0, 6), fontsize=6, ha="center",
                                color=A.TEXT2)
        ax.set_yticks(range(4), ["N", "W", "S", "F"])
        ax.set_xlabel("Seconds after request send (median over samples; stages may overlap)")
        ax.set_title("Pod cold start event timeline")
        A.save(fig, EXP, "timeline_pod_cold", "Exp01; k8s condition times have 1 s resolution; watch receive time in ms")
    A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
    return 0


if __name__ == "__main__":
    sys.exit(main())

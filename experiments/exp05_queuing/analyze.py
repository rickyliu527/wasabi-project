"""Exp05 analysis → results/csv/queuing.csv, queuing_class.csv, queuing_micro.csv, figures/exp05_queuing/*

queue_ms (per request) = WasmBox receive time − client send time. Valid because client and node share
one clock (single machine); it includes ingress/queue-proxy transit, reported as 'pre-execution wait'.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import analysis as A, stats  # noqa: E402

EXP = "exp05_queuing"


def load(p: Path) -> pd.DataFrame:
    df = stats.load_requests(p / "requests.csv")
    t0 = json.loads((p / "loadgen-summary.json").read_text())["t0_unix"]
    recv = pd.to_numeric(df["server_recv_unix_us"], errors="coerce") / 1000.0
    df["queue_ms"] = recv - (t0 * 1000.0 + df["send_ms"])
    df["exec_ms"] = pd.to_numeric(df["server_exec_ms"], errors="coerce")
    df["recv_order"] = recv.rank(method="first")
    return df


def main() -> int:
    sys.path.insert(0, str(Path(__file__).parent))
    from run import Exp05
    exp = Exp05()
    runs_, cls_rows, micro = [], [], []
    for case, rid, md, p in A.runs(EXP):
        cp = md["case_params"]
        df = load(p)
        q = [json.loads(l) for l in open(p / "queue.jsonl")] if (p / "queue.jsonl").exists() else []
        qsp = pd.DataFrame([x for x in q if "capacity_units" in x])
        if cp["family"] == "replay":
            s = stats.run_summary(df, exp.cfg["measure_s"])
            oom = pd.read_csv(p / "resources.csv", na_values=["NA"])
            oom = oom[oom.container == "POD"]["oom_kill_count"].max()
            runs_.append({"variant": cp["variant"], "mix": cp["mix"], "level": cp["level"], "run_id": rid, **s,
                          "rejected_503": int((df["http_status"] == 503).sum()), "oom_kills": oom,
                          "restarts_before_measure": sum((md.get("restarts_before_measure") or {}).values()),
                          "restarts_after_measure": (sum(md["restarts_after_measure"].values())
                                                     if md.get("restarts_after_measure") else np.nan),
                          "pod_not_ready_at_measure_start": bool(md.get("pod_not_ready_at_measure_start", False)),
                          "pod_ready_wait_s": md.get("pod_ready_wait_s", np.nan),
                          "max_running_units": qsp["running_units"].max() if not qsp.empty else np.nan,
                          "max_inflight_units": qsp["inflight_units"].max() if not qsp.empty else np.nan,
                          "container_concurrency": md.get("result", {}).get("container_concurrency")})
            for c, d in df.groupby("class"):
                ok = d[d["correct"]]
                cls_rows.append({"variant": cp["variant"], "mix": cp["mix"], "level": cp["level"], "run_id": rid,
                                 "class": c, "offered": len(d), "goodput_rps": len(ok) / exp.cfg["measure_s"],
                                 "success_rate": len(ok) / len(d), **stats.quantiles(ok["latency_ms"]),
                                 "queue_p50": ok["queue_ms"].median(), "queue_p99": ok["queue_ms"].quantile(0.99),
                                 "max_latency_ms": ok["latency_ms"].max()})
        else:
            rec = {"case": case, "run_id": rid, "family": cp["family"], "group": cp["group"],
                   **{k: v for k, v in md.get("result", {}).items() if not isinstance(v, dict)},
                   "status_counts": json.dumps(df["http_status"].value_counts(dropna=False).to_dict(), default=str)}
            if cp["family"] == "micro_cpugate":
                ok = df[df["correct"]]
                rec.update(probe_p50=ok["latency_ms"].median(), probe_p99=ok["latency_ms"].quantile(0.99),
                           probe_queue_p50=ok["queue_ms"].median(), probe_queue_p99=ok["queue_ms"].quantile(0.99))
            if cp["family"] == "micro_hol":
                big = df[df["class"] == "big"]
                small = df[df["class"] == "small"]
                rec.update(big_queue_ms=big["queue_ms"].median(), small_queue_p50=small["queue_ms"].median(),
                           small_admitted_before_big=int((small["recv_order"] < big["recv_order"].min()).sum()),
                           n_small=len(small))
            micro.append(rec)
            if not qsp.empty:
                qsp.to_csv(A.CSV / f"queuing_timeline_{case}_{rid}.csv", index=False)
    if not runs_ and not micro:
        print(f"[{EXP}] no valid raw data")
        A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"])
        return 0
    rdf, cdf, mdf = pd.DataFrame(runs_), pd.DataFrame(cls_rows), pd.DataFrame(micro)
    for d, n in ((rdf, "queuing"), (cdf, "queuing_class"), (mdf, "queuing_micro")):
        if not d.empty:
            A.write_csv(d, n)
    A.style()
    import matplotlib.pyplot as plt
    if not cdf.empty:
        agg = A.aggregate(cdf, ["variant", "mix", "level", "class"], ["p99", "goodput_rps", "queue_p99"])
        A.write_csv(agg, "queuing_class_summary")
        mixes = list(exp.cfg["mixes"])
        fig, axes = plt.subplots(len(mixes), 3, figsize=(11, 3 * len(mixes)), squeeze=False)
        for i, m in enumerate(mixes):
            for j, cl in enumerate(exp.cfg["classes"]):
                ax = axes[i][j]
                for v in ["S", "S-fair", "F", "F-abl"]:
                    d = agg[(agg.variant == v) & (agg.mix == m) & (agg["class"] == cl)]
                    d = d.set_index("level").reindex(list(exp.cfg["load_levels_rps"]))
                    st = A.GROUP_STYLE[v]
                    ax.plot(range(len(d)), d["p99_median"], marker=st["marker"], color=st["color"], label=st["label"])
                ax.set_xticks(range(len(exp.cfg["load_levels_rps"])), list(exp.cfg["load_levels_rps"]))
                ax.set_yscale("log")
                ax.set_title(f"{m} · {cl}", fontsize=8)
                ax.set_ylabel("P99 (ms)")
        axes[0][0].legend(fontsize=6)
        A.save(fig, EXP, "p99_by_class", "Exp05; median over runs of per-run P99 (successful); "
                                         "source results/csv/queuing_class_summary.csv")
    A.decide_status(EXP, [c.id for c in exp.cases()], exp.cfg["repetitions"],
                    extra_ok=not mdf.empty and bool(mdf.get("invariant_running_le_capacity", pd.Series([False])).fillna(True).all()),
                    extra_note="requires admission microtest invariant running<=capacity")
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""make analyze-opt — optimisation experiments opt01-opt04 → results/csv/opt0*_*.csv, results/figures/opt/*.

Same conventions as the formal analysis: per-run metrics from raw files only, then median / IQR /
bootstrap CI across runs (wasabi_exp.analysis.aggregate). Every comparison is against the baseline
variant measured IN THE SAME BATCH (legacy policy / base image / v1 policy / qp64_cc0).
"""
from __future__ import annotations

import json
import sys
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from wasabi_exp import analysis as A, stats  # noqa: E402

NA = float("nan")


def cfg(exp: str) -> dict:
    return yaml.safe_load((ROOT / "experiments" / exp / "config.yaml").read_text(encoding="utf-8"))


def pod_state(p: Path) -> dict:
    """restart counts and last termination reasons from the end-of-run Pod snapshot (lower bound)."""
    out = {"user_restarts": 0, "qp_restarts": 0, "user_oom": 0, "qp_oom": 0}
    f = p / "state" / "pods.yaml"
    if not f.exists():
        return out
    try:
        doc = yaml.safe_load(f.read_text(encoding="utf-8")) or {}
    except Exception:
        return out
    for it in doc.get("items", []) if isinstance(doc, dict) else []:
        for cs in (it.get("status") or {}).get("containerStatuses") or []:
            key = "qp" if cs.get("name") == "queue-proxy" else "user"
            out[f"{key}_restarts"] += int(cs.get("restartCount", 0))
            t = ((cs.get("lastState") or {}).get("terminated") or {})
            if t.get("reason") == "OOMKilled":
                out[f"{key}_oom"] += 1
    return out


def requests_of(p: Path) -> pd.DataFrame:
    df = stats.load_requests(p / "requests.csv")
    t0 = json.loads((p / "loadgen-summary.json").read_text())["t0_unix"]
    recv = pd.to_numeric(df["server_recv_unix_us"], errors="coerce") / 1000.0
    df["queue_ms"] = recv - (t0 * 1000.0 + df["send_ms"])
    return df


def err_kinds(df: pd.DataFrame) -> dict:
    e = df.loc[df["error"] != "", "error"].str.slice(0, 40)
    return e.value_counts().head(3).to_dict()


def rel(df: pd.DataFrame, keys: list[str], var: str, base: str, metrics: list[str]) -> pd.DataFrame:
    """Add <metric>_vs_base = median / median(baseline) - 1 within each key group."""
    out = df.copy()
    for m in metrics:
        col = f"{m}_median"
        b = out[out[var] == base].set_index(keys)[col]
        out[f"{m}_vs_base"] = [
            (r[col] / b.get(tuple(r[k] for k in keys) if len(keys) > 1 else r[keys[0]], NA) - 1.0)
            if pd.notna(r[col]) else NA for _, r in out.iterrows()]
    return out


# --------------------------------------------------------------------------- opt01
def opt01() -> None:
    exp = "opt01_admission"
    c = cfg(exp)
    rows, cls_rows, micro = [], [], []
    for case, rid, md, p in A.runs(exp):
        cp = md["case_params"]
        df = requests_of(p)
        q = [json.loads(l) for l in open(p / "queue.jsonl")] if (p / "queue.jsonl").exists() else []
        q = [x for x in q if "capacity_units" in x]
        end = md.get("admission_end", {})
        base = {"case": case, "run_id": rid, "family": cp["family"], "group": cp["group"], "policy": cp["policy"],
                "mix": cp.get("mix"), "level": cp.get("level")}
        if cp["family"] == "replay":
            s = stats.run_summary(df, c["measure_s"])
            rb, ra = md.get("restarts_before_measure") or {}, md.get("restarts_after_measure") or {}
            user = [k for k in ra if k != "queue-proxy"]
            oom = sum(ra.get(k, 0) - rb.get(k, 0) for k in user) if user else NA
            rows.append({**base, **s, "rejected_503": int(df["error"].str.startswith("http_503").sum()),
                         "user_restarts_during": oom, "bypass_total": end.get("bypass_total", NA),
                         "admitted_total": end.get("admitted_total", NA),
                         "queue_p99_ms": float(df.loc[df["correct"], "queue_ms"].quantile(0.99))})
            for cl, g in df.groupby("class"):
                ok = g[g["correct"]]
                cls_rows.append({**base, "class": cl, "offered": len(g), "goodput_rps": len(ok) / c["measure_s"],
                                 "p50": ok["latency_ms"].median() if len(ok) else NA,
                                 "p99": ok["latency_ms"].quantile(0.99) if len(ok) else NA,
                                 "queue_p50": ok["queue_ms"].median() if len(ok) else NA,
                                 "queue_p99": ok["queue_ms"].quantile(0.99) if len(ok) else NA,
                                 "failure_rate": 1 - len(ok) / len(g) if len(g) else NA})
        else:
            rec = {**base, "status_counts": json.dumps(df["http_status"].value_counts().to_dict())}
            if cp["family"] == "micro_admission":
                rec["max_running_units"] = max((x["running_units"] for x in q), default=NA)
                rec["capacity_units"] = c["memory_capacity_mib"]
                rec["invariant_ok"] = rec["max_running_units"] <= c["memory_capacity_mib"]
            elif cp["family"] == "micro_hol":
                big = df[df["class"] == "big"]
                small = df[df["class"] == "small"]
                recv = pd.to_numeric(df["server_recv_unix_us"], errors="coerce")
                big_recv = pd.to_numeric(big["server_recv_unix_us"], errors="coerce").min()
                rec.update(big_queue_ms=big["queue_ms"].median(), small_queue_p50=small["queue_ms"].median(),
                           small_queue_p99=small["queue_ms"].quantile(0.99),
                           small_latency_p50=small["latency_ms"].median(),
                           small_admitted_before_big=int((pd.to_numeric(small["server_recv_unix_us"], errors="coerce")
                                                          < big_recv).sum()) if pd.notna(big_recv) else NA,
                           n_small=len(small), last_finish_ms=df["finish_ms"].max(),
                           bypass_total=end.get("bypass_total", NA))
                del recv
            elif cp["family"] in ("micro_order", "micro_starve"):
                other = "small" if cp["family"] == "micro_order" else "stream"
                big, oth = df[df["class"] == "big"], df[df["class"] == other]
                ok = oth[oth["correct"]]
                rec.update(big_latency_ms=big["latency_ms"].median(), big_queue_ms=big["queue_ms"].median(),
                           big_ok=bool(big["correct"].all()) if len(big) else False,
                           other_class=other, other_n=len(oth), other_ok=len(ok),
                           other_latency_p50=ok["latency_ms"].median() if len(ok) else NA,
                           other_latency_p99=ok["latency_ms"].quantile(0.99) if len(ok) else NA,
                           other_queue_p50=ok["queue_ms"].median() if len(ok) else NA,
                           other_rejected_503=int(oth["error"].str.startswith("http_503").sum()),
                           other_before_big=int((pd.to_numeric(ok["server_recv_unix_us"], errors="coerce")
                                                 < pd.to_numeric(big["server_recv_unix_us"], errors="coerce").min()).sum())
                           if len(big) else NA,
                           bypass_total=end.get("bypass_total", NA))
            elif cp["family"] == "micro_cpugate":
                ok = df[df["correct"]]
                rec.update(probe_p50=ok["latency_ms"].median(), probe_p99=ok["latency_ms"].quantile(0.99),
                           probe_queue_p50=ok["queue_ms"].median(), probe_queue_p99=ok["queue_ms"].quantile(0.99),
                           probe_failure_rate=1 - len(ok) / len(df) if len(df) else NA)
            micro.append(rec)
    if rows:
        r = pd.DataFrame(rows)
        A.write_csv(r, "opt01_admission_runs")
        mets = ["goodput_rps", "failure_rate", "p50", "p99", "queue_p99_ms", "rejected_503", "user_restarts_during",
                "bypass_total"]
        agg = A.aggregate(r, ["group", "mix", "level", "policy"], mets)
        agg = rel(agg, ["group", "mix", "level"], "policy", "legacy", ["goodput_rps", "p99", "failure_rate"])
        A.write_csv(agg, "opt01_admission_summary")
    if cls_rows:
        k = pd.DataFrame(cls_rows)
        agg = A.aggregate(k, ["group", "mix", "level", "policy", "class"], ["goodput_rps", "p50", "p99", "queue_p99",
                                                                             "failure_rate"])
        agg = rel(agg, ["group", "mix", "level", "class"], "policy", "legacy", ["p99", "goodput_rps"])
        A.write_csv(agg, "opt01_admission_class")
    if micro:
        A.write_csv(pd.DataFrame(micro), "opt01_admission_micro")
    print(f"[opt01] replay runs={len(rows)} micro runs={len(micro)}")


# --------------------------------------------------------------------------- opt02
def opt02() -> None:
    exp = "opt02_wasmbox"
    c = cfg(exp)
    lat, quota, tput = [], [], []
    for case, rid, md, p in A.runs(exp):
        cp = md["case_params"]
        df = stats.load_requests(p / "requests.csv")
        base = {"case": case, "run_id": rid, "variant": cp["variant"]}
        if cp["family"] == "latency":
            ok = df[df["correct"]].copy()
            br = ok["wasmbox_breakdown"].dropna().astype(str).str.split("|", expand=True) \
                if "wasmbox_breakdown" in ok and ok["wasmbox_breakdown"].notna().any() else None
            rec = {**base, "workload": cp["workload_in"], "n": len(df), "n_ok": len(ok),
                   **{k: v for k, v in stats.quantiles(ok["latency_ms"].tolist()).items()},
                   "module_load_us_p50": pd.to_numeric(ok["module_load_us"], errors="coerce").median(),
                   "instantiate_us_p50": pd.to_numeric(ok["instantiate_us"], errors="coerce").median()}
            if br is not None and br.shape[1] >= 4:
                for i, n in enumerate(["engine_us", "cgroup_setup_us", "cgroup_release_us", "exec_us"]):
                    v = pd.to_numeric(br[i], errors="coerce")
                    rec[f"{n}_p50"], rec[f"{n}_p99"] = v.median(), v.quantile(0.99)
                if br.shape[1] >= 5:
                    rec["cache_hit_rate"] = (br[4] == "true").mean()
            lat.append(rec)
        elif cp["family"] == "quota":
            ok = df[df["correct"]]
            for cl, g in ok.groupby("class"):
                quota.append({**base, "quota_mc": int(cl.replace("quota", "")),
                              "exec_ms_median": pd.to_numeric(g["server_exec_ms"], errors="coerce").median(),
                              "latency_ms_median": g["latency_ms"].median(), "n": len(g)})
        else:
            s = stats.run_summary(df, c["measure_s"])
            res = pd.read_csv(p / "resources.csv", na_values=["NA"])
            t0, t1 = md.get("measure_window_unix", [res.timestamp.min(), res.timestamp.max()])
            w = res[(res.timestamp >= t0) & (res.timestamp <= t1) & (res.container == "POD")]
            cpu = w.groupby("timestamp")["cpu_usage_cores"].sum().mean()
            st = pod_state(p)
            tput.append({**base, "workload": cp["workload"], "rps": cp["rps"], **s, "cpu_cores_mean": cpu,
                         "goodput_per_core_used": s["goodput_rps"] / cpu if cpu else NA, **st,
                         "errors": json.dumps(err_kinds(df))})
    if lat:
        d = pd.DataFrame(lat)
        A.write_csv(d, "opt02_wasmbox_latency_runs")
        mets = [m for m in ["p50", "p95", "p99", "engine_us_p50", "cgroup_setup_us_p50", "cgroup_release_us_p50",
                            "exec_us_p50", "cgroup_setup_us_p99", "cgroup_release_us_p99", "module_load_us_p50",
                            "cache_hit_rate"] if m in d]
        agg = rel(A.aggregate(d, ["workload", "variant"], mets), ["workload"], "variant", "base", ["p50", "p99"])
        A.write_csv(agg, "opt02_wasmbox_latency")
    if quota:
        A.write_csv(pd.DataFrame(quota).groupby(["variant", "quota_mc"], as_index=False)
                    .agg(exec_ms_median=("exec_ms_median", "median"), n_runs=("run_id", "nunique")),
                    "opt02_wasmbox_quota")
    if tput:
        d = pd.DataFrame(tput)
        A.write_csv(d, "opt02_wasmbox_throughput_runs")
        agg = A.aggregate(d, ["workload", "rps", "variant"], ["goodput_rps", "failure_rate", "p50", "p99",
                                                              "cpu_cores_mean", "goodput_per_core_used"])
        agg = rel(agg, ["workload", "rps"], "variant", "base", ["goodput_rps", "p50", "p99", "cpu_cores_mean"])
        A.write_csv(agg, "opt02_wasmbox_throughput")
    print(f"[opt02] latency={len(lat)} quota_rows={len(quota)} throughput={len(tput)}")


# --------------------------------------------------------------------------- opt03
def opt03() -> None:
    exp = "opt03_overbooking"
    c = cfg(exp)
    rows = []
    for case, rid, md, p in A.runs(exp):
        cp = md["case_params"]
        df = stats.load_requests(p / "requests.csv")
        s = stats.run_summary(df, c["measure_s"])
        dec = [json.loads(l) for l in open(p / "policy_decisions.jsonl")] if (p / "policy_decisions.jsonl").exists() else []
        res = pd.read_csv(p / "resources.csv", na_values=["NA"])
        u = res[res.container.ne("POD") & res.container.ne("queue-proxy")]
        st = pod_state(p)
        rows.append({"case": case, "run_id": rid, "scenario": cp["scenario"], "version": cp["version"], **s,
                     "rejected_503": int(df["error"].str.startswith("http_503").sum()), **st,
                     "memory_peak_mib": u["memory_peak_mib"].max() if len(u) else NA,
                     "r_max": max((d["r_new"] for d in dec), default=NA),
                     "r_mean": float(np.mean([d["r_new"] for d in dec])) if dec else NA,
                     "raises": sum(1 for d in dec if d["reason"] == "low_usage_with_queue_pressure"),
                     "raises_blocked": sum(1 for d in dec if d["reason"] == "raise_blocked_projected_peak"),
                     "oom_decisions": sum(1 for d in dec if str(d["reason"]).startswith("oom"))})
    if rows:
        d = pd.DataFrame(rows)
        A.write_csv(d, "opt03_overbooking_runs")
        agg = A.aggregate(d, ["scenario", "version"], ["goodput_rps", "failure_rate", "p99", "rejected_503",
                                                       "user_restarts", "user_oom", "r_max", "r_mean", "raises",
                                                       "raises_blocked"])
        agg = rel(agg, ["scenario"], "version", "v1", ["goodput_rps", "p99"])
        A.write_csv(agg, "opt03_overbooking_summary")
    print(f"[opt03] runs={len(rows)}")


# --------------------------------------------------------------------------- opt04
def opt04() -> None:
    exp = "opt04_s_overload"
    c = cfg(exp)
    rows = []
    for case, rid, md, p in A.runs(exp):
        cp = md["case_params"]
        df = stats.load_requests(p / "requests.csv")
        s = stats.run_summary(df, c["measure_s"])
        res = pd.read_csv(p / "resources.csv", na_values=["NA"])
        t0, t1 = md.get("measure_window_unix", [res.timestamp.min(), res.timestamp.max()])
        w = res[(res.timestamp >= t0) & (res.timestamp <= t1) & (res.container == "POD")]
        cpu = w.groupby("timestamp")["cpu_usage_cores"].sum()
        rows.append({"case": case, "run_id": rid, "variant": cp["variant"], "workload": cp["workload"],
                     "rps": cp["rps"], **s, **pod_state(p), "cpu_cores_mean": cpu.mean(),
                     "cpu_zero_fraction": float((cpu < 0.05).mean()) if len(cpu) else NA,
                     "rejected_503": int(df["error"].str.startswith("http_503").sum()),
                     "errors": json.dumps(err_kinds(df))})
    if rows:
        d = pd.DataFrame(rows)
        A.write_csv(d, "opt04_s_overload_runs")
        agg = A.aggregate(d, ["workload", "rps", "variant"], ["goodput_rps", "failure_rate", "p50", "p99",
                                                              "qp_restarts", "qp_oom", "user_restarts",
                                                              "cpu_cores_mean", "cpu_zero_fraction"])
        agg = rel(agg, ["workload", "rps"], "variant", "qp64_cc0", ["goodput_rps", "p99"])
        A.write_csv(agg, "opt04_s_overload_summary")
    print(f"[opt04] runs={len(rows)}")


def main() -> int:
    for f in (opt01, opt02, opt03, opt04):
        try:
            f()
        except Exception as e:   # one experiment's missing data must not hide the others
            print(f"[{f.__name__}] analysis error: {e!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

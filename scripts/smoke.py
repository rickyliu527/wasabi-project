"""make smoke — functional gate before any experiment (spec §2.4 acceptance, §13 first item).
Runs against the CURRENTLY installed Knative flavor (stock → groups N/W/S; fork → F + admin API).
Every check writes evidence under results/raw/smoke/<flavor>/<timestamp>/ and smoke.json summarises
PASS/FAIL. Run once per flavor: `make smoke` after `make knative-stock` and after `make knative-fork`.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))
from wasabi_exp import manifests, modules  # noqa: E402
from wasabi_exp.collector import Collector, thread_cgroups  # noqa: E402
from wasabi_exp.common import CommandLog, now_iso, update_status  # noqa: E402
from wasabi_exp.kube import Kube  # noqa: E402
from wasabi_exp.loadgen import Req, replay  # noqa: E402
from wasabi_exp import stats  # noqa: E402
from wasabi_exp.queuepoll import get_capacity, set_capacity  # noqa: E402

results: dict[str, dict] = {}


def record(name: str, ok: bool, **ev) -> None:
    results[name] = {"ok": bool(ok), **ev}
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {json.dumps(ev, default=str)[:200]}")


def call(routing, out, reqs, timeout=120):
    s = replay(reqs, routing, out, timeout_s=timeout)
    return s, stats.load_requests(out / "requests.csv")


def main() -> int:
    log = CommandLog(ROOT / "results" / "raw" / "smoke" / "commands.jsonl")
    kube = Kube(log)
    flavor = kube.kjson("get", "configmap", "wasabi-flavor", "-n", "knative-serving", ns=False)["data"]["flavor"]
    out = ROOT / "results" / "raw" / "smoke" / flavor / time.strftime("%Y%m%dT%H%M%S")
    out.mkdir(parents=True, exist_ok=True)
    cluster = kube.ensure_cluster(flavor)
    record("cluster_and_flavor", True, flavor=flavor, images=cluster["knative_images"])
    kube.assert_no_leftovers()
    col = Collector(out, 1.0)
    col.start()
    try:
        shared = "F" if flavor == "fork" else "S"
        apps = [{"app_id": "smokeA", "kind": "prime"}, {"app_id": "smokeB", "kind": "hello"},
                {"app_id": "smokeM", "kind": "memory"}]
        spec = manifests.GroupSpec(group=shared, apps=apps, run_label="smoke",
                                   resources=manifests.Resources("1000m", "2000m", "512Mi", "1Gi"))
        if shared == "F":
            spec.superpod = manifests.Superpod(512, 1024, 10000)
            spec.scaling.metric = "memory"
        y, routing = manifests.build(spec)
        modules.ensure_apps(apps)
        (out / "ksvc.yaml").write_text(y)
        kube.apply(y)
        svc = routing["smokeA"]["service"]
        kube.wait_ksvc_ready([svc])

        # 1. correctness of two different modules + same pod
        s, df = call(routing, out / "c1", [Req(0, "smokeA", "t", "prime-low", 32, 1000),
                                          Req(100, "smokeB", "t", "hello-0", 32, 1000)])
        record("two_modules_correct", len(df) == 2 and bool(df["correct"].all()), n=len(df), errors=df["error"].tolist(),
               http=df["http_status"].tolist())
        record("same_pod_serves_both", df["pod"].nunique() == 1 and df["pod"].iloc[0] != "NA", pods=df["pod"].unique().tolist())

        # 2. threaded cgroup visible during a long request, with the quota from the header
        pod = kube.ready_pods(svc)[0]
        uid, qos = pod["metadata"]["uid"], pod["status"].get("qosClass")
        record("pod_qos_burstable", qos == "Burstable", qos=qos)
        snaps: list = []
        stop = threading.Event()

        def snap():
            while not stop.is_set():
                snaps.extend(thread_cgroups(uid, qos))
                time.sleep(0.05)
        th = threading.Thread(target=snap, daemon=True)
        th.start()
        call(routing, out / "c2", [Req(0, "smokeA", "t", "prime-high", 32, 250)])
        stop.set(); th.join(2)
        (out / "thread_cgroups.json").write_text(json.dumps(snaps, indent=1))
        thr = [x for x in snaps if x.get("cgroup.type") == "threaded"]
        record("threaded_cgroup_created", len(thr) > 0, n_snapshots=len(snaps), example=thr[:1])
        record("cpu_max_from_header", any(x.get("cpu.max") == "25000 100000" for x in thr),
               seen=sorted({x.get("cpu.max") for x in thr}))
        record("thread_assigned", any(str(x.get("cgroup.threads", "")).strip().isdigit() for x in thr))

        # 3. quota actually throttles: 250m vs 1000m on a single-thread CPU job
        _, d250 = call(routing, out / "c3a", [Req(0, "smokeA", "t", "prime-high", 32, 250)])
        _, d1000 = call(routing, out / "c3b", [Req(0, "smokeA", "t", "prime-high", 32, 1000)])
        e250 = float(d250["server_exec_ms"].iloc[0]); e1000 = float(d1000["server_exec_ms"].iloc[0])
        record("quota_slows_execution", e250 > 2.5 * e1000, exec_ms_250m=e250, exec_ms_1000m=e1000,
               ratio=round(e250 / max(e1000, 1e-9), 2))

        # 4. Wasm memory limit traps (HTTP 500) without killing the container
        rs0 = sum(cs.get("restartCount", 0) for cs in kube.ready_pods(svc)[0]["status"]["containerStatuses"])
        _, dm = call(routing, out / "c4", [Req(0, "smokeM", "t", "mem-300", 256, 1000),
                                           Req(3000, "smokeM", "t", "mem-224-hold", 256, 1000)])
        rs1 = sum(cs.get("restartCount", 0) for cs in kube.ready_pods(svc)[0]["status"]["containerStatuses"])
        record("wasm_memory_limit_traps", dm["http_status"].iloc[0] == 500 and bool(dm["correct"].iloc[1]) and rs0 == rs1,
               statuses=dm["http_status"].tolist(), errors=dm["error"].tolist(), restarts=[rs0, rs1])

        # 5. fork: admission capacity API (patch F1)
        if shared == "F":
            ip = kube.ready_pods(svc)[0]["status"]["podIP"]
            c0 = get_capacity(ip)
            c1 = set_capacity(ip, 300, "smoke")
            c2 = set_capacity(ip, 512, "smoke-restore")
            record("fork_sp_capacity_api", c0["capacity_units"] == 512 and c1["capacity_units"] == 300 and
                   c2["capacity_units"] == 512, before=c0, after=c1)
        else:
            ip = kube.ready_pods(svc)[0]["status"]["podIP"]
            import requests
            try:
                txt = requests.get(f"http://{ip}:9091/metrics", timeout=3).text
                names = sorted({l.split("{")[0].split(" ")[0] for l in txt.splitlines() if l and not l.startswith("#")})
                (out / "queue_proxy_metric_names.txt").write_text("\n".join(names))
                record("queue_proxy_metrics_listed", len(names) > 0, n=len(names), queue_like=[n for n in names if "queue" in n][:10])
            except Exception as e:
                record("queue_proxy_metrics_listed", False, error=repr(e))
        kube.delete_run_resources()

        # 6. stock only: N and W groups (W must expose exactly one module)
        if flavor == "stock":
            for g in ("N", "W"):
                sp = manifests.GroupSpec(group=g, apps=apps[:2], run_label="smoke")
                y, r = manifests.build(sp)
                kube.apply(y)
                kube.wait_ksvc_ready(sorted({v["service"] for v in r.values()}))
                _, d = call(r, out / f"c6{g}", [Req(0, "smokeA", "t", "prime-low", 32, 1000),
                                                Req(50, "smokeB", "t", "hello-0", 32, 1000)])
                record(f"group_{g}_correct", bool(d["correct"].all()), errors=d["error"].tolist())
                if g == "W":
                    wrong = dict(r)
                    wrong["smokeB"] = {**r["smokeA"], "path": "/smokeB.cwasm"}   # B's module via A's service
                    _, dw = call(wrong, out / "c6W-iso", [Req(0, "smokeB", "t", "hello-0", 32, 1000)])
                    record("group_W_one_module_only", dw["http_status"].iloc[0] == 500, status=dw["http_status"].tolist())
                kube.delete_run_resources()
    finally:
        col.stop()
        kube.delete_run_resources()
    record("collector_metrics_nonempty", col.samples > 0 and (out / "resources.csv").stat().st_size > 200,
           samples=col.samples)
    ok = all(v["ok"] for v in results.values())
    (out / "smoke.json").write_text(json.dumps({"t": now_iso(), "flavor": flavor, "ok": ok, "checks": results},
                                               indent=2, default=str))
    update_status(f"smoke_{flavor}", "PASS" if ok else "FAILED", f"{sum(v['ok'] for v in results.values())}/{len(results)} checks; {out}")
    print(f"\nSMOKE {flavor}: {'PASS' if ok else 'FAIL'} — evidence in {out}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

"""Exp05 — Resource-aware queuing: microtests + heterogeneous replay.

Groups: S (count-based, fixed C), S-fair (count-based, C = floor(B / mean declared MiB of the mix)),
F (memory admission + CPU gate), F-abl (memory admission, CPU gate off = threshold 10000).
"""
from __future__ import annotations

import json
import math
import sys
import threading
import time
import zlib
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import traces  # noqa: E402
from wasabi_exp.harness import Experiment, case, INPUTS  # noqa: E402
from wasabi_exp.loadgen import Req, replay  # noqa: E402
from wasabi_exp.queuepoll import QueuePoller  # noqa: E402


class Exp05(Experiment):
    name = "exp05_queuing"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        out = [case(id="micro_admission__F", group="F", family="micro_admission"),
               case(id="micro_cpugate__F", group="F", family="micro_cpugate"),
               case(id="micro_cpugate__F-abl", group="F-abl", family="micro_cpugate"),
               case(id="micro_hol__F", group="F", family="micro_hol"),
               case(id="micro_hol__S", group="S", family="micro_hol")]
        for g, variant in (("S", "S"), ("S", "S-fair"), ("F", "F"), ("F-abl", "F-abl")):
            for m in self.cfg["mixes"]:
                for lvl in self.cfg["load_levels_rps"]:
                    out.append(case(id=f"{variant}__{m}__{lvl}", group=g, variant=variant, family="replay",
                                    mix=m, level=lvl))
        return out

    # ------------------------------------------------------------------ deploy
    def _spec(self, c, apps, rd, container_concurrency=None):
        B = int(self.cfg["memory_capacity_mib"])
        over = {"resources": self.cfg["pod"]}
        if c["group"] in ("F", "F-abl"):
            thr = self.cfg["cpu_gate_threshold_cores"] if c["group"] == "F" else 10000
            over["superpod"] = {"concurrent_resource_request": B,
                                "queue_depth_resource_units": B * int(self.cfg["queue_depth_factor"]),
                                "resource_utilization_threshold": thr}
        else:
            over["scaling"] = {"container_concurrency": int(container_concurrency or self.cfg["s_container_concurrency"])}
        return self.group_spec(c["group"], apps, over, label=rd.run_id)

    @staticmethod
    def _live_pods(kube, svc):
        return [p for p in kube.pods(f"serving.knative.dev/service={svc}")
                if not p["metadata"].get("deletionTimestamp") and p.get("status", {}).get("podIP")]

    def _pod_ip(self, kube, svc, rd, wait_s: float = 90.0):
        """The single replica's IP. A container OOM-killed during warmup (count-based S under a
        memory-heavy mix) is an outcome under test, not an environment failure: wait up to `wait_s`
        for it to be Ready again, else measure the same (restarting) pod anyway so its failures are
        counted. Only a missing/duplicated replica is an environment failure."""
        t0 = time.time()
        while True:
            ready = kube.ready_pods(svc)
            if len(ready) > 1:
                raise RuntimeError(f"expected exactly 1 ready replica, got {len(ready)}")
            if ready:
                pod = ready[0]
                break
            if time.time() - t0 > wait_s:
                live = self._live_pods(kube, svc)
                if len(live) != 1:
                    raise RuntimeError(f"expected exactly 1 replica, got {len(live)} (none ready after {wait_s:.0f}s)")
                pod = live[0]
                rd.meta["pod_not_ready_at_measure_start"] = True
                break
            time.sleep(1)
        rd.meta["pod_ready_wait_s"] = round(time.time() - t0, 1)
        rd.meta["restarts_before_measure"] = self._restarts(pod)
        return pod["status"]["podIP"], pod["metadata"]["uid"]

    @staticmethod
    def _restarts(pod) -> dict:
        return {c["name"]: c.get("restartCount", 0) for c in pod.get("status", {}).get("containerStatuses", [])}

    def _apps(self):
        cls = INPUTS["classes"]
        out = []
        for i in range(self.cfg["n_apps"]):
            cname = self.cfg["classes"][i % len(self.cfg["classes"])]
            out.append({"app_id": f"app{i:03d}", "kind": INPUTS["inputs"][cls[cname]["input"]]["kind"], "class": cname})
        return out

    def execute(self, rd, c, kube):
        return getattr(self, "_" + c["family"])(rd, c, kube)

    def _with_poller(self, rd, c, kube, routing, fn):
        svc = next(iter(routing.values()))["service"]
        ip, uid = self._pod_ip(kube, svc, rd)
        rd.meta["pod_ip"], rd.meta["pod_uid"] = ip, uid
        poll = QueuePoller(ip, "sp" if c["group"] in ("F", "F-abl") else "stock", rd.path / "queue.jsonl",
                           self.cfg["queue_poll_interval_s"])
        poll.start()
        try:
            return fn(ip)
        finally:
            poll.stop()
            rd.meta["queue_poll"] = {"samples": poll.samples, "errors": poll.errors}
            try:
                live = self._live_pods(kube, svc)
                same = [p for p in live if p["metadata"]["uid"] == uid]
                rd.meta["restarts_after_measure"] = self._restarts(same[0]) if same else None
                rd.meta["replica_changed_during_measure"] = len(live) != 1 or not same
            except Exception as e:  # bookkeeping only; never masks the measurement result
                rd.meta["restarts_after_measure_error"] = repr(e)

    # ------------------------------------------------------------------ microtests
    def _micro_admission(self, rd, c, kube):
        m = self.cfg["micro"]["admission"]
        apps = [{"app_id": "app000", "kind": "memory"}]
        routing = self.deploy(rd, kube, self._spec(c, apps, rd))
        reqs = [Req(i * m["spacing_ms"], "app000", "mem_heavy", m["input"], m["memory_request"], 500)
                for i in range(m["n_requests"])]
        s = self._with_poller(rd, c, kube, routing, lambda ip: replay(reqs, routing, rd.path, timeout_s=120))
        B = self.cfg["memory_capacity_mib"]
        depth = B * self.cfg["queue_depth_factor"]
        recs = [json.loads(l) for l in open(rd.path / "queue.jsonl") if '"capacity_units"' in l]
        max_running = max((r["running_units"] for r in recs), default=None)
        expect_rejected = max(0, m["n_requests"] - depth // m["memory_request"])
        return {"loadgen": s, "max_running_units": max_running, "capacity_units": B, "queue_depth_units": depth,
                "invariant_running_le_capacity": max_running is not None and max_running <= B,
                "expected_rejections": expect_rejected}

    def _micro_cpugate(self, rd, c, kube):
        m = self.cfg["micro"]["cpu_gate"]
        apps = [{"app_id": "app000", "kind": "prime"}, {"app_id": "app001", "kind": "prime"}]
        routing = self.deploy(rd, kube, self._spec(c, apps, rd))
        stop = threading.Event()

        def background():   # closed-loop aggressor streams keep CPU utilisation above the gate threshold
            k = 0
            while not stop.is_set():
                replay([Req(i * 5.0, "app001", "cpu_bg", m["background_input"], 64, 1000)
                        for i in range(m["background_streams"])], routing, rd.path / "background" / f"b{k:04d}",
                       timeout_s=120)
                k += 1

        def body(ip):
            th = threading.Thread(target=background, daemon=True)
            th.start()
            time.sleep(10)
            probe = [Req(float(t), "app000", "light", m["probe_input"], 32, 500)
                     for t in traces.constant_arrivals(m["probe_rps"], m["duration_s"])]
            s = replay(probe, routing, rd.path, timeout_s=120)
            stop.set()
            th.join(timeout=180)
            return s
        s = self._with_poller(rd, c, kube, routing, body)
        return {"loadgen": s, "cpu_gate_threshold": self.cfg["cpu_gate_threshold_cores"] if c["group"] == "F" else 10000}

    def _micro_hol(self, rd, c, kube):
        m = self.cfg["micro"]["hol"]
        apps = [{"app_id": "app000", "kind": "memory"}, {"app_id": "app001", "kind": "prime"}]
        cc = max(1, self.cfg["memory_capacity_mib"] // m["big"]["memory_request"])   # S: same nominal capacity
        routing = self.deploy(rd, kube, self._spec(c, apps, rd, container_concurrency=cc))
        reqs = [Req(i * 5.0, "app000", "big_fill", m["big"]["input"], m["big"]["memory_request"], 500)
                for i in range(m["fill_with"])]
        reqs.append(Req(50.0, "app000", "big", m["big"]["input"], m["big"]["memory_request"], 500))
        reqs += [Req(60.0 + i * 5.0, "app001", "small", m["small"]["input"], m["small"]["memory_request"], 500)
                 for i in range(m["n_small"])]
        s = self._with_poller(rd, c, kube, routing, lambda ip: replay(reqs, routing, rd.path, timeout_s=120))
        return {"loadgen": s}

    # ------------------------------------------------------------------ formal replay
    def _schedule(self, apps, mix, rps, dur, seed):
        rng = np.random.default_rng(seed)
        cls = INPUTS["classes"]
        w = np.array(self.cfg["mixes"][mix], dtype=float)
        names = self.cfg["classes"]
        ts = traces.constant_arrivals(rps, dur)
        draws = rng.choice(len(names), size=len(ts), p=w / w.sum())
        per_class = {n: [a["app_id"] for a in apps if a["class"] == n] for n in names}
        out, rr = [], {n: 0 for n in names}
        for t, d in zip(ts, draws):
            n = names[d]
            app = per_class[n][rr[n] % len(per_class[n])]
            rr[n] += 1
            out.append(Req(float(t), app, n, cls[n]["input"], cls[n]["memory_request"], cls[n]["cpu_quota"]))
        return out

    def _replay(self, rd, c, kube):
        apps = self._apps()
        cc = None
        if c["variant"] == "S-fair":
            w = np.array(self.cfg["mixes"][c["mix"]], dtype=float)
            mean_decl = float(sum(wi * INPUTS["classes"][n]["memory_request"]
                                  for wi, n in zip(w / w.sum(), self.cfg["classes"])))
            cc = max(1, math.floor(self.cfg["memory_capacity_mib"] / mean_decl))
            rd.meta["s_fair_container_concurrency"] = cc
        routing = self.deploy(rd, kube, self._spec(c, apps, rd, container_concurrency=cc))
        rps = self.cfg["load_levels_rps"][c["level"]]
        seed = self.seed + zlib.crc32(f"{c['mix']}|{c['level']}".encode()) % 1000  # stable across processes
        replay(self._schedule(apps, c["mix"], rps, self.cfg["warmup_s"], seed + 1), routing, rd.path / "warmup",
               timeout_s=self.cfg["request_timeout_s"])
        s = self._with_poller(rd, c, kube, routing, lambda ip: replay(
            self._schedule(apps, c["mix"], rps, self.cfg["measure_s"], seed), routing, rd.path,
            timeout_s=self.cfg["request_timeout_s"]))
        return {"loadgen": s, "container_concurrency": cc}


if __name__ == "__main__":
    sys.exit(Exp05().main())

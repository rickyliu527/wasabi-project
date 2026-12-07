"""Exp06 — Static overbooking sweep + dynamic admission-cap policy (via fork patch F1)."""
from __future__ import annotations

import json
import sys
import threading
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
from wasabi_exp import traces  # noqa: E402
from wasabi_exp.collector import _meminfo, _read_int, _read_kv, pod_cgroup_dir  # noqa: E402
from wasabi_exp.harness import Experiment, case, INPUTS  # noqa: E402
from wasabi_exp.loadgen import Req, replay  # noqa: E402
from wasabi_exp.policy import DynamicOverbooking, PolicyConfig  # noqa: E402
from wasabi_exp.queuepoll import QueuePoller, get_capacity, set_capacity  # noqa: E402


class Exp06(Experiment):
    name = "exp06_overbooking"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        out = []
        for sc in self.cfg["scenarios"]:
            for r in self.cfg["ratios"]:
                out.append(case(id=f"static_r{r:.2f}__{sc}", group="F", policy="static", ratio=r, scenario=sc,
                                depth="2x"))
                out.append(case(id=f"static_r{r:.2f}__{sc}__fixeddepth", group="F", policy="static", ratio=r,
                                scenario=sc, depth="fixed"))
            out.append(case(id=f"dynamic__{sc}", group="F", policy="dynamic", ratio=None, scenario=sc, depth="fixed"))
        return out

    def _schedule(self, scenario: str, dur: float, seed: int) -> list[Req]:
        sc = self.cfg["scenarios"][scenario]
        b = self.cfg["burst"]
        n = self.cfg["n_apps"]
        rng = np.random.default_rng(seed)
        out = []
        for i in range(n):
            app = f"app{i:03d}"
            inp = sc["actual_inputs"][i % len(sc["actual_inputs"])]
            if sc["pattern"] == "steady":
                rate = np.full(int(dur), (b["high_rps"] * b["burst_s"] + b["low_rps"] * (b["cycle_s"] - b["burst_s"]))
                               / b["cycle_s"] / n)
            else:
                phase = 0.0 if sc["pattern"] == "synchronized" else i * b["cycle_s"] / n
                rate = traces.per_app_burst_rate(b["cycle_s"], b["burst_s"], b["high_rps"] / n, b["low_rps"] / n,
                                                 phase, dur)
            count = int(round(rate.sum()))
            for t in traces.rates_to_arrivals(rate, 1.0, count, rng):
                out.append(Req(float(t), app, inp, inp, self.cfg["declared_mib"], 500))
        return sorted(out, key=lambda r: r.scheduled_ms)

    def execute(self, rd, c, kube):
        B = int(self.cfg["budget_B_mib"])
        r = c["ratio"] if c["policy"] == "static" else self.cfg["dynamic"]["r_init"]
        cap = int(round(r * B))
        depth = 2 * cap if c["depth"] == "2x" else int(self.cfg["queue_sensitivity_fixed_depth_factor"] * B)
        apps = [{"app_id": f"app{i:03d}", "kind": "memory"} for i in range(self.cfg["n_apps"])]
        spec = self.group_spec("F", apps, {"resources": self.cfg["pod"], "superpod": {
            "concurrent_resource_request": cap, "queue_depth_resource_units": depth,
            "resource_utilization_threshold": self.cfg["cpu_gate_threshold_cores"]}}, label=rd.run_id)
        routing = self.deploy(rd, kube, spec)
        svc = next(iter(routing.values()))["service"]
        pod = kube.ready_pods(svc)[0]
        ip, uid = pod["status"]["podIP"], pod["metadata"]["uid"]
        rd.meta.update(B_mib=B, capacity_units=cap, queue_depth_units=depth, pod_uid=uid)
        rd.save_meta()
        assert get_capacity(ip)["capacity_units"] == cap, "admission capacity on queue-proxy != configured"

        stop = threading.Event()
        safety = {"stopped": False, "reason": None}

        def watchdog():  # host safety (spec §9 step 3): never provoke host OOM
            while not stop.is_set():
                avail = _meminfo().get("MemAvailable", 1e12)
                if avail < self.cfg["host_safety"]["min_mem_available_mib"]:
                    safety.update(stopped=True, reason=f"MemAvailable {avail} MiB < reserve", t=time.time())
                    gen_stop.set()
                    return
                stop.wait(self.cfg["host_safety"]["check_interval_s"])

        gen_stop = threading.Event()
        threads = [threading.Thread(target=watchdog, daemon=True)]
        if c["policy"] == "dynamic":
            threads.append(threading.Thread(target=self._controller, args=(rd, kube, svc, ip, uid, B, stop), daemon=True))
        poll = QueuePoller(ip, "sp", rd.path / "queue.jsonl", 0.5)
        poll.start()
        for t in threads:
            t.start()
        try:
            replay(self._schedule(c["scenario"], self.cfg["warmup_s"], self.seed + 7), routing, rd.path / "warmup",
                   timeout_s=self.cfg["request_timeout_s"], stop_event=gen_stop)
            s = replay(self._schedule(c["scenario"], self.cfg["measure_s"], self.seed), routing, rd.path,
                       timeout_s=self.cfg["request_timeout_s"], stop_event=gen_stop)
        finally:
            stop.set()
            poll.stop()
        res = {"loadgen": s, "safety_stop": safety}
        if safety["stopped"]:
            res.update(validity="partial_safety_stop", invalid_reason=safety["reason"])
        return res

    def _controller(self, rd, kube, svc, ip, uid, B, stop):
        pc = PolicyConfig(budget_mib=B, **self.cfg["dynamic"])
        pol = DynamicOverbooking(pc)
        lim = self.cfg["mem_limit_mib"] * 1048576
        pod = kube.ready_pods(svc)[0]
        cid = {c["name"]: c["containerID"].split("://")[-1] for c in pod["status"]["containerStatuses"]}
        user = [n for n in cid if n != "queue-proxy"][0]
        cdir = pod_cgroup_dir(uid, pod["status"].get("qosClass", "Burstable")) / f"cri-containerd-{cid[user]}.scope"
        last_oom = _read_kv(cdir / "memory.events").get("oom_kill", 0)
        last_restarts = 0
        f = open(rd.path / "policy_decisions.jsonl", "a", encoding="utf-8")
        set_capacity(ip, pol.cap_units(), "init")
        win_pressure = False
        t_next = time.time() + pc.period_s
        while not stop.is_set():
            try:
                q = get_capacity(ip)
                win_pressure |= q["inflight_units"] > q["running_units"]
            except Exception:
                pass
            if time.time() < t_next:
                stop.wait(0.5)
                continue
            t_next += pc.period_s
            cur = _read_int(cdir / "memory.current") or 0
            oom = _read_kv(cdir / "memory.events").get("oom_kill", 0)
            try:
                p = kube.ready_pods(svc)
                restarts = sum(cs.get("restartCount", 0) for x in p for cs in x["status"]["containerStatuses"])
            except Exception:
                restarts = last_restarts
            rec = pol.step(time.time(), cur / lim, win_pressure, oom > last_oom or restarts > last_restarts)
            if restarts > last_restarts:   # container restarted (e.g. OOM kill) → new cgroup scope
                try:
                    pod = kube.ready_pods(svc)[0]
                    cid = {x["name"]: x["containerID"].split("://")[-1] for x in pod["status"]["containerStatuses"]}
                    cdir = cdir.parent / f"cri-containerd-{cid[user]}.scope"
                    oom = _read_kv(cdir / "memory.events").get("oom_kill", 0)
                except Exception:
                    pass
            last_oom, last_restarts, win_pressure = oom, restarts, False
            try:
                rec["api"] = set_capacity(ip, rec["cap_units"], rec["reason"])
            except Exception as e:
                rec["api_error"] = repr(e)
            f.write(json.dumps(rec) + "\n")
            f.flush()
        f.close()


if __name__ == "__main__":
    sys.exit(Exp06().main())

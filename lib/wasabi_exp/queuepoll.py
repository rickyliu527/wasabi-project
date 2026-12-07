"""Queue-state poller for one serving pod.

F / F-abl: fork queue-proxy admin API (patch F1) GET http://<podIP>:8022/sp-capacity
           → capacity_units, running_units, inflight_units (running+queued), queue_depth_units
S:         stock queue-proxy Prometheus endpoint http://<podIP>:9091/metrics (raw text saved;
           metric names are listed at smoke time — we do not assume a queue-depth metric exists)
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path

import requests


class QueuePoller(threading.Thread):
    def __init__(self, pod_ip: str, mode: str, out: Path, interval_s: float = 0.2):
        super().__init__(daemon=True)
        self.pod_ip, self.mode, self.out, self.interval = pod_ip, mode, out, interval_s
        self._halt = threading.Event()
        self.errors = 0
        self.samples = 0

    def run(self) -> None:
        with open(self.out, "a", encoding="utf-8") as f:
            while not self._halt.is_set():
                t = time.time()
                try:
                    if self.mode == "sp":
                        r = requests.get(f"http://{self.pod_ip}:8022/sp-capacity", timeout=1)
                        rec = {"t": t, **r.json()}
                    else:
                        r = requests.get(f"http://{self.pod_ip}:9091/metrics", timeout=1)
                        rec = {"t": t, "metrics": {l.split(" ")[0]: l.split(" ")[-1] for l in r.text.splitlines()
                                                   if l and not l.startswith("#") and "queue" in l}}
                    f.write(json.dumps(rec) + "\n")
                    self.samples += 1
                except Exception as e:  # noqa: BLE001
                    self.errors += 1
                    f.write(json.dumps({"t": t, "error": type(e).__name__}) + "\n")
                self._halt.wait(self.interval)

    def stop(self) -> None:
        self._halt.set()
        self.join(timeout=5)


def set_capacity(pod_ip: str, units: int, reason: str) -> dict:
    r = requests.put(f"http://{pod_ip}:8022/sp-capacity", params={"units": units, "reason": reason}, timeout=2)
    r.raise_for_status()
    return r.json()


def get_capacity(pod_ip: str) -> dict:
    return requests.get(f"http://{pod_ip}:8022/sp-capacity", timeout=2).json()


def set_policy(pod_ip: str, name: str, max_bypass_ms: int | None = None) -> dict:
    """[F3] switch the queue-proxy admission policy (legacy|fifo|firstfit|smallest); only allowed while idle."""
    params = {"name": name}
    if max_bypass_ms:
        params["max_bypass_ms"] = int(max_bypass_ms)
    r = requests.put(f"http://{pod_ip}:8022/sp-policy", params=params, timeout=2)
    r.raise_for_status()
    return r.json()

"""kubectl wrapper with safety guards (spec §3 last bullet, §12).

* Every call pins --context and (where applicable) -n <namespace>.
* `ensure_cluster(flavor)` refuses to run if the context, namespace or the
  installed Knative flavor (stock vs fork) do not match what the case needs.
* Deletions are only by label `wasabi-exp/run` inside the experiment namespace.
"""
from __future__ import annotations

import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from .common import ROOT, CommandLog, load_yaml, now_iso

ENV = load_yaml(ROOT / "deployment" / "env.yaml")
NS = ENV["namespace"]
CTX = ENV["kube_context"]


class ClusterMismatch(RuntimeError):
    pass


class Kube:
    def __init__(self, log: CommandLog):
        self.log = log

    def k(self, *args: str, ns: bool = True, check: bool = True, timeout: float = 120,
          input: str | None = None, quiet: bool = False) -> subprocess.CompletedProcess:
        cmd = ["kubectl", "--context", CTX]
        if ns:
            cmd += ["-n", NS]
        return self.log.run(cmd + list(args), check=check, timeout=timeout, input=input, quiet=quiet)

    def kjson(self, *args: str, ns: bool = True) -> Any:
        return json.loads(self.k(*args, "-o", "json", ns=ns, quiet=True).stdout)

    # ---------------------------------------------------------------- guards
    def ensure_cluster(self, flavor: str) -> dict:
        """flavor in {'stock','fork'}; returns a dict saved into run metadata."""
        cur = subprocess.run(["kubectl", "config", "current-context"], capture_output=True, text=True).stdout.strip()
        if cur != CTX:
            raise ClusterMismatch(f"current kube context '{cur}' != expected '{CTX}' (deployment/env.yaml)")
        self.k("get", "ns", NS, ns=False)
        cm = self.kjson("get", "configmap", "wasabi-flavor", "-n", "knative-serving", ns=False)
        installed = cm["data"]["flavor"]
        if installed != flavor:
            raise ClusterMismatch(
                f"Knative flavor installed='{installed}' but case needs '{flavor}'. "
                f"Run: make knative-{flavor}  (scripts/switch_knative.sh {flavor})")
        imgs = {}
        for d in ["controller", "autoscaler", "activator", "webhook"]:
            dep = self.kjson("get", "deployment", d, "-n", "knative-serving", ns=False)
            imgs[d] = dep["spec"]["template"]["spec"]["containers"][0]["image"]
        qp = self.kjson("get", "configmap", "config-deployment", "-n", "knative-serving", ns=False)
        imgs["queue-proxy"] = qp["data"].get("queue-sidecar-image", qp["data"].get("queueSidecarImage", "NA"))
        expected = load_yaml(ROOT / "deployment" / f"knative-{flavor}.images.yaml") if \
            (ROOT / "deployment" / f"knative-{flavor}.images.yaml").exists() else {}
        for comp, want in (expected or {}).items():
            if want and imgs.get(comp) != want:
                raise ClusterMismatch(f"{comp} image {imgs.get(comp)} != expected {want}")
        node = self.kjson("get", "nodes", ns=False)["items"][0]
        return {"context": CTX, "namespace": NS, "knative_flavor": installed, "knative_images": imgs,
                "node": node["metadata"]["name"], "node_info": node["status"]["nodeInfo"],
                "node_capacity": node["status"]["capacity"], "node_allocatable": node["status"]["allocatable"]}

    def assert_no_leftovers(self) -> None:
        """No load generator or experiment services left from an earlier case."""
        ks = self.kjson("get", "ksvc", "-l", "wasabi-exp/managed=true")["items"]
        if ks:
            raise RuntimeError(f"leftover ksvc in {NS}: {[i['metadata']['name'] for i in ks]} — run `make clean-ns`")
        # pods of a deleted ksvc keep running (Terminating) for a while; their memory/CPU would be sampled by the
        # collector of the NEXT case (seen in the first exp02 trial: 2 smoke pods inside a 10-app residency run).
        self.wait_no_managed_pods(300)
        out = subprocess.run(["pgrep", "-f", "wasabi_exp.loadgen|k6 run"], capture_output=True, text=True).stdout.split()
        import os
        mine = str(os.getpid())
        if [p for p in out if p != mine]:
            raise RuntimeError(f"another load generator is running: pids {out}")

    # --------------------------------------------------------------- deploy
    def apply(self, manifest_yaml: str, save_to: Path | None = None) -> None:
        if save_to:
            save_to.write_text(manifest_yaml, encoding="utf-8")
        self.k("apply", "-f", "-", input=manifest_yaml)

    def dry_run_server(self, manifest_yaml: str) -> str:
        return self.k("apply", "--dry-run=server", "-o", "yaml", "-f", "-", input=manifest_yaml).stdout

    def wait_ksvc_ready(self, names: list[str], timeout: float = 600) -> None:
        deadline = time.time() + timeout
        pending = set(names)
        while pending and time.time() < deadline:
            items = self.kjson("get", "ksvc")["items"]
            for it in items:
                n = it["metadata"]["name"]
                conds = {c["type"]: c["status"] for c in it.get("status", {}).get("conditions", [])}
                if n in pending and conds.get("Ready") == "True":
                    pending.discard(n)
            if pending:
                time.sleep(2)
        if pending:
            raise TimeoutError(f"ksvc not Ready after {timeout}s: {sorted(pending)}")

    def ksvc_urls(self) -> dict[str, str]:
        return {i["metadata"]["name"]: i["status"].get("url", "") for i in self.kjson("get", "ksvc")["items"]}

    def pods(self, selector: str = "wasabi-exp/managed=true") -> list[dict]:
        return self.kjson("get", "pods", "-l", selector)["items"]

    def ready_pods(self, service: str) -> list[dict]:
        out = []
        for p in self.pods(f"serving.knative.dev/service={service}"):
            if p["metadata"].get("deletionTimestamp"):
                continue
            conds = {c["type"]: c["status"] for c in p.get("status", {}).get("conditions", [])}
            if conds.get("Ready") == "True":
                out.append(p)
        return out

    def wait_scaled_to_zero(self, service: str, timeout: float = 900) -> float:
        """Objective cold-state evidence: no pod objects at all for the service."""
        t0 = time.time()
        while time.time() - t0 < timeout:
            if not self.pods(f"serving.knative.dev/service={service}"):
                return time.time() - t0
            time.sleep(1)
        raise TimeoutError(f"{service} did not scale to zero within {timeout}s")

    def save_state(self, dest: Path) -> None:
        """events/ksvc/revisions/pods/kpa snapshot for the run (spec §2.3 step 5)."""
        dest.mkdir(parents=True, exist_ok=True)
        for what in ["events", "ksvc", "revision", "pods", "podautoscaler", "configuration"]:
            cp = self.k("get", what, "-o", "yaml", check=False, quiet=True)
            (dest / f"{what}.yaml").write_text(cp.stdout + cp.stderr, encoding="utf-8")

    def save_pod_logs(self, dest: Path, selector: str = "wasabi-exp/managed=true") -> None:
        dest.mkdir(parents=True, exist_ok=True)
        for p in self.pods(selector):
            name = p["metadata"]["name"]
            for c in [c["name"] for c in p["spec"]["containers"]]:
                cp = self.k("logs", name, "-c", c, "--timestamps", check=False, quiet=True, timeout=60)
                (dest / f"{name}.{c}.log").write_text(cp.stdout + cp.stderr, encoding="utf-8")

    def delete_run_resources(self) -> None:
        self.k("delete", "ksvc", "-l", "wasabi-exp/managed=true", "--wait=true", "--timeout=300s", check=False)
        self.k("delete", "configmap,resourcequota", "-l", "wasabi-exp/ephemeral=true", "--wait=true", check=False)
        try:
            self.wait_no_managed_pods(300)
        except RuntimeError as e:   # cleanup must not mask the run's own result; the next case re-checks and refuses
            print(f"[kube] {e}", file=sys.stderr)

    def wait_no_managed_pods(self, timeout: float) -> None:
        t0 = time.time()
        while True:
            left = [p["metadata"]["name"] for p in self.pods()]
            if not left:
                return
            if time.time() - t0 > timeout:
                raise RuntimeError(f"experiment pods still present after {timeout:.0f}s: {left[:5]} — run `make clean-ns`")
            time.sleep(2)


class PodWatcher(threading.Thread):
    """Streams pod lifecycle events (create / scheduled / started / ready / deleted)
    to events.jsonl with client wall-clock receive time. Unique Pod UIDs are the
    basis for Pod-creation counts (spec Exp04 step 4)."""

    def __init__(self, out: Path, selector: str = "wasabi-exp/managed=true"):
        super().__init__(daemon=True)
        self.out, self.selector = out, selector
        self.proc: subprocess.Popen | None = None

    def run(self) -> None:
        cmd = ["kubectl", "--context", CTX, "-n", NS, "get", "pods", "-l", self.selector,
               "--watch", "--output-watch-events", "-o", "json"]
        self.proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, bufsize=1)
        buf, depth = [], 0
        with open(self.out, "a", encoding="utf-8") as f:
            for line in self.proc.stdout:  # kubectl prints pretty JSON objects back to back
                buf.append(line)
                depth += line.count("{") - line.count("}")
                if depth == 0 and buf:
                    try:
                        ev = json.loads("".join(buf))
                    except json.JSONDecodeError:
                        buf = []
                        continue
                    buf = []
                    obj = ev.get("object", {})
                    md, st = obj.get("metadata", {}), obj.get("status", {})
                    conds = {c["type"]: c for c in st.get("conditions", [])}
                    f.write(json.dumps({
                        "recv": now_iso(), "recv_unix_ms": int(time.time() * 1000), "type": ev.get("type"),
                        "pod": md.get("name"), "uid": md.get("uid"),
                        "service": md.get("labels", {}).get("serving.knative.dev/service"),
                        "created": md.get("creationTimestamp"), "deleted": md.get("deletionTimestamp"),
                        "phase": st.get("phase"),
                        "scheduled": conds.get("PodScheduled", {}).get("lastTransitionTime"),
                        "initialized": conds.get("Initialized", {}).get("lastTransitionTime"),
                        "containers_ready": conds.get("ContainersReady", {}).get("lastTransitionTime"),
                        "ready": conds.get("Ready", {}).get("lastTransitionTime") if conds.get("Ready", {}).get("status") == "True" else None,
                        "container_started": {c["name"]: c.get("state", {}).get("running", {}).get("startedAt")
                                              for c in st.get("containerStatuses", [])},
                        "restarts": sum(c.get("restartCount", 0) for c in st.get("containerStatuses", [])),
                    }) + "\n")
                    f.flush()

    def stop(self) -> None:
        if self.proc:
            self.proc.terminate()

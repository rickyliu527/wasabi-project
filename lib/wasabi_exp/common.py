"""Run bookkeeping: config loading/hashing, run directories, metadata, command logging.

Raw layout (spec §12): results/raw/<experiment>/<case>/<run_id>/
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
import os
import shlex
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
RAW = ROOT / "results" / "raw"
CSV = ROOT / "results" / "csv"
FIG = ROOT / "results" / "figures"
STATUS_FILE = ROOT / "docs" / "status.json"


def now_iso() -> str:
    return _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="milliseconds")


def load_yaml(p: Path | str) -> dict:
    with open(p, encoding="utf-8") as f:
        return yaml.safe_load(f)


def config_hash(obj: Any) -> str:
    blob = json.dumps(obj, sort_keys=True, default=str).encode()
    return hashlib.sha256(blob).hexdigest()[:16]


def git_sha(path: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(path), "rev-parse", "HEAD"], capture_output=True,
                              text=True, timeout=10).stdout.strip() or "NA"
    except Exception:
        return "NA"


def upstream_shas() -> dict:
    up = ROOT / "upstream" / "wasabi"
    return {"wasabi": git_sha(up), "wasmbox": git_sha(up / "wasmbox"),
            "fork": git_sha(up / "resource-aware-knative-serving"), "project": git_sha(ROOT)}


class CommandLog:
    """Every real command, its stdout/stderr and exit code is appended here (spec §12)."""

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True)

    def run(self, cmd: list[str] | str, check: bool = True, timeout: float | None = 600,
            input: str | None = None, quiet: bool = False) -> subprocess.CompletedProcess:
        shell = isinstance(cmd, str)
        t0 = time.time()
        try:
            cp = subprocess.run(cmd, shell=shell, capture_output=True, text=True, timeout=timeout, input=input)
            rc, out, err = cp.returncode, cp.stdout, cp.stderr
        except subprocess.TimeoutExpired as e:
            rc, out, err = 124, (e.stdout or b"").decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or ""), f"TIMEOUT after {timeout}s"
            cp = subprocess.CompletedProcess(cmd, rc, out, err)
        rec = {"t": now_iso(), "dur_s": round(time.time() - t0, 3), "rc": rc,
               "cmd": cmd if shell else " ".join(shlex.quote(c) for c in cmd),
               "stdout": out[-20000:], "stderr": err[-20000:]}
        with open(self.path, "a", encoding="utf-8") as f:
            f.write(json.dumps(rec) + "\n")
        if not quiet and rc != 0:
            print(f"[cmd rc={rc}] {rec['cmd']}\n{err[-2000:]}", file=sys.stderr)
        if check and rc != 0:
            raise RuntimeError(f"command failed rc={rc}: {rec['cmd']}\n{err[-2000:]}")
        return cp


class RunDir:
    """One (experiment, case, run_id) directory with metadata and validity."""

    def __init__(self, experiment: str, case: str, run_id: str, cfg: dict, seed: int):
        self.experiment, self.case, self.run_id = experiment, case, run_id
        self.path = RAW / experiment / case / run_id
        self.cfg, self.seed = cfg, seed
        self.chash = config_hash(cfg)
        self.meta: dict[str, Any] = {}

    def done(self) -> bool:
        """Resume support: a run is skipped iff it finished VALID with the same config hash.
        Invalid/interrupted attempts are retried; start() renames the old attempt so raw data is kept."""
        m = self.path / "metadata.json"
        if not m.exists():
            return False
        md = json.loads(m.read_text(encoding="utf-8"))
        return md.get("config_hash") == self.chash and md.get("end") is not None and md.get("validity") == "valid"

    def start(self, extra: dict | None = None) -> "RunDir":
        if self.path.exists():  # re-run: keep the old attempt, never overwrite raw data
            self.path.rename(self.path.with_name(self.path.name + f".attempt-{int(time.time())}"))
        (self.path / "logs").mkdir(parents=True, exist_ok=True)
        (self.path / "manifests").mkdir(exist_ok=True)
        with open(self.path / "config.yaml", "w", encoding="utf-8") as f:
            yaml.safe_dump(self.cfg, f, sort_keys=False)
        self.meta = {"experiment": self.experiment, "case": self.case, "run_id": self.run_id,
                     "start": now_iso(), "end": None, "seed": self.seed, "config_hash": self.chash,
                     "git": upstream_shas(), "validity": "running", "invalid_reason": None}
        if extra:
            self.meta.update(extra)
        self.save_meta()
        return self

    @property
    def cmdlog(self) -> CommandLog:
        return CommandLog(self.path / "logs" / "commands.jsonl")

    def save_meta(self) -> None:
        self.path.mkdir(parents=True, exist_ok=True)
        (self.path / "metadata.json").write_text(json.dumps(self.meta, indent=2, default=str), encoding="utf-8")

    def finish(self, validity: str = "valid", reason: str | None = None, **extra) -> None:
        self.meta.update(extra)
        self.meta["end"] = now_iso()
        self.meta["validity"] = validity
        self.meta["invalid_reason"] = reason
        self.save_meta()


def update_status(experiment: str, status: str, note: str) -> None:
    """Experiment status ledger (PASS/FAILED/BLOCKED/NOT_RUN, spec §13)."""
    assert status in {"PASS", "FAILED", "BLOCKED", "NOT_RUN", "RUNNING", "PARTIAL"}
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    data = json.loads(STATUS_FILE.read_text(encoding="utf-8")) if STATUS_FILE.exists() else {}
    hist = data.get(experiment, {}).get("history", [])
    hist.append({"t": now_iso(), "status": status, "note": note})
    data[experiment] = {"status": status, "note": note, "updated": now_iso(), "history": hist[-50:]}
    STATUS_FILE.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def run_order(cases: list, seed: int) -> list:
    """Randomised but reproducible case order (spec §3)."""
    import random
    r = random.Random(seed)
    out = list(cases)
    r.shuffle(out)
    return out

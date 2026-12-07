"""Wasm module store on the node (backs PVC `wasmws-wasm-pvc`).

Layout under env.modules_host_path:
  kinds/<kind>.cwasm            AOT modules built by `make build` (wasmtime 24.0.0)
  all/<app_id>.cwasm            shared view (S/F mount `all`)
  per-app/<app_id>/<app_id>.cwasm  W view: exactly one module per service
Each logical app gets its own FILE (copy of its kind's module) so distinct apps
really are distinct modules for the runtime and the page cache.
"""
from __future__ import annotations

import hashlib
import json
import os
import shutil
from pathlib import Path

from .common import ROOT, load_yaml

ENV = load_yaml(ROOT / "deployment" / "env.yaml")
BASE = Path(ENV["modules_host_path"])


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with open(p, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def kind_module(kind: str) -> Path:
    p = BASE / "kinds" / f"{kind}.cwasm"
    if not p.exists():
        raise FileNotFoundError(f"{p} missing — run `make build`")
    return p


def ensure_apps(apps: list[dict]) -> dict[str, str]:
    """Materialise module files for apps; returns {app_id: sha256} (checked per case, spec §3)."""
    out = {}
    for a in apps:
        src = kind_module(a["kind"])
        for dst in (BASE / "all" / f"{a['app_id']}.cwasm", BASE / "per-app" / a["app_id"] / f"{a['app_id']}.cwasm"):
            dst.parent.mkdir(parents=True, exist_ok=True)
            if not dst.exists() or dst.stat().st_size != src.stat().st_size or sha256(dst) != sha256(src):
                shutil.copyfile(src, dst)
        out[a["app_id"]] = sha256(BASE / "all" / f"{a['app_id']}.cwasm")
        if out[a["app_id"]] != sha256(src):
            raise RuntimeError(f"module checksum mismatch for {a['app_id']}")
    return out


def fresh_module(kind: str, new_id: str) -> Path:
    """Exp01 warm-box/new-module: a never-seen module id, evicted from page cache
    so the first load really reads storage (evidence recorded by caller)."""
    dst = BASE / "all" / f"{new_id}.cwasm"
    shutil.copyfile(kind_module(kind), dst)
    evict_page_cache(dst)
    return dst


def evict_page_cache(p: Path) -> bool:
    fd = os.open(p, os.O_RDONLY)
    try:
        os.fsync(fd)
        os.posix_fadvise(fd, 0, 0, os.POSIX_FADV_DONTNEED)
        return True
    finally:
        os.close(fd)


def remove_app(app_id: str) -> None:
    for p in (BASE / "all" / f"{app_id}.cwasm", BASE / "per-app" / app_id / f"{app_id}.cwasm"):
        if p.exists():
            p.unlink()

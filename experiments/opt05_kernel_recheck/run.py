"""opt05 — kernel / image re-check for the per-request threaded-cgroup cost.

The formal Exp07 (kernel 7.0.0-1013, formal WasmBox image) measured ~11 ms P99 per-request cgroup cost;
the optimisation batch (kernel 7.0.0-1017, rebuilt image with P6/P7 disabled) measured ~0.4 ms.
This re-runs Exp07 scenarios II (no cgroup) and III (per-request cgroup) at A=0% with both images on the
current kernel, so the two changes can be separated.
"""
from __future__ import annotations

import os
import platform
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "lib"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "exp07_isolation"))
from run import Exp07  # noqa: E402
from wasabi_exp import manifests  # noqa: E402
from wasabi_exp.common import load_yaml  # noqa: E402
from wasabi_exp.harness import case, ROOT  # noqa: E402


class Opt05(Exp07):
    name = "opt05_kernel_recheck"
    exp_dir = Path(__file__).resolve().parent

    def cases(self):
        out = [case(id=f"{sc}__A000__{img}", group="S", family="noisy", scenario=sc, level=0, image=img)
               for img in ("formal", "opt") for sc in ("II", "III")]
        # opt image with P6 (module cache) + P7 (cgroup pool) on, under the Exp07 load
        out.append(case(id="III__A000__opt_cachepool", group="S", family="noisy", scenario="III", level=0,
                        image="opt", cache_pool=True))
        # same, with the host cgroup2 mounted with favordynmods (the batch toggles the mount; checked per run)
        out.append(case(id="III__A000__opt_cachepool_fdm", group="S", family="noisy", scenario="III", level=0,
                        image="opt", cache_pool=True, fdm=True))
        # favordynmods alone (P6/P7 off), to attribute the effect
        out.append(case(id="III__A000__opt_fdm", group="S", family="noisy", scenario="III", level=0,
                        image="opt", fdm=True))
        return out

    def group_spec(self, group, apps, overrides=None, label="run"):
        if self._c is not None and self._c.get("cache_pool"):
            overrides = dict(overrides or {})
            overrides["wasmbox"] = {**overrides.get("wasmbox", {}), "module_cache": True, "cgroup_pool": True}
        return super().group_spec(group, apps, overrides, label)

    _c = None

    def _deploy(self, rd, kube, c):
        self._c = c
        ref = load_yaml(ROOT / self.cfg["images"][c["image"]])["wasmbox"]
        manifests.IMAGES["wasmbox"] = ref
        rd.meta["wasmbox_image"] = ref
        rd.meta["kernel"] = platform.release()
        rd.meta["wasmbox_cache_pool"] = bool(c.get("cache_pool"))
        fdm = any("favordynmods" in ln for ln in open("/proc/mounts") if " cgroup2 " in ln)
        rd.meta["host_cgroup2_favordynmods"] = fdm
        if fdm != bool(c.get("fdm")):
            raise RuntimeError(f"host favordynmods={fdm}, case needs {bool(c.get('fdm'))}")
        return super()._deploy(rd, kube, c)


if __name__ == "__main__":
    sys.exit(Opt05().main())

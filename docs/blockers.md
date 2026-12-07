# Blockers & deviations log

Each entry: date, affected items, evidence, action, status. Entries are never deleted; resolved ones are marked.

## B1 — No Linux/cgroup-v2 execution environment on the host (RESOLVED 2026-12-03 via dedicated OCI VM)
- Resolution: user chose a dedicated Oracle Cloud VM instead of WSL2 (spec-preferred). Provisioned by
  `scripts/oci/provision.sh` in a dedicated compartment: VM.Standard.E5.Flex 4 OCPU (8 vCPU, AMD EPYC 9J14),
  32 GB, 100 GB boot, Ubuntu 24.04.5, kernel 7.0.0-1013-oracle, cgroup2fs with cpuset/cpu/io/memory/pids.
  Ingress limited to TCP/22 from the operator IP; state in `deployment/oci-state.env`. The Windows host was not changed.
- Affects: preflight (Linux parts), build, smoke, pilot, and serving runs of exp01_cold_start, exp02_memory_density,
  exp03_throughput, exp04_autoscaling, exp05_queuing, exp06_overbooking, exp07_isolation, exp08_correlation.
- Evidence (`results/environment.txt`): Windows 11 Home 10.0.26300, AMD Ryzen 7 7735HS 8C/16T, 31.2 GiB RAM,
  firmware virtualization enabled, but the Windows optional feature **VirtualMachinePlatform is not installed**:
  `wsl -d Ubuntu-22.04` → `Wsl/Service/CreateInstance/CreateVm/HCS/HCS_E_SERVICE_NOT_AVAILABLE`;
  Docker Desktop engine pipe absent; the agent session is not elevated (`Admin: False`).
- Why it blocks: WasmBox needs host cgroup v2 with threaded cpu controller, systemd cgroup driver and
  containerd (docs/upstream_analysis.md W5); Knative needs Kubernetes. None can run on bare Windows.
- Action required by the user (admin + reboot): `scripts/setup_wsl.ps1` (or the two `dism.exe` commands in
  docs/runbook.md §1), reboot, then continue with runbook §2. Alternative preferred by the spec: a dedicated
  Ubuntu 24.04 VM (8+ vCPU, 16–32 GiB).
- Done without Linux: upstream pinned & analysed, patches authored, all runners/analysis/scripts written,
  unit tests pass (19), dry-runs list all 626 planned runs, Azure 2019 trace downloaded and Exp08 traces generated
  and validated.

## D1 — Paper image ≠ pinned source (deviation, documented)
Authors' KServices use `aminb7/wasm_ws:wasmedge_exp1_500_v12` (WasmEdge + memory pre-allocation) that the pinned
WasmBox source cannot reproduce (W10). All Wasm groups use the pinned source with `WASM_RUNTIME=wasmtime`.

## D2 — Minimal patches (deviation, documented, reversible)
WasmBox P1–P3/P4 and fork F1–F2 (`patches/`), rationale in docs/upstream_analysis.md. Upstream behaviour is the
default for every switch except HONOR_RESOURCE_HEADERS (needed for Exp05–07 per-request quotas/limits).

## D3 — Azure trace URL moved
The 2019 blob URL now returns HTTP 409 "Public access is not permitted"; the dataset was fetched from the GitHub
release asset listed in AzureFunctionsDataset2019.md (sha256 aff8b3ca7240a41a109e4ee598e0a96e45fcb92e7b8395ac19cb3748cd260d89).

## D4 — Azure window rate is lower than synthetic
20 apps from the authors' HashApp list, day 1 minutes 0–10: 2625 invocations (4.4 RPS) vs 40 RPS synthetic.
Spec allows only down-scaling, so the real rate is kept (scale 1.0); comparisons across patterns use
normalised metrics (savings ratios, CV, correlation), not absolute RPS.

## D5 — WasmBox linear-memory leak fixed by P5 (deviation, documented, 2026-12-03)
Pinned WasmBox relies on Go finalizers to free wasmtime objects; with the authors' `MEMORY_LIMIT=650000` the forced GC
never runs and every request's linear memory stays resident until the container is OOM-killed (W13; evidence
`results/raw/pilot/20261203T022844/pilot_raw.csv`). Without a fix, every memory/throughput metric of the W/S/F groups would
measure the leak, not the design. P5 adds `WASM_EAGER_FREE` (image default false = upstream behaviour) and the manifests
enable it for all Wasm groups. Native group N is unaffected. Results are therefore "pinned source + P1–P5", not the paper image.

## D6 — Docker CE pinned to 28.x (environment, 2026-12-03)
docker-ce ≥ 29 requires containerd.io ≥ 2.1, but the spec pins containerd 1.7.x. `setup_tools.sh` installs the newest
docker-ce 28.x (28.5.2) with containerd.io 1.7.29. Docker is only used to build/push images; the kubelet uses containerd directly.

## D7 — Oracle image iptables (environment, 2026-12-03)
Oracle-provided Ubuntu ends INPUT/FORWARD with REJECT. `setup_cluster.sh` inserts ACCEPT rules for the pod CIDR
(10.244.0.0/16) and service CIDR (10.96.0.0/12) before them (runtime + /etc/iptables/rules.v4, original kept as
rules.v4.orig-wasabi). External exposure unchanged: the VCN security list admits only TCP/22 from the operator IP.

## D8 — Resource sizing adjusted after trial runs (deviation, documented, 2026-12-03, before formal runs)
Single node: 4.05 CPU of requests available to experiments. CPU *requests* (not limits) lowered uniformly per experiment
(exp02, exp04/08) and exp08 count-based groups given memory-derived hard concurrency so the mixed workload cannot OOM by
construction. Details and evidence: docs/runbook.md "pilot 決策紀錄" items 7–10. Trial runs kept under results/raw/_trial_20261203/.

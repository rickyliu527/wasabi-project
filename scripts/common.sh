#!/usr/bin/env bash
# Shared helpers for setup scripts. Every command is echoed and appended to
# results/raw/setup/<script>.log together with its exit code.
set -euo pipefail
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LOGDIR="$ROOT/results/raw/setup"
mkdir -p "$LOGDIR"
# scripts run under sudo must not leave root-owned files in the project tree
if [[ $EUID -eq 0 && -n "${SUDO_USER:-}" ]]; then trap 'chown -R "$SUDO_USER": "$ROOT/results" "$ROOT/deployment" "$ROOT/.venv" 2>/dev/null || true' EXIT; fi
LOG="$LOGDIR/$(basename "${0%.*}").log"

# pinned versions (verified URLs, see docs/versions.lock)
K8S_MINOR="v1.30"
KNATIVE_VERSION="knative-v1.15.2"
KOURIER_VERSION="knative-v1.15.1"
FLANNEL_VERSION="v0.25.7"
GO_VERSION="1.22.8"
KO_VERSION="0.15.4"
K6_VERSION="v0.54.0"
WASMTIME_VERSION="v24.0.0"
POD_CIDR="10.244.0.0/16"
CLUSTER_NAME="wasabi"
KCTX="kubernetes-admin@${CLUSTER_NAME}"
NS="wasabi-exp"
REGISTRY="localhost:5000"
MODULES_DIR="/var/lib/wasabi/functions"

log() { printf '[%s] %s\n' "$(date -Is)" "$*" | tee -a "$LOG"; }
run() {
  log "+ $*"
  set +e
  "$@" 2>&1 | tee -a "$LOG"
  local rc=${PIPESTATUS[0]}
  set -e
  log "  rc=$rc"
  return "$rc"
}
die() { log "FATAL: $*"; exit 1; }

require_linux() {
  [[ "$(uname -s)" == "Linux" ]] || die "must run on Linux (see docs/runbook.md §1)"
  [[ "$(stat -fc %T /sys/fs/cgroup)" == "cgroup2fs" ]] || die "cgroup v2 unified hierarchy required (/sys/fs/cgroup is $(stat -fc %T /sys/fs/cgroup)); on WSL2 see scripts/setup_wsl.ps1"
  [[ "$(ps -p 1 -o comm=)" == "systemd" ]] || die "systemd must be PID 1 (WSL: /etc/wsl.conf [boot] systemd=true)"
  grep -qw cpu /sys/fs/cgroup/cgroup.controllers || die "cpu controller not available in cgroup v2"
}
kc() { kubectl --context "$KCTX" "$@"; }

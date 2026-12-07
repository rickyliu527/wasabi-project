#!/usr/bin/env bash
# Remove ONLY experiment-managed resources inside the experiment namespace (spec §3: no global prune).
source "$(dirname "$0")/common.sh"
[[ "$(kubectl config current-context)" == "$KCTX" ]] || die "context is not $KCTX"
run kc -n "$NS" delete ksvc -l wasabi-exp/managed=true --wait=true --timeout=300s
run kc -n "$NS" delete configmap,resourcequota -l wasabi-exp/ephemeral=true --wait=true
pkill -f "wasabi_exp.loadgen" || true
log "namespace $NS cleaned (managed resources only)"

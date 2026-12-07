#!/usr/bin/env bash
# Stock Knative Serving v1.15.2 (official release manifests) + Kourier.
source "$(dirname "$0")/knative_common.sh"
require_linux
cur=$(knative_current)
[[ "$cur" == "stock" ]] && { log "stock Knative already installed"; exit 0; }
[[ "$cur" != "none" ]] && die "flavor '$cur' installed — use scripts/switch_knative.sh stock"
mkdir -p "$ROOT/deployment/knative-installed"
for f in serving-crds serving-core; do
  curl -fsSL "https://github.com/knative/serving/releases/download/${KNATIVE_VERSION}/${f}.yaml" -o "$ROOT/deployment/knative-installed/${f}.yaml"
done
sha256sum "$ROOT"/deployment/knative-installed/*.yaml | tee -a "$LOG" > "$ROOT/deployment/knative-stock.sha256"
run kc apply -f "$ROOT/deployment/knative-installed/serving-crds.yaml"
run kc wait --for=condition=Established crd --all --timeout=120s
run kc apply -f "$ROOT/deployment/knative-installed/serving-core.yaml"
knative_configure stock
# negative check: stock CRD must NOT know the fork fields
if kc explain revision.spec.concurrentResourceRequest >/dev/null 2>&1; then die "stock CRD exposes fork field?!"; fi
log "stock Knative ${KNATIVE_VERSION} ready"

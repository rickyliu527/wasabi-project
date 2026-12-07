#!/usr/bin/env bash
# Resource-aware Knative fork (pinned submodule + patches F1/F2) built with ko and pushed to the local registry.
# ALL components (controller, webhook, autoscaler, activator, queue-proxy) come from the fork build.
source "$(dirname "$0")/knative_common.sh"
require_linux
cur=$(knative_current)
[[ "$cur" == "fork" ]] && { log "fork Knative already installed"; exit 0; }
[[ "$cur" != "none" ]] && die "flavor '$cur' installed — use scripts/switch_knative.sh fork"

SRC="$ROOT/build/fork-src"
PIN=$(git -C "$ROOT/upstream/wasabi/resource-aware-knative-serving" rev-parse HEAD)
rm -rf "$SRC"
run git clone --quiet --shared --no-checkout "$ROOT/upstream/wasabi/resource-aware-knative-serving" "$SRC"
run git -C "$SRC" checkout --quiet "$PIN"
for p in "$ROOT"/patches/fork/*.patch; do run git -C "$SRC" apply --index "$p"; done
git -C "$SRC" diff --cached > "$ROOT/results/raw/setup/fork-applied.diff"

# unit tests of the patched admission path (F1) + every upstream breaker/semaphore test that is valid.
# 5 upstream ResourceBreaker tests construct the breaker without MetricValue and panic (nil deref) on the
# UNPATCHED pinned commit as well (docs/upstream_analysis.md K10) — run and logged, but not a gate.
# K11: an oversized waiter swallows the single wake-up token and starves fitting waiters (upstream
# semaphore) — deterministic repro test, expected to fail, logged, not a gate.
GATE='^(TestResourceBreaker(NoOverAdmissionUnderCapacityChanges|LowerThenRaiseCapacity|QueueDepthAccessor|InvalidConstructor|ReserveOverload|UpdateConcurrency)|TestResourceSemaphore.*|TestBreaker.*|TestSemaphore.*|TestHandlerBreaker.*|TestF3.*)$'
KNOWN_BAD='^TestResourceBreaker(OverloadMixed|Overload|Queueing|NoOverload|Cancel|K11OversizedWaiterStarvesFittingWaiter)$'
( cd "$SRC" && run go test ./pkg/queue/ -run "$GATE" -count=1 -timeout 300s ) || die "fork queue tests failed"
( cd "$SRC" && run go test ./pkg/queue/ -run "$KNOWN_BAD" -count=1 -timeout 120s ) || log "known upstream test defects reproduced (K10/K11), not a gate"

mkdir -p "$ROOT/deployment/knative-installed"
export KO_DOCKER_REPO="${REGISTRY}/knative-fork"
log "+ ko resolve -R -f config/core/ (KO_DOCKER_REPO=$KO_DOCKER_REPO)"
( cd "$SRC" && ko resolve --platform=linux/amd64 -R -f config/core/ > "$ROOT/deployment/knative-installed/fork-serving-core.yaml" 2>>"$LOG" )   || die "ko resolve failed (see $LOG)"
ncrd=$(grep -c "^kind: CustomResourceDefinition" "$ROOT/deployment/knative-installed/fork-serving-core.yaml")
(( ncrd >= 10 )) || die "fork manifest has only $ncrd CRDs (expected the full serving CRD set)"
log "fork manifest: $ncrd CRDs"
grep -o "${REGISTRY}/knative-fork[^\" ]*" "$ROOT/deployment/knative-installed/fork-serving-core.yaml" | sort -u > "$ROOT/docs/fork-image-digests.txt"
run kc apply -f "$ROOT/deployment/knative-installed/fork-serving-core.yaml" -l knative.dev/crd-install=true || true
run kc wait --for=condition=Established crd --all --timeout=120s
run kc apply -f "$ROOT/deployment/knative-installed/fork-serving-core.yaml"
knative_configure fork
# positive check: fork CRD fields exist and every Knative image is a fork build
run kc explain revision.spec.concurrentResourceRequest
run kc explain revision.spec.resourceUtilizationThreshold
if grep -v "knative-fork" "$ROOT/deployment/knative-fork.images.yaml" | grep -q ":"; then
  die "some Knative component is not a fork image: $(cat "$ROOT/deployment/knative-fork.images.yaml")"
fi
log "fork Knative ($PIN + patches) ready"

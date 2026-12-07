#!/usr/bin/env bash
# switch_knative.sh stock|fork — tear down the installed flavor and install the other one
# (spec §1: never run stock and fork concurrently; versions verified after install).
source "$(dirname "$0")/knative_common.sh"
require_linux
want="${1:?usage: switch_knative.sh stock|fork}"
cur=$(knative_current)
[[ "$cur" == "$want" ]] && { log "already $want"; exit 0; }
[[ "$(kubectl config current-context)" == "$KCTX" ]] || die "current context is not $KCTX"
log "switching Knative: $cur -> $want"
[[ "$cur" != "none" ]] && knative_teardown
bash "$(dirname "$0")/setup_knative_${want}.sh"

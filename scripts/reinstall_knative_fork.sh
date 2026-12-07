#!/usr/bin/env bash
# Tear down the installed Knative and install the fork again (rebuilds fork images from patches/fork/*,
# incl. the F1-F3 unit-test gate). Used when fork patches change while the fork is already installed.
source "$(dirname "$0")/knative_common.sh"
require_linux
log "reinstall fork: current flavor $(knative_current)"
[[ "$(knative_current)" != "none" ]] && knative_teardown
bash "$(dirname "$0")/setup_knative_fork.sh"

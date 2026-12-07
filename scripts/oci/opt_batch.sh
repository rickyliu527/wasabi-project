#!/usr/bin/env bash
# Optimisation batch (opt01-opt04). Fork phase first (F3 + WasmBox opt image), then stock for opt04.
# Each experiment runs twice (2nd = resume: retries invalid runs only). Any infrastructure step failing aborts.
set -euo pipefail
cd ~/w/wasabi-project
NONFDM=base,cache,pool,cache_pool
FDM=base_fdm,cache_pool_fdm
trap 'bash scripts/cgroup_favordynmods.sh off || true' EXIT
bash scripts/cgroup_favordynmods.sh off
echo "=== fork phase $(date -u)"; [[ "$(kubectl -n knative-serving get cm wasabi-flavor -o jsonpath='{.data.flavor}')" == fork ]]
for pass in 1 2; do
  echo "--- pass $pass opt01 $(date -u)"; make opt01 || true
  echo "--- pass $pass opt03 $(date -u)"; make opt03 || true
  echo "--- pass $pass opt02 non-fdm $(date -u)"; OPT02_VARIANTS=$NONFDM make opt02 || true
  echo "--- pass $pass opt02 fdm $(date -u)"; bash scripts/cgroup_favordynmods.sh on
  OPT02_VARIANTS=$FDM make opt02 || true
  bash scripts/cgroup_favordynmods.sh off
done
echo "=== stock phase $(date -u)"; make knative-stock; make smoke
for pass in 1 2; do echo "--- pass $pass opt04 $(date -u)"; make opt04 || true; done
echo "=== analyze $(date -u)"; make analyze-opt
.venv/bin/python scripts/diag_runs.py results/raw /tmp/diag_all.csv || true
echo "optbatch done $(date -u)"

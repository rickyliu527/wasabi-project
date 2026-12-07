#!/usr/bin/env bash
# Local watcher: returns when JOB finishes or a new INVALID run appears (prints a progress summary).
JOB=${1:-allstock}; INTERVAL=${2:-300}
cd "$(dirname "$0")/../.."
base=$(bash scripts/oci/remote.sh sh "grep -c INVALID ~/w/logs/$JOB.log || true" 2>/dev/null | tail -1)
while true; do
  out=$(bash scripts/oci/remote.sh sh "test -f ~/w/logs/$JOB.rc && echo DONE=\$(cat ~/w/logs/$JOB.rc); echo INVALID=\$(grep -c INVALID ~/w/logs/$JOB.log); for e in results/raw/exp0*; do [ -d \$e ] && echo \"\$(basename \$e) runs=\$(ls -d \$e/*/r0? 2>/dev/null | wc -l) valid=\$(grep -l '\"validity\": \"valid\"' \$e/*/r0?/metadata.json 2>/dev/null | wc -l)\"; done" 2>/dev/null)
  inv=$(echo "$out" | sed -n 's/^INVALID=//p')
  if echo "$out" | grep -q '^DONE=' || { [ -n "$inv" ] && [ "$inv" -gt "${base:-0}" ]; }; then
    echo "$out"; bash scripts/oci/remote.sh sh "grep INVALID ~/w/logs/$JOB.log | tail -5; tail -3 ~/w/logs/$JOB.log"; exit 0
  fi
  sleep "$INTERVAL"
done

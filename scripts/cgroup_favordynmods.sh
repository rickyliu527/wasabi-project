#!/usr/bin/env bash
# on|off|status — toggle the cgroup2 'favordynmods' mount option on the node (opt02 host variant).
# Uses mount(2) directly (scripts/cgroup2_remount.py): util-linux re-adds existing options on remount.
set -euo pipefail
case "${1:-status}" in
  on)  sudo python3 "$(dirname "$0")/cgroup2_remount.py" favordynmods ;;
  off) sudo python3 "$(dirname "$0")/cgroup2_remount.py" "" ;;   # original mount had no cgroup2-specific options
  status) ;;
esac
awk '$2=="/sys/fs/cgroup" && $3=="cgroup2"{print "cgroup2 options:", $4}' /proc/mounts

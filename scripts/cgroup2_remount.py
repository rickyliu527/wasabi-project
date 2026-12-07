"""Remount /sys/fs/cgroup (cgroup2) via mount(2) with an explicit option string (util-linux merges the
existing options on remount, so it cannot clear 'favordynmods'). Usage: sudo python3 cgroup2_remount.py [opts]"""
import ctypes
import os
import sys

MS_NOSUID, MS_NODEV, MS_NOEXEC, MS_REMOUNT, MS_RELATIME = 2, 4, 8, 32, 1 << 21
data = sys.argv[1] if len(sys.argv) > 1 else ""
libc = ctypes.CDLL(None, use_errno=True)
r = libc.mount(b"cgroup2", b"/sys/fs/cgroup", b"cgroup2", MS_REMOUNT | MS_NOSUID | MS_NODEV | MS_NOEXEC | MS_RELATIME,
               data.encode() if data else None)
if r != 0:
    sys.exit(f"mount failed: {os.strerror(ctypes.get_errno())}")

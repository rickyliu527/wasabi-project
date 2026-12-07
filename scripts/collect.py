"""Standalone collector CLI (the runners start the same collector automatically).
Usage: python scripts/collect.py <out_dir> [--interval 1.0] [--seconds N]"""
import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "lib"))
from wasabi_exp.collector import Collector  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("out")
ap.add_argument("--interval", type=float, default=1.0)
ap.add_argument("--seconds", type=float, default=60)
a = ap.parse_args()
c = Collector(Path(a.out), a.interval)
c.start()
time.sleep(a.seconds)
c.stop()
print(f"{c.samples} samples → {a.out}/resources.csv, autoscaler.csv, host.csv")

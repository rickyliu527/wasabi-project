"""make analyze — rebuild every CSV/figure ONLY from real raw results (spec §12).
Runs each experiment's analyze.py in a fresh interpreter; a failing analyzer does not hide others."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
rc = 0
for d in sorted((ROOT / "experiments").glob("exp0*")):
    print(f"== {d.name}")
    p = subprocess.run([sys.executable, str(d / "analyze.py")], cwd=d)
    rc |= p.returncode
sys.exit(rc)

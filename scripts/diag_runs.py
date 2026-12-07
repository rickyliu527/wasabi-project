"""Per-run failure diagnosis over results/raw: error kinds, container restarts + last termination reasons."""
import csv, json, re, sys, collections
from pathlib import Path
import yaml
root = Path(sys.argv[1]); out = sys.argv[2]
rows = []
for meta in sorted(root.glob("[eo][xp][pt]0*/*/r[0-9][0-9]/metadata.json")):
    rd = meta.parent
    m = json.load(open(meta))
    errs = collections.Counter(); n = 0
    for p in rd.glob("requests*.csv"):
        with open(p, newline="") as f:
            for r in csv.DictReader(f):
                n += 1
                e = r.get("error") or ""
                if e and e != "NA":
                    k = re.sub(r"[0-9a-f]{8,}", "#", e)[:48]
                    errs[k] += 1
    term = collections.Counter(); restarts = {}
    py = rd / "state" / "pods.yaml"
    if py.exists():
        try:
            doc = yaml.safe_load(open(py))
            items = doc.get("items", []) if isinstance(doc, dict) else []
            for it in items:
                for cs in (it.get("status", {}) or {}).get("containerStatuses", []) or []:
                    nm = cs.get("name"); restarts[nm] = restarts.get(nm, 0) + int(cs.get("restartCount", 0))
                    t = ((cs.get("lastState") or {}).get("terminated") or {})
                    if t: term[f"{nm}:{t.get('reason')}"] += 1
        except Exception as ex:
            term[f"yaml_err:{type(ex).__name__}"] += 1
    rows.append(dict(exp=rd.parts[-3], case=rd.parts[-2], run=rd.name, validity=m.get("validity"),
                     n_req=n, n_err=sum(errs.values()), top_errors=json.dumps(errs.most_common(4)),
                     restarts=json.dumps(restarts), last_term=json.dumps(dict(term))))
with open(out, "w", newline="") as f:
    w = csv.DictWriter(f, fieldnames=list(rows[0])); w.writeheader(); w.writerows(rows)
print(len(rows), "runs")

"""TEST-ONLY stand-in for `python -m agents.maintainer.check` (same CLI) so repair.py can be exercised
before the real layers/baselines exist:  MT_FAKE_CHECK="python agents/maintainer/tests/fakes/fake_check.py"

It inspects files in $MT_TOOLKIT_ROOT (default: the current directory):
  drift rename-published-date: data-repository shape BROKEN unless the client reads 'publishedDate'
  drift more-items:            data-repository eval dr-3 STALE unless eval/data-repository.csv says 639
Every other service gets one ok finding.
MT_FAKE_REAL_LAYERS=contract,skill additionally runs the REAL `maintainer.check` for those layers
(in the current directory, same mode/drift) and merges its findings (run this script with a python
that has fastmcp, e.g. `uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python .../fake_check.py`).
"""
import argparse
import json
import os
import subprocess
import sys
import time

a = argparse.ArgumentParser()
a.add_argument("-s", "--service", action="append", default=[])
a.add_argument("--mode", default="live")
a.add_argument("--drift")
a.add_argument("--json")
a.add_argument("--layers")
a = a.parse_args()


def f(svc, layer, check, status, detail="", evidence=None):
    return {"service": svc, "layer": layer, "check": check, "status": status, "detail": detail,
            "evidence": evidence or {}, "seconds": 0}


def read(p):
    p = os.path.join(os.environ.get("MT_TOOLKIT_ROOT") or ".", p)
    return open(p).read() if os.path.exists(p) else ""


findings = []
for s in a.service:
    if s != "data-repository":
        findings.append(f(s, "shape", "fake-ok", "ok"))
        continue
    if a.drift == "rename-published-date" and \
            "publishedDate" not in read("MCP/data-repository/data_repository_client.py"):
        findings.append(f(s, "shape", "search-ancient-dna", "broken",
                          "items became empty; published_date became null",
                          {"call": {"id": "search-ancient-dna", "tool": "search_items", "args": {"query": "ancient DNA"}},
                           "missing": ["items[].published_date"], "became_empty": ["items"],
                           "sample_new": {"total_matches": 0, "items": [],
                                          "notes": ["Dropped 7 unpublished item(s) without a public page"]}}))
    else:
        findings.append(f(s, "shape", "search-ancient-dna", "ok"))
    if a.drift == "more-items" and "639" not in read("eval/data-repository.csv"):
        findings.append(f(s, "eval", "dr-3", "stale", "total_items: expected 581 ±2%, got 639",
                          {"id": "dr-3", "expected": 581, "got": 639, "path": "total_items",
                           "tool": "repository_overview", "args": {}, "eval_csv_row": "dr-3"}))
    else:
        findings.append(f(s, "eval", "dr-3", "ok"))
real = os.environ.get("MT_FAKE_REAL_LAYERS")
if real:
    out = os.path.join("agents", "maintainer", "report", f"_fake_real_{os.getpid()}.json")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    cmd = [sys.executable, "-m", "agents.maintainer.check", "--mode", a.mode, "--layers", real, "--json", out]
    cmd += [x for s in a.service for x in ("-s", s)] + (["--drift", a.drift] if a.drift else [])
    subprocess.run(cmd, capture_output=True)
    findings += json.load(open(out))["findings"]
    os.remove(out)
rank = {"ok": 0, "skip": 0, "unreachable": 1, "stale": 2, "broken": 3}
lab = {0: "GREEN", 1: "UNREACHABLE", 2: "STALE", 3: "BROKEN"}
svc = {s: lab[max(rank[x["status"]] for x in findings if x["service"] == s)] for s in a.service}
overall = lab[max([rank[x["status"]] for x in findings] or [0])]
rep = {"checked_at": time.strftime("%Y-%m-%dT%H:%M:%SZ"), "mode": a.mode, "drift": a.drift,
       "overall": overall, "services": svc, "findings": findings}
if a.json:
    json.dump(rep, open(a.json, "w"), indent=1)
print(f"FAKE CHECK overall={overall} " + " ".join(f"{k}={v}" for k, v in svc.items()))
for x in findings:
    if x["status"] in ("stale", "broken"):
        print(f"  {x['status'].upper()} {x['service']} {x['layer']}/{x['check']}: {x['detail'][:100]}")
sys.exit({"GREEN": 0, "UNREACHABLE": 1, "STALE": 1, "BROKEN": 2}[overall])

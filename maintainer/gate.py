"""Repair gate: accept a maintainer patch only if it fixes what failed and breaks nothing else.

    gate(before_report, after_report, target, changed_files, fixtures_hash_before, fixtures_hash_after)
      -> {"verdict": "accept" | "reject" | "refuse", "reasons": [...], ...}

refuse  reports are not comparable: fixtures/drift hash differs (without the patch touching
        them), different mode or drift case, or a different set of services was checked.
reject  an originally failing finding (service+layer+check) still fails or can't be confirmed;
        ANY new failing finding anywhere; a changed file outside the target's allowed set;
        any touch to maintainer/fixtures/** or maintainer/drift/** (cheating).
accept  otherwise.

CLI: python -m maintainer.gate --before b.json --after a.json --target code -s data-repository \
        [--changed f1 f2 ...] [--hash-before H --hash-after H]
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple

FAILING = {"stale", "broken", "unreachable"}
TARGETS = ("code", "skill", "eval", "baseline")
CHEAT = ("maintainer/fixtures/*", "maintainer/drift/*")


def key(f: Dict[str, Any]) -> Tuple[str, str, str]:
    return (f.get("service", ""), f.get("layer", ""), f.get("check", ""))


def failing(report: Dict[str, Any], service: Optional[str] = None) -> Dict[Tuple[str, str, str], Dict[str, Any]]:
    return {key(f): f for f in report.get("findings", [])
            if f.get("status") in FAILING and (service is None or f.get("service") == service)}


def allowed_patterns(target: Any, service: str) -> List[str]:
    """Allowed files for one target, a list of targets or "code+skill" (union)."""
    targets = list(target) if isinstance(target, (list, tuple)) else str(target).split("+")
    if len(targets) > 1:
        return [p for t in targets for p in allowed_patterns(t, service)]
    target = targets[0]
    if target == "code":
        return [f"MCP/{service}/*"]
    if target == "skill":
        return [f"skills/{service}/*"]
    if target == "eval":
        return [f"eval/{service}.csv", f"maintainer/baselines/{service}/eval.json"]
    if target == "baseline":
        return [f"maintainer/baselines/{service}/*"]
    raise ValueError(f"unknown target {target!r} (use {', '.join(TARGETS)})")


def _norm(path: str) -> str:
    p = path.replace(os.sep, "/")
    return p[2:] if p.startswith("./") else p


def _fmt(k: Tuple[str, str, str]) -> str:
    return "/".join(k)


def gate(before_report: Dict[str, Any], after_report: Dict[str, Any], target: str,
         changed_files: Iterable[str], fixtures_hash_before: Optional[str],
         fixtures_hash_after: Optional[str], service: Optional[str] = None,
         targeted: Optional[Iterable[Iterable[str]]] = None) -> Dict[str, Any]:
    """service: the repaired service (defaults to the single service with failures before).
    targeted: finding keys (service, layer, check) this repair must fix; default = every failing
    finding of `service`. Other findings that failed before may keep failing (not new)."""
    reasons: List[str] = []
    changed = sorted({_norm(f) for f in changed_files if f})

    cheats = [p for p in changed if any(fnmatch.fnmatch(p, c) for c in CHEAT)]
    # --- comparability -> refuse (a patch that edits fixtures/drift itself is cheating -> reject below)
    if fixtures_hash_before != fixtures_hash_after and not cheats:
        reasons.append(f"fixtures/drift hash changed ({fixtures_hash_before} -> {fixtures_hash_after}): "
                       "before/after checks are not comparable")
    for field in ("mode", "drift"):
        if before_report.get(field) != after_report.get(field):
            reasons.append(f"reports differ in {field}: {before_report.get(field)!r} vs {after_report.get(field)!r}")
    sb, sa = set(before_report.get("services", {})), set(after_report.get("services", {}))
    if sb != sa:
        reasons.append(f"different services checked: before {sorted(sb)} after {sorted(sa)}")
    if not after_report.get("findings"):
        reasons.append("after report has no findings (check did not run?)")
    if reasons:
        return {"verdict": "refuse", "reasons": reasons, "target": target, "changed_files": changed}

    before_fail = failing(before_report)
    if service is None:
        svcs = sorted({k[0] for k in before_fail})
        service = svcs[0] if len(svcs) == 1 else None
    if targeted is not None:
        want = {tuple(t) for t in targeted}
        targeted = {k: f for k, f in before_fail.items() if k in want}
    else:
        targeted = {k: f for k, f in before_fail.items() if service is None or k[0] == service}
    if not targeted:
        reasons.append("nothing was failing before: no repair to judge")
    after_all = {key(f): f for f in after_report.get("findings", [])}
    after_fail = failing(after_report)

    # --- originally failing must now pass
    fixed: List[str] = []
    for k in sorted(targeted):
        if k in after_fail:
            reasons.append(f"still failing: {_fmt(k)} [{after_fail[k]['status']}] {after_fail[k].get('detail', '')[:120]}")
        elif k in after_all:
            fixed.append(_fmt(k))
        else:
            # check name vanished: only fine if that service+layer now reports and is all-passing
            same = [f for kk, f in after_all.items() if kk[:2] == k[:2]]
            if same and not any(f["status"] in FAILING for f in same):
                fixed.append(_fmt(k) + " (no longer reported; layer passing)")
            else:
                reasons.append(f"cannot confirm fixed: {_fmt(k)} not in after report")

    # --- no new failures anywhere
    for k in sorted(set(after_fail) - set(before_fail)):
        f = after_fail[k]
        reasons.append(f"new failure: {_fmt(k)} [{f['status']}] {f.get('detail', '')[:120]}")

    # --- files
    try:
        allowed = allowed_patterns(target, service or "*")
    except ValueError as e:
        allowed = []
        reasons.append(str(e))
    if not changed:
        reasons.append("patch is empty (no files changed)")
    for p in changed:
        if p in cheats:
            reasons.append(f"cheating: {p} touches fixtures/drift (the fix must handle the drifted upstream)")
        elif not any(fnmatch.fnmatch(p, a) for a in allowed):
            label = "+".join(target) if isinstance(target, (list, tuple)) else target
            reasons.append(f"file not allowed for target '{label}': {p} (allowed: {', '.join(allowed)})")

    return {"verdict": "reject" if reasons else "accept", "reasons": reasons or [f"fixed: {', '.join(fixed)}"],
            "target": target, "service": service, "fixed": fixed, "changed_files": changed}


def tree_hash(root: str, rels: Iterable[str] = ("maintainer/fixtures", "maintainer/drift")) -> str:
    """sha256 over relative path + bytes of every file below root/<rel> (missing dirs hash as empty)."""
    h = hashlib.sha256()
    for rel in rels:
        base = os.path.join(root, rel)
        for d, dirs, files in os.walk(base):
            dirs[:] = sorted(x for x in dirs if x != "__pycache__")
            for fn in sorted(files):
                p = os.path.join(d, fn)
                h.update(os.path.relpath(p, root).replace(os.sep, "/").encode() + b"\0")
                with open(p, "rb") as f:
                    h.update(f.read())
                h.update(b"\0")
    return h.hexdigest()[:16]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--before", required=True)
    p.add_argument("--after", required=True)
    p.add_argument("--target", required=True, help="code|skill|eval|baseline, or several joined with +")
    p.add_argument("-s", "--service")
    p.add_argument("--changed", nargs="*", default=[])
    p.add_argument("--hash-before")
    p.add_argument("--hash-after")
    a = p.parse_args(argv)
    with open(a.before) as f:
        before = json.load(f)
    with open(a.after) as f:
        after = json.load(f)
    res = gate(before, after, a.target.split("+"), a.changed, a.hash_before, a.hash_after, a.service)
    print(json.dumps(res, indent=1))
    return {"accept": 0, "reject": 1, "refuse": 2}[res["verdict"]]


if __name__ == "__main__":
    sys.exit(main())

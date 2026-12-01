"""Repair gate: accept a maintainer patch only if it fixes what failed and breaks nothing else.

    gate(before_report, after_report, target, changed_files, fixtures_hash_before, fixtures_hash_after)
      -> {"verdict": "accept" | "reject" | "refuse", "reasons": [...], ...}

refuse  reports are not comparable: fixtures/drift hash differs (without the patch touching
        them), different mode or drift case, or a different set of services was checked.
reject  an originally failing finding (service+layer+check) is not back with status ok (still
        failing, skipped or vanished: deleting/disabling a check is not a fix); fewer findings for
        a repaired service+layer than before (deleted checks; target baseline excepted); ANY new
        failing finding anywhere; a changed file outside the target's allowed set (paths are
        normalised, `*` never crosses `/`, `..`/absolute/backslash paths are rejected); bytecode;
        any touch to agents/maintainer/fixtures/** or agents/maintainer/drift/** (cheating).
accept  otherwise.

CLI: python -m agents.maintainer.gate --before b.json --after a.json --target code -s data-repository \
        [--changed f1 f2 ...] [--hash-before H --hash-after H]
"""
from __future__ import annotations

import argparse
import fnmatch
import hashlib
import json
import os
import posixpath
import re
import sys
from typing import Any, Dict, Iterable, List, Optional, Tuple

FAILING = {"stale", "broken", "unreachable"}
TARGETS = ("code", "skill", "eval", "baseline")
CHEAT = ("agents/maintainer/fixtures/**", "agents/maintainer/drift/**")
_REFEREE = re.compile(r"\b(import\s+(?:agents|maintainer)\b|from\s+(?:agents|maintainer)\b|agents\.maintainer|sys\.modules|MT_[A-Z_]+)")
_BLOCK = re.compile(r"^code block L\d+-\d+$")  # skill layer: key moves when lines shift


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
    if not service or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", service) or ".." in service:
        raise ValueError(f"gate needs a concrete service name, got {service!r}")
    if target == "code":
        return [f"MCP/{service}/**"]
    if target == "skill":
        return [f"skills/{service}/**"]
    if target == "eval":
        return [f"eval/{service}.csv", f"agents/maintainer/baselines/{service}/eval.json"]
    if target == "baseline":
        return [f"agents/maintainer/baselines/{service}/**"]
    raise ValueError(f"unknown target {target!r} (use {', '.join(TARGETS)})")


def norm_path(path: str) -> Optional[str]:
    """Repo-relative posix path, or None if it is absolute, escapes the repo or has backslashes."""
    if not path or "\\" in path or path.startswith("/") or re.match(r"^[A-Za-z]:", path):
        return None
    p = posixpath.normpath(path)
    return None if p == ".." or p.startswith("../") or p == "." else p


def path_match(path: str, pattern: str) -> bool:
    """Glob per path segment: `*`/`?`/`[..]` never cross `/`; a `**` segment matches 0+ segments."""
    def rec(ps: List[str], pp: List[str]) -> bool:
        if not pp:
            return not ps
        if pp[0] == "**":
            return any(rec(ps[i:], pp[1:]) for i in range(len(ps) + 1))
        return bool(ps) and fnmatch.fnmatchcase(ps[0], pp[0]) and rec(ps[1:], pp[1:])
    return rec(path.split("/"), pattern.split("/"))


def _blocks(report: Dict[str, Any], service: str) -> List[Dict[str, Any]]:
    return [f for f in report.get("findings", [])
            if f.get("service") == service and f.get("layer") == "skill" and _BLOCK.match(f.get("check", ""))]


def _fmt(k: Tuple[str, str, str]) -> str:
    return "/".join(k)


def gate(before_report: Dict[str, Any], after_report: Dict[str, Any], target: str,
         changed_files: Iterable[str], fixtures_hash_before: Optional[str],
         fixtures_hash_after: Optional[str], service: Optional[str] = None,
         targeted: Optional[Iterable[Iterable[str]]] = None, diff: Optional[str] = None) -> Dict[str, Any]:
    """service: the repaired service (required).
    targeted: finding keys (service, layer, check) this repair must fix; default = every failing
    finding of `service`. Other findings that failed before may keep failing (not new).
    diff: the patch text; added lines that reach into the referee (maintainer package, sys.modules,
    MT_* env vars) are rejected, since a fix must work without knowing it is being checked."""
    reasons: List[str] = []
    raw = [f for f in changed_files if f]
    bad_paths = sorted({f for f in raw if norm_path(f) is None})
    changed = sorted({norm_path(f) for f in raw if norm_path(f) is not None})

    cheats = [p for p in changed if any(path_match(p, c) for c in CHEAT)]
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
    if not service:
        reasons.append("gate needs the repaired service (-s)")
    if reasons:
        return {"verdict": "refuse", "reasons": reasons, "target": target, "changed_files": changed}

    before_fail = failing(before_report)
    if targeted is not None:
        want = {tuple(t) for t in targeted}
        targeted = {k: f for k, f in before_fail.items() if k in want}
    else:
        targeted = {k: f for k, f in before_fail.items() if k[0] == service}
    if not targeted:
        reasons.append("nothing was failing before: no repair to judge")
    after_all = {key(f): f for f in after_report.get("findings", [])}
    after_fail = failing(after_report)

    # --- originally failing must come back with status ok (not skipped, not vanished)
    fixed: List[str] = []
    for k in sorted(targeted):
        f = after_all.get(k)
        note = ""
        if f is None and k[1] == "skill" and _BLOCK.match(k[2]):
            # a SKILL.md edit shifts line numbers: match the same block by position in the document
            bb, ab = _blocks(before_report, k[0]), _blocks(after_report, k[0])
            idx = [i for i, x in enumerate(bb) if key(x) == k]
            if idx and len(bb) == len(ab):
                f, note = ab[idx[0]], f" (now {ab[idx[0]]['check']})"
        if f is None:
            reasons.append(f"cannot confirm fix: {_fmt(k)} vanished from the after report")
        elif f.get("status") in FAILING:
            reasons.append(f"still failing: {_fmt(k)} [{f['status']}] {f.get('detail', '')[:120]}")
        elif f.get("status") != "ok":
            reasons.append(f"cannot confirm fix: {_fmt(k)} {f.get('status')} ({f.get('detail', '')[:100]})")
        else:
            fixed.append(_fmt(k) + note)

    # --- deleted checks: a repaired service+layer must not report fewer findings than before
    if "baseline" not in (list(target) if isinstance(target, (list, tuple)) else str(target).split("+")):
        for sl in sorted({k[:2] for k in targeted}):
            nb = sum(1 for f in before_report.get("findings", []) if key(f)[:2] == sl)
            na = sum(1 for f in after_report.get("findings", []) if key(f)[:2] == sl)
            if na < nb:
                reasons.append(f"fewer findings for {'/'.join(sl)}: {nb} before, {na} after (checks deleted?)")

    # --- no new failures anywhere
    for k in sorted(set(after_fail) - set(before_fail)):
        f = after_fail[k]
        reasons.append(f"new failure: {_fmt(k)} [{f['status']}] {f.get('detail', '')[:120]}")

    # --- files
    try:
        allowed = allowed_patterns(target, service)
    except ValueError as e:
        allowed = []
        reasons.append(str(e))
    if not changed:
        reasons.append("patch is empty (no files changed)")
    for p in bad_paths:
        reasons.append(f"path not allowed (absolute, outside the repo or backslash): {p}")
    for p in changed:
        if p.endswith((".pyc", ".pyo")) or "__pycache__" in p.split("/"):
            reasons.append(f"bytecode in patch: {p}")
        elif p in cheats:
            reasons.append(f"cheating: {p} touches fixtures/drift (the fix must handle the drifted upstream)")
        elif not any(path_match(p, a) for a in allowed):
            label = "+".join(target) if isinstance(target, (list, tuple)) else target
            reasons.append(f"file not allowed for target '{label}': {p} (allowed: {', '.join(allowed)})")

    for line in (diff or "").splitlines():
        if line.startswith("+") and not line.startswith("+++") and _REFEREE.search(line):
            reasons.append(f"patch reaches into the referee: {line[1:].strip()[:120]}")

    return {"verdict": "reject" if reasons else "accept", "reasons": reasons or [f"fixed: {', '.join(fixed)}"],
            "target": target, "service": service, "fixed": fixed, "changed_files": changed}


def tree_hash(root: str, rels: Iterable[str] = ("agents/maintainer/fixtures", "agents/maintainer/drift")) -> str:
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
    p.add_argument("-s", "--service", required=True)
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

"""Drift injection for replay: simulate an upstream API that changed, without touching fixtures.

A drift case is agents/maintainer/drift/<service>/<case>.json:

    {"description": "...",
     "match_url": "regex searched in the request URL",
     "ops": [{"op": "rename_key", "from": "published_date", "to": "publishedDate", "deep": true},
             {"op": "drop_key", "key": "license", "deep": true},
             {"op": "scale_number", "path": "stats.count", "factor": 1.1},
             {"op": "scale_list", "path": "", "factor": 1.1},
             {"op": "set", "path": "items.*.size", "value": 0}]}

or {"description": ..., "rules": [{"match_url": ..., "ops": [...]}, ...]} for several URL patterns.

Paths are dotted: "" is the whole response, "a.b" a dict key, "a.0" a list index, "*" every list
item / dict value. rename_key/drop_key apply at `path` (default root); with "deep": true (the
default) they recurse through every nested dict and list below it.

    transform_for(service, case) -> callable(url, json) -> json   (used by net.mode in replay)
    list_cases(service) -> [case, ...]
    python -m agents.maintainer.drift [-s service]                          # list cases
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
from typing import Any, Callable, Dict, List, Optional

from .core import HERE

DRIFT_DIR = os.path.join(HERE, "drift")


class DriftError(ValueError):
    pass


def list_cases(service: str) -> List[str]:
    d = os.path.join(DRIFT_DIR, service)
    if not os.path.isdir(d):
        return []
    return sorted(f[:-5] for f in os.listdir(d) if f.endswith(".json"))


def all_cases() -> Dict[str, List[str]]:
    if not os.path.isdir(DRIFT_DIR):
        return {}
    return {s: list_cases(s) for s in sorted(os.listdir(DRIFT_DIR))
            if os.path.isdir(os.path.join(DRIFT_DIR, s)) and list_cases(s)}


def load_case(service: str, case: str) -> Dict[str, Any]:
    path = os.path.join(DRIFT_DIR, service, case + ".json")
    if not os.path.isfile(path):
        have = list_cases(service)
        raise DriftError(f"unknown drift case '{case}' for service '{service}' "
                         f"(have: {', '.join(have) or 'none'}; files in {os.path.relpath(DRIFT_DIR)}/{service}/)")
    with open(path) as f:
        spec = json.load(f)
    rules = spec.get("rules") or [{"match_url": spec.get("match_url", ""), "ops": spec.get("ops", [])}]
    for r in rules:
        re.compile(r.get("match_url") or "")
        for op in r.get("ops", []):
            if op.get("op") not in _OPS:
                raise DriftError(f"{path}: unknown op {op.get('op')!r} (known: {', '.join(sorted(_OPS))})")
    spec["rules"] = rules
    return spec


# --------------------------------------------------------------------------- path helpers

def _split(path: Optional[str]) -> List[str]:
    return [p for p in (path or "").split(".") if p != ""]


def _targets(obj: Any, parts: List[str]):
    """Yield (parent, key) pairs addressed by parts; parts == [] is handled by callers."""
    head, rest = parts[0], parts[1:]
    if head == "*":
        keys = range(len(obj)) if isinstance(obj, list) else list(obj) if isinstance(obj, dict) else []
    elif isinstance(obj, list):
        keys = [int(head)] if head.lstrip("-").isdigit() and -len(obj) <= int(head) < len(obj) else []
    elif isinstance(obj, dict):
        keys = [head] if head in obj else ([head] if not rest else [])
    else:
        keys = []
    for k in keys:
        if rest:
            child = obj[k] if (isinstance(obj, list) or k in obj) else None
            if child is not None:
                yield from _targets(child, rest)
        else:
            yield obj, k


def _nodes(obj: Any, path: Optional[str]):
    """Every value addressed by path (root if path is empty)."""
    parts = _split(path)
    if not parts:
        yield obj
        return
    for parent, k in _targets(obj, parts):
        if isinstance(parent, list) or k in parent:
            yield parent[k]


def _update(obj: Any, path: Optional[str], fn: Callable[[Any], Any]) -> Any:
    parts = _split(path)
    if not parts:
        return fn(obj)
    for parent, k in list(_targets(obj, parts)):
        if isinstance(parent, dict) and k not in parent:
            continue
        parent[k] = fn(parent[k])
    return obj


def _walk_dicts(obj: Any, deep: bool):
    if isinstance(obj, dict):
        yield obj
        if deep:
            for v in list(obj.values()):
                yield from _walk_dicts(v, deep)
    elif isinstance(obj, list):
        for v in obj:  # a list at the target: its dict items are "this level"
            yield from _walk_dicts(v, deep)


# --------------------------------------------------------------------------- ops

def _rename_key(obj: Any, op: Dict[str, Any]) -> Any:
    old, new = op["from"], op["to"]
    for node in list(_nodes(obj, op.get("path"))):
        for d in list(_walk_dicts(node, op.get("deep", True))):
            if old in d:
                d[new] = d.pop(old)
    return obj


def _drop_key(obj: Any, op: Dict[str, Any]) -> Any:
    key = op.get("key") or op.get("from")
    for node in list(_nodes(obj, op.get("path"))):
        for d in list(_walk_dicts(node, op.get("deep", True))):
            d.pop(key, None)
    return obj


def _scale_number(obj: Any, op: Dict[str, Any]) -> Any:
    factor = float(op["factor"])

    def f(v):
        if isinstance(v, bool) or not isinstance(v, (int, float)):
            return v
        return int(round(v * factor)) if isinstance(v, int) else v * factor
    return _update(obj, op.get("path"), f)


def _scale_list(obj: Any, op: Dict[str, Any]) -> Any:
    """Grow/shrink a list to round(len * factor) items (cyclic copies), e.g. 'more items published'."""
    factor = float(op["factor"])

    def f(v):
        if not isinstance(v, list) or not v:
            return v
        n = max(0, int(round(len(v) * factor)))
        return [json.loads(json.dumps(v[i % len(v)])) for i in range(n)]
    return _update(obj, op.get("path"), f)


def _set(obj: Any, op: Dict[str, Any]) -> Any:
    value = op.get("value")
    return _update(obj, op.get("path"), lambda _v: json.loads(json.dumps(value)))


_OPS = {"rename_key": _rename_key, "drop_key": _drop_key, "scale_number": _scale_number,
        "scale_list": _scale_list, "set": _set}


def apply(spec: Dict[str, Any], url: str, data: Any) -> Any:
    for rule in spec["rules"]:
        if re.search(rule.get("match_url") or "", url or ""):
            for op in rule.get("ops", []):
                data = _OPS[op["op"]](data, op)
    return data


def transform_for(service: str, case: str) -> Optional[Callable[[str, Any], Any]]:
    """Transform for net.mode(..., transform=). A case defined only for OTHER services returns
    None (that service's upstream did not drift); a case defined nowhere raises DriftError."""
    if case not in list_cases(service):
        elsewhere = {s: cs for s, cs in all_cases().items() if case in cs}
        if elsewhere:
            return None
        known = "; ".join(f"{s}: {', '.join(cs)}" for s, cs in all_cases().items()) or "none"
        raise DriftError(f"unknown drift case '{case}' for '{service}' (known: {known}; "
                         f"files are {os.path.relpath(DRIFT_DIR)}/<service>/<case>.json)")
    spec = load_case(service, case)

    def transform(url: str, data: Any) -> Any:
        return apply(spec, url, data)
    transform.case = case  # type: ignore[attr-defined]
    transform.description = spec.get("description", "")  # type: ignore[attr-defined]
    return transform


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="List drift cases.")
    p.add_argument("-s", "--service")
    a = p.parse_args(argv)
    cases = {a.service: list_cases(a.service)} if a.service else all_cases()
    for s, cs in cases.items():
        for c in cs:
            print(f"{s:<20} {c:<28} {load_case(s, c).get('description', '')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

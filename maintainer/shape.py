"""Response shape fingerprints (no values) and diffs, plus small helpers shared by the shape/eval layers.

fingerprint(obj) -> {"types": {path: [type, ...]}, "nonempty": [path, ...], "nonnull": [path, ...]}
  paths look like "$", "$.files", "$.files[*].name" (list items are merged under [*]);
  types are dict | list | str | number | bool | null; "nonempty" lists the list/str/dict paths
  that had content; "nonnull" the paths where a non-null value was seen.
diff(baseline_fp, new_fp) -> {"missing", "type_changed", "now_null", "became_empty", "added"}
"""
from __future__ import annotations

import re
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

_TYPE = {dict: "dict", list: "list", str: "str", bool: "bool", int: "number", float: "number", type(None): "null"}


def _tname(v: Any) -> str:
    return _TYPE.get(type(v), type(v).__name__)


def fingerprint(obj: Any) -> Dict[str, Any]:
    types: Dict[str, set] = {}
    nonempty: set = set()

    def walk(v: Any, path: str) -> None:
        types.setdefault(path, set()).add(_tname(v))
        if isinstance(v, (list, str, dict)) and len(v):
            nonempty.add(path)
        if isinstance(v, dict):
            for k, x in v.items():
                walk(x, f"{path}.{k}")
        elif isinstance(v, list):
            for x in v:
                walk(x, f"{path}[*]")

    walk(obj, "$")
    return {"types": {p: sorted(t) for p, t in sorted(types.items())}, "nonempty": sorted(nonempty),
            "nonnull": sorted(p for p, t in types.items() if t - {"null"})}


def _parent(path: str) -> Optional[str]:
    if path == "$":
        return None
    if path.endswith("[*]"):
        return path[:-3]
    return path.rsplit(".", 1)[0]


def nonnull(fp: Dict[str, Any]) -> set:
    """Paths where a non-null value was seen (stored by fingerprint(); derived from types for
    older baselines — equivalent: a path is non-null iff it has a type other than null)."""
    if "nonnull" in fp:
        return set(fp["nonnull"])
    return {p for p, ts in fp.get("types", {}).items() if set(ts) - {"null"}}


def diff(base: Dict[str, Any], new: Dict[str, Any]) -> Dict[str, List[Any]]:
    """missing: top-most paths that are gone (children of a gone/emptied/nulled path are implied).
    type_changed: non-null types disjoint (null on either side is ignored here...).
    now_null: ...but a path that had a value in the baseline and is null in every sample now is
    reported (e.g. a renamed field the client reads with .get() → None).
    became_empty: list/str/dict that had content and is now empty or null."""
    bt, nt = base.get("types", {}), new.get("types", {})
    bne, nne = set(base.get("nonempty", [])), set(new.get("nonempty", []))
    became_empty = sorted(p for p in bne if p in nt and p not in nne)
    bnn, nnn = nonnull(base), nonnull(new)
    now_null = sorted(p for p in bnn if p in nt and p not in nnn and p not in bne)
    gone_roots = set(became_empty) | set(now_null)

    def under(p: str, roots) -> bool:
        q = _parent(p)
        while q is not None:
            if q in roots:
                return True
            q = _parent(q)
        return False

    missing_all = {p for p in bt if p not in nt}
    missing = sorted(p for p in missing_all if not under(p, missing_all) and not under(p, gone_roots))
    type_changed = []
    for p, ts in bt.items():
        if p in nt:
            a, b = set(ts) - {"null"}, set(nt[p]) - {"null"}
            if a and b and not (a & b):
                type_changed.append({"path": p, "was": sorted(a), "now": sorted(b)})
    added_all = {p for p in nt if p not in bt}
    added = sorted(p for p in added_all if not under(p, added_all))
    return {"missing": missing, "type_changed": type_changed, "now_null": now_null,
            "became_empty": became_empty, "added": added}


# --------------------------------------------------------------------------- value paths (eval layer)

_TOK = re.compile(r"\[(\d+|\*)\]|([^.\[\]]+)")


def get_path(obj: Any, path: str) -> Any:
    """Resolve "a.b[0].c" / "items[*].doi" ("$." prefix optional). [*] fans out to a list.
    Raises KeyError/IndexError/TypeError when the path does not exist."""
    p = path.strip()
    if p.startswith("$"):
        p = p[1:].lstrip(".")
    cur: List[Any] = [obj]
    fanned = False
    for idx, key in _TOK.findall(p):
        nxt: List[Any] = []
        for c in cur:
            if idx == "*":
                if not isinstance(c, list):
                    raise TypeError(f"{path}: [*] on {_tname(c)}")
                nxt.extend(c)
                fanned = True
            elif idx:
                nxt.append(c[int(idx)])
            else:
                if isinstance(c, dict):
                    if key not in c:
                        if fanned:
                            continue
                        raise KeyError(f"{path}: no key '{key}'")
                    nxt.append(c[key])
                elif isinstance(c, list) and key.isdigit():
                    nxt.append(c[int(key)])
                else:
                    raise TypeError(f"{path}: '{key}' on {_tname(c)}")
        cur = nxt
    return cur if fanned else cur[0]


def _num(v: Any) -> float:
    if isinstance(v, bool):
        raise ValueError("bool is not a number")
    return float(v)


def compare(op: str, got: Any, expected: Any, tolerance: Optional[float] = None) -> bool:
    """eq | contains | approx (relative tolerance, default 0.02) | ge | in."""
    if op == "eq":
        return got == expected
    if op == "contains":
        if isinstance(got, str):
            return str(expected).lower() in got.lower()
        if isinstance(got, list):
            return any(g == expected or (isinstance(g, str) and str(expected).lower() in g.lower()) for g in got)
        if isinstance(got, dict):
            return expected in got
        return False
    if op == "approx":
        tol = 0.02 if tolerance is None else float(tolerance)
        e, g = _num(expected), _num(got)
        return abs(g - e) <= tol * max(abs(e), 1.0)
    if op == "ge":
        return _num(got) >= _num(expected)
    if op == "in":
        return got in (expected if isinstance(expected, list) else [expected])
    raise ValueError(f"unknown op '{op}'")


# --------------------------------------------------------------------------- error classification

_OUTAGE = re.compile(r"URLError|timed? ?out|HTTP (Error )?(5\d\d|403|429)|Too Many Requests|Service Unavailable|"
                     r"Could not (get|reach|connect)|rate.?limit|Connection (refused|reset|aborted)|"
                     r"Temporary failure|Name or service not known|nodename nor servname|unreachable|"
                     r"Remote end closed|SSL", re.I)


def classify_error(err: Any, mode: str) -> str:
    """'no_fixture' | 'outage' | 'broken' for a tool's {"error": ...} text."""
    text = str(err)
    if "no fixture for" in text:
        return "no_fixture"
    if mode != "replay" and _OUTAGE.search(text):
        return "outage"
    return "broken"


@contextmanager
def capture_urls():
    """Collect "METHOD url" of every urllib request made inside the block (works on top of net.mode)."""
    import urllib.request
    seen: List[str] = []
    inner = urllib.request.OpenerDirector.open

    def spy(self, fullurl, data=None, *a, **kw):
        if isinstance(fullurl, urllib.request.Request):
            seen.append(f"{fullurl.get_method()} {fullurl.full_url}")
        else:
            seen.append(f"{'POST' if data else 'GET'} {fullurl}")
        return inner(self, fullurl, data, *a, **kw)

    urllib.request.OpenerDirector.open = spy
    try:
        yield seen
    finally:
        urllib.request.OpenerDirector.open = inner

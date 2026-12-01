"""builtin layer: optional service self-checks, used only when the client module ships them.

Hooks (all optional, none required): PROBES = ((name, fn_name, args, predicate), ...);
selftest() -> {"ok", "checks": [{url, ok, problem}]}; provenance() -> {"schema_warnings": [...]}.
No hook → one skip finding. Never raises.
"""
from __future__ import annotations

import traceback
from typing import Any, Dict, List

from ..core import BROKEN, OK, SKIPPED, STALE, UNREACHABLE, Timer, finding, load_client
from ..shape import classify_error

L = "builtin"


def _err_status(text: str, mode: str):
    kind = classify_error(text, mode)
    if kind == "no_fixture":
        return SKIPPED, "no fixture recorded for this hook (run maintainer.learn)"
    return (UNREACHABLE if kind == "outage" else BROKEN), text[:300]


def _probes(service: str, client, mode: str) -> List[Dict[str, Any]]:
    out = []
    for probe in getattr(client, "PROBES", None) or ():
        try:
            name, fn_name, args, pred = probe
        except (TypeError, ValueError):
            out.append(finding(service, L, "probe", BROKEN, f"malformed PROBES entry: {probe!r}"[:200]))
            continue
        with Timer() as t:
            try:
                fresh = load_client(service)  # fresh module: no in-memory cache across modes
                res = getattr(fresh, fn_name)(*args)
                good = bool(pred(res))
                st, det = (OK, "") if good else (BROKEN, "predicate failed")
                ev = {} if good else {"function": fn_name, "args": list(args), "sample": str(res)[:1500]}
            except Exception as e:
                st, det = _err_status(f"{type(e).__name__}: {e}", mode)
                ev = {"function": fn_name, "args": list(args)}
        out.append(finding(service, L, f"probe: {name}", st, det, ev, t.seconds))
    return out


def _selftest(service: str, client, mode: str) -> List[Dict[str, Any]]:
    out = []
    try:
        res = client.selftest() or {}
    except Exception as e:
        st, det = _err_status(f"{type(e).__name__}: {e}", mode)
        return [finding(service, L, "selftest", st, det)]
    checks = res.get("checks") or [] if isinstance(res, dict) else []
    for c in checks:
        name = f"selftest: {c.get('url', '?')}"
        if c.get("ok"):
            out.append(finding(service, L, name, OK, "", {}, c.get("seconds", 0)))
            continue
        st, det = _err_status(str(c.get("problem")), mode)
        out.append(finding(service, L, name, st, det, {"check": c}, c.get("seconds", 0)))
    if not checks:
        ok = isinstance(res, dict) and res.get("ok")
        out.append(finding(service, L, "selftest", OK if ok else BROKEN, "" if ok else str(res)[:300]))
    return out


def _provenance(service: str, client, mode: str) -> List[Dict[str, Any]]:
    try:
        prov = client.provenance() or {}
    except Exception as e:
        st, det = _err_status(f"{type(e).__name__}: {e}", mode)
        return [finding(service, L, "provenance", st, det)]
    warns = (prov.get("schema_warnings") or []) if isinstance(prov, dict) else []
    if not warns:
        return [finding(service, L, "provenance schema_warnings", OK, "none")]
    return [finding(service, L, "provenance schema_warnings",
                    BROKEN if "missing in every record" in str(w) else STALE, str(w)[:300],
                    {"schema_warnings": warns}) for w in warns]


def run(service: str, ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    mode = ctx.get("mode", "live")
    try:
        client = load_client(service)
    except Exception as e:
        return [finding(service, L, "client import", BROKEN, f"{type(e).__name__}: {e}",
                        {"traceback": traceback.format_exc(limit=3)})]
    if client is None:
        return [finding(service, L, "hooks", SKIPPED, "no *_client.py module")]
    out: List[Dict[str, Any]] = []
    for attr, fn in (("PROBES", _probes), ("selftest", _selftest), ("provenance", _provenance)):
        hook = getattr(client, attr, None)
        if not hook or (attr != "PROBES" and not callable(hook)):
            continue
        try:
            out.extend(fn(service, client, mode))
        except Exception as e:
            out.append(finding(service, L, attr, BROKEN, f"hook crashed: {type(e).__name__}: {e}",
                               {"traceback": traceback.format_exc(limit=3)}))
    if not out:
        out.append(finding(service, L, "hooks", SKIPPED, "service ships no PROBES / selftest() / provenance()"))
    return out

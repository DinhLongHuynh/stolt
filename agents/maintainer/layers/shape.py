"""shape layer: run the learned calls (baselines/<svc>/calls.json) and compare the response shape
with baselines/<svc>/shapes.json. missing path / type change / non-empty→empty = BROKEN;
new paths only = ok (noted). Inventory hash changed since learn = STALE (re-learn).

Evidence keys (for the repairer): call, tool, args, urls (upstream requests made), missing,
type_changed [{path, was, now}], now_null, became_empty, added, sample_new (first 1500 chars of the new
response); error (tool error text) instead of the diff keys when the tool returned {"error"}.
A tool-surface change since learn → one STALE "baseline" finding (drift type 3); only source
contents changed → ok note and the calls still run.
"""
from __future__ import annotations

import json
import os
from typing import Any, Dict, List, Optional, Tuple

from .. import discover, mcp
from ..core import BROKEN, OK, SKIPPED, STALE, UNREACHABLE, Timer, finding
from ..learn import bpath, load_json
from ..shape import capture_urls, classify_error, diff, fingerprint

L = "shape"


def freshness(service: str, layer: str) -> Tuple[Optional[Dict[str, Any]], List[Dict[str, Any]]]:
    """(None, [finding]) when the service has no usable baseline; (inventory, [notes]) otherwise.

    Tool surface (names + input schemas) changed since learn → STALE "re-learn" (drift type 3):
    the learned calls may no longer fit. Only file contents changed (a code/skill/eval fix) → the
    baseline still applies: an ok note, and the calls run as usual (so a repair can be gated)."""
    inv = load_json(bpath(service, "inventory.json"))
    if not inv or not inv.get("hash"):
        return None, [finding(service, layer, "baseline", STALE,
                              f"not learned yet: run python -m agents.maintainer.learn -s {service}", {"drift_type": 3})]
    try:
        tools = mcp.tools(service)
    except Exception as e:
        return None, [finding(service, layer, "baseline", BROKEN, f"cannot list tools: {type(e).__name__}: {e}")]
    new = discover.compute_hash(service, tools)
    if new == inv["hash"]:
        return inv, []
    key = lambda ts: json.dumps(sorted(ts, key=lambda t: t["name"]), sort_keys=True, default=str)
    ev = {"drift_type": 3, "baseline_hash": inv["hash"], "current_hash": new,
          "files": [os.path.relpath(p, discover.ROOT) for p in discover.source_files(service)]}
    if key(tools) != key(inv.get("tools", [])):
        was, now = {t["name"]: t for t in inv.get("tools", [])}, {t["name"]: t for t in tools}
        ev.update(tools_removed=sorted(set(was) - set(now)), tools_added=sorted(set(now) - set(was)),
                  tools_changed=sorted(n for n in set(was) & set(now) if key([was[n]]) != key([now[n]])))
        return None, [finding(service, layer, "baseline", STALE,
                              f"toolkit changed since learn (tool surface): re-learn (python -m agents.maintainer.learn -s {service})",
                              ev)]
    return inv, [finding(service, layer, "baseline", OK,
                         "sources changed since learn (tools unchanged): baseline still applied; re-learn when convenient",
                         ev)]


def error_finding(service: str, layer: str, check: str, err: Any, mode: str, ev: Dict[str, Any],
                  seconds: float) -> Dict[str, Any]:
    kind = classify_error(err, mode)
    ev = dict(ev, error=str(err)[:1000])
    if kind == "no_fixture":
        return finding(service, layer, check, BROKEN, "no fixture: the call now requests a URL that was never "
                       "recorded (code changed?) — " + str(err)[:200], ev, seconds)
    if kind == "outage":
        return finding(service, layer, check, UNREACHABLE, "upstream unreachable: " + str(err)[:200], ev, seconds)
    return finding(service, layer, check, BROKEN, "tool returned error: " + str(err)[:200], ev, seconds)


def is_error(r: Any) -> bool:
    return isinstance(r, dict) and "error" in r and len(r) <= 2 and not any(
        isinstance(v, (list, dict)) for k, v in r.items() if k != "error")


def run(service: str, ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    mode = ctx.get("mode", "live")
    inv, notes = freshness(service, L)
    if inv is None:
        return notes
    calls = load_json(bpath(service, "calls.json"), [])
    shapes = load_json(bpath(service, "shapes.json"), {})
    if not calls or not shapes:
        return [finding(service, L, "baseline", STALE, f"baseline incomplete (no calls.json/shapes.json): "
                        f"re-learn (python -m agents.maintainer.learn -s {service})", {"drift_type": 3})]
    out = list(notes)
    for c in calls:
        check = f"call {c['id']}"
        ev = {"call": c["id"], "tool": c["tool"], "args": c.get("args") or {}}
        base = shapes.get(c["id"])
        if base is None:
            out.append(finding(service, L, check, STALE, "baseline incomplete: no learned shape for this call: "
                               f"re-learn (python -m agents.maintainer.learn -s {service})", dict(ev, drift_type=3)))
            continue
        with Timer() as t, capture_urls() as urls:
            r = mcp.call(service, c["tool"], c.get("args") or {})
        ev["urls"] = urls[:20]
        if is_error(r):
            out.append(error_finding(service, L, check, r["error"], mode, ev, t.seconds))
            continue
        d = diff(base, fingerprint(r))
        if d["missing"] or d["type_changed"] or d["now_null"] or d["became_empty"]:
            parts = []
            if d["missing"]:
                parts.append("missing " + ", ".join(d["missing"][:5]))
            if d["type_changed"]:
                parts.append("type changed " + ", ".join(f"{x['path']} {x['was']}→{x['now']}" for x in d["type_changed"][:3]))
            if d["now_null"]:
                parts.append("now null " + ", ".join(d["now_null"][:5]))
            if d["became_empty"]:
                parts.append("now empty/null " + ", ".join(d["became_empty"][:5]))
            ev.update(d, sample_new=json.dumps(r, default=str)[:1500])
            out.append(finding(service, L, check, BROKEN, f"{c['tool']}: response shape changed: " + "; ".join(parts),
                               ev, t.seconds))
        elif d["added"]:
            out.append(finding(service, L, check, OK, "new paths: " + ", ".join(d["added"][:5]),
                               dict(ev, added=d["added"]), t.seconds))
        else:
            out.append(finding(service, L, check, OK, "", {"call": c["id"]}, t.seconds))
    return out

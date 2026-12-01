"""eval layer: the learned eval assertions (baselines/<svc>/eval.json) still hold?

pass → ok; value outside tolerance → STALE (data drift: update the eval CSV row AND the matching
eval.json "expected"); path gone or value now null/empty → BROKEN (shape drift); tool error →
BROKEN / UNREACHABLE (live outage). Tool surface changed since learn → STALE "re-learn".
Evidence keys: id, tool, args, path, op, expected, tolerance, got, urls, eval_csv, eval_csv_row.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List

from .. import mcp
from ..core import BROKEN, OK, SKIPPED, STALE, Timer, finding
from ..discover import eval_csv, eval_rows
from ..learn import bpath, load_json
from ..shape import capture_urls, compare, get_path
from .shape import error_finding, freshness, is_error

L = "eval"


def run(service: str, ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    mode = ctx.get("mode", "live")
    if not eval_csv(service):
        return [finding(service, L, "eval", SKIPPED, f"no eval/{service}.csv")]
    inv, notes = freshness(service, L)
    if inv is None:
        return notes
    evals = load_json(bpath(service, "eval.json"))
    if not evals:
        return [finding(service, L, "eval", SKIPPED, "no eval.json assertions (run maintainer.learn)")]
    rows = {r.get("id"): r for r in eval_rows(service)}
    csv_rel = inv.get("eval_csv") or f"eval/{service}.csv"
    out = list(notes)
    for e in evals:
        check = f"eval {e['id']}"
        ev = {"id": e["id"], "tool": e["tool"], "args": e.get("args") or {}, "path": e["path"], "op": e["op"],
              "expected": e["expected"], "tolerance": e.get("tolerance"), "note": e.get("note", ""),
              "eval_csv": csv_rel, "eval_csv_row": rows.get(e["id"])}
        with Timer() as t, capture_urls() as urls:
            r = mcp.call(service, e["tool"], e.get("args") or {})
        ev["urls"] = urls[:20]
        if is_error(r):
            out.append(error_finding(service, L, check, r["error"], mode, ev, t.seconds))
            continue
        try:
            got = get_path(r, e["path"])
        except (KeyError, IndexError, TypeError, ValueError) as x:
            ev["sample_new"] = json.dumps(r, default=str)[:1500]
            out.append(finding(service, L, check, BROKEN, f"path {e['path']} not in response: {x}", ev, t.seconds))
            continue
        ev["got"] = got if len(json.dumps(got, default=str)) < 2000 else json.dumps(got, default=str)[:2000]
        try:
            good = compare(e["op"], got, e["expected"], e.get("tolerance"))
        except (TypeError, ValueError) as x:
            out.append(finding(service, L, check, BROKEN, f"cannot compare: {x}", ev, t.seconds))
            continue
        if good:
            out.append(finding(service, L, check, OK, "", {"id": e["id"]}, t.seconds))
        elif got is None or got == [] or got == "":
            # a learned non-empty fact is now null/empty: the code no longer extracts it (shape drift)
            ev["sample_new"] = json.dumps(r, default=str)[:1500]
            out.append(finding(service, L, check, BROKEN, f"{e['path']} is now {json.dumps(got)} "
                               f"(expected {json.dumps(e['expected'], default=str)[:60]}): shape drift?", ev, t.seconds))
        else:
            tol = f" ±{e.get('tolerance') or 0.02:.0%}" if e["op"] == "approx" else ""
            out.append(finding(service, L, check, STALE,
                               f"data drift: {e['path']} {e['op']} {json.dumps(e['expected'], default=str)[:60]}{tol}, "
                               f"got {json.dumps(got, default=str)[:80]}", ev, t.seconds))
    return out

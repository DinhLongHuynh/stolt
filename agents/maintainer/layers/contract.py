"""Contract layer: does a service still follow the toolkit conventions (README "Adding a service")?

Generic for any MCP/<svc>/server.py + skills/<svc>/SKILL.md + eval/<svc>.csv; one finding per check.
"""
from __future__ import annotations

import ast
import asyncio
import csv
import datetime as dt
import logging
import os
import re
import traceback
from typing import Any, Dict, List, Optional, Tuple

from .. import mcp
from ..core import (BROKEN, EVAL_DIR, MCP_DIR, OK, SKILLS_DIR, SKIPPED, STALE, UNREACHABLE, Timer,
                    finding)

LAYER = "contract"
EVAL_HEADER = ["id", "service", "question", "reference_answer", "source_url", "checked_on"]
EVAL_MAX_AGE_DAYS = 30
NONSENSE = "zzzzqqq"
_OUTAGE = re.compile(r"URLError|timed out|timeout|Temporary failure|Connection (refused|reset)|"
                     r"Name or service not known|nodename nor servname|HTTP(Error)?\s*(Error\s*)?(5\d\d|403|429)|"
                     r"\b(5\d\d|403|429)\b.*(error|Forbidden|Too Many|Unavailable|Gateway)", re.I)
_MISS = re.compile(r"ReplayMiss|no fixture for", re.I)


def frontmatter(text: str) -> Optional[Dict[str, str]]:
    """Tiny YAML-frontmatter reader (key: value, plus folded/indented continuation lines)."""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    out: Dict[str, str] = {}
    key = None
    for ln in lines[1:]:
        if ln.strip() == "---":
            return out
        m = re.match(r"^([A-Za-z0-9_-]+):\s*(.*)$", ln)
        if m and not ln.startswith((" ", "\t")):
            key, val = m.group(1), m.group(2).strip()
            out[key] = "" if val in (">", "|", ">-", "|-") else val.strip("'\"")
        elif key and ln.strip():
            out[key] = (out[key] + " " + ln.strip()).strip()
    return None  # unterminated


def _raw_call(service: str, tool: str, args: Dict[str, Any], timeout: float = 60) -> Tuple[str, Any]:
    """('result', value) | ('tool_error', text) | ('exception', text). Unlike mcp.call, keeps the kind."""
    from fastmcp import Client

    async def go():
        async with Client(mcp.server(service)) as c:
            return await c.call_tool(tool, args, raise_on_error=False, timeout=timeout)
    logging.disable(logging.WARNING)  # FastMCP logs every (intended) invalid-argument call
    try:
        res = asyncio.run(go())
    except Exception as e:  # a crash is the finding
        return "exception", f"{type(e).__name__}: {e}"
    finally:
        logging.disable(logging.NOTSET)
    if getattr(res, "is_error", False) or getattr(res, "isError", False):
        return "tool_error", " ".join(getattr(c, "text", "") for c in (res.content or []))
    return "result", mcp.parse(res)


def _bad_value(schema: Dict[str, Any]) -> Any:
    """A value of the WRONG JSON type for this property schema."""
    types = schema.get("type")
    if not types and schema.get("anyOf"):
        types = [s.get("type") for s in schema["anyOf"]]
    types = set(types if isinstance(types, list) else [types])
    if "object" not in types:
        return {"mt_bad": [1, 2]}
    return [[1], [2]] if "array" not in types else 12345


def _nonsense_value(schema: Dict[str, Any]) -> Any:
    t = schema.get("type")
    if not t and schema.get("anyOf"):
        t = next((s.get("type") for s in schema["anyOf"] if s.get("type") != "null"), None)
    t = t[0] if isinstance(t, list) else t
    if "enum" in schema:
        return schema["enum"][0]
    return {"integer": 0, "number": 0, "boolean": False, "array": [NONSENSE], "object": {}}.get(t, NONSENSE)


_VERB_ORDER = ("resolve", "get", "search", "find", "lookup", "list")


def _pick_tool(tools: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """Cheapest-looking tool with ≥1 required arg (an id / query lookup)."""
    def score(t):
        sch = t["input_schema"] or {}
        req = sch.get("required") or []
        verb = t["name"].split("_")[0]
        return (0 if req else 1, _VERB_ORDER.index(verb) if verb in _VERB_ORDER else 9, len(req), t["name"])
    return min(tools, key=score) if tools else None


def _main_block_ok(path: str) -> Tuple[bool, Dict[str, Any]]:
    src = open(path, encoding="utf-8").read()
    try:
        tree = ast.parse(src)
    except SyntaxError as e:
        return False, {"error": f"SyntaxError: {e}"}
    block = None
    for node in tree.body:
        test = ast.get_source_segment(src, node.test) if isinstance(node, ast.If) else ""
        if test and "__name__" in test and "__main__" in test:
            block = ast.get_source_segment(src, node) or ""
    if block is None:
        return False, {"missing": ["if __name__ == '__main__' block"]}

    def env(name, default=None):
        d = rf"\s*,\s*['\"]{re.escape(default)}['\"]" if default else ""
        return re.search(rf"(getenv|environ\.get)\(\s*['\"]{name}['\"]{d}", block) is not None
    missing = [k for k, ok in [("MCP_TRANSPORT default 'streamable-http'", env("MCP_TRANSPORT", "streamable-http")),
                               ("HOST", env("HOST")), ("PORT", env("PORT"))] if not ok]
    return not missing, {"missing": missing, "main_block": block[:400]}


def _is_outage(text: str) -> bool:
    return bool(_OUTAGE.search(text or ""))


def run(service: str, ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        _run(service, ctx, out)
    except Exception as e:  # never raise from a layer
        out.append(finding(service, LAYER, "contract layer", BROKEN, f"{type(e).__name__}: {e}",
                           {"traceback": traceback.format_exc(limit=5)}))
    return out


def _run(service: str, ctx: Dict[str, Any], out: List[Dict[str, Any]]) -> None:
    mode = ctx.get("mode", "live")

    def add(check, status, detail, ev=None, t=None):
        out.append(finding(service, LAYER, check, status, detail, ev, t.seconds if t else 0.0))
    server_py = os.path.join(MCP_DIR, service, "server.py")

    # 1. server imports and exposes `mcp`
    tools: Optional[List[Dict[str, Any]]] = None
    err = tb = ""
    with Timer() as t:
        try:
            mcp.server(service)
            ok = True
        except Exception as e:
            ok, err, tb = False, f"{type(e).__name__}: {e}", traceback.format_exc(limit=6)
    if ok:
        add("server imports", OK, f"MCP/{service}/server.py imports and exposes `mcp`", {"path": server_py}, t)
    else:
        add("server imports", BROKEN, err, {"path": server_py, "traceback": tb}, t)

    # 2. list_tools ≥ 1, 3. every tool has a description
    if ok:
        terr = None
        with Timer() as t:
            try:
                tools = mcp.tools(service)
            except Exception as e:
                terr = f"{type(e).__name__}: {e}"
        if terr or not tools:
            add("list_tools", BROKEN, terr or "server exposes no tools", {"path": server_py}, t)
            tools = None
        else:
            add("list_tools", OK, f"{len(tools)} tools", {"tools": [x["name"] for x in tools]}, t)
            nodesc = [x["name"] for x in tools if not (x["description"] or "").strip()]
            if nodesc:
                add("tool descriptions", STALE, f"{len(nodesc)} tool(s) without a description: {', '.join(nodesc)}",
                    {"tools_without_description": nodesc, "path": server_py})
            else:
                add("tool descriptions", OK, "every tool has a description")
    if tools is None:
        for c in ("error contract: wrong-type args", "error contract: nonsense args"):
            add(c, SKIPPED, "no tools to call (see server imports / list_tools)")
    else:
        _error_contract(service, mode, tools, add)

    # 4. __main__ transport conventions (static)
    if os.path.isfile(server_py):
        good, ev = _main_block_ok(server_py)
        ev["path"] = server_py
        add("__main__ transport", OK if good else STALE,
            "reads MCP_TRANSPORT (default streamable-http), HOST, PORT" if good
            else "server __main__ misses: " + ", ".join(ev.get("missing") or [ev.get("error", "?")]), ev)

    # 5. SKILL.md
    skill_md = os.path.join(SKILLS_DIR, service, "SKILL.md")
    if not os.path.isfile(skill_md):
        add("SKILL.md", BROKEN, f"skills/{service}/SKILL.md is missing", {"path": skill_md})
    else:
        fm = frontmatter(open(skill_md, encoding="utf-8").read())
        if fm is None:
            add("SKILL.md", BROKEN, "SKILL.md has no YAML frontmatter (--- name/description ---)", {"path": skill_md})
        elif fm.get("name") != service:
            add("SKILL.md", STALE, f"frontmatter name {fm.get('name')!r} != folder {service!r}",
                {"path": skill_md, "name": fm.get("name")})
        elif not (fm.get("description") or "").strip():
            add("SKILL.md", STALE, "frontmatter has no description", {"path": skill_md})
        else:
            add("SKILL.md", OK, f"name == {service!r}, description {len(fm['description'])} chars", {"path": skill_md})

    # 6. eval CSV (optional)
    _eval_csv(service, add)


def _error_contract(service, mode, tools, add) -> None:
    # (a) wrong JSON type for a required arg → must come back as an error, never a crash. No network.
    check = "error contract: wrong-type args"
    withreq = [x for x in tools if (x["input_schema"] or {}).get("required")]
    tgt = _pick_tool(withreq or [x for x in tools if (x["input_schema"] or {}).get("properties")])
    if tgt is None:
        add(check, SKIPPED, "no tool takes arguments")
    else:
        sch = tgt["input_schema"] or {}
        prop = (sch.get("required") or list(sch.get("properties", {})))[0]
        args = {prop: _bad_value(sch.get("properties", {}).get(prop, {}))}
        with Timer() as t:
            kind, val = _raw_call(service, tgt["name"], args)
        ev = {"tool": tgt["name"], "args": args, "kind": kind, "response": str(val)[:300]}
        if kind == "exception":
            add(check, BROKEN, f"{tgt['name']} crashed on a wrong-type arg: {val}"[:300], ev, t)
        elif kind == "tool_error" or (isinstance(val, dict) and "error" in val):
            add(check, OK, f"{tgt['name']}({prop}=<wrong type>) → error", ev, t)
        else:
            add(check, STALE, f"{tgt['name']} accepted a wrong-type {prop!r} without an error", ev, t)

    # (b) valid-shaped nonsense (≤1 real upstream call): must return data or {"error"}, never raise.
    check = "error contract: nonsense args"
    tgt = _pick_tool(tools)
    sch = tgt["input_schema"] or {}
    props = sch.get("properties", {})
    args = {p: _nonsense_value(props.get(p, {})) for p in (sch.get("required") or [])}
    with Timer() as t:
        kind, val = _raw_call(service, tgt["name"], args)
    text = str(val)
    ev = {"tool": tgt["name"], "args": args, "kind": kind, "response": text[:300]}
    outage = mode != "replay" and _is_outage(text)
    if mode == "replay" and _MISS.search(text):
        add(check, SKIPPED, f"{tgt['name']}: not recorded (run --mode record once)", ev, t)
    elif outage:
        add(check, UNREACHABLE, f"{tgt['name']}: upstream unreachable: {text}"[:300], ev, t)
    elif kind == "exception":
        add(check, BROKEN, f"{tgt['name']} call failed at transport level: {text}"[:300], ev, t)
    elif kind == "tool_error":
        # Process survived (FastMCP caught it), but the convention is a structured {"error"} from _safe.
        ev["note"] = "tool raised; FastMCP converted it to an error result"
        add(check, OK, f"{tgt['name']} raised (caught by FastMCP) instead of returning {{'error'}}: {text}"[:300], ev, t)
    elif isinstance(val, dict) and "error" in val:
        add(check, OK, f"{tgt['name']}({args}) → {{'error'}}", ev, t)
    else:
        add(check, OK, f"{tgt['name']}({args}) → {type(val).__name__}", ev, t)


def _eval_csv(service: str, add) -> None:
    path = os.path.join(EVAL_DIR, f"{service}.csv")
    if not os.path.isfile(path):
        add("eval CSV", SKIPPED, f"no eval/{service}.csv (optional)")
        return
    with open(path, newline="", encoding="utf-8") as f:
        rows = list(csv.reader(f))
    header, body = (rows[0] if rows else []), [r for r in rows[1:] if any(c.strip() for c in r)]
    if [h.strip() for h in header] != EVAL_HEADER:
        add("eval CSV", BROKEN, f"header {header} != {EVAL_HEADER}", {"path": path, "header": header})
        return
    if not body:
        add("eval CSV", BROKEN, "no rows", {"path": path})
        return
    bad_width = [r[0] for r in body if len(r) != len(EVAL_HEADER)]
    wrong_svc = [r[0] for r in body if len(r) > 1 and r[1] != service]
    today = dt.date.today()
    old, unparsable = [], []
    for r in body:
        try:
            d = dt.date.fromisoformat(r[5].strip())
            if (today - d).days > EVAL_MAX_AGE_DAYS:
                old.append({"id": r[0], "checked_on": r[5]})
        except (ValueError, IndexError):
            unparsable.append(r[0])
    ev = {"path": path, "rows": len(body)}
    if bad_width or unparsable:
        ev.update(bad_width=bad_width, bad_checked_on=unparsable)
        add("eval CSV", BROKEN, f"malformed rows: width {bad_width}, checked_on {unparsable}", ev)
    elif wrong_svc:
        ev["wrong_service"] = wrong_svc
        add("eval CSV", STALE, f"rows with service != {service!r}: {wrong_svc}", ev)
    elif old:
        ev["old_rows"] = old
        add("eval CSV", STALE, f"{len(old)} row(s) checked_on older than {EVAL_MAX_AGE_DAYS} days: "
            + ", ".join(f"{o['id']}@{o['checked_on']}" for o in old), ev)
    else:
        add("eval CSV", OK, f"{len(body)} rows, header ok, all checked within {EVAL_MAX_AGE_DAYS} days", ev)

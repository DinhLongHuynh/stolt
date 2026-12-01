"""Skill layer: is skills/<svc>/SKILL.md still in sync with its MCP server, and do its code blocks run?

1. Tool names the skill mentions (backticked snake_case identifiers that look like tool calls) must exist
   in the server's list_tools → else BROKEN (drift type 3: skill out of sync).
2. Fenced bash/sh/python blocks run in a subprocess (30 s, max 4 per skill) with agents/maintainer/sitecustom on
   PYTHONPATH and its bin/ (curl + python3 shims) first on PATH, so record/replay/drift from MT_MODE /
   MT_SERVICE / MT_DRIFT applies inside the subprocess exactly as in-process.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import traceback
from typing import Any, Dict, List, Optional, Tuple

from .. import mcp
from ..core import (BROKEN, HERE, MCP_DIR, OK, REFEREE_ROOT, ROOT, SKILLS_DIR, SKIPPED, STALE, UNREACHABLE,
                    Timer, client_path, finding, now)

LAYER = "skill"
SITECUSTOM = os.path.join(HERE, "sitecustom")
RUN_DIR = os.path.join(HERE, ".run")
BLOCK_TIMEOUT = 30
MAX_BLOCKS = 4
RUNNABLE = {"bash", "sh", "shell", "zsh", "python", "python3", "py"}
# Leading verbs that make a snake_case identifier look like an MCP tool rather than a response field.
VERBS = {"get", "list", "search", "find", "fetch", "count", "resolve", "predict", "read", "lookup", "query",
         "describe", "show", "browse", "retrieve", "download", "summarize", "summarise", "lookup", "compare",
         "translate", "convert", "liftover", "run", "submit", "check", "validate", "explain"}
_IDENT = re.compile(r"`([a-z][a-z0-9]*(?:_[a-z0-9]+)*)\s*(?:\([^`]*\))?`")
_PLACEHOLDER = re.compile(r"<[A-Za-z_][A-Za-z0-9_ .-]*>")
_INSTALL = re.compile(r"\b(pip3?\s+install|uv\s+(add|pip|sync|tool\s+install)|npm\s+(i|install)|brew\s+install|"
                      r"apt(-get)?\s+install|conda\s+install)\b")
_SERVER = re.compile(r"server\.py|uvicorn|fastmcp\s+run|MCP_TRANSPORT")
_SKILL_HOME = re.compile(r"(~|\$HOME|\$\{HOME\})/\.[A-Za-z0-9_-]+/skills/")
_MISS = re.compile(r"MT_REPLAY_MISS|ReplayMiss|no fixture for")
_MISS_URL = re.compile(r"(?:MT_REPLAY_MISS|no fixture for) ([A-Z]+ \S+)")
MANIFEST = "skill_blocks.json"  # agents/maintainer/baselines/<svc>/: which blocks ran fully recorded


def manifest_path(service: str) -> str:
    return os.path.join(HERE, "baselines", service, MANIFEST)


def block_sha(b: Dict[str, Any]) -> str:
    return hashlib.sha1(f"{b['lang']}\n{b['code']}".encode()).hexdigest()[:16]


def load_manifest(service: str) -> List[Dict[str, Any]]:
    try:
        with open(manifest_path(service)) as f:
            return list(json.load(f).get("blocks") or [])
    except (OSError, ValueError):
        return []


def match_baseline(runnable: List[Dict[str, Any]], manifest: List[Dict[str, Any]]):
    """Pair current runnable blocks with manifest entries: same hash, else same position (edited block).
    Returns ({id(block): (entry, edited)}, [manifest entries no current block claims])."""
    pairs, claimed = {}, set()
    by_sha = {e["sha1"]: e for e in manifest}
    for b in runnable:
        e = by_sha.get(block_sha(b))
        if e and e["sha1"] not in claimed:
            pairs[id(b)] = (e, False)
            claimed.add(e["sha1"])
    for i, b in enumerate(runnable):
        if id(b) not in pairs and i < len(manifest) and manifest[i]["sha1"] not in claimed \
                and manifest[i]["sha1"] not in {block_sha(x) for x in runnable}:
            pairs[id(b)] = (manifest[i], True)
            claimed.add(manifest[i]["sha1"])
    return pairs, [e for e in manifest if e["sha1"] not in claimed]
_OUTAGE = re.compile(r"MT_CURL (network error|timeout|HTTP (5\d\d|403|429))|URLError|timed out|"
                     r"HTTP Error (5\d\d|403|429)|Temporary failure in name resolution|Connection (refused|reset)")


def code_blocks(text: str) -> List[Dict[str, Any]]:
    out, cur = [], None
    for i, ln in enumerate(text.splitlines(), 1):
        m = re.match(r"^\s*```+\s*([A-Za-z0-9_+-]*)", ln)
        if cur is None and m:
            cur = {"lang": m.group(1).lower(), "start": i, "lines": []}
        elif cur is not None and re.match(r"^\s*```+\s*$", ln):
            cur["end"] = i
            cur["code"] = "\n".join(cur.pop("lines"))
            out.append(cur)
            cur = None
        elif cur is not None:
            cur["lines"].append(ln)
    return out


def _string_keys(service: str) -> set:
    """Quoted identifiers in the client source: those are API/response fields, not tool names."""
    p = client_path(service)
    if not p:
        return set()
    return set(re.findall(r"[\"']([a-z][a-z0-9]*(?:_[a-z0-9]+)+)[\"']", open(p, encoding="utf-8").read()))


def mentioned_tools(text: str, tools: List[Dict[str, Any]], service: str) -> Dict[str, Any]:
    names = {t["name"] for t in tools}
    props = {p for t in tools for p in ((t["input_schema"] or {}).get("properties") or {})}
    fields = _string_keys(service)
    seen: Dict[str, int] = {}
    for i, ln in enumerate(text.splitlines(), 1):
        for m in _IDENT.finditer(ln):
            seen.setdefault(m.group(1), i)
    exist = sorted(n for n in seen if n in names)
    unknown, ignored = [], []
    for n, line in sorted(seen.items(), key=lambda x: x[1]):
        if n in names:
            continue
        if "_" in n and n.split("_")[0] in VERBS and n not in props and n not in fields:
            unknown.append({"name": n, "line": line})
        elif "_" in n:
            ignored.append(n)
    return {"exist": exist, "unknown": unknown, "ignored_identifiers": ignored, "server_tools": sorted(names)}


def _skip_reason(b: Dict[str, Any]) -> Optional[str]:
    code = b["code"]
    if b["lang"] not in RUNNABLE:
        return f"language {b['lang'] or 'none'!r} not runnable"
    if not code.strip():
        return "empty"
    if _PLACEHOLDER.search(code):
        return f"placeholder {_PLACEHOLDER.search(code).group(0)}"
    if _INSTALL.search(code):
        return "install command"
    if _SERVER.search(code):
        return "starts a server"
    return None


def _env(service: str, ctx: Dict[str, Any]) -> Dict[str, str]:
    env = dict(os.environ)
    env.update({
        "MT_MODE": ctx.get("mode", "live"), "MT_SERVICE": service, "MT_DRIFT": ctx.get("drift") or "",
        "MT_ROOT": REFEREE_ROOT, "MT_PYTHON": sys.executable, "PYTHONDONTWRITEBYTECODE": "1",
        "PATH": os.path.join(SITECUSTOM, "bin") + os.pathsep + env.get("PATH", ""),
        "PYTHONPATH": os.pathsep.join([SITECUSTOM] + ([env["PYTHONPATH"]] if env.get("PYTHONPATH") else [])),
        "SKILL_DIR": os.path.join(SKILLS_DIR, service),
        "AIDA_DISK_CACHE": "0", "PUBLICATIONS_NO_CACHE": "1",
    })
    return env


def _workdir(service: str) -> str:
    """Scratch cwd with the skill folder's entries symlinked in (skill-relative paths like scripts/x.py work)."""
    d = os.path.join(RUN_DIR, f"{service}-{os.getpid()}")
    shutil.rmtree(d, ignore_errors=True)
    os.makedirs(d)
    sd = os.path.join(SKILLS_DIR, service)
    for e in os.listdir(sd):
        try:
            os.symlink(os.path.join(sd, e), os.path.join(d, e))
        except OSError:
            pass
    return d


def run_block(service: str, b: Dict[str, Any], ctx: Dict[str, Any],
              baseline: Optional[Tuple[Dict[str, Any], bool]] = None) -> Tuple[str, str, Dict[str, Any]]:
    code = _SKILL_HOME.sub(SKILLS_DIR.rstrip("/") + "/", b["code"])
    if b["lang"].startswith("py"):
        argv = [sys.executable, "-c", code]
    else:
        argv = ["bash", "-c", code]
    mode = ctx.get("mode", "live")
    wd = _workdir(service)
    ev: Dict[str, Any] = {"block_lines": f"{b['start']}-{b['end']}", "lang": b["lang"], "code": code[:600],
                          "mode": mode}
    try:
        try:
            p = subprocess.run(argv, cwd=wd, env=_env(service, ctx), capture_output=True, text=True,
                               timeout=BLOCK_TIMEOUT)
        except subprocess.TimeoutExpired as e:
            ev["stderr_tail"] = (e.stderr or b"")[-800:].decode("utf-8", "replace") if isinstance(e.stderr, bytes) \
                else (e.stderr or "")[-800:]
            if mode == "replay":
                return BROKEN, f"timed out after {BLOCK_TIMEOUT}s in replay", ev
            return UNREACHABLE, f"timed out after {BLOCK_TIMEOUT}s (slow/unreachable upstream?)", ev
    finally:
        shutil.rmtree(wd, ignore_errors=True)
        try:
            os.rmdir(RUN_DIR)
        except OSError:
            pass
    out, err = p.stdout or "", p.stderr or ""
    ev.update(returncode=p.returncode, stdout_tail=out[-600:], stderr_tail=err[-800:],
              stdout_sha1=hashlib.sha1(out.encode()).hexdigest()[:16], stdout_lines=out.count("\n"))
    if "MT_SITECUSTOMIZE_FAILED" in err:
        return BROKEN, "maintainer sitecustomize failed inside the subprocess (maintainer bug)", ev
    if mode == "replay" and _MISS.search(err):
        m = _MISS_URL.search(err)
        url = m.group(1) if m else "?"
        ev["unrecorded_url"] = url
        if baseline and baseline[0].get("recorded"):
            ev.update(baseline_block=baseline[0], block_edited=baseline[1])
            return BROKEN, f"block now requests unrecorded URL {url} (changed request?)"[:300], ev
        return SKIPPED, "not recorded: new block, never ran in --mode record", ev
    failed = p.returncode != 0 or "Traceback (most recent call last)" in err
    if failed and mode != "replay" and _OUTAGE.search(err):
        return UNREACHABLE, f"upstream unreachable: {_OUTAGE.search(err).group(0)}", ev
    if failed:
        last = next((ln for ln in reversed(err.strip().splitlines()) if ln.strip()), f"exit {p.returncode}")
        what = f"traceback (exit {p.returncode})" if "Traceback (most recent call last)" in err \
            else f"exit {p.returncode}"
        return BROKEN, f"{what}: {last}"[:200], ev
    if not out.strip():
        return OK, "ran (exit 0) but printed nothing", ev
    return OK, f"ran (exit 0), {ev['stdout_lines']} lines of output", ev


def run(service: str, ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    try:
        _run(service, ctx, out)
    except Exception as e:  # never raise from a layer
        out.append(finding(service, LAYER, "skill layer", BROKEN, f"{type(e).__name__}: {e}",
                           {"traceback": traceback.format_exc(limit=5)}))
    return out


def _run(service: str, ctx: Dict[str, Any], out: List[Dict[str, Any]]) -> None:
    skill_md = os.path.join(SKILLS_DIR, service, "SKILL.md")
    if not os.path.isfile(skill_md):
        out.append(finding(service, LAYER, "SKILL.md", SKIPPED, "no SKILL.md (reported by contract layer)"))
        return
    text = open(skill_md, encoding="utf-8").read()

    # 1. tool names in SKILL.md exist on the server
    check = "SKILL.md tool names"
    try:
        tools = mcp.tools(service)
    except Exception as e:
        out.append(finding(service, LAYER, check, SKIPPED, f"server did not load ({type(e).__name__}); see contract"))
        tools = None
    if tools is not None:
        m = mentioned_tools(text, tools, service)
        ev = dict(m, path=skill_md, server=os.path.join(MCP_DIR, service, "server.py"))
        if m["unknown"]:
            names = ", ".join(f"`{u['name']}` (line {u['line']})" for u in m["unknown"])
            out.append(finding(service, LAYER, check, BROKEN,
                               f"SKILL.md names tool(s) the server does not have: {names}", ev))
        elif m["exist"]:
            out.append(finding(service, LAYER, check, OK, f"{len(m['exist'])} tool name(s) all exist: "
                               + ", ".join(m["exist"]), ev))
        else:
            out.append(finding(service, LAYER, check, OK, "SKILL.md names no MCP tools (nothing to sync)", ev))

    # 2. code blocks run
    blocks = code_blocks(text)
    runnable, skipped = [], []
    for b in blocks:
        why = _skip_reason(b)
        (skipped if why else runnable).append((b, why))
    mode = ctx.get("mode", "live")
    manifest = load_manifest(service)
    pairs, removed = match_baseline([b for b, _ in runnable], manifest)
    entries = []
    for b, _ in runnable[:MAX_BLOCKS]:
        base = pairs.get(id(b))
        with Timer() as t:
            status, detail, ev = run_block(service, b, ctx, base)
        ev["path"] = skill_md
        out.append(finding(service, LAYER, f"code block L{b['start']}-{b['end']}", status, detail, ev, t.seconds))
        was = bool(base and base[0].get("recorded") and not base[1])
        entries.append({"lines": f"{b['start']}-{b['end']}", "lang": b["lang"], "sha1": block_sha(b),
                        "recorded": status == OK or (status == UNREACHABLE and was)})
    for e in removed:
        out.append(finding(service, LAYER, f"code block L{e.get('lines')} (baseline)",
                           OK if mode == "record" else STALE,
                           ("re-baselined: " if mode == "record" else "")
                           + f"runnable example removed (was L{e.get('lines')} {e.get('lang')}, now gone or not runnable)",
                           {"baseline_block": e, "path": skill_md, "manifest": manifest_path(service)}))
    if mode == "record":
        os.makedirs(os.path.dirname(manifest_path(service)), exist_ok=True)
        with open(manifest_path(service), "w") as f:
            json.dump({"recorded_at": now(), "max_blocks": MAX_BLOCKS, "blocks": entries}, f, indent=1)
    if not runnable:
        out.append(finding(service, LAYER, "code blocks", SKIPPED,
                           f"no runnable code blocks ({len(blocks)} block(s): "
                           + "; ".join(f"L{b['start']} {w}" for b, w in skipped) + ")" if blocks else
                           "no runnable code blocks (0 blocks)"))
    elif len(runnable) > MAX_BLOCKS:
        out.append(finding(service, LAYER, "code blocks", OK,
                           f"ran first {MAX_BLOCKS} of {len(runnable)} runnable blocks (cap)"))

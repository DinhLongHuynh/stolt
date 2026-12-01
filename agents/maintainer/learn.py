"""Learn per-service baselines: which calls to watch, and what the eval answers should be.

    python -m agents.maintainer.learn [-s svc] [--force] [--no-agent]

For each service whose inventory hash differs from agents.maintainer/baselines/<svc>/inventory.json
(or with --force):
  1. agent (copilot -p, or MT_AGENT_CMD): writes ONLY baselines/<svc>/calls.json (2-5 cheap representative tool
     calls) and baselines/<svc>/eval.json (one deterministic assertion per eval CSV row). Both are
     validated (schema, tool names, argument names); invalid output is rejected and the previous
     files are restored. --no-agent reuses the existing files.
  2. deterministic: in net record mode, run every calls.json + eval.json call through MCP →
     fixtures/<svc>/*.json and baselines/<svc>/shapes.json ({call_id: fingerprint}, no values);
     check the eval assertions hold; run the optional builtin hooks and the skill layer (SKILL.md
     code blocks → baselines/<svc>/skill_blocks.json) in record mode so they replay too;
     save inventory.json (hash, per-eval-row and per-assertion hashes) as the "learned" marker;
     then re-run the shape/eval/builtin layers in replay to prove the recording replays offline.
     All or nothing: any failure restores the previous baseline files and exits non-zero.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from . import agent, discover, mcp, net
from .core import BASELINES_DIR, HERE, ROOT, Timer, now, services
from .shape import compare, fingerprint, get_path

BASELINES = BASELINES_DIR
OPS = ("eq", "contains", "approx", "ge", "in")


def bdir(service: str) -> str:
    return os.path.join(BASELINES, service)


def bpath(service: str, name: str) -> str:
    return os.path.join(bdir(service), name)


def load_json(path: str, default: Any = None) -> Any:
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save_json(path: str, obj: Any) -> None:
    """Atomic write (temp file + rename): a crash never leaves half a baseline file."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1, sort_keys=False, default=str)
        f.write("\n")
    os.replace(tmp, path)


BASELINE_FILES = ("calls.json", "eval.json", "shapes.json", "inventory.json", "skill_blocks.json")


def snapshot(service: str) -> Dict[str, Optional[bytes]]:
    out: Dict[str, Optional[bytes]] = {}
    for n in BASELINE_FILES:
        try:
            with open(bpath(service, n), "rb") as f:
                out[n] = f.read()
        except OSError:
            out[n] = None
    return out


def restore(service: str, snap: Dict[str, Optional[bytes]]) -> None:
    """Put the previous baseline back; new agent output that differs is kept as *.rejected.json."""
    for n, old in snap.items():
        p = bpath(service, n)
        cur = snapshot(service)[n]
        if cur == old:
            continue
        if cur is not None and n in ("calls.json", "eval.json"):
            with open(bpath(service, n.replace(".json", ".rejected.json")), "wb") as f:
                f.write(cur)
        if old is None:
            os.remove(p)
        else:
            with open(p + ".tmp", "wb") as f:
                f.write(old)
            os.replace(p + ".tmp", p)


def assertion_hash(a: Dict[str, Any]) -> str:
    keys = ("tool", "args", "path", "op", "expected", "tolerance")
    return hashlib.sha256(json.dumps({k: a.get(k) for k in keys}, sort_keys=True, default=str).encode()).hexdigest()[:16]


def baseline_hash(service: str) -> Optional[str]:
    return (load_json(bpath(service, "inventory.json")) or {}).get("hash")


# --------------------------------------------------------------------------- agent step

PROMPT = """You are the STOLT toolkit maintainer's "learn" step for the service `{svc}`.
Repository root: {root} (current directory). Do NOT edit any file except the two output files below.

Write exactly two JSON files:

1. {calls_rel}
   A JSON list of 2-5 representative, CHEAP tool calls that exercise the main code paths of this
   MCP server (derived from SKILL.md and the eval questions). Prefer small limits/page sizes
   (e.g. limit 3-5), stable inputs (well-known ids/DOIs that will not disappear) and tools whose
   responses have a rich structure. Each item:
     {{"id": "<short-kebab-id>", "tool": "<tool name>", "args": {{...}}, "why": "<one line>"}}

2. {eval_rel}
   A JSON list with ONE deterministic assertion per eval CSV row (ids below), that checks the
   key fact of the reference answer against a tool response. Each item:
     {{"id": "<eval row id>", "tool": "<tool name>", "args": {{...}}, "path": "<path into the response>",
      "op": "eq|contains|approx|ge|in", "expected": <value>, "tolerance": <number or null>,
      "note": "<what this checks>"}}
   Path syntax: dotted keys and list indexes, e.g. "files[0].name", "total_items", "by_type.dataset";
   "[*]" fans out over a list, e.g. "items[*].doi" (then use op "contains").
   op semantics: eq = exact equality; contains = substring (case-insensitive) for strings, or any list
   element equal/containing; approx = |got-expected| <= tolerance*|expected| (RELATIVE; use 0.02 for
   counts that grow over time); ge = got >= expected; in = got is one of the expected list.
   Keep assertions ROBUST: approx with tolerance 0.02 for counts that drift; contains for ids/DOIs in
   result lists (not list positions that can reorder); eq only for facts that should never change.
   Prefer small limits in args here too, but large enough that the asserted item is included.

VERIFY every call and assertion before finishing by running it, e.g.
  uv run -q --python 3.12 --with "fastmcp>=4.2.6,<5" python -c "from agents.maintainer import mcp; import json; print(json.dumps(mcp.call('{svc}', 'TOOL', {{...}}), indent=1)[:3000])"
and for assertions:
  uv run -q --python 3.12 --with "fastmcp>=4.2.6,<5" python -c "from agents.maintainer import mcp, shape; r = mcp.call('{svc}', 'TOOL', {{...}}); print(shape.compare('approx', shape.get_path(r, 'PATH'), EXPECTED, 0.02))"
Every call must succeed (no "error" key in the response) and every assertion must print True.
Be gentle with the live API: a handful of calls in total, no loops over many items.
Write valid JSON only (no comments). When both files are written and verified, stop.

Tools (name, description, input schema):
{tools}

Eval CSV rows ({eval_csv}):
{eval_rows}

SKILL.md ({skill_path}):
-----
{skill}
-----
"""


def build_prompt(inv: Dict[str, Any]) -> str:
    svc = inv["service"]
    tools = json.dumps([{"name": t["name"], "description": t["description"][:1500],
                         "input_schema": t["input_schema"]} for t in inv["tools"]], indent=1)
    rows = json.dumps(inv["eval_rows"], indent=1) if inv["eval_rows"] else "(none: write [] to eval.json)"
    return PROMPT.format(svc=svc, root=ROOT, calls_rel=os.path.relpath(bpath(svc, "calls.json"), ROOT),
                         eval_rel=os.path.relpath(bpath(svc, "eval.json"), ROOT), tools=tools,
                         eval_csv=inv.get("eval_csv") or "none", eval_rows=rows,
                         skill_path=inv["skill"].get("path"), skill=(inv["skill"].get("text") or "")[:20000])


def _check_args(tool: Dict[str, Any], args: Any, where: str) -> List[str]:
    if not isinstance(args, dict):
        return [f"{where}: args must be an object"]
    schema = tool.get("input_schema") or {}
    props = schema.get("properties") or {}
    errs = [f"{where}: unknown argument '{k}' for {tool['name']}" for k in args if props and k not in props]
    errs += [f"{where}: missing required argument '{k}' for {tool['name']}"
             for k in schema.get("required") or [] if k not in args]
    return errs


def validate(inv: Dict[str, Any], calls: Any, evals: Any) -> List[str]:
    tools = {t["name"]: t for t in inv["tools"]}
    errs: List[str] = []
    if not isinstance(calls, list) or not calls:
        errs.append("calls.json must be a non-empty list")
        calls = []
    elif len(calls) > 8:
        errs.append(f"calls.json has {len(calls)} calls (max 8)")
    seen = set()
    for i, c in enumerate(calls):
        w = f"calls[{i}]"
        if not isinstance(c, dict):
            errs.append(f"{w}: not an object")
            continue
        if not isinstance(c.get("id"), str) or not c["id"]:
            errs.append(f"{w}: missing id")
        elif c["id"] in seen:
            errs.append(f"{w}: duplicate id {c['id']}")
        seen.add(c.get("id"))
        if c.get("tool") not in tools:
            errs.append(f"{w}: unknown tool {c.get('tool')!r}")
        else:
            errs += _check_args(tools[c["tool"]], c.get("args", {}), w)
    if not isinstance(evals, list):
        errs.append("eval.json must be a list")
        evals = []
    row_ids = {r.get("id") for r in inv["eval_rows"]}
    for i, e in enumerate(evals):
        w = f"eval[{i}]"
        if not isinstance(e, dict):
            errs.append(f"{w}: not an object")
            continue
        if e.get("id") not in row_ids:
            errs.append(f"{w}: id {e.get('id')!r} is not an eval CSV row id")
        if e.get("tool") not in tools:
            errs.append(f"{w}: unknown tool {e.get('tool')!r}")
        else:
            errs += _check_args(tools[e["tool"]], e.get("args", {}), w)
        if not isinstance(e.get("path"), str):
            errs.append(f"{w}: path must be a string")
        if e.get("op") not in OPS:
            errs.append(f"{w}: op must be one of {OPS}")
        if "expected" not in e:
            errs.append(f"{w}: missing expected")
        tol = e.get("tolerance")
        if tol is not None and not isinstance(tol, (int, float)):
            errs.append(f"{w}: tolerance must be a number or null")
    return errs


def agent_step(inv: Dict[str, Any], timeout: int) -> Tuple[bool, str]:
    svc = inv["service"]
    os.makedirs(bdir(svc), exist_ok=True)
    backup = {n: load_json(bpath(svc, n)) for n in ("calls.json", "eval.json")}
    log = os.path.join(HERE, "report", f"learn-{svc}-{time.strftime('%Y%m%d-%H%M%S')}.md")
    print(f"  agent: {agent.name()} (log {os.path.relpath(log, ROOT)}) ...", flush=True)
    with Timer() as t:
        res = agent.run(build_prompt(inv), ROOT, log, timeout=timeout)
    print(f"  agent: returncode={res['returncode']} in {t.seconds:.0f}s", flush=True)
    calls, evals = load_json(bpath(svc, "calls.json")), load_json(bpath(svc, "eval.json"))
    errs = validate(inv, calls, evals)
    if not res["ok"] and calls is None:
        errs.insert(0, f"agent failed: {res['stdout_tail'][-500:]}")
    if errs:
        for n, obj in (("calls.json", calls), ("eval.json", evals)):
            if obj is not None:
                save_json(bpath(svc, n.replace(".json", ".rejected.json")), obj)
            if backup[n] is not None:
                save_json(bpath(svc, n), backup[n])
            elif os.path.exists(bpath(svc, n)):
                os.remove(bpath(svc, n))
        return False, "agent output rejected:\n    " + "\n    ".join(errs)
    return True, f"agent wrote {len(calls)} calls, {len(evals)} eval assertions"


# --------------------------------------------------------------------------- deterministic step

def record_step(inv: Dict[str, Any]) -> Tuple[bool, List[str], Dict[str, Any]]:
    svc = inv["service"]
    calls = load_json(bpath(svc, "calls.json"), [])
    evals = load_json(bpath(svc, "eval.json"), [])
    errs = validate(inv, calls, evals)
    if errs:
        return False, errs, {}
    msgs: List[str] = []
    ok = True
    shapes: Dict[str, Any] = {}
    with net.mode("record", svc):
        for c in calls:
            with Timer() as t:
                r = mcp.call(svc, c["tool"], c.get("args") or {})
            if isinstance(r, dict) and set(r) == {"error"}:
                ok = False
                msgs.append(f"call {c['id']}: ERROR {str(r['error'])[:200]}")
                continue
            shapes[c["id"]] = fingerprint(r)
            msgs.append(f"call {c['id']}: ok ({len(shapes[c['id']]['types'])} paths, {t.seconds:.1f}s)")
        for e in evals:
            r = mcp.call(svc, e["tool"], e.get("args") or {})
            try:
                if isinstance(r, dict) and set(r) == {"error"}:
                    raise RuntimeError(f"ERROR {str(r['error'])[:200]}")
                got = get_path(r, e["path"])
                good = compare(e["op"], got, e["expected"], e.get("tolerance"))
                msgs.append(f"eval {e['id']}: {'ok' if good else 'MISMATCH'} {e['op']} expected={e['expected']!r}"
                            + ("" if good else f" got={str(got)[:150]}"))
                ok = ok and good
            except Exception as ex:
                ok = False
                msgs.append(f"eval {e['id']}: {type(ex).__name__}: {ex}")
        from .layers import builtin, skill
        for f in builtin.run(svc, {"mode": "record"}):
            msgs.append(f"builtin {f['check']}: {f['status']} {f['detail'][:120]}")
        for f in skill.run(svc, {"mode": "record"}):  # also refreshes baselines/<svc>/skill_blocks.json
            msgs.append(f"skill {f['check']}: {f['status']} {f['detail'][:120]}")
            ok = ok and f["status"] in ("ok", "skip")
    return ok, msgs, shapes


def learn(service: str, force: bool, use_agent: bool, timeout: int) -> bool:
    """All or nothing: shapes.json + inventory.json are replaced only when every call records,
    every eval assertion holds and the fresh recording replays GREEN; otherwise the previous
    baseline (incl. calls.json/eval.json) is restored and learn fails."""
    print(f"[{service}]", flush=True)
    inv = discover.inventory(service)
    if not force and baseline_hash(service) == inv["hash"]:
        print("  up to date (hash unchanged); use --force to re-learn")
        return True
    snap = snapshot(service)

    def fail(why: str) -> bool:
        restore(service, snap)
        print(f"  NOT learned: {why}; previous baseline kept")
        return False

    if use_agent:
        good, msg = agent_step(inv, timeout)
        print("  " + msg)
        if not good:
            return fail("agent output rejected")
    elif not os.path.exists(bpath(service, "calls.json")):
        print("  no calls.json and --no-agent: nothing to record")
        return False
    good, msgs, shapes = record_step(inv)
    for m in msgs:
        print("  " + m)
    if not good:
        return fail("fix the calls/assertions above, then re-run")
    evals = load_json(bpath(service, "eval.json"), [])
    stored = {k: v for k, v in inv.items() if k != "skill"}
    stored["skill"] = {k: v for k, v in inv["skill"].items() if k != "text"}
    stored["eval_row_hashes"] = {r.get("id"): discover.row_hash(r) for r in inv["eval_rows"]}
    stored["eval_assertion_hashes"] = {e["id"]: assertion_hash(e) for e in evals}
    stored["learned_at"] = now()
    save_json(bpath(service, "shapes.json"), shapes)
    save_json(bpath(service, "inventory.json"), stored)
    bad = replay_check(service)
    for f in bad:
        print(f"  REPLAY {f['status'].upper()} {f['layer']}/{f['check']}: {f['detail'][:150]}")
    if bad:
        return fail("replay of the fresh recording is not GREEN (non-deterministic request URLs?)")
    print(f"  learned: baselines/{service}/ (hash {inv['hash'][:12]})")
    return True


def replay_check(service: str) -> List[Dict[str, Any]]:
    """Re-run shape/eval/builtin/skill offline on what was just recorded; returns the non-ok findings."""
    from .layers import builtin, eval as eval_layer, shape as shape_layer, skill
    with net.mode("replay", service):
        fs = [f for m in (shape_layer, eval_layer, builtin, skill) for f in m.run(service, {"mode": "replay"})]
    return [f for f in fs if f["status"] not in ("ok", "skip")]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-s", "--service", action="append", help="service folder (repeatable); default all")
    p.add_argument("--force", action="store_true", help="re-learn even if the hash is unchanged")
    p.add_argument("--no-agent", action="store_true", help="skip the agent; record existing calls.json/eval.json")
    p.add_argument("--timeout", type=int, default=900, help="agent timeout in seconds")
    a = p.parse_args(argv)
    if not a.no_agent and not agent.available():
        p.error(f"agent command not found: {agent.name()} (set MT_AGENT_CMD or use --no-agent)")
    results = {s: learn(s, a.force, not a.no_agent, a.timeout) for s in a.service or services()}
    bad = [s for s, ok in results.items() if not ok]
    print("learn: " + ("all ok" if not bad else "FAILED for " + ", ".join(bad)))
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

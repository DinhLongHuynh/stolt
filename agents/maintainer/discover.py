"""Inventory of one toolkit service (generic: works for any MCP/<svc> folder with a server.py).

    python -m agents.maintainer.discover [-s svc]      # prints the inventory JSON

inventory(service) -> {service, tools: [{name, description, input_schema}],
                       skill: {path, frontmatter, code_blocks, mentioned_tools},
                       eval_rows: [...], eval_csv, client, hash}
hash = sha256 over server.py + *_client.py + SKILL.md + eval CSV + the tool list, so any toolkit
change (code, skill, eval, tool surface) means "re-learn".
"""
from __future__ import annotations

import argparse
import csv
import glob
import hashlib
import json
import os
import re
import sys
from typing import Any, Dict, List, Optional

from .core import EVAL_DIR, MCP_DIR, ROOT, SKILLS_DIR, services

_FENCE = re.compile(r"^```([\w+-]*)[^\n]*\n(.*?)^```", re.S | re.M)


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def _rel(path: Optional[str]) -> Optional[str]:
    return os.path.relpath(path, ROOT) if path else None


def frontmatter(text: str) -> Dict[str, str]:
    """Flat `key: value` YAML frontmatter (enough for name/description; no yaml dependency)."""
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    out: Dict[str, str] = {}
    key = None
    for line in text[3:end].splitlines():
        m = re.match(r"^([A-Za-z_][\w-]*):\s*(.*)$", line)
        if m:
            key = m.group(1)
            out[key] = m.group(2).strip().strip("'\"")
        elif key and line.startswith((" ", "\t")):
            out[key] = (out[key] + " " + line.strip()).strip()
    return out


def skill_info(service: str, tool_names: List[str]) -> Dict[str, Any]:
    path = os.path.join(SKILLS_DIR, service, "SKILL.md")
    text = _read(path)
    blocks = [{"lang": m.group(1) or "", "code": m.group(2)} for m in _FENCE.finditer(text)]
    mentioned = sorted(t for t in tool_names if re.search(rf"(?<![\w-]){re.escape(t)}(?![\w-])", text))
    return {"path": _rel(path) if text else None, "frontmatter": frontmatter(text),
            "code_blocks": blocks, "mentioned_tools": mentioned, "text": text}


def eval_csv(service: str) -> Optional[str]:
    p = os.path.join(EVAL_DIR, f"{service}.csv")
    return p if os.path.isfile(p) else None


def eval_rows(service: str) -> List[Dict[str, str]]:
    p = eval_csv(service)
    if not p:
        return []
    with open(p, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if (r.get("service") or service) == service]


def row_hash(row: Dict[str, str]) -> str:
    """What an eval assertion is derived from: question + reference answer (not checked_on)."""
    text = json.dumps([row.get("question", ""), row.get("reference_answer", "")])
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def source_files(service: str) -> List[str]:
    d = os.path.join(MCP_DIR, service)
    files = [os.path.join(d, "server.py")] + sorted(glob.glob(os.path.join(d, "*_client.py")))
    files.append(os.path.join(SKILLS_DIR, service, "SKILL.md"))
    if eval_csv(service):
        files.append(eval_csv(service))
    return files


def compute_hash(service: str, tools: List[Dict[str, Any]]) -> str:
    h = hashlib.sha256()
    for p in source_files(service):
        h.update(_rel(p).encode() + b"\0")
        try:
            with open(p, "rb") as f:
                h.update(f.read())
        except OSError:
            h.update(b"<missing>")
        h.update(b"\0")
    h.update(json.dumps(sorted(tools, key=lambda t: t["name"]), sort_keys=True, default=str).encode())
    return h.hexdigest()


def inventory(service: str) -> Dict[str, Any]:
    from . import mcp
    from .core import client_path
    tools = mcp.tools(service)
    names = [t["name"] for t in tools]
    return {"service": service, "tools": tools, "skill": skill_info(service, names),
            "eval_csv": _rel(eval_csv(service)), "eval_rows": eval_rows(service),
            "client": _rel(client_path(service)), "hash": compute_hash(service, tools)}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-s", "--service", action="append")
    a = p.parse_args(argv)
    out = {}
    for s in a.service or services():
        inv = inventory(s)
        inv["skill"].pop("text", None)
        out[s] = inv
    json.dump(out, sys.stdout, indent=1, default=str)
    print()
    return 0


if __name__ == "__main__":
    sys.exit(main())

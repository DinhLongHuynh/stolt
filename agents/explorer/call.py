"""Call one toolkit MCP tool in-process (fastmcp Client on the server object).

Servers are imported once per process and reused, so a long-running app answers fast.
CLI for debugging: python -m agents.explorer.call <service> <tool> '<json args>'
"""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sys
import threading

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def parse(result):
    """CallToolResult -> JSON value; tool errors become {"error": ...}."""
    if getattr(result, "is_error", False):
        return {"error": " ".join(getattr(c, "text", "") for c in (result.content or [])) or "tool error"}
    sc = getattr(result, "structured_content", None)
    if isinstance(sc, dict):
        return sc["result"] if set(sc) == {"result"} else sc
    texts = [c.text for c in (result.content or []) if getattr(c, "text", None) is not None]
    if len(texts) == 1:
        try:
            return json.loads(texts[0])
        except ValueError:
            return texts[0]
    return texts


_SERVERS: dict = {}
_LOCK = threading.Lock()


def server(service: str):
    """Import MCP/<service>/server.py once (under a lock: imports are not thread-safe)."""
    with _LOCK:
        if service not in _SERVERS:
            d = os.path.join(ROOT, "MCP", service)
            if d not in sys.path:
                sys.path.insert(0, d)
            spec = importlib.util.spec_from_file_location(f"_explorer_{service.replace('-', '_')}",
                                                          os.path.join(d, "server.py"))
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _SERVERS[service] = mod.mcp
        return _SERVERS[service]


def call(service: str, tool: str, args: dict):
    """Blocking call; safe to run in a thread (own event loop)."""
    srv = server(service)
    from fastmcp import Client

    async def go():
        async with Client(srv) as c:
            return parse(await c.call_tool(tool, args, raise_on_error=False))
    return asyncio.run(go())


def main() -> None:
    service, tool, args = sys.argv[1], sys.argv[2], json.loads(sys.argv[3])
    try:
        out = call(service, tool, args)
    except Exception as e:  # report, never crash silently
        out = {"error": f"{type(e).__name__}: {e}"}
    sys.stdout.write(json.dumps(out))


if __name__ == "__main__":
    main()

"""Call any toolkit MCP server in-process (fastmcp Client on the server's `mcp` object).

In-process means maintainer.net's urllib patch sees every upstream request, so record/replay/drift
work without starting servers. Each call gets FRESH server + client modules (no stale in-memory
caches across modes) and disk caches are pointed at a throwaway dir.
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
import tempfile
from typing import Any, Dict, List

from .core import MCP_DIR, load_module

_TMP = tempfile.mkdtemp(prefix="stolt-maintainer-")
# Disk caches would hide drift; known knobs + a generic XDG fallback for future services.
os.environ.update({"AIDA_DISK_CACHE": "0", "PUBLICATIONS_NO_CACHE": "1",
                   "STOLT_CACHE_DIR": _TMP, "XDG_CACHE_HOME": _TMP})


def _purge(service: str) -> None:
    d = os.path.join(MCP_DIR, service)
    for name, mod in list(sys.modules.items()):
        f = getattr(mod, "__file__", None) or ""
        if f.startswith(d + os.sep):
            del sys.modules[name]


def server(service: str):
    """Fresh import of MCP/<service>/server.py; returns its FastMCP object."""
    _purge(service)
    mod = load_module(service, "server.py")
    srv = getattr(mod, "mcp", None)
    if srv is None:
        raise RuntimeError(f"MCP/{service}/server.py has no `mcp` object")
    return srv


def _run(coro):
    return asyncio.run(coro)


def tools(service: str) -> List[Dict[str, Any]]:
    from fastmcp import Client

    async def go():
        async with Client(server(service)) as c:
            return await c.list_tools()
    return [{"name": t.name, "description": t.description or "", "input_schema": getattr(t, "input_schema", None) or getattr(t, "inputSchema", None) or {}}
            for t in _run(go())]


def parse(result) -> Any:
    """CallToolResult → JSON-ish value. Tool-level errors become {"error": ...}."""
    if getattr(result, "is_error", False) or getattr(result, "isError", False):
        text = " ".join(getattr(c, "text", "") for c in (result.content or []))
        return {"error": text or "tool error"}
    sc = getattr(result, "structured_content", None)
    if isinstance(sc, dict):
        # FastMCP wraps non-object returns as {"result": ...}
        return sc["result"] if set(sc) == {"result"} else sc
    texts = [getattr(c, "text", None) for c in (result.content or [])]
    texts = [t for t in texts if t is not None]
    if len(texts) == 1:
        try:
            return json.loads(texts[0])
        except ValueError:
            return texts[0]
    return texts


def call(service: str, tool: str, args: Dict[str, Any], timeout: float = 90) -> Any:
    """Call one tool. Never raises for tool failures: returns {"error": ...}."""
    from fastmcp import Client

    async def go():
        async with Client(server(service)) as c:
            return await c.call_tool(tool, args or {}, raise_on_error=False, timeout=timeout)
    try:
        return parse(_run(go()))
    except Exception as e:  # transport/validation problems are findings, not crashes
        return {"error": f"{type(e).__name__}: {e}"}

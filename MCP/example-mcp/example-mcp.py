from __future__ import annotations
import os
from typing import Any
from fastmcp import FastMCP

mcp = FastMCP(
    "example-mcp",
    instructions="some-description",
)


@mcp.tool()
def tool_1() -> list[dict] | dict:
    """tool description"""
    return {}


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))

    run_kwargs: dict[str, Any] = {"transport": transport}
    if transport in {"http", "streamable-http"}:
        run_kwargs.update({"host": host, "port": port})

    mcp.run(**run_kwargs)

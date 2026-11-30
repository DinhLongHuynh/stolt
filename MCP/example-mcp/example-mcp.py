from __future__ import annotations
import os
import sys
from typing import Any, Literal
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from mcp.server.mcpserver import MCPServer  # noqa: E402



mcp = MCPServer(
    "example MCP server",
    instructions=(
        "some-description"
    ),
)


@mcp.tool()
def tool_1() -> list[dict] | dict:
    """tool description"""
    return tool_results


if __name__ == "__main__":
    mcp.run()

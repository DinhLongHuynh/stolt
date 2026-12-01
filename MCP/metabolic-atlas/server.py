from __future__ import annotations

import json
import os
from urllib.parse import quote
from urllib.error import URLError
from urllib.request import Request, urlopen

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

BASE = "https://metabolicatlas.org/api/v2/repository/integrated_models"
mcp = FastMCP(
    "metabolic-atlas",
    instructions="Read public genome-scale metabolic model metadata. Keep the model version with the result.",
)


def fetch_json(url: str):
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "STOLT/1.0"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.load(response)
    except (URLError, TimeoutError, ValueError) as error:
        raise ToolError(f"Upstream request failed for {url.split('?')[0]}: {type(error).__name__}") from error


@mcp.tool()
def list_models() -> dict:
    """List the integrated models and their public metadata."""
    return {"source": BASE, "models": fetch_json(BASE)}


@mcp.tool()
def get_model(name: str) -> dict:
    """Look up one exact integrated model name, such as Human-GEM."""
    if not name or not name[0].isalnum() or not all(c.isascii() and (c.isalnum() or c in "-_") for c in name):
        raise ToolError("Supply the exact short_name from list_models.")
    url = f"{BASE}/{quote(name, safe='')}"
    return {"source": url, "model": fetch_json(url)}


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        path="/mcp",
    )

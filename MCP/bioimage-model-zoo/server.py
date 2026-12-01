from __future__ import annotations

import json
import os
from typing import Annotated
from urllib.error import URLError
from urllib.request import Request, urlopen

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field


INDEX = "https://bioimage-io.github.io/collection-bioimage-io/collection.json"
mcp = FastMCP(
    "bioimage-model-zoo",
    instructions="Read model metadata from the public legacy collection. Check the current Zoo and RDF for compatibility.",
)


def fetch_json(url: str):
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "STOLT/1.0"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.load(response)
    except (URLError, TimeoutError, ValueError) as error:
        raise ToolError(f"Upstream request failed for {url.split('?')[0]}: {type(error).__name__}") from error


@mcp.tool()
def search_models(
    query: Annotated[str, Field(min_length=1, max_length=160)],
    limit: Annotated[int, Field(ge=1, le=25)] = 5,
) -> dict:
    """Search the legacy index by model name, ID, tags or description. Returns licence and RDF links."""
    terms = query.casefold().split()
    if not terms:
        raise ToolError("Supply a model name, task or tag.")
    fields = ("name", "id", "nickname", "description", "tags", "license", "rdf_source", "versions")
    matches = []
    for model in fetch_json(INDEX)["collection"]:
        if model.get("type") != "model":
            continue
        searchable = " ".join(str(model.get(key, "")) for key in fields[:5]).casefold()
        if all(term in searchable for term in terms):
            matches.append({key: model.get(key) for key in fields})
    return {"source": INDEX, "coverage": "legacy collection snapshot", "count": len(matches), "models": matches[:limit]}


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        path="/mcp",
    )

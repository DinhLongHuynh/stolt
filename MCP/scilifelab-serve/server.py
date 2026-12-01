from __future__ import annotations

import json
import os
from typing import Annotated
from urllib.parse import urlencode
from urllib.error import URLError
from urllib.request import Request, urlopen

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError
from pydantic import Field


BASE = "https://serve.scilifelab.se/openapi/v1"
ADMET = "https://admet-ai.serve.scilifelab.se/predict"
ADMET_RECORD = "https://serve.scilifelab.se/records/xa7v0-fk605/"
mcp = FastMCP(
    "scilifelab-serve",
    instructions="Discover public hosted apps. ADMET-AI returns research predictions, not clinical safety evidence.",
)


def fetch_json(url: str):
    request = Request(url, headers={"Accept": "application/json", "User-Agent": "STOLT/1.0"})
    try:
        with urlopen(request, timeout=20) as response:
            return json.load(response)
    except (URLError, TimeoutError, ValueError) as error:
        raise ToolError(f"Upstream request failed for {url.split('?')[0]}: {type(error).__name__}") from error


@mcp.tool()
def health() -> dict:
    """Check the platform API availability."""
    url = f"{BASE}/are-you-there"
    return {"source": url, "result": fetch_json(url)}


@mcp.tool()
def list_public_apps() -> dict:
    """List the public catalogue and numeric app IDs."""
    url = f"{BASE}/public-apps"
    return {"source": url, "apps": fetch_json(url)["data"]}


@mcp.tool()
def get_public_app(app_id: Annotated[int, Field(gt=0)]) -> dict:
    """Look up one catalogue entry by its numeric app ID (ADMET-AI is 5684)."""
    url = f"{BASE}/public-apps/{app_id}"
    return {"source": url, "app": fetch_json(url)["app"]}


@mcp.tool()
def predict_admet(smiles: Annotated[str, Field(min_length=1, max_length=1024)]) -> dict:
    """Predict ADMET properties for one public or synthetic compound SMILES. Check unparsed as well as predictions."""
    result = fetch_json(f"{ADMET}?{urlencode({'smiles': smiles})}")
    return {"source": ADMET, "model_record": ADMET_RECORD, "result": result}


if __name__ == "__main__":
    mcp.run(
        transport="streamable-http",
        host=os.getenv("HOST", "127.0.0.1"),
        port=int(os.getenv("PORT", "8000")),
        path="/mcp",
    )

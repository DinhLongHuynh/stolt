from __future__ import annotations
import os
import sys
from typing import Annotated, Any, Literal, Optional, Union
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fastmcp import FastMCP  # noqa: E402
import data_repository_client as dr  # noqa: E402
from pydantic import BeforeValidator  # noqa: E402


def _not_bool(value: Any) -> Any:
    if isinstance(value, bool):
        raise ValueError("id_or_doi must be an item id, DOI or URL, not a boolean")
    return value


IdOrDoi = Annotated[Union[str, int], BeforeValidator(_not_bool)]

SearchField = Literal["title", "description", "author", "keyword", "category"]

mcp = FastMCP(
    "data-repository",
    instructions=(
        "SciLifeLab Data Repository (figshare.scilifelab.se; Figshare institution 803, i.e. the "
        "main group and all facility/project subgroups): metadata of public items from Swedish "
        "life-science research. Only items on figshare.scilifelab.se are covered (most have "
        "DOIs 10.17044/scilifelab.<id>). Not every item is a dataset: there are also "
        "presentations, educational resources, software, posters, so say 'items' unless you "
        "filtered with item_type='dataset'. Search covers metadata (titles, descriptions, "
        "keywords, categories, authors), not file contents: no hit does not mean no data; report "
        "the terms you tried. Always report the licence (it differs per item and can change "
        "between versions; 'Restricted Access' means data on request) and say when an item is "
        "embargoed or metadata-only. A DOI ending in .vN is a specific version; report the "
        "version you used; published_date is the latest version's date, not the first "
        "publication (see list_versions). Files can be hundreds of GB: report sizes and links, never download. "
        "Be gentle: Figshare rate-limits bursts of requests."
    ),
)


def _safe(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except dr.DataRepositoryError as e:
        return {"error": str(e)}
    except Exception as e:  # never let a tool call crash the server
        return {"error": f"Unexpected error: {type(e).__name__}: {e}"}


@mcp.tool()
def repository_overview() -> dict:
    """How many public items the SciLifeLab Data Repository holds, broken down by item type
    (dataset, presentation, software, ...), the number of Figshare groups, and the oldest and
    newest publication dates. Counts are live and change as items are published."""
    return _safe(dr.overview)


@mcp.tool()
def search_items(
    query: str,
    limit: int = 10,
    item_type: Optional[str] = None,
    field: Optional[SearchField] = None,
) -> dict:
    """Search SciLifeLab Data Repository items (all groups) by metadata.

    Space-separated words must all match (implicit AND); 'OR' works; quotes make a phrase
    ("single cell"); matching is loose (word stems, so 'proteom' also finds proteomics).
    'AND' is rewritten; 'NOT x' is dropped (with a note), so exclude x yourself. Queries need
    at least 3 characters. field restricts to one field: title, description, author (full
    name e.g. 'Emma Lundberg', or surname), keyword (the item's tags) or category; several
    words are matched as one phrase and 'A OR B' matches either. Confirm authors with get_item.
    Older items with non-SciLifeLab DOIs can be found with query=':doi: <DOI>'.
    item_type (e.g. 'dataset', 'software', 'presentation'; plurals ok) is applied before limit.
    published_date is the date of the latest version, not of first publication.
    Zero hits means no metadata match, not proof that no data exist: try synonyms.
    """
    return _safe(dr.search, query, limit, item_type, field)


@mcp.tool()
def recent_items(limit: int = 10, item_type: Optional[str] = None) -> dict:
    """Most recently published items, newest first. Pass item_type='dataset' to list only
    datasets (the filter is applied before limit). Ordered by the latest version's date, so
    a new version of an older item appears as recent."""
    return _safe(dr.recent, limit, item_type)


@mcp.tool()
def get_item(id_or_doi: IdOrDoi, description_chars: int = 1500) -> dict:
    """Metadata of one item: title, type, DOI, version, licence, authors (ORCID), keywords,
    categories, description (HTML stripped, truncated), citation, funding, embargo and
    metadata-only status, file count, total size and largest file. description_chars <= 0
    leaves the description out.

    Accepts an id (35038009), a DOI (10.17044/scilifelab.35038009) or a figshare.scilifelab.se
    URL. A DOI ending in .vN returns that version (its licence and files); otherwise the latest.
    published_date is the returned version's date; first_online_date is when the item first
    went online. Items not on figshare.scilifelab.se return an error.
    """
    return _safe(dr.item, id_or_doi, description_chars)


@mcp.tool()
def list_files(id_or_doi: IdOrDoi, limit: int = 50, sort: Literal["size", "name"] = "size") -> dict:
    """Files of one item: name, size (bytes and human-readable), md5 and download link.
    Never downloads anything. Totals and the file count cover ALL files (the list is paginated
    to completion); sort='size' puts the largest first. A DOI ending in .vN lists that version's
    files. Embargoed and metadata-only items have no public files; declared_size still gives
    the size Figshare records for them."""
    return _safe(dr.files, id_or_doi, limit, sort)


@mcp.tool()
def list_versions(id_or_doi: IdOrDoi) -> dict:
    """All versions of an item with each version's DOI (.vN), publication date, licence,
    file count and size, plus first_published. Use when asked when an item was first
    published, what changed, or which version to cite. Details are fetched for the newest 10
    versions and v1; others are listed by DOI only (with a note)."""
    return _safe(dr.versions, id_or_doi)


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))

    run_kwargs: dict[str, Any] = {"transport": transport}
    if transport in {"http", "streamable-http"}:
        run_kwargs.update({"host": host, "port": port})

    mcp.run(**run_kwargs)

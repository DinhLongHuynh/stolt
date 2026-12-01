from __future__ import annotations
import os
import sys
from typing import Any, Literal, Optional
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fastmcp import FastMCP  # noqa: E402
import publications_client as pc  # noqa: E402

mcp = FastMCP(
    "publications",
    instructions=(
        "SciLifeLab Publications DB (publications.scilifelab.se): papers that used SciLifeLab "
        "infrastructure units, each labelled with the facilities involved (e.g. 'Cryo-EM', "
        "'National Genomics Infrastructure'). It is NOT all SciLifeLab research: papers by "
        "SciLifeLab-affiliated researchers are in publications-affiliated.scilifelab.se (not "
        "covered). Facility labels must match exactly: tools resolve case/spelling variants, common names (NGI, NBIS) and "
        "suggest close matches; check list_labels when unsure. A paper can carry several labels "
        "(NGI has an umbrella label plus unit labels), so label counts overlap. 'year' is the year "
        "of the published date, which can be partial or a future issue date; the current year is "
        "incomplete. Use matched_count for totals, never the length of a truncated list. Search "
        "matches metadata words, not abstracts: no hit does not mean no paper. The site is slow and "
        "flaky: results are cached for 24 h; on an error, say the DB is unavailable rather than "
        "guessing. Cite the source URL and retrieval date from provenance."
    ),
)


def _safe(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except pc.PublicationsError as e:
        return {"error": str(e)}


@mcp.tool()
def list_labels(query: Optional[str] = None) -> dict:
    """List the facility labels with all-time publication counts and active years.

    query keeps labels with a word starting with it, case-insensitive (e.g. 'NGI', 'proteom').
    Use it to find the exact label before counting a facility's output. Other tools also
    accept common names ('NGI', 'NBIS', 'cryo electron microscopy').
    """
    return _safe(pc.list_labels, query)


@mcp.tool()
def search_publications(
    terms: str,
    label: Optional[str] = None,
    year: Optional[int] = None,
    limit: int = 20,
    all_words: bool = True,
) -> dict:
    """Keyword search over title words, author names, journal, DOI, PMID, label words or ORCID.

    The server ORs words with prefix matching; all_words=True (default) keeps only hits that
    contain every word (word-start match). Quotes are stripped (the server can't search
    phrases). label and year
    filter the hits. Returns matched_count (after filtering) and the newest `limit` records.
    """
    return _safe(pc.search_publications, terms, label, year, limit, all_words)


@mcp.tool()
def publications_by_label(label: str, year: Optional[int] = None, limit: int = 20) -> dict:
    """Papers credited to one facility label, optionally in one year, newest first.

    matched_count is the total for label (and year). Big labels (>500 papers, e.g. National
    Genomics Infrastructure, NBIS) are served from the fast per-year listings, without authors.
    """
    return _safe(pc.publications_by_label, label, year, limit)


@mcp.tool()
def publications_by_year(
    year: int, label: Optional[str] = None, limit: int = 20, with_authors: bool = False
) -> dict:
    """Papers published in one year, optionally for one facility label, newest first.

    Uses the fast compact listing without authors; with_authors=True fetches the full
    listing (~3.5 MB, can time out on a bad day).
    """
    return _safe(pc.publications_by_year, year, label, limit, with_authors)


@mcp.tool()
def get_publication(identifier: str) -> dict:
    """One paper by DOI (10.xxxx/...), PMID (digits) or DB IUID (32 hex chars).

    Returns the facility labels with their qualifier (Service / Collaborative / ...), authors,
    journal and abstract. found=False means the paper is not in this DB.
    """
    return _safe(pc.get_publication, identifier)


@mcp.tool()
def publication_counts(
    by: Literal["year", "label"] = "year",
    year: Optional[int] = None,
    label: Optional[str] = None,
    top: Optional[int] = None,
) -> dict:
    """Publication counts per year or per facility label.

    by='year': all papers per year, or one label's papers per year (label=...); year=... keeps one row.
    by='label': all-time counts per label, or counts within one year (year=...); top=N keeps the
    N largest. Label counts overlap because a paper can have several labels.
    """
    return _safe(pc.publication_counts, by, year, label, top)


@mcp.tool()
def researcher_publications(
    orcid: str, label: Optional[str] = None, year: Optional[int] = None, limit: int = 20
) -> dict:
    """Papers in the DB linked to a researcher by ORCID (e.g. 0000-0002-9383-3209).

    Only authors whose ORCID the DB knows are linked; otherwise search by family name.
    """
    return _safe(pc.researcher_publications, orcid, label, year, limit)


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))

    run_kwargs: dict[str, Any] = {"transport": transport}
    if transport in {"http", "streamable-http"}:
        run_kwargs.update({"host": host, "port": port})

    mcp.run(**run_kwargs)

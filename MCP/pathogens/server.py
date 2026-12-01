from __future__ import annotations
import os
import sys
from typing import Any, Literal, Optional
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fastmcp import FastMCP  # noqa: E402
import pathogens_client as pc  # noqa: E402

DataType = Literal["sequences", "analyses", "raw_reads", "samples", "assemblies"]
Breakdown = Literal["taxon", "collection_year", "first_public_year", "host", "region", "center",
                    "platform", "library_strategy", "analysis_type", "classification"]

mcp = FastMCP(
    "pathogens",
    instructions=(
        "Data behind the Swedish Pathogens Portal (pathogens.se, SciLifeLab): public ENA genomic data "
        "of pathogens from Sweden, weekly virus levels in Swedish wastewater (SLU), the portal's "
        "dashboard datasets (mostly COVID-19-era), and Swedish-affiliated publications. "
        "These are research data, not official case statistics: for reported cases refer to the "
        "Public Health Agency of Sweden (Folkhälsomyndigheten). ENA counts are records, not cases, "
        "and recent years are incomplete because data are published late. Read the 'notes' in every "
        "result and cite the source, DOI or query given."
    ),
)


def _safe(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except pc.PathogensError as e:
        return {"error": str(e)}


@mcp.tool()
def resolve_pathogen(name: str) -> dict:
    """Match a pathogen name to NCBI/ENA taxonomy: scientific names, common names ('mpox',
    'SARS-CoV-2', 'HIV', 'RSV') and clinical shorthand ('MRSA', 'TB', 'hepatitis C'), or an
    NCBI taxon ID. Read 'warnings': MRSA/EHEC/ESBL are phenotypes and map to the whole species."""
    return _safe(pc.resolve_pathogen, name)


@mcp.tool()
def count_genomic_data(
    pathogen: Optional[str] = None,
    data_type: Optional[DataType] = None,
    breakdown: Optional[Breakdown] = None,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    limit: int = 20,
) -> dict:
    """Count public ENA records of pathogens from Sweden (as on the portal's Genomic data page).

    pathogen: name or NCBI taxon ID. A name includes strains/serovars and, for a genus, all its
    species; a numeric ID matches only that exact taxon. Omit it for all pathogens.
    data_type: sequences, analyses, raw_reads, samples or assemblies; omit to count all five.
    Do not add the types together (one isolate appears in several).
    breakdown (needs one data_type, default samples): taxon, collection_year, first_public_year,
    host, region, center, platform, library_strategy, analysis_type, classification.
    year_from/year_to filter on collection date (inclusive).
    """
    return _safe(pc.count_genomic_data, pathogen, data_type, breakdown, year_from, year_to, limit)


@mcp.tool()
def search_genomic_records(
    pathogen: Optional[str] = None,
    data_type: DataType = "samples",
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    sort: Literal["newest_collected", "oldest_collected", "newest_public"] = "newest_collected",
    limit: int = 10,
) -> dict:
    """Individual ENA records (max 100) of Swedish pathogen data: accession, organism, dates, host,
    region/centre and a link to the ENA browser. newest_public works for raw_reads and samples."""
    return _safe(pc.search_genomic_records, pathogen, data_type, year_from, year_to, sort, limit)


@mcp.tool()
def wastewater(target: Optional[str] = None, city: Optional[str] = None, weeks: int = 8) -> dict:
    """Weekly virus levels in Swedish wastewater (SLU-SEEC surveillance, 19 treatment plants,
    since Sept 2023): SARS-CoV-2, influenza A, influenza B, RSV, norovirus GII.

    target: 'sars-cov-2', 'influenza-a', 'influenza-b', 'rsv' or 'norovirus'. city: a plant or town
    ('Uppsala', 'Göteborg'; 'Stockholm' gives its four plants). Without target and city: list sites,
    targets and the date range. Returns per-site weekly series (PMMoV-normalised level and copies per
    day per inhabitant), the latest value per site and the median across sites for the same week.
    Compare a site with itself over time; data are preliminary.
    """
    return _safe(pc.wastewater, target, city, weeks)


@mcp.tool()
def list_datasets() -> dict:
    """All dashboards on pathogens.se with description, last change, downloadable files and DOIs.
    Most are historic COVID-19 data (vaccination, serology, symptom study, variants in Uppsala,
    historic wastewater from Uppsala, Gothenburg and Stockholm)."""
    return _safe(pc.list_datasets)


@mcp.tool()
def read_dataset(
    dashboard: str,
    file_index: int = 0,
    filter_column: Optional[str] = None,
    filter_value: Optional[str] = None,
    limit: int = 20,
    from_end: bool = False,
) -> dict:
    """Read a dashboard's CSV (id or name from list_datasets): column summary (missing values,
    range or example values) and up to `limit` rows, optionally only rows where filter_column
    equals filter_value (case and å/ä/ö insensitive). from_end returns the last rows."""
    return _safe(pc.read_dataset, dashboard, file_index, filter_column, filter_value, limit, from_end)


@mcp.tool()
def search_publications(terms: str, limit: int = 10, since_year: Optional[int] = None) -> dict:
    """Recent publications with at least one Swedish-affiliated author whose abstract mentions the
    terms (Europe PMC), newest first. Give synonyms comma-separated, e.g.
    'mpox, monkeypox' or 'RSV, respiratory syncytial virus'."""
    return _safe(pc.search_publications, terms, limit, since_year)


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))

    run_kwargs: dict[str, Any] = {"transport": transport}
    if transport in {"http", "streamable-http"}:
        run_kwargs.update({"host": host, "port": port})

    mcp.run(**run_kwargs)

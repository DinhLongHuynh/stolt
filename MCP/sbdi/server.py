from __future__ import annotations
import os
import sys
from typing import Any, Literal, Optional
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fastmcp import FastMCP  # noqa: E402
import sbdi_client as sb  # noqa: E402

Breakdown = Literal["year", "month", "county", "municipality", "national_park", "nature_reserve",
                    "data_source", "basis_of_record", "species", "species_group"]
AreaKind = Literal["county", "municipality", "national_park", "nature_reserve", "biogeographic_region"]
SpeciesList = Literal["red_list", "invasive", "alien_risk", "restricted"]
QualityProfile = Literal["SBDI", "CSDM", "re-usable", "none"]

mcp = FastMCP(
    "sbdi",
    instructions=(
        "SBDI (Swedish Biodiversity Data Infrastructure, biodiversitydata.se): ~175 million species "
        "occurrence records for Sweden, mostly from Artportalen (citizen science), bird ringing, the "
        "National Forest Inventory and museum collections. Use resolve_name first when a name may be "
        "ambiguous or misspelled. Counts are records, not individuals: they reflect observer effort, "
        "not abundance, and zero records does not mean absence. Restricted-access species (large "
        "carnivores, some raptors) are heavily under-represented. Recent months lag behind. Report "
        "the total with the filters, quality profile and the portal_url, and name the main data "
        "sources."
    ),
)


def _safe(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except sb.SBDIError as e:
        return {"error": str(e)}


def _filters(taxon, county, municipality, national_park, nature_reserve, lat, lon, radius_km,
             year_from, year_to, data_source, basis_of_record, species_group, on_list,
             sweden_only, quality_profile) -> dict:
    return dict(taxon=taxon, county=county, municipality=municipality, national_park=national_park,
                nature_reserve=nature_reserve, lat=lat, lon=lon, radius_km=radius_km,
                year_from=year_from, year_to=year_to, data_source=data_source,
                basis_of_record=basis_of_record, species_group=species_group, on_list=on_list,
                sweden_only=sweden_only, quality_profile=quality_profile)


@mcp.tool()
def resolve_name(name: str) -> dict:
    """Match a scientific name, a Swedish or English common name (e.g. 'lodjur', 'blåbär'),
    or a taxon ID to the taxon SBDI uses.

    Returns taxon_id (a GBIF backbone key), accepted name, rank, match type and classification.
    Read 'warnings': a misspelled species can silently match only its genus ('higherMatch'),
    synonyms resolve to the accepted name, and common names may be ambiguous.
    """
    return _safe(sb.resolve_name, name)


@mcp.tool()
def count_occurrences(
    taxon: Optional[str] = None,
    breakdown: Optional[Breakdown] = None,
    county: Optional[str] = None,
    municipality: Optional[str] = None,
    national_park: Optional[str] = None,
    nature_reserve: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    radius_km: Optional[float] = None,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    data_source: Optional[str] = None,
    basis_of_record: Optional[str] = None,
    species_group: Optional[str] = None,
    on_list: Optional[SpeciesList] = None,
    sweden_only: bool = True,
    quality_profile: QualityProfile = "SBDI",
    limit: int = 25,
) -> dict:
    """Count occurrence records, optionally broken down by year, month, county, municipality,
    national park, nature reserve, data source, basis of record, species or species group.

    taxon: scientific/common name or taxon ID; includes all lower taxa (a genus counts its species).
    Areas: county ('Uppsala' or 'Uppsala län'), municipality ('Umeå'), national_park, nature_reserve
    (use find_area for valid names), or a circle (lat, lon, radius_km). Area filters need coordinates.
    year_from/year_to are inclusive. basis_of_record e.g. HUMAN_OBSERVATION, PRESERVED_SPECIMEN.
    species_group e.g. Birds, Mammals, Plants, Insects. on_list restricts to species on the Swedish
    Red List 2020, invasive list, alien-risk list or restricted-access list.
    quality_profile 'SBDI' (default, as in the web portal) drops suspect records; 'none' keeps all.
    Returns total_records, the breakdown, top data sources, notes to read, and portal_url.
    """
    return _safe(sb.count_occurrences, breakdown=breakdown, limit=limit,
                 **_filters(taxon, county, municipality, national_park, nature_reserve, lat, lon,
                            radius_km, year_from, year_to, data_source, basis_of_record,
                            species_group, on_list, sweden_only, quality_profile))


@mcp.tool()
def list_species(
    taxon: Optional[str] = None,
    county: Optional[str] = None,
    municipality: Optional[str] = None,
    national_park: Optional[str] = None,
    nature_reserve: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    radius_km: Optional[float] = None,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    data_source: Optional[str] = None,
    basis_of_record: Optional[str] = None,
    species_group: Optional[str] = None,
    on_list: Optional[SpeciesList] = None,
    sweden_only: bool = True,
    quality_profile: QualityProfile = "SBDI",
    limit: int = 50,
) -> dict:
    """Which species have been recorded in an area or under other filters, most-recorded first.

    Use taxon for a higher group (e.g. 'Aves', 'Bombus', 'Orchidaceae') or species_group
    (e.g. Birds). on_list='red_list' gives red-listed species only. Returns species_count
    (distinct species with at least one record) and the top `limit` species with record counts.
    Record counts measure reporting, not abundance.
    """
    return _safe(sb.list_species, limit=limit,
                 **_filters(taxon, county, municipality, national_park, nature_reserve, lat, lon,
                            radius_km, year_from, year_to, data_source, basis_of_record,
                            species_group, on_list, sweden_only, quality_profile))


@mcp.tool()
def search_occurrences(
    taxon: Optional[str] = None,
    county: Optional[str] = None,
    municipality: Optional[str] = None,
    national_park: Optional[str] = None,
    nature_reserve: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    radius_km: Optional[float] = None,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    data_source: Optional[str] = None,
    basis_of_record: Optional[str] = None,
    species_group: Optional[str] = None,
    on_list: Optional[SpeciesList] = None,
    sweden_only: bool = True,
    quality_profile: QualityProfile = "SBDI",
    sort: Literal["newest", "oldest"] = "newest",
    limit: int = 10,
) -> dict:
    """Individual occurrence records (max 100): date, coordinates and their uncertainty,
    county, data source, licence and a link to each record. Same filters as count_occurrences.

    Use it for 'latest sightings' or examples; use count_occurrences for numbers.
    """
    return _safe(sb.search_occurrences, limit=limit, sort=sort,
                 **_filters(taxon, county, municipality, national_park, nature_reserve, lat, lon,
                            radius_km, year_from, year_to, data_source, basis_of_record,
                            species_group, on_list, sweden_only, quality_profile))


@mcp.tool()
def species_status(taxon: str) -> dict:
    """Is a species on the Swedish Red List 2020, the invasive species list, the 2018 alien
    species risk assessment, or the restricted-access (sensitive) list?

    The Red List category (CR/EN/VU/NT/DD) is NOT in SBDI: report membership only and refer to
    SLU Artdatabanken (artfakta.se) for the category and the current edition. Restricted-access
    species have their coordinates generalised (e.g. 25 km) and many records withheld.
    """
    return _safe(sb.species_status, taxon)


@mcp.tool()
def find_area(kind: AreaKind, contains: Optional[str] = None, limit: int = 50) -> dict:
    """Valid names for area filters: county (21 län), municipality (kommuner), national_park,
    nature_reserve or biogeographic_region. Use 'contains' to search, e.g. kind='nature_reserve',
    contains='Ottenby'."""
    return _safe(sb.find_area, kind, contains, limit)


@mcp.tool()
def dataset_info(data_source: str) -> dict:
    """Citation, licence, DOI and data currency of a data source, by uid (e.g. 'dr5') or name
    (e.g. 'Artportalen'). Use it to cite the main sources behind a number."""
    return _safe(sb.dataset_info, data_source)


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))

    run_kwargs: dict[str, Any] = {"transport": transport}
    if transport in {"http", "streamable-http"}:
        run_kwargs.update({"host": host, "port": port})

    mcp.run(**run_kwargs)

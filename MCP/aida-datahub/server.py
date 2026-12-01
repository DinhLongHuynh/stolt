from __future__ import annotations
import os
import sys
from typing import Any, Literal, Optional
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fastmcp import FastMCP  # noqa: E402
import aida_datahub_client as aida  # noqa: E402

mcp = FastMCP(
    "aida-datahub",
    instructions=(
        "AIDA Data Hub (SciLifeLab/NBIS): catalogue of medical imaging datasets for AI research "
        "in Sweden (radiology CT/MR/X-ray/mammography and whole-slide pathology). "
        "These tools read METADATA only. The images are 'Controlled access': never claim you "
        "can download or show them. Explain the dataset's own access route instead (REMS "
        "application, emailing the provider, or the SCAPIS procedure) and give its links. "
        "Report every licence a dataset has (e.g. Controlled access + AIDA BY license). "
        "Modality codes are DICOM: SM = whole-slide pathology (WSI), CR/DX = X-ray, "
        "MG = mammography, MR = MRI, CT; 'Synthetic CT' is generated from MR. "
        "'not reported' means the field is empty: say so, never guess or show it as 0. "
        "Scans are images/series, not patients; some counts are text (BRGANDI), keep them as "
        "text. Totals over the catalogue are lower bounds: give the coverage. "
        "origin 'Synthetic' (BRGANDI, SHBAMRI) means generated images, not patients. "
        "Status 'Ongoing' does not mean unavailable. Cite the DOI (10.23698/aida/...) and "
        "dataset page, and the retrieval time from provenance."
    ),
)


def _safe(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except aida.AidaDataHubError as e:
        return {"error": str(e)}


@mcp.tool()
def list_datasets(
    modality: Optional[str] = None,
    organ: Optional[str] = None,
    area: Optional[str] = None,
    status: Optional[Literal["Ongoing", "Completed"]] = None,
    limit: int = 100,
) -> dict:
    """List AIDA Data Hub datasets as compact rows (DOI, short name, name, area, modality,
    organ, status, scans, size, licences, page URL), optionally filtered.

    modality: DICOM code (CT, MR, CR, DX, MG, SM, 'Synthetic CT') or a word: 'WSI' /
    'whole slide' / 'histology' -> SM, 'x-ray' -> CR/DX, 'mammography' -> MG, 'MRI' -> MR.
    organ: catalogue organ name, case-insensitive substring (e.g. Breast, Lung, Heart, Femur).
    area: 'radiology' (includes 'Radiology/Radiotherapy'), 'pathology' or 'radiotherapy'.
    The 48 SCAPIS CT datasets are listed last. Use summary() to see valid values.
    """
    return _safe(aida.list_datasets, modality, organ, area, status, limit)


@mcp.tool()
def search_datasets(query: str, limit: int = 15) -> dict:
    """Free-text search (e.g. 'femur fracture', 'breast whole slide', 'coronary calcium').

    Matches short name, title, keywords, organ, area, description and annotation text,
    case-insensitively, tolerant of plurals and UK/US spelling. Modality words in the query
    ('WSI', 'x-ray', 'MRI', 'CT') become modality filters. Datasets matching every term come
    first; if none do, partial matches are returned with a 'note'. 'matched_in' shows where.
    """
    return _safe(aida.search_datasets, query, limit)


@mcp.tool()
def get_dataset(dataset: str) -> dict:
    """Full metadata for one dataset, by short name (AFFAI), DOI (10.23698/aida/affai),
    DOI URL or dataset page URL.

    Returns description, annotation, counts (scans, annotations, size), modality explained,
    organs, scanner/stain/resolution/age span ('not reported' when empty), authors, contacts,
    all licences with their terms, related papers, how to cite the dataset, and 'access':
    the access route (rems / email / scapis), instructions and links (REMS 'Apply for access'
    URL or the provider's email address). Unknown IDs return an error with closest matches.
    """
    return _safe(aida.get_dataset, dataset)


@mcp.tool()
def summary() -> dict:
    """Catalogue overview: number of datasets; counts by area, modality (with code meanings),
    organ, status, origin, licence and access route; total scans and annotations as the sum
    of numeric values with coverage ('52 of 77 report a number') and text-only counts listed
    separately; total size. Use it for 'how many ...' questions and to find valid filters."""
    return _safe(aida.summary)


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))

    run_kwargs: dict[str, Any] = {"transport": transport}
    if transport in {"http", "streamable-http"}:
        run_kwargs.update({"host": host, "port": port})

    mcp.run(**run_kwargs)

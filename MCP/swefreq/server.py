# /// script
# requires-python = ">=3.10"
# dependencies = ["mcp>=2.3,<3"]
# ///
"""SweFreq MCP server: Swedish population allele frequencies for any MCP agent.

Run:  uv run MCP/swefreq/server.py        (stdio transport)

All coordinates are GRCh37. The tools return cohort, release and build
with every number so the agent can cite its source.
"""

from __future__ import annotations

import os
import sys
from typing import Any, Literal

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.mcpserver import MCPServer  # noqa: E402

import swefreq_client as sf  # noqa: E402

Dataset = Literal["SweGen", "ACpop"]

mcp = MCPServer(
    "swefreq",
    instructions=(
        "SweFreq (NBIS/SciLifeLab) allele frequencies for Swedish cohorts: SweGen "
        "(1,000 people across Sweden) and ACpop (300 people, Västerbotten). "
        "Coordinates are GRCh37, not GRCh38: prefer rsIDs, or use liftover first. "
        "Report frequencies as AF plus allele count / allele number, with cohort and release. "
        "Research use only, not clinical interpretation."
    ),
)


def _safe(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except sf.SweFreqError as e:
        return {"error": str(e)}


@mcp.tool()
def list_datasets() -> list[dict] | dict:
    """List SweFreq cohorts with size, sequencing technology, current release and
    whether they can be queried (Genome of Sweden cannot)."""
    return _safe(sf.datasets)


@mcp.tool()
def search(term: str, dataset: Dataset = "SweGen") -> dict:
    """Resolve a gene symbol, Ensembl ID, rsID or GRCh37 variant (chrom-pos-ref-alt).

    Returns the match type (gene / variant / transcript / region / not_found).
    Read the 'warning' field: a 'region' or alias hit is usually not what was asked for.
    ACpop has no rsIDs, so search rsIDs in SweGen.
    """
    return _safe(sf.search, term, dataset)


@mcp.tool()
def variant_frequency(query: str, dataset: Dataset = "SweGen") -> dict:
    """Allele frequency of one variant, given as an rsID (e.g. rs1042522) or a GRCh37
    variant (e.g. 17-7579472-G-C).

    Returns allele count, allele number, frequency, filter status, gene/protein change,
    the cohort and data release, and the same variant in the other cohort when present.
    rsIDs work for ACpop too (resolved via SweGen). With no exact match, 'variants_nearby'
    lists what SweFreq has at that position: the same change may sit under another rsID
    or indel spelling (match by HGVS, then query its variant_id).
    """
    return _safe(sf.variant, query, dataset)


@mcp.tool()
def gene_variants(
    gene: str,
    dataset: Dataset = "SweGen",
    coding_only: bool = False,
    pass_only: bool = True,
    limit: int = 25,
) -> dict:
    """Variants in a gene (symbol or ENSG ID), highest frequency first.

    coding_only keeps missense, synonymous, LoF and splice variants.
    pass_only (default) drops variants that failed QC; the count dropped is reported.
    Includes the gene's strand: on the minus strand, genomic alleles are the reverse
    complement of the c. (coding) alleles.
    """
    return _safe(sf.gene, gene, dataset, coding_only, pass_only, limit)


@mcp.tool()
def liftover(chrom: str, pos: int, from_build: Literal["GRCh38", "GRCh37"] = "GRCh38") -> dict:
    """Convert one position between GRCh38 and GRCh37 (via Ensembl REST).

    Use before querying SweFreq with GRCh38 coordinates. Check the ref allele afterwards.
    """
    return _safe(sf.liftover, chrom, pos, from_build)


if __name__ == "__main__":
    mcp.run()

from __future__ import annotations
import asyncio
import os
import sys
from typing import Any, Literal, Optional
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fastmcp import FastMCP  # noqa: E402
import funcoup_client as fc  # noqa: E402

Algorithm = Literal["group", "local", "maxlink", "topas"]

mcp = FastMCP(
    "funcoup",
    instructions=(
        "FunCoup 6 (funcoup.org; Sonnhammer lab, Stockholm University / SciLifeLab): genome-wide "
        "functional association networks for 23 evidence species plus 618 orthology-transferred "
        "species. Species are NCBI taxids (human 9606, mouse 10090). Calls are slow (15-100 s; "
        "MaxLink and TOPAS several minutes): tell the user, put all genes in one call and don't loop "
        "over genes. If a gene name is ambiguous, ask the user and rerun with the UniProt ID. "
        "State the parameters (species, algorithm, PPV cutoff, depth, nodes per step). For every "
        "link give its link class and known/predicted status. A '->' means A regulates B, never "
        "activation or inhibition. PPV is a class-level precision, not a pair probability. No link "
        "means 'no link in FunCoup at PPV >= x', not 'unrelated'. Orthology-species links are all "
        "inferred from another species. Mark your own interpretation as yours. Cite FunCoup 6 "
        "(Buzzao et al. 2025, NAR 53:D658). Research hypotheses only, not diagnosis or treatment."
    ),
)


async def _safe(fn, *args, **kwargs) -> Any:
    # FunCoup calls block for minutes; run them in a thread so other requests are still served,
    # under one deadline for the whole tool call (about 9.5 min) so the client gets an answer.
    try:
        return await asyncio.to_thread(fc.run_with_budget, fn, *args, **kwargs)
    except fc.FunCoupError as e:
        return {"error": str(e)}


@mcp.tool()
async def list_species(name: Optional[str] = None) -> dict:
    """Find a species' NCBI taxid and whether its network is evidence-based or
    orthology-transferred.

    No name: the 23 evidence-based species (instant). With a name (Latin or common, e.g.
    "zebrafish", "Brassica"): matches among all 641 species. Orthology species copy the network
    of the closest evidence species, take UniProt IDs only and have no pathway enrichment.
    """
    return await _safe(fc.species, name)


@mcp.tool()
async def resolve_genes(genes: str, taxid: str) -> dict:
    """Map gene names to FunCoup proteins: resolved (with UniProt ID and how it matched),
    ambiguous (several proteins: ask the user), not_found.

    genes: comma-separated symbols, synonyms, UniProt, Ensembl or NCBI gene IDs. taxid: NCBI
    taxid. The network tools resolve names themselves and stop on ambiguity, so call this
    first when names may be aliases or ambiguous (e.g. human 'MIR' matches MLXIP and MARCHF8).
    """
    return await _safe(fc.resolve, genes, taxid)


@mcp.tool()
async def get_network(
    genes: str,
    taxid: str,
    confidence: float = 0.95,
    depth: int = 1,
    nodes_per_step: int = 15,
    algorithm: Algorithm = "group",
    prioritize_common_neighbors: bool = True,
    maxlink_pvalue: float = 0.05,
    topas_max_connectors: int = 2,
    compare_taxids: Optional[str] = None,
    species_specific_evidence: bool = True,
    align_orthologs_only: bool = False,
    tissue: Optional[str] = None,
    include_enrichment: bool = False,
    max_links: int = 60,
) -> dict:
    """Subnetwork around one or more genes: genes (degree, qlinks = links to query genes) and
    links (direction, link class, PPV, FBS, known/predicted, top evidence types and source
    species), strongest first. Takes 15-100 s; maxlink/topas several minutes.

    Defaults match the funcoup.org search form. Recipes:
      partners of one gene          genes="JUN" (nodes_per_step=30 for more)
      how my genes connect          depth=0 (2+ genes; only links among them)
      expand a related list         confidence=0.9; genes with qlinks >= 2 are shared neighbours
      unrelated genes, each's partners  algorithm="local" (grows fast)
      targets of a TF               nodes_per_step=30, report '->' links from the TF
      candidates for a long disease list  algorithm="maxlink" (needs connected genes)
      module from sparse genes      algorithm="topas", confidence=0.9
      conserved in another species  compare_taxids="6239" (comma-separated)
      genes expressed in a tissue   tissue="liver" (filters genes, not links)
      pathways of the subnetwork    include_enrichment=True (KEGG; tests added genes too)
    confidence is the PPV cutoff (0.5-1; FunCoup 6 stores only links >= 0.85). depth 0-3,
    nodes_per_step 1-50. A 'no_links' result is a real answer, not an error. Ambiguous names
    return an error listing the candidates: ask the user.
    """
    return await _safe(
        fc.network, genes, taxid, confidence, depth, nodes_per_step, algorithm,
        prioritize_common_neighbors, 1.0, maxlink_pvalue, topas_max_connectors, compare_taxids,
        species_specific_evidence, align_orthologs_only, tissue, include_enrichment, max_links,
    )


@mcp.tool()
async def get_link(gene_a: str, gene_b: str, taxid: str, details: bool = False) -> dict:
    """Whether two genes are linked and on what evidence: direction, link class, PPV, FBS,
    known/predicted, the LLR of every evidence type and source species (lowest cutoff, PPV 0.5).

    details=True adds the data behind each evidence type (PubMed IDs, shared GO terms,
    ChIP-seq experiments); it adds about 100 s and is skipped, with 'evidence_details_error',
    if FunCoup is too slow. Every tool stops within about 9.5 minutes. A 'no_link' result is a real answer: say
    'no link in FunCoup', not 'unrelated'.
    """
    return await _safe(fc.link, gene_a, gene_b, taxid, details)


@mcp.tool()
async def pathway_enrichment(genes: str, taxid: str, max_pathways: int = 60) -> dict:
    """KEGG pathways significantly linked to a gene list (FWER < 0.05), by ANUBIX (network
    crosstalk) and/or EASE (gene overlap). Evidence-based species only.

    Each pathway says which method supports it. Lead with pathways significant by both;
    ANUBIX-only means network proximity, not membership, and ANUBIX flags many more pathways
    on hub-rich lists. For a subnetwork's pathways use get_network(include_enrichment=True).
    """
    return await _safe(fc.enrich, genes, taxid, max_pathways)


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))

    run_kwargs: dict[str, Any] = {"transport": transport}
    if transport in {"http", "streamable-http"}:
        run_kwargs.update({"host": host, "port": port})

    mcp.run(**run_kwargs)

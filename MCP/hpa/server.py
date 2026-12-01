from __future__ import annotations
import os
import sys
from typing import Any, Literal, Optional
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fastmcp import FastMCP  # noqa: E402
import hpa_client as hpa  # noqa: E402

Panel = Literal["tissue", "sc", "blood", "brain", "brain_sn", "ms", "celltype_ms"]

mcp = FastMCP(
    "hpa",
    instructions=(
        "Human Protein Atlas (proteinatlas.org, SciLifeLab/KTH): where human genes and proteins "
        "are expressed. GRCh38 (SweFreq uses GRCh37; don't mix coordinates). Gene arguments take a "
        "symbol, UniProt or Ensembl ID; symbols also match synonyms, so read 'resolution_note' and "
        "ask the user when a name is ambiguous. Report RNA, IHC (antibody staining), MS (mass "
        "spectrometry) and plasma as separate sources, each with its unit (tissue/blood/brain RNA "
        "nTPM, single cell nCPM, cancer pTPM, plasma pg/L) and HPA's own category terms (Tissue "
        "enriched / Group enriched / Tissue enhanced; never upgrade 'enhanced' to 'specific'). "
        "Attach IHC reliability to IHC claims and per-location reliability to IF locations. Give "
        "both TCGA and validation cohorts for prognosis. Cite the HPA release and gene page. "
        "Research use only: no diagnosis, individual prognosis or treatment advice."
    ),
)


def _safe(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except hpa.HPAError as e:
        return {"error": str(e)}


@mcp.tool()
def resolve_gene(query: str) -> dict:
    """Match a gene symbol, UniProt accession or Ensembl gene ID to HPA genes.

    status is 'exact', 'synonym' (the query is another gene's alias, e.g. HER2 -> ERBB2),
    'ambiguous' (several genes: ask the user) or 'not_found'. 'other_hits' only contain the
    query string and are not this gene. The other tools resolve names the same way, so call
    this first when a name might be an alias or ambiguous.
    """
    return _safe(hpa.resolve, query)


@mcp.tool()
def gene_summary(gene: str) -> dict:
    """Overview of one gene, grouped by data source: identity, RNA specificity (tissue,
    single cell, blood immune cells, brain, cancer), IHC reliability and antibodies, mass
    spectrometry protein specificity, subcellular location (IF), secretion and plasma
    concentration, and cancers where it is prognostic.

    The '... specific nTPM/nCPM' fields list only elevated tissues and their keys can be
    tissue groups (GFAP 'brain' is its spinal cord value): use expression_panel for real
    levels. 'Protein ... specificity' is mass spectrometry, not IHC. Plasma values are pg/L;
    the immunoassay (IM) value is from literature, not a reference range.
    """
    return _safe(hpa.summary, gene)


@mcp.tool()
def expression_panel(gene: str, panel: Panel = "tissue", top: int = 15) -> dict:
    """Ranked expression values for one gene in one dataset, with tau and HPA's category.

    panel:
      tissue      RNA, consensus of 51 normal tissues (nTPM)
      sc          RNA, 155 single cell types (nCPM); use this for "which cell types"
      blood       RNA, 18 immune cell types in blood (nTPM); total PBMC is reported apart, as a mixture
      brain       RNA, 11 brain regions, HPA brain dataset (nTPM); differs from the 'tissue' brain values
      brain_sn    RNA, 48 single-nuclei brain cell types (nCPM)
      ms          protein, mass spectrometry in 20 tissues (intensity, comparable within a gene only)
      celltype_ms protein, mass spectrometry in 27 cell types (intensity)
    For antibody staining (IHC) use tissue_ihc instead.
    """
    return _safe(hpa.panel, gene, panel, top)


@mcp.tool()
def tissue_ihc(gene: str, tissues: Optional[list[str]] = None) -> dict:
    """Protein level by antibody staining (IHC) in normal tissues: tissues grouped by level
    (high / medium / low / not detected / not annotated), plus the IHC reliability.

    Name tissues (e.g. ["liver", "pancreas"], snake_case as in HPA: heart_muscle,
    lymph_node) to also get staining per cell type in those tissues. Secreted proteins can be
    'not detected' in the tissue that makes them (ALB in liver). Attach reliability_ih to
    every IHC claim; 'Uncertain' is weak evidence.
    """
    return _safe(hpa.ihc, gene, tissues)


@mcp.tool()
def cancer_prognostics(gene: str, cancer: Optional[str] = None) -> dict:
    """Survival association of the gene's RNA level in cancers, TCGA and validation cohorts
    side by side (label, p-value).

    cancer is a substring of the TCGA name (e.g. "liver", "breast"); omit it for all 21
    cancers. HPA calls a gene prognostic at log-rank p < 0.001; 'validated' means both
    cohorts agree. Report both cohorts. This is a group-level research association, not a
    prognosis for a patient, and HPA's RNA 'high' group is not a pathology IHC 'high'.
    """
    return _safe(hpa.prognostic, gene, cancer)


@mcp.tool()
def cancer_ihc(gene: str, cancer: Optional[str] = None) -> dict:
    """Antibody staining (IHC) in tumor tissue, per antibody, with patient counts per
    staining level.

    cancer filters by a substring of HPA's tumor names (e.g. "renal", "breast"). Antibodies
    can disagree (CA9 in renal cancer: one antibody 0/12 patients stained, another 11/12):
    report every antibody returned.
    """
    return _safe(hpa.cancer_ihc, gene, cancer)


@mcp.tool()
def subcellular_location(gene: str) -> dict:
    """Where in the cell the protein is (immunofluorescence in cell lines): main and
    additional locations each with its own reliability, the gene-level IF reliability,
    single-cell variation, cell-cycle dependency and protein expression peak phase, and
    siRNA validation.

    Per-location reliability and peak phase are read from the gene's /subcellular web page.
    Don't attach the gene-level reliability to every location; if the per-location values
    are missing, say they could not be checked.
    """
    return _safe(hpa.subcellular, gene)


@mcp.tool()
def search_genes(filter_query: str, columns: str = "g,eg,gd", limit: int = 50) -> dict:
    """Reverse lookup: genes matching an HPA search filter, with the total count.

    Filter form 'field:value' or 'field:value;category', combined with ' AND ' / ' NOT ',
    case-insensitive. Examples (gene counts at release 26.0):
      tissue_category_rna:Liver;Tissue enriched                    267
      tissue_category_rna:Liver;Tissue enriched,Group enriched     443
      cell_type_category_rna:Hepatocytes;Cell type enriched        131
      immune_cell_category_rna:Neutrophil;Immune cell enriched     235
      brain_category_rna:<region>;Region enriched
      sa_location:Secreted to blood                                785
      normal_expression:Liver;High                                 (IHC level)
      subcell_location:Nucleoli                                    1131
      protein_class:Transcription factors                          1485
      prognostic:Liver Hepatocellular Carcinoma;Unfavorable - validated prognostic
      chromosome:17
    tissue_category_rna takes tissue groups (Heart muscle, Intestine, Lymphoid tissue,
    Brain, ...), not single tissues. prognostic needs the full TCGA name and one of
    Favorable/Unfavorable - potential/validated prognostic; shorter forms give 0 hits. A
    'Secreted to blood' filter misses leakage markers such as troponins.

    columns: comma-separated HPA codes, e.g. g (gene), eg (Ensembl), gd (description),
    up (UniProt), rnats / rnatsm (tissue specificity / specific nTPM), rnascs / rnascsm
    (single cell), secl (secretome), blconcia / blconcms (plasma pg/L), relih, scml, pc.
    A group name (TISSUE_RNA, SC_RNA, BLOOD_RNA, BRAIN_RNA, TISSUE_IHC, ...) expands to all
    its codes; keep columns short for long gene lists. Unknown codes are dropped silently.
    """
    return _safe(hpa.query, filter_query, columns, limit)


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))

    run_kwargs: dict[str, Any] = {"transport": transport}
    if transport in {"http", "streamable-http"}:
        run_kwargs.update({"host": host, "port": port})

    mcp.run(**run_kwargs)

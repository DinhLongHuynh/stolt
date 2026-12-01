from __future__ import annotations
import os
import sys
from typing import Any, Optional
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fastmcp import FastMCP  # noqa: E402
import phobius_client as ph  # noqa: E402

mcp = FastMCP(
    "phobius",
    instructions=(
        "Phobius (Stockholm Bioinformatics Centre) predicts alpha-helical transmembrane segments, their "
        "orientation, and N-terminal signal peptides from a protein sequence. It does not predict "
        "subcellular location, beta-barrel membrane proteins, mitochondrial/chloroplast transit "
        "peptides or GPI anchors. Give results as predictions (number of helices, positions, N-terminus "
        "side, signal peptide cleavage site), add the 'warnings', and cite Käll et al. 2004. Inputs are "
        "sent to an external server: do not submit confidential sequences without the user's consent."
    ),
)


def _safe(fn, *args, **kwargs) -> Any:
    try:
        return fn(*args, **kwargs)
    except ph.PhobiusError as e:
        return {"error": str(e)}


@mcp.tool()
def predict(sequences: str, features: bool = False, plot: bool = False) -> dict:
    """Predict transmembrane helices and signal peptides for up to 100 proteins (50,000 residues,
    10,000 per protein). Input: FASTA, or one bare amino-acid sequence.

    Per protein: transmembrane_count, helices (start, end, from/to side), signal_peptide
    (cleaved_after), n_terminus side, topology string, a plain-language summary and warnings.
    features=True adds the per-region list (n/h/c signal peptide regions, M, i, o/O);
    plot=True adds an SVG of per-residue posterior probabilities (large).
    The sequence is cleaned first (U/O/J -> X, '*' and digits removed; DNA is rejected).
    """
    return _safe(ph.predict, sequences, plot, features)


@mcp.tool()
def predict_uniprot(accessions: list[str], plot: bool = False) -> dict:
    """Predict UniProtKB entries by accession (e.g. ['P07550', 'P00533']) and compare with UniProt's
    own transmembrane and signal peptide annotation, including the evidence behind it
    (experimental, structure, curator inference or sequence analysis = itself a prediction).
    Beta-barrel proteins are flagged: Phobius cannot see them."""
    return _safe(ph.predict_uniprot, accessions, plot)


@mcp.tool()
def predict_constrained(
    sequence: str,
    membrane: Optional[str] = None,
    cytoplasmic: Optional[str] = None,
    non_cytoplasmic: Optional[str] = None,
    signal_peptide: bool = False,
) -> dict:
    """Phobius for one protein with known parts fixed, e.g. a glycosylation site that must be
    non-cytoplasmic or a C-terminus known to be cytoplasmic. Positions and ranges separated by
    spaces ('1 33-40'), 'C' = C-terminus. signal_peptide=True forces an N-terminal signal peptide.
    Compare with the unconstrained prediction: a flipped topology means the original was uncertain."""
    return _safe(ph.predict_constrained, sequence, membrane, cytoplasmic, non_cytoplasmic, signal_peptide)


@mcp.tool()
def predict_homology(sequence: str, aligned: bool = False) -> dict:
    """PolyPhobius: homology-supported prediction for one protein, usually more accurate than a
    single-sequence prediction. aligned=False: give one sequence and the server finds homologues in
    Swiss-Prot by BLAST. aligned=True: give an aligned FASTA (gaps '-') whose first sequence is the
    query. Use it when the normal prediction looks uncertain or matters."""
    return _safe(ph.predict_homology, sequence, aligned)


if __name__ == "__main__":
    transport = os.getenv("MCP_TRANSPORT", "streamable-http")
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8000))

    run_kwargs: dict[str, Any] = {"transport": transport}
    if transport in {"http", "streamable-http"}:
        run_kwargs.update({"host": host, "port": port})

    mcp.run(**run_kwargs)

"""Small client for Phobius (https://phobius.sbc.su.se), the transmembrane topology and signal
peptide predictor (Käll, Krogh & Sonnhammer 2004; Stockholm Bioinformatics Centre).

Standard library only. Used by server.py; also runs as a CLI:

    python3 phobius_client.py predict ">my_protein\nMKTLLLLAVLLLGAVAAQPAMA..."
    python3 phobius_client.py predict --file proteins.fasta
    python3 phobius_client.py uniprot P07550 P00533 P0A910
    python3 phobius_client.py constrained --file one.fasta --cytoplasmic 1 --membrane 100-115
    python3 phobius_client.py homology --file one.fasta

The JSON API (POST /api/predict) serves normal predictions. Constrained prediction and
PolyPhobius (homology-supported) exist only as web forms (POST /predict), whose short output
this client parses. Every result carries the method, the citation and the server used.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
import uuid
from typing import Any, Dict, List, Optional, Tuple

BASE = "https://phobius.sbc.su.se"
UNIPROT = "https://rest.uniprot.org/uniprotkb"
USER_AGENT = "phobius-agent-toolkit/0.1"
HOSTS = ("phobius.sbc.su.se", "rest.uniprot.org")

MAX_SEQUENCES = 100
MAX_RESIDUES = 50_000
MAX_LENGTH = 10_000
SHORT_SEQUENCE = 40

CITATION = ("Käll L, Krogh A, Sonnhammer ELL (2004). A combined transmembrane topology and signal "
            "peptide prediction method. J Mol Biol 338:1027-1036. doi:10.1016/j.jmb.2004.03.016")
CITATION_POLY = ("Käll L, Krogh A, Sonnhammer ELL (2005). An HMM posterior decoder for sequence feature "
                 "prediction that includes homology information. Bioinformatics 21(Suppl 1):i251-i257. "
                 "doi:10.1093/bioinformatics/bti1014")

# Labels in the JSON 'features' list.
LABELS = {
    "n": "signal peptide n-region", "h": "signal peptide h-region", "c": "signal peptide c-region",
    "C": "first residue after cleavage", "M": "transmembrane helix", "i": "cytoplasmic",
    "o": "non-cytoplasmic (loop)", "O": "non-cytoplasmic (long domain)",
}

# UniProt evidence codes -> plain words, to judge how firm an annotation is.
EVIDENCE = {
    "ECO:0000269": "experimental", "ECO:0007744": "structure", "ECO:0007829": "structure",
    "ECO:0000305": "curator inference", "ECO:0000250": "by similarity",
    "ECO:0000255": "sequence analysis (prediction)", "ECO:0000256": "automatic (prediction)",
}


class PhobiusError(Exception):
    pass


# --------------------------------------------------------------------------- HTTP

def _request(req: urllib.request.Request, timeout: float) -> str:
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        detail = ""
        try:
            body = e.read().decode("utf-8")
            try:
                detail = json.loads(body).get("detail", body)
            except json.JSONDecodeError:
                detail = body[:300]
        except Exception:
            pass
        if isinstance(detail, list):  # FastAPI validation errors
            detail = "; ".join(d.get("msg", str(d)) for d in detail)
        raise PhobiusError(f"HTTP {e.code} from {req.full_url}: {detail}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        host = urllib.parse.urlparse(req.full_url).hostname
        hint = ""
        if "403" in str(e) or "proxy" in str(e).lower() or "Tunnel" in str(e):
            hint = (f" The network blocked {host}. If running in a sandbox (e.g. claude.ai), allow "
                    f"{', '.join(HOSTS)}.")
        raise PhobiusError(f"Could not reach {req.full_url}: {e}.{hint}") from e


def _post_json(path: str, payload: Dict[str, Any], timeout: float = 300) -> Any:
    req = urllib.request.Request(BASE + path, data=json.dumps(payload).encode(),
                                 headers={"Content-Type": "application/json", "User-Agent": USER_AGENT})
    return json.loads(_request(req, timeout))


def _post_form(fields: Dict[str, str], timeout: float = 600) -> str:
    boundary = "----stolt" + uuid.uuid4().hex
    body = "".join(f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'
                   for k, v in fields.items()) + f"--{boundary}--\r\n"
    req = urllib.request.Request(BASE + "/predict", data=body.encode(),
                                 headers={"Content-Type": f"multipart/form-data; boundary={boundary}",
                                          "User-Agent": USER_AGENT})
    return _request(req, timeout)


def _get_json(url: str) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    return json.loads(_request(req, 60))


# --------------------------------------------------------------------------- input

_NUCLEOTIDES = set("ACGTUN")


def parse_fasta(text: str, keep_gaps: bool = False) -> Tuple[List[Tuple[str, str]], List[str]]:
    """FASTA (or one bare sequence) -> [(id, cleaned sequence)], notes.

    The server crashes on U, O and J, counts '-' as a residue and silently accepts DNA, so the
    sequences are cleaned and checked here first."""
    text = text.strip()
    if not text:
        raise PhobiusError("No sequence given.")
    if not text.startswith(">"):
        text = ">seq1\n" + text
    records: List[Tuple[str, str]] = []
    notes: List[str] = []
    seen: Dict[str, int] = {}
    for block in text.split(">")[1:]:
        header, _, body = block.partition("\n")
        name = (header.strip().split() or ["seq"])[0]
        if name in seen:  # results are matched by id, so make ids unique
            seen[name] += 1
            new = f"{name}_{seen[name]}"
            notes.append(f"Duplicate id '{name}' renamed to '{new}'.")
            name = new
        else:
            seen[name] = 1
        raw = re.sub(r"\s", "", body).upper()
        allowed = "A-Z-" if keep_gaps else "A-Z"
        seq = re.sub(rf"[^{allowed}]", "", raw)
        dropped = len(raw) - len(seq)
        if dropped:
            notes.append(f"{name}: removed {dropped} non-letter characters (digits, '*', gaps, ...).")
        odd = sorted(set(re.findall(r"[UOJ]", seq)))
        if odd:  # selenocysteine U and pyrrolysine O make the server fail
            seq = re.sub(r"[UOJ]", "X", seq)
            notes.append(f"{name}: replaced {', '.join(odd)} with X (unknown); the server rejects them.")
        letters = seq.replace("-", "")
        if not letters:
            raise PhobiusError(f"Sequence '{name}' is empty after cleaning.")
        if len(letters) >= 20 and sum(c in _NUCLEOTIDES for c in letters) / len(letters) > 0.9:
            raise PhobiusError(f"Sequence '{name}' looks like DNA/RNA. Phobius needs a protein sequence: "
                               "translate it first.")
        if len(letters) > MAX_LENGTH:
            raise PhobiusError(f"Sequence '{name}' has {len(letters):,} residues; the server limit is "
                               f"{MAX_LENGTH:,}. Use the standalone package ({BASE}/download).")
        records.append((name, seq))
    if len(records) > MAX_SEQUENCES:
        raise PhobiusError(f"{len(records)} sequences; the server takes at most {MAX_SEQUENCES} per request. "
                           f"Split the input, or use the standalone package for proteomes ({BASE}/download).")
    total = sum(len(s) for _, s in records)
    if total > MAX_RESIDUES:
        raise PhobiusError(f"{total:,} residues in total; the server takes at most {MAX_RESIDUES:,} per "
                           "request. Split the input.")
    return records, notes


def _fasta(records: List[Tuple[str, str]]) -> str:
    return "".join(f">{n}\n{s}\n" for n, s in records)


# --------------------------------------------------------------------------- interpretation

_TOPO = re.compile(r"^(?:n(\d+)-(\d+)c(\d+)/(\d+))?([io])((?:\d+-\d+[io])*)$")


def parse_topology(topology: str) -> Dict[str, Any]:
    """'n8-19c24/25o646-667i' -> signal peptide, helices with orientation, N-terminal side."""
    m = _TOPO.match(topology.strip())
    if not m:
        raise PhobiusError(f"Unexpected topology string '{topology}'.")
    n1, n2, cut, _, first, rest = m.groups()
    sp = {"cleaved_after": int(cut), "h_region": [int(n1), int(n2)]} if cut else None
    helices, side = [], first
    for start, end, nxt in re.findall(r"(\d+)-(\d+)([io])", rest):
        helices.append({"start": int(start), "end": int(end), "length": int(end) - int(start) + 1,
                        "from": "cytoplasmic" if side == "i" else "non-cytoplasmic",
                        "to": "cytoplasmic" if nxt == "i" else "non-cytoplasmic"})
        side = nxt
    return {"signal_peptide": sp, "helices": helices,
            "n_terminus": None if not helices and not sp else ("cytoplasmic" if first == "i" else "non-cytoplasmic")}


def _interpret(pid: str, length: int, topology: str, features: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    t = parse_topology(topology)
    sp, helices = t["signal_peptide"], t["helices"]
    n = len(helices)
    warnings: List[str] = []
    if not n and not sp:
        summary = ("No transmembrane helix and no signal peptide predicted. This is NOT a location "
                   "prediction: the protein may be cytosolic, nuclear, mitochondrial, a beta-barrel "
                   "membrane protein, etc.")
        side = None  # the short string says 'i' but the feature table says non-cytoplasmic: ignore both
    elif sp and not n:
        summary = (f"Signal peptide (cleaved after residue {sp['cleaved_after']}), no transmembrane helix: "
                   "enters the secretory pathway. Phobius cannot tell whether it is secreted, kept in "
                   "ER/Golgi/lysosome/periplasm, GPI-anchored, or (in bacteria, mitochondria, chloroplasts) "
                   "a beta-barrel outer-membrane protein.")
        side = None
    else:
        kind = "single-pass" if n == 1 else f"{n}-pass"
        side = t["n_terminus"]
        summary = f"{kind.capitalize()} membrane protein"
        if sp:
            summary += (f" with a cleaved signal peptide (after residue {sp['cleaved_after']}); the mature "
                        "N-terminus is non-cytoplasmic" + (" (type I)" if n == 1 else "") + ".")
        else:
            summary += f", no signal peptide; N-terminus {side}."
            if n == 1 and side == "cytoplasmic":
                summary += " Consistent with a type II / signal-anchor protein."
            if n == 1 and helices[0]["end"] > length - 35:
                summary += " The helix is at the C-terminus: possibly tail-anchored."
                warnings.append("Orientation of a single C-terminal helix is often wrong (e.g. SEC61B is "
                                "predicted N-out but is N-in). Treat the orientation as uncertain.")
        if not sp and helices[0]["start"] <= 25:
            warnings.append("The first helix is near the N-terminus without a predicted signal peptide: it "
                            "could be a signal anchor or a signal peptide. Check with a homology-supported "
                            "or constrained prediction if it matters.")
    if length < SHORT_SEQUENCE:
        warnings.append(f"Only {length} residues: predictions on short fragments are unreliable.")
    out: Dict[str, Any] = {
        "id": pid, "length": length, "transmembrane_count": n,
        "signal_peptide": sp, "n_terminus": side, "helices": helices, "topology": topology,
        "summary": summary, "warnings": warnings,
    }
    if features is not None:
        out["features"] = [{**f, "meaning": LABELS.get(f.get("label"), f.get("label"))} for f in features]
    return out


def _provenance(method: str) -> Dict[str, Any]:
    return {"method": method, "server": BASE,
            "citation": CITATION_POLY if "PolyPhobius" in method else CITATION}


# --------------------------------------------------------------------------- predictions

def predict(sequences: str, plot: bool = False, features: bool = False) -> Dict[str, Any]:
    """Normal Phobius prediction for up to 100 proteins (FASTA, or one bare sequence)."""
    records, notes = parse_fasta(sequences)
    data = _post_json("/api/predict", {"sequence": _fasta(records), "plot": plot})
    results = []
    for p in data.get("predictions", []):
        r = _interpret(p["id"], p["length"], p["topology"], p.get("features") if features else None)
        if plot and p.get("svg"):
            r["svg"] = p["svg"]
        results.append(r)
    return {"predictions": results, "notes": notes, **_provenance("Phobius (normal prediction)")}


def _short_lines(page: str) -> Tuple[List[Tuple[str, int, bool, str]], str]:
    """Parse the short-format table and the explanatory text from a result page."""
    body = page[page.find("</nav>"):page.find("<footer")] if "</nav>" in page else page
    text = re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", body))).strip()
    rows = []
    for pre in re.findall(r"(?s)<pre[^>]*>(.*?)</pre>", page):
        for line in html.unescape(re.sub(r"<[^>]+>", "", pre)).splitlines():
            m = re.match(r"^(\S+)\s+(\d+)\s+([Y0])\s+(\S+)\s*$", line.strip())
            if m:
                rows.append((m.group(1), int(m.group(2)), m.group(3) == "Y", m.group(4)))
    return rows, text


def _ranges(value: Optional[str], name: str) -> str:
    if not value:
        return ""
    v = value.replace(",", " ").strip()
    if not re.fullmatch(r"(?:(?:\d+(?:-\d+)?|C)\s*)+", v, re.I):
        raise PhobiusError(f"{name}: use positions and ranges separated by spaces, e.g. '1 33-40 C'.")
    return v


def predict_constrained(
    sequence: str,
    membrane: Optional[str] = None,
    cytoplasmic: Optional[str] = None,
    non_cytoplasmic: Optional[str] = None,
    signal_peptide: bool = False,
) -> Dict[str, Any]:
    """Phobius with known parts fixed (positions/ranges, 'C' = C-terminus). One protein."""
    records, notes = parse_fasta(sequence)
    if len(records) > 1:
        notes.append("Only the first sequence is used for a constrained prediction.")
    name, seq = records[0]
    fields = {"protseq": _fasta([records[0]]), "format": "short", "constrained": "Y",
              "M": _ranges(membrane, "membrane"), "i": _ranges(cytoplasmic, "cytoplasmic"),
              "o": _ranges(non_cytoplasmic, "non_cytoplasmic")}
    if signal_peptide:
        fields["S"] = "Y"
    if not any(fields[k] for k in ("M", "i", "o")) and not signal_peptide:
        raise PhobiusError("Give at least one constraint (membrane, cytoplasmic, non_cytoplasmic or signal_peptide).")
    rows, text = _short_lines(_post_form(fields))
    if not rows:
        raise PhobiusError(f"No prediction in the server's reply: {text[:300]}")
    applied = re.search(r"Applied constraints (.*?) Only the first", text)
    _, tm, _, topo = rows[0]
    out = _interpret(name, len(seq), topo)
    out["constraints_applied"] = applied.group(1).strip() if applied else None
    notes.append("Compare with the unconstrained prediction: if the constraint flips the topology, the "
                 "unconstrained prediction was uncertain.")
    return {"prediction": out, "notes": notes, **_provenance("Phobius (constrained prediction)")}


def predict_homology(sequence: str, aligned: bool = False) -> Dict[str, Any]:
    """PolyPhobius: homology-supported prediction for one protein. With aligned=False the server
    finds homologues in Swiss-Prot by BLAST; with aligned=True give an aligned FASTA whose first
    sequence is the query."""
    records, notes = parse_fasta(sequence, keep_gaps=aligned)
    if not aligned and len(records) > 1:
        notes.append("Only the first sequence is used; give aligned=True to pass an alignment.")
        records = records[:1]
    if aligned and len(records) < 2:
        raise PhobiusError("An alignment needs at least two sequences.")
    fields = {"protseq": _fasta(records), "format": "short", "poly": "Y",
              "informat": "align" if aligned else "blast"}
    rows, text = _short_lines(_post_form(fields))
    if not rows:
        raise PhobiusError(f"No prediction in the server's reply: {text[:300]}")
    name, tm, _, topo = rows[0]
    query_len = len(records[0][1].replace("-", ""))
    out = _interpret(name, query_len, topo)
    m = re.search(r"Aligned against (\d+) homologues", text)
    out["homologues"] = int(m.group(1)) if m else None
    if not aligned:
        notes.append("Homologues come from Swiss-Prot (BLAST). The original server searched UniProt/TrEMBL, "
                     "so results can differ from older PolyPhobius runs; an own alignment is reproducible.")
    if out["homologues"] == 0:
        notes.append("No homologues found: this equals a normal prediction.")
    return {"prediction": out, "notes": notes, **_provenance("PolyPhobius (homology-supported)")}


# --------------------------------------------------------------------------- UniProt

# Official UniProtKB accession format (https://www.uniprot.org/help/accession_numbers).
_ACCESSION = re.compile(r"[OPQ][0-9][A-Z0-9]{3}[0-9]|[A-NR-Z][0-9](?:[A-Z][A-Z0-9]{2}[0-9]){1,2}")

def _uniprot(accessions: List[str]) -> Dict[str, Dict[str, Any]]:
    query = " OR ".join(f"accession:{a}" for a in accessions)
    url = (f"{UNIPROT}/search?" + urllib.parse.urlencode({
        "query": query, "size": 500,
        "fields": "accession,id,protein_name,organism_name,sequence,ft_signal,ft_transmem"}))
    data = _get_json(url)
    out = {}
    for e in data.get("results", []):
        feats = e.get("features") or []
        helical = [f for f in feats if f["type"] == "Transmembrane" and "Beta" not in (f.get("description") or "")]
        beta = [f for f in feats if f["type"] == "Transmembrane" and "Beta" in (f.get("description") or "")]
        signal = [f for f in feats if f["type"] == "Signal"]
        codes = sorted({ev["evidenceCode"] for f in helical + signal for ev in f.get("evidences") or []})
        name = (((e.get("proteinDescription") or {}).get("recommendedName") or {}).get("fullName") or {}).get("value")
        out[e["primaryAccession"]] = {
            "entry": e.get("uniProtkbId"), "protein": name,
            "organism": (e.get("organism") or {}).get("scientificName"),
            "sequence": e["sequence"]["value"],
            "transmembrane_helices": len(helical), "beta_strands": len(beta),
            "signal_peptide_end": signal[0]["location"]["end"]["value"] if signal else None,
            "evidence": sorted({EVIDENCE.get(c, c) for c in codes}) or (["none given"] if helical or signal else []),
        }
    return out


def predict_uniprot(accessions: List[str], plot: bool = False) -> Dict[str, Any]:
    """Fetch UniProt entries, predict them, and compare with UniProt's own annotation."""
    accs = list(dict.fromkeys(a.strip().upper() for a in accessions if a.strip()))
    if not accs:
        raise PhobiusError("Give at least one UniProt accession.")
    if len(accs) > MAX_SEQUENCES:
        raise PhobiusError(f"At most {MAX_SEQUENCES} accessions per request.")
    valid = [a for a in accs if _ACCESSION.fullmatch(a)]
    invalid = [a for a in accs if a not in valid]
    entries = _uniprot(valid) if valid else {}  # one bad accession makes UniProt reject the whole query
    missing = [a for a in valid if a not in entries]
    if invalid:
        missing += [f"{a} (not a UniProt accession)" for a in invalid]
    found = [a for a in accs if a in entries]
    if not found:
        raise PhobiusError(f"None of {accs} found in UniProtKB.")
    res = predict(_fasta([(a, entries[a]["sequence"]) for a in found]), plot=plot)
    for r in res["predictions"]:
        u = entries[r["id"]]
        u.pop("sequence", None)
        sp_end = (r["signal_peptide"] or {}).get("cleaved_after")
        r["uniprot"] = {k: v for k, v in u.items()}
        r["agreement"] = {
            "transmembrane_count": r["transmembrane_count"] == u["transmembrane_helices"],
            "signal_peptide": (sp_end is not None) == (u["signal_peptide_end"] is not None),
            "cleavage_site": None if sp_end is None or u["signal_peptide_end"] is None else sp_end == u["signal_peptide_end"],
        }
        if u["beta_strands"]:
            r["warnings"].append(f"UniProt annotates {u['beta_strands']} beta strands: a beta-barrel membrane "
                                 "protein. Phobius only predicts alpha-helices and cannot see these.")
        if not all(v in (True, None) for v in r["agreement"].values()):
            r["warnings"].append("Disagrees with UniProt. UniProt's evidence for its annotation: "
                                 f"{u['evidence'] or 'none'}. A UniProt 'sequence analysis' annotation is itself "
                                 "a prediction; 'experimental' or 'structure' is stronger evidence.")
    if missing:
        res["notes"].append(f"Not found in UniProtKB: {missing}")
    res["notes"].append("UniProt sequences are the canonical isoform.")
    return res


# --------------------------------------------------------------------------- CLI

def _read_input(a: argparse.Namespace) -> str:
    if getattr(a, "file", None):
        with open(a.file, encoding="utf-8") as f:
            return f.read()
    if getattr(a, "sequence", None):
        return a.sequence.replace("\\n", "\n")
    raise PhobiusError("Give a sequence or --file.")


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Phobius transmembrane topology and signal peptide prediction.")
    sub = p.add_subparsers(dest="cmd", required=True)

    pr = sub.add_parser("predict", help="normal prediction (up to 100 proteins)")
    pr.add_argument("sequence", nargs="?", help="FASTA text (use \\n for newlines) or a bare sequence")
    pr.add_argument("--file")
    pr.add_argument("--features", action="store_true", help="include the per-region feature list")

    up = sub.add_parser("uniprot", help="predict UniProt entries and compare with their annotation")
    up.add_argument("accessions", nargs="+")

    c = sub.add_parser("constrained", help="prediction with fixed regions (one protein)")
    c.add_argument("sequence", nargs="?")
    c.add_argument("--file")
    c.add_argument("--membrane")
    c.add_argument("--cytoplasmic")
    c.add_argument("--non-cytoplasmic")
    c.add_argument("--signal-peptide", action="store_true")

    h = sub.add_parser("homology", help="PolyPhobius (one protein, or an aligned FASTA)")
    h.add_argument("sequence", nargs="?")
    h.add_argument("--file")
    h.add_argument("--aligned", action="store_true")

    a = p.parse_args(argv)
    try:
        if a.cmd == "predict":
            out: Any = predict(_read_input(a), features=a.features)
        elif a.cmd == "uniprot":
            out = predict_uniprot(a.accessions)
        elif a.cmd == "constrained":
            out = predict_constrained(_read_input(a), a.membrane, a.cytoplasmic, a.non_cytoplasmic, a.signal_peptide)
        else:
            out = predict_homology(_read_input(a), a.aligned)
    except PhobiusError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

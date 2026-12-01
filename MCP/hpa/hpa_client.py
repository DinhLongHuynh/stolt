"""Small client for the public Human Protein Atlas API (https://www.proteinatlas.org).

Standard library only. Used by server.py; also runs as a CLI that prints JSON:

    python3 hpa_client.py resolve HER2
    python3 hpa_client.py summary INS
    python3 hpa_client.py panel GFAP brain --top 5
    python3 hpa_client.py ihc CRP liver
    python3 hpa_client.py prognostic MKI67 liver
    python3 hpa_client.py cancer-ihc CA9 renal
    python3 hpa_client.py subcellular TP53
    python3 hpa_client.py query "tissue_category_rna:Heart muscle;Tissue enriched AND sa_location:Secreted to blood" --columns g,eg,rnatsm
    python3 hpa_client.py release

Gene arguments take a symbol, a UniProt accession or an Ensembl gene ID. Every result
carries the HPA release, genome build, licence and gene page, so whoever reads it can
cite where a number came from. The domain rules here mirror skills/hpa/SKILL.md.
"""

from __future__ import annotations

import argparse
import html
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hpa_columns import GROUPS as COLUMN_GROUPS  # noqa: E402

BASE = "https://www.proteinatlas.org"
SEARCH = BASE + "/api/search_download.php"
USER_AGENT = "stolt-hpa-mcp/0.1 (python-urllib)"
BUILD = "GRCh38"
LICENSE = "CC BY-SA 4.0"
TIMEOUT_S = 90
RETRIES = 2

ENSG_RE = re.compile(r"ENSG\d{11}")
UNIPROT_RE = re.compile(r"[OPQ]\d[A-Z0-9]{3}\d|[A-NR-Z]\d[A-Z][A-Z0-9]{2}\d(?:[A-Z][A-Z0-9]{2}\d)?")

# panel group -> (column group, tau code, summary codes, unit, description)
PANELS: Dict[str, Tuple[str, str, str, str, str]] = {
    "tissue": ("TISSUE_RNA", "t_RNA__tau", "rnats,rnatd,rnatss,rnatsm", "nTPM",
               "RNA, consensus of 51 normal tissues"),
    "sc": ("SC_RNA", "sc_RNA__tau", "rnascs,rnascd,rnascss,rnascsm", "nCPM",
           "RNA, single cell types (155)"),
    "blood": ("BLOOD_RNA", "blood_RNA__tau", "rnabcs,rnabcd,rnabcss,rnabcsm,rnabls,rnablsm", "nTPM",
              "RNA, 18 immune cell types in blood (+ total PBMC, a mixture)"),
    "brain": ("BRAIN_RNA", "brain_RNA__tau", "rnabrs,rnabrd,rnabrss,rnabrsm", "nTPM",
              "RNA, HPA brain dataset, 11 regions (not the consensus brain tissues)"),
    "brain_sn": ("BRAIN_SN_RNA", "Brain_sn_RNA__tau", "rnasnbs,rnasnbd,rnasnbss,rnasnbsm", "nCPM",
                 "RNA, single-nuclei brain cell types (48)"),
    "ms": ("TISSUE_MS", "t_ms__tau", "prts,prtd,prtss,prtsm", "MS intensity",
           "Protein, mass spectrometry in 20 tissues (NOT antibody staining)"),
    "celltype_ms": ("CELLTYPE_MS", "ct_dvp__tau", "prcts,prctd,prctss,prctsm", "MS intensity",
                    "Protein, mass spectrometry in 27 cell types (NOT antibody staining)"),
}

IHC_TISSUES = [c[len("t_APE_"):] for c in COLUMN_GROUPS["TISSUE_IHC"]]
IHC_LEVELS = ["high", "medium", "low", "not detected"]
RELIABILITY = ("enhanced", "supported", "approved", "uncertain")


class HPAError(Exception):
    pass


# --------------------------------------------------------------------------- HTTP

def _get(url: str, params: Optional[Dict[str, str]] = None) -> Tuple[bytes, Dict[str, str]]:
    """GET with retries on 5xx and network errors. Raises HPAError on failure."""
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    short = urllib.parse.unquote(url)[:200]
    for attempt in range(RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                return r.read(), {k.lower(): v for k, v in r.headers.items()}
        except urllib.error.HTTPError as e:
            if e.code == 404:
                raise HPAError(f"HPA has no page for this request (HTTP 404): {short}") from e
            if e.code == 400:
                raise HPAError(
                    f"HPA rejected the request (HTTP 400): {short}. search_download needs "
                    "search, format, columns and compress; check the column codes."
                ) from e
            if e.code < 500 or attempt == RETRIES:
                raise HPAError(f"HPA call failed (HTTP {e.code}): {short}. Don't answer from memory.") from e
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == RETRIES:
                raise HPAError(
                    f"Could not reach HPA ({getattr(e, 'reason', e)}): {short}. "
                    "Don't answer from memory."
                ) from e
        time.sleep(2 ** (attempt + 1))
    raise HPAError("unreachable")


def _search(query: str, columns: str) -> Tuple[List[Dict[str, Any]], int]:
    """search_download.php: rows and the x-total-results count."""
    body, headers = _get(SEARCH, {"search": query, "format": "json",
                                  "columns": columns, "compress": "no"})
    rows = json.loads(body) if body.strip() else []
    total = headers.get("x-total-results")
    return rows, int(total) if total is not None else len(rows)


@lru_cache(maxsize=256)
def _gene_json(ensg: str) -> Dict[str, Any]:
    body, _ = _get(f"{BASE}/{ensg}.json")
    return json.loads(body)


@lru_cache(maxsize=1)
def current_release() -> str:
    try:
        body, _ = _get(f"{BASE}/about/releases")
        m = re.search(r"version (\d+\.\d+)", body.decode("utf-8", "replace"))
        if m:
            return m.group(1)
    except HPAError:
        pass
    return "unknown (see https://www.proteinatlas.org/about/releases)"


def source(symbol: Optional[str] = None, ensg: Optional[str] = None) -> Dict[str, str]:
    out = {
        "source": "Human Protein Atlas",
        "release": current_release(),
        "build": BUILD,
        "license": LICENSE,
    }
    if symbol and ensg:
        out["gene_page"] = f"{BASE}/{ensg}-{symbol}"
    return out


def _num(v: Any) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# --------------------------------------------------------------------------- genes

def resolve(query: str) -> Dict[str, Any]:
    """Match a symbol, UniProt accession or Ensembl ID to HPA genes."""
    q = query.strip()
    Q = q.upper()
    if not q:
        raise HPAError("Empty gene query.")
    by_id = ENSG_RE.fullmatch(Q) or UNIPROT_RE.fullmatch(Q)
    rows, _ = _search(Q if by_id else f"gene_name:{q}", "g,gs,eg,up,gd")

    def brief(r: Dict[str, Any]) -> Dict[str, Any]:
        return {"symbol": r.get("Gene"), "ensembl": r.get("Ensembl"), "uniprot": r.get("Uniprot"),
                "description": r.get("Gene description"), "synonyms": r.get("Gene synonym")}

    exact = [r for r in rows if (r.get("Gene") or "").upper() == Q or r.get("Ensembl") == Q
             or Q in [u.upper() for u in r.get("Uniprot") or []]]
    syn = [r for r in rows if r not in exact
           and Q in [s.upper() for s in r.get("Gene synonym") or []]]
    others = [r.get("Gene") for r in rows if r not in exact and r not in syn]

    if len(exact) == 1:
        status = "exact"
    elif exact:
        status = "ambiguous"
    elif len(syn) == 1:
        status = "synonym"
    elif syn:
        status = "ambiguous"
    else:
        status = "not_found"
    out: Dict[str, Any] = {
        "query": q,
        "status": status,
        "exact": [brief(r) for r in exact],
        "synonym": [brief(r) for r in syn],
        "other_hits": others,
        **source(),
    }
    if status == "synonym":
        out["note"] = (f"'{q}' is a synonym of {syn[0]['Gene']}, not its official symbol. "
                       "Say so in the answer.")
    elif status == "ambiguous":
        out["note"] = "Several genes match; ask the user which one they mean."
    elif status == "not_found":
        out["note"] = "No gene matched. Check the spelling, or try a UniProt accession or Ensembl ID."
    if others:
        out["other_hits_note"] = "other_hits merely contain the query string; they are not this gene."
    return out


def _gene(gene: str) -> Tuple[str, str, Optional[str]]:
    """Resolve to (ensg, symbol, note). Raises on no match or ambiguity."""
    r = resolve(gene)
    if r["status"] == "exact":
        g = r["exact"][0]
        return g["ensembl"], g["symbol"], None
    if r["status"] == "synonym":
        g = r["synonym"][0]
        return g["ensembl"], g["symbol"], r["note"]
    if r["status"] == "ambiguous":
        cands = [f"{g['symbol']} ({g['ensembl']})" for g in r["exact"] + r["synonym"]]
        raise HPAError(f"'{gene}' matches several genes: {', '.join(cands)}. "
                       "Ask the user which one, then pass its Ensembl ID.")
    raise HPAError(f"No HPA gene matches '{gene}'. Check the spelling, or use a UniProt or Ensembl ID.")


def _gene_header(ensg: str, symbol: str, note: Optional[str]) -> Dict[str, Any]:
    out: Dict[str, Any] = {"gene": symbol, "ensembl": ensg}
    if note:
        out["resolution_note"] = note
    return out


# --------------------------------------------------------------------------- summary

SUMMARY_SECTIONS: List[Tuple[str, List[str]]] = [
    ("identity", ["Gene", "Gene description", "Gene synonym", "Uniprot", "Chromosome",
                  "Position", "Protein class", "Evidence"]),
    ("rna_tissue", ["RNA tissue specificity", "RNA tissue distribution",
                    "RNA tissue specificity score", "RNA tissue specific nTPM"]),
    ("rna_single_cell", ["RNA single cell type specificity", "RNA single cell type distribution",
                         "RNA single cell type specificity score", "RNA single cell type specific nCPM"]),
    ("rna_blood_immune_cells", ["RNA blood cell specificity", "RNA blood cell specific nTPM",
                                "RNA blood lineage specificity", "RNA blood lineage specific nTPM"]),
    ("rna_brain", ["RNA brain regional specificity", "RNA brain regional specific nTPM",
                   "RNA single nuclei brain specificity", "RNA single nuclei brain specific nCPM"]),
    ("rna_cancer_tcga", ["RNA cancer specificity", "RNA cancer specific pTPM"]),
    ("rna_tissue_cell_type_enrichment_bulk_deconvolution", ["RNA tissue cell type enrichment"]),
    ("protein_ihc", ["Reliability (IH)", "Antibody"]),
    ("protein_mass_spec_not_ihc", ["Protein tissue specificity", "Protein tissue specific Intensity",
                                   "Protein cell type specificity", "Protein cell type specific Intensity"]),
    ("subcellular_if", ["Subcellular main location", "Subcellular additional location",
                        "Reliability (IF)", "CCD Protein", "CCD Transcript"]),
    ("secretion_and_blood", ["Secretome location", "Secretome function",
                             "Blood concentration - Conc. blood IM [pg/L]",
                             "Blood concentration - Conc. blood MS [pg/L]"]),
]

SUMMARY_NOTES = [
    "'... specific nTPM/nCPM' fields list only elevated tissues/cells, and their keys can be "
    "tissue GROUPS (GFAP 'brain' = its spinal cord value). Use expression_panel for real levels.",
    "Protein tissue/cell type specificity is mass spectrometry, not IHC. Report RNA, IHC, MS "
    "and plasma as separate sources.",
    "Reliability (IF) is gene-level; per-location reliability comes from subcellular_location.",
    "RNA tissue cell type enrichment is bulk deconvolution and can contradict single cell data.",
    "Blood concentration IM is a literature immunoassay value, not a reference range. "
    "Units: pg/L (1e9 pg/L = 1 mg/L).",
]


def _prognostic_rows(d: Dict[str, Any], cancer_text: Optional[str],
                     only_prognostic: bool) -> Tuple[List[Dict[str, Any]], List[str]]:
    by: Dict[str, Dict[str, Any]] = {}
    for k, v in d.items():
        m = re.match(r"Cancer prognostics - (.+) \((TCGA|validation)\)$", k)
        if m:
            by.setdefault(m.group(1), {})[m.group(2)] = v
    rows = []
    for cancer, cohorts in sorted(by.items()):
        if cancer_text and cancer_text.lower() not in cancer.lower():
            continue
        if only_prognostic and not any(v and v.get("is_prognostic") for v in cohorts.values()):
            continue
        row: Dict[str, Any] = {"cancer": cancer}
        for c in ("TCGA", "validation"):
            if c not in cohorts:
                row[c] = "no cohort"
            elif cohorts[c] is None:
                row[c] = "no data"
            else:
                v = cohorts[c]
                kind = (v.get("prognostic type") or "").strip()
                label = v.get("prognostic")
                row[c] = {
                    "label": f"{kind.capitalize()} - {label}" if kind else label,
                    "is_prognostic": v.get("is_prognostic"),
                    "p_value": _num(v.get("p_val")),
                }
        rows.append(row)
    return rows, sorted(by)


def summary(gene: str) -> Dict[str, Any]:
    ensg, symbol, note = _gene(gene)
    d = _gene_json(ensg)
    sections: Dict[str, Dict[str, Any]] = {}
    for name, keys in SUMMARY_SECTIONS:
        sec = {k: d.get(k) for k in keys}
        if name == "secretion_and_blood" and sec["Secretome location"] is None:
            sec["Secretome location"] = "none (not predicted secreted; this is most genes, not missing data)"
        sections[name] = sec
    prog, _ = _prognostic_rows(d, None, only_prognostic=True)
    return {
        **_gene_header(ensg, symbol, note),
        **sections,
        "cancer_prognostics_significant": prog or "none",
        "notes": SUMMARY_NOTES,
        **source(symbol, ensg),
    }


# --------------------------------------------------------------------------- panels

_VALUE_KEY = re.compile(r"^.+? - (.+) \[([^\]]+)\]$")


def panel(gene: str, group: str = "tissue", top: int = 15) -> Dict[str, Any]:
    if group not in PANELS:
        raise HPAError(f"Unknown panel '{group}'. Choose from: {', '.join(PANELS)}.")
    var, tau, summ, unit, desc = PANELS[group]
    ensg, symbol, note = _gene(gene)
    codes = COLUMN_GROUPS[var]
    rows, _ = _search(ensg, ",".join(["g", "eg", tau, summ] + codes))
    if not rows:
        raise HPAError(f"HPA returned no row for {ensg}.")
    r = rows[0]
    values, meta = [], {}
    for k, v in r.items():
        m = _VALUE_KEY.match(k)
        if m and k.startswith(("Tissue RNA", "Single Cell", "Blood RNA", "Brain RNA",
                               "Single nuclei", "Tissue protein MS", "Cell type protein")):
            values.append((m.group(1), _num(v)))
        elif k not in ("Gene", "Ensembl"):
            meta[k] = v
    mixture = [(k, v) for k, v in values if k == "total PBMC"]
    measured = sorted(((k, v) for k, v in values if k != "total PBMC" and v is not None),
                      key=lambda kv: -kv[1])
    top = max(1, int(top))
    out: Dict[str, Any] = {
        **_gene_header(ensg, symbol, note),
        "panel": group,
        "dataset": desc,
        "unit": unit,
        "hpa_classification": meta,
        "top": [{"name": k, "value": v} for k, v in measured[:top]],
        "n_measured": len(measured),
        "n_not_measured": sum(v is None for _, v in values),
    }
    if unit != "MS intensity":
        out[f"n_below_1_{unit}"] = sum(v < 1 for _, v in measured)
    else:
        out["note"] = "MS intensity is comparable within a gene only, not between genes."
    if mixture:
        out["total_PBMC_mixture_not_a_cell_type"] = mixture[0][1]
    if len(values) != len(codes):
        out["warning"] = f"Asked for {len(codes)} columns, got {len(values)}: HPA dropped a column code."
    if group == "brain":
        out["note"] = ("HPA brain dataset; its values differ from the brain tissues in the "
                       "'tissue' consensus panel. Name the dataset when reporting.")
    if group == "sc":
        out["note"] = ("Low values in cells next to a very high producer may be ambient RNA; "
                       "if you say so, mark it as your inference.")
    out.update(source(symbol, ensg))
    return out


# --------------------------------------------------------------------------- IHC

def ihc(gene: str, tissues: Optional[List[str]] = None) -> Dict[str, Any]:
    tissues = [t.strip().lower().replace(" ", "_") for t in (tissues or []) if t.strip()]
    bad = [t for t in tissues if t not in IHC_TISSUES]
    if bad:
        raise HPAError(f"No IHC tissue named {bad}. Valid names: {', '.join(IHC_TISSUES)}.")
    ensg, symbol, note = _gene(gene)
    cols = ["g", "relih", "secl", ",".join(COLUMN_GROUPS["TISSUE_IHC"])] + [f"ct_APE_{t}" for t in tissues]
    rows, _ = _search(ensg, ",".join(cols))
    if not rows:
        raise HPAError(f"HPA returned no row for {ensg}.")
    r = rows[0]
    by_level: Dict[str, List[str]] = {lvl: [] for lvl in IHC_LEVELS + ["not annotated"]}
    cells: Dict[str, str] = {}
    for k, v in r.items():
        if k.startswith("Tissue Annotation (IH)"):
            by_level.setdefault(v or "not annotated", []).append(k.split(" - ", 1)[1])
        elif k.startswith("Tissue Cell type Annotation (IH)") and v:
            cells[k.split(" - ", 1)[1]] = v
    out: Dict[str, Any] = {
        **_gene_header(ensg, symbol, note),
        "assay": "IHC antibody staining in normal tissue (protein level)",
        "reliability_ih": r.get("Reliability (IH)"),
        "secretome_location": r.get("Secretome location") or "none (not predicted secreted)",
        "tissues_by_level": by_level,
    }
    if tissues:
        out["cell_types"] = cells or "none annotated for these tissues"
        out["cell_types_note"] = "Keys like 'skin 1', 'stomach 2' are separate samples of one tissue."
    out["notes"] = [
        "Attach reliability_ih to every IHC claim; 'Uncertain' is weak evidence.",
        "Secreted proteins can stain 'not detected' in the tissue that makes them (ALB in liver).",
    ]
    out.update(source(symbol, ensg))
    return out


def cancer_ihc(gene: str, cancer: Optional[str] = None) -> Dict[str, Any]:
    ensg, symbol, note = _gene(gene)
    body, _ = _get(f"{BASE}/{ensg}.xml")
    try:
        root = ET.fromstring(body)
    except ET.ParseError as e:
        raise HPAError(f"Could not parse HPA XML for {ensg}: {e}") from e
    antibodies = []
    for ab in root.iter("antibody"):
        for te in ab.findall("tissueExpression"):
            if te.get("assayType") != "cancer":
                continue
            entry: Dict[str, Any] = {"antibody": ab.get("id"),
                                     "summary": (te.findtext("summary") or "").strip() or None,
                                     "cancers": []}
            for data in te.findall("data"):
                tissue = data.findtext("tissue")
                if cancer and cancer.lower() not in (tissue or "").lower():
                    continue
                for tc in data.findall("tissueCell"):
                    lv = {l.text: int(l.get("count", 0)) for l in tc.findall("level")
                          if l.get("type") == "staining"}
                    entry["cancers"].append({"cancer": tissue, "patients": sum(lv.values()),
                                             "staining_counts": lv})
            antibodies.append(entry)
    out: Dict[str, Any] = {
        **_gene_header(ensg, symbol, note),
        "assay": "IHC antibody staining in tumor tissue; patient counts per staining level",
        "antibodies": antibodies,
    }
    if not antibodies:
        out["note"] = "No cancer IHC in HPA for this gene."
    elif cancer and not any(a["cancers"] for a in antibodies):
        out["warning"] = f"No IHC cancer type matches '{cancer}' (names look like 'Renal cancer')."
    else:
        out["note"] = "Antibodies can disagree: report every antibody listed."

    out.update(source(symbol, ensg))
    return out


# --------------------------------------------------------------------------- prognostics

def prognostic(gene: str, cancer: Optional[str] = None) -> Dict[str, Any]:
    ensg, symbol, note = _gene(gene)
    d = _gene_json(ensg)
    rows, available = _prognostic_rows(d, cancer, only_prognostic=False)
    out: Dict[str, Any] = {
        **_gene_header(ensg, symbol, note),
        "method": ("Survival association of RNA level (Kaplan-Meier, log-rank test, HPA cut-off "
                   "p < 0.001, high/low split chosen per gene). 'potential' = significant in one "
                   "cohort, 'validated' = significant in TCGA and validation."),
        "cancers": rows,
    }
    if cancer and not rows:
        out["warning"] = f"No cancer matches '{cancer}'."
        out["available_cancers"] = available
    out["notes"] = [
        "Report both cohorts. HPA's RNA 'high' group is not a pathology IHC 'high'.",
        "Group-level research association: no prognosis for an individual patient.",
    ]
    out.update(source(symbol, ensg))
    return out


# --------------------------------------------------------------------------- subcellular

_HELP_DIV = re.compile(r'<div id="help_\d+".*?</div>\s*</div>', re.S)
_TH_TD = re.compile(r"<th[^>]*>(.*?)</th>\s*<td[^>]*>(.*?)</td>", re.S)
_LOC_REL = re.compile(r"([A-Za-z][^,()]*?)\s*\((enhanced|supported|approved|uncertain)\)", re.I)


def _clean(fragment: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", fragment))
    return re.sub(r"\s+", " ", text).strip()


def _label(fragment: str) -> str:
    text = re.sub(r"\s+i$", "", _clean(fragment))
    return re.split(r"\s+i\s+", text)[-1].strip()


def _locations(text: Optional[str]) -> List[Dict[str, str]]:
    if not text:
        return []
    text = re.sub(r"^(Localized to the|In addition localized to the)\s+", "", text)
    return [{"location": m.group(1).strip(), "reliability": m.group(2).capitalize()}
            for m in _LOC_REL.finditer(text)]


def subcellular(gene: str) -> Dict[str, Any]:
    ensg, symbol, note = _gene(gene)
    d = _gene_json(ensg)
    page_url = f"{BASE}/{ensg}-{symbol}/subcellular"
    page: Dict[str, List[str]] = {}
    page_error = None
    try:
        body, _ = _get(page_url)
        text = _HELP_DIV.sub("", body.decode("utf-8", "replace"))
        for m in _TH_TD.finditer(text):
            k, v = _label(m.group(1)), _clean(m.group(2))
            if k and v and len(v) < 400 and v not in page.setdefault(k, []):
                page[k].append(v)
    except HPAError as e:
        page_error = str(e)

    def first(key: str) -> Optional[str]:
        vals = page.get(key)
        return vals[-1] if vals else None

    out: Dict[str, Any] = {
        **_gene_header(ensg, symbol, note),
        "assay": "Immunofluorescence (IF/ICC) in human cell lines",
        "main_location": _locations(first("Main location")) or d.get("Subcellular main location"),
        "additional_location": (_locations(first("Additional location"))
                                or d.get("Subcellular additional location")),
        "reliability_if_gene_level": d.get("Reliability (IF)"),
        "single_cell_variation": first("Single-cell variation"),
        "cell_cycle_dependency": first("Cell cycle dependency"),
        "ccd_protein": d.get("CCD Protein"),
        "ccd_transcript": d.get("CCD Transcript"),
        "protein_expression_peak_phase": page.get("Protein expression peak phase") or None,
        "sirna_validation": first("siRNA validation") or first("siRNA"),
        "antibodies": first("Antibodies"),
        "subcellular_page": page_url,
    }
    if page_error:
        out["warning"] = (f"Could not read the /subcellular page ({page_error}); per-location "
                          "reliability and peak phase are missing. Say they were not checked.")
    elif not out["main_location"] and not out["additional_location"]:
        out["note"] = "No subcellular (IF) annotation in HPA for this gene."
    out["notes"] = [
        "Each location has its own reliability; don't attach the gene-level score to all locations.",
        "Per-location reliability and peak phase are parsed from the web page, which has no API; "
        "if they are empty, say they could not be checked.",
    ]
    out.update(source(symbol, ensg))
    return out


# --------------------------------------------------------------------------- reverse lookup

def query(filter_query: str, columns: str = "g,eg,gd", limit: int = 50) -> Dict[str, Any]:
    cols = []
    for c in (columns or "g,eg,gd").split(","):
        c = c.strip()
        if c in COLUMN_GROUPS:
            cols.extend(COLUMN_GROUPS[c])
        elif c:
            cols.append(c)
    rows, total = _search(filter_query, ",".join(cols))
    limit = max(1, int(limit))
    out: Dict[str, Any] = {
        "query": filter_query,
        "columns": ",".join(cols) if len(cols) <= 20 else f"{len(cols)} codes",
        "total": total,
        "returned": min(limit, len(rows)),
        "rows": rows[:limit],
    }
    if total == 0:
        out["warning"] = ("0 hits. Check the field name and category spelling (e.g. "
                          "'tissue_category_rna:Liver;Tissue enriched'; prognostic needs the full "
                          "TCGA cancer name and e.g. 'Unfavorable - validated prognostic').")
    elif total > limit:
        out["note"] = f"{total - limit} more rows not shown; raise limit to see them."
    if "sa_location" in filter_query:
        out["secretion_note"] = ("'Secreted to blood' misses proteins that reach plasma by leakage "
                                 "or shedding (troponins TNNI3, TNNT2).")
    out.update(source())
    return out


# --------------------------------------------------------------------------- CLI

def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Human Protein Atlas client (prints JSON).")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("resolve").add_argument("gene")
    sub.add_parser("summary").add_argument("gene")
    sp = sub.add_parser("panel")
    sp.add_argument("gene")
    sp.add_argument("group", choices=list(PANELS))
    sp.add_argument("--top", type=int, default=15)
    sp = sub.add_parser("ihc")
    sp.add_argument("gene")
    sp.add_argument("tissues", nargs="*")
    sp = sub.add_parser("prognostic")
    sp.add_argument("gene")
    sp.add_argument("cancer", nargs="*")
    sp = sub.add_parser("cancer-ihc")
    sp.add_argument("gene")
    sp.add_argument("cancer", nargs="*")
    sub.add_parser("subcellular").add_argument("gene")
    sp = sub.add_parser("query")
    sp.add_argument("filter")
    sp.add_argument("--columns", default="g,eg,gd")
    sp.add_argument("--limit", type=int, default=50)
    sub.add_parser("release")
    a = p.parse_args(argv)

    try:
        if a.cmd == "resolve":
            res: Any = resolve(a.gene)
        elif a.cmd == "summary":
            res = summary(a.gene)
        elif a.cmd == "panel":
            res = panel(a.gene, a.group, a.top)
        elif a.cmd == "ihc":
            res = ihc(a.gene, a.tissues)
        elif a.cmd == "prognostic":
            res = prognostic(a.gene, " ".join(a.cancer) or None)
        elif a.cmd == "cancer-ihc":
            res = cancer_ihc(a.gene, " ".join(a.cancer) or None)
        elif a.cmd == "subcellular":
            res = subcellular(a.gene)
        elif a.cmd == "query":
            res = query(a.filter, a.columns, a.limit)
        else:
            res = {"release": current_release()}
    except HPAError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

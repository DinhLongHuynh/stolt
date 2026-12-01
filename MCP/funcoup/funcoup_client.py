"""Small client for the public FunCoup 6 API (https://funcoup.org).

Standard library only. Used by server.py; also runs as a CLI that prints JSON:

    python3 funcoup_client.py species mouse
    python3 funcoup_client.py resolve JUN,HER2,MIR -s 9606
    python3 funcoup_client.py network JUN -s 9606 --nodes 10
    python3 funcoup_client.py network BRCA1,BRCA2,PALB2 -s 9606 --depth 0
    python3 funcoup_client.py link ESR1 CTNNB1 -s 9606 [--details]
    python3 funcoup_client.py enrich BRCA1,BRCA2,PALB2,RAD51C,ATM,CHEK2 -s 9606

FunCoup is slow: 15-100 s per call, MaxLink and TOPAS several minutes, and the server
sometimes stalls. Every result carries the FunCoup version, the species and the API URL so
whoever reads it can cite where a link came from. The domain rules here mirror
skills/funcoup/SKILL.md.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union

BASE = "https://funcoup.org"
USER_AGENT = "stolt-funcoup-mcp/0.1 (python-urllib)"
VERSION = "FunCoup 6"
CITATION = ("Buzzao D, Persson E, Guala D, Sonnhammer ELL (2025) FunCoup 6. "
            "Nucleic Acids Res 53(D1):D658-D671, doi:10.1093/nar/gkae1021")
LICENSE = "CC BY-SA 4.0"

# Observed call times are 15-100 s; 300 s leaves room for a busy server. One retry only:
# when the server stalls, more retries mostly add waiting.
TIMEOUT_S = 300
RETRIES = 1
RETRY_WAIT_S = 15
# MaxLink and TOPAS compute statistics server-side (an 8-gene MaxLink query took > 240 s).
SLOW_TIMEOUT_S = 540
# The full species list (641 entries) is slow to fetch and changes only with a release.
CACHE_DIR = Path.home() / ".cache" / "stolt-funcoup-mcp"
SPECIES_TTL_S = 7 * 24 * 3600
DETAIL_CHARS = 400
# One tool call can chain several slow requests (gene lookup, network, link details, each with a
# retry). run_with_budget() gives the whole call one deadline that every request shares, so a
# client with a 10-minute limit still gets an answer. get_link skips the optional details call when
# less than MIN_DETAILS_S is left.
CALL_BUDGET_S = 570
MIN_DETAILS_S = 60
_local = threading.local()

EVIDENCE = {
    "DOM": "domain-domain interaction", "GIN": "genetic interaction profile",
    "GRG": "gene regulation (ChIP-seq)", "MEX": "mRNA co-expression",
    "MIR": "shared miRNA regulation", "PEX": "protein co-expression",
    "PHP": "phylogenetic profile", "PIN": "physical interaction",
    "SCL": "subcellular co-localization", "TFB": "shared TF binding",
}

# The 23 evidence-based species (FunCoup 6); everything else is orthology-transferred.
EVIDENCE_SPECIES = {
    "9606": "Homo sapiens", "10090": "Mus musculus", "10116": "Rattus norvegicus",
    "9913": "Bos taurus", "9615": "Canis familiaris", "9823": "Sus scrofa",
    "9031": "Gallus gallus", "7955": "Danio rerio", "7719": "Ciona intestinalis",
    "7227": "Drosophila melanogaster", "6239": "Caenorhabditis elegans",
    "3702": "Arabidopsis thaliana", "39947": "Oryza sativa japonica",
    "559292": "Saccharomyces cerevisiae", "284812": "Schizosaccharomyces pombe",
    "44689": "Dictyostelium discoideum", "36329": "Plasmodium falciparum",
    "83333": "Escherichia coli K12", "224308": "Bacillus subtilis",
    "83332": "Mycobacterium tuberculosis", "243232": "Methanocaldococcus jannaschii",
    "273057": "Saccharolobus solfataricus", "2697049": "SARS-CoV-2 - human",
}

# Source-species codes used in evidenceSpecies.
SPECIES_CODES = {
    "ATH": "Arabidopsis", "BSU": "B. subtilis", "BTA": "cow", "CEL": "C. elegans",
    "CLU": "dog", "CIN": "Ciona", "DME": "fly", "DDI": "Dictyostelium", "DRE": "zebrafish",
    "ECO": "E. coli", "GGA": "chicken", "HSA": "human", "MJA": "M. jannaschii",
    "MMU": "mouse", "MTU": "M. tuberculosis", "OSA": "rice", "PFA": "P. falciparum",
    "RNO": "rat", "SCE": "budding yeast", "SPO": "fission yeast", "SSC": "pig",
    "SSO": "S. solfataricus",
}

ALGORITHMS = ("group", "local", "maxlink", "topas")
NO_LINKS = "No links could be found"


class FunCoupError(Exception):
    pass


class NoLinks(Exception):
    """FunCoup ran the query and found no link: a real, reportable answer."""


# --------------------------------------------------------------------------- HTTP

def run_with_budget(fn: Any, *args: Any, budget_s: float = CALL_BUDGET_S, **kwargs: Any) -> Any:
    """Run fn with a shared deadline for every FunCoup request it makes (in this thread)."""
    _local.deadline = time.monotonic() + budget_s
    try:
        return fn(*args, **kwargs)
    finally:
        _local.deadline = None


def _remaining() -> float:
    deadline = getattr(_local, "deadline", None)
    return float("inf") if deadline is None else deadline - time.monotonic()


def _out_of_time(short: str) -> FunCoupError:
    return FunCoupError(
        f"FunCoup did not answer within this tool's time limit (about {CALL_BUDGET_S / 60:.1f} min): "
        f"{short}. funcoup.org is often slow or briefly unresponsive; try again in a few minutes, "
        "or use the website. Don't answer from memory.")


def _get(path: str, timeout: float = TIMEOUT_S, retries: int = RETRIES) -> bytes:
    url = BASE + path
    short = urllib.parse.unquote(url)[:300]
    for attempt in range(retries + 1):
        left = _remaining()
        if left < 5:
            raise _out_of_time(short)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=min(timeout, left)) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace").strip()
            if NO_LINKS in body:
                raise NoLinks(body[:200]) from e
            if e.code < 500 or attempt == retries:
                raise FunCoupError(
                    f"FunCoup call failed (HTTP {e.code}): {short}. FunCoup answers most bad input "
                    "(unknown gene, wrong species, bad parameter) with a bare HTTP 500. "
                    "Don't answer from memory."
                ) from e
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if _remaining() < RETRY_WAIT_S + 30:
                raise _out_of_time(short) from e
            if attempt == retries:
                raise FunCoupError(
                    f"Could not reach FunCoup ({getattr(e, 'reason', e)}): {short}. funcoup.org is "
                    "often slow or briefly unresponsive; try again in a few minutes. "
                    "Don't answer from memory."
                ) from e
        time.sleep(RETRY_WAIT_S)
    raise FunCoupError("unreachable")


def _q(s: Any) -> str:
    return urllib.parse.quote(str(s), safe=",")


def _json(path: str, **kw: Any) -> Any:
    body = _get(path, **kw)
    try:
        return json.loads(body)
    except json.JSONDecodeError as e:
        raise FunCoupError(f"FunCoup returned something other than JSON for {path[:200]}") from e


def provenance(api_url: Optional[str] = None) -> Dict[str, str]:
    out = {"source": VERSION, "website": BASE, "citation": CITATION, "license": LICENSE,
           "scope": "Predicted functional associations; research hypotheses, not clinical evidence."}
    if api_url:
        out["api_url"] = api_url
    return out


def split_genes(genes: Union[str, Sequence[str]]) -> List[str]:
    items = [genes] if isinstance(genes, str) else list(genes)
    out: List[str] = []
    for a in items:
        out += [g for g in re.split(r"[,;\s]+", str(a)) if g]
    if not out:
        raise FunCoupError("Give at least one gene.")
    return out


def _taxid(taxid: Union[str, int]) -> str:
    t = str(taxid).strip()
    if not re.fullmatch(r"\d+", t):
        raise FunCoupError(f"'{taxid}' is not an NCBI taxid (human 9606, mouse 10090); "
                           "find it with list_species.")
    return t


# --------------------------------------------------------------------------- species

def _load_species() -> Dict[str, Dict[str, str]]:
    f = CACHE_DIR / "species.json"
    try:
        if f.exists() and time.time() - f.stat().st_mtime < SPECIES_TTL_S:
            return json.loads(f.read_text())
    except (OSError, json.JSONDecodeError):
        pass
    data = _json("/api/json/species/")
    try:
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        f.write_text(json.dumps(data))
    except OSError:
        pass
    return data


@lru_cache(maxsize=1)
def _species_cached() -> Dict[str, Dict[str, str]]:
    return _load_species()


def species_info(taxid: str) -> Dict[str, str]:
    """Name and origin. Evidence species are known locally; others need the species list."""
    if taxid in EVIDENCE_SPECIES:
        return {"taxid": taxid, "name": EVIDENCE_SPECIES[taxid], "origin": "Evidence"}
    sp = _species_cached().get(taxid)
    if not sp:
        raise FunCoupError(f"Taxid {taxid} is not in FunCoup 6. Search with list_species; a closely "
                           "related species may stand in (say so).")
    return {"taxid": taxid, "name": sp["name"], "common_name": sp.get("common_name") or "",
            "origin": sp["origin"]}


def _orthology_note(sp: Dict[str, str]) -> Optional[str]:
    if sp["origin"] == "Evidence":
        return None
    return (f"{sp['name']} is orthology-transferred: its network is copied from the closest "
            "evidence species, so every link is inferred, and genes must be UniProt IDs. Say "
            "which species stands in.")


def species(name: Optional[str] = None) -> Dict[str, Any]:
    if not name:
        rows = [{"taxid": k, "name": v, "origin": "Evidence"} for k, v in EVIDENCE_SPECIES.items()]
        return {"evidence_species": rows,
                "note": ("23 evidence-based species. 618 more are orthology-transferred "
                         "(InParanoiDB 9): search them by name."),
                **provenance()}
    data = _species_cached()
    t = name.strip().lower()
    rows = [{"taxid": k, "name": v["name"], "common_name": v.get("common_name") or "",
             "origin": v["origin"]}
            for k, v in data.items()
            if t == k or t in v["name"].lower() or t in (v.get("common_name") or "").lower()]
    rows.sort(key=lambda r: (r["origin"] != "Evidence", r["name"]))
    n_ev = sum(v["origin"] == "Evidence" for v in data.values())
    out: Dict[str, Any] = {
        "query": name, "matches": rows,
        "total_species": len(data), "evidence_species": n_ev,
        "orthology_species": len(data) - n_ev, **provenance()}
    if not rows:
        out["note"] = ("No species matches. FunCoup covers the 23 evidence species and the "
                       "InParanoiDB 9 species; a closely related species may stand in (say so).")
    elif any(r["origin"] == "Orthology" for r in rows):
        out["note"] = ("Orthology species copy the network of the closest evidence species and "
                       "take UniProt IDs only.")
    return out


# --------------------------------------------------------------------------- genes

def _protein(m: Dict[str, Any]) -> Dict[str, str]:
    """'MLXIP_HUMAN MLX-interacting protein' -> uniprot_entry, protein_name."""
    desc = m.get("description") or ""
    entry, _, name = desc.partition(" ")
    if "_" not in entry:
        entry, name = "", desc
    return {"uniprot": m["output"], "uniprot_entry": entry, "protein_name": name}


@lru_cache(maxsize=256)
def _gene_lookup(genes: Tuple[str, ...], taxid: str) -> Dict[str, Any]:
    return _json(f"/api/json/gene/{_q(','.join(genes))}&{_q(taxid)}/")


def resolve(genes: Union[str, Sequence[str]], taxid: Union[str, int]) -> Dict[str, Any]:
    gl, t = split_genes(genes), _taxid(taxid)
    sp = species_info(t)
    d = _gene_lookup(tuple(gl), t)
    ok = [{"input": m["input"], **_protein(m), "matched_as": m.get("type")}
          for m in d.get("successfulMappings", [])]
    amb = [{"input": g[0]["input"], "candidates": [_protein(m) for m in g]}
           for g in d.get("ambiguousMappings", []) if g]
    out: Dict[str, Any] = {"species": sp, "resolved": ok, "ambiguous": amb,
                           "not_found": d.get("unsuccessfulMappings", [])}
    notes = []
    syn = [m for m in ok if m["matched_as"] and "Alt" in m["matched_as"]]
    if syn:
        notes.append("Matched through a synonym: " + ", ".join(
            f"{m['input']} -> {m['uniprot_entry'] or m['uniprot']} ({m['protein_name']})" for m in syn)
            + ". Say so in the answer.")
    if amb:
        notes.append("Ambiguous names match several proteins: ask the user which one, then use its "
                     "UniProt ID. The network API would silently use all of them. FunCoup holds "
                     "proteins only, so a microRNA or other non-coding name can match unrelated proteins.")
    if out["not_found"]:
        notes.append("Not found genes are not in FunCoup for this species (orthology species "
                     "accept UniProt IDs only).")
    on = _orthology_note(sp)
    if on:
        notes.append(on)
    if notes:
        out["notes"] = notes
    out.update(provenance())
    return out


def _resolve_for_query(genes: List[str], taxid: str) -> Tuple[List[str], List[Dict[str, Any]], List[str]]:
    """UniProt IDs for a query. Raises on ambiguity: the network endpoint would use every match."""
    d = _gene_lookup(tuple(genes), taxid)
    amb = d.get("ambiguousMappings", [])
    if amb:
        lines = "; ".join(f"{m['input']} -> {p['uniprot']} ({p['uniprot_entry']}, {p['protein_name']})"
                          for g in amb for m in g for p in [_protein(m)])
        raise FunCoupError(f"Ambiguous gene name(s): {lines}. Ask the user which one is meant, "
                           "then pass its UniProt ID. FunCoup holds proteins only, so a microRNA or "
                           "other non-coding name can match unrelated proteins.")
    ids: List[str] = []
    mapped = []
    for m in d.get("successfulMappings", []):
        if m["output"] not in ids:
            ids.append(m["output"])
        mapped.append({"input": m["input"], **_protein(m), "matched_as": m.get("type")})
    missing = d.get("unsuccessfulMappings", [])
    if not ids:
        raise FunCoupError(
            f"None of the genes were found in FunCoup for taxid {taxid} (not found: "
            f"{', '.join(missing)}). Check the taxid; orthology-transferred species accept UniProt IDs only.")
    return ids, mapped, missing


# --------------------------------------------------------------------------- network

def _symbol(n: Dict[str, Any]) -> str:
    m = n.get("mappings") or {}
    return m.get("Gene_Symbol") or m.get("queryId") or n.get("uniprotID") or "?"


def _orient(key: str, link: Dict[str, Any]) -> Tuple[str, str, str]:
    a, b = key.split("|")
    d = link.get("direction", 0)
    if d == 2:
        return b, a, "->"
    if d == 3:
        return a, b, "->"
    if d == 5:
        return a, b, "<->"
    return a, b, "--"


def _status(s: Dict[str, Any]) -> str:
    return {"This": "known", "Other": "known (other class)"}.get(s.get("known"), "predicted")


def _llrs(items: List[Dict[str, Any]], names: Dict[str, str], top: Optional[int] = None,
          positive_only: bool = True) -> List[Dict[str, Any]]:
    rows = []
    for e in items or []:
        v = float(e.get("llr", 0))
        if (v > 0) if positive_only else (v != 0):
            rows.append({"code": e["type"], "name": names.get(e["type"], e["type"]), "llr": round(v, 3)})
    rows.sort(key=lambda r: -r["llr"])
    return rows[:top] if top else rows


def _network_call(ids: List[str], taxid: str, conf: float, grg: float, slot: Any, nodes: int,
                  algo: str, prio: str, compare: List[str], ind: str, orth: str) -> Tuple[Dict[str, Any], str]:
    comp = ",".join(compare) if compare else "''"
    path = (f"/api/json/network/{_q(','.join(ids))}&{_q(taxid)}&{conf}&{grg}&{slot}&{nodes}&{algo}"
            f"&{prio}&{_q(comp)}&{ind}&{orth}/")
    slow = algo in ("maxlink", "topas")
    d = _json(path, timeout=SLOW_TIMEOUT_S if slow else TIMEOUT_S, retries=0 if slow else RETRIES)
    return d, BASE + path


def _filter_tissue(d: Dict[str, Any], text: str) -> Tuple[Dict[str, Any], str]:
    """Keep query genes plus genes annotated (HPA/Bgee) as expressed in a matching tissue."""
    t = text.lower()
    all_t = sorted({x for n in d["nodes"].values() for x in n.get("tissues") or []})
    hits = [x for x in all_t if t in x.lower()]
    if not hits:
        raise FunCoupError(f"No gene in this network has a tissue matching '{text}'. Tissues here: "
                           + (", ".join(all_t[:80]) or "none (no tissue annotation for this species)"))
    keep = {k for k, n in d["nodes"].items() if str(n.get("queryNode")) == "True"
            or any(x in hits for x in n.get("tissues") or [])}
    dropped = len(d["nodes"]) - len(keep)
    nodes = {k: dict(n) for k, n in d["nodes"].items() if k in keep}
    links = {k: l for k, l in d["links"].items() if all(x in keep for x in k.split("|"))}
    for k, n in nodes.items():
        n["degree"] = sum(1 for key, l in links.items()
                          if k in key.split("|") and l.get("value") != "orthoLink")
    return {"nodes": nodes, "links": links}, f"{'/'.join(hits)} ({dropped} genes without it removed)"


def _shape_network(d: Dict[str, Any], max_links: int) -> Dict[str, Any]:
    nodes, links = d["nodes"], d["links"]
    fl = {k: l for k, l in links.items() if l.get("value") != "orthoLink"}
    ortho = [k for k, l in links.items() if l.get("value") == "orthoLink"]
    query = {k for k, n in nodes.items() if str(n.get("queryNode")) == "True"}
    multi_species = len({n["species"]["taxId"] for n in nodes.values()}) > 1
    qlinks = {k: 0 for k in nodes}
    for key in fl:
        a, b = key.split("|")
        if b in query:
            qlinks[a] += 1
        if a in query:
            qlinks[b] += 1
    maxlink = any(n.get("maxlinkScore") not in (None, "-", "") for n in nodes.values())

    genes = []
    for k in sorted(nodes, key=lambda k: (k not in query, -qlinks[k], -int(nodes[k].get("degree") or 0))):
        n = nodes[k]
        m = n.get("mappings") or {}
        g: Dict[str, Any] = {"gene": _symbol(n), "uniprot": m.get("UniProtID"), "ensembl": m.get("Ensembl"),
                             "query": k in query, "degree": n.get("degree"), "qlinks": qlinks[k],
                             "description": n.get("description")}
        if maxlink:
            g["maxlink_links_to_query"] = n.get("maxlinkScore")
            g["maxlink_fdr"] = n.get("maxlinkFdr")
        if multi_species:
            g["taxid"] = n["species"]["taxId"]
        genes.append(g)

    rows = []
    for key, l in sorted(fl.items(), key=lambda kv: (-float(kv[1]["scoresPerGoldStandard"]["ppv"]),
                                                     -float(kv[1]["scoresPerGoldStandard"]["fbs"]))):
        s = l["scoresPerGoldStandard"]
        a, b, arrow = _orient(key, l)
        row = {"gene_a": _symbol(nodes[a]), "direction": arrow, "gene_b": _symbol(nodes[b]),
               "link_class": s.get("type"), "ppv": round(float(s["ppv"]), 3),
               "fbs": float(s["fbs"]), "status": _status(s),
               "top_evidence": _llrs(s.get("evidenceLlrs"), EVIDENCE, 3),
               "top_source_species": _llrs(s.get("evidenceSpecies"), SPECIES_CODES, 2)}
        if multi_species:
            row["taxid"] = nodes[a]["species"]["taxId"]
        rows.append(row)

    out: Dict[str, Any] = {
        "summary": {
            "genes": len(nodes), "query_genes": len(query), "links": len(fl),
            "directed": sum(1 for l in fl.values() if l.get("direction")),
            "known": sum(1 for l in fl.values() if l["scoresPerGoldStandard"].get("known") == "This"),
            "predicted_or_other_class": sum(1 for l in fl.values()
                                            if l["scoresPerGoldStandard"].get("known") != "This"),
        },
        "genes": genes,
        "links": rows[:max_links],
        "links_shown": min(max_links, len(rows)),
    }
    if len(rows) > max_links:
        out["links_note"] = f"{len(rows) - max_links} weaker links not shown; raise max_links."
    if ortho:
        out["summary"]["ortholog_pairs"] = len(ortho)
        out["ortholog_pairs"] = [
            {"gene_a": _symbol(nodes[a]), "taxid_a": nodes[a]["species"]["taxId"],
             "gene_b": _symbol(nodes[b]), "taxid_b": nodes[b]["species"]["taxId"]}
            for a, b in (k.split("|") for k in ortho)]
    return out


NETWORK_NOTES = [
    "direction '->' = A regulates B (Regulatory gold standard or ChIP-seq); it says nothing about "
    "activation, inhibition or signalling order. '--' links can still be regulatory.",
    "PPV is a class-level precision, not a probability for one pair; FBS compares only within this network.",
    "degree and qlinks count within this subnetwork only, not genome-wide.",
    "status 'known' = in that link class's gold standard; 'known (other class)' = in another class's; "
    "'predicted' = a novel prediction.",
]


def network(genes: Union[str, Sequence[str]], taxid: Union[str, int], confidence: float = 0.95,
            depth: int = 1, nodes_per_step: int = 15, algorithm: str = "group",
            prioritize_common_neighbors: bool = True, direction_threshold: float = 1.0,
            maxlink_pvalue: float = 0.05, topas_max_connectors: int = 2,
            compare_taxids: Optional[Union[str, Sequence[Union[str, int]]]] = None,
            species_specific_evidence: bool = True, align_orthologs_only: bool = False,
            tissue: Optional[str] = None, include_enrichment: bool = False,
            max_links: int = 60) -> Dict[str, Any]:
    gl, t = split_genes(genes), _taxid(taxid)
    algo = (algorithm or "group").lower()
    if algo not in ALGORITHMS:
        raise FunCoupError(f"algorithm must be one of {', '.join(ALGORITHMS)}.")
    conf = float(confidence)
    if not 0.5 <= conf <= 1:
        raise FunCoupError("confidence (PPV cutoff) must be between 0.5 and 1.")
    depth = int(depth)
    if algo in ("group", "local") and not 0 <= depth <= 3:
        raise FunCoupError("depth must be 0-3.")
    if depth == 0 and len(gl) < 2 and algo in ("group", "local"):
        raise FunCoupError("depth 0 returns only links among the query genes; give at least two genes.")
    if algo in ("maxlink", "topas") and len(gl) < 2:
        raise FunCoupError(f"{algo} needs a list of related genes (ideally 10 or more), not one gene.")
    nodes_per_step = int(nodes_per_step)
    if not 1 <= nodes_per_step <= 50:
        raise FunCoupError("nodes_per_step must be 1-50 (the website's range).")
    if not 0 <= float(direction_threshold) <= 2:
        raise FunCoupError("direction_threshold must be 0-2.")
    if isinstance(compare_taxids, (str, int)):
        compare = [c for c in re.split(r"[,\s]+", str(compare_taxids)) if c]
    else:
        compare = [str(c) for c in (compare_taxids or [])]
    compare = [_taxid(c) for c in compare]
    sp = species_info(t)

    ids, mapped, missing = _resolve_for_query(gl, t)
    # The API reuses the depth slot: MaxLink takes its hypergeometric p cutoff there, TOPAS its
    # maximum number of connectors on a shortest path between two seeds.
    slot = {"maxlink": maxlink_pvalue, "topas": int(topas_max_connectors)}.get(algo, depth)
    params: Dict[str, Any] = {"species": f"{t} ({sp['name']}, {sp['origin']})", "algorithm": algo,
                              "ppv_cutoff": conf}
    if algo in ("group", "local"):
        params.update({"depth": depth, "nodes_per_step": nodes_per_step})
    if algo == "group":
        params["common_neighbour_priority"] = prioritize_common_neighbors
    if algo == "maxlink":
        params.update({"hypergeometric_p_cutoff": maxlink_pvalue, "max_candidates": nodes_per_step})
    if algo == "topas":
        params["max_connectors"] = int(topas_max_connectors)
    params["direction_llr_threshold"] = direction_threshold
    if compare:
        params.update({"compare_taxids": compare, "species_specific_evidence": species_specific_evidence,
                       "align_orthologs_only": align_orthologs_only})

    try:
        d, url = _network_call(ids, t, conf, direction_threshold, slot, nodes_per_step, algo,
                               "on" if prioritize_common_neighbors else "off", compare,
                               "on" if species_specific_evidence else "off",
                               "on" if align_orthologs_only else "off")
    except NoLinks:
        return {"parameters": params, "query": {"resolved": mapped, "not_found": missing},
                "result": "no_links",
                "message": (f"FunCoup has no link for this query at PPV >= {conf}. That is the answer: "
                            "say 'no link in FunCoup at PPV >= x', not 'unrelated'. FunCoup stores only "
                            "links with PPV >= 0.85, so lowering the cutoff rarely helps; for MaxLink, "
                            "disconnected query genes give nothing (try topas). STRING is a second opinion."),
                **provenance()}

    if tissue:
        d, params["tissue_filter"] = _filter_tissue(d, tissue)
    out: Dict[str, Any] = {"parameters": params,
                           "query": {"resolved": mapped, "not_found": missing},
                           **_shape_network(d, max(1, int(max_links)))}
    notes = list(NETWORK_NOTES)
    on = _orthology_note(sp)
    if on:
        notes.insert(0, on)
    if any(m["matched_as"] and "Alt" in m["matched_as"] for m in mapped):
        notes.insert(0, "Some query genes matched through a synonym (see query.resolved); say so.")
    if tissue:
        notes.append("The tissue filter keeps genes expressed in that tissue (HPA/Bgee); links are not tissue-specific.")
    out["notes"] = notes
    if include_enrichment:
        internal = [k for k, n in d["nodes"].items() if str(n["species"]["taxId"]) == t]
        try:
            out["enrichment"] = _enrichment(internal, t, sp, max_links)
            out["enrichment"]["tested"] = f"all {len(internal)} genes of this subnetwork, including added ones"
        except FunCoupError as e:
            out["enrichment"] = {"error": str(e)}
    out.update(provenance(url))
    return out


# --------------------------------------------------------------------------- single link

def link(gene_a: str, gene_b: str, taxid: Union[str, int], details: bool = False) -> Dict[str, Any]:
    t = _taxid(taxid)
    sp = species_info(t)
    ids, mapped, missing = _resolve_for_query([gene_a, gene_b], t)
    if missing:
        raise FunCoupError(f"Not found in FunCoup for taxid {t}: {', '.join(missing)}.")
    if len(ids) < 2:
        raise FunCoupError(f"{gene_a} and {gene_b} map to the same protein ({ids[0]}).")
    try:
        d, url = _network_call(ids, t, 0.5, 1, 0, 15, "group", "on", [], "on", "on")
    except NoLinks:
        d, url = {"nodes": {}, "links": {}}, None
    nodes = d["nodes"]
    by_uni = {(n.get("mappings") or {}).get("UniProtID"): k for k, n in nodes.items()}
    ka, kb = by_uni.get(ids[0]), by_uni.get(ids[1])
    key = next((k for k in (f"{ka}|{kb}", f"{kb}|{ka}") if k in d["links"]), None)
    if not key:
        return {"species": sp, "query": mapped, "result": "no_link",
                "message": (f"No FunCoup link between {gene_a} and {gene_b} at PPV >= 0.5, the lowest "
                            "cutoff the API allows. Say 'no link in FunCoup', not 'unrelated': FunCoup "
                            "is incomplete for little-studied genes. STRING is a second opinion."),
                **provenance(url)}
    l = d["links"][key]
    s = l["scoresPerGoldStandard"]
    a, b, arrow = _orient(key, l)
    sa, sb = _symbol(nodes[a]), _symbol(nodes[b])
    out: Dict[str, Any] = {
        "species": sp, "query": mapped,
        "link": f"{sa} {arrow} {sb}",
        "direction": ("undirected" if arrow == "--" else "both ways" if arrow == "<->"
                      else f"{sa} regulates {sb} (Regulatory gold standard and/or ChIP-seq GRG evidence)"),
        "link_class": s.get("type"),
        "ppv": round(float(s["ppv"]), 3),
        "fbs": float(s["fbs"]),
        "status": _status(s),
        "ppv_from_gold_standard_floor": bool(s.get("isPPVgoldstandard")),
        "evidence": _llrs(s.get("evidenceLlrs"), EVIDENCE, positive_only=False),
        "source_species": _llrs(s.get("evidenceSpecies"), SPECIES_CODES, positive_only=False),
        "notes": ["Positive LLR supports the link, negative argues against it.",
                  "The API returns only the strongest link class for a pair.",
                  "A direction says nothing about activation or repression."],
    }
    on = _orthology_note(sp)
    if on:
        out["notes"].insert(0, on)
    left = min(TIMEOUT_S, _remaining())
    if details and left < MIN_DETAILS_S:
        out["evidence_details_error"] = (
            "Skipped: FunCoup was too slow to fetch the evidence details in time. The LLRs above are "
            "complete; for PubMed IDs and other details, retry later or open the link on funcoup.org.")
    elif details:
        ia, ib = key.split("|")
        try:
            dd = _json(f"/api/json/linkdetails/{ia}&{ib}&{_q(s['type'])}/", timeout=left, retries=0)
            rows = []
            for ev in dd.get("evidenceDetails", []):
                info = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", str(ev.get("info", "")))).strip()
                if len(info) > DETAIL_CHARS:
                    info = info[:DETAIL_CHARS] + "..."
                rows.append({"evidence": ev.get("type"), "name": EVIDENCE.get(ev.get("type"), ""),
                             "llr": ev.get("llr"), "species": ev.get("species"), "detail": info})
            out["evidence_details"] = rows
        except (FunCoupError, NoLinks) as e:
            out["evidence_details_error"] = str(e)
    out.update(provenance(url))
    return out


# --------------------------------------------------------------------------- enrichment

def _internal_ids(uniprots: List[str], taxid: str) -> Dict[str, str]:
    body = _get(f"/api/tsv/geneQuery/{_q(taxid)}&{_q(','.join(uniprots))}/").decode("utf-8", "replace")
    ids: Dict[str, str] = {}
    for line in body.splitlines():
        f = line.split("\t")
        if len(f) >= 3 and not line.startswith("#") and f[2] in uniprots:
            ids[f[2]] = f[1]
    return ids


def _enrichment(internal: List[str], taxid: str, sp: Dict[str, str], max_pathways: int) -> Dict[str, Any]:
    if sp["origin"] != "Evidence":
        raise FunCoupError("Pathway enrichment exists only for the 23 evidence-based species, not for "
                           f"orthology-transferred {sp['name']}.")
    d = _json(f"/enrichment/{_q(','.join(internal))}&{_q(taxid)}")
    per = d.get("enrichmentsPerSpecies") or []
    if not per:
        raise FunCoupError("FunCoup returned no enrichment block for this species.")
    s = per[0]
    code = s.get("speciesNameShort", "map")
    rows = []
    for r in s.get("pathways", []):
        a, e = r.get("anubix"), r.get("ease")
        a = a if isinstance(a, dict) else None
        e = e if isinstance(e, dict) else None
        rows.append({
            "kegg_id": code + str(r["pathway_id"]), "pathway": r.get("pathway_name"),
            "significant_by": ("both" if a and e else "ANUBIX only" if a else "EASE only"),
            "anubix": ({"fwer": a.get("fwer"), "observed_crosstalk": a.get("observed_crosstalk"),
                        "expected_crosstalk": a.get("expected_crosstalk")} if a else None),
            "ease": {"fwer": e.get("fwer"), "overlap": e.get("overlap")} if e else None,
        })
    out: Dict[str, Any] = {
        "species": s.get("speciesName"), "genes_tested": len(internal),
        "counts": {"significant": len(rows),
                   "both": sum(r["significant_by"] == "both" for r in rows),
                   "anubix": sum(r["anubix"] is not None for r in rows),
                   "ease": sum(r["ease"] is not None for r in rows)},
        "pathways": rows[:max_pathways],
        "methods": ("ANUBIX = network crosstalk between the genes and the pathway (links at the "
                    "server's fixed PPV cutoff, 0.95 per the paper); EASE = gene overlap (Fisher). "
                    "Only pathways with FWER < 0.05 in at least one method are returned. KEGG only."),
    }
    if not rows:
        out["note"] = "No KEGG pathway is significant at FWER < 0.05 with either method."
    else:
        out["note"] = ("Lead with pathways significant by both. ANUBIX-only means network proximity, "
                       "not membership; ANUBIX is permissive on hub-rich gene sets.")
    if len(rows) > max_pathways:
        out["pathways_note"] = f"{len(rows) - max_pathways} more pathways not shown."
    return out


def enrich(genes: Union[str, Sequence[str]], taxid: Union[str, int], max_pathways: int = 60) -> Dict[str, Any]:
    gl, t = split_genes(genes), _taxid(taxid)
    sp = species_info(t)
    if sp["origin"] != "Evidence":
        raise FunCoupError("Pathway enrichment exists only for the 23 evidence-based species, not for "
                           f"orthology-transferred {sp['name']}.")
    uni, mapped, missing = _resolve_for_query(gl, t)
    ids = _internal_ids(uni, t)
    lost = [u for u in uni if u not in ids]
    if not ids:
        raise FunCoupError("None of the genes could be mapped to FunCoup internal IDs for enrichment.")
    out = {"query": {"resolved": mapped, "not_found": missing + lost},
           **_enrichment(list(ids.values()), t, sp, max(1, int(max_pathways)))}
    url = f"{BASE}/enrichment/{','.join(ids.values())}&{t}"
    out.update(provenance(url))
    return out


# --------------------------------------------------------------------------- CLI

def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="FunCoup 6 client (prints JSON). Calls take 15-100 s.")
    sub = p.add_subparsers(dest="cmd", required=True)
    sp = sub.add_parser("species")
    sp.add_argument("name", nargs="*")
    sp = sub.add_parser("resolve")
    sp.add_argument("genes", nargs="+")
    sp.add_argument("-s", "--species", required=True)
    sp = sub.add_parser("network")
    sp.add_argument("genes", nargs="+")
    sp.add_argument("-s", "--species", required=True)
    sp.add_argument("--conf", type=float, default=0.95)
    sp.add_argument("--depth", type=int, default=1)
    sp.add_argument("--nodes", type=int, default=15)
    sp.add_argument("--algo", default="group", choices=ALGORITHMS)
    sp.add_argument("--no-common", action="store_true")
    sp.add_argument("--grg", type=float, default=1.0)
    sp.add_argument("--maxlink-p", type=float, default=0.05)
    sp.add_argument("--connectors", type=int, default=2)
    sp.add_argument("--compare", default="")
    sp.add_argument("--transferred-evidence", action="store_true")
    sp.add_argument("--align-orthologs", action="store_true")
    sp.add_argument("--tissue")
    sp.add_argument("--enrich", action="store_true")
    sp.add_argument("--top", type=int, default=60)
    sp = sub.add_parser("link")
    sp.add_argument("gene_a")
    sp.add_argument("gene_b")
    sp.add_argument("-s", "--species", required=True)
    sp.add_argument("--details", action="store_true")
    sp = sub.add_parser("enrich")
    sp.add_argument("genes", nargs="+")
    sp.add_argument("-s", "--species", required=True)
    sp.add_argument("--top", type=int, default=60)
    a = p.parse_args(argv)
    _local.deadline = time.monotonic() + CALL_BUDGET_S  # stays under a 600 s shell timeout

    try:
        if a.cmd == "species":
            res: Any = species(" ".join(a.name) or None)
        elif a.cmd == "resolve":
            res = resolve(a.genes, a.species)
        elif a.cmd == "network":
            res = network(a.genes, a.species, a.conf, a.depth, a.nodes, a.algo, not a.no_common, a.grg,
                          a.maxlink_p, a.connectors, a.compare, not a.transferred_evidence,
                          a.align_orthologs, a.tissue, a.enrich, a.top)
        elif a.cmd == "link":
            res = link(a.gene_a, a.gene_b, a.species, a.details)
        else:
            res = enrich(a.genes, a.species, a.top)
    except FunCoupError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    print(json.dumps(res, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

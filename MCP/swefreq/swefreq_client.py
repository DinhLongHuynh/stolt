"""Small client for the public SweFreq API (https://swefreq.nbis.se).

Standard library only. Used by server.py; also runs as a CLI:

    python3 swefreq_client.py datasets
    python3 swefreq_client.py search TP53 [--dataset ACpop]
    python3 swefreq_client.py variant rs1042522
    python3 swefreq_client.py gene TP53 --coding
    python3 swefreq_client.py liftover 17 7676154

Every result carries the cohort, the data release and the genome build,
so whoever reads it can cite where a number came from.
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

BASE = "https://swefreq.nbis.se/api/dataset"
ENSEMBL_38 = "https://rest.ensembl.org"
ENSEMBL_37 = "https://grch37.rest.ensembl.org"
BUILD = "GRCh37"
QUERYABLE = ("SweGen", "ACpop")  # GoS has no browser/API access
USER_AGENT = "swefreq-agent-toolkit/0.1"

# Consequences worth showing when someone asks for the "coding" variants of a gene.
CODING = {
    "missense", "synonymous", "stop gained", "stop lost", "start lost",
    "frameshift", "inframe insertion", "inframe deletion",
    "splice acceptor", "splice donor", "splice region",
}


class SweFreqError(Exception):
    pass


# --------------------------------------------------------------------------- HTTP

def _get(url: str, timeout: float = 30) -> Optional[Any]:
    """GET JSON. Returns None on 404, raises SweFreqError on other failures."""
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        raise SweFreqError(f"HTTP {e.code} for {url}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        host = urllib.parse.urlparse(url).hostname
        hint = ""
        if "403" in str(e) or "proxy" in str(e).lower() or "Tunnel" in str(e):
            hint = (f" The network blocked {host}. If running in a sandbox (e.g. claude.ai), add "
                    "swefreq.nbis.se, rest.ensembl.org and grch37.rest.ensembl.org to the "
                    "allowed domains (claude.ai: Settings > Capabilities).")
        raise SweFreqError(f"Could not reach {url}: {e}.{hint}") from e


def _api(dataset: str, path: str) -> Optional[Any]:
    _check_dataset(dataset)
    return _get(f"{BASE}/{dataset}/{path}")


def _check_dataset(dataset: str) -> None:
    if dataset not in QUERYABLE:
        raise SweFreqError(
            f"Dataset '{dataset}' cannot be queried. Use one of {QUERYABLE}. "
            "Genome of Sweden (GoS) has no browser or API access."
        )


def _q(term: str) -> str:
    return urllib.parse.quote(term.strip(), safe="")


# --------------------------------------------------------------------------- helpers

_releases: Dict[str, str] = {}


def current_release(dataset: str) -> str:
    if dataset not in _releases:
        data = _api(dataset, "versions") or {"data": []}
        cur = [v["name"] for v in data["data"] if v.get("current")]
        _releases[dataset] = cur[0] if cur else "unknown"
    return _releases[dataset]


def source(dataset: str) -> Dict[str, str]:
    return {"cohort": dataset, "release": current_release(dataset), "build": BUILD}


_VARIANT_RE = re.compile(
    r"^(?:chr)?([0-9]{1,2}|X|Y|MT?)[-:_ ]([0-9]+)[-:_ ]?([ACGTN]+)[->/:_ ]([ACGTN]+)$",
    re.IGNORECASE,
)


def normalise_variant_id(text: str) -> Optional[str]:
    """'chr17:7579472:G>C', '17-7579472-G-C', '17_7579472_G/C' -> '17-7579472-G-C'."""
    m = _VARIANT_RE.match(text.strip())
    if not m:
        return None
    chrom, pos, ref, alt = m.groups()
    chrom = chrom.upper()
    if chrom == "M":
        chrom = "MT"
    return f"{chrom}-{pos}-{ref.upper()}-{alt.upper()}"


# --------------------------------------------------------------------------- API calls

def datasets() -> List[Dict[str, Any]]:
    """All SweFreq datasets with size, sequencing and current release."""
    rows = []
    for d in (_get(BASE) or {"data": []})["data"]:
        v = d.get("version") or {}
        rows.append({
            "dataset": d["shortName"],
            "name": d["fullName"],
            "individuals": d.get("datasetSize"),
            "sequencing": " / ".join(x for x in (d.get("seqType"), d.get("seqTech")) if x),
            "release": v.get("version"),
            "queryable": d["shortName"] in QUERYABLE and bool(d.get("browserUri")),
            "doi": v.get("refDoi"),
        })
    return rows


def search(term: str, dataset: str = "SweGen") -> Dict[str, Any]:
    """Resolve a gene symbol, rsID, Ensembl ID or variant to what SweFreq knows.

    Adds a 'warning' when the hit should not be trusted as-is.
    """
    res = _api(dataset, f"browser/search/{_q(term)}") or {}
    kind, value = res.get("type"), res.get("value")
    out: Dict[str, Any] = {"query": term, "type": kind, "value": value, **source(dataset)}

    if kind == "not_found":
        hint = "Nothing matched."
        if term.lower().startswith("rs") and dataset == "ACpop":
            hint += " ACpop has no rsIDs: resolve the rsID in SweGen, then query ACpop by chrom-pos-ref-alt."
        elif normalise_variant_id(term):
            hint += f" SweFreq uses {BUILD}. If these are GRCh38 coordinates, lift them over first."
        out["warning"] = hint
    elif kind == "region":
        out["warning"] = (
            "Search fell back to a genomic region, not a gene or variant. "
            "Usually this means the term was not recognised. Do not report this as a match."
        )
    elif kind == "gene":
        gene = (_api(dataset, f"browser/gene/{value}") or {}).get("gene", {})
        out["gene_symbol"] = gene.get("name")
        if gene.get("name") and gene["name"].upper() != term.strip().upper() and not term.upper().startswith("ENSG"):
            out["warning"] = (
                f"'{term}' resolved to {gene['name']} ({value}), probably via an alias. "
                "Check this is the gene you meant."
            )
    return out


def _resolve_variant_id(query: str, dataset: str) -> Dict[str, Any]:
    """Turn an rsID / variant string into chrom-pos-ref-alt, with notes on how."""
    vid = normalise_variant_id(query)
    if vid:
        return {"variant_id": vid, "notes": []}

    if not query.lower().startswith("rs"):
        raise SweFreqError(f"'{query}' is not an rsID or chrom-pos-ref-alt variant.")

    # rsIDs are only annotated in SweGen, so resolve there whatever the target cohort is.
    hit = search(query, "SweGen")
    if hit["type"] == "variant":
        notes = [] if dataset == "SweGen" else [f"{query} resolved via SweGen (ACpop has no rsIDs)."]
        return {"variant_id": hit["value"], "notes": notes}

    # Not in SweGen under this rsID: ask Ensembl (GRCh37) where it sits.
    ens = _get(f"{ENSEMBL_37}/variation/human/{_q(query)}?content-type=application/json")
    for m in (ens or {}).get("mappings", []):
        if m.get("assembly_name") != BUILD:
            continue
        chrom, start, end = m["seq_region_name"], m["start"], m["end"]
        ref, *alts = m["allele_string"].split("/")
        snv = start == end and len(ref) == 1 and all(len(a) == 1 for a in alts)
        return {
            "candidates": [f"{chrom}-{start}-{ref}-{a}" for a in alts] if snv else [],
            "locus": {"chrom": chrom, "start": start, "end": end, "alleles": m["allele_string"]},
            "notes": [f"{query} not found under that rsID in SweGen; Ensembl {BUILD} places it at "
                      f"{chrom}:{start}-{end} ({m['allele_string']})."],
        }
    raise SweFreqError(f"{query} not found in SweGen, and Ensembl {BUILD} has no position for it.")


def _variants_near(dataset: str, chrom: str, start: int, end: int, pad: int = 10) -> List[Dict[str, Any]]:
    """What SweFreq has around a locus. Catches rsID mismatches and indels written differently."""
    rows = (_api(dataset, f"browser/variants/region/{chrom}-{start - pad}-{end + pad}") or {}).get("variants", [])
    return [
        {
            "variant_id": r["variantId"],
            "rsid": r.get("rsid"),
            "consequence": r.get("majorConsequence"),
            "hgvsc": r.get("HGVSc") or None,
            "hgvsp": r.get("HGVSp") or None,
            "allele_count": r["alleleCount"],
            "allele_number": r["alleleNum"],
            "allele_freq": r["alleleFreq"],
            "filter": r["filter"],
        }
        for r in rows
    ]


def variant(query: str, dataset: str = "SweGen") -> Dict[str, Any]:
    """Frequency of one variant (rsID or chrom-pos-ref-alt in GRCh37), with counts.

    Also returns the same variant in every queryable cohort when SweFreq has it.
    """
    resolved = _resolve_variant_id(query, dataset)
    candidates = resolved["candidates"] if "candidates" in resolved else [resolved["variant_id"]]
    notes = list(resolved["notes"])

    data = None
    for vid in candidates:
        data = _api(dataset, f"browser/variant/{vid}")
        if data:
            break
    if not data:
        out: Dict[str, Any] = {
            "query": query,
            "found": False,
            **source(dataset),
            "notes": notes,
        }
        if candidates:
            out["variant_id"] = candidates[0] if len(candidates) == 1 else candidates
        locus = resolved.get("locus")
        if locus is None and candidates:
            chrom, pos = candidates[0].split("-")[:2]
            locus = {"chrom": chrom, "start": int(pos), "end": int(pos)}
        nearby = _variants_near(dataset, locus["chrom"], locus["start"], locus["end"]) if locus else []
        if nearby:
            out["variants_nearby"] = nearby
            out["notes"].append(
                f"No exact match, but {dataset} has variants within 10 bp. SweFreq may list the same "
                "change under another rsID or write an indel differently: compare HGVS (hgvsc/hgvsp) "
                "and, if one matches, query it by its variant_id. Otherwise ignore them."
            )
        else:
            out["notes"].append(
                f"Nothing at or near this position in {dataset}. Absence can mean the variant is very "
                f"rare in this cohort, failed QC, or the coordinates are not {BUILD}."
            )
        if "locus" not in resolved:  # the user gave coordinates, not an rsID
            out["notes"].append(
                f"SweFreq uses {BUILD}. If these coordinates are GRCh38, lift them over first; "
                "a GRCh38 position usually points somewhere else in GRCh37."
            )
        return out

    v = data["variant"]
    canonical = _canonical_annotation(v)
    homs = v["popFreq"]["datasets"].get(dataset, {}).get("homs")

    result: Dict[str, Any] = {
        "query": query,
        "found": True,
        "variant_id": v["variantId"],
        "rsid": v.get("rsid") or _rsid_from_swegen(v["variantId"], dataset),
        "filter": v["filter"],
        "allele_count": v["alleleCount"],
        "allele_number": v["alleleNum"],
        "allele_freq": v["alleleFreq"],
        # SweFreq counts homozygous *alleles* (2 per person); convert to individuals.
        "homozygous_individuals": None if dataset == "ACpop" or homs is None else homs // 2,
        "gene": canonical.get("gene"),
        "consequence": canonical.get("consequence"),
        "hgvsp": canonical.get("hgvsp"),
        **source(dataset),
        "notes": notes,
    }
    if v["filter"] != "PASS":
        result["notes"].append(f"Variant did not pass QC (filter={v['filter']}). Say so if you report it.")
    if dataset == "ACpop":
        result["notes"].append("ACpop does not report homozygote counts (API returns 0).")

    # Same variant in the other cohorts, each with its own release.
    others = {}
    for name, f in v["popFreq"]["datasets"].items():
        if name == dataset or name not in QUERYABLE:
            continue
        # popFreq has no filter status, so fetch the cohort's own record for it.
        own = (_api(name, f"browser/variant/{v['variantId']}") or {}).get("variant", {})
        others[name] = {
            "allele_count": f["acs"],
            "allele_number": f["ans"],
            "allele_freq": f["freq"],
            "filter": own.get("filter"),
            "homozygous_individuals": None if name == "ACpop" else (f.get("homs") or 0) // 2,
            "release": current_release(name),
        }
    if others:
        result["other_cohorts"] = others
        result["cohort_comparison"] = [
            _compare(dataset, v["alleleCount"], v["alleleNum"], name, o["allele_count"], o["allele_number"])
            for name, o in others.items()
        ]
    return result


def _compare(name1: str, ac1: int, an1: int, name2: str, ac2: int, an2: int) -> Dict[str, Any]:
    """Two-proportion z-test on allele counts (rough: treats alleles as independent)."""
    p1, p2 = ac1 / an1, ac2 / an2
    pooled = (ac1 + ac2) / (an1 + an2)
    se = math.sqrt(pooled * (1 - pooled) * (1 / an1 + 1 / an2)) if 0 < pooled < 1 else 0
    z = (p1 - p2) / se if se else 0.0
    p = math.erfc(abs(z) / math.sqrt(2))
    return {
        "cohorts": f"{name1} vs {name2}",
        "af_difference": round(p1 - p2, 4),
        "z": round(z, 2),
        "p_value": float(f"{p:.2g}"),
        "verdict": "differ (p < 0.05)" if p < 0.05 else "no detectable difference (p >= 0.05)",
        "note": "Allele-level two-proportion z-test. Rough: treats the two alleles in a person "
                "as independent and ignores sampling design.",
    }


def _canonical_annotation(v: Dict[str, Any]) -> Dict[str, Any]:
    first = None
    for consequence, ann in (v.get("annotations") or {}).items():
        for t in ann.get("transcripts", []):
            row = {
                "gene": ann.get("gene", {}).get("name"),
                "consequence": consequence,
                "transcript": t.get("id"),
                "hgvsp": t.get("modification"),
            }
            if t.get("canonical") == "YES":
                return row
            first = first or row
    return first or {}


def _rsid_from_swegen(vid: str, dataset: str) -> Optional[str]:
    if dataset == "SweGen":
        return None
    sg = _api("SweGen", f"browser/variant/{vid}")
    return (sg or {}).get("variant", {}).get("rsid")


def gene(
    symbol_or_id: str,
    dataset: str = "SweGen",
    coding_only: bool = False,
    pass_only: bool = True,
    limit: int = 50,
) -> Dict[str, Any]:
    """Gene info plus its variants, sorted by allele frequency (highest first)."""
    if symbol_or_id.upper().startswith("ENSG"):
        ensg, warning = symbol_or_id.upper(), None
    else:
        hit = search(symbol_or_id, dataset)
        if hit["type"] != "gene":
            raise SweFreqError(f"'{symbol_or_id}' is not a gene in {dataset} (search type: {hit['type']}).")
        ensg, warning = hit["value"], hit.get("warning")

    info = (_api(dataset, f"browser/gene/{ensg}") or {}).get("gene")
    if not info:
        raise SweFreqError(f"Gene {ensg} not found in {dataset}.")
    rows = (_api(dataset, f"browser/variants/gene/{ensg}") or {}).get("variants", [])

    total = len(rows)
    non_pass = sum(1 for r in rows if r["filter"] != "PASS")
    if pass_only:
        rows = [r for r in rows if r["filter"] == "PASS"]
    if coding_only:
        rows = [r for r in rows if r["majorConsequence"] in CODING]
    rows.sort(key=lambda r: r["alleleFreq"] or 0, reverse=True)

    out = {
        "gene": info["name"],
        "gene_id": ensg,
        "location": f"{info['chrom']}:{info['start']}-{info['stop']}",
        "strand": info["strand"],
        "canonical_transcript": info.get("canonicalTranscript"),
        **source(dataset),
        "variants_total": total,
        "variants_non_pass": non_pass,
        "filters_applied": {"pass_only": pass_only, "coding_only": coding_only},
        "variants_shown": min(limit, len(rows)),
        "variants_matching": len(rows),
        "variants": [
            {
                "variant_id": r["variantId"],
                "rsid": r.get("rsid"),
                "consequence": r["majorConsequence"],
                "hgvsc": r.get("HGVSc") or None,
                "hgvsp": r.get("HGVSp") or None,
                "allele_count": r["alleleCount"],
                "allele_number": r["alleleNum"],
                "allele_freq": r["alleleFreq"],
                "homozygous_individuals": None if dataset == "ACpop" else (r.get("homCount") or 0) // 2,
                "filter": r["filter"],
            }
            for r in rows[:limit]
        ],
    }
    if info["strand"] == "-":
        out["strand_note"] = (
            "Gene is on the minus strand: genomic ref/alt are the reverse complement of the "
            "coding (c.) alleles, e.g. genomic G>C = c.C>G."
        )
    if warning:
        out["warning"] = warning
    return out


def liftover(chrom: str, pos: int, from_build: str = "GRCh38") -> Dict[str, Any]:
    """Convert a single position between GRCh38 and GRCh37 using Ensembl REST."""
    from_build = from_build.upper().replace("HG38", "GRCH38").replace("HG19", "GRCH37")
    from_build = "GRCh38" if "38" in from_build else "GRCh37"
    to_build = "GRCh37" if from_build == "GRCh38" else "GRCh38"
    chrom = re.sub("^CHR", "", str(chrom).upper())
    url = f"{ENSEMBL_38}/map/human/{from_build}/{chrom}:{pos}..{pos}:1/{to_build}?content-type=application/json"
    maps = (_get(url) or {}).get("mappings", [])
    if not maps:
        return {"from": f"{from_build} {chrom}:{pos}", "mapped": None,
                "note": "No mapping found (position may not exist in the other build)."}
    m = maps[0]["mapped"]
    return {
        "from": f"{from_build} {chrom}:{pos}",
        "to": f"{to_build} {m['seq_region_name']}:{m['start']}",
        "chrom": m["seq_region_name"],
        "pos": m["start"],
        "strand": m["strand"],
        "note": "Converted with Ensembl REST /map. Say in your answer that coordinates were converted.",
    }


# --------------------------------------------------------------------------- CLI

def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Query the SweFreq API (GRCh37).")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("datasets", help="list cohorts and releases")

    s = sub.add_parser("search", help="resolve a gene, rsID or variant")
    s.add_argument("term")
    s.add_argument("--dataset", default="SweGen")

    v = sub.add_parser("variant", help="frequency of an rsID or chrom-pos-ref-alt")
    v.add_argument("query")
    v.add_argument("--dataset", default="SweGen")

    g = sub.add_parser("gene", help="variants in a gene")
    g.add_argument("gene")
    g.add_argument("--dataset", default="SweGen")
    g.add_argument("--coding", action="store_true", help="coding/splice variants only")
    g.add_argument("--include-filtered", action="store_true", help="keep non-PASS variants")
    g.add_argument("--limit", type=int, default=20)

    lo = sub.add_parser("liftover", help="convert a position GRCh38 -> GRCh37")
    lo.add_argument("chrom")
    lo.add_argument("pos", type=int)
    lo.add_argument("--from-build", default="GRCh38")

    a = p.parse_args(argv)
    try:
        if a.cmd == "datasets":
            out: Any = datasets()
        elif a.cmd == "search":
            out = search(a.term, a.dataset)
        elif a.cmd == "variant":
            out = variant(a.query, a.dataset)
        elif a.cmd == "gene":
            out = gene(a.gene, a.dataset, a.coding, not a.include_filtered, a.limit)
        else:
            out = liftover(a.chrom, a.pos, a.from_build)
    except SweFreqError as e:
        print(json.dumps({"error": str(e)}), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

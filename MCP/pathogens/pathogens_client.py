"""Small client for the data behind the Swedish Pathogens Portal (https://www.pathogens.se).

The portal itself has no API. Its data come from:
  - EBI Search's ENA pathogen indexes, filtered to Sweden (the portal's "Genomic data" page)
  - the SLU wastewater surveillance dataset (weekly CSV linked from the dashboard)
  - CSV files behind the other dashboards (listed in each page's schema.org JSON-LD)
  - Europe PMC (the portal's per-pathogen publication lists)

Standard library only. Used by server.py; also runs as a CLI:

    python3 pathogens_client.py resolve mpox
    python3 pathogens_client.py genomic Campylobacter
    python3 pathogens_client.py genomic "Escherichia coli" --data-type samples --breakdown collection_year
    python3 pathogens_client.py records "Listeria monocytogenes" --data-type assemblies --limit 5
    python3 pathogens_client.py wastewater --target influenza-a --weeks 6
    python3 pathogens_client.py wastewater --city Uppsala --weeks 4
    python3 pathogens_client.py datasets
    python3 pathogens_client.py dataset vaccines --limit 5
    python3 pathogens_client.py publications Campylobacter --limit 5

Every result carries its source, query and a link, so whoever reads it can check and cite it.
"""

from __future__ import annotations

import argparse
import csv
import datetime as _dt
import html
import io
import json
import re
import statistics
import sys
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

PORTAL = "https://www.pathogens.se"
EBI_SEARCH = "https://www.ebi.ac.uk/ebisearch/ws/rest"
ENA_TAXONOMY = "https://www.ebi.ac.uk/ena/taxonomy/rest"
ENA_VIEW = "https://www.ebi.ac.uk/ena/browser/view/"
EUROPE_PMC = "https://www.ebi.ac.uk/europepmc/webservices/rest/search"
WASTEWATER_PAGE = f"{PORTAL}/dashboards/slu-wastewater/"
WASTEWATER_DOI = "https://doi.org/10.17044/scilifelab.14256317"
USER_AGENT = "pathogens-agent-toolkit/0.1"
HOSTS = ("www.pathogens.se", "www.ebi.ac.uk")

# Same base query as the portal's Genomic data page: pathogen records from Sweden.
SWEDEN = '(country:"Sweden")'
BASE_QUERY = f"{SWEDEN} AND tag:pathogen"
SARS_COV_2 = "2697049"

# Data type -> (EBI Search domain, label, fields to return). Mirrors the portal's tabs.
DATA_TYPES: Dict[str, tuple] = {
    "sequences": ("embl-pathogen", "Sequences",
                  ["acc", "scientific_name", "TAXON", "description", "collection_date", "host", "strain"]),
    "analyses": ("sra-analysis", "Analyses",
                 ["acc", "scientific_name", "TAXON", "analysis_type", "collection_date", "host", "center_name"]),
    "raw_reads": ("sra-experiment", "Raw reads",
                  ["acc", "scientific_name", "TAXON", "collection_date", "host", "instrument_platform",
                   "library_strategy", "center_name", "first_public_date"]),
    "samples": ("sra-sample", "Samples",
                ["acc", "scientific_name", "TAXON", "collection_date", "host", "region", "center_name",
                 "first_public_date"]),
    "assemblies": ("genome_assembly", "Assemblies",
                   ["acc", "scientific_name", "TAXON", "description", "assembly_level", "collection_date", "host"]),
}

# Breakdown name -> EBI Search facet field.
BREAKDOWNS = {
    "taxon": "TAXON",
    "collection_year": "collection_date",
    "first_public_year": "first_public_date",
    "host": "host",
    "region": "region",
    "center": "center_name",
    "platform": "instrument_platform",
    "library_strategy": "library_strategy",
    "analysis_type": "analysis_type",
    "classification": "classification",
}

# Wastewater targets as they appear in the CSV, with accepted spellings.
WW_TARGETS = {
    "SARS CoV-2": ("sars-cov-2", "sarscov2", "sars cov-2", "sars-cov2", "covid", "covid-19", "coronavirus"),
    "Influenza A virus": ("influenza-a", "influenza a", "flu a", "infa", "influensa a"),
    "Influenza B virus": ("influenza-b", "influenza b", "flu b", "infb", "influensa b"),
    "RSV": ("rsv", "respiratory syncytial virus"),
    "Norovirus GII": ("norovirus", "norovirus gii", "noro", "calicivirus", "vinterkräksjuka"),
    "PMMoV": ("pmmov", "pepper mild mottle virus"),
}


# Clinical / everyday names that ENA taxonomy does not resolve (or resolves wrongly).
# Value: (scientific name, note). A note marks names that are a phenotype, not a taxon.
ALIASES = {
    "mrsa": ("Staphylococcus aureus", "MRSA is a resistance phenotype, not a taxon: ENA counts cover all "
             "S. aureus, resistant or not."),
    "esbl": ("Escherichia coli", "ESBL is a resistance phenotype found in several species; counted E. coli only."),
    "ehec": ("Escherichia coli", "EHEC/STEC are E. coli pathotypes: counts cover all E. coli."),
    "stec": ("Escherichia coli", "EHEC/STEC are E. coli pathotypes: counts cover all E. coli."),
    "tuberculosis": ("Mycobacterium tuberculosis", None),
    "tb": ("Mycobacterium tuberculosis", None),
    "covid": ("Severe acute respiratory syndrome coronavirus 2", None),
    "covid-19": ("Severe acute respiratory syndrome coronavirus 2", None),
    "flu": ("Influenza A virus", "Influenza B is a separate taxon; query it too."),
    "influenza": ("Influenza A virus", "Influenza B is a separate taxon; query it too."),
    "gonorrhoea": ("Neisseria gonorrhoeae", None),
    "gonorrhea": ("Neisseria gonorrhoeae", None),
    "chlamydia": ("Chlamydia trachomatis", None),
    "syphilis": ("Treponema pallidum", None),
    "hepatitis a": ("Hepatovirus A", None),
    "hepatitis b": ("Hepatitis B virus", None),
    "hepatitis c": ("Orthohepacivirus hominis", None),
    "c. difficile": ("Clostridioides difficile", None),
    "pneumococcus": ("Streptococcus pneumoniae", None),
    "malaria": ("Plasmodium falciparum", "Other Plasmodium species also cause malaria."),
    "whooping cough": ("Bordetella pertussis", None),
    "kikhosta": ("Bordetella pertussis", None),
    "giardia": ("Giardia duodenalis", None),
}


class PathogensError(Exception):
    pass


# --------------------------------------------------------------------------- HTTP

def _fetch(url: str, timeout: float = 60) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.read().decode("utf-8-sig")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8")[:300]
        except Exception:
            pass
        raise PathogensError(f"HTTP {e.code} for {url}" + (f": {body}" if body else "")) from e
    except (urllib.error.URLError, TimeoutError) as e:
        host = urllib.parse.urlparse(url).hostname
        hint = ""
        if "403" in str(e) or "proxy" in str(e).lower() or "Tunnel" in str(e):
            hint = (f" The network blocked {host}. If running in a sandbox (e.g. claude.ai), allow "
                    f"{', '.join(HOSTS)}.")
        raise PathogensError(f"Could not reach {url}: {e}.{hint}") from e


def _json(url: str) -> Any:
    return json.loads(_fetch(url))


def _url(base: str, params: Dict[str, Any]) -> str:
    return base + "?" + urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})


def _fold(s: str) -> str:
    """'Göteborg' -> 'goteborg' (the wastewater CSV and ENA regions drop å/ä/ö)."""
    return unicodedata.normalize("NFKD", s).encode("ascii", "ignore").decode().lower().strip()


# --------------------------------------------------------------------------- pathogen names

def resolve_pathogen(name: str) -> Dict[str, Any]:
    """Match a pathogen name (scientific or common, e.g. 'mpox', 'SARS-CoV-2') or an NCBI
    taxon ID to the ENA/NCBI taxonomy."""
    q = name.strip()
    hits: List[Dict[str, Any]] = []
    how = None
    alias_note = None
    if q.lower() in ALIASES:
        q, alias_note = ALIASES[q.lower()]
    if q.isdigit():
        try:
            hits, how = [_json(f"{ENA_TAXONOMY}/tax-id/{q}")], "tax-id"
        except PathogensError:
            hits = []
    else:
        for kind in ("scientific-name", "any-name"):  # suggest-for-search is too loose (MRSA -> a fish)
            try:
                hits = _json(f"{ENA_TAXONOMY}/{kind}/{urllib.parse.quote(q)}") or []
            except PathogensError:
                hits = []
            if hits:
                how = kind
                break
    if not hits:
        return {"query": name, "found": False,
                "warnings": [f"No taxon called '{name}' in ENA/NCBI taxonomy. Try the scientific name "
                             "(e.g. 'Mycobacterium tuberculosis', 'Staphylococcus aureus' for MRSA)."]}
    t = hits[0]
    warnings = []
    if q != name.strip():
        warnings.append(f"'{name}' was read as {q}." + (f" {alias_note}" if alias_note else ""))
    if how == "any-name" and _fold(t.get("scientificName", "")) != _fold(q):
        warnings.append(f"'{name}' matched as a common name or synonym of {t['scientificName']}.")
    if len(hits) > 1:
        warnings.append(f"{len(hits)} taxa match; using the first. Others: "
                        f"{[(h.get('taxId'), h.get('scientificName')) for h in hits[1:5]]}")
    return {
        "query": name,
        "found": True,
        "taxon_id": str(t.get("taxId")),
        "scientific_name": t.get("scientificName"),
        "rank": t.get("rank"),
        "lineage": (t.get("lineage") or "").strip("; ") or None,
        "warnings": warnings,
    }


def _pathogen_clause(pathogen: Optional[str]) -> tuple:
    """Query clause for a pathogen. Names match as a phrase on scientific_name, which
    includes strains, serovars and (for a genus) all its species; this equals ENA's
    tax_tree() count in tests. A numeric ID matches that taxon only."""
    if not pathogen:
        return "", None
    p = pathogen.strip()
    if p.isdigit():
        return f"TAXON:{p}", {"taxon_id": p, "match": "exact taxon ID only (no subspecies/strains)"}
    t = resolve_pathogen(p)
    if not t["found"]:
        raise PathogensError(t["warnings"][0])
    sci = t["scientific_name"].replace('"', '\\"')
    return f'scientific_name:"{sci}"', t


# --------------------------------------------------------------------------- genomic data (ENA)

def _domain(data_type: str, taxon: Optional[Dict[str, Any]]) -> tuple:
    if data_type not in DATA_TYPES:
        raise PathogensError(f"Unknown data_type '{data_type}'. Use one of {list(DATA_TYPES)}.")
    domain, label, fields = DATA_TYPES[data_type]
    # ENA keeps SARS-CoV-2 sequences in a separate index, not embl-pathogen.
    if data_type == "sequences" and taxon and taxon.get("taxon_id") == SARS_COV_2:
        domain = "embl-covid19"
    return domain, label, fields


def _query(clause: str, year_from: Optional[int], year_to: Optional[int]) -> str:
    q = BASE_QUERY
    if clause:
        q += f" AND {clause}"
    if year_from is not None or year_to is not None:
        lo = f"{year_from}0101" if year_from is not None else "*"
        hi = f"{year_to}1231" if year_to is not None else "*"
        q += f" AND collection_date:[{lo} TO {hi}]"
    return q


def _ebi(domain: str, **params: Any) -> Dict[str, Any]:
    return _json(_url(f"{EBI_SEARCH}/{domain}", {"format": "JSON", **params}))


def count_genomic_data(
    pathogen: Optional[str] = None,
    data_type: Optional[str] = None,
    breakdown: Optional[str] = None,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    limit: int = 20,
) -> Dict[str, Any]:
    """How many public ENA records of Swedish pathogens exist, per data type, optionally
    broken down (by taxon, collection year, host, region, centre, platform, ...)."""
    clause, taxon = _pathogen_clause(pathogen)
    query = _query(clause, year_from, year_to)
    notes: List[str] = []
    if taxon and taxon.get("warnings"):
        notes += taxon["warnings"]

    if breakdown and not data_type:
        data_type = "samples"
        notes.append("No data_type given for the breakdown; used 'samples'.")
    types = [data_type] if data_type else list(DATA_TYPES)

    counts: Dict[str, Any] = {}
    out: Dict[str, Any] = {}
    for dt in types:
        domain, label, _ = _domain(dt, taxon)
        params: Dict[str, Any] = {"query": query, "size": 0}
        field = None
        if breakdown:
            if breakdown not in BREAKDOWNS:
                raise PathogensError(f"Unknown breakdown '{breakdown}'. Use one of {list(BREAKDOWNS)}.")
            field = BREAKDOWNS[breakdown]
            params.update({"facetfields": field, "facetcount": 1000 if field.endswith("_date") else limit})
        r = _ebi(domain, **params)
        counts[dt] = r.get("hitCount", 0)
        if field:
            facet = next((f for f in r.get("facets") or [] if f.get("id") == field), None)
            if facet is None:
                notes.append(f"Breakdown '{breakdown}' is not available for {label}.")
            else:
                values = [{"value": v["label"], "count": v["count"],
                           **({"taxon_id": v["value"]} if field == "TAXON" else {})}
                          for v in facet.get("facetValues", [])]
                if field.endswith("_date"):
                    values.sort(key=lambda v: v["value"])
                    missing = counts[dt] - sum(v["count"] for v in values)
                    out["breakdown"] = {"by": breakdown, "values": values, "not_supplied": missing}
                    if missing:
                        notes.append(f"{missing} of {counts[dt]} records have no {field.replace('_', ' ')}.")
                    if field == "collection_date":
                        notes.append("Data are often made public years after collection, so the most recent "
                                     "collection years are far from complete. Not a trend.")
                else:
                    out["breakdown"] = {"by": breakdown, "values": values[:limit]}
                    if field in ("host", "region"):
                        notes.append(f"'{breakdown}' is free text from submitters: the same thing can appear "
                                     "under several spellings (e.g. 'mallard' and 'Anas platyrhynchos'; "
                                     "'Stockholm' and 'Stockholms Lan'). Merge before comparing.")

    if taxon and taxon.get("taxon_id") == SARS_COV_2:
        notes.append("Swedish SARS-CoV-2 genomes were mainly shared via GISAID, not ENA, so ENA counts "
                     "are a small fraction of what was sequenced. SARS-CoV-2 sequences sit in ENA's "
                     "separate COVID-19 index (used automatically).")
    notes.append("Counts are public ENA records whose country field says Sweden (tag:pathogen), as on "
                 "the portal's Genomic data page. Records without a country, or submitted under "
                 "another country, are not included. One isolate can appear as a sample, a read set, "
                 "an assembly and sequences: do not add the data types together.")
    out = {"pathogen": taxon, "counts": counts, **out, "notes": notes,
           "source": "ENA via EBI Search (as used by the Swedish Pathogens Portal)",
           "query": query, "retrieved": _dt.date.today().isoformat()}
    return out


def search_genomic_records(
    pathogen: Optional[str] = None,
    data_type: str = "samples",
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    sort: str = "newest_collected",
    limit: int = 10,
) -> Dict[str, Any]:
    """Individual ENA records (Swedish pathogens) with accession links."""
    clause, taxon = _pathogen_clause(pathogen)
    domain, label, fields = _domain(data_type, taxon)
    sorts = {"newest_collected": "collection_date:descending",
             "oldest_collected": "collection_date:ascending",
             "newest_public": "first_public_date:descending"}
    if sort not in sorts:
        raise PathogensError(f"sort must be one of {list(sorts)}.")
    if sort == "newest_public" and "first_public_date" not in fields:
        raise PathogensError(f"{label} cannot be sorted by first public date; use newest_collected.")
    query = _query(clause, year_from, year_to)
    r = _ebi(domain, query=query, size=max(1, min(limit, 100)), fields=",".join(fields), sort=sorts[sort])
    records = []
    for e in r.get("entries") or []:
        f = e.get("fields") or {}
        rec = {k: (", ".join(v) if isinstance(v, list) else v) or None for k, v in f.items()}
        for k in ("collection_date", "first_public_date"):
            if rec.get(k) and re.fullmatch(r"\d{8}", rec[k]):
                rec[k] = f"{rec[k][:4]}-{rec[k][4:6]}-{rec[k][6:]}"
        rec["url"] = ENA_VIEW + e.get("acc", e.get("id", ""))
        records.append(rec)
    return {"data_type": label, "pathogen": taxon, "total": r.get("hitCount", 0), "returned": len(records),
            "records": records,
            "notes": ["Records without a collection date sort last when sorting by collection date."],
            "source": "ENA via EBI Search", "query": query, "retrieved": _dt.date.today().isoformat()}


# --------------------------------------------------------------------------- dashboards / datasets

def _jsonld(page_html: str) -> List[Dict[str, Any]]:
    out = []
    for block in re.findall(r'<script type="application/ld\+json">(.*?)</script>', page_html, re.S):
        try:
            data = json.loads(block)
        except json.JSONDecodeError:
            continue
        out += data if isinstance(data, list) else [data]
    return out


_catalog: List[Dict[str, Any]] = []


def list_datasets() -> Dict[str, Any]:
    """All portal dashboards with their description, last change and downloadable files."""
    if not _catalog:
        index = _fetch(f"{PORTAL}/dashboards/")
        slugs = list(dict.fromkeys(re.findall(r'href="/dashboards/([a-z0-9-]+)/"', index)))
        for slug in slugs:
            page_url = f"{PORTAL}/dashboards/{slug}/"
            try:
                page = _fetch(page_url)
            except PathogensError as e:
                _catalog.append({"id": slug, "url": page_url, "error": str(e)})
                continue
            ld = next((d for d in _jsonld(page) if d.get("@type") == "Dataset"), {})
            files = [d.get("contentUrl") for d in ld.get("distribution") or [] if d.get("contentUrl")]
            if not files:  # fall back to links in the page body
                files = sorted({urllib.parse.urljoin(PORTAL, m) for m in
                                re.findall(r'href="([^"]*/media/dashboard_data/[^"]+)"', page)})
            title = ld.get("name") or html.unescape(re.search(r"<title>(.*?)</title>", page, re.S).group(1)).strip()
            dois = sorted(set(re.findall(r'https://doi\.org/10\.17044/scilifelab\.[0-9.v]+', page)))
            _catalog.append({
                "id": slug,
                "name": title,
                "description": ld.get("description"),
                "last_modified": ld.get("dateModified"),
                "files": [f for f in files if "placeholder" not in f],
                "dataset_doi": dois or None,
                "url": page_url,
            })
    return {"dashboards": _catalog, "count": len(_catalog),
            "notes": ["Most dashboards are COVID-19-era and no longer updated (see last_modified). "
                      "The SLU wastewater dashboard is updated weekly: use the wastewater tool for it."],
            "source": f"{PORTAL}/dashboards/"}


def _find_dataset(dashboard: str) -> Dict[str, Any]:
    cat = list_datasets()["dashboards"]
    key = _fold(dashboard).replace(" ", "-")
    for d in cat:
        if d["id"] == key or _fold(d.get("name") or "") == _fold(dashboard):
            return d
    partial = [d for d in cat if key in d["id"] or _fold(dashboard) in _fold(d.get("name") or "")]
    if len(partial) == 1:
        return partial[0]
    raise PathogensError(f"No single dashboard matches '{dashboard}'. Options: "
                         f"{[(d['id'], d.get('name')) for d in (partial or cat)]}")


def _summarise(rows: List[Dict[str, str]]) -> List[Dict[str, Any]]:
    cols = []
    for c in rows[0].keys() if rows else []:
        vals = [r.get(c, "") for r in rows]
        present = [v for v in vals if v not in ("", "NA", "nan", "NaN", "None")]
        info: Dict[str, Any] = {"column": c, "distinct": len(set(present)), "missing": len(vals) - len(present)}
        nums = []
        for v in present:
            try:
                nums.append(float(v))
            except ValueError:
                break
        if present and len(nums) == len(present):
            info.update({"min": min(nums), "max": max(nums)})
        else:
            info["examples"] = list(dict.fromkeys(present))[:6]
        cols.append(info)
    return cols


def read_dataset(
    dashboard: str,
    file_index: int = 0,
    filter_column: Optional[str] = None,
    filter_value: Optional[str] = None,
    limit: int = 20,
    from_end: bool = False,
) -> Dict[str, Any]:
    """Column summary and rows of a dashboard's CSV file, optionally filtered on one column."""
    d = _find_dataset(dashboard)
    files = [f for f in d.get("files") or [] if re.search(r"\.(csv|tsv|txt)$", f, re.I)]
    if not files:
        raise PathogensError(f"Dashboard '{d['id']}' has no downloadable table. Page: {d['url']}")
    if not 0 <= file_index < len(files):
        raise PathogensError(f"file_index must be 0..{len(files) - 1}; files: {files}")
    url = files[file_index]
    text = _fetch(url, timeout=120)
    dialect = "excel-tab" if url.lower().endswith((".tsv", ".txt")) and "\t" in text[:2000] else "excel"
    rows = list(csv.DictReader(io.StringIO(text), dialect=dialect))
    total = len(rows)
    if filter_column:
        if rows and filter_column not in rows[0]:
            raise PathogensError(f"No column '{filter_column}'. Columns: {list(rows[0])}")
        want = _fold(filter_value or "")
        rows = [r for r in rows if _fold(r.get(filter_column, "")) == want]
    shown = rows[-limit:] if from_end else rows[:limit]
    notes = []
    if rows and {"figure_id", "trace_name", "x", "y"} <= set(rows[0]):
        notes.append("This file is an export of the dashboard's chart data (one row per plotted point: "
                     "figure_id, trace_name, x, y), not a tidy table. Filter on figure_id first; the "
                     "meaning of x and y depends on the figure.")
    if d.get("last_modified") and d["last_modified"] < str(_dt.date.today().year - 1):
        notes.append(f"Historic dashboard, last changed {d['last_modified']}: do not present it as current.")
    return {"dashboard": d["id"], "name": d.get("name"), "file": url, "notes": notes, "rows_total": total,
            "rows_matching": len(rows), "columns": _summarise(rows or []), "rows": shown,
            "last_modified": d.get("last_modified"), "dataset_doi": d.get("dataset_doi"),
            "page": d["url"], "retrieved": _dt.date.today().isoformat()}


# --------------------------------------------------------------------------- wastewater

_ww: Dict[str, Any] = {}


def _wastewater_rows() -> tuple:
    if "rows" not in _ww:
        page = _fetch(WASTEWATER_PAGE)
        ld = next((d for d in _jsonld(page) if d.get("@type") == "Dataset"), {})
        files = [x.get("contentUrl") for x in ld.get("distribution") or [] if x.get("contentUrl")]
        files += [urllib.parse.urljoin(PORTAL, m) for m in re.findall(r'href="([^"]*/media/dashboard_data/data_[^"]+\.csv)"', page)]
        if not files:
            raise PathogensError(f"Could not find the dataset link on {WASTEWATER_PAGE}.")
        _ww["url"] = files[0]  # file name carries the upload date and changes every week
        _ww["rows"] = list(csv.DictReader(io.StringIO(_fetch(files[0], timeout=120))))
    return _ww["rows"], _ww["url"]


def _num(v: str) -> Optional[float]:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _target(name: str) -> str:
    n = _fold(name)
    for target, aliases in WW_TARGETS.items():
        if n == _fold(target) or n in aliases:
            return target
    raise PathogensError(f"Unknown wastewater target '{name}'. Use one of {list(WW_TARGETS)} "
                         "(also: sars-cov-2, influenza-a, influenza-b, rsv, norovirus).")


def wastewater(target: Optional[str] = None, city: Optional[str] = None, weeks: int = 8) -> Dict[str, Any]:
    """Virus levels in Swedish wastewater (SLU surveillance, weekly). Without a city: the latest
    values for every treatment plant. With a city: the weekly series for that city."""
    rows, url = _wastewater_rows()
    sites = sorted({r["city"] for r in rows})
    dates = sorted({r["sampling_date"] for r in rows})
    tgt = _target(target) if target else None

    picked = sites
    if city:
        c = _fold(city)
        picked = [s for s in sites if _fold(s) == c] or [s for s in sites if _fold(s).startswith(c)]
        if not picked:
            raise PathogensError(f"No wastewater site '{city}'. Sites: {sites}")

    if not tgt and not city:
        return {"sites": [{"site": s, "inhabitants": next(r["inhabitants"] for r in rows if r["city"] == s)}
                          for s in sites],
                "targets": sorted({r["target"] for r in rows}), "first_date": dates[0], "last_date": dates[-1],
                "dataset": url, "doi": WASTEWATER_DOI,
                "notes": ["Give a target (and optionally a city) to get values."]}

    keep_dates = set(dates[-weeks:]) if weeks else set(dates)
    series: Dict[str, Dict[str, List[Dict[str, Any]]]] = {}
    for r in rows:
        if r["city"] not in picked or r["sampling_date"] not in keep_dates:
            continue
        if tgt and r["target"] != tgt:
            continue
        if not tgt and r["target"] == "PMMoV":
            continue
        series.setdefault(r["city"], {}).setdefault(r["target"], []).append({
            "week_of": r["sampling_date"],
            "pmmov_normalised": _num(r["pmmov_normalised"]),
            "copies_per_day_per_inhabitant": _num(r["copies_day_inhabitant"]),
            "category": r["category"],
        })
    for per_target in series.values():
        for pts in per_target.values():
            pts.sort(key=lambda p: p["week_of"])

    out: Dict[str, Any] = {"target": tgt or "all", "weeks": sorted(keep_dates), "series": series}
    if tgt:  # national picture for the latest week with values
        latest = {}
        for s, per_target in series.items():
            valid = [p for p in per_target.get(tgt, []) if p["pmmov_normalised"] is not None
                     and p["category"] != "Invalid sample"]
            if valid:
                latest[s] = valid[-1]
        if latest:
            out["latest_by_site"] = {s: {"week_of": p["week_of"], "pmmov_normalised": p["pmmov_normalised"]}
                                     for s, p in sorted(latest.items())}
            # Median only over sites reporting the same week (sites lag by different amounts).
            week = max({p["week_of"] for p in latest.values()},
                       key=lambda w: (sum(p["week_of"] == w for p in latest.values()), w))
            same = [p["pmmov_normalised"] for p in latest.values() if p["week_of"] == week]
            out["median_across_sites"] = {"week_of": week, "sites": len(same), "of_sites": len(series),
                                          "pmmov_normalised": statistics.median(same)}

    notes = [
        "pmmov_normalised = virus copies / PMMoV copies x 1000: a proxy for how many people shed the "
        "virus, comparable over time within a site. Do not compare its size between viruses.",
        "copies_per_day_per_inhabitant corrects for flow and population and is the best measure to "
        "compare sites; it can lag behind.",
        "'Negative sample' = not detected (reported as 0). 'Invalid sample' = failed QC: ignore it.",
        f"Data are preliminary and may be revised. Latest sampling week: {dates[-1]}; its normalised "
        "values may still be missing (NA).",
        "Sites are treatment plants: Stockholm has four (Bromma, Grödinge, Henriksdal, Käppala). "
        "Place names are written without å/ä/ö (Goteborg, Malmo).",
    ]
    if dates[0] > "2021":
        notes.append(f"This dataset starts {dates[0]}. Uppsala data from 2020 onward are in the "
                     "'historic-sarscov2-wastewater' / 'historic-influenza' dashboards (read_dataset).")
    out.update({"notes": notes, "dataset": url, "doi": WASTEWATER_DOI,
                "source": "SLU-SEEC wastewater surveillance, via the Swedish Pathogens Portal (CC BY 4.0)",
                "retrieved": _dt.date.today().isoformat()})
    return out


# --------------------------------------------------------------------------- publications

def search_publications(terms: str, limit: int = 10, since_year: Optional[int] = None) -> Dict[str, Any]:
    """Recent publications with a Swedish affiliation whose abstract mentions the terms
    (comma-separated synonyms are OR-ed), as on the portal's publication lists."""
    words = [t.strip().replace('"', "") for t in terms.split(",") if t.strip()]
    if not words:
        raise PathogensError("Give at least one search term.")
    query = "ABSTRACT:(" + " OR ".join(f'"{w}"' for w in words) + ') AND AFF:"Sweden"'
    if since_year:
        query += f" AND FIRST_PDATE:[{since_year}-01-01 TO 3000-01-01]"
    r = _json(_url(EUROPE_PMC, {"query": query, "format": "json", "resultType": "core",
                                "pageSize": max(1, min(limit, 100)), "sortBy": "FIRST_PDATE_D desc"}))
    pubs = []
    for p in (r.get("resultList") or {}).get("result", []):
        authors = [a.get("fullName") for a in (p.get("authorList") or {}).get("author", []) if a.get("fullName")]
        pubs.append({
            "title": p.get("title"),
            "authors": ", ".join(authors[:3]) + (" et al." if len(authors) > 3 else ""),
            "journal": (p.get("journalInfo") or {}).get("journal", {}).get("title") or p.get("bookOrReportDetails", {}).get("publisher"),
            "date": p.get("firstPublicationDate"),
            "doi": p.get("doi"),
            "pmid": p.get("pmid"),
            "preprint": p.get("pubType") == "preprint" or p.get("source") == "PPR",
            "url": f"https://doi.org/{p['doi']}" if p.get("doi") else f"https://europepmc.org/article/{p.get('source')}/{p.get('id')}",
        })
    return {"total": r.get("hitCount", 0), "returned": len(pubs), "publications": pubs,
            "notes": ["AFF:\"Sweden\" means at least one author lists a Swedish affiliation; the study "
                      "need not be about Sweden. Abstract matching misses papers that use other names."],
            "query": query, "web": _url("https://europepmc.org/search", {"query": query}),
            "source": "Europe PMC", "retrieved": _dt.date.today().isoformat()}


# --------------------------------------------------------------------------- CLI

def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Query the data behind the Swedish Pathogens Portal.")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("resolve", help="match a pathogen name to NCBI taxonomy")
    r.add_argument("name")

    g = sub.add_parser("genomic", help="count Swedish ENA pathogen records")
    g.add_argument("pathogen", nargs="?")
    g.add_argument("--data-type", choices=list(DATA_TYPES))
    g.add_argument("--breakdown", choices=list(BREAKDOWNS))
    g.add_argument("--year-from", type=int)
    g.add_argument("--year-to", type=int)
    g.add_argument("--limit", type=int, default=20)

    rec = sub.add_parser("records", help="individual ENA records")
    rec.add_argument("pathogen", nargs="?")
    rec.add_argument("--data-type", default="samples", choices=list(DATA_TYPES))
    rec.add_argument("--year-from", type=int)
    rec.add_argument("--year-to", type=int)
    rec.add_argument("--sort", default="newest_collected")
    rec.add_argument("--limit", type=int, default=10)

    w = sub.add_parser("wastewater", help="virus levels in wastewater")
    w.add_argument("--target")
    w.add_argument("--city")
    w.add_argument("--weeks", type=int, default=8)

    sub.add_parser("datasets", help="list portal dashboards and their files")

    d = sub.add_parser("dataset", help="read a dashboard's CSV")
    d.add_argument("dashboard")
    d.add_argument("--file-index", type=int, default=0)
    d.add_argument("--filter-column")
    d.add_argument("--filter-value")
    d.add_argument("--limit", type=int, default=20)
    d.add_argument("--from-end", action="store_true")

    pub = sub.add_parser("publications", help="Swedish-affiliated publications")
    pub.add_argument("terms", help="comma-separated synonyms")
    pub.add_argument("--limit", type=int, default=10)
    pub.add_argument("--since-year", type=int)

    a = p.parse_args(argv)
    try:
        if a.cmd == "resolve":
            out: Any = resolve_pathogen(a.name)
        elif a.cmd == "genomic":
            out = count_genomic_data(a.pathogen, a.data_type, a.breakdown, a.year_from, a.year_to, a.limit)
        elif a.cmd == "records":
            out = search_genomic_records(a.pathogen, a.data_type, a.year_from, a.year_to, a.sort, a.limit)
        elif a.cmd == "wastewater":
            out = wastewater(a.target, a.city, a.weeks)
        elif a.cmd == "datasets":
            out = list_datasets()
        elif a.cmd == "dataset":
            out = read_dataset(a.dashboard, a.file_index, a.filter_column, a.filter_value, a.limit, a.from_end)
        else:
            out = search_publications(a.terms, a.limit, a.since_year)
    except PathogensError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

"""Small client for the public SBDI APIs (Swedish Biodiversity Data Infrastructure,
https://biodiversitydata.se, API docs https://api.biodiversitydata.se).

Standard library only. Used by server.py; also runs as a CLI:

    python3 sbdi_client.py name lodjur
    python3 sbdi_client.py count "Lynx lynx" --breakdown county
    python3 sbdi_client.py count "Parus major" --county Uppsala --year-from 2015 --breakdown year
    python3 sbdi_client.py species --national-park Abisko --group Birds --limit 20
    python3 sbdi_client.py records "Aquila chrysaetos" --limit 5
    python3 sbdi_client.py status "Lynx lynx"
    python3 sbdi_client.py dataset dr5
    python3 sbdi_client.py areas nature_reserve --contains ottenby

SBDI runs the Atlas of Living Australia software. Taxon IDs are GBIF backbone keys
(e.g. Lynx lynx = 2435240), not Dyntaxa IDs. Every result carries the filters that were
applied, the quality profile, and a link to the same query in the SBDI web portal, so
whoever reads it can check and cite where a number came from.
"""

from __future__ import annotations

import argparse
import datetime as _dt
import difflib
import json
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

RECORDS = "https://records.biodiversitydata.se/ws"
NAMEMATCHING = "https://namematching.biodiversitydata.se/api"
SPECIES = "https://species.biodiversitydata.se/ws"
LISTS = "https://lists.biodiversitydata.se/ws"
COLLECTORY = "https://collections.biodiversitydata.se/ws"
PORTAL_SEARCH = "https://records.biodiversitydata.se/occurrences/search"
PORTAL_RECORD = "https://records.biodiversitydata.se/occurrences/"
COLLECTORY_PAGE = "https://collections.biodiversitydata.se/public/show/"
USER_AGENT = "sbdi-agent-toolkit/0.1"
HOSTS = ("records.biodiversitydata.se", "namematching.biodiversitydata.se",
         "species.biodiversitydata.se", "lists.biodiversitydata.se",
         "collections.biodiversitydata.se")

ARTPORTALEN = "dr5"

# Area filters use SBDI spatial layers: each record is placed by intersecting its
# coordinates with the polygons. This is more consistent than the free-text
# stateProvince / county / municipality fields, which mix spellings and old provinces.
AREA_LAYERS = {
    "county": "cl10097",                # Län (21)
    "municipality": "cl10040",          # Kommuner (290)
    "national_park": "cl10063",         # Nationalparker
    "nature_reserve": "cl10071",        # Naturreservat
    "biogeographic_region": "cl10054",  # Biogeografiska regioner
}

# Breakdown name -> (index field, facet sort). Time series sort by value, the rest by count.
BREAKDOWNS = {
    "year": ("year", "index"),
    "month": ("month", "index"),
    "county": ("cl10097", "count"),
    "municipality": ("cl10040", "count"),
    "national_park": ("cl10063", "count"),
    "nature_reserve": ("cl10071", "count"),
    "data_source": ("dataResourceName", "count"),
    "basis_of_record": ("basis_of_record", "count"),
    "species": ("species", "count"),
    "species_group": ("species_group", "count"),
}

# Species lists hosted by SBDI that answer common status questions.
KNOWN_LISTS = {
    "red_list": "dr204",       # The Swedish Red List 2020 (membership only, no category)
    "invasive": "dr174",       # Invasive species in Sweden
    "alien_risk": "dr203",     # Risk assessment of alien taxa in Sweden 2018
    "restricted": "dr165",     # Restricted access species: coordinates generalised
}

QUALITY_PROFILES = ("SBDI", "CSDM", "re-usable", "none")


class SBDIError(Exception):
    pass


# --------------------------------------------------------------------------- HTTP

def _get(url: str, timeout: float = 60) -> Optional[Any]:
    """GET JSON. Returns None on 404, raises SBDIError on other failures."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        detail = ""
        try:  # biocache explains bad queries in a JSON body, e.g. "undefined field"
            detail = json.loads(e.read().decode("utf-8")).get("message", "")
        except Exception:
            pass
        raise SBDIError(f"HTTP {e.code} for {url}" + (f": {detail}" if detail else "")) from e
    except (urllib.error.URLError, TimeoutError) as e:
        host = urllib.parse.urlparse(url).hostname
        hint = ""
        if "403" in str(e) or "proxy" in str(e).lower() or "Tunnel" in str(e):
            hint = (f" The network blocked {host}. If running in a sandbox (e.g. claude.ai), allow "
                    f"{', '.join(HOSTS)}.")
        raise SBDIError(f"Could not reach {url}: {e}.{hint}") from e


def _url(base: str, params: List[Tuple[str, Any]]) -> str:
    return base + "?" + urllib.parse.urlencode([(k, str(v)) for k, v in params])


def _quote_value(value: str) -> str:
    """Quote a value for a Solr filter query: field:"value"."""
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'


def _search(params: List[Tuple[str, Any]]) -> Dict[str, Any]:
    data = _get(_url(f"{RECORDS}/occurrences/search", params))
    if not data or data.get("status") not in (None, "OK"):
        raise SBDIError(f"Occurrence search failed: {data}")
    return data


def _facet(data: Dict[str, Any], field: str) -> List[Dict[str, Any]]:
    for f in data.get("facetResults") or []:
        if f.get("fieldName") == field:
            return f.get("fieldResult") or []
    return []


def _iso(ms: Optional[int]) -> Optional[str]:
    if ms is None:
        return None
    return _dt.datetime.fromtimestamp(ms / 1000, tz=_dt.timezone.utc).strftime("%Y-%m-%d")


# --------------------------------------------------------------------------- facet values (cached)

_values: Dict[str, List[str]] = {}


def _facet_values(field: str) -> List[str]:
    """Every value an index field takes across SBDI (e.g. all county names)."""
    if field not in _values:
        data = _search([("q", "*:*"), ("pageSize", 0), ("facets", field), ("flimit", -1)])
        _values[field] = [r["label"] for r in _facet(data, field)
                          if r.get("label") and r["label"] != "Not supplied"]
    return _values[field]


# Order matters: "Stockholms län" -> "stockholm", so the user can type "Stockholm".
_SUFFIXES = ("s län", " län", "s kommun", " kommun", "s nationalpark", " nationalpark",
             " national park", " naturreservat", " nature reserve")


def _norm(s: str) -> str:
    s = s.strip().lower()
    for suf in _SUFFIXES:
        if s.endswith(suf):
            s = s[: -len(suf)]
    return s.strip()


def _match_value(field: str, label: str, text: str) -> str:
    """Map user text (e.g. 'Uppsala', 'jämtland') onto an exact index value."""
    values = _facet_values(field)
    t = text.strip()
    for v in values:
        if v == t:
            return v
    for v in values:
        if v.lower() == t.lower() or _norm(v) == _norm(t):
            return v
    partial = [v for v in values if _norm(t) and _norm(t) in v.lower()]
    if len(partial) == 1:
        return partial[0]
    if len(partial) > 1:
        raise SBDIError(f"'{text}' matches several {label} values: {partial[:15]}. Pick one.")
    close = difflib.get_close_matches(t, values, n=8, cutoff=0.5)
    raise SBDIError(f"No {label} called '{text}'. Close matches: {close or 'none'}. "
                    f"List valid names with find_area / the 'areas' command.")


def find_area(kind: str, contains: Optional[str] = None, limit: int = 50) -> Dict[str, Any]:
    """Valid names for an area filter (county, municipality, national_park, nature_reserve,
    biogeographic_region), optionally only those containing some text."""
    if kind not in AREA_LAYERS:
        raise SBDIError(f"Unknown area kind '{kind}'. Use one of {list(AREA_LAYERS)}.")
    values = _facet_values(AREA_LAYERS[kind])
    if contains:
        values = [v for v in values if contains.lower() in v.lower()]
    return {"kind": kind, "layer": AREA_LAYERS[kind], "matches": len(values), "names": sorted(values)[:limit]}


# --------------------------------------------------------------------------- names

def resolve_name(name: str) -> Dict[str, Any]:
    """Match a scientific or vernacular (Swedish/English) name, or a taxon ID, to the
    taxon SBDI uses. Read 'warnings': a typo can silently match only the genus."""
    q = name.strip()
    if q.isdigit():
        r = _get(f"{NAMEMATCHING}/getByTaxonID?taxonID={q}")
    else:
        r = _get(f"{NAMEMATCHING}/search?q={urllib.parse.quote(q)}")
    if not r or not r.get("success"):
        cands = _get(_url(f"{SPECIES}/search", [("q", q), ("fq", "idxtype:TAXON"), ("pageSize", 5)])) or {}
        options = [{"taxon_id": c.get("guid"), "scientific_name": c.get("scientificName"),
                    "rank": c.get("rank"), "vernacular_name": c.get("commonNameSingle"),
                    "occurrences": c.get("occurrenceCount")}
                   for c in (cands.get("searchResults") or {}).get("results", [])]
        return {"query": name, "found": False, "candidates": options,
                "warnings": ["No reliable match. The candidates come from a free-text search whose "
                             "ranking is poor (e.g. 'Canis lupus' ranks a virus first): check them, "
                             "don't take the first."]}

    warnings: List[str] = []
    mt = r.get("matchType")
    if mt == "higherMatch":
        warnings.append(f"Only a higher taxon matched: '{name}' was not recognised, so this is the "
                        f"{r.get('rank')} {r.get('scientificName')}. Probably a typo; do not report it "
                        "as the species asked for.")
    elif mt == "vernacularMatch":
        warnings.append(f"Matched as a common name to {r.get('scientificName')}. Common names can be "
                        "ambiguous (e.g. 'ek' -> Quercus robur only); say which species you used.")
    elif mt and mt not in ("exactMatch", "canonicalMatch", "taxonIdMatch"):
        warnings.append(f"Match type '{mt}': check that this is the intended taxon.")
    if r.get("synonymType"):
        warnings.append(f"'{name}' is a synonym ({r['synonymType']}); SBDI uses the accepted name "
                        f"{r.get('scientificName')}.")
    issues = [i for i in r.get("issues") or [] if i != "noIssue"]
    if issues:
        warnings.append(f"Name-matching issues: {issues} (e.g. a homonym in another kingdom).")

    return {
        "query": name,
        "found": True,
        "taxon_id": r.get("taxonConceptID"),
        "scientific_name": r.get("scientificName"),
        "authorship": r.get("scientificNameAuthorship"),
        "rank": r.get("rank"),
        "vernacular_name": r.get("vernacularName"),
        "match_type": mt,
        "classification": {k: r.get(k) for k in ("kingdom", "phylum", "classs", "order", "family", "genus")
                           if r.get(k)},
        "species_groups": r.get("speciesGroup"),
        "warnings": warnings,
        "note": "taxon_id is a GBIF backbone key; queries by taxon include all lower taxa.",
    }


def _taxon(taxon: str) -> Dict[str, Any]:
    r = resolve_name(taxon)
    if not r["found"]:
        raise SBDIError(f"Could not match the name '{taxon}'. Candidates: {r['candidates']}")
    return r


# --------------------------------------------------------------------------- query building

def build_query(
    taxon: Optional[str] = None,
    county: Optional[str] = None,
    municipality: Optional[str] = None,
    national_park: Optional[str] = None,
    nature_reserve: Optional[str] = None,
    lat: Optional[float] = None,
    lon: Optional[float] = None,
    radius_km: Optional[float] = None,
    year_from: Optional[int] = None,
    year_to: Optional[int] = None,
    data_source: Optional[str] = None,
    basis_of_record: Optional[str] = None,
    species_group: Optional[str] = None,
    on_list: Optional[str] = None,
    sweden_only: bool = True,
    quality_profile: str = "SBDI",
) -> Dict[str, Any]:
    """Turn friendly filters into biocache parameters. Returns params, a readable summary of
    the filters, the matched taxon (if any) and notes."""
    params: List[Tuple[str, Any]] = []
    applied: Dict[str, Any] = {}
    notes: List[str] = []
    matched = None

    if taxon:
        matched = _taxon(taxon)
        params.append(("q", f"lsid:{matched['taxon_id']}"))
        applied["taxon"] = f"{matched['scientific_name']} ({matched['rank']}, id {matched['taxon_id']})"
        notes.extend(matched["warnings"])
    else:
        params.append(("q", "*:*"))

    for kind, text in (("county", county), ("municipality", municipality),
                       ("national_park", national_park), ("nature_reserve", nature_reserve)):
        if text:
            layer = AREA_LAYERS[kind]
            value = _match_value(layer, kind.replace("_", " "), text)
            params.append(("fq", f"{layer}:{_quote_value(value)}"))
            applied[kind] = value
    if any(x is not None for x in (lat, lon, radius_km)):
        if None in (lat, lon, radius_km):
            raise SBDIError("A circle needs lat, lon and radius_km together.")
        params += [("lat", lat), ("lon", lon), ("radius", radius_km)]
        applied["circle"] = f"{radius_km} km around {lat}, {lon}"
    if any(k in applied for k in ("county", "municipality", "national_park", "nature_reserve", "circle")):
        notes.append("Area filters use coordinates, so records without coordinates are left out.")

    if year_from is not None or year_to is not None:
        lo = year_from if year_from is not None else "*"
        hi = year_to if year_to is not None else "*"
        params.append(("fq", f"year:[{lo} TO {hi}]"))
        applied["years"] = f"{lo}-{hi}"
    if data_source:
        if re.fullmatch(r"dr\d+", data_source.strip()):
            params.append(("fq", f"dataResourceUid:{data_source.strip()}"))
            applied["data_source"] = data_source.strip()
        else:
            value = _match_value("dataResourceName", "data source", data_source)
            params.append(("fq", f"dataResourceName:{_quote_value(value)}"))
            applied["data_source"] = value
    if basis_of_record:
        value = basis_of_record.strip().upper().replace(" ", "_")
        params.append(("fq", f"basis_of_record:{value}"))
        applied["basis_of_record"] = value
    if species_group:
        value = _match_value("species_group", "species group", species_group)
        params.append(("fq", f"species_group:{_quote_value(value)}"))
        applied["species_group"] = value
    if on_list:
        uid = KNOWN_LISTS.get(on_list, on_list)
        if not re.fullmatch(r"dr\w+", uid):
            raise SBDIError(f"on_list must be one of {list(KNOWN_LISTS)} or a list uid like dr204.")
        params.append(("fq", f"species_list_uid:{uid}"))
        applied["on_list"] = uid
        if uid == KNOWN_LISTS["red_list"]:
            notes.append("Red List filter = species on the Swedish Red List 2020 (SBDI's copy). "
                         "The category (CR/EN/VU/NT/DD) is not available in SBDI.")
    if sweden_only:
        params.append(("fq", "country:Sweden"))
        applied["country"] = "Sweden"

    qp = quality_profile or "none"
    if qp not in QUALITY_PROFILES:
        raise SBDIError(f"quality_profile must be one of {QUALITY_PROFILES}.")
    if qp == "none":
        params.append(("disableAllQualityFilters", "true"))
    else:
        params.append(("qualityProfile", qp))
    applied["quality_profile"] = qp

    return {"params": params, "filters": applied, "taxon": matched, "notes": notes, "year_to": year_to}


# --------------------------------------------------------------------------- context notes

_latest: Dict[str, Optional[str]] = {}


def artportalen_latest() -> Optional[str]:
    """Date of the newest Artportalen observation SBDI holds (shows the data lag)."""
    if "ap" not in _latest:
        data = _search([("q", "*:*"), ("fq", f"dataResourceUid:{ARTPORTALEN}"),
                        ("fq", "occurrence_date:[* TO NOW]"), ("pageSize", 1),
                        ("sort", "occurrence_date"), ("dir", "desc")])
        occ = data.get("occurrences") or [{}]
        _latest["ap"] = _iso(occ[0].get("eventDate"))
    return _latest["ap"]


def _list_memberships(taxon_id: str) -> List[Dict[str, Any]]:
    return _get(f"{LISTS}/species/{taxon_id}") or []


def _kvp(item: Dict[str, Any]) -> Dict[str, str]:
    return {k["key"]: k["value"] for k in item.get("kvpValues") or [] if "key" in k}


def _context_notes(q: Dict[str, Any], breakdown: Optional[str]) -> List[str]:
    notes = list(q["notes"])
    if q["taxon"]:
        for m in _list_memberships(q["taxon"]["taxon_id"]):
            if m.get("dataResourceUid") == KNOWN_LISTS["restricted"]:
                gen = _kvp(m).get("generalisation", "?")
                notes.append(f"{q['taxon']['scientific_name']} is a restricted-access species in Sweden "
                             f"(coordinates generalised {gen}); some observations may be withheld. "
                             "For the large carnivores (lynx, wolf, bear, wolverine) Artportalen "
                             "sightings are not shared at all and records come almost only from "
                             "Rovbase, so counts are far below real sightings. Check top_data_sources "
                             "and do not read a low count as rarity.")
                break
    year_to = q["year_to"]
    recent = q["filters"].get("years") is not None and (year_to is None or year_to >= _dt.date.today().year - 1)
    if breakdown in ("year", "month") or recent:
        latest = artportalen_latest()
        if latest:
            notes.append(f"Artportalen data in SBDI currently run to {latest}; later periods are "
                         "incomplete. Do not read a drop in the latest year/months as a decline.")
    if breakdown in ("year", "month", "county", "municipality"):
        notes.append("Record counts reflect observer effort (more birders, more reporting), not "
                     "population size. Compare trends cautiously.")
    return notes


def _provenance(q: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "source": "SBDI - Swedish Biodiversity Data Infrastructure (biodiversitydata.se)",
        "filters": q["filters"],
        "portal_url": _url(PORTAL_SEARCH, [(k, v) for k, v in q["params"] if k != "pageSize"]),
        "retrieved": _dt.date.today().isoformat(),
    }


# --------------------------------------------------------------------------- API calls

def count_occurrences(breakdown: Optional[str] = None, limit: int = 25, **filters: Any) -> Dict[str, Any]:
    """Number of occurrence records matching the filters, optionally broken down by a field."""
    q = build_query(**filters)
    params = list(q["params"]) + [("pageSize", 0), ("facets", "dataResourceName"), ("flimit", 5)]
    field = None
    if breakdown:
        if breakdown not in BREAKDOWNS:
            raise SBDIError(f"Unknown breakdown '{breakdown}'. Use one of {list(BREAKDOWNS)}.")
        field, fsort = BREAKDOWNS[breakdown]
        params = [p for p in params if p[0] != "flimit"]
        params += [("facets", field), ("fsort", fsort),
                   ("flimit", -1 if fsort == "index" else max(limit, 5))]
    data = _search(params)

    total = data.get("totalRecords", 0)
    out: Dict[str, Any] = {"total_records": total}
    if q["taxon"]:
        out["taxon"] = {k: q["taxon"][k] for k in ("taxon_id", "scientific_name", "rank", "vernacular_name")}
    if field:
        rows = _facet(data, field)
        values = [{"value": r["label"], "count": r["count"]} for r in rows if r.get("label") != "Not supplied"]
        missing = next((r["count"] for r in rows if r.get("label") == "Not supplied"), 0)
        out["breakdown"] = {"by": breakdown, "values": values if BREAKDOWNS[breakdown][1] == "index" else values[:limit],
                            "not_supplied": missing}
        if BREAKDOWNS[breakdown][1] == "count" and len(values) > limit:
            out["breakdown"]["truncated_to"] = limit
    out["top_data_sources"] = [{"name": r["label"], "count": r["count"]} for r in _facet(data, "dataResourceName")][:5]
    notes = _context_notes(q, breakdown)
    if total == 0:
        notes.append("Zero records does not mean the species is absent: it may be unrecorded, "
                     "withheld, or filtered out (try quality_profile='none' or a wider area).")
    out["notes"] = notes
    out.update(_provenance(q))
    return out


def list_species(limit: int = 50, **filters: Any) -> Dict[str, Any]:
    """Species recorded under the filters, most-recorded first. 'taxon' can be a higher
    taxon (e.g. Aves, Bombus) to restrict the list."""
    q = build_query(**filters)
    data = _search(list(q["params"]) + [("pageSize", 0), ("facets", "species"), ("fsort", "count"),
                                        ("flimit", -1), ("facets", "dataResourceName")])
    rows = [r for r in _facet(data, "species") if r.get("label") and r["label"] != "Not supplied"]
    out: Dict[str, Any] = {
        "species_count": len(rows),
        "records": data.get("totalRecords", 0),
        "species": [{"scientific_name": r["label"], "records": r["count"]} for r in rows[:limit]],
    }
    if len(rows) > limit:
        out["truncated_to"] = limit
    out["top_data_sources"] = [{"name": r["label"], "count": r["count"]} for r in _facet(data, "dataResourceName")][:5]
    notes = _context_notes(q, None)
    notes.append("Species with at least one record. Ranking by record count reflects how often a "
                 "species is reported, not how common it is. Records not identified to species are "
                 "not counted.")
    out["notes"] = notes
    out.update(_provenance(q))
    return out


_SORTS = {"newest": ("occurrence_date", "desc"), "oldest": ("occurrence_date", "asc")}


def search_occurrences(limit: int = 10, sort: str = "newest", **filters: Any) -> Dict[str, Any]:
    """Individual occurrence records (newest first by default), with links to each record."""
    if sort not in _SORTS:
        raise SBDIError(f"sort must be one of {list(_SORTS)}.")
    q = build_query(**filters)
    field, direction = _SORTS[sort]
    params = list(q["params"]) + [("pageSize", max(1, min(limit, 100))), ("sort", field), ("dir", direction)]
    data = _search(params)
    records = []
    for o in data.get("occurrences") or []:
        records.append({
            "uuid": o.get("uuid"),
            "scientific_name": o.get("scientificName"),
            "vernacular_name": o.get("vernacularName"),
            "date": _iso(o.get("eventDate")),
            "year": o.get("year"),
            "latitude": o.get("decimalLatitude"),
            "longitude": o.get("decimalLongitude"),
            "coordinate_uncertainty_m": o.get("coordinateUncertaintyInMeters"),
            "county": o.get("stateProvince"),
            "locality": o.get("locality") or None,
            "basis_of_record": o.get("basisOfRecord"),
            "data_source": o.get("dataResourceName"),
            "data_source_uid": o.get("dataResourceUid"),
            "license": o.get("license"),
            "url": PORTAL_RECORD + o["uuid"] if o.get("uuid") else None,
        })
    out: Dict[str, Any] = {"total_records": data.get("totalRecords", 0), "returned": len(records),
                           "records": records}
    notes = _context_notes(q, None)
    notes.append("Coordinates may be generalised for sensitive species; check coordinate_uncertainty_m.")
    out["notes"] = notes
    out.update(_provenance(q))
    return out


def species_status(taxon: str) -> Dict[str, Any]:
    """Which SBDI species lists a taxon is on: Swedish Red List 2020, invasive species,
    alien-species risk assessment, restricted-access (sensitive) species, and others."""
    t = _taxon(taxon)
    memberships = _list_memberships(t["taxon_id"])
    uids = {m.get("dataResourceUid") for m in memberships}
    out: Dict[str, Any] = {
        "taxon": {k: t[k] for k in ("taxon_id", "scientific_name", "rank", "vernacular_name")},
        "red_list_2020": KNOWN_LISTS["red_list"] in uids,
        "invasive": KNOWN_LISTS["invasive"] in uids,
        "alien_risk_assessed_2018": KNOWN_LISTS["alien_risk"] in uids,
        "restricted_access": None,
        "other_lists": sorted({m["list"]["listName"] for m in memberships
                               if m.get("dataResourceUid") not in KNOWN_LISTS.values()
                               and (m.get("list") or {}).get("listName")}),
        "warnings": list(t["warnings"]),
    }
    for m in memberships:
        kv = _kvp(m)
        if m.get("dataResourceUid") == KNOWN_LISTS["restricted"] and out["restricted_access"] is None:
            out["restricted_access"] = {"generalisation": kv.get("generalisation"),
                                        "swedish_name": kv.get("vernacular name"),
                                        "dyntaxa_id": kv.get("taxonID")}
        if m.get("dataResourceUid") == KNOWN_LISTS["red_list"]:
            status = kv.get("taxonomicStatus")
            if status and status != "accepted":
                out["warnings"].append(f"The Red List entry matched through a {status} name "
                                       f"({kv.get('taxonID')}); check it is the same taxon.")
    notes = ["SBDI holds the Swedish Red List 2020 as membership only: the category "
             "(RE/CR/EN/VU/NT/DD) is not in the API, and a newer edition may exist. For the "
             "category, refer to SLU Artdatabanken (artfakta.se)."]
    if not out["red_list_2020"]:
        notes.append("Not on the list can mean not red-listed (Least Concern), not assessed, or a "
                     "name mismatch between Dyntaxa and the GBIF backbone.")
    out["notes"] = notes
    out["source"] = "SBDI species lists (lists.biodiversitydata.se)"
    return out


def dataset_info(data_source: str) -> Dict[str, Any]:
    """Citation, licence and DOI for a data source, by uid (dr5) or name (Artportalen)."""
    uid = data_source.strip()
    if not re.fullmatch(r"dr\d+", uid):
        name = _match_value("dataResourceName", "data source", uid)
        hit = _search([("q", "*:*"), ("fq", f"dataResourceName:{_quote_value(name)}"), ("pageSize", 1)])
        occ = hit.get("occurrences") or []
        if not occ:
            raise SBDIError(f"No records found for data source '{name}'.")
        uid = occ[0]["dataResourceUid"]
    d = _get(f"{COLLECTORY}/dataResource/{uid}")
    if not d:
        raise SBDIError(f"No data source with uid '{uid}'.")
    count = _search([("q", "*:*"), ("fq", f"dataResourceUid:{uid}"), ("pageSize", 0)]).get("totalRecords")
    return {
        "uid": uid,
        "name": d.get("name"),
        "provider": (d.get("provider") or {}).get("name"),
        "records_in_sbdi": count,
        "citation": d.get("citation"),
        "license": " ".join(x for x in (d.get("licenseType"), d.get("licenseVersion")) if x) or None,
        "doi": d.get("doi") or d.get("gbifDoi") or None,
        "rights": d.get("rights"),
        "data_currency": d.get("dataCurrency"),
        "last_updated": d.get("lastUpdated"),
        "website": d.get("websiteUrl"),
        "sbdi_page": COLLECTORY_PAGE + uid,
    }


# --------------------------------------------------------------------------- CLI

def _filter_args(p: argparse.ArgumentParser, taxon: bool = True) -> None:
    if taxon:
        p.add_argument("taxon", nargs="?", help="scientific or common name, or taxon id")
    else:
        p.add_argument("--taxon")
    p.add_argument("--county")
    p.add_argument("--municipality")
    p.add_argument("--national-park")
    p.add_argument("--nature-reserve")
    p.add_argument("--lat", type=float)
    p.add_argument("--lon", type=float)
    p.add_argument("--radius-km", type=float)
    p.add_argument("--year-from", type=int)
    p.add_argument("--year-to", type=int)
    p.add_argument("--data-source")
    p.add_argument("--basis-of-record")
    p.add_argument("--group", dest="species_group")
    p.add_argument("--on-list", help=f"{list(KNOWN_LISTS)} or a list uid")
    p.add_argument("--all-countries", action="store_true", help="include records outside Sweden")
    p.add_argument("--quality-profile", default="SBDI", choices=QUALITY_PROFILES)


def _filters(a: argparse.Namespace) -> Dict[str, Any]:
    return {"taxon": a.taxon, "county": a.county, "municipality": a.municipality,
            "national_park": a.national_park, "nature_reserve": a.nature_reserve,
            "lat": a.lat, "lon": a.lon, "radius_km": a.radius_km,
            "year_from": a.year_from, "year_to": a.year_to, "data_source": a.data_source,
            "basis_of_record": a.basis_of_record, "species_group": a.species_group,
            "on_list": a.on_list, "sweden_only": not a.all_countries,
            "quality_profile": a.quality_profile}


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Query SBDI (Swedish Biodiversity Data Infrastructure).")
    sub = p.add_subparsers(dest="cmd", required=True)

    n = sub.add_parser("name", help="match a scientific/common name to an SBDI taxon")
    n.add_argument("name")

    c = sub.add_parser("count", help="count occurrence records")
    _filter_args(c)
    c.add_argument("--breakdown", choices=list(BREAKDOWNS))
    c.add_argument("--limit", type=int, default=25)

    s = sub.add_parser("species", help="species recorded in an area / under filters")
    _filter_args(s, taxon=False)
    s.add_argument("--limit", type=int, default=50)

    r = sub.add_parser("records", help="individual occurrence records")
    _filter_args(r)
    r.add_argument("--limit", type=int, default=10)
    r.add_argument("--sort", default="newest", choices=list(_SORTS))

    st = sub.add_parser("status", help="red list / invasive / sensitive status")
    st.add_argument("taxon")

    d = sub.add_parser("dataset", help="citation and licence of a data source")
    d.add_argument("data_source")

    ar = sub.add_parser("areas", help="valid area names")
    ar.add_argument("kind", choices=list(AREA_LAYERS))
    ar.add_argument("--contains")

    a = p.parse_args(argv)
    try:
        if a.cmd == "name":
            out: Any = resolve_name(a.name)
        elif a.cmd == "count":
            out = count_occurrences(breakdown=a.breakdown, limit=a.limit, **_filters(a))
        elif a.cmd == "species":
            out = list_species(limit=a.limit, **_filters(a))
        elif a.cmd == "records":
            out = search_occurrences(limit=a.limit, sort=a.sort, **_filters(a))
        elif a.cmd == "status":
            out = species_status(a.taxon)
        elif a.cmd == "dataset":
            out = dataset_info(a.data_source)
        else:
            out = find_area(a.kind, a.contains)
    except SBDIError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

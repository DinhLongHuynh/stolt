"""Small client for the SciLifeLab Publications DB (https://publications.scilifelab.se).

The DB lists papers that used SciLifeLab infrastructure units, labelled by facility.
Papers by SciLifeLab-affiliated researchers are in a different DB
(publications-affiliated.scilifelab.se) and are NOT covered here.

Standard library only. Used by server.py; also runs as a CLI:

    python3 publications_client.py labels [--query genomics]
    python3 publications_client.py search TP53 [--label Cryo-EM] [--year 2025] [--limit 5]
    python3 publications_client.py search single cell sequencing [--any-word]
    python3 publications_client.py label Cryo-EM [--year 2024] [--limit 5]
    python3 publications_client.py year 2024 [--label "Swedish NMR Centre"] [--with-authors]
    python3 publications_client.py get 10.1111/nph.71745      # DOI, PMID or 32-char IUID
    python3 publications_client.py counts --by year [--label Cryo-EM]
    python3 publications_client.py counts --by label [--year 2023] [--top 10]
    python3 publications_client.py researcher 0000-0002-9383-3209 [--year 2026]

Add --no-cache to bypass the disk cache. The site is slow and flaky, so every GET is
cached for 24 h in ~/.cache/stolt/publications/ (override with STOLT_CACHE_DIR), uses a
30 s timeout per attempt, one retry and an overall deadline. When the site is down, a
stale cached copy is returned with a warning rather than failing.

Every result carries provenance: the exact URLs called, when they were retrieved and
whether the copy came from the cache.
"""

from __future__ import annotations

import argparse
import collections
import difflib
import hashlib
import json
import os
import re
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

BASE = "https://publications.scilifelab.se"
USER_AGENT = "stolt-agent-toolkit/0.1"
SOURCE = "SciLifeLab Publications DB (publications.scilifelab.se)"
LICENCE = "Not stated by the service (bibliographic metadata; cite the original papers)."
SCOPE = ("Only papers that used SciLifeLab infrastructure units (facility-labelled). "
         "Papers by SciLifeLab-affiliated researchers are in publications-affiliated.scilifelab.se.")

ATTEMPT_TIMEOUT = 30.0   # seconds per attempt
DEADLINE = 65.0          # seconds for a whole GET, retry included
RETRY_BACKOFF = 3.0      # seconds before retrying after a 5xx
BIG_LABEL = 500          # label files above this many papers are multi-MB: never download them

# Common names -> exact label. Keys are compared after _norm(); targets must exist in labels.json.
ALIASES = {
    "ngi": "National Genomics Infrastructure",
    "nationalgenomicsinfrastructurengi": "National Genomics Infrastructure",
    "nbis": "Bioinformatics (NBIS)",
    "nationalbioinformaticsinfrastructuresweden": "Bioinformatics (NBIS)",
    "cryoem": "Cryo-EM",
    "cryoelectronmicroscopy": "Cryo-EM",
    "cryoelectronmicroscope": "Cryo-EM",
    "nmr": "Swedish NMR Centre",
    "nmrcenter": "Swedish NMR Centre",
    "smc": "Swedish Metabolomics Centre",
    "metabolomics": "Swedish Metabolomics Centre",
    "cbcs": "Chemical Biology Consortium Sweden",
    "ddd": "Drug Discovery and Development",
    "sddc": "Drug Discovery and Development",
    "wabi": "Bioinformatics Long-term Support WABI",
    "aida": "AIDA Data Hub",
    "snpseq": "NGI Uppsala (SNP&SEQ Technology Platform)",
    "snpseqtechnologyplatform": "NGI Uppsala (SNP&SEQ Technology Platform)",
    "uppsalagenomecenter": "NGI Uppsala (Uppsala Genome Center)",
    "ugc": "NGI Uppsala (Uppsala Genome Center)",
    "iss": "In Situ Sequencing",
    "crispr": "CRISPR Functional Genomics",
    "nanosims": "NanoSIMS",
    "bioimageinformatics": "BioImage Informatics",
}
_NOISE = re.compile(r"\b(scilifelab|the|facility|platform|unit|infrastructure unit)\b", re.IGNORECASE)
CACHE_TTL = 24 * 3600
CACHE_DIR = os.environ.get("STOLT_CACHE_DIR") or os.path.join(
    os.path.expanduser("~"), ".cache", "stolt", "publications")
USE_CACHE = os.environ.get("PUBLICATIONS_NO_CACHE", "") == ""

MAX_LIMIT = 200
IUID_RE = re.compile(r"^[0-9a-f]{32}$")
ORCID_RE = re.compile(r"^\d{4}-\d{4}-\d{4}-\d{3}[\dX]$")


class PublicationsError(Exception):
    pass


# --------------------------------------------------------------------------- HTTP + cache

class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # Unknown labels/publications redirect (303) to the HTML home page; treat as not found.
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _cache_path(url: str) -> str:
    return os.path.join(CACHE_DIR, hashlib.sha1(url.encode("utf-8")).hexdigest() + ".json")


def _cache_read(url: str) -> Optional[Dict[str, Any]]:
    try:
        with open(_cache_path(url), encoding="utf-8") as fh:
            entry = json.load(fh)
        return entry if entry.get("url") == url else None
    except (OSError, ValueError):
        return None


def _cache_write(url: str, data: Any, retrieved_at: str) -> None:
    try:
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = _cache_path(url)
        tmp = f"{path}.{os.getpid()}.tmp"
        with open(tmp, "w", encoding="utf-8") as fh:
            json.dump({"url": url, "retrieved_at": retrieved_at, "saved": time.time(),
                       "data": data}, fh)
        os.replace(tmp, path)
    except OSError:
        pass  # a read-only home directory must not break lookups


def _fetch_once(url: str, timeout: float, deadline: float) -> Optional[Any]:
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    try:
        with _opener.open(req, timeout=timeout) as resp:
            ctype = resp.headers.get("Content-Type", "")
            chunks = []
            while True:
                chunk = resp.read(1 << 16)
                if not chunk:
                    break
                chunks.append(chunk)
                if time.monotonic() > deadline:
                    raise TimeoutError("overall deadline exceeded while downloading")
            body = b"".join(chunks)
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308, 404):
            return None
        raise
    if "json" not in ctype.lower():
        raise PublicationsError(
            f"Expected JSON from {url} but got '{ctype or 'no content type'}'. "
            "The route may not exist or the site may be in maintenance.")
    try:
        return json.loads(body.decode("utf-8"))
    except ValueError as e:
        raise PublicationsError(f"Invalid JSON from {url}: {e}") from e


def _get(url: str, calls: List[Dict[str, Any]], use_cache: Optional[bool] = None) -> Optional[Any]:
    """GET JSON with cache, timeout, one retry and an overall deadline.

    Returns None when the resource does not exist (404 or redirect to the home page).
    Appends {url, retrieved_at, from_cache} to `calls` for provenance.
    """
    use_cache = USE_CACHE if use_cache is None else use_cache
    cached = _cache_read(url) if use_cache else None
    if cached and time.time() - cached.get("saved", 0) < CACHE_TTL:
        calls.append({"url": url, "retrieved_at": cached["retrieved_at"], "from_cache": True})
        return cached["data"]

    start = time.monotonic()
    deadline = start + DEADLINE
    last_err: Optional[BaseException] = None
    for attempt in (1, 2):
        if attempt == 2 and isinstance(last_err, urllib.error.HTTPError):
            time.sleep(RETRY_BACKOFF)  # 5xx: give the overloaded server a moment
        remaining = deadline - time.monotonic()
        if remaining <= 1:
            break
        try:
            data = _fetch_once(url, min(ATTEMPT_TIMEOUT, remaining), deadline)
        except urllib.error.HTTPError as e:
            last_err = e
            if e.code < 500:
                raise PublicationsError(f"HTTP {e.code} for {url}") from e
            continue
        except (urllib.error.URLError, TimeoutError, socket.timeout, ConnectionError) as e:
            last_err = e
            continue
        retrieved_at = _now()
        if data is not None and use_cache:
            _cache_write(url, data, retrieved_at)
        calls.append({"url": url, "retrieved_at": retrieved_at, "from_cache": False})
        return data

    took = time.monotonic() - start
    if cached:  # a stale copy beats no answer on a flaky site
        calls.append({"url": url, "retrieved_at": cached["retrieved_at"], "from_cache": True,
                      "stale": True,
                      "warning": f"Live call failed ({last_err}); using a cached copy from "
                                 f"{cached['retrieved_at']} (past the 24 h cache lifetime); numbers may be slightly out of date."})
        return cached["data"]
    if isinstance(last_err, urllib.error.HTTPError):
        reason = f"HTTP {last_err.code} {last_err.reason}"
    else:
        reason = getattr(last_err, "reason", last_err)
    raise PublicationsError(
        f"Publications DB unavailable or too slow: {url} failed after 2 attempts in "
        f"{took:.0f} s ({reason}). The site is often slow; try again in a minute, or narrow "
        "the query (a label plus a year is cheaper than a whole year with authors).")


def _url(path: str, **params: Any) -> str:
    q = {k: v for k, v in params.items() if v is not None}
    return f"{BASE}/{path}" + (("?" + urllib.parse.urlencode(q)) if q else "")


def _q(text: str) -> str:
    return urllib.parse.quote(text.strip(), safe="")


def _require(data: Any, key: str, url: str) -> Any:
    if not isinstance(data, dict) or key not in data:
        raise PublicationsError(f"Unexpected response from {url}: no '{key}' field.")
    return data[key]


def _provenance(calls: List[Dict[str, Any]]) -> Dict[str, Any]:
    prov: Dict[str, Any] = {"source": SOURCE, "calls": calls, "licence": LICENCE, "scope": SCOPE}
    warnings = [c["warning"] for c in calls if c.get("warning")]
    if warnings:
        prov["warnings"] = warnings
    return prov


# --------------------------------------------------------------------------- normalising

def _labels(raw: Any) -> Dict[str, Optional[str]]:
    """labels can be a {label: qualifier} mapping, a list, or missing; qualifiers can be null."""
    if isinstance(raw, dict):
        return {str(k): v for k, v in raw.items()}
    if isinstance(raw, list):
        return {str(x): None for x in raw}
    return {}


def _year(published: Any) -> Optional[int]:
    """'2027-01-00' -> 2027. Dates can be partial (day or month 00) or in the future."""
    m = re.match(r"^(\d{4})", str(published or ""))
    return int(m.group(1)) if m else None


def _name(author: Any) -> Optional[str]:
    if isinstance(author, dict):
        fam, ini = author.get("family") or "", author.get("initials") or author.get("given") or ""
        return f"{fam} {ini}".strip() or None
    return str(author) if author else None


def compact(pub: Dict[str, Any]) -> Dict[str, Any]:
    """Short record for one publication. Listings fetched with full=false have no authors/iuid."""
    authors = pub.get("authors")
    journal = pub.get("journal") or {}
    iuid = pub.get("iuid")
    doi = pub.get("doi")
    url = (f"{BASE}/publication/{iuid}" if iuid
           else f"https://doi.org/{doi}" if doi else None)
    return {
        "title": pub.get("title"),
        "authors": None if authors is None else {
            "first": _name(authors[0]) if authors else None,
            "last": _name(authors[-1]) if len(authors) > 1 else None,
            "count": len(authors),
        },
        "journal": journal.get("title") if isinstance(journal, dict) else journal,
        "year": _year(pub.get("published")),
        "published": pub.get("published"),
        "doi": doi,
        "pmid": pub.get("pmid"),
        "labels": _labels(pub.get("labels")),
        "iuid": iuid,
        "url": url,
    }


def _sorted(pubs: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    return sorted(pubs, key=lambda p: str(p.get("published") or ""), reverse=True)


def _limit(limit: int) -> int:
    return max(0, min(int(limit), MAX_LIMIT))


def _select(pubs: List[Dict[str, Any]], label: Optional[str], year: Optional[int],
            limit: int) -> Dict[str, Any]:
    """Filter (label AND year) -> count -> truncate. Never count after truncating."""
    matched = [p for p in pubs
               if (label is None or label in _labels(p.get("labels")))
               and (year is None or _year(p.get("published")) == int(year))]
    matched = _sorted(matched)
    out = [compact(p) for p in matched[:_limit(limit)]]
    res: Dict[str, Any] = {"matched_count": len(matched), "returned_count": len(out),
                           "publications": out}
    if len(matched) > len(out):
        res["truncated"] = (f"Showing the newest {len(out)} of {len(matched)}; "
                            f"raise limit (max {MAX_LIMIT}) for more.")
    return res


# --------------------------------------------------------------------------- labels

def _label_index(calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    url = _url("labels.json")
    data = _get(url, calls)
    if data is None:
        raise PublicationsError(f"{url} returned nothing.")
    return _require(data, "labels", url)


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", s.lower().replace("centre", "center"))


def resolve_label(name: str, calls: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Map user text to an exact facility label. Raises with suggestions when unknown.

    Accepts case, punctuation and centre/center differences ('cryo em', 'Swedish NMR Center').
    """
    calls = [] if calls is None else calls
    index = _label_index(calls)
    values = [lab["value"] for lab in index]
    sizes = {lab["value"]: lab.get("publications_count") or 0 for lab in index}
    text = (name or "").strip()
    if not text:
        raise PublicationsError("Empty label. Call list_labels to see the facility labels.")
    def found(value: str, how: str = "") -> Dict[str, Any]:
        res: Dict[str, Any] = {"label": value, "publications_count": sizes[value]}
        if value != text:
            res["note"] = f"Resolved '{text}' to the exact label '{value}'{how}."
        return res

    stripped = _NOISE.sub(" ", text).strip() or text
    for cand in dict.fromkeys((text, stripped)):
        for test in (lambda v: v == cand, lambda v: v.lower() == cand.lower(),
                     lambda v: _norm(v) == _norm(cand)):
            hits = [v for v in values if test(v)]
            if len(hits) == 1:
                return found(hits[0])
        alias = ALIASES.get(_norm(cand))
        if alias in sizes:
            how = (" (the umbrella label; unit labels such as 'NGI Short read' are separate)"
                   if alias == "National Genomics Infrastructure" else " (alias)")
            return found(alias, how)
        # Acronyms in parentheses: 'BEA' -> 'Bioinformatics and Expression Analysis (BEA)'.
        acro = [v for v in values if re.search(r"\(([^)]*)\)\s*$", v)
                and _norm(re.search(r"\(([^)]*)\)\s*$", v).group(1)) == _norm(cand)]
        if len(acro) == 1:
            return found(acro[0], " (acronym)")
    norm_map = {_norm(v): v for v in values}
    close = [norm_map[m] for m in difflib.get_close_matches(_norm(text), list(norm_map), n=5, cutoff=0.6)]
    contains = [v for v in values if text.lower() in v.lower() and v not in close]
    suggestions = (close + contains)[:8]
    hint = f" Did you mean: {', '.join(repr(s) for s in suggestions)}?" if suggestions else ""
    raise PublicationsError(
        f"Unknown facility label '{text}'.{hint} Labels must match exactly; "
        f"call list_labels to see all {len(values)}.")


def list_labels(query: Optional[str] = None) -> Dict[str, Any]:
    """All facility labels with their all-time publication counts and active years.

    query keeps labels with a word starting with it ('NGI', 'proteom'), case-insensitive.
    """
    calls: List[Dict[str, Any]] = []
    rows = []
    for lab in _label_index(calls):
        if query and not re.search(r"(?<![A-Za-z0-9])" + re.escape(query.strip()), lab["value"], re.IGNORECASE):
            continue
        ended = lab.get("ended") or None
        rows.append({
            "label": lab["value"],
            "publications_count": lab.get("publications_count"),
            "started": lab.get("started") or None,
            "ended": ended,
            "active": ended is None,
            "url": f"{BASE}/label/{_q(lab['value'])}",
        })
    rows.sort(key=lambda r: r["label"].lower())
    return {"query": query, "labels_count": len(rows), "labels": rows,
            "note": "publications_count is all-time. A paper can carry several labels, so counts "
                    "overlap; e.g. NGI unit labels and the 'National Genomics Infrastructure' umbrella.",
            "provenance": _provenance(calls)}


# --------------------------------------------------------------------------- queries

def _label_pubs(label: str, calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    url = _url(f"label/{_q(label)}.json")
    data = _get(url, calls)
    if data is None:
        raise PublicationsError(f"Label '{label}' not found at {url}.")
    return _require(data, "publications", url)


def _year_pubs(year: int, full: bool, calls: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    url = _url(f"publications/{int(year)}.json", full=None if full else "false")
    data = _get(url, calls)
    if data is None:
        raise PublicationsError(f"No publication list for year {year} at {url}.")
    return _require(data, "publications", url)


def _check_year(year: Optional[int]) -> Optional[int]:
    if year is None:
        return None
    y = int(year)
    if not 1900 <= y <= 2100:
        raise PublicationsError(f"Year {year} is not a 4-digit publication year.")
    return y


def _optional_label(label: Optional[str], calls: List[Dict[str, Any]]) -> tuple:
    if not label:
        return None, None
    res = resolve_label(label, calls)
    return res["label"], res.get("note")


def _years(calls: List[Dict[str, Any]]) -> List[int]:
    """Years that have papers, newest first (from /publications/years.json)."""
    url = _url("publications/years.json")
    return sorted((int(y) for y, n in _require(_get(url, calls), "year_counts", url) if int(n)),
                  reverse=True)


def _label_from_years(label: str, calls: List[Dict[str, Any]], need: Optional[int] = None
                      ) -> List[Dict[str, Any]]:
    """A label's papers from the compact per-year listings (~0.5 MB each, cached), newest
    year first. Stops once `need` papers are collected; need=None walks every year."""
    found: List[Dict[str, Any]] = []
    for y in _years(calls):
        if need is not None and len(found) >= need:
            break
        found += [p for p in _year_pubs(y, False, calls) if label in _labels(p.get("labels"))]
    return found


_COMPACT_NOTE = ("Big label: served from the compact per-year listings (the label file is "
                 "multi-MB and times out), so authors and IUIDs are omitted; use "
                 "get_publication(doi) for authors.")


def publications_by_label(label: str, year: Optional[int] = None, limit: int = 20) -> Dict[str, Any]:
    """Papers credited to one facility label, optionally in one year, newest first."""
    calls: List[Dict[str, Any]] = []
    year = _check_year(year)
    if not (label or "").strip():
        raise PublicationsError("A label is required. Call list_labels to see the facility labels.")
    res = resolve_label(label, calls)
    exact = res["label"]
    notes = [res["note"]] if res.get("note") else []
    big = res["publications_count"] > BIG_LABEL
    if not big:
        pubs = _label_pubs(exact, calls)
    elif year is not None:
        pubs = _year_pubs(year, False, calls)
        notes.append(_COMPACT_NOTE)
    else:
        # Walk years newest -> oldest until `limit` papers; the all-time total comes from labels.json.
        pubs = _label_from_years(exact, calls, need=_limit(limit))
        sel = _select(pubs, exact, None, limit)
        sel["matched_count"] = res["publications_count"]
        if sel["matched_count"] > sel["returned_count"]:
            sel["truncated"] = (f"Showing the newest {sel['returned_count']} of "
                                f"{sel['matched_count']}; raise limit (max {MAX_LIMIT}) or give a year.")
        else:
            sel.pop("truncated", None)
        notes.append(_COMPACT_NOTE + " matched_count is the all-time total from labels.json.")
        out = {"label": exact, "year": None, **sel, "note": " ".join(notes),
               "provenance": _provenance(calls)}
        return out
    out = {"label": exact, "year": year, **_select(pubs, exact, year, limit)}
    if notes:
        out["note"] = " ".join(notes)
    out["provenance"] = _provenance(calls)
    return out


def publications_by_year(year: int, label: Optional[str] = None, limit: int = 20,
                         with_authors: bool = False) -> Dict[str, Any]:
    """Papers published in one year (year of the 'published' date), optionally for one label.

    By default uses the fast compact listing (?full=false), which has no authors or IUIDs.
    with_authors=True fetches the full listing (~3.5 MB, slow on a bad day).
    """
    calls: List[Dict[str, Any]] = []
    year = _check_year(year)
    exact, note = _optional_label(label, calls)
    pubs = _year_pubs(year, with_authors, calls)
    out: Dict[str, Any] = {"year": year, "label": exact, **_select(pubs, exact, year, limit)}
    notes = [note] if note else []
    if not with_authors:
        notes.append("Compact listing: authors and IUIDs are omitted (authors = null). Use "
                     "with_authors=True, publications_by_label, or get_publication(doi) for authors.")
    out["note"] = " ".join(notes)
    out["provenance"] = _provenance(calls)
    return out


def _word_in(word: str, hay: str) -> bool:
    """Word-start match, like the server's prefix match ('rna' hits 'RNA-seq', not 'journal')."""
    return re.search(r"(?<![a-z0-9])" + re.escape(word), hay) is not None


def _haystack(pub: Dict[str, Any]) -> str:
    journal = pub.get("journal") or {}
    parts = [pub.get("title") or "", pub.get("doi") or "", str(pub.get("pmid") or ""),
             journal.get("title") or "" if isinstance(journal, dict) else str(journal),
             " ".join(_labels(pub.get("labels")))]
    for a in pub.get("authors") or []:
        if isinstance(a, dict):
            parts += [a.get("family") or "", a.get("given") or "", a.get("orcid") or ""]
    return " ".join(parts).lower()


def search_publications(terms: str, label: Optional[str] = None, year: Optional[int] = None,
                        limit: int = 20, all_words: bool = True) -> Dict[str, Any]:
    """Keyword search over title words, author names, DOI, PMID, journal, label words, ORCID.

    The server ORs the words and prefix-matches each one (no abstracts, no phrases).
    all_words=True (default) keeps only hits containing every word; label/year filter the
    hits locally. Filtering happens before counting.
    """
    # Quotes make the server match one exact key, so a quoted phrase finds nothing: drop them.
    words = [w for w in (t.strip("\"'") for t in (terms or "").split()) if w]
    if not words:
        raise PublicationsError("Empty search terms.")
    calls: List[Dict[str, Any]] = []
    year = _check_year(year)
    exact, note = _optional_label(label, calls)
    url = _url("search.json", terms=" ".join(words))
    data = _get(url, calls)
    if data is None:
        raise PublicationsError(f"Search failed: {url} returned nothing.")
    pubs = _require(data, "publications", url)
    notes = [note] if note else []
    hits = pubs
    if len(words) > 1:
        if all_words:
            needles = [w.lower() for w in words]
            hits = [p for p in pubs if all(_word_in(n, _haystack(p)) for n in needles)]
            notes.append(f"The server ORs words ({len(pubs)} hits); kept the {len(hits)} that "
                         "contain every word.")
        else:
            notes.append("Words are ORed: any word matches (prefix match).")
    out: Dict[str, Any] = {"terms": terms, "label": exact, "year": year,
                           "server_hits": len(pubs), **_select(hits, exact, year, limit)}
    if not out["matched_count"]:
        notes.append("No hits does not mean no such papers: search matches metadata words "
                     "(title, authors, journal, DOI, PMID, labels), not abstracts or full text. "
                     "Try fewer or shorter words; don't wrap phrases in quotes.")
    if notes:
        out["note"] = " ".join(notes)
    out["provenance"] = _provenance(calls)
    return out


def _clean_doi(text: str) -> str:
    return re.sub(r"^(https?://(dx\.)?doi\.org/|doi:\s*)", "", text.strip(), flags=re.IGNORECASE)


def get_publication(identifier: str) -> Dict[str, Any]:
    """One publication by IUID (32 hex chars), DOI (10.xxx/...) or PMID (digits).

    DOI and PMID have no direct route: they go through search and are exact-matched.
    Returns {found: False, ...} when the DB has no such paper.
    """
    calls: List[Dict[str, Any]] = []
    ident = (identifier or "").strip()
    pmid_txt = re.sub(r"^pmid:\s*", "", ident, flags=re.IGNORECASE)
    if IUID_RE.match(ident.lower()):
        kind, ident = "iuid", ident.lower()
        pub = _get(_url(f"publication/{ident}.json"), calls)
    elif pmid_txt.isdigit() or _clean_doi(ident).startswith("10."):
        kind = "pmid" if pmid_txt.isdigit() else "doi"
        ident = pmid_txt if kind == "pmid" else _clean_doi(ident)
        url = _url("search.json", terms=ident)
        data = _get(url, calls) or {"publications": []}
        hits = [p for p in _require(data, "publications", url)
                if str(p.get(kind) or "").lower() == ident.lower()]
        pub = hits[0] if hits else None
    else:
        raise PublicationsError(
            f"'{identifier}' is not an IUID (32 hex chars), DOI (10.xxxx/...) or PMID (digits). "
            "Use search_publications for titles or authors.")
    if not pub:
        return {"identifier": ident, "type": kind, "found": False,
                "note": "Not in the Publications DB. It lists only papers that used SciLifeLab "
                        "infrastructure; the paper may be in publications-affiliated.scilifelab.se.",
                "provenance": _provenance(calls)}
    rec = compact(pub)
    authors = pub.get("authors") or []
    rec["authors_list"] = [_name(a) for a in authors[:25]]
    if len(authors) > 25:
        rec["authors_list_truncated"] = f"First 25 of {len(authors)} authors."
    journal = pub.get("journal") or {}
    if isinstance(journal, dict):
        rec["journal_details"] = {k: journal.get(k) for k in ("title", "issn", "volume", "issue", "pages")}
    rec["type"] = pub.get("type")
    abstract = re.sub(r"<[^>]+>", "", pub.get("abstract") or "").strip()
    if abstract:
        rec["abstract"] = abstract[:1500] + (" ... [truncated]" if len(abstract) > 1500 else "")
    rec["xrefs"] = pub.get("xrefs") or []
    return {"identifier": ident, "type": kind, "found": True, "publication": rec,
            "provenance": _provenance(calls)}


def publication_counts(by: str = "year", year: Optional[int] = None, label: Optional[str] = None,
                       top: Optional[int] = None) -> Dict[str, Any]:
    """Counts per year (optionally for one label) or per label (all-time or for one year)."""
    calls: List[Dict[str, Any]] = []
    year = _check_year(year)
    out: Dict[str, Any] = {"by": by}
    if by == "year":
        res = resolve_label(label, calls) if label else None
        if res:
            exact = res["label"]
            notes = [res["note"]] if res.get("note") else []
            if res["publications_count"] <= BIG_LABEL:
                pubs = _label_pubs(exact, calls)
            elif year is not None:
                pubs = [p for p in _year_pubs(year, False, calls) if exact in _labels(p.get("labels"))]
                notes.append("Big label: counted from the compact year listing.")
            else:
                pubs = _label_from_years(exact, calls)
                notes.append("Big label: counted from the compact per-year listings (cached).")
            counter = collections.Counter(_year(p.get("published")) for p in pubs)
            out["label"] = exact
            if notes:
                out["note"] = " ".join(notes)
        else:
            url = _url("publications/years.json")
            data = _get(url, calls)
            counter = collections.Counter(
                {int(y): int(n) for y, n in _require(data, "year_counts", url)})
        if year is None:
            out["all_years_total"] = sum(counter.values())
        counts = [{"year": y, "count": n}
                  for y, n in sorted(counter.items(), key=lambda kv: -(kv[0] or 0))]
        if year is not None:
            counts = [c for c in counts if c["year"] == year] or [{"year": year, "count": 0}]
        out["counts"] = counts
        out["caveat"] = ("Year = year of the 'published' date, which can be a future issue date "
                         "(e.g. 2027) or a partial date. The current year is incomplete.")
    elif by == "label":
        if year is None:
            counts = [{"label": lab["value"], "count": lab.get("publications_count") or 0}
                      for lab in _label_index(calls)]
            out["scope"] = "all years"
        else:
            pubs = _year_pubs(year, False, calls)
            counter = collections.Counter(lab for p in pubs for lab in _labels(p.get("labels")))
            counts = [{"label": k, "count": v} for k, v in counter.items()]
            out.update(year=year, distinct_publications=len(pubs),
                       unlabelled=sum(1 for p in pubs if not _labels(p.get("labels"))))
        if label:
            exact, _ = _optional_label(label, calls)
            counts = [c for c in counts if c["label"] == exact] or [{"label": exact, "count": 0}]
        counts.sort(key=lambda c: (-c["count"], c["label"].lower()))
        out["labels_with_publications"] = sum(1 for c in counts if c["count"])
        if top is not None:
            counts = counts[:max(1, int(top))]
        out["counts"] = counts
        out["caveat"] = ("A paper can carry several labels, so label counts overlap and do not sum "
                         "to the number of papers. NGI has both an umbrella label and unit labels.")
    else:
        raise PublicationsError("by must be 'year' or 'label'.")
    out["provenance"] = _provenance(calls)
    return out


def researcher_publications(orcid: str, label: Optional[str] = None, year: Optional[int] = None,
                            limit: int = 20) -> Dict[str, Any]:
    """Papers in the DB linked to one researcher, by ORCID (or researcher IUID)."""
    calls: List[Dict[str, Any]] = []
    ident = re.sub(r"^https?://orcid\.org/", "", (orcid or "").strip(), flags=re.IGNORECASE)
    if not (ORCID_RE.match(ident) or IUID_RE.match(ident.lower())):
        raise PublicationsError(f"'{orcid}' is not an ORCID (0000-0000-0000-0000) or researcher IUID.")
    year = _check_year(year)
    exact, _ = _optional_label(label, calls)
    url = _url(f"researcher/{ident}.json")
    data = _get(url, calls)
    if data is None:
        return {"researcher": ident, "found": False,
                "note": "No researcher with this ORCID in the DB. Only authors whose ORCID the DB "
                        "knows are listed; try search_publications with the family name.",
                "provenance": _provenance(calls)}
    pubs = _require(data, "publications", url)
    who = {"name": f"{data.get('given') or ''} {data.get('family') or ''}".strip(),
           "orcid": data.get("orcid"), "affiliations": data.get("affiliations") or []}
    return {"researcher": who, "found": True, "label": exact, "year": year,
            **_select(pubs, exact, year, limit), "provenance": _provenance(calls)}


# --------------------------------------------------------------------------- CLI

def main(argv: Optional[List[str]] = None) -> int:
    global USE_CACHE
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--no-cache", action="store_true", help="bypass the disk cache")
    sub = p.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("labels")
    s.add_argument("--query")
    s = sub.add_parser("search")
    s.add_argument("terms", nargs="+")
    s.add_argument("--label")
    s.add_argument("--year", type=int)
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--any-word", action="store_true", help="keep the server's OR semantics")
    s = sub.add_parser("label")
    s.add_argument("label")
    s.add_argument("--year", type=int)
    s.add_argument("--limit", type=int, default=20)
    s = sub.add_parser("year")
    s.add_argument("year", type=int)
    s.add_argument("--label")
    s.add_argument("--limit", type=int, default=20)
    s.add_argument("--with-authors", action="store_true")
    s = sub.add_parser("get")
    s.add_argument("identifier")
    s = sub.add_parser("counts")
    s.add_argument("--by", choices=("year", "label"), default="year")
    s.add_argument("--year", type=int)
    s.add_argument("--label")
    s.add_argument("--top", type=int)
    s = sub.add_parser("researcher")
    s.add_argument("orcid")
    s.add_argument("--label")
    s.add_argument("--year", type=int)
    s.add_argument("--limit", type=int, default=20)

    a = p.parse_args(argv)
    if a.no_cache:
        USE_CACHE = False
    try:
        if a.cmd == "labels":
            out = list_labels(a.query)
        elif a.cmd == "search":
            out = search_publications(" ".join(a.terms), a.label, a.year, a.limit, not a.any_word)
        elif a.cmd == "label":
            out = publications_by_label(a.label, a.year, a.limit)
        elif a.cmd == "year":
            out = publications_by_year(a.year, a.label, a.limit, a.with_authors)
        elif a.cmd == "get":
            out = get_publication(a.identifier)
        elif a.cmd == "counts":
            out = publication_counts(a.by, a.year, a.label, a.top)
        else:
            out = researcher_publications(a.orcid, a.label, a.year, a.limit)
    except PublicationsError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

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
    python3 publications_client.py selftest                   # API drift check (4 live calls)

Add --no-cache to bypass the disk cache. The site is slow and flaky, so every GET is
cached for 24 h in ~/.cache/stolt/publications/ (override with STOLT_CACHE_DIR), uses a
30 s timeout per attempt, one retry, and one 50 s budget per tool call. When the site is
down, a cached copy up to 7 days old is returned with stale: true rather than failing.

Every result carries provenance: the exact URLs called, when they were retrieved and
whether the copy came from the cache.
"""

from __future__ import annotations

import argparse
import collections
import contextvars
import difflib
import functools
import hashlib
import http.client
import json
import os
import re
import socket
import sys
import threading
import time
import unicodedata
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
CALL_DEADLINE = 50.0     # seconds for one tool call, all GETs included (MCP clients wait ~60 s)
STALE_MAX = 7 * 24 * 3600   # never answer from a cached copy older than this
CACHE_MAX_BYTES = 200 * 1024 * 1024
SEARCH_CACHE_MAX_BYTES = 1024 * 1024  # broad searches are big and rarely repeated: don't cache
NGI_UMBRELLA = "National Genomics Infrastructure"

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


_call_until: contextvars.ContextVar[Optional[float]] = contextvars.ContextVar(
    "publications_call_until", default=None)


def _tool(fn):
    """One CALL_DEADLINE budget per public call (shared by all its GETs), and a top-level
    stale flag + warning when any answer came from an expired cache copy."""
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        token = None
        if _call_until.get() is None:
            token = _call_until.set(time.monotonic() + CALL_DEADLINE)
        try:
            out = fn(*args, **kwargs)
        finally:
            if token is not None:
                _call_until.reset(token)
        calls = (out.get("provenance") or {}).get("calls") or [] if isinstance(out, dict) else []
        stale = [c for c in calls if c.get("stale")]
        if stale:
            oldest = min(c["retrieved_at"] for c in stale)
            warning = (f"STALE: the live site failed, so this answer uses cached data from {oldest} "
                       "(older than 24 h). Say so when reporting numbers.")
            out = {"stale": True, **out}
            out["note"] = " ".join(x for x in (warning, out.get("note")) if x)
        return out
    return wrapper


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
    """A valid cache entry for url, or None (missing, corrupt or foreign files are ignored)."""
    try:
        with open(_cache_path(url), encoding="utf-8") as fh:
            entry = json.load(fh)
    except (OSError, ValueError):
        return None
    if (isinstance(entry, dict) and entry.get("url") == url
            and isinstance(entry.get("saved"), (int, float)) and not isinstance(entry["saved"], bool)
            and isinstance(entry.get("retrieved_at"), str)
            and isinstance(entry.get("data"), dict)):
        return entry
    return None


_CACHE_FILE_RE = re.compile(r"^[0-9a-f]{40}\.json(\.\d+\.\d+\.tmp)?$")
_last_prune = 0.0


def _prune_cache() -> None:
    """Delete our cache files older than STALE_MAX, then the oldest until under CACHE_MAX_BYTES.
    Runs at most every 10 minutes per process."""
    global _last_prune
    if time.time() - _last_prune < 600:
        return
    _last_prune = time.time()
    files = []
    for e in os.scandir(CACHE_DIR):
        if e.is_file() and _CACHE_FILE_RE.match(e.name):
            st = e.stat()
            files.append((st.st_mtime, st.st_size, e.path))
    files.sort()
    total = sum(size for _, size, _ in files)
    for mtime, size, path in files:
        if time.time() - mtime < STALE_MAX and total <= CACHE_MAX_BYTES:
            break
        try:
            os.remove(path)
            total -= size
        except OSError:
            pass


def _cache_write(url: str, data: Any, retrieved_at: str) -> None:
    try:
        body = json.dumps({"url": url, "retrieved_at": retrieved_at, "saved": time.time(),
                           "data": data})
        if "/search.json" in url and len(body) > SEARCH_CACHE_MAX_BYTES:
            return
        os.makedirs(CACHE_DIR, exist_ok=True)
        path = _cache_path(url)
        tmp = f"{path}.{os.getpid()}.{threading.get_ident()}.tmp"
        try:
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(body)
            os.replace(tmp, path)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)
        _prune_cache()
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


DEFAULT_ADVICE = "The site is often slow; try again in a minute."


def _get(url: str, calls: List[Dict[str, Any]], use_cache: Optional[bool] = None,
         advice: str = DEFAULT_ADVICE, until: Optional[float] = None) -> Optional[Any]:
    """GET JSON with cache, timeout, one retry and an overall deadline.

    Returns None when the resource does not exist (404 or redirect to the home page).
    Timeouts, 5xx, HTML/invalid JSON, truncated reads and TLS errors are retried once, then
    a stale cached copy (at most STALE_MAX old) is used if there is one. Other 4xx fail at
    once. The deadline is the earliest of DEADLINE, `until` and the tool call's budget.
    Appends {url, retrieved_at, from_cache} to `calls` for provenance.
    """
    use_cache = USE_CACHE if use_cache is None else use_cache
    cached = _cache_read(url) if use_cache else None
    if cached and time.time() - cached.get("saved", 0) < CACHE_TTL:
        calls.append({"url": url, "retrieved_at": cached["retrieved_at"], "from_cache": True})
        return cached["data"]

    start = time.monotonic()
    deadline = min(x for x in (start + DEADLINE, until, _call_until.get()) if x is not None)
    last_err: Optional[BaseException] = None
    for attempt in (1, 2):
        if attempt == 2 and isinstance(last_err, (urllib.error.HTTPError, PublicationsError)):
            time.sleep(RETRY_BACKOFF)  # 5xx or maintenance page: give the server a moment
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
        except (PublicationsError, http.client.HTTPException, socket.timeout, TimeoutError,
                OSError) as e:  # OSError covers URLError, ConnectionError and ssl.SSLError
            last_err = e
            continue
        retrieved_at = _now()
        if data is not None and use_cache:
            _cache_write(url, data, retrieved_at)
        calls.append({"url": url, "retrieved_at": retrieved_at, "from_cache": False})
        return data

    took = time.monotonic() - start
    too_old = cached is not None and time.time() - cached["saved"] > STALE_MAX
    if cached and not too_old:  # a stale copy beats no answer on a flaky site
        calls.append({"url": url, "retrieved_at": cached["retrieved_at"], "from_cache": True,
                      "stale": True,
                      "warning": f"Live call failed ({last_err}); using a cached copy from "
                                 f"{cached['retrieved_at']} (past the 24 h cache lifetime); numbers may be slightly out of date."})
        return cached["data"]
    if last_err is None:
        reason = "no time left in the overall deadline"
    elif isinstance(last_err, urllib.error.HTTPError):
        reason = f"HTTP {last_err.code} {last_err.reason}"
    elif isinstance(last_err, urllib.error.URLError):
        reason = str(last_err.reason)
    else:
        reason = f"{type(last_err).__name__}: {last_err}"
    old = (f" The cached copy from {cached['retrieved_at']} is too old to use."
           if too_old else "")
    raise PublicationsError(
        f"Publications DB unavailable or too slow: {url} failed after 2 attempts in "
        f"{took:.0f} s ({_clip(reason, 200)}).{old} {advice}")


def _clip(text: Any, n: int = 100) -> str:
    """Echo user input / server text in errors without flooding the agent."""
    t = str(text)
    return t if len(t) <= n else t[:n] + f"... [{len(t)} chars]"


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


def _int(value: Any, name: str) -> int:
    """int() that reports bad input as a PublicationsError instead of a raw ValueError."""
    if isinstance(value, bool):
        raise PublicationsError(f"{name} must be a whole number, not {value}.")
    try:
        return int(str(value).strip()) if isinstance(value, str) else int(value)
    except (TypeError, ValueError):
        raise PublicationsError(f"{name} must be a whole number, not '{_clip(value)}'.") from None


def _limit(limit: int) -> int:
    return max(0, min(_int(limit, "limit"), MAX_LIMIT))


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


def _fold(s: str) -> str:
    """Lower-case and drop accents: 'Umeå' -> 'umea', 'Örebro' -> 'orebro'."""
    decomposed = unicodedata.normalize("NFKD", s or "")
    return "".join(c for c in decomposed if not unicodedata.combining(c)).lower()


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]", "", _fold(s).replace("centre", "center"))


def _words(s: str) -> List[str]:
    return re.findall(r"[a-z0-9]+", _fold(s).replace("centre", "center"))


def _starts_all(query: str, label: str) -> bool:
    """Every query word starts a word of the label ('Swedish NMR' -> 'Swedish NMR Centre')."""
    qw, lw = _words(query), _words(label)
    return bool(qw) and all(any(w.startswith(q) for w in lw) for q in qw)


def resolve_label(name: str, calls: Optional[List[Dict[str, Any]]] = None) -> Dict[str, Any]:
    """Map user text to an exact facility label. Raises with suggestions when unknown.

    Accepts case, punctuation and centre/center differences ('cryo em', 'Swedish NMR Center').
    """
    calls = [] if calls is None else calls
    index = _label_index(calls)
    values = [lab["value"] for lab in index]
    sizes = {lab["value"]: lab.get("publications_count") or 0 for lab in index}
    text = str(name or "").strip()
    if not text:
        raise PublicationsError("Empty label. Call list_labels to see the facility labels.")

    def found(value: str, how: str = "") -> Dict[str, Any]:
        res: Dict[str, Any] = {"label": value, "publications_count": sizes[value]}
        notes = [f"Resolved '{text}' to the exact label '{value}'{how}."] if value != text else []
        if value == NGI_UMBRELLA:
            notes.append(f"'{NGI_UMBRELLA}' is the NGI umbrella label; NGI unit labels (e.g. "
                         "'NGI Short read') are separate and overlap with it.")
        if notes:
            res["note"] = " ".join(notes)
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
            return found(alias, " (alias)")
        # Acronyms in parentheses: 'BEA' -> 'Bioinformatics and Expression Analysis (BEA)'.
        acro = [v for v in values if re.search(r"\(([^)]*)\)\s*$", v)
                and _norm(re.search(r"\(([^)]*)\)\s*$", v).group(1)) == _norm(cand)]
        if len(acro) == 1:
            return found(acro[0], " (acronym)")
        starts = [v for v in values if _starts_all(cand, v)]
        if len(starts) == 1:
            return found(starts[0], " (the only label containing all these words)")
    starts = [v for v in values if _starts_all(stripped, v)]
    contains = [v for v in values if _norm(stripped) and _norm(stripped) in _norm(v) and v not in starts]
    norm_map = {_norm(v): v for v in values}
    close = [norm_map[m] for m in difflib.get_close_matches(_norm(text), list(norm_map), n=5, cutoff=0.6)]
    suggestions = list(dict.fromkeys(starts + contains + close))[:8]
    hint = f" Did you mean: {', '.join(repr(s) for s in suggestions)}?" if suggestions else ""
    raise PublicationsError(
        f"Unknown or ambiguous facility label '{_clip(text)}'.{hint} Labels must match exactly; "
        f"call list_labels to see all {len(values)}.")


@_tool
def list_labels(query: Optional[str] = None) -> Dict[str, Any]:
    """All facility labels with their all-time publication counts and active years.

    query (case/accent-insensitive) keeps labels whose words start with the query words
    ('NGI', 'proteom', 'umea'), labels containing it once punctuation is ignored ('cryo em',
    'single-cell'), and the label a common name stands for ('NGI' -> National Genomics
    Infrastructure, 'NBIS', 'NMR center').
    """
    calls: List[Dict[str, Any]] = []
    rows = []
    q = str(query or "").strip()
    qn = _norm(q)
    alias = ALIASES.get(qn)
    for lab in _label_index(calls):
        v = lab["value"]
        # Punctuation-blind substring only for longer queries: 'ngi' is inside 'engineering'.
        if q and not (_starts_all(q, v) or (len(qn) >= 5 and qn in _norm(v)) or v == alias):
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
    return {"query": q or None, "labels_count": len(rows), "labels": rows,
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
    y = _int(year, "year")
    if not 1900 <= y <= 2100:
        raise PublicationsError(f"Year {_clip(year)} is not a 4-digit publication year.")
    return y


def _optional_label(label: Optional[str], calls: List[Dict[str, Any]]) -> tuple:
    if not str(label or "").strip():
        return None, None
    res = resolve_label(label, calls)
    return res["label"], res.get("note")


def _years(calls: List[Dict[str, Any]]) -> List[int]:
    """Years that have papers, newest first (from /publications/years.json)."""
    url = _url("publications/years.json")
    return sorted((int(y) for y, n in _require(_get(url, calls), "year_counts", url) if int(n)),
                  reverse=True)


def _label_from_years(label: str, calls: List[Dict[str, Any]], need: Optional[int] = None
                      ) -> tuple:
    """A label's papers from the compact per-year listings (~0.5 MB each, cached), newest
    year first. Stops once `need` papers are collected; need=None walks every year.
    Cached years are always used; live fetches share the tool call's CALL_DEADLINE.

    Returns (papers, incomplete_years). Years that failed or did not fit in the overall
    deadline are listed instead of failing the whole answer; raises if no year worked.
    """
    found: List[Dict[str, Any]] = []
    incomplete: List[int] = []
    years = _years(calls)
    done = 0
    last_err: Optional[Exception] = None
    for y in years:
        if need is not None and len(found) >= need:
            break
        url = _url(f"publications/{y}.json", full="false")
        try:
            data = _get(url, calls)
            pubs = _require(data, "publications", url) if data is not None else []
        except PublicationsError as e:
            last_err = e
            incomplete.append(y)
            continue
        done += 1
        found += [p for p in pubs if label in _labels(p.get("labels"))]
    if not done and years and need != 0:
        raise PublicationsError(f"Could not read any year listing for '{label}': {last_err}")
    return found, incomplete


def _incomplete_note(incomplete: List[int]) -> str:
    return (f"INCOMPLETE: years {', '.join(map(str, incomplete))} could not be fetched in time "
            "(slow site); counts for them are missing. Retry later: fetched years are cached.")


_COMPACT_NOTE = ("Big label: served from the compact per-year listings (the label file is "
                 "multi-MB and times out), so authors and IUIDs are omitted; use "
                 "get_publication(doi) for authors.")


@_tool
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
        need = _limit(limit)
        pubs, incomplete = _label_from_years(exact, calls, need=need) if need else ([], [])
        if incomplete:
            notes.append(_incomplete_note(incomplete))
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


@_tool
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
    """The fields the server's search indexes, accent-folded and lower-cased."""
    journal = pub.get("journal") or {}
    parts = [pub.get("title") or "", pub.get("doi") or "", str(pub.get("pmid") or ""),
             str(pub.get("published") or ""), str(pub.get("epublished") or ""),
             " ".join(_labels(pub.get("labels")))]
    if isinstance(journal, dict):
        parts += [str(journal.get(k) or "") for k in ("title", "issn", "issn-l")]
    else:
        parts.append(str(journal))
    notes = pub.get("notes")
    parts += [str(n) for n in notes] if isinstance(notes, list) else [str(notes or "")]
    for x in pub.get("xrefs") or []:
        if isinstance(x, dict):
            parts += [str(x.get("db") or ""), str(x.get("key") or "")]
    for a in pub.get("authors") or []:
        if isinstance(a, dict):
            parts += [a.get("family") or "", a.get("given") or "", a.get("orcid") or ""]
    return _fold(" ".join(parts))


SEARCH_ADVICE = ("Search downloads every paper matching a word, so short or common words are slow. "
                 "Use longer, rarer words; label and year filters are applied locally and do not "
                 "make the server faster.")


@_tool
def search_publications(terms: str, label: Optional[str] = None, year: Optional[int] = None,
                        limit: int = 20, all_words: bool = True) -> Dict[str, Any]:
    """Keyword search over title words, author names, DOI, PMID, journal, label words, ORCID.

    The server ORs the words and prefix-matches each one (no abstracts, no phrases).
    all_words=True (default) sends only the longest word (every all-words match contains it)
    and keeps the hits containing every word; label/year filter the hits locally.
    Filtering happens before counting.
    """
    # Quotes make the server match one exact key, so a quoted phrase finds nothing: drop them.
    words = [w for w in (t.strip("\"'") for t in str(terms or "").split()) if w]
    if not words:
        raise PublicationsError("Empty search terms.")
    calls: List[Dict[str, Any]] = []
    year = _check_year(year)
    exact, note = _optional_label(label, calls)
    multi_and = all_words and len(words) > 1
    sent = max(words, key=len) if multi_and else " ".join(words)
    url = _url("search.json", terms=sent)
    data = _get(url, calls, advice=SEARCH_ADVICE)
    if data is None:
        raise PublicationsError(f"Search failed: {url} returned nothing.")
    pubs = _require(data, "publications", url)
    notes = [note] if note else []
    hits = pubs
    if multi_and:
        needles = [_fold(w) for w in words]
        hits = [p for p in pubs if all(_word_in(n, _haystack(p)) for n in needles)]
        notes.append(f"Sent only the longest word '{sent}' to the server ({len(pubs)} hits); kept "
                     f"the {len(hits)} that contain every word (word-start match).")
    elif len(words) > 1:
        notes.append("Words are ORed: any word matches (prefix match).")
    out: Dict[str, Any] = {"terms": _clip(terms), "sent_to_server": sent, "label": exact, "year": year,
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
    """'https://doi.org/10.1111/NPH.71745.' -> '10.1111/NPH.71745' (DOIs are case-insensitive)."""
    t = urllib.parse.unquote(text.strip())
    t = re.sub(r"^((https?://)?(dx\.)?doi\.org/|doi:\s*)", "", t, flags=re.IGNORECASE)
    return t.strip().rstrip(".,;)")


@_tool
def get_publication(identifier: str) -> Dict[str, Any]:
    """One publication by IUID (32 hex chars), DOI (10.xxx/...) or PMID (digits).

    DOI and PMID have no direct route: they go through search and are exact-matched.
    Returns {found: False, ...} when the DB has no such paper.
    """
    calls: List[Dict[str, Any]] = []
    duplicates: List[Dict[str, Any]] = []
    ident = str(identifier if identifier is not None else "").strip()
    if not ident:
        raise PublicationsError("Empty identifier: give a DOI, PMID or 32-character IUID.")
    pmid_txt = re.sub(r"^pmid[:\s]*", "", ident, flags=re.IGNORECASE)
    if IUID_RE.match(ident.lower()):
        kind, ident = "iuid", ident.lower()
        pub = _get(_url(f"publication/{ident}.json"), calls)
    elif pmid_txt.isdigit() or _clean_doi(ident).startswith("10."):
        kind = "pmid" if pmid_txt.isdigit() else "doi"
        ident = pmid_txt if kind == "pmid" else _clean_doi(ident)
        url = _url("search.json", terms=ident)
        data = _get(url, calls) or {"publications": []}
        hits = _sorted([p for p in _require(data, "publications", url)
                        if str(p.get(kind) or "").lower() == ident.lower()])
        pub = hits[0] if hits else None
        duplicates = [{"iuid": p.get("iuid"), "published": p.get("published"),
                       "labels": _labels(p.get("labels"))} for p in hits[1:]]
    else:
        raise PublicationsError(
            f"'{_clip(ident)}' is not an IUID (32 hex chars), DOI (10.xxxx/...) or PMID (digits). "
            "Use search_publications for titles or authors.")
    if not pub:
        return {"identifier": ident, "type": kind, "found": False,
                "note": "Not in the Publications DB. It lists only papers that used SciLifeLab "
                        "infrastructure; the paper may be in publications-affiliated.scilifelab.se.",
                "provenance": _provenance(calls)}
    rec = compact(pub)
    for d in duplicates:  # the same paper entered twice can carry different facility labels
        for lab, qual in d["labels"].items():
            if rec["labels"].get(lab) is None:
                rec["labels"][lab] = qual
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
    out = {"identifier": ident, "type": kind, "found": True, "publication": rec}
    if duplicates:
        out["duplicates"] = duplicates
        out["note"] = (f"The DB has {len(duplicates) + 1} entries with this {kind.upper()}; showing "
                       "the newest, with labels merged from all entries. Count the paper once.")
    out["provenance"] = _provenance(calls)
    return out


_ENTRIES = "Counts are DB entries; a few DOIs have 2-3 entries."


@_tool
def publication_counts(by: str = "year", year: Optional[int] = None, label: Optional[str] = None,
                       top: Optional[int] = None) -> Dict[str, Any]:
    """Counts per year (optionally for one label) or per label (all-time or for one year)."""
    if by not in ("year", "label"):
        raise PublicationsError(f"by must be 'year' or 'label', not '{_clip(by)}'.")
    if top is not None:
        top = _int(top, "top")
        if top < 1:
            raise PublicationsError(f"top must be 1 or more (got {top}); omit it for all labels.")
    calls: List[Dict[str, Any]] = []
    year = _check_year(year)
    out: Dict[str, Any] = {"by": by}
    if by == "year":
        res = resolve_label(label, calls) if str(label or "").strip() else None
        if res:
            exact = res["label"]
            notes = [res["note"]] if res.get("note") else []
            if res["publications_count"] <= BIG_LABEL:
                pubs = _label_pubs(exact, calls)
            elif year is not None:
                pubs = [p for p in _year_pubs(year, False, calls) if exact in _labels(p.get("labels"))]
                notes.append("Big label: counted from the compact year listing.")
            else:
                pubs, incomplete = _label_from_years(exact, calls)
                notes.append("Big label: counted from the compact per-year listings (cached).")
                if incomplete:
                    out["incomplete_years"] = incomplete
                    notes.append(_incomplete_note(incomplete))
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
            if out.get("incomplete_years"):
                out["all_years_total_note"] = "Lower bound: some years are missing."
        counts = [{"year": y, "count": n}
                  for y, n in sorted(counter.items(), key=lambda kv: -(kv[0] or 0))]
        if year is not None:
            counts = [c for c in counts if c["year"] == year] or [{"year": year, "count": 0}]
        out["counts"] = counts
        out["caveat"] = ("Year = year of the 'published' date, which can be a future issue date "
                         "(e.g. 2027) or a partial date. The current year is incomplete. " + _ENTRIES)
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
        exact, note = _optional_label(label, calls)
        if note:
            out["note"] = note
        if exact:
            counts = [c for c in counts if c["label"] == exact] or [{"label": exact, "count": 0}]
        counts.sort(key=lambda c: (-c["count"], c["label"].lower()))
        out["labels_with_publications"] = sum(1 for c in counts if c["count"])
        if top is not None:
            counts = counts[:top]
        out["counts"] = counts
        out["caveat"] = ("A paper can carry several labels, so label counts overlap and do not sum "
                         "to the number of papers. NGI has both an umbrella label and unit labels. "
                         + _ENTRIES)
    out["provenance"] = _provenance(calls)
    return out


def _clean_orcid(text: str) -> str:
    """'https://orcid.org/0000-0002-9383-320x' / '0000000293833209' -> '0000-0002-9383-3209'."""
    t = re.sub(r"^(https?://)?(www\.)?orcid\.org/", "", text.strip(), flags=re.IGNORECASE)
    if IUID_RE.match(t.lower()):
        return t.lower()
    t = t.upper()
    if re.fullmatch(r"\d{15}[\dX]", t):
        t = "-".join(t[i:i + 4] for i in range(0, 16, 4))
    return t


@_tool
def researcher_publications(orcid: str, label: Optional[str] = None, year: Optional[int] = None,
                            limit: int = 20) -> Dict[str, Any]:
    """Papers in the DB linked to one researcher, by ORCID (or researcher IUID)."""
    calls: List[Dict[str, Any]] = []
    ident = _clean_orcid(str(orcid or ""))
    if not (ORCID_RE.match(ident) or IUID_RE.match(ident)):
        raise PublicationsError(
            f"'{_clip(orcid)}' is not an ORCID (0000-0000-0000-0000) or researcher IUID.")
    year = _check_year(year)
    exact, label_note = _optional_label(label, calls)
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
    out = {"researcher": who, "found": True, "label": exact, "year": year,
           **_select(pubs, exact, year, limit)}
    if label_note:
        out["note"] = label_note
    out["provenance"] = _provenance(calls)
    return out


def selftest() -> Dict[str, Any]:
    """Live probe of the routes this client depends on (no cache): JSON content type and the
    keys the code reads. For drift monitoring; 4 small requests."""
    probes = [
        ("labels.json", {}, "labels", {"value", "publications_count"}),
        ("publications/years.json", {}, "year_counts", None),
        ("publications/2024.json", {"full": "false"}, "publications",
         {"title", "published", "labels", "doi", "pmid", "journal"}),
        ("search.json", {"terms": "10.1111/nph.71745"}, "publications",
         {"title", "published", "labels", "doi", "pmid", "iuid", "authors"}),
    ]
    checks = []
    for path, params, key, item_keys in probes:
        url, calls, t0 = _url(path, **params), [], time.monotonic()
        problem = None
        try:
            data = _get(url, calls, use_cache=False)  # _fetch_once rejects non-JSON content types
            items = _require(data, key, url)
            if not isinstance(items, list) or not items:
                problem = f"'{key}' is empty or not a list"
            elif item_keys and not isinstance(items[0], dict):
                problem = f"'{key}' items are not objects"
            elif item_keys and item_keys - set(items[0]):
                problem = f"missing keys in '{key}' items: {sorted(item_keys - set(items[0]))}"
            elif path == "search.json" and not any(
                    str(p.get("doi")).lower() == "10.1111/nph.71745" for p in items):
                problem = "known DOI 10.1111/nph.71745 not found by search"
        except PublicationsError as e:
            problem = str(e)
        checks.append({"url": url, "ok": problem is None,
                       "seconds": round(time.monotonic() - t0, 1), "problem": problem})
    return {"ok": all(c["ok"] for c in checks), "checked_at": _now(), "checks": checks}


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
    sub.add_parser("selftest", help="live check of the API routes and fields (no cache)")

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
        elif a.cmd == "selftest":
            out = selftest()
            print(json.dumps(out, ensure_ascii=False, indent=2))
            return 0 if out["ok"] else 1
        else:
            out = researcher_publications(a.orcid, a.label, a.year, a.limit)
    except PublicationsError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False, indent=2))
        return 1
    except Exception as e:  # never show a raw traceback to the agent
        print(json.dumps({"error": f"Internal error ({type(e).__name__}): {e}"},
                         ensure_ascii=False, indent=2))
        return 1
    print(json.dumps(out, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())

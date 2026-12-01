"""Small client for the public AIDA Data Hub metadata API (https://datahub.aida.scilifelab.se).

AIDA Data Hub (SciLifeLab/NBIS) shares medical imaging datasets (radiology and pathology)
for AI research. The metadata of every dataset is public in one JSON file; the images
themselves are under controlled access and are never downloaded by this client.

Standard library only. Used by server.py; also runs as a CLI:

    python3 aida_datahub_client.py summary
    python3 aida_datahub_client.py list --modality SM --organ breast
    python3 aida_datahub_client.py list --area pathology --status Completed
    python3 aida_datahub_client.py list --published-year 2024 --sort size --limit 5
    python3 aida_datahub_client.py search "femur fracture"
    python3 aida_datahub_client.py search "Linköping"      # institutions, accent-insensitive
    python3 aida_datahub_client.py get AFFAI
    python3 aida_datahub_client.py get 10.23698/aida/brln
    python3 aida_datahub_client.py --refresh summary     # bypass the caches

The metadata file is fetched once per process and kept in memory. It is also cached on
disk for 24 h in ~/.cache/stolt/aida-datahub/ (override with AIDA_CACHE_DIR, disable with
AIDA_DISK_CACHE=0). Every result carries provenance: source, the exact URL, retrieval time.
"""

from __future__ import annotations

import argparse
import difflib
import html
import http.client
import json
import math
import os
import re
import sys
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

SITE = "https://datahub.aida.scilifelab.se"
METADATA_URL = f"{SITE}/api/1.0/metadata.json"
ACCESS_URL = f"{SITE}/data/"
SCAPIS_ACCESS_URL = f"{SITE}/datasets/scapis/#access"
REMS_HELP_URL = "https://docs.datahub.aida.scilifelab.se/data/data-sharing-request/"
DOI_PREFIX = "10.23698/aida/"
SOURCE_NAME = "AIDA Data Hub (SciLifeLab/NBIS), metadata API v1.0"
USER_AGENT = "stolt-agent-toolkit/0.1"
TIMEOUT = 30
CACHE_TTL = 24 * 3600
MAX_TEXT = 1500
NOT_REPORTED = "not reported"
METADATA_LICENCE = (
    "Metadata is public. Images are NOT public: every dataset is 'Controlled access' and "
    "needs an approved application / data sharing agreement (see each dataset's access)."
)

# DICOM modality codes used in the catalogue, plus a few likely future ones.
MODALITIES = {
    "CT": "Computed tomography",
    "MR": "Magnetic resonance imaging (MRI)",
    "CR": "Computed radiography (X-ray)",
    "DX": "Digital radiography (X-ray)",
    "MG": "Mammography",
    "SM": "Slide microscopy: whole-slide pathology images (WSI)",
    "Synthetic CT": "CT synthesised from MR (sCT), not a real CT scan",
    "US": "Ultrasound",
    "PT": "Positron emission tomography (PET)",
    "NM": "Nuclear medicine",
}

# User words -> catalogue modality codes.
MODALITY_ALIASES = {
    "wsi": ["SM"], "whole slide": ["SM"], "whole-slide": ["SM"], "slide": ["SM"],
    "pathology slide": ["SM"], "histology": ["SM"], "histopathology": ["SM"],
    "microscopy": ["SM"], "digital pathology": ["SM"], "sm": ["SM"],
    "x-ray": ["CR", "DX"], "xray": ["CR", "DX"], "radiograph": ["CR", "DX"],
    "radiography": ["CR", "DX"], "cr": ["CR"], "dx": ["DX"],
    "mammography": ["MG"], "mammogram": ["MG"], "mg": ["MG"],
    "mri": ["MR"], "mr": ["MR"], "magnetic resonance": ["MR"],
    "ct": ["CT"], "computed tomography": ["CT"], "cat scan": ["CT"],
    "synthetic ct": ["Synthetic CT"], "sct": ["Synthetic CT"],
    "ultrasound": ["US"], "pet": ["PT"],
}

# User words (accent-folded) -> catalogue organ names. Kept small and explicit.
ORGAN_ALIASES = {
    "head": ["Brain", "Skull"], "chest": ["Lung", "Heart"], "thorax": ["Lung", "Heart"],
    "bowel": ["Colon", "Rectum"], "lunga": ["Lung"], "lungor": ["Lung"],
    "hjarna": ["Brain"], "hjarta": ["Heart"], "brost": ["Breast"],
}

# UK -> US spellings, applied to both the query and the searched text (accent-folded).
_SPELLING = [(r"tumour", "tumor"), (r"colour", "color"), (r"haem", "hem"),
             (r"\boes(?=oph|trog)", "es"), (r"\boedem", "edem"), (r"paed", "ped")]

# Two-letter codes that are also English words: modality only when written in capitals.
ENGLISH_WORD_CODES = {"us", "pt", "nm"}

STOPWORDS = {
    "a", "an", "and", "the", "of", "on", "in", "for", "with", "to", "from", "by", "or",
    "data", "dataset", "datasets", "image", "images", "imaging", "aida", "any", "all",
    "about", "is", "are", "which", "what", "find", "show", "me", "scan", "scans", "us",
    "can", "you", "there", "have", "has", "do", "does", "please", "list", "give", "pt", "nm",
    "tissue", "tissues",
}


# Acronyms used in dataset names, expanded so plain-language searches find them.
GLOSSARY = {
    "CASC": "coronary artery calcium score (non-contrast cardiac CT)",
    "CCTA": "coronary computed tomography angiography (contrast cardiac CT)",
    "CTPA": "computed tomography pulmonary angiography",
    "WSI": "whole slide image",
}


class AidaDataHubError(Exception):
    pass


# --------------------------------------------------------------------------- HTTP + cache

_cache: Dict[str, Any] = {}


def _cache_file() -> Optional[str]:
    if os.getenv("AIDA_DISK_CACHE", "1").lower() in {"0", "false", "no", "off"}:
        return None
    base = os.getenv("AIDA_CACHE_DIR") or os.path.join(
        os.path.expanduser("~"), ".cache", "stolt", "aida-datahub")
    return os.path.join(base, "metadata.json")


def _read_disk(max_age: Optional[float]) -> Optional[Dict[str, Any]]:
    path = _cache_file()
    if not path or not os.path.exists(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            blob = json.load(f)
        if not _valid_data(blob.get("data")):
            return None
        fetched = float(blob.get("fetched_epoch"))
        if not math.isfinite(fetched) or fetched > time.time():
            return None
        if max_age is not None and time.time() - fetched > max_age:
            return None
        return blob
    except (OSError, ValueError, TypeError, AttributeError):
        return None


def _valid_data(data: Any) -> bool:
    """The API returns a non-empty list of dataset dicts; anything else is a bad payload."""
    return isinstance(data, list) and any(isinstance(r, dict) for r in data)


def _write_disk(blob: Dict[str, Any]) -> None:
    path = _cache_file()
    if not path:
        return
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + ".part"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(blob, f)
        os.replace(tmp, path)
    except OSError:
        pass  # the disk cache is optional


def _get(url: str, timeout: float = TIMEOUT) -> Optional[Any]:
    """GET JSON with one retry on timeout / network error / 5xx. None on 404."""
    req = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    last: Optional[Exception] = None
    for attempt in range(2):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return None
            if e.code < 500:
                raise AidaDataHubError(f"HTTP {e.code} for {url}") from e
            last = e
        except (urllib.error.URLError, http.client.HTTPException, OSError) as e:
            last = e  # includes timeouts, resets, truncated / malformed HTTP responses
        except ValueError as e:
            raise AidaDataHubError(f"{url} did not return valid JSON: {e}") from e
        if attempt == 0:
            time.sleep(1.5)
    host = urllib.parse.urlparse(url).hostname
    hint = ""
    if last is not None and ("403" in str(last) or "proxy" in str(last).lower()
                             or "Tunnel" in str(last)):
        hint = (f" The network blocked {host}. In a sandbox with an egress allowlist, "
                f"allow {host}.")
    raise AidaDataHubError(f"Could not reach {url} after 2 attempts: {last}.{hint}")


_lock = threading.Lock()


def _fresh(blob: Optional[Dict[str, Any]]) -> bool:
    return bool(blob) and time.time() < float(blob.get("valid_until", 0))


def _load(refresh: bool = False) -> Dict[str, Any]:
    """The full metadata list plus provenance. Memory -> disk -> network, both caches with a
    24 h TTL. After a failed refresh, stale data is reused and the next try is in 10 min.
    Thread-safe: one fetch at a time; waiting callers reuse its result."""
    mem = _cache.get("blob")
    if not refresh and _fresh(mem):
        return mem
    with _lock:
        mem = _cache.get("blob")
        if not refresh and _fresh(mem):
            return mem
        return _load_locked(refresh, mem)


def _load_locked(refresh: bool, mem: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    blob = None if refresh else _read_disk(CACHE_TTL)
    origin = "disk cache"
    if blob is None:
        try:
            data = _get(METADATA_URL)
            if data is None:
                raise AidaDataHubError(
                    f"{METADATA_URL} returned 404: the API path may have changed "
                    f"(see {SITE}/api/).")
            if not _valid_data(data):
                raise AidaDataHubError(
                    f"Unexpected response from {METADATA_URL}: expected a non-empty list of "
                    "datasets.")
        except AidaDataHubError:
            stale = _read_disk(None) or mem
            if stale is None:
                raise
            blob, origin = stale, "STALE cache (live fetch failed)"
        else:
            now = datetime.now(timezone.utc)
            blob = {"data": data, "fetched_epoch": now.timestamp(),
                    "retrieved_at": now.isoformat(timespec="seconds")}
            _write_disk(blob)
            origin = "live"
    blob = dict(blob)
    blob["origin"] = origin
    blob["valid_until"] = (time.time() + 600 if origin.startswith("STALE")
                           else float(blob.get("fetched_epoch", 0)) + CACHE_TTL)
    _cache["blob"] = blob
    return blob


def _records(refresh: bool = False) -> List[Dict[str, Any]]:
    return [r for r in _load(refresh)["data"] if isinstance(r, dict)]


# Keys this client relies on; all are present in every record as of 2026-12-01.
_SCHEMA_KEYS = [("datacite", "@id"), ("datacite", "name"), ("datacite", "about"),
                ("datacite", "license"), ("other", "shortName"), ("other", "modality"),
                ("other", "organ"), ("other", "bytes"), ("other", "status"),
                (None, "additional")]
SCHEMA_MIN_COVERAGE = 0.9


def _schema_check() -> List[str]:
    """Warnings when the API schema seems to have drifted (cached per loaded data)."""
    data = _load()["data"]
    if _cache.get("schema_id") == id(data):
        return _cache["schema_warnings"]
    recs = [r for r in data if isinstance(r, dict)]
    warnings = []
    for sec, key in _SCHEMA_KEYS:
        n = sum(1 for r in recs if not _blank((_d(r, sec) if sec else r).get(key)))
        name = f"{sec}.{key}" if sec else key
        if n == 0:
            warnings.append(f"'{name}' is missing in every record: the API schema may have "
                            "changed; results that depend on it are unreliable.")
        elif n < SCHEMA_MIN_COVERAGE * len(recs):
            warnings.append(f"'{name}' is present in only {n} of {len(recs)} records.")
    _cache.update({"schema_id": id(data), "schema_warnings": warnings})
    return warnings


def provenance() -> Dict[str, Any]:
    b = _load()
    out = {
        "source": SOURCE_NAME,
        "url": METADATA_URL,
        "retrieved_at": b.get("retrieved_at"),
        "served_from": b.get("origin"),
        "licence": METADATA_LICENCE,
    }
    warnings = _schema_check()
    if warnings:
        out["schema_warnings"] = warnings
    return out


# --------------------------------------------------------------------------- field helpers

def _d(rec: Dict[str, Any], key: str) -> Dict[str, Any]:
    v = rec.get(key)
    return v if isinstance(v, dict) else {}


def _list(v: Any) -> List[Any]:
    """Missing / null -> [], scalar -> [scalar], list -> list without nulls."""
    if v is None:
        return []
    if isinstance(v, list):
        return [x for x in v if x is not None]
    return [v]


def _blank(v: Any) -> bool:
    if v is None or v == []:
        return True
    return isinstance(v, str) and v.strip() in {"", "-", "n/a", "N/A"}


def _or_nr(v: Any) -> Any:
    return NOT_REPORTED if _blank(v) else v


def human_size(n: Any) -> str:
    """Decimal units, as on the AIDA site (3881258996 -> '3.88 GB')."""
    if not isinstance(n, (int, float)) or isinstance(n, bool) or n < 0:
        return NOT_REPORTED
    for unit in ("B", "kB", "MB", "GB", "TB", "PB"):
        if n < 1000 or unit == "PB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.2f} {unit}"
        n /= 1000.0
    return NOT_REPORTED


def _count(v: Any) -> Any:
    """Scan / annotation counts: int stays int, text stays text, unknown -> 'not reported'."""
    if isinstance(v, bool):
        return NOT_REPORTED
    if isinstance(v, (int, float)):
        return int(v)
    if isinstance(v, str) and v.strip():
        return v.strip()
    return NOT_REPORTED


def _doi(rec: Dict[str, Any]) -> str:
    i = str(_d(rec, "datacite").get("@id") or "")
    m = re.search(r"(10\.\d+/.+)$", i)
    if m:
        return m.group(1)
    sn = str(_d(rec, "other").get("shortName") or "").lower()
    return DOI_PREFIX + sn if sn else ""


def _page(rec: Dict[str, Any]) -> str:
    return str(_d(rec, "datacite").get("url") or f"{SITE}/{_doi(rec)}")


def _organs(rec: Dict[str, Any]) -> List[str]:
    out = []
    for o in _list(_d(rec, "other").get("organ")):
        name = o.get("name") if isinstance(o, dict) else o
        if name:
            out.append(str(name))
    return out


def _modalities(rec: Dict[str, Any]) -> List[str]:
    return [str(m) for m in _list(_d(rec, "other").get("modality")) if str(m).strip()]


def _modality_names(codes: Iterable[str]) -> List[str]:
    return [f"{c} = {MODALITIES.get(c, 'unknown code')}" for c in codes]


def _areas(about: Any) -> List[str]:
    """'Radiology/Radiotherapy' -> ['radiology', 'radiotherapy'] for filtering."""
    return [p.strip().lower() for p in re.split(r"[/,;]", str(about or "")) if p.strip()]


def _keywords(rec: Dict[str, Any]) -> List[str]:
    kw = _d(rec, "datacite").get("keywords")
    if isinstance(kw, list):
        return [str(k).strip() for k in kw if k]
    return [k.strip() for k in str(kw or "").split(",") if k.strip()]


def _is_scapis(rec: Dict[str, Any]) -> bool:
    return str(_d(rec, "other").get("shortName") or "").upper().startswith("SCAPIS")


def _text(s: Any, limit: int = MAX_TEXT) -> Optional[str]:
    """Strip HTML / markdown links, collapse whitespace, truncate (and say so)."""
    if _blank(s):
        return None
    t = str(s)
    t = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</div>", "\n\n", t)
    t = re.sub(r"<[^>]+>", "", t)
    t = html.unescape(t)
    t = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", t)
    t = re.sub(r"[ \t\r\f\v]+", " ", t)
    t = re.sub(r" *\n *", "\n", t)
    t = re.sub(r"(?<!\n)\n(?!\n)", " ", t)  # rejoin hard-wrapped lines
    t = re.sub(r"\n{2,}", "\n", t).strip()
    if len(t) > limit:
        t = t[:limit].rsplit(" ", 1)[0] + f" … [truncated, {len(t)} characters in total]"
    return t


# --------------------------------------------------------------------------- additional HTML

def _sections(additional: Any) -> List[Tuple[str, str, str]]:
    """Split the 'additional' HTML into (id, heading, html) sections at h2/h3."""
    src = str(additional or "")
    parts = re.split(r"(<h[23][^>]*>.*?</h[23]>)", src, flags=re.S | re.I)
    out: List[Tuple[str, str, str]] = []
    cur_id, cur_head, buf = "intro", "", []
    for p in parts:
        m = re.match(r'<h[23](?:[^>]*\bid="([^"]*)")?[^>]*>(.*?)</h[23]>', p, re.S | re.I)
        if m:
            if "".join(buf).strip():
                out.append((cur_id, cur_head, "".join(buf)))
            cur_id = m.group(1) or ""
            cur_head = _text(m.group(2)) or ""
            buf = []
        else:
            buf.append(p)
    if "".join(buf).strip():
        out.append((cur_id, cur_head, "".join(buf)))
    return out


def _links(fragment: str) -> List[Dict[str, Any]]:
    """Extract links from HTML BEFORE tags are stripped. mailto links are parsed into
    to / cc / subject (their pre-filled body is long and is left on the dataset page)."""
    out, seen = [], set()
    for m in re.finditer(r'<a\b[^>]*\bhref="([^"]+)"[^>]*>(.*?)</a>', fragment, re.S | re.I):
        href = html.unescape(m.group(1)).strip()
        label = _text(m.group(2)) or ""
        if href.lower().startswith("mailto:"):
            addr, _, query = href[7:].partition("?")
            q = urllib.parse.parse_qs(query)
            item: Dict[str, Any] = {
                "type": "email",
                "text": label,
                "to": urllib.parse.unquote(addr),
                "cc": [c.strip() for c in ",".join(q.get("cc", [])).split(",") if c.strip()],
                "subject": (q.get("subject") or [""])[0],
                "has_prefilled_template": bool(q.get("body")),
            }
            key = ("email", item["to"])
        else:
            url = urllib.parse.urljoin(SITE + "/", href)
            kind = ("rems_application" if "rems." in url and "apply-for" in url
                    else "help" if "docs.datahub" in url else "web")
            item = {"type": kind, "text": label, "url": url}
            key = ("url", url)
        if key not in seen:
            seen.add(key)
            out.append(item)
    return out


def _access(rec: Dict[str, Any]) -> Dict[str, Any]:
    secs = _sections(rec.get("additional"))
    ca = [s for s in secs if s[0] == "controlled-access" or s[1].lower() == "controlled access"]
    frag = ca[0][2] if ca else ""
    links = _links(frag)
    # Keep the instructions; drop the long pre-filled email template that follows them.
    paras = []
    for para in (_text(frag, 10**6) or "").split("\n"):
        if re.match(r"(Clicking the access request|To: )", para):
            break
        paras.append(para)
    instructions = _text("\n\n".join(paras), 800)
    if not instructions:
        lic = [lc for lc in _list(_d(rec, "datacite").get("license")) if isinstance(lc, dict)]
        instructions = _text(" ".join(str(lc.get("abstract") or "") for lc in lic)) or NOT_REPORTED

    if any(lk["type"] == "rems_application" for lk in links):
        route = "rems"
        how = ("Click 'Apply for access' (REMS link below), log in with Life Science Login, "
               "fill in the application and accept the agreement. A handler reviews it; the "
               "recipient researcher must hold at least a PhD in a relevant field.")
        if not any(lk.get("url") == REMS_HELP_URL for lk in links):
            links.append({"type": "help", "text": "How to apply in REMS", "url": REMS_HELP_URL})
    elif _is_scapis(rec) or any("scapis" in str(lk.get("url") or lk.get("to") or "").lower()
                                for lk in links):
        route = "scapis"
        how = ("SCAPIS-specific: apply to SCAPIS first; after SCAPIS approves, contact AIDA "
               "Data Hub (aida-data@nbis.se) for verification of the PI (photo ID, short video "
               "call), then accounts are created for download.")
        if not any(lk.get("url") == SCAPIS_ACCESS_URL for lk in links):
            links.append({"type": "web", "text": "SCAPIS access routine", "url": SCAPIS_ACCESS_URL})
    elif any(lk["type"] == "email" for lk in links):
        route = "email"
        how = ("Email the dataset provider from an institutional account (the dataset page "
               "has a pre-filled 'send an email' link) to request a data sharing agreement.")
    else:
        route = "see dataset page"
        how = f"Follow the access instructions on the dataset page (general help: {ACCESS_URL})."
    return {"route": route, "how_to_request": how, "instructions": instructions,
            "links": links, "dataset_page": _page(rec)}


def _page_licence_headings(rec: Dict[str, Any]) -> Dict[str, Tuple[str, str]]:
    """Licence headings in the 'additional' HTML: lower name -> (heading, html)."""
    return {head.strip().lower(): (head.strip(), frag)
            for sid, head, frag in _sections(rec.get("additional"))
            if sid != "license" and ("licen" in head.lower() or sid == "controlled-access")}


def _licence_mismatch(rec: Dict[str, Any]) -> Optional[str]:
    listed = {str(lc.get("name") or "").lower() for lc in _list(_d(rec, "datacite").get("license"))
              if isinstance(lc, dict)}
    page = _page_licence_headings(rec)
    if not page or set(page) == listed:
        return None
    return (f"license[] says {sorted(n for n in listed)} but the dataset page text says "
            f"{sorted(h for h, _ in page.values())}; check the dataset page before relying on it.")


def _licences(rec: Dict[str, Any]) -> List[Dict[str, Any]]:
    page = _page_licence_headings(rec)
    out, seen = [], set()
    for lc in _list(_d(rec, "datacite").get("license")):
        if not isinstance(lc, dict):
            continue
        name = str(lc.get("name") or "unnamed licence")
        seen.add(name.lower())
        item = {"name": name, "summary": _text(lc.get("abstract")) or NOT_REPORTED,
                "url": lc.get("id") or lc.get("url")}
        if name.lower() != "controlled access" and name.lower() in page:
            item["terms"] = _text(page[name.lower()][1], 700)
        elif page and name.lower() not in page:
            item["note"] = "listed in license[] but not as a heading in the page text"
        out.append(item)
    for key, (head, frag) in page.items():
        if key not in seen:
            out.append({"name": head, "summary": NOT_REPORTED, "url": None,
                        "terms": _text(frag, 700),
                        "note": "listed in page text but not in license[]"})
    return out


# --------------------------------------------------------------------------- shaping

def _row(rec: Dict[str, Any]) -> Dict[str, Any]:
    dc, ot = _d(rec, "datacite"), _d(rec, "other")
    row: Dict[str, Any] = {
        "doi": _doi(rec),
        "short_name": ot.get("shortName"),
        "name": dc.get("name"),
        "area": dc.get("about") or NOT_REPORTED,
        "modality": _modalities(rec),
        "organ": _organs(rec),
        "status": ot.get("status") or NOT_REPORTED,
        "scans": _count(ot.get("numberOfScans")),
        "size": human_size(ot.get("bytes")),
        "size_bytes": _bytes(rec),
        "published": dc.get("datePublished") or NOT_REPORTED,
        "licences": [lc.get("name") for lc in _list(dc.get("license")) if isinstance(lc, dict)],
        "page_url": _page(rec),
    }
    mismatch = _licence_mismatch(rec)
    if mismatch:
        row["licence_note"] = mismatch
    return row


def _bytes(rec: Dict[str, Any]) -> Optional[int]:
    b = _d(rec, "other").get("bytes")
    return b if isinstance(b, int) and not isinstance(b, bool) else None


def _person(p: Any) -> Optional[Dict[str, Any]]:
    if not isinstance(p, dict) or not p.get("name"):
        return None
    out = {"name": p["name"]}
    pid = p.get("@id") or p.get("url")
    if pid:
        out["id"] = pid
    if p.get("email"):
        out["email"] = p["email"]
    return out


def _detail(rec: Dict[str, Any]) -> Dict[str, Any]:
    dc, ot = _d(rec, "datacite"), _d(rec, "other")
    authors = [x for x in map(_person, _list(dc.get("author"))) if x]
    year = dc.get("copyrightYear") or str(dc.get("datePublished") or "")[:4] or "n.d."
    papers = []
    for c in _list(dc.get("citation")):
        if isinstance(c, dict):
            papers.append({"doi": c.get("@id"), "reference": _text(c.get("name"), 600)})
        elif isinstance(c, str):
            papers.append({"doi": None, "reference": c})
    lic_names = {str(lc.get("name", "")).lower() for lc in _list(dc.get("license"))
                 if isinstance(lc, dict)}
    notes = {}
    for sid, head, frag in _sections(rec.get("additional")):
        if (sid in {"license", "controlled-access"} or head.lower() in lic_names or not head
                or "licen" in head.lower()):
            continue
        txt = _text(frag, 800)
        if txt:
            notes[head] = txt
    scanner = ot.get("scanner")
    ann_text = _text(ot.get("annotation"))
    count_note = ("Scans are images/series, not patients; patient numbers, when given, "
                  "are only in the description.")
    if _count(ot.get("numberOfAnnotations")) == 0 and ann_text:
        count_note += (" numberOfAnnotations is 0, which is ambiguous: some datasets with 0 "
                       "have no in-image annotations, others have labels that were not "
                       "counted. Read 'annotation'.")
    extra = {}
    for key, out_key in (("caseLevelAnnotaions", "case_level_annotations"),
                         ("caseLevelAnnotations", "case_level_annotations"),
                         ("imageLevelAnnotations", "image_level_annotations")):
        if not _blank(ot.get(key)):
            extra[out_key] = _text(ot.get(key))
    return {
        **_row(rec),
        **extra,
        "doi_url": f"https://doi.org/{_doi(rec)}",
        "modality_explained": _modality_names(_modalities(rec)),
        "organ_snomed": [{"name": o.get("name"), "sctid": o.get("sctid")}
                         for o in _list(ot.get("organ")) if isinstance(o, dict)],
        "origin": ot.get("origin") or NOT_REPORTED,
        "keywords": _keywords(rec),
        "description": _text(dc.get("description")) or NOT_REPORTED,
        "annotation": ann_text or NOT_REPORTED,
        "counts": {
            "scans": _count(ot.get("numberOfScans")),
            "annotations": _count(ot.get("numberOfAnnotations")),
            "size_bytes": ot.get("bytes") if isinstance(ot.get("bytes"), int) else NOT_REPORTED,
            "size": human_size(ot.get("bytes")),
            "note": count_note,
        },
        "resolution": _or_nr(ot.get("resolution")),
        "scanner": _or_nr(_list(scanner) if isinstance(scanner, list) else scanner),
        "stain": _or_nr(ot.get("stain")),
        "phase": _or_nr(ot.get("phase")),
        "age_span": _or_nr(ot.get("age-span")),
        "countries_shared_with": _list(ot.get("countries-shared")),
        "authors": authors,
        "copyright_holders": [x for x in map(_person, _list(dc.get("copyrightHolder"))) if x],
        "contacts": [x for x in map(_person, _list(dc.get("provider"))) if x],
        "dates": {"created": dc.get("dateCreated"), "published": dc.get("datePublished"),
                  "modified": dc.get("dateModified")},
        "version": dc.get("version") or NOT_REPORTED,
        "licences": _licences(rec),
        "access": _access(rec),
        "related_publications": papers,
        "cite_dataset_as": (f"{' and '.join(a['name'] for a in authors) or 'AIDA Data Hub'} "
                            f"({year}) {dc.get('name') or ot.get('shortName') or 'Untitled'}. AIDA Data Hub. "
                            f"doi:{_doi(rec)}"),
        "other_notes": notes,
        "example_images": [urllib.parse.urljoin(SITE + "/", str(e.get("url")))
                           for e in _list(ot.get("exampleImage"))
                           if isinstance(e, dict) and e.get("url")],
    }


# --------------------------------------------------------------------------- filters

def _fold(s: Any) -> str:
    """Lower-case and strip accents: 'Linköping' -> 'linkoping', 'Umeå' -> 'umea'."""
    t = unicodedata.normalize("NFKD", str(s or ""))
    return "".join(c for c in t if not unicodedata.combining(c)).lower()


def _norm_words(s: Any) -> str:
    """Accent-fold, lower-case, '-' / '_' -> space, collapse whitespace."""
    return re.sub(r"\s+", " ", re.sub(r"[-_]", " ", _fold(s))).strip()


# Normalised user words / codes -> modality codes ('x-ray' -> 'x ray', 'synthetic ct').
_MOD_LOOKUP: Dict[str, List[str]] = {
    **{_norm_words(k): v for k, v in MODALITY_ALIASES.items()},
    **{_norm_words(c): [c] for c in MODALITIES},
}


def _mod_lookup() -> Dict[str, List[str]]:
    """Static aliases plus every modality value present in the catalogue (so a new code,
    e.g. 'XA', works without a code change)."""
    data = _load()["data"]
    if _cache.get("mod_id") != id(data):
        live = {_norm_words(m): [m] for r in _records() for m in _modalities(r)}
        _cache.update({"mod_id": id(data), "mod_lookup": {**live, **_MOD_LOOKUP}})
    return _cache["mod_lookup"]


def _modality_lookup(t: str) -> Optional[List[str]]:
    """Exact normalised term, then without a trailing 'scan(s)' / 'image(s)', then singular."""
    lookup = _mod_lookup()
    for cand in (t, re.sub(r"\s+(?:scan|image|imaging|exam)s?$", "", t)):
        for c in (cand, cand[:-1] if cand.endswith("s") else cand):
            if c in lookup:
                return lookup[c]
    return None


def resolve_modality(term: str) -> List[str]:
    """'WSI' -> ['SM'], 'X-rays' -> ['CR', 'DX'], 'CT scan' -> ['CT'], 'CT,MR' -> ['CT', 'MR'].
    Raises on unknown."""
    codes: List[str] = []
    for part in re.split(r"[,;/]| and | or ", _fold(term)):
        t = _norm_words(part)
        if not t:
            continue
        found = _modality_lookup(t)
        if found is None:
            in_use = sorted({m for r in _records() for m in _modalities(r)})
            raise AidaDataHubError(
                f"Unknown modality '{part.strip()}'. Use a code in the catalogue "
                f"({', '.join(in_use)}) or a word such as 'whole slide', 'x-ray', "
                "'mammography', 'MRI'.")
        codes += [c for c in found if c not in codes]
    if not codes:
        raise AidaDataHubError("Empty modality.")
    return codes


STATUSES = ("Ongoing", "Completed")
SORTS = ("size", "scans", "published")


def _organ_match(organ: str, names: List[str]) -> bool:
    """Aliases ('chest' -> Lung/Heart) match exactly; otherwise the term must start a word
    of the organ name ('lungs' -> Lung, 'fem' -> Femur; 'ear' no longer matches Heart).
    Terms of <= 3 letters must be a whole word ('CT' does not match CTV)."""
    o = _norm_words(organ)
    folded = [_fold(x) for x in names]
    if o in ORGAN_ALIASES:
        return bool({_fold(a) for a in ORGAN_ALIASES[o]} & set(folded))
    pats = [rf"\b{re.escape(t)}" + (r"\b" if len(t) <= 3 else "") for t in {o, _stem(o)}]
    return any(re.search(p, x) for p in pats for x in folded)


def _match(rec: Dict[str, Any], modality: Optional[str], organ: Optional[str],
           area: Optional[str], status: Optional[str],
           published_year: Optional[int] = None) -> bool:
    if modality:
        codes = {c.lower() for c in resolve_modality(modality)}
        if not codes & {m.lower() for m in _modalities(rec)}:
            return False
    if organ and not _organ_match(organ, _organs(rec)):
        return False
    if area:
        have = _areas(_d(rec, "datacite").get("about"))
        if not all(part in have for part in _areas(area)):
            return False
    if status and str(_d(rec, "other").get("status") or "").lower() != status.strip().lower():
        return False
    if published_year and str(_d(rec, "datacite").get("datePublished") or "")[:4] != str(
            published_year):
        return False
    return True


def _check_list_args(status: Optional[str], sort: Optional[str], limit: int,
                     published_year: Optional[int]) -> None:
    if limit < 0:
        raise AidaDataHubError("limit must be 0 or more.")
    if published_year is not None and not 1000 <= published_year <= 9999:
        raise AidaDataHubError(f"published_year must be a four-digit year, got {published_year}.")
    if status:
        allowed = {x.lower(): x for x in STATUSES}
        allowed.update({str(_d(r, "other").get("status")).lower(): str(_d(r, "other")["status"])
                        for r in _records() if not _blank(_d(r, "other").get("status"))})
        if status.strip().lower() not in allowed:
            raise AidaDataHubError(f"Unknown status '{status}'. Use one of "
                                   f"{', '.join(sorted(set(allowed.values())))}.")
    if sort and sort.strip().lower() not in SORTS:
        raise AidaDataHubError(f"Unknown sort '{sort}'. Use one of {', '.join(SORTS)}.")


def _sort_value(rec: Dict[str, Any], sort: str) -> Tuple[int, Any]:
    """Largest / newest first; datasets without a numeric value go last."""
    if sort == "size":
        v: Any = _bytes(rec)
    elif sort == "scans":
        v = _count(_d(rec, "other").get("numberOfScans"))
        v = v if isinstance(v, int) else None
    else:
        v = _d(rec, "datacite").get("datePublished") or None
    return (0, v) if v is not None else (1, 0)


def _sort_key(rec: Dict[str, Any]) -> Tuple[bool, str]:
    return _is_scapis(rec), str(_d(rec, "other").get("shortName") or "").lower()


# --------------------------------------------------------------------------- API calls

_NO_FILTER: Dict[str, Any] = {"modality": None, "organ": None, "area": None, "status": None,
                              "published_year": None}


def list_datasets(modality: Optional[str] = None, organ: Optional[str] = None,
                  area: Optional[str] = None, status: Optional[str] = None,
                  limit: int = 100, sort: Optional[str] = None,
                  published_year: Optional[int] = None) -> Dict[str, Any]:
    """Compact rows, optionally filtered and sorted. modality accepts codes or words
    (WSI -> SM); area 'radiology' also matches 'Radiology/Radiotherapy'; organ is a
    case-insensitive substring of the catalogue organ name ('lungs' -> Lung); status is
    Ongoing or Completed (any case); published_year filters on datePublished.
    sort: 'size' | 'scans' (largest first) | 'published' (newest first); unknown values last.
    Without sort, SCAPIS datasets are listed last. Blank strings count as 'not set'."""
    modality, organ, area, status, sort = (
        (v.strip() or None) if isinstance(v, str) else v
        for v in (modality, organ, area, status, sort))
    _check_list_args(status, sort, limit, published_year)
    codes = resolve_modality(modality) if modality else None
    hits = sorted((r for r in _records()
                   if _match(r, modality, organ, area, status, published_year)),
                  key=_sort_key)
    if sort:
        key = sort.strip().lower()
        known = [r for r in hits if _sort_value(r, key)[0] == 0]
        unknown = [r for r in hits if _sort_value(r, key)[0] == 1]
        hits = sorted(known, key=lambda r: _sort_value(r, key)[1], reverse=True) + unknown
    out: Dict[str, Any] = {
        "filters": {k: v for k, v in {"modality": modality, "organ": organ, "area": area,
                                      "status": status, "published_year": published_year,
                                      "sort": sort}.items() if v},
        "total_matching": len(hits),
        "returned": min(len(hits), max(limit, 0)),
        "datasets": [_row(r) for r in hits[:max(limit, 0)]],
    }
    if codes:
        out["modality_codes_used"] = codes
    if not hits:
        given = {k: v for k, v in {"modality": modality, "organ": organ, "area": area,
                                   "status": status, "published_year": published_year}.items()
                 if v is not None}
        alone = {k: sum(1 for r in _records() if _match(r, **{**_NO_FILTER, k: v}))
                 for k, v in given.items()}
        empty = [k for k, n in alone.items() if n == 0]
        if empty or len(given) < 2:
            out["note"] = (f"No dataset matches {', '.join(empty) or 'this filter'}. Check "
                           "spelling with summary() (it lists the organs, areas and modality "
                           "codes in use).")
        else:
            out["note"] = ("Each filter matches datasets on its own ("
                           + ", ".join(f"{k}: {n}" for k, n in alone.items())
                           + "), but no dataset matches all of them together.")
        if organ and "organ" in empty:
            organs = sorted({o for r in _records() for o in _organs(r)})
            close = difflib.get_close_matches(organ.strip().title(), organs, n=3, cutoff=0.6)
            if close:
                out["did_you_mean_organ"] = close
    out["provenance"] = provenance()
    return out


def _stem(w: str) -> str:
    for suf in ("ies", "es", "s"):
        if len(w) > 4 and w.endswith(suf):
            return w[: -len(suf)] + ("y" if suf == "ies" else "")
    return w


# Swedish city names -> the English spelling used in the catalogue text (accent-folded).
PLACE_ALIASES = {"goteborg": "gothenburg"}


def _canon(t: str) -> str:
    """Accent-folded text with UK spellings mapped to US ('tumour' -> 'tumor')."""
    for pat, rep in _SPELLING:
        t = re.sub(pat, rep, t)
    return t


def _norm_query(query: str) -> str:
    q = re.sub(r"\bh\s*&\s*e\b", " hematoxylin eosin ", _fold(query))
    return _canon(_norm_words(q))


def _query_terms(query: str) -> Tuple[List[str], List[List[str]]]:
    """Free text -> (search terms, modality code groups found via aliases). A term may hold
    alternatives separated by '|' (organ aliases: 'chest' -> 'chest|lung|heart')."""
    q = _norm_query(query)
    groups: List[List[str]] = []
    for phrase in sorted((k for k in _mod_lookup() if " " in k), key=len, reverse=True):
        pat = rf"\b{re.escape(phrase)}s?\b"
        if re.search(pat, q):
            groups.append(_mod_lookup()[phrase])
            q = re.sub(pat, " ", q)
    words = []
    lookup = _mod_lookup()
    for w in re.findall(r"\w+", q):
        if len(w) < 2:
            continue
        key = w if w in lookup else (w[:-1] if w.endswith("s") and w[:-1] in lookup else None)
        if key in ENGLISH_WORD_CODES and not re.search(rf"\b{key.upper()}s?\b", query):
            key = None  # 'show us', 'pts' are words, not ultrasound / PET
        if key:
            groups.append(lookup[key])
            continue
        if w in STOPWORDS:
            continue
        w = PLACE_ALIASES.get(w, w)
        alts = [_stem(w)] + [_fold(a) for a in ORGAN_ALIASES.get(w, [])]
        words.append("|".join(dict.fromkeys(alts)))
    uniq: List[List[str]] = []
    for g in groups:
        if g not in uniq:
            uniq.append(g)
    return words, uniq


# A modality named in the query outranks an organ reached only through ORGAN_ALIASES.
MODALITY_WEIGHT = 8
ALIAS_WEIGHT = 3
_WEIGHTS = [("short_name", 10), ("name", 6), ("keywords", 5), ("organ", 5), ("area", 4),
            ("people", 3), ("lab", 3), ("glossary", 3), ("description", 2), ("annotation", 1)]


def _people(rec: Dict[str, Any]) -> str:
    """Names of authors, copyright holders (institutions) and providers."""
    dc = _d(rec, "datacite")
    names = [p.get("name") for k in ("author", "copyrightHolder", "provider")
             for p in _list(dc.get(k)) if isinstance(p, dict) and p.get("name")]
    return " ".join(dict.fromkeys(str(n) for n in names))


def _search_fields(rec: Dict[str, Any]) -> Dict[str, str]:
    dc, ot = _d(rec, "datacite"), _d(rec, "other")
    fields = {
        "short_name": str(ot.get("shortName") or ""),
        "name": str(dc.get("name") or ""),
        "keywords": " ".join(_keywords(rec)),
        "organ": " ".join(_organs(rec)),
        "area": str(dc.get("about") or ""),
        "people": _people(rec),
        "lab": " ".join(str(x) for k in ("stain", "scanner", "resolution")
                        for x in _list(ot.get(k))),
        "description": _text(dc.get("description"), 10**6) or "",
        "annotation": _text(ot.get("annotation"), 10**6) or "",
    }
    fields["glossary"] = " ".join(
        v for k, v in GLOSSARY.items()
        if re.search(rf"\b{k}\b", fields["short_name"] + " " + fields["name"], re.I))
    return {k: _canon(_norm_words(v)) for k, v in fields.items()}


_vocab: Dict[str, Any] = {}


def _vocabulary() -> List[str]:
    """Words (>= 4 letters) in the catalogue plus modality words, for spelling suggestions."""
    data = _load()["data"]
    if _vocab.get("id") != id(data):
        words = set(MODALITY_ALIASES)
        for rec in _records():
            for text in _search_fields(rec).values():
                words.update(w for w in re.findall(r"\w+", text) if len(w) >= 4)
        _vocab.update({"id": id(data), "words": sorted(words)})
    return _vocab["words"]


def _word_pattern(term: str) -> str:
    """Word-prefix match of any alternative (whole word for <= 3 letters). UK/US spellings
    are already unified by _canon on both sides."""
    return "|".join(rf"\b{re.escape(a)}" + (r"\b" if len(a) <= 3 else "")
                    for a in term.split("|"))


def search_datasets(query: str, limit: int = 15, _retry: bool = False) -> Dict[str, Any]:
    """Case- and accent-insensitive search over short name, name, keywords, organ, area,
    author / institution names, description and annotation text. Words like 'WSI',
    'x-ray', 'MRI' become modality filters. Datasets that match every term come first;
    ranked by where the terms matched. With no hits, close spellings are tried once."""
    if not query or not query.strip():
        raise AidaDataHubError("Empty query. Give words like 'femur fracture' or 'breast WSI'.")
    if limit < 0:
        raise AidaDataHubError("limit must be 0 or more.")
    words, groups = _query_terms(query)
    codes = sorted({c for g in groups for c in g})
    want = {c.lower() for c in codes}
    in_catalogue = {m.lower() for r in _records() for m in _modalities(r)}
    missing = [g for g in groups if not {c.lower() for c in g} & in_catalogue]
    term_hits: Counter = Counter()
    scored = []
    for rec in _records():
        fields = _search_fields(rec)
        score, matched, where = 0, 0, set()
        for w in words:
            word, _, aliases = w.partition("|")
            best = 0
            for f, wt in _WEIGHTS:
                # for alias words the alias defines the organ ('head' is not 'Femoral Heads')
                if not (aliases and f == "organ") and re.search(_word_pattern(word), fields[f]):
                    where.add(f)
                    best = max(best, wt)
                elif aliases and re.search(_word_pattern(aliases), fields[f]):
                    # organ-group alias ('chest' -> lung): weaker than a word the user typed
                    where.add(f)
                    best = max(best, min(wt, ALIAS_WEIGHT))
            if best:
                term_hits[w] += 1
                matched += 1
                score += best
        if want and want & {m.lower() for m in _modalities(rec)}:
            matched += 1
            score += MODALITY_WEIGHT
            where.add("modality")
        if matched:
            scored.append((matched, score, rec, sorted(where)))
    n_terms = len(words) + (1 if codes else 0)
    full = [] if missing else [s for s in scored if s[0] == n_terms]
    pool = full or scored
    # matched terms, then non-SCAPIS first (as in list_datasets), then score
    pool.sort(key=lambda s: (-s[0], _sort_key(s[2])[0], -s[1], _sort_key(s[2])[1]))
    exact = _find(query)
    if exact is not None:
        pool = [(0, 0, exact, ["identifier"])] + [p for p in full if p[2] is not exact]
    if not full and not _retry and exact is None:
        unmatched = {w for w in words if "|" not in w and not term_hits[w] and len(w) >= 4}
        fixed, changed = [], []
        for w in re.findall(r"\w+", _norm_query(query)):
            if _stem(w) in unmatched or w in unmatched:
                close = [c for c in difflib.get_close_matches(w, _vocabulary(), n=5, cutoff=0.85)
                         if c[0] == w[0] and abs(len(c) - len(w)) <= 1]
                if close and close[0] != w:
                    changed.append(f"{w} -> {close[0]}")
                    w = close[0]
            fixed.append(w)
        if changed:
            res = search_datasets(" ".join(fixed), limit, _retry=True)
            if res["total_matching"] or res.get("partial_matches"):
                res["query"] = query
                res["spelling_corrected"] = changed
                res["note"] = (f"No dataset matched every word of '{query}'; searched for "
                               f"'{' '.join(fixed)}' instead. Confirm with the user if unsure.")
                return res
    out: Dict[str, Any] = {
        "query": query,
        "terms": words,
        "modality_codes_from_query": codes,
        "total_matching": len(pool) if exact is not None else len(full),
        "datasets": [{**_row(r), "matched_in": where, "score": sc}
                     for _, sc, r, where in pool[:max(limit, 0)]],
    }
    if not full and exact is None:
        out["partial_matches"] = len(scored)
    notes = []
    if exact is not None:
        notes.append(f"The query is the identifier of {_d(exact, 'other').get('shortName')} "
                     "(listed first); use get_dataset for its full record.")
    if missing:
        notes.append("Not in the catalogue: modality " + ", ".join(
            f"{'/'.join(g)} ({MODALITIES.get(g[0], 'unknown')})" for g in missing)
            + ". No dataset matches the full query; showing partial matches.")
    if not pool:
        notes.append("Nothing matched. Try fewer or broader words, or list_datasets filters.")
    elif not full and not missing and exact is None:
        notes.append("No dataset matched every term; showing partial matches.")
    if notes:
        out["note"] = " ".join(notes)
    out["provenance"] = provenance()
    return out


def _find(ident: str) -> Optional[Dict[str, Any]]:
    """Accept a short name (AFFAI), slug (affai), DOI (10.23698/aida/affai, doi:...),
    DOI URL or dataset page URL."""
    key = ident.strip().strip("\"'`<> ").lower()
    key = re.split(r"[?#]", key)[0]
    key = re.sub(r"^(https?://)?(www\.)?(dx\.)?doi\.org/", "", key)
    key = re.sub(r"^(https?://)?(www\.)?datahub\.aida\.scilifelab\.se/", "", key)
    key = re.sub(r"^doi:\s*", "", key).strip("/ ").replace("_", "-")
    if not key:
        return None
    slug = key[len(DOI_PREFIX):] if key.startswith(DOI_PREFIX) else key
    for rec in _records():
        doi = _doi(rec).lower()
        names = {str(_d(rec, "other").get("shortName") or "").lower(),
                 doi[len(DOI_PREFIX):] if doi.startswith(DOI_PREFIX) else doi, doi}
        if slug in {n.replace("_", "-") for n in names if n}:
            return rec
    return None


def get_dataset(ident: str) -> Dict[str, Any]:
    """Full cleaned record for one dataset. Raises AidaDataHubError (with suggestions)
    when nothing matches."""
    if not ident or not ident.strip():
        raise AidaDataHubError("Give a dataset short name (e.g. AFFAI) or DOI.")
    rec = _find(ident)
    if rec is None:
        sugg = [f"{d['short_name']} ({d['name']})"
                for d in search_datasets(ident, limit=5)["datasets"]]
        msg = f"No AIDA Data Hub dataset with short name or DOI '{ident}'."
        if sugg:
            msg += " Closest search hits: " + "; ".join(sugg) + "."
        raise AidaDataHubError(msg)
    return {**_detail(rec), "provenance": provenance()}


def summary() -> Dict[str, Any]:
    """Catalogue overview: counts by area, modality, organ, status, origin, licence and
    access route; scan/annotation totals with coverage; total size."""
    recs = _records()
    n = len(recs)

    def tally(c: Counter) -> Dict[str, int]:
        return dict(sorted(c.items(), key=lambda kv: (-kv[1], kv[0])))

    def counts(field: str) -> Dict[str, Any]:
        nums, texts, missing, zeros, synth = [], [], 0, [], []
        for r in recs:
            ot = _d(r, "other")
            v = _count(ot.get(field))
            if isinstance(v, int):
                nums.append(v)
                if v == 0:
                    zeros.append(ot.get("shortName"))
                if str(ot.get("origin") or "").lower() == "synthetic":
                    synth.append({"short_name": ot.get("shortName"), "value": v})
            elif v == NOT_REPORTED:
                missing += 1
            else:
                texts.append({"short_name": ot.get("shortName"), "value": v})
        return {
            "sum_of_numeric_values": sum(nums),
            "coverage": f"{len(nums)} of {n} datasets report a number",
            "not_reported": missing,
            "reported_as_text": texts,
            "reported_as_zero": zeros,
            "synthetic_included": synth,
            "sum_excluding_synthetic": sum(nums) - sum(x["value"] for x in synth),
            "note": ("The sum covers only datasets with a numeric value, so it is a lower "
                     "bound. It includes synthetic (generated) data; a 0 may mean 'no count "
                     "reported', so read those datasets' annotation text."),
        }

    sizes = [_d(r, "other").get("bytes") for r in recs]
    sizes = [b for b in sizes if isinstance(b, int) and not isinstance(b, bool)]
    mods = Counter(m for r in recs for m in _modalities(r))
    return {
        "datasets": n,
        "by_area": tally(Counter(str(_d(r, "datacite").get("about") or NOT_REPORTED)
                                 for r in recs)),
        "by_modality": tally(mods),
        "modality_codes": {c: MODALITIES.get(c, "unknown code") for c in sorted(mods)},
        "by_organ": tally(Counter(o for r in recs for o in _organs(r))),
        "by_status": tally(Counter(str(_d(r, "other").get("status") or NOT_REPORTED)
                                   for r in recs)),
        "by_origin": tally(Counter(str(_d(r, "other").get("origin") or NOT_REPORTED)
                                   for r in recs)),
        "by_licence": tally(Counter(str(lc.get("name")) for r in recs
                                    for lc in _list(_d(r, "datacite").get("license"))
                                    if isinstance(lc, dict))),
        "by_access_route": tally(Counter(_access(r)["route"] for r in recs)),
        "scapis_datasets": sum(1 for r in recs if _is_scapis(r)),
        "scans": counts("numberOfScans"),
        "annotations": counts("numberOfAnnotations"),
        "total_size": human_size(sum(sizes)),
        "total_size_bytes": sum(sizes),
        "size_coverage": f"{len(sizes)} of {n} datasets report a size",
        "notes": [
            "Area 'Radiology/Radiotherapy' is reported as-is; filtering by 'radiology' includes it.",
            "Status 'Ongoing' does not mean unavailable; access is decided per dataset.",
            "Organ counts: a dataset can list several organs.",
        ],
        "provenance": provenance(),
    }


# --------------------------------------------------------------------------- CLI

def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(description="Query AIDA Data Hub dataset metadata (no images).")
    p.add_argument("--refresh", action="store_true", help="ignore caches, fetch live")
    sub = p.add_subparsers(dest="cmd", required=True)

    sub.add_parser("summary", help="catalogue overview and totals")

    ls = sub.add_parser("list", help="list datasets, optionally filtered")
    ls.add_argument("--modality", help="CT, MR, CR, MG, SM, 'Synthetic CT' or words (WSI, x-ray)")
    ls.add_argument("--organ")
    ls.add_argument("--area", help="radiology, pathology or radiotherapy")
    ls.add_argument("--status", help="Ongoing or Completed (any case)")
    ls.add_argument("--published-year", type=int, help="year of datePublished, e.g. 2024")
    ls.add_argument("--sort", choices=SORTS, help="largest / newest first")
    ls.add_argument("--limit", type=int, default=100)

    s = sub.add_parser("search", help="free-text search")
    s.add_argument("query")
    s.add_argument("--limit", type=int, default=15)

    g = sub.add_parser("get", help="one dataset by short name or DOI")
    g.add_argument("ident")

    a = p.parse_args(argv)
    try:
        if a.refresh:
            _load(refresh=True)
        if a.cmd == "summary":
            out: Any = summary()
        elif a.cmd == "list":
            out = list_datasets(a.modality, a.organ, a.area, a.status, a.limit, a.sort,
                                a.published_year)
        elif a.cmd == "search":
            out = search_datasets(a.query, a.limit)
        else:
            out = get_dataset(a.ident)
    except AidaDataHubError as e:
        print(json.dumps({"error": str(e)}, ensure_ascii=False), file=sys.stderr)
        return 1
    print(json.dumps(out, indent=2, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

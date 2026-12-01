# SciLifeLab Publications DB API reference

Base URL `B=https://publications.scilifelab.se`. Public, read-only, no login. Every HTML page has a
JSON twin: add `.json`. Source code: github.com/ScilifelabDataCentre/Publications
(`publications/main.py` holds the routes). Checked 2026-12-01: ~10,500 papers, ~70 labels (both grow).

The site is slow and flaky: the same call can take 0.2 s or time out at 60 s, and it sometimes
returns `503 Service Temporarily Unavailable`. Use `--max-time 30`, retry once after a few
seconds, and cache what you fetched.

## Routes

| Route | Returns | Size / speed |
|---|---|---|
| `$B/labels.json` | `labels[]`: `value`, `started`, `ended`, `publications_count` (all-time) | 35 KB, fast |
| `$B/label/{label}.json` | `value`, `started`, `ended`, `publications_count`, `publications[]` (full) | ~3 KB per paper: Cryo-EM 0.9 MB, NGI Short read 18 s, NGI >10 MB (times out). Don't fetch labels >500 papers |
| `$B/publications/years.json` | `year_counts`: `[["2026", 931], ...]` | tiny, fast |
| `$B/publications/{YYYY}.json` | `year`, `publications_count`, `full: true`, `publications[]` | ~3.5 MB, 5-15 s |
| `$B/publications/{YYYY}.json?full=false` | same papers without `authors`, `iuid`, `abstract` | ~0.5 MB, <1 s |
| `$B/publications.json?full=false` | all papers, compact | 6 MB |
| `$B/publications/recent.json` | newest 20 | fast |
| `$B/publications/no_pmid.json`, `no_doi.json`, `no_label.json` | curation lists | |
| `$B/search.json?terms=...` | `terms`, `publications_count`, `publications[]` (full) | fast for rare words |
| `$B/publication/{iuid}.json` | one paper (full) | fast |
| `$B/researcher/{ORCID or iuid}.json` | `family`, `given`, `orcid`, `affiliations`, `publications[]` | fast |
| `$B/researchers_json` | all researchers (note the underscore) | 7.5 MB |
| `$B/journals.json`, `$B/journal/{title or ISSN}.json` | journals; one journal's papers | journal pages can time out |

**Not found is not a 404.** An unknown label, IUID or researcher answers `303` → the HTML home
page. Without `curl -L` you get an empty body; with redirects followed you get HTML with status
200. Check the `Content-Type` is `application/json`. Label routes ignore case
(`label/cryo-em.json` works), but the label *inside* each paper is the exact `value`.

## Publication record

```
iuid                 32 hex chars; links.display.href is the web page
title
authors[]            {family, given, initials, orcid?, researcher?{href}}  (absent if full=false)
type                 "journal-article" or "journal article"
published            "YYYY-MM-DD"; day/month can be 00 ("2026-12-00"); can be in the future
journal              {title, issn, issn-l, volume, issue, pages}   no year field
doi, pmid            either can be null; pmid is a string
labels               {label: qualifier}; qualifier "Service", "Collaborative", ... or null;
                     can be {} (treat a list or null as no qualifiers)
abstract             can be null; may contain HTML tags
xrefs[]              {db, key} cross-references, e.g. {"db": "pmc", "key": "PMC11000595"}
created, modified
```

Derive the year from `published[:4]`. The `years.json` counts use the same rule.

## Labels

71 labels, many of them retired units (`ended` set, e.g. `Advanced FISH Technologies`
2021-2022). `started`/`ended` can be `""` or `null`. Families to know:

- **NGI:** umbrella `National Genomics Infrastructure` (from 2020) plus technology labels
  (`NGI Short read`, `NGI Long read`, `NGI Single cell`, ...) and old site labels
  (`NGI Stockholm (Genomics Production)`, `NGI Uppsala (SNP&SEQ Technology Platform)`, ... 2013-2019).
  One paper often has several. "NGI" does not appear in the umbrella label's name.
- **Bioinformatics:** `Bioinformatics (NBIS)`, `Bioinformatics Support for Computational Resources`,
  `Bioinformatics Support, Infrastructure and Training`, `Bioinformatics Long-term Support WABI`, ...
- **Clinical Genomics:** umbrella `Clinical Genomics` plus one label per city.

So label counts overlap. To count papers for a family, take the union of IUIDs/DOIs.

## Search semantics (from `publications/search.py`)

- Splits terms on spaces; strips `doi:`/`pmid:` prefixes; lower-cases.
- Each word is a **prefix** match against indexes of title words, author names, DOI, PMID,
  published date, ISSN, journal, xrefs, notes and label words. Results are the **union** (OR).
- An ORCID-shaped term also returns that researcher's papers.
- `"quoted"` disables prefix matching for one whole key: a multi-word phrase returns nothing.
  Send plain words.
- Results are sorted by `published`, newest first. Abstracts are not indexed.

So: `TP53` → 16 papers; `single cell` → 1,631 (either word, ~23 s). For all words, send only the
longest word and filter locally for every word, matching at word starts in title, authors,
journal, ISSN, DOI, PMID, published, notes, xrefs and labels: `protein structure` → 290 server
hits for `structure` (~5 s), 60 with both words; `cellular screening` → 126 for `screening`, 11
with both (one only through its `notes`). A plain substring test gives false hits such as
"jou-rna-l", "inte-rna-l".

### Filter: all words, one label, one year

```bash
# "single cell": send only the longest word, filter for both locally
curl -sf --retry 1 --retry-delay 3 --max-time 30 "https://publications.scilifelab.se/search.json?terms=single" | python3 -c '
import json, re, sys
words = ["single", "cell"]
pubs = json.load(sys.stdin)["publications"]
keep = [p for p in pubs if all(re.search(r"(?<![a-z0-9])" + w, p["title"].lower()) for w in words)
        and "National Genomics Infrastructure" in (p.get("labels") or {})
        and p["published"].startswith("2025")]
print(len(pubs), "server hits;", len(keep), "kept")
for p in keep[:5]: print(p["published"], p["doi"], p["title"][:80])'
```

### Filter: label counts for one year

```bash
curl -sf --retry 1 --retry-delay 3 --max-time 30 "https://publications.scilifelab.se/publications/2023.json?full=false" | python3 -c '
import json, sys, collections
pubs = json.load(sys.stdin)["publications"]
c = collections.Counter(l for p in pubs for l in (p.get("labels") or {}))
print(len(pubs), "papers")
for label, n in c.most_common(5): print(n, label)'
```

2023: 883 papers; National Genomics Infrastructure 254, Bioinformatics Support for Computational
Resources 231, NGI Short read 181.

### DOI or PMID → paper

```bash
curl -sf --retry 1 --retry-delay 3 --max-time 30 "https://publications.scilifelab.se/search.json?terms=10.1111/nph.71745" | python3 -c '
import json, sys
for p in json.load(sys.stdin)["publications"]:
    if (p["doi"] or "").lower() == "10.1111/nph.71745":
        print(p["title"], p["pmid"], p["labels"])'
```

→ Cryo-EM (Service), PMID 43039860.

## The MCP client

`MCP/publications/publications_client.py` (standard library) wraps all of this: label
resolution (aliases such as NGI, NBIS, "cryo electron microscopy"; close-match suggestions;
accent-insensitive matching such as "Umea" → `Clinical Genomics Umeå`; a unique all-words match
such as "Swedish NMR"), filter-then-count with `matched_count`/`returned_count`, a 24 h disk
cache in `~/.cache/stolt/publications/`, and per-year compact listings instead of big label files.
Each tool call has one 50 s budget shared by all its requests (MCP clients often give up at 60 s);
a big-label walk that runs out returns `incomplete_years` instead of failing. Each request gets
30 s per attempt and one retry. Timeouts, 5xx, HTML maintenance pages, invalid JSON, truncated
reads and TLS errors are retried; after that a cached copy up to 7 days old is used and the
result gets `stale: true` with the warning first in `note`. Duplicate DOI entries are merged
(labels unioned, `duplicates` listed). The cache prunes files older than 7 days, caps itself at
200 MB and skips search responses over 1 MB. `python3 publications_client.py selftest` probes
`labels.json`, `years.json`, one `?full=false` year and one DOI search for content type and the
keys the client reads (exit 1 on drift). DOIs are accepted as `10.x/...`, `doi:...` or a doi.org URL. PMIDs are accepted
as `43039860`, `PMID:…` or `PMID …`. ORCIDs are accepted hyphenated, as 16 digits or as an
orcid.org URL. Every result has `provenance.calls[]` with the exact URLs and retrieval times.

## Out of scope

`publications-affiliated.scilifelab.se`: papers by SciLifeLab-affiliated researchers, a separate
database not covered by this skill. The write API (needs an API key) is not used.

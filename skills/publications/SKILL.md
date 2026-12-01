---
name: publications
description: Find and count papers that used SciLifeLab infrastructure, using the SciLifeLab Publications DB (publications.scilifelab.se), where each paper is labelled with the facilities/platforms involved. Use when asked about SciLifeLab papers or publications, a facility's or platform's scientific output (e.g. Cryo-EM, National Genomics Infrastructure/NGI, NBIS, Swedish NMR Centre), which facility published on a topic, which facilities a DOI/PMID credits, publication counts per year or facility, or SciLifeLab bibliometrics.
---

# SciLifeLab Publications DB: papers that used SciLifeLab infrastructure

`https://publications.scilifelab.se` lists ~10,500 papers (mostly 2010 onwards) that used SciLifeLab
infrastructure units. Each paper carries one or more **facility labels** (71, e.g. `Cryo-EM`,
`National Genomics Infrastructure`) with a qualifier (`Service`, `Collaborative`, ... or null).
Public read access, no login: add `.json` to a page URL. The site is **slow and flaky**
(some calls take 60 s or return 503): make few calls and reuse results.

## Calling the API

Base `B=https://publications.scilifelab.se`. Use `curl -s --max-time 30`.

| Goal | GET |
|---|---|
| Facility labels + all-time counts | `$B/labels.json` |
| Papers per year (all labels) | `$B/publications/years.json` → `year_counts` |
| One year, compact & fast (no authors) | `$B/publications/{YYYY}.json?full=false` |
| One facility, all years (with authors) | `$B/label/{url-encoded label}.json` |
| Keyword search (also DOI, PMID, ORCID) | `$B/search.json?terms=...` |
| One paper by DB id | `$B/publication/{32-hex iuid}.json` |
| A researcher's papers | `$B/researcher/{ORCID}.json` |

Count one facility in one year (filter, then count):

```bash
curl -s --max-time 30 "https://publications.scilifelab.se/publications/2024.json?full=false" | python3 -c '
import json, sys
pubs = json.load(sys.stdin)["publications"]
hits = [p for p in pubs if "Cryo-EM" in (p.get("labels") or {})]
print(len(hits), "of", len(pubs))
for p in hits[:3]: print(p["published"], p["doi"], p["title"][:80])'
```

With the MCP client (cache, retries, label resolution):
`python3 MCP/publications/publications_client.py label Cryo-EM --year 2024`. Other commands:
`labels`, `search`, `year`, `get`, `counts`, `researcher`. Fields, quirks and more examples:
[references/api.md](references/api.md).

**Network:** needs `publications.scilifelab.se`. If calls fail or time out twice, tell the user
the DB is unavailable; don't estimate counts.

## Pitfalls (read before answering)

1. **Scope.** Only papers that *used SciLifeLab infrastructure*. It is not "all SciLifeLab
   research": papers by SciLifeLab-affiliated researchers are in a separate DB,
   `publications-affiliated.scilifelab.se`. A paper missing here may be there.
2. **Labels must match exactly.** `label/Cryo-EN.json` silently redirects to the HTML home page.
   Resolve the user's wording against `labels.json` first: "Swedish NMR Center" is
   `Swedish NMR Centre`; "NGI Stockholm" is two labels (Genomics Applications / Production).
   If the match is unclear, show the candidates instead of guessing.
3. **Labels overlap.** A paper can have several labels (NGI papers carry the umbrella
   `National Genomics Infrastructure` *and* unit labels such as `NGI Short read`). Label counts
   don't sum to paper counts. Count distinct papers when combining labels. Searching labels for
   "NGI" does not find the umbrella label.
4. **Filter, then count, then truncate.** Report the count of all matches (`matched_count`),
   never the length of a shortened list.
5. **Year = year of `published`.** Dates can be partial (`2026-12-00`) or a future issue date
   (6 papers are dated 2027). There is no `journal.year`. The current year is incomplete; say
   "so far".
6. **Search is metadata-only and ORs words.** It prefix-matches each word in titles, author
   names, journal, DOI, PMID and label words; no abstracts. `single cell` returns every paper with
   "single" *or* "cell" (1,631); keep only hits containing all words. Quoted phrases return
   nothing. No hits does not mean no papers.
7. **DOI/PMID have no direct route.** Use `search.json?terms=<doi or pmid>` and keep the hit whose
   `doi`/`pmid` equals the input exactly.
8. **Slow site.** Big files (a full year ≈ 3.5 MB, `National Genomics Infrastructure` label >10
   MB) can time out. Prefer `?full=false` year listings for counting; fetch authors only for the
   few papers you show. Don't re-fetch: reuse what you have.

## Steps

- **"How many papers did facility X publish (in year Y)?"** resolve X via `labels.json` → with a
  year: `/publications/Y.json?full=false` filtered by label; without a year: `publications_count`
  from `labels.json`.
- **"Which facilities published most in year Y?"** `/publications/Y.json?full=false` → count labels;
  mention the overlap.
- **"Which facility is credited on DOI/PMID Z?"** search → exact match → labels with qualifiers.
- **"Papers on topic T from facility X"** search T → filter by exact label (and year).
- **Trend over years:** `/publications/years.json` (all) or the label file grouped by
  `published[:4]`.

## Answer format

> **Cryo-EM, 2024: 45 papers** in the SciLifeLab Publications DB (label `Cryo-EM`). Newest:
> - Cho J … Willhammar T (8 authors). *Localized Boron Sites in Large Pore Borosilicate Zeolite
>   EMM-59 Determined by Electron Crystallography.* J. Am. Chem. Soc. 2024-12-18.
>   doi:10.1021/jacs.4c14478 (Service)
> - …
>
> Counts only papers that used the facility; a paper can also carry other facility labels.
>
> *Source: SciLifeLab Publications DB, https://publications.scilifelab.se/label/Cryo-EM.json,
> retrieved 2026-12-01. Infrastructure-assisted papers only; affiliated-researcher papers are in
> publications-affiliated.scilifelab.se.*

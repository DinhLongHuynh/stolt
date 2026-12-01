# SciLifeLab Data Repository: Figshare API reference

Base URL `https://api.figshare.com/v2`. Public, no login, JSON. SciLifeLab items are Figshare
**group 26201** (portal <https://figshare.scilifelab.se>, DOI prefix `10.17044/scilifelab.`).
Everything below was checked against the live API on 2026-12-01.

## Routes

| Route | Returns |
|---|---|
| `GET /articles?group=26201&page_size=N&page=P` | Item summaries. Add `&order=published_date&order_direction=desc` for newest first |
| `POST /articles/search` | Item summaries matching `search_for` (body below) |
| `GET /articles/{id}` | Full metadata of the **latest** version, incl. `files` |
| `GET /articles/{id}/versions` | `[{version, url}]` |
| `GET /articles/{id}/versions/{N}` | Full metadata of version N (its own licence, DOI, files) |
| `GET /articles/{id}/files?page_size=1000&page=P` | Files of the latest version. **Default page size is 10** |

- `page_size` maximum is 1000 (`1001` → HTTP 400 "page_size: 1001 is greater than the
  maximum of 1000"). The whole group (260 items) fits in one page.
- Unknown id or version → HTTP 404 `{"message": "Entity not found: ...", "code": "EntityNotFound"}`.
- Too many requests in a short time → HTTP 403 with an HTML body (nginx). The block is
  per client and lifts after a few minutes. Seen after ~250 sequential item fetches.
  The MCP client caches responses in memory for 10 minutes (one fetch per URL even for
  parallel calls) to stay under this. It times out after 15 s per attempt, 25 s overall.

### Search body

```json
{"search_for": "ancient DNA", "group": 26201, "page_size": 1000, "page": 1}
```

Without `"group": 26201` the search runs over all of Figshare (e.g. `protein` returns
Frontiers supplements from groups 11854 / 11929).

## Search syntax (verified, group 26201, 2026-12-01)

| Query | Hits | Meaning |
|---|---|---|
| `protein` | 62 | Free text over title, description, keywords, categories, authors |
| `cancer` / `plasma` | 38 / 18 | |
| `cancer plasma` | 7 | Space = AND |
| `cancer and plasma` | 7 | Lower-case `and` is ignored (same as above) |
| `cancer OR plasma` | 47 | `OR` works |
| `cancer AND plasma` | 100+ | **Broken**: upper-case `AND` returns loosely related items. Don't use |
| `cancer NOT plasma` | 48 | **Broken**: more hits than `cancer`; NOT is not honoured |
| `single cell` vs `"single cell"` | 20 vs 13 | Quoted phrase works in free text |
| `proteom`, `proteom*`, `proteomics` | 40, 40, 43 | Matching is stemmed/loose; `*` adds nothing |
| `:title: protein` | 14 | Title only |
| `:title: single cell` | 23 | Several unquoted words after a selector = ANY word (OR-like) |
| `:title: "single cell"` | 0 | Quoted phrase after `:title:` only matches a **whole** title |
| `:title: "metaJAM Resources"` | 1 | (whole title: works) |
| `:description: protein` | 56 | Description only |
| `:author: Lundberg` | 5 | Author name |
| `:author: Emma Lundberg` | 14 | **Wrong**: any author named Emma *or* Lundberg (e.g. Emma Torell) |
| `:author: "Emma Lundberg"` | 2 | Correct: 14315777, 26116974. Quote full names |
| `:keyword: proteomics` | 8 | The item's keywords (`tags` in the response) |
| `:keyword: "ancient DNA"` | 2 | Quoted phrase works |
| `:category: Proteomics` | 27 | Category title |
| `:category: "Cancer diagnosis"` | 7 | Quoted phrase works |
| `:description: "single cell"` | 14 | Quoted phrase works |
| `:doi: 10.17044/scilifelab.35038009` | 1 | |
| `:resource_title: metaJAM` | 1 | Linked resource title |
| `:tag: proteomics` | error | HTTP 400 `unknown selector`; use `:keyword:` |
| `:author: "Lundberg" OR :author: "Uhlén"` | 8 | OR between field filters works |
| `:title: metaJAM OR :title: Anthophora` | 3 | |
| `MS` | error | HTTP 422 `Expected length to be at least 3 characters` |
| `:title:` (selector only) | error | HTTP 500 |
| `TP53`, `p53` | 0 | No item mentions it: metadata only, not file contents |
| `1:2:3` | (hits) | Not a selector: a selector is `:word:` at the start of a token |

Search can also return **unpublished** items with `published_date: null` (e.g. 34735341,
"Early Epigenetic Biomarkers…"); `GET /articles/34735341` is 404. Drop them. The group
listing (`/articles?group=26201`) does not include them.

## Item summary fields (list and search)

`id, title, doi (with .vN of the latest version), defined_type_name, group_id,
published_date, url_public_html, url_public_api, resource_title, resource_doi`.
`published_date` is the **latest version's** date (28351367: 2026-04-10, v3; v1 was
published 2025-06-11). The first publication date is only in `/versions/1`.
No licence or size: fetch the item for those.

`defined_type_name` counts on 2026-12-01 (260 items): dataset 138, presentation 48,
educational resource 31, online resource 13, journal contribution 11, poster 10,
software 5, figure 3, workflow 1.

## Item fields (`/articles/{id}` and `/versions/{N}`)

```
id, title (may contain HTML), doi, version, group_id (must be 26201), defined_type_name
published_date, modified_date, url_public_html, citation
license {name, url}                     differs per item and version
authors[] {full_name, orcid_id}
tags[] (= keywords), keywords[], categories[] {title}
description                             HTML; strip tags
funding_list[] {title}, references[], resource_title / resource_doi (linked paper or code)
size                                    total bytes, also set when files are hidden
files[] {id, name, size, download_url, computed_md5, supplied_md5, mimetype, is_link_only}
is_embargoed, embargo_type ("file"), embargo_date, embargo_reason
is_metadata_record, metadata_reason     data not in the repository ("files" empty or absent)
```

Licences on 2026-12-01: CC BY 4.0 (197), Restricted Access (38,
<https://www.scilifelab.se/data/restricted-access/>), CC BY-NC-ND 4.0 (8),
CC BY-NC-SA 4.0 (6), MIT (4), CC0 (3), CC BY-NC 4.0, CC BY-SA 4.0, Apache 2.0, GPL 3.0+ (1 each).

## Examples (live 2026-12-01)

- **Versioned DOI.** `10.17044/scilifelab.28351367.v1` → `/articles/28351367/versions/1`:
  licence *Restricted Access*. Versions 1, 2, 3 exist; v3 (2026-04-10) is *CC BY-NC-SA 4.0*.
  `/articles/28351367` always returns v3.
- **Largest file.** `/articles/35038009/files?page_size=1000` (metaJAM Resources): 5 files,
  810,293,251,459 bytes. Largest `gtdb_226.tar.gz`, 402,986,032,119 bytes (403.0 GB). The
  API lists `taxadb_nucl.sqlite` (73.5 GB) first, so don't take the first file.
- **Embargo.** 32626056 (Plasma Proteome Profiling of Ovarian Tumors): `is_embargoed`
  true, `embargo_date` 2027-08-20, no files listed, but `size` 5.7 GB.
- **Metadata-only.** 28342484 (RNA-Seq data from Ovarian Tumours): `is_metadata_record`
  true, reason "Because our data is sensitive.", licence Restricted Access, no files.
- **Out of scope.** 35169940 has `group_id` 11929 and DOI `10.3389/fmed...`: not SciLifeLab.

### Python: complete file list, largest first

```bash
python3 - <<'EOF'
import json, urllib.request
A = "https://api.figshare.com/v2"
get = lambda u: json.load(urllib.request.urlopen(urllib.request.Request(u, headers={"User-Agent": "stolt-agent-toolkit/0.1"}), timeout=30))
item = get(f"{A}/articles/35038009")
assert item["group_id"] == 26201
files, page = [], 1
while True:
    chunk = get(f"{A}/articles/35038009/files?page_size=1000&page={page}")
    files += chunk
    if len(chunk) < 1000: break
    page += 1
for f in sorted(files, key=lambda f: -f["size"]):
    print(f"{f['size'] / 1e9:8.1f} GB  {f['name']}")
EOF
```

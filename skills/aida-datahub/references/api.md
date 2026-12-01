# AIDA Data Hub API reference

One public endpoint, no login, no paging:
`GET https://datahub.aida.scilifelab.se/api/1.0/metadata.json` (~355 kB). It returns a JSON
**list**, one item per dataset (77 on 2026-12-01). `/api/v1.0/...` returns 404. The API page
is `https://datahub.aida.scilifelab.se/api/`. There is no per-dataset JSON route: download
the list once and filter locally. Dataset landing page:
`https://datahub.aida.scilifelab.se/<DOI>`, e.g. `.../10.23698/aida/affai`.

Numbers below were measured on the live file on 2026-12-01. "missing 48" means the key is
absent in 48 records; nearly all such gaps are the 48 SCAPIS records, which have a reduced
schema. Always use `.get()` and treat `None`, `""`, `"-"` and `[]` as "not reported".

## Item structure

### `datacite` (schema.org `Dataset`)

| Field | Type | Notes |
|---|---|---|
| `@id` | str | DOI URL `https://doi.org/10.23698/aida/<slug>`. Synthetic sets: `.../aida/synthetic/<slug>` |
| `name` | str | Title |
| `about` | str | `Radiology` 65, `Pathology` 11, `Radiology/Radiotherapy` 1 (LUND-PROBE) |
| `url` | str | Landing page |
| `author[]` | {name, @id (ORCID/URL), @type} | Person 124, Organization 48 (SCAPIS) |
| `publisher` | {name: "AIDA"} | |
| `copyrightYear` | int | 2019–2026 |
| `copyrightHolder[]` | {name, url or @id} | |
| `provider[]` | {name, email, @id} | missing 48. Contacts incl. `aida-data@nbis.se` |
| `dateCreated` / `datePublished` / `dateModified` | `YYYY-MM-DD` | published 2019-01-09 … 2026-03-24 |
| `keywords` | str | Comma-separated, e.g. `"Radiology, X-ray, Annotated, Femur"` |
| `version` | str | missing 48 |
| `description` | str | Markdown-ish text with hard line breaks; patient numbers live here |
| `license[]` | {name, id (page#anchor), abstract} | `Controlled access` 77, `AIDA BY license` 26, `AIDA license` 2, `AIDA BY CA license` 1 |
| `citation[]` | {@id (paper DOI URL), name (reference)} | missing 48, **null 9** |

### `other`

| Field | Type | Notes |
|---|---|---|
| `shortName` | str | Unique, e.g. `AFFAI`, `BRLN`, `SCAPIS-CT-SITE-1-BODY` |
| `origin` | str | `Clinical` 75, `Synthetic` 2 (BRGANDI, SHBAMRI) |
| `status` | str | `Ongoing` 54, `Completed` 23. Not an availability flag |
| `annotation` | str | Free text on labels; missing 48 |
| `countries-shared` | [ISO-2] | Countries the data was shared with; SE 75, US 22, CN 13…; one `[]` |
| `organ[]` | {name, sctid (SNOMED CT)} | See organ counts below |
| `age-span` | str | `50-64` 48, null 8, `""` 4, `15+` 4, `-` 2, others |
| `bytes` | int | Present in all 77. 0.33 GB … 11.22 TB (BCCC); total 68.22 TB |
| `numberOfScans` | int / null / **str** | int 52, null 24 (all SCAPIS RE-EXAMINATION-600), str 1 (BRGANDI: `"100000 4-channel MR images per generative model"`) |
| `numberOfAnnotations` | int / null | int 25, null/missing 52. 0 in 7, all with `annotation` text: BRLN, BRMBR, CTSKULL say "no in-image annotations"; BCCC, EJR2023, MBTST-DM, MICROMEN describe uncounted labels. 0 is ambiguous: read `annotation` |
| `resolution` | str | Free text (`20x`, `x40`, `Typically 0.5 isotropic`); missing 48, null 6, `""` 1 |
| `modality[]` | [str] | DICOM codes, see below |
| `scanner` | **list** / null | list 18, null 11, missing 48 |
| `stain` | str | Pathology only, e.g. `H&E (hematoxylin and eosin)`; null 17 |
| `phase` | str | Contrast phase for CT, e.g. `Contrast enhanced, pulmonary arterial phase`; null 27 |
| `image` | str | Thumbnail path (SCAPIS: a logo) |
| `exampleImage[]` | {title, url, thumbnail-url} | Relative paths on the site; missing 48 |
| `caseLevelAnnotaions` / `imageLevelAnnotations` | str | Only SPROB20 (note the typo in the key) |

### `additional` (HTML)

Sections at `<h2 id>`/`<h3 id>`: `license` 77, `controlled-access` 77, `file-formats` 66,
`aida-by-license` 27, plus per-dataset notes (`pixel-position-scaling`, `kernels`, `labels`,
`sampling-procedure`...). **Extract links before stripping tags.** The `controlled-access`
section decides the access route:

| Route | Count | How to recognise | What the user must do |
|---|---|---|---|
| REMS | 21 | `<a class="button" href="https://rems.dsp.aida.scilifelab.se/apply-for?resource=https://doi.org/10.23698/aida/<slug>">Apply for access</a>` | Log in with Life Science Login, fill in the application, accept the agreement; a handler reviews it. Recipient researcher needs ≥ PhD in a relevant field; applicant should be an authorised signatory. Help: https://docs.datahub.aida.scilifelab.se/data/data-sharing-request/ |
| Email | 8 | `mailto:<provider>?cc=...,aida-data@nbis.se&subject=Requesting access to dataset doi:...&body=<template>` | Email the provider from an institutional account to request a data sharing agreement (templates: https://datahub.aida.scilifelab.se/sharing/templates/). AFFAI, DRLI, DRSKE, EJR2023, LESSER, MBTST-DM, MEGRE, MICROMEN |
| SCAPIS | 48 | link to `/datasets/scapis/#access`, `mailto:scapis@scapis.org` | Apply to SCAPIS (Hjärt-Lungfonden); after approval contact aida-data@nbis.se for PI verification (photo ID, short video call); then accounts (institutional email, SMS phone, SSH key) and download via DGX-2 |

General access page: https://datahub.aida.scilifelab.se/data/ . "AIDA BY license" sections hold
the attribution terms (use within AIDA; cite the listed dataset and paper).

**Licence mismatch.** The licence heading in `additional` can differ from `license[]`:
CTPEL and CTSKULL list "AIDA license" but the page text says "AIDA BY license"; MEGRE lists
"AIDA BY license" but the page says "AIDA BY CA license" (attribution + co-authorship). The
client reports both, with notes "listed in page text but not in license[]" /
"listed in license[] but not as a heading in the page text", and list rows get `licence_note`.

## Modality codes (DICOM)

| Code | Meaning | Datasets | User words |
|---|---|---|---|
| `CT` | Computed tomography | 53 (48 SCAPIS) | CT, CAT scan |
| `SM` | Slide microscopy = whole-slide pathology images | 11 (= all Pathology) | WSI, whole slide, histology, digital pathology |
| `CR` | Computed radiography (X-ray) | 6 | X-ray, radiograph |
| `MR` | Magnetic resonance | 6 | MRI |
| `MG` | Mammography | 1 (MBTST-DM) | mammogram |
| `Synthetic CT` | CT computed from MR (not a real CT) | 1 (LUND-PROBE, with MR) | sCT |

No `WSI`, `DX`, `US` or `PT` codes occur today (`DX` is mapped together with `CR` for
"X-ray" in case it appears).

## Organs (`organ[].name`, a dataset may list several)

Heart 24, Lung 13, Body 13, Breast 4, Prostate 4, Skin 3, Colon 3, Brain 3, Knee 2, and one
each: Femur, Ankle, Pelvis, Skull, Liver, Ovary, Skeleton, Elbow, Shoulder; LUND-PROBE also
lists radiotherapy structures (CTV, PTV, Femoral Heads, Genitalia, Fiducials, Penile Bulb,
Rectum, Bladder, Body).

Breast: BRLN, BRMBR, DRBR (SM) and MBTST-DM (MG). BRLN is axillary lymph nodes from breast
cancer cases.

## SCAPIS

48 of 77 records are SCAPIS cardiopulmonary CT from 6 sites: `SCAPIS-CT-SITE-<1..6>-{BODY,CASC,CCTA,LUNG}`
(24, scan counts present) and `SCAPIS-RE-EXAMINATION-600-CT-SITE-<1..6>-{BODY,HEART-CONTRAST,HEART-NO-CONTRAST,LUNG}`
(24, scan counts null). CASC = coronary artery calcium score, CCTA = coronary CT angiography.
`numberOfScans` (e.g. 6108) counts examinations; the "File formats" note counts `.dcm` files
(e.g. 161,391), which is a different number. The SCAPIS landing page summarises only 24 datasets.

## Totals (2026-12-01)

- Scans: 162,786 summed over the 52 datasets with an integer; 24 null; BRGANDI is text.
- Annotations: 1,055,661 over 25 datasets (BRGANDI alone 1,000,000).
- Size: 68,220,004,458,922 bytes = 68.22 TB (decimal units, as the site shows, e.g. AFFAI 3.88 GB).

## Recipes

```bash
URL=https://datahub.aida.scilifelab.se/api/1.0/metadata.json
# Counts by area and modality
curl -s $URL | python3 -c '
import json, sys, collections
d = json.load(sys.stdin)
print(collections.Counter((x.get("datacite") or {}).get("about") for x in d))
print(collections.Counter(m for x in d for m in ((x.get("other") or {}).get("modality") or [])))'

# Access links for one dataset (links first, then text)
curl -s $URL | python3 -c '
import json, sys, re, html
for x in json.load(sys.stdin):
    if (x.get("other") or {}).get("shortName") == "BRLN":
        a = x.get("additional") or ""
        sec = re.search(r"<h3 id=\"controlled-access\">(.*?)(?=<h[23] |$)", a, re.S)
        frag = sec.group(1) if sec else ""
        for href in re.findall(r"href=\"([^\"]+)\"", frag):
            print(html.unescape(href)[:150])
        print(re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", frag))).strip()[:600])'
```

The MCP client (`MCP/aida-datahub/aida_datahub_client.py`) implements these rules and runs
as a CLI: `summary`, `list --modality SM --organ breast`,
`list --published-year 2024 --sort size` (sort: size | scans | published; status any case;
`--area Radiology/Radiotherapy` = LUND-PROBE only), `search "femur fracture"` (also matches
author/institution names, accent-insensitive: `search linkoping`; retries once with a close
spelling), `get AFFAI`.

Matching rules: `--organ` matches the start of a word of the organ name (`lungs` → Lung,
`fem` → Femur; `ear` does not match Heart, `CT` does not match CTV) plus a few aliases
(`head` → Brain/Skull, `chest`/`thorax` → Lung/Heart, `bowel` → Colon/Rectum, Swedish
`lunga`, `hjärna`, `hjärta`, `bröst`). `--modality` accepts codes and words, plural or with
"scan"/"image" (`CT scan`, `X-rays`, `radiographs`, `mammograms`, `whole slide images`,
`synthetic-ct`) and comma lists (`CT,MR` = either). `get` accepts DOI/page URLs with
`www.`, `?query` or `#fragment` (e.g. the `license[].id` values), quotes and `_` for `-`.
Blank filters count as unset; `limit` < 0 and non-four-digit years are errors. In search, a
modality named in the query outranks an organ reached only through an alias, so
"chest x-rays" lists the CR datasets first (no chest X-ray dataset exists). Search
`total_matching` counts datasets matching every term; partial hits are counted in
`partial_matches`. Non-SCAPIS datasets rank before SCAPIS. Modality and status filters also
accept any value present in the catalogue (a new code such as `XA` works). `provenance`
gains `schema_warnings` when a relied-on key (`datacite.@id/name/about/license`,
`other.shortName/modality/organ/bytes/status`, `additional`) is missing or in < 90% of records.

- Published in 2024: 25 (ANKLEFX + 24 SCAPIS-CT-SITE). Largest: BCCC 11.22 TB.

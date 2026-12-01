---
name: aida-datahub
description: Find and describe medical imaging datasets for AI research in Sweden on the AIDA Data Hub (SciLifeLab/NBIS, datahub.aida.scilifelab.se). Use when asked about radiology or pathology training data, whole-slide images (WSI), digital pathology, histology slides, CT, MRI, X-ray or mammography datasets, SCAPIS imaging, a dataset's size, scan count, licence, DOI (10.23698/aida/...), or how to get access to Swedish clinical images for machine learning.
---

# AIDA Data Hub: medical imaging datasets for AI

AIDA Data Hub (SciLifeLab/NBIS) shares medical imaging datasets for AI research:
radiology (CT, MR, X-ray, mammography) and pathology (whole-slide images). **The metadata is
public; the images are not.** Every dataset is "Controlled access" and needs an approved
application or data sharing agreement. You can describe datasets, never fetch images.

## Calling the API

One public JSON file, no login, holds every dataset (77 on 2026-12-01, ~355 kB):
`https://datahub.aida.scilifelab.se/api/1.0/metadata.json` (the path is `/api/1.0/`, not
`/api/v1.0/`). It is a list; each item has `datacite` (schema.org Dataset: `@id` DOI, `name`,
`about`, `license[]`, `author[]`, `citation[]`...), `other` (`shortName`, `modality[]`,
`organ[]`, `numberOfScans`, `bytes`, `status`...) and `additional` (HTML with access and
licence text). Dataset page: `https://datahub.aida.scilifelab.se/10.23698/aida/<slug>`.

Download once, then filter locally. Example: whole-slide breast datasets.

```bash
curl -s -A stolt-agent-toolkit/0.1 https://datahub.aida.scilifelab.se/api/1.0/metadata.json | python3 -c '
import json, sys
for d in json.load(sys.stdin):
    dc, o = d.get("datacite") or {}, d.get("other") or {}
    organs = [x.get("name") for x in (o.get("organ") or []) if x]
    if "SM" in (o.get("modality") or []) and "Breast" in organs:
        print(o.get("shortName"), dc.get("@id"), o.get("numberOfScans"), o.get("bytes"),
              [l.get("name") for l in (dc.get("license") or [])])'
```

All fields, modality codes, value distributions and the access HTML:
[references/api.md](references/api.md). If an MCP server `aida-datahub` is connected, prefer
its tools (`summary`, `list_datasets`, `search_datasets`, `get_dataset`): they apply the rules
below. **Network:** needs `datahub.aida.scilifelab.se`; if blocked (proxy/403), say so and
don't answer from memory.

## Pitfalls (read before answering)

1. **Metadata only.** Never claim you can download, open or show images. If asked to, say
   they are under controlled access and give the dataset's access route (pitfall 2).
2. **Access differs per dataset.** Read the "Controlled access" section of `additional` and
   extract its links *before* stripping HTML. Three routes exist: **REMS** (21 datasets:
   "Apply for access" link `https://rems.dsp.aida.scilifelab.se/apply-for?resource=<DOI URL>`,
   Life Science Login, recipient researcher needs a PhD in a relevant field); **email the
   provider** from an institutional account to request a data sharing agreement (8, e.g.
   AFFAI); **SCAPIS** (48): apply to SCAPIS first, then AIDA verifies the PI
   (`https://datahub.aida.scilifelab.se/datasets/scapis/#access`).
3. **Report every licence, and check the page text.** `license[]` can hold several, e.g.
   "Controlled access" + "AIDA BY license" (attribution; publications must cite the listed
   works). In 3 datasets the licence heading in `additional` differs from `license[]`:
   CTPEL and CTSKULL ("AIDA license" vs page "AIDA BY license") and MEGRE ("AIDA BY license"
   vs page "AIDA BY CA license", which adds co-authorship). Report both and point to the page.
4. **Modality codes are DICOM.** `SM` = slide microscopy = whole-slide pathology (users say
   WSI; there is no `WSI` code), `CR`/`DX` = X-ray, `MG` = mammography, `MR` = MRI, `CT`,
   `Synthetic CT` = CT generated from MR. Translate user words, explain codes in the answer.
5. **Missing is not zero.** Many fields are missing or null (`annotation`, `citation`,
   `resolution`, `scanner`, `age-span` "" or "-"). Say "not reported"; never print 0 or guess.
6. **Counts are messy.** `numberOfScans` is an int in 52 datasets, null in 24 (all SCAPIS
   RE-EXAMINATION-600) and text in BRGANDI ("100000 4-channel MR images per generative
   model"). Keep text as text. Catalogue totals are lower bounds: give the coverage ("52 of 77
   report a number"). Scans are images/series, not patients; patient counts appear only in
   the description. `numberOfAnnotations` 0 is ambiguous: all 7 datasets with 0 have
   `annotation` text. BRLN, BRMBR and CTSKULL say there are no in-image annotations; BCCC,
   EJR2023, MBTST-DM and MICROMEN describe labels that were not counted. Read `annotation`;
   null/missing means unknown. The annotation total (1,055,661) is mostly synthetic
   (BRGANDI 1,000,000); `summary()` gives `sum_excluding_synthetic`.
7. **Area labels.** `about` is "Radiology" (65), "Pathology" (11) or "Radiology/Radiotherapy"
   (1, LUND-PROBE). Include the last when filtering radiology, but report the label as is.
8. **Read organ and modality together.** organ "Breast" covers both WSI (BRLN, BRMBR, DRBR)
   and mammography (MBTST-DM); BRLN is axillary lymph nodes from breast cancer cases.
9. **Status.** "Ongoing" (54) vs "Completed" (23) describes curation; Ongoing ≠ unavailable.
10. **Synthetic data.** `origin` "Synthetic" (BRGANDI, SHBAMRI; DOIs under
    `10.23698/aida/synthetic/...`) is generated, not patient data, and LUND-PROBE's
    `Synthetic CT` is computed from MR. Say so.

## Steps

- **"Is there a dataset on X?"** `search_datasets("X")` (or keyword/description match), then
  `get_dataset` for the hits you report. Use modality/organ filters for "all WSI of breast".
  Search also matches author and institution names ("Karolinska", "Linköping"; accents
  optional), stain/scanner/resolution ("H&E", "NanoZoomer", "Aperio"), and treats modality
  words ("x-rays", "CTs", "whole slide images") as filters and "chest"/"head"/"bowel" as
  organ groups. If no dataset matches every word it retries once with a close spelling of
  the unmatched word (`spelling_corrected`: tell the user). A modality absent from the
  catalogue (e.g. PET in "PET/CT") is flagged in `note`. A DOI or page URL as query puts
  that dataset first. "us", "pt", "nm" count as modalities only in capitals (US, PT, NM).
  Ranking: datasets matching every term, non-SCAPIS before SCAPIS, then by score.
- **Read the counts right.** `total_matching` counts only datasets matching *every* term.
  When it is 0, `partial_matches` gives the number of partial hits listed: say "no dataset
  matches X; closest are ...", never "49 datasets match". For counts or "all X" questions,
  use `list_datasets()` (the catalogue is small) or `summary()`, not search totals.
- **"Largest / newest / published in 2024?"** `list_datasets(sort="size"|"scans"|"published",
  published_year=2024)`; rows carry `size_bytes` and `published`.
- **"How many ...?"** `summary()`: counts by area, modality, organ, status, licence, route;
  scan totals with coverage.
- **"How do I get access?"** `get_dataset` → `access.route`, `instructions`, `links`, and
  the dataset page. Quote the requirements; don't promise approval.
- **Citing:** give the dataset DOI, `cite_dataset_as`, and related paper DOIs (`citation[]`).

## Answer format

For several datasets: say how many match fully (`total_matching`) and list them; if only
partial matches exist, say so explicitly and name the closest few. For one dataset:

> **AFFAI**: X-ray examinations of atypical femoral fractures
> ([doi:10.23698/aida/affai](https://doi.org/10.23698/aida/affai))
> - Radiology, CR (computed radiography = X-ray), femur; status Completed
> - 981 scans, 981 annotations, 3.88 GB; resolution and scanner not reported
> - Licences: Controlled access + AIDA BY license (attribution)
> - Access: email the provider (jorg.schilcher@liu.se, cc chunwan@kth.se, aida-data@nbis.se)
>   from your institutional account to request a data sharing agreement; the pre-filled
>   email is on the [dataset page](https://datahub.aida.scilifelab.se/10.23698/aida/affai).
>   I cannot download the images.
>
> *Source: AIDA Data Hub metadata API v1.0
> (https://datahub.aida.scilifelab.se/api/1.0/metadata.json), retrieved 2026-12-01.
> Metadata only; images under controlled access.*

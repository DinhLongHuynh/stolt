# Swedish Pathogens Portal data: API reference

The portal (https://www.pathogens.se, source: github.com/ScilifelabDataCentre/swedish-pathogens-portal)
has no API of its own. This file documents the services it reads from, as the portal uses them.

## 1. Genomic data: EBI Search over ENA

Base: `https://www.ebi.ac.uk/ebisearch/ws/rest/{domain}`. Public, no login, JSON with `format=JSON`.
Docs: https://www.ebi.ac.uk/ebisearch/documentation/rest-api

Base query, as on the portal's Genomic data page: `(country:"Sweden") AND tag:pathogen`.
`country:"Sweden"` also matches "Sweden, Stockholm" and "Sweden, NA, NA".

| Data type | Domain | Swedish records (Dec 2026) | Useful facets |
|---|---|---|---|
| Sequences | `embl-pathogen` | 22,645 | classification, TAXON, collection_date, host, region |
| SARS-CoV-2 sequences | `embl-covid19` | 1,114 | (not in embl-pathogen) |
| Analyses | `sra-analysis` | 11,595 | TAXON, analysis_type, host, center_name |
| Raw reads | `sra-experiment` | 19,435 | TAXON, host, center_name, instrument_platform, library_strategy, first_public_date, region |
| Samples | `sra-sample` | 23,084 | TAXON, center_name, broker_name, first_public_date, region |
| Assemblies | `genome_assembly` | 7,410 | TAXON, host, genome_representation |

Facets differ per domain (e.g. `sra-sample` has no `host` facet).

### Parameters

| Param | Meaning |
|---|---|
| `query` | Lucene-like: `AND`, `OR`, `NOT`, `field:value`, `field:"phrase"`, `field:[a TO b]` |
| `size` | records to return (max 100); `0` for counts only |
| `start` | offset |
| `fields` | comma-separated fields per record, e.g. `acc,scientific_name,TAXON,collection_date,host,center_name` |
| `sort` | `collection_date:descending`, `first_public_date:descending` (raw reads, samples) |
| `facetfields`, `facetcount` | which facets and how many values each; omit `facetfields` (with `facets=`) for all |

Dates are `YYYYMMDD` strings: `collection_date:[20230101 TO 20231231]` (also `[2023 TO 2023]`).
Date facets come back per year. Records without a date: `NOT collection_date:[* TO *]`.

### Filtering on a pathogen

| Clause | Matches | E. coli samples |
|---|---|---|
| `scientific_name:"Escherichia coli"` | the taxon and every name starting with it (strains, serovars, species of a genus) | 5,054 |
| `TAXON:562` | that exact NCBI taxon | 4,871 |
| `lineage_path:…` | **nothing useful**: returns every record | 23,084 |

The phrase count equals ENA Portal API `tax_tree(562)` (5,054). `TAXON` on a genus (Salmonella 590)
gives 0, because records sit on species and serovars. Salmonella by phrase: 1,022 samples
(S. enterica 729, serovar Typhimurium 197, Dublin 28, Infantis 24, …).

### Names: ENA taxonomy

`https://www.ebi.ac.uk/ena/taxonomy/rest/scientific-name/{name}` (exact), then
`.../any-name/{name}` (common names, synonyms), or `.../tax-id/{id}`. Returns a list of
`{taxId, scientificName, rank, lineage, …}`; HTTP 404 or `[]` if none.

| Input | Endpoint | Result |
|---|---|---|
| SARS-CoV-2 | any-name | 2697049 Severe acute respiratory syndrome coronavirus 2 |
| mpox | any-name | 10244 Monkeypox virus |
| measles | any-name | 11234 Measles morbillivirus |
| HIV | any-name | 11676 HIV-1 (also HIV-2, HIV, …) |
| RSV | any-name | 12814 Respiratory syncytial virus |
| hepatitis C virus | any-name | 3052230 Orthohepacivirus hominis |
| Giardia lamblia | any-name | 5741 Giardia duodenalis |
| MRSA, tuberculosis | suggest-for-search | wrong (a fish, a fungus): map by hand to S. aureus, M. tuberculosis |

### Records and links

```bash
curl -s -G https://www.ebi.ac.uk/ebisearch/ws/rest/genome_assembly \
  --data-urlencode 'query=(country:"Sweden") AND tag:pathogen AND scientific_name:"Listeria monocytogenes"' \
  --data-urlencode 'size=5' --data-urlencode 'format=JSON' \
  --data-urlencode 'fields=acc,scientific_name,collection_date,assembly_level,description' \
  --data-urlencode 'sort=collection_date:descending' | python3 -c '
import json, sys
for e in json.load(sys.stdin)["entries"]:
    f = e["fields"]; print(e["acc"], f["collection_date"], f["assembly_level"], f["description"],
                           "https://www.ebi.ac.uk/ena/browser/view/" + e["acc"])'
```
Every field comes back as a list (`"collection_date": ["20251013"]`); empty lists for missing.

### Examples (Dec 2026)

- Campylobacter: sequences 78, analyses 1,695, raw reads 1,836, samples 1,875, assemblies 1,203.
  Samples: C. jejuni 1,677, C. coli 109. 285 samples (15%) have no collection date.
- E. coli samples by collection year: 2022: 631, 2023: 543, 2024: 261, 2025: 2. The drop is
  publication lag. 350 of 5,054 have no date.
- Influenza A sequences: 5,524, mostly wild-bird surveillance (host "mallard" 4,110,
  "Anas platyrhynchos" 863, "Mallard" 56, region Ottenby).
- Mpox: sequences 0, analyses 3, raw reads 2, samples 1, assemblies 1.
- SARS-CoV-2: sequences 1,114 (embl-covid19), raw reads 333, samples 337, assemblies 0.
- Top sample submitters: Örebro University Hospital 2,326; PHAS 1,503 (+ "Public Health Agency of
  Sweden" 979); SVA 1,310; Uppsala University 1,281.

## 2. Wastewater: SLU-SEEC surveillance

Dataset DOI 10.17044/scilifelab.14256317 (CC BY 4.0). The Figshare record holds only a README; the
data are on the dashboard page. The file name carries the upload date, so read the link each time:

```bash
curl -s https://www.pathogens.se/dashboards/slu-wastewater/ | python3 -c '
import json, re, sys
for b in re.findall(r"<script type=\"application/ld\+json\">(.*?)</script>", sys.stdin.read(), re.S):
    d = json.loads(b)
    if d.get("@type") == "Dataset": print([x["contentUrl"] for x in d.get("distribution", [])], d.get("dateModified"))'
```

One row per target × sample (weekly, from 2023-09-11):

| Column | Meaning |
|---|---|
| `target` | `SARS CoV-2`, `Influenza A virus`, `Influenza B virus`, `RSV`, `Norovirus GII` (since 2025-09), `PMMoV` (faecal marker) |
| `sample` | sample id, e.g. `w37y23gav` (week 37, 2023, Gävle) |
| `sampling_date` | Monday of the sampled week |
| `city` | treatment plant (19; ASCII names; Stockholm-Bromma/-Grodinge/-Henriksdal/-Kappala) |
| `inhabitants` | population connected to the plant |
| `copies_l` | genome copies per litre (affected by rain, snowmelt) |
| `copies_day_inhabitant` | copies per day per inhabitant (flow- and population-corrected; best across sites) |
| `pmmov_normalised` | target / PMMoV × 1000 (PMMoV rows = 1000) |
| `category` | `Positive sample`, `Negative sample` (values 0), `Invalid sample` (failed QC) |
| `flow` | flow, litres per day |

`NA` appears in the newest week before normalisation and where measurements are missing.
Example: influenza A, week of 2026-11-16, median across 15 of 19 plants 0.59; Uppsala
1.81 (11-02) → 0 (11-09) → 1.39 (11-16) → NA (11-23).

Methods (README): 24 h flow-proportional composite samples (Uppsala: weekly composite of daily
samples since week 16 2021); Maxwell RSC Enviro TNA extraction; RT-qPCR (CDC N1 until week 31
2023, then CDC Flu SC2 multiplex; RSV per Hughes et al. 2022); PMMoV per Zhang et al. 2006.

Historic SLU data (Uppsala and others, 2020-38 to 2024-39): dashboard `historic-sarscov2-wastewater`,
columns `week, channel, SARS-CoV2/PMMoV x 1000, infA/PMMoV x 1000, infB/PMMoV x 1000`.

## 3. Dashboards

`https://www.pathogens.se/dashboards/` links to each dashboard page; each page has a schema.org
`Dataset` JSON-LD block with `name`, `description`, `dateModified` and `distribution[].contentUrl`.

| id | Content | Last changed | DOI |
|---|---|---|---|
| slu-wastewater | Current wastewater surveillance (above) | weekly | 10.17044/scilifelab.14256317 |
| historic-sarscov2-wastewater | SLU wastewater 2020–2024 | 2024-09 | 10.17044/scilifelab.14256317 |
| historic-influenza | SLU influenza in wastewater | 2024-09 | 10.17044/scilifelab.14256317 |
| historic-enteric-quantification-gu, historic-covid-quantification-gu | Gothenburg wastewater | 2024-03 | 10.17044/scilifelab.22510501 |
| covid-quantification-kth | Stockholm wastewater (KTH) | 2023-05 | 10.17044/scilifelab.14315483 |
| variants-region-uppsala | SARS-CoV-2 lineages, Region Uppsala (13,584 rows) | 2025-08 | – |
| vaccines | COVID-19 vaccination (FoHM), **chart export** | 2023-03 | – |
| serology-statistics | SARS-CoV-2 serology tests 2020–2021 | 2025-10 | – |
| symptom-study-sweden | COVID Symptom Study estimates | 2022-07 | – |
| crush-covid | CRUSH Covid, Region Uppsala | 2022-09 | – |
| post-covid | Post COVID-19 condition | 2024-02 | – |
| npc-statistics | National Pandemic Centre test statistics | 2020-12 | – |
| historic-covid-publications | Swedish COVID-19 publications | 2025-05 | 10.17044/scilifelab.14124014 |
| hepagenie-tln | Liver gene network (not a pathogen dataset) | 2026-11 | – |
| recovac, lineage-competition, multidisease-serology | no downloadable table | | |

Chart exports have columns `figure_id, trace_index, trace_name, trace_type, point_index, x, y,
location, z, hover_text, custom_data_json`: filter on `figure_id`, then read `x`/`y`.

## 4. Publications: Europe PMC

`https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=…&format=json&resultType=core&pageSize=10&sortBy=FIRST_PDATE_D desc`

The portal's query: `ABSTRACT:("term1" OR "term2") AND AFF:"Sweden"`. Add a date with
`AND FIRST_PDATE:[2026-01-01 TO 3000-01-01]`. Result fields: `title`, `authorList.author[].fullName`,
`journalInfo.journal.title`, `firstPublicationDate`, `doi`, `pmid`, `source` (`PPR` = preprint).
Example: `"mpox" OR "monkeypox"` → 80 papers; Campylobacter → 366.

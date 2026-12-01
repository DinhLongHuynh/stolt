---
name: pathogens
description: Find Swedish pathogen data behind the Swedish Pathogens Portal (pathogens.se, SciLifeLab) - public genomic data (ENA sequences, reads, samples, assemblies) of pathogens from Sweden, weekly SARS-CoV-2, influenza, RSV and norovirus levels in Swedish wastewater (SLU), the portal's dashboard datasets (COVID-19 vaccination, serology, variants, symptom study), and Swedish-affiliated publications. Use when asked what sequencing data exist for a pathogen in Sweden, how much virus is in wastewater in a Swedish city now, or for pathogen research data from Sweden. Not for official case counts.
---

# Swedish Pathogens Portal: genomic, wastewater and dashboard data

The Swedish Pathogens Portal (pathogens.se) is run by SciLifeLab Data Centre. It is a website,
**not an API**. Its data come from public services that you call directly:

| Data | Where it really lives | Updated |
|---|---|---|
| Genomic data of pathogens from Sweden | EBI Search over ENA, query `(country:"Sweden") AND tag:pathogen` | daily |
| Virus levels in wastewater (SLU-SEEC) | CSV linked from `pathogens.se/dashboards/slu-wastewater/` | weekly |
| Other dashboards (mostly COVID-19, historic) | CSV per dashboard, listed in each page's JSON-LD | rarely |
| Publications | Europe PMC, `ABSTRACT:(...) AND AFF:"Sweden"` | daily |

It answers: **what pathogen data exist from Sweden, and what does wastewater show now?**
It does **not** give case counts: for those, refer to Folkhälsomyndigheten.

## Calling the APIs

| Goal | GET |
|---|---|
| Name → NCBI taxon | `https://www.ebi.ac.uk/ena/taxonomy/rest/scientific-name/{name}`, then `.../any-name/{name}` |
| Count Swedish records | `https://www.ebi.ac.uk/ebisearch/ws/rest/{domain}?query={q}&size=0&format=JSON` |
| Break down a count | add `&facetfields={field}&facetcount=50` |
| Records | `&size=10&fields=acc,scientific_name,collection_date,host,center_name&sort=collection_date:descending` |
| Wastewater CSV | read `contentUrl` from the JSON-LD on `https://www.pathogens.se/dashboards/slu-wastewater/` |
| Dashboard list | `https://www.pathogens.se/dashboards/`, then each page's `<script type="application/ld+json">` |
| Publications | `https://www.ebi.ac.uk/europepmc/webservices/rest/search?query={q}&format=json&sortBy=FIRST_PDATE_D desc` |

Domains: `embl-pathogen` (sequences), `sra-analysis`, `sra-experiment` (raw reads), `sra-sample`,
`genome_assembly`. Example: Campylobacter samples from Sweden by species.

```bash
curl -s -G https://www.ebi.ac.uk/ebisearch/ws/rest/sra-sample \
  --data-urlencode 'query=(country:"Sweden") AND tag:pathogen AND scientific_name:"Campylobacter"' \
  --data-urlencode 'size=0' --data-urlencode 'format=JSON' \
  --data-urlencode 'facetfields=TAXON' --data-urlencode 'facetcount=10' | python3 -c '
import json, sys
d = json.load(sys.stdin); print("samples:", d["hitCount"])
for v in d["facets"][0]["facetValues"]: print(" ", v["label"], v["count"], "taxid", v["value"])'
```

Fields, facets, the wastewater CSV columns, dashboards and more recipes:
[references/api.md](references/api.md).

**Network:** you need `www.ebi.ac.uk` and `www.pathogens.se`. In a sandbox with an egress
allowlist (e.g. claude.ai) both must be allowed. If a call fails with a proxy or 403 error, tell
the user and don't guess numbers.

## Pitfalls (read before answering)

1. **Not case statistics.** ENA records are what researchers and labs chose to publish; wastewater
   is a proxy for infection levels. For reported cases, refer to Folkhälsomyndigheten.
2. **Match pathogens by name as a phrase**: `scientific_name:"Escherichia coli"` includes strains
   and serovars, and a genus includes its species (equals ENA `tax_tree()`; E. coli samples:
   5,054). `TAXON:562` matches that exact taxon only (4,871); `TAXON:590` (Salmonella genus)
   gives 0. `lineage_path:` does not filter.
3. **Resolve names first.** ENA taxonomy: `scientific-name`, then `any-name` (mpox → Monkeypox
   virus, HIV → HIV-1, hepatitis C → Orthohepacivirus hominis). Never `suggest-for-search` (MRSA →
   a fish genus). MRSA, ESBL and EHEC/STEC are phenotypes: you can only count the species, so say so.
4. **Don't add data types together.** One isolate can be a sample, a read set, an assembly and
   sequences. Report each type, or pick the one that answers the question (samples ≈ isolates).
5. **Publication lag.** Data are often made public years after collection (reads collected 2017,
   public 2026). Counts for recent collection years are far from complete: never call it a trend.
   7–15% of samples have no collection date (E. coli 7%, Campylobacter 15%): report how many.
6. **SARS-CoV-2 is special.** Its sequences are in the `embl-covid19` domain (1,114 from Sweden),
   not `embl-pathogen` (0), and Swedish genomes were mainly shared via GISAID, so ENA holds a small
   fraction. Mpox: almost nothing from Sweden in ENA (sequences 0, other types ≤3).
7. **Free-text facets are messy.** `host` ("mallard", "[Mallard]", "Anas platyrhynchos"),
   `region` (Malmo, Norrkoeping, "Stockholms Lan"; often missing: 36 of 1,875 Campylobacter
   samples have one), `center_name`
   ("PHAS" = "Public Health Agency of Sweden"; "Karolinska Institute"/"Institutet"). Merge
   spellings before ranking.
8. **Wastewater: compare a site with itself.** `pmmov_normalised` = virus/PMMoV × 1000, a proxy for
   prevalence over time; its size is not comparable between viruses. Use `copies_day_inhabitant`
   to compare sites. "Invalid sample" = failed QC, drop it; "Negative sample" = 0.
9. **Wastewater: latest week is incomplete.** The newest week often has `pmmov_normalised` = NA,
   and sites lag differently (Gävle a week behind). Data are preliminary and may be revised.
   The CSV file name changes weekly (`data_2026-11-30.csv`): always read the link from the page.
10. **Wastewater places**: 19 treatment plants, names without å/ä/ö (Goteborg, Malmo, Gavle);
    Stockholm has four (Bromma, Grodinge, Henriksdal, Kappala). The current file starts
    2023-09-11; Uppsala 2020–2024 is in the `historic-sarscov2-wastewater` dashboard (different
    columns, names with å/ä/ö).
11. **Most dashboards are historic** (vaccination 2023, symptom study 2022, NPC 2020): give the
    `dateModified` and don't present them as current. Some CSVs are chart exports
    (`figure_id, trace_name, x, y`), not tidy tables.
12. **Publications**: `AFF:"Sweden"` = at least one Swedish-affiliated author, not a study about
    Sweden; abstract matching misses other names, so pass synonyms (`"mpox" OR "monkeypox"`).

## Steps

- **"What genomic data exist for X in Sweden?":** resolve name → count all five domains with
  `scientific_name:"…"` → name the main species (`TAXON` facet) and submitters (`center_name`)
  → caveats (lag, not cases, don't sum types).
- **"Latest isolates":** `sra-sample` sorted `collection_date:descending` (or
  `first_public_date:descending`) with ENA links `https://www.ebi.ac.uk/ena/browser/view/{acc}`.
- **"How much flu/COVID/RSV/norovirus in wastewater?":** read the CSV → filter target (and city)
  → last 4–8 weeks of `pmmov_normalised` per site, drop invalid rows → describe the direction per
  site and the median across sites for one common week.
- **"Is there data on Y (vaccination, serology, variants…)?":** list dashboards → read the CSV →
  give `dateModified` and the DOI.

## Answer format

> **Influenza A in Swedish wastewater** (SLU-SEEC, week of 2026-11-16)
> - Median across 15 of 19 plants: 0.59 (influenza A / PMMoV × 1000)
> - Uppsala: 1.81 → 0 → 1.39 over the last three weeks; week of 11-23 not yet normalised
>
> One or two sentences on the direction, per site, without over-reading single weeks.
>
> *Source: SLU-SEEC wastewater surveillance via the Swedish Pathogens Portal,
> doi:10.17044/scilifelab.14256317 (CC BY 4.0), file data_2026-11-30.csv, retrieved 2026-12-01.
> Preliminary research data, not case counts.*

For genomic data, cite "ENA via EBI Search", the exact query and the retrieval date.

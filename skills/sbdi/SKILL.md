---
name: sbdi
description: Query species occurrence records for Sweden from SBDI, the Swedish Biodiversity Data Infrastructure (biodiversitydata.se, incl. Artportalen, bird ringing, forest inventory, museum collections). Use when asked where or when a species has been observed in Sweden, how many records exist per county, municipality, national park, nature reserve or year, which species are recorded in a place, whether a species is on the Swedish Red List, invasive or sensitive, or for the source and licence of Swedish biodiversity data. Accepts Swedish common names (lodjur, blåbär).
---

# SBDI: species occurrences in Sweden

SBDI (Swedish Biodiversity Data Infrastructure) runs the Atlas of Living Australia software.
It holds ~175 million occurrence records, 70% from **Artportalen** (citizen science), plus bird
ringing, the National Forest Inventory, eBird, Rovbase and museum collections. The API is public
JSON and needs no login. Docs: https://api.biodiversitydata.se.

It answers: **where, when and how often has this species been recorded in Sweden?**

## Calling the API

Use `curl -s` with `-G --data-urlencode` (values contain spaces, quotes and å/ä/ö).

| Goal | GET |
|---|---|
| Name → taxon (scientific, Swedish or English) | `https://namematching.biodiversitydata.se/api/search?q={name}` |
| Count / break down records | `https://records.biodiversitydata.se/ws/occurrences/search?q=lsid:{id}&fq=...&pageSize=0&facets={field}&flimit=-1` |
| Individual records | same, with `pageSize=10&sort=occurrence_date&dir=desc` |
| Species in an area | same, `q=*:*`, `facets=species&flimit=-1` (count the labels) |
| Red List / invasive / sensitive | `https://lists.biodiversitydata.se/ws/species/{id}` |
| Dataset citation, licence, DOI | `https://collections.biodiversitydata.se/ws/dataResource/{dr-uid}` |

Always add `fq=country:Sweden` and `qualityProfile=SBDI` (what the web portal uses; the API
default applies **no** quality filter). Example: lynx records per county.

```bash
ID=$(curl -s "https://namematching.biodiversitydata.se/api/search?q=lodjur" | python3 -c 'import json,sys; r=json.load(sys.stdin); print(r["taxonConceptID"]); print(r["scientificName"], r["matchType"], file=sys.stderr)')
curl -s -G https://records.biodiversitydata.se/ws/occurrences/search \
  --data-urlencode "q=lsid:$ID" --data-urlencode "fq=country:Sweden" \
  --data-urlencode "qualityProfile=SBDI" --data-urlencode "pageSize=0" \
  --data-urlencode "facets=cl10097" --data-urlencode "facets=dataResourceName" \
  --data-urlencode "flimit=10" --data-urlencode "fsort=count" | python3 -c '
import json, sys
d = json.load(sys.stdin); print("total", d["totalRecords"])
for f in d["facetResults"]:
    print(f["fieldName"]); [print("  ", r["label"], r["count"]) for r in f["fieldResult"]]'
```

Filter and facet fields, area layers, species lists and more recipes:
[references/api.md](references/api.md).

**Network:** you need `records.`, `namematching.`, `lists.`, `collections.` and `species.`
`biodiversitydata.se`. In a sandbox with an egress allowlist (e.g. claude.ai), these must be
allowed. If a call fails with a proxy or 403 error, tell the user and don't guess numbers.

## Pitfalls (read before answering)

1. **Resolve the name first and read `matchType`.** `higherMatch` means the name was *not*
   recognised and only the genus matched ("Lynx lynks" → genus Lynx). `vernacularMatch` means a
   common name matched; say which species you used ("ek" → Quercus robur only). Synonyms resolve to
   the accepted name (Parus caeruleus → Cyanistes caeruleus). Don't use `species.../ws/search` to
   pick a taxon: its ranking is poor ("Canis lupus" ranks a virus first).
2. **IDs are GBIF backbone keys**, not Dyntaxa IDs (Lynx lynx = 2435240, Dyntaxa 100057).
   `q=lsid:{id}` includes all lower taxa.
3. **Records are not individuals or abundance.** Counts follow observer effort: more birders, more
   records. Rank species by "most reported", never "most common". **Zero records is not absence.**
4. **Restricted-access species are heavily under-represented.** Lynx, wolf, bear, wolverine,
   golden eagle and ~200 more taxa (list `dr165`) have coordinates generalised (25–50 km), and
   Artportalen sightings of the large carnivores are not shared: 98% of lynx records come from
   Rovbase. Check `lists/.../species/{id}` and say so whenever the species is on it.
5. **Recent data lag.** Artportalen in SBDI runs ~3–4 months behind (newest record 2026-08-12 in
   Dec 2026). A drop in the latest year or months is the lag, not a decline. Check the newest date
   (recipe in references) before talking about trends.
6. **Use the spatial layers for areas**, not the text fields. `cl10097` (län), `cl10040`
   (kommun), `cl10063` (national park), `cl10071` (nature reserve) are set from coordinates. The text
   fields `stateProvince`, `county` and `municipality` disagree (great tit in Uppsala län:
   127,214 / 99,334 / 124,103 by the three fields) and mix in old provinces (Uppland, Lappland).
   Area filters drop records without coordinates (~5%).
7. **Values must match exactly**, including case and "län": `cl10097:"Uppsala län"`, not
   `Uppsala`. A wrong value returns 0, not an error. Get valid values with a facet on `q=*:*`.
   On Windows, curl may mangle å/ä/ö in arguments: percent-encode them (`l%C3%A4n`) if a
   filter unexpectedly returns 0.
8. **Facet names differ from record JSON keys**: filter on `species_group`, `basis_of_record`;
   the records show `speciesGroups`, `basisOfRecord`. An unknown field returns HTTP 400.
   Use `fsort=index` for `year`/`month` (otherwise sorted by count) and `flimit=-1` to get all.
9. **Without `fq=country:Sweden`** you include museum specimens from all over the world.
10. **Red List: membership only.** SBDI hosts the Swedish Red List 2020 (`dr204`) without the
    category. Say "on the Swedish Red List 2020" and refer to SLU Artdatabanken (artfakta.se) for
    the category and the current edition. Not on the list ≠ assessed as Least Concern for certain.
11. **Cite the data sources.** Name the top `dataResourceName` values behind a number; most data
    are CC0 but check `license` per source (`collections.../ws/dataResource/{uid}`).

## Steps

- **"How many / where?":** resolve name → count with `facets=cl10097` (or `cl10040`) → name the
  top sources → caveats (restricted list? lag?).
- **"Trend over time?":** `facets=year&fsort=index` with a year range; check the newest record date;
  say counts reflect effort.
- **"What lives in X?":** find the area value (facet the layer on `q=*:*`) → `q=*:*` +
  `fq=cl…:"X"` (+ `fq=species_group:"Birds"`) → `facets=species&flimit=-1`, count the labels.
  Red-listed only: add `fq=species_list_uid:dr204`.
- **"Is it red-listed / invasive?":** resolve name → `lists.../ws/species/{id}`; look for `dr204`,
  `dr174` (invasive), `dr203` (alien risk 2018), `dr165` (restricted, with `generalisation`).
- **"Latest sightings":** `pageSize=5&sort=occurrence_date&dir=desc`; give date, county, source and
  the record link `https://records.biodiversitydata.se/occurrences/{uuid}`.

## Answer format

> **Eurasian lynx (*Lynx lynx*)**: 4,156 records in SBDI (Sweden, SBDI quality profile).
> - Most records: Jämtlands län 1,216 · Norrbottens län 882 · Västerbottens län 434
> - Sources: Rovbase public data 4,097 (99%), museum collections
>
> Lynx is a restricted-access species (positions generalised 25 km) and Artportalen sightings are
> not shared, so these counts are far below real sightings and do not measure population size.
>
> *Source: SBDI (biodiversitydata.se), retrieved 2026-12-01. Filters: lsid:2435240,
> country:Sweden, qualityProfile=SBDI. [Open in SBDI](portal link with the same query).*

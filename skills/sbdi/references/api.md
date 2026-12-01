# SBDI API reference

All services are public JSON, no login. OpenAPI specs: https://api.biodiversitydata.se
(`specs/records`, `specs/species`, `specs/namematching`, `specs/lists`, `specs/collections`, …).
Below, `R=https://records.biodiversitydata.se/ws`.

## Services used

| Service | Base URL | Use |
|---|---|---|
| Name matching | `https://namematching.biodiversitydata.se/api` | `/search?q=`, `/getByTaxonID?taxonID=` |
| Occurrences (biocache) | `https://records.biodiversitydata.se/ws` | `/occurrences/search`, `/occurrences/{uuid}` |
| Species lists | `https://lists.biodiversitydata.se/ws` | `/species/{taxonId}`, `/speciesList?max=50`, `/speciesListItems/{dr}` |
| Collectory | `https://collections.biodiversitydata.se/ws` | `/dataResource/{uid}` (citation, licence, DOI) |
| Species (BIE) | `https://species.biodiversitydata.se/ws` | `/species/{id}` profile; `/search?q=` (poor ranking) |
| Web portal | `https://records.biodiversitydata.se/occurrences/search?...` | same parameters; link it for the user |

Others exist (spatial, images, biologging, data quality) but are not needed for typical questions.

## Name matching response

```
success, scientificName, scientificNameAuthorship, taxonConceptID (GBIF key), rank,
matchType (exactMatch | canonicalMatch | vernacularMatch | higherMatch | taxonIdMatch | …),
synonymType (present if the query was a synonym), vernacularName, kingdom…genus,
speciesGroup, issues (["noIssue"] or e.g. homonym)
```
`success:false` → no match. Tested: `lodjur` → Lynx lynx (vernacularMatch), `varg` → Canis lupus,
`blåbär` → Vaccinium myrtillus, `gran` → Picea abies, `Parus caeruleus` → Cyanistes caeruleus
(synonym), `Lynx lynks` → genus Lynx (higherMatch).

## Occurrence search parameters

| Param | Meaning |
|---|---|
| `q` | `lsid:{id}` (taxon incl. children) or `*:*` |
| `fq` | Filter, repeatable: `field:value`, `field:"value with spaces"`, `field:[a TO b]`, `-field:*` (missing) |
| `qualityProfile` | `SBDI` (portal default), `CSDM` (species distribution modelling, strict), `re-usable` (licence) |
| `disableAllQualityFilters=true` | no quality filter (= API default when neither is given) |
| `lat`, `lon`, `radius` | circle, radius in **km** |
| `pageSize`, `startIndex` | paging of records; `pageSize=0` for counts only |
| `sort`, `dir` | e.g. `occurrence_date`, `desc` |
| `facets` | repeatable (`facets=a&facets=b`) or comma-separated |
| `flimit`, `foffset`, `fsort` | facet size (`-1` = all), offset, `count` or `index` |

Quality profile `SBDI` excludes: spatially suspect, name-matching problems, coordinate issues
(zero, transposed, centroid), duplicates across datasets, uncertainty > 10 km, unresolved user
flags, fossils and eDNA, absence records, pre-1700, iNaturalist "needs ID", cultivated/captive.
Effect on great tit: 2,086,430 → 2,014,652 (−3.4%). `CSDM`: 1,285,010.

## Filter and facet fields (index names)

| Field | Example |
|---|---|
| `country` | `country:Sweden` |
| `year`, `month` | `year:[2015 TO 2024]`; `month` facet labels are month names |
| `occurrence_date` | `occurrence_date:[2024-01-01T00:00:00Z TO 2024-12-31T23:59:59Z]` |
| `species`, `taxon_name`, `scientificName`, `speciesID` | `species` rolls up to species rank; `taxon_name` mixes ranks |
| `species_group` | Animals, Birds, Mammals, Plants, Insects, Fungi, … |
| `basis_of_record` | HUMAN_OBSERVATION, PRESERVED_SPECIMEN, MATERIAL_SAMPLE, MACHINE_OBSERVATION, … |
| `dataResourceUid`, `dataResourceName` | `dataResourceUid:dr5` (Artportalen) |
| `species_list_uid` | `species_list_uid:dr204` (records of species on the Red List 2020) |
| `occurrence_status` | PRESENT / ABSENT |
| `assertions`, `taxonomic_issue` | data quality flags |

Records come back with different (JSON) names: `speciesGroups`, `basisOfRecord`, `eventDate`
(epoch ms), `decimalLatitude`, `coordinateUncertaintyInMeters`, `stateProvince`, `license`.

## Spatial area layers

| Layer | Content | Values look like |
|---|---|---|
| `cl10097` | Län (21) | `Uppsala län`, `Västra Götalands län` |
| `cl10040` | Kommuner (290) | `Uppsala`, `Mörbylånga`, `Göteborg` |
| `cl10063` | National parks | `Abisko`, `Store Mosse`, `Kosterhavets nationalpark` |
| `cl10071` | Nature reserves | `Ottenby`, `Hjälstaviken`, `Hornborgasjön` |
| `cl10054` | Biogeographic regions | long Swedish descriptions |
| `cl10038` | Sweden boundary | `Sweden` |

Other layers: Ramsar sites `cl10067`, Natura-type protected areas `cl10055`, key biotopes
`cl10107`, 5/25/50 km grids `cl10104`/`cl10101`/`cl10102`. Full list:
`https://spatial.biodiversitydata.se/ws/fields?q=` (type `c` = contextual).

List valid values of a layer:
```bash
curl -s "$R/occurrences/search?q=*:*&pageSize=0&facets=cl10063&flimit=-1&fsort=index" | python3 -c '
import json, sys
print([r["label"] for r in json.load(sys.stdin)["facetResults"][0]["fieldResult"]])'
```

Do not use `$R/occurrences/facets?...&flimit=0` for a distinct count: it returns `count: 1` for
many fields. Fetch the facet with `flimit=-1` and count the labels.

## Recipes

### Species in a national park (birds, red-listed only)

```bash
curl -s -G "$R/occurrences/search" --data-urlencode 'q=*:*' \
  --data-urlencode 'fq=cl10063:"Abisko"' --data-urlencode 'fq=species_group:"Birds"' \
  --data-urlencode 'fq=species_list_uid:dr204' --data-urlencode 'fq=country:Sweden' \
  --data-urlencode 'qualityProfile=SBDI' --data-urlencode 'pageSize=0' \
  --data-urlencode 'facets=species' --data-urlencode 'flimit=-1' --data-urlencode 'fsort=count' |
python3 -c '
import json, sys
rows = [r for r in json.load(sys.stdin)["facetResults"][0]["fieldResult"] if r["label"] != "Not supplied"]
print(len(rows), "species"); [print(r["label"], r["count"]) for r in rows[:15]]'
```
Abisko, Dec 2026: 33,561 bird records, 190 species; 65 on the Red List 2020 (most recorded:
Ficedula hypoleuca, Turdus iliacus, Larus canus).

### Records per year (with the lag check)

```bash
curl -s -G "$R/occurrences/search" --data-urlencode 'q=lsid:9705453' \
  --data-urlencode 'fq=cl10097:"Uppsala län"' --data-urlencode 'fq=year:[2019 TO 2026]' \
  --data-urlencode 'fq=country:Sweden' --data-urlencode 'qualityProfile=SBDI' \
  --data-urlencode 'pageSize=0' --data-urlencode 'facets=year' --data-urlencode 'flimit=-1' \
  --data-urlencode 'fsort=index'
# Newest Artportalen record:
curl -s -G "$R/occurrences/search" --data-urlencode 'q=*:*' --data-urlencode 'fq=dataResourceUid:dr5' \
  --data-urlencode 'fq=occurrence_date:[* TO NOW]' --data-urlencode 'pageSize=1' \
  --data-urlencode 'sort=occurrence_date' --data-urlencode 'dir=desc' |
python3 -c 'import json,sys,datetime as d; o=json.load(sys.stdin)["occurrences"][0]; print(d.datetime.utcfromtimestamp(o["eventDate"]/1000).date())'
```
Great tit, Uppsala län: 2019–2025 ≈ 6,700–8,300 records/year, 2026 = 4,085 because Artportalen
data end on 2026-08-12, not because of a decline.

### Latest records with links

```bash
curl -s -G "$R/occurrences/search" --data-urlencode 'q=lsid:2480506' \
  --data-urlencode 'fq=country:Sweden' --data-urlencode 'qualityProfile=SBDI' \
  --data-urlencode 'pageSize=5' --data-urlencode 'sort=occurrence_date' --data-urlencode 'dir=desc' |
python3 -c '
import json, sys, datetime as d
for o in json.load(sys.stdin)["occurrences"]:
    print(d.datetime.utcfromtimestamp(o["eventDate"]/1000).date(), o.get("stateProvince"),
          o.get("coordinateUncertaintyInMeters"), o["dataResourceName"],
          "https://records.biodiversitydata.se/occurrences/" + o["uuid"])'
```

## Species lists

`GET https://lists.biodiversitydata.se/ws/species/{taxonId}` returns every list a taxon is on,
each with `dataResourceUid`, `list.listName` and `kvpValues` (key/value pairs).

| uid | List | Useful values |
|---|---|---|
| `dr204` | The Swedish Red List 2020 (SLU Artdatabanken) | membership only; `taxonomicStatus` of the matched row |
| `dr174` | Invasive species in Sweden | membership |
| `dr203` | Risk assessment of alien taxa in Sweden 2018 | membership |
| `dr165` | List of Restricted Access Species in Sweden | `generalisation` (e.g. 25km, 50km), `vernacular name` (Swedish) |

Rows can match through synonyms: wolf matches `dr204` through a pro-parte synonym row. Check
`taxonomicStatus` and say so if it isn't `accepted`. All lists: `/ws/speciesList?max=50`.

Large carnivores, Dec 2026 (all sources, by `dataResourceName`):

| Species | Records | Rovbase share |
|---|---|---|
| Lynx lynx | 4,197 | 98% |
| Ursus arctos | 8,811 | 98% |
| Gulo gulo | 2,198 | 97% |
| Canis lupus | 1,918 | 55% (rest mostly museum specimens) |

Golden eagle is also restricted (25 km) but Artportalen does share 110,337 records.

## Data sources and citation

`GET https://collections.biodiversitydata.se/ws/dataResource/{uid}` → `name`, `citation`,
`licenseType`, `licenseVersion`, `doi`, `rights`, `dataCurrency`, `lastUpdated`, `websiteUrl`.
Find the uid from a record (`dataResourceUid`) or facet `dataResourceUid`.

| uid | Source | Records |
|---|---|---|
| `dr5` | Artportalen (SLU Artdatabanken), CC0, doi.org/10.15468/kllkyl | 122 M |
| — | Bird Ringing Centre in Sweden (NRM) | 9.8 M |
| — | Swedish National Forest Inventory (two datasets) | 15 M |
| — | eBird (EOD) | 3.6 M |
| — | Rovbase – offentlig data | large carnivores |

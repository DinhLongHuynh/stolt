# FunCoup 6 API reference

Use this only when `scripts/funcoup.py` can't do the task. Verified against FunCoup 6.0
(live calls and the site source, bitbucket.org/sonnhammergroup/funcoup-6).

## Contents
- Conventions and speed
- API endpoints
- Network parameters
- Network response
- Link details response
- Enrichment response
- Errors

## Conventions and speed

- Base URL `https://funcoup.org` (alias `funcoup6.scilifelab.se`, same server). No key and
  no documented rate limit.
- Parameters are positional, joined with `&`. API endpoints end in `/`. Gene lists are
  comma-separated. An empty value is the literal `''`, URL-encoded as `%27%27`.
- Calls take 15-100 s; MaxLink and TOPAS can take several minutes. The server sometimes
  accepts connections but sends nothing for minutes. Use a 300 s timeout, one call at a
  time, and never loop over genes.

## API endpoints

| API endpoint | Returns |
|---|---|
| `/api/json/species/` | `{taxid: {name, common_name, origin}}`; 641 species, `origin` `Evidence` (23) or `Orthology` (618) |
| `/api/tsv/species/` | The same as TSV |
| `/api/json/gene/<genes>&<taxid>/` | `successfulMappings` [{input, output (UniProt), type, description}], `ambiguousMappings` (list of lists), `unsuccessfulMappings` [inputs] |
| `/api/tsv/geneQuery/<taxid>&<genes>/` | `#Keywords internalGeneID geneID identifierType` (taxid comes first here) |
| `/api/tsv/uniprot/` | Every UniProt ID with taxid and genome-wide degree (large) |
| `/api/json/network/<11 parameters>/` | Subnetwork; see below |
| `/api/json/linkdetails/<idA>&<idB>&<link class>/` | Data behind one link. `idA`, `idB` are **internal integer IDs** (network node keys or `internalGeneID`), not gene names |
| `/enrichment/<internal ids>&<taxid>` | Undocumented website endpoint (no `/api/`, no trailing `/`): KEGG enrichment of a gene set; evidence species only |

`gene` matches symbols, synonyms (HER2 -> ERBB2 P04626, type `Alt_Gene_Name`), UniProt,
Ensembl gene/protein/transcript, NCBI gene and RefSeq IDs. Orthology species accept UniProt
IDs only.

## Network parameters

In order:

| # | Parameter | Values | Website default |
|---|---|---|---|
| 1 | genes | comma-separated; UniProt IDs avoid ambiguity | |
| 2 | taxid | NCBI taxid | |
| 3 | confidenceThreshold | PPV, 0.5-1 | 0.95 |
| 4 | directionThreshold | GRG LLR needed to draw a direction, 0-2 | 1 |
| 5 | depth | expansion steps 0-3. **MaxLink: hypergeometric p cutoff (0.05). TOPAS: max connectors between two query genes (2)** | 1 |
| 6 | nodesPerStep | genes added per step (group, local), max candidates (MaxLink), 1-50 | 15 |
| 7 | expansionAlgorithm | `group`, `local`, `maxlink`, `topas` | group |
| 8 | prioritizeNeighbors | `on`/`off`, group only | on |
| 9 | comparativeTaxid | `''` or `10090,10116` | `''` |
| 10 | individualEvidenceOnly | `on`/`off`; comparative only: species-specific evidence | on |
| 11 | orthologsOnly | `on`/`off`; comparative only: `on` aligns orthologs of the query network, `off` expands each species | on |

Example: `/api/json/network/JUN&9606&0.95&1&1&10&group&on&%27%27&off&off/` gives 11 genes
and 30 links.

Expansion adds genes with a link above the cutoff to the current gene set, then adds every
link above the cutoff among all retrieved genes. Depth 0 returns only links among the
query genes and needs 2+ genes. Every protein matching a name is queried, so resolve names
with `gene` first. The JSON API has no restriction by evidence type, source species, link
class, tissue or pathway; those exist only on the website (`/network/`, 21 parameters,
HTML output).

## Network response

```
{"nodes": {"<internal id>": node, ...}, "links": {"<idA>|<idB>": link, ...}}
```

Node fields: `queryNode` (string `"True"`/`"False"`), `mappings` {UniProtID, Gene_Symbol,
Ensembl, Gene_ID, KEGG, RefSeq_NT, ...}, `uniprotID` (despite the name, the query label),
`description`, `species` {taxId, speciesName}, `degree` (within the subnetwork), `tissues`
(HPA/Bgee tissues with expression), `pathwayIds` (KEGG numbers), `maxlinkScore`,
`maxlinkFdr`, `maxlinkFwer`, `maxlinkp` (`-` unless MaxLink).

Link fields: `direction` (int), `value` (`"orthoLink"` for ortholog pairs in comparative
searches, otherwise empty), `scoresPerGoldStandard` for the strongest link class only:
`type` (link class), `ppv`, `fbs`, `known` (`This`/`Other`/`None`), `isPPVgoldstandard`,
`direction`, `evidenceLlrs` [{type, llr}] for the 10 evidence types, `evidenceSpecies`
[{type, llr}] for the source species (codes such as HSA, MMU, DME).

Direction codes for key `A|B`: `0` undirected, `3` A -> B, `2` B -> A, `5` both ways.

## Link details response

`{idA, uniprotIdA, idB, uniprotIdB, goldstandard, species, evidenceDetails, dataForChart}`.
`evidenceDetails` is sorted by LLR, each `{type, llr, species, info}`. `info` is HTML, for
example PIN "1 publication with pmid: 18202148", SCL the shared GO terms, PHP "Co-conserved
in 97 out of 146 species", MIR/TFB the shared regulators, GRG the ENCODE experiment. About
100 s per call.

## Enrichment response

```
{"enrichmentsPerSpecies": [{taxID, speciesName, speciesNameShort, pathways: [...]}]}
```

Each pathway: `pathway_id` (KEGG number; prefix with `speciesNameShort`, e.g. `hsa04934`),
`pathway_name`, `anubix` {pval, fdr, fwer, observed_crosstalk, expected_crosstalk}, `ease`
{pval, fdr, fwer, overlap}, `binox` (always "Undefined": switched off), `min_fwer`. A
method with no significant result is the string "Undefined". Only pathways with
FWER < 0.05 in at least one method are returned, sorted by `min_fwer`. ANUBIX uses links
above the server's fixed cutoff (PPV 0.95 per the FunCoup 6 paper). Several species can be
passed separated by `|`, with gene lists in the same order.

## Errors

Every failure is a bare HTTP 500: an unknown gene, a wrong taxid or a malformed parameter.
The only informative message is "No links could be found for your query. Try lowering the
confidence cutoff.", which the script turns into exit code 3.

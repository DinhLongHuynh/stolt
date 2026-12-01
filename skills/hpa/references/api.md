# Human Protein Atlas API reference

## Contents

- Routes: JSON, search_download, XML, subcellular page, bulk files
- Search terms: gene lookup
- Filter queries: reverse lookup, field names, category spellings
- Category definitions: enriched, enhanced, specificity score, tau, reliability, prognostic
- Response fields: names, nulls, tau field names, multi-value columns
- Plain curl: fallback when `scripts/hpa.py` can't run

Public, no login, GRCh38. Gene counts below were checked against release 26.0 and shift
between releases. In the curl examples, `B=https://www.proteinatlas.org/api/search_download.php`.

## Routes

| Route | Returns |
|---|---|
| `https://www.proteinatlas.org/{ENSG}.json` | One object with 136 fields (see Response fields). About 10 KB |
| `$B?search=…&format=json&columns=…&compress=no` | A list of objects, one per matching gene, with only the requested columns |
| `$B?…&format=tsv` | The same as TSV |
| `https://www.proteinatlas.org/{ENSG}.xml` | Per-antibody data: IHC in normal tissue (`<antibody><tissueExpression assayType="tissue">`), IHC in tumors (`assayType="cancer"`, patient counts per level; `hpa.py cancer-ihc` parses it), IF per cell line. 1–2 MB per gene. It does **not** hold per-location IF reliability or the cell-cycle peak phase |
| `https://www.proteinatlas.org/{ENSG}-{SYMBOL}/subcellular` | Web page: IF reliability per location, siRNA validation, cell-cycle peak phase. The only source for these |
| `https://www.proteinatlas.org/download/tsv/{file}.tsv.zip` | Bulk files for whole-proteome work (`normal_tissue.tsv.zip`, `rna_tissue_consensus.tsv.zip`, …); list at https://www.proteinatlas.org/about/download |
| `https://www.proteinatlas.org/about/releases` | Current release number (`hpa.py release`) |

`search_download` needs all four parameters: `search`, `format` (`json` or `tsv`),
`columns` (comma-separated codes) and `compress` (`no`). A missing one gives HTTP 400 with
an HTML page. The `x-total-results` header holds the hit count. Large result sets work
(15,916 genes for one protein class), but keep the column list short for long gene lists.

## Search terms

| Search | Matches |
|---|---|
| `ALB` (free text) | Anything containing the string: 106 genes. Don't use for lookups |
| `gene_name:ALB` | Symbol **or synonym**: ALB and FBF1. Keep the exact `Gene` match |
| `ENSG00000163631` or `external_id:ENSG00000163631` | Exactly that gene |
| `P04637` (UniProt) | Exactly that gene |

## Filter queries (reverse lookup)

Form: `field:value` or `field:value;category`. Combine with ` AND ` and ` NOT `; separate
several categories with commas. Values are case-insensitive. Run with
`hpa.py query "<filter>" --columns g,eg,…`.

| Query | Genes (v26.0) |
|---|---|
| `tissue_category_rna:Liver;Tissue enriched` | 267 |
| `tissue_category_rna:Liver;Tissue enriched,Group enriched` | 443 |
| `tissue_category_rna:Liver;Tissue enriched AND sa_location:Secreted to blood` | 127 |
| `tissue_category_rna:Liver;Tissue enriched NOT sa_location:Secreted to blood` | 140 |
| `cell_type_category_rna:Hepatocytes;Cell type enriched` | 131 |
| `immune_cell_category_rna:Neutrophil;Immune cell enriched` | 235 |
| `subcell_location:Nucleoli` | 1,131 |
| `subcell_location:Nucleoli;Enhanced` (gene-level IF reliability) | 78 |
| `normal_expression:Liver;High` (IHC level) | 1,221 |
| `protein_class:Transcription factors` | 1,485 |
| `prognostic:Liver Hepatocellular Carcinoma;Unfavorable - validated prognostic` | 939 |
| `chromosome:17` | 1,160 |

Field notes:

- `tissue_category_rna` takes **tissue groups**, not the 51 single tissues: Adipose
  tissue, Adrenal gland, Blood vessel, Bone marrow, Brain, Breast, Cervix, Choroid plexus,
  Endometrium, Epididymis, Esophagus, Fallopian tube, Gallbladder, Heart muscle,
  Intestine, Kidney, Liver, Lung, Lymphoid tissue, Ovary, Pancreas, Parathyroid gland,
  Pituitary gland, Placenta, Prostate, Retina, Salivary gland, Seminal vesicle, Skeletal
  muscle, Skin, Smooth muscle, Stomach, Testis, Thyroid gland, Tongue, Urinary bladder,
  Vagina.
- Categories: `Tissue enriched`, `Group enriched`, `Tissue enhanced`, `Low tissue
  specificity`, `Not detected`, `Detected in all|many|some|single`, `Is highest
  expressed`. Other datasets swap the first word: `Cell type enriched`, `Immune cell
  enriched`, `Region enriched` (brain), `Cancer enriched`, `Lineage enriched`.
- `prognostic:` needs the full TCGA cancer name **and** one of `Favorable - potential
  prognostic`, `Favorable - validated prognostic`, `Unfavorable - potential prognostic`,
  `Unfavorable - validated prognostic`. Shorter forms return 0 hits, not an error. In
  responses, `{"prognostic type": "unfavorable", "prognostic": "validated prognostic"}`
  corresponds to `Unfavorable - validated prognostic`.
- `sa_location`: Secreted to blood (785 genes), Secreted to digestive system, Secreted in
  brain, Secreted in other tissues, Intracellular and membrane (625), …. Genes not
  predicted to be secreted have no value (null `Secretome location`); that is most genes,
  and only ` NOT sa_location:…` reaches them. "Secreted to blood" leaves out proteins that
  reach plasma by leakage, such as troponins TNNI3 and TNNT2.
- Other fields: `cancer_category_rna`, `brain_category_rna`, `celline_category_rna`,
  `tissue_category_ms`, `ih_tissue_reliability`, `if_reliability`, `protein_class`,
  `uniprot_keyword`, `has_interactions`. The full list is in the search form at
  https://www.proteinatlas.org/about/help/search.
- A zero-hit query returns `[]` with `x-total-results: 0`. Before reporting "no genes",
  check the field name and category spelling against these lists.

## Category definitions (from HPA)

- **Enriched**: at least 4× higher mRNA in one tissue than in any other.
- **Group enriched**: at least 4× higher in a group of 2–5 tissues (2–15 cell types) than
  in any other.
- **Enhanced**: at least 4× higher in one or more tissues than the mean of all tissues.
- **Low tissue specificity**: none of the above.
- The same rules apply to other units: `Cell type …` (single cell), `Immune cell …` (blood
  cell types), `Lineage enriched` (blood lineages: B cells, T cells, NK cells, monocytes,
  granulocytes, dendritic cells), `Region enriched` (brain regions), `Cancer enriched`
  (TCGA cancers).
- **Specificity score** (`rnatss`, `rnascss`, …): roughly the fold change of the enriched
  tissue (or the group's mean) over the highest other tissue (INS 135 ≈ 12,197 / 90 nTPM).
  Higher = more specific. Null for Enhanced and Low tissue specificity.
- **Distribution** (`Detected in all/many/some/single`): how many tissues reach 1 nTPM (or
  cell types reach 1 nCPM). Independent of specificity: INS is "Tissue enriched" and
  "Detected in many".
- **Tau**: 0 = the same level everywhere, 1 = only in one tissue.
- **RNA tissue cell type enrichment** (`rtcte`): cell types inferred from bulk tissue RNA
  by deconvolution. A different method from single cell; the two can disagree.
- **Reliability** (IHC `relih`, IF `relce`): **Enhanced** (validated by an independent
  antibody, genetic or orthogonal method), **Supported** (consistent with RNA and
  literature), **Approved** (consistent with some data), **Uncertain** (contradicts RNA or
  literature).
- **IF reliability is gene-level.** Each location has its own score on the `/subcellular`
  page (TP53: gene Enhanced; nucleoplasm Enhanced, cytosol Supported, vesicles Approved).
  `subcell_location:X;Enhanced` filters on the gene-level score.
- **IHC level** (`t_APE_*`, `ct_APE_*`): `high`, `medium`, `low`, `not detected`. Null =
  not annotated.
- **Prognostic**: Kaplan–Meier log-rank test on RNA, HPA cut-off p < 0.001, patients split
  at an expression cut-off chosen per gene. `potential prognostic` = significant in that
  cohort only; `validated prognostic` = significant in both the TCGA and the validation
  cohort. A validation entry can be "potential" while TCGA is unprognostic (CA9, lung
  adenocarcinoma). TP53 in liver cancer (p = 0.011) is `unprognostic`; AACS (p = 7.6e-5,
  validation 4.1e-4) is unfavorable, validated.

## Response fields

Field names are the same in the gene JSON and in `search_download` output.

```
Gene, Gene synonym[], Ensembl, Uniprot[], Gene description, Chromosome, Position (GRCh38 "start-end")
Protein class[], Disease involvement[], Evidence (protein existence level)
RNA tissue specificity / distribution / specificity score
RNA tissue specific nTPM        {tissue or tissue group: nTPM}, only for elevated tissues, else null
                                (GFAP {"brain": 15929} = its spinal cord value; key "stomach 1" = one sample)
The same four fields (specificity, distribution, specificity score, specific value) exist for:
  RNA single cell type (nCPM), RNA single cell type group, RNA blood cell (nTPM),
  RNA blood lineage, RNA brain regional, RNA brain domain, RNA single nuclei brain (nCPM),
  RNA single nuclei brain neurons, RNA cancer (pTPM), RNA cell line
RNA tissue cell type enrichment[]   bulk deconvolution, not single cell
Protein tissue specificity / distribution / specificity score / specific Intensity   MS, not IHC
Protein cell type specificity / … / specific Intensity                              MS, not IHC
Reliability (IH), Reliability (IF) (gene-level), Antibody[]
Subcellular main location[], Subcellular additional location[], CCD Protein, CCD Transcript (Yes/No/NA)
Secretome location, Secretome function   null = not predicted secreted
Blood concentration - Conc. blood IM [pg/L]   immunoassay, from literature; not a reference range
Blood concentration - Conc. blood MS [pg/L]   MS; also detects leaked or shed proteins
Cancer prognostics - <Cancer> (TCGA|validation)   {prognostic type, prognostic, is_prognostic, p_val}; null = no data
Tissue / Single cell / Blood / Brain / Cell line expression cluster
Interactions                                       count of interaction partners
```

Tau columns come back as `TAU score - Tissue`, `TAU score - Single Cell Type`,
`TAU score - Blood`, `TAU score - Brain`, `TAU score - Single nuclei brain`,
`TAU score - Tissue protein MS`, `TAU score - Cell type protein`.

Numbers usually come back as strings (`"198523.8"`), some as numbers. Columns that hold
several values (`t_APE_*` per tissue, `ct_APE_<tissue>` for all cell types in that tissue,
`cell_RNA_<cancer type>` for all cell lines of that type) expand into one key per item:
`ct_APE_liver` gives `Tissue Cell type Annotation (IH) - liver - hepatocytes`,
`… - cholangiocytes`, …. Tissues sampled twice come back numbered (`skin 1 - …`,
`skin 2 - …`), some split by compartment (`cerebellum - granular cells -
cytoplasm/membrane`), and many cell-type keys are null (not annotated).

## Plain curl

Use this only when `scripts/hpa.py` can't run. `--data-urlencode` matters: filters and
codes contain spaces, `;`, `(`, `)` and `/`.

```bash
B=https://www.proteinatlas.org/api/search_download.php
curl -s -G $B --data-urlencode "search=gene_name:ALB" \
  --data "format=json&columns=g,gs,eg,up,gd&compress=no"
# count only: add -D - -o /dev/null and grep -i x-total-results
```

Save any parsing code to a file and run it, rather than nesting Python with f-strings
inside a single-quoted shell argument.

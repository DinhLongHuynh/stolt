---
name: hpa
description: Looks up where human genes and proteins are expressed in the Human Protein Atlas (HPA, proteinatlas.org) - RNA levels across tissues, single cell types, blood immune cells and brain regions; IHC antibody staining in normal and tumor tissue; subcellular location; secretion and plasma concentration; and cancer survival associations. Use when the user asks which tissues or cell types express a gene, whether a protein is tissue-specific or enriched, where in the cell it localizes, whether it is secreted or measurable in blood, whether a gene is prognostic in a cancer, or for a list of genes enriched in a tissue or cell type, or mentions HPA, Human Protein Atlas, nTPM or IHC.
---

# Human Protein Atlas lookups

Data from proteinatlas.org: GRCh38, licence CC BY-SA 4.0. The example numbers in this skill
were checked against release 26.0. Later releases shift them, so quote the live values and
the release that `summary` prints.

Terms used throughout: **IHC** = antibody staining in tissue sections, **IF** =
immunofluorescence in cell lines (subcellular location), **MS** = mass spectrometry,
**cohort** = the TCGA or validation patient set behind a prognostic call.

## Run the helper script

Run `scripts/hpa.py` for every lookup; don't write curl or Python one-liners. It uses only
the Python 3 standard library and needs network access to `www.proteinatlas.org`, so it
can't run in a sandbox without network.

```bash
H=~/.claude/skills/hpa/scripts/hpa.py   # Claude Code path; elsewhere, this skill's scripts/hpa.py
python3 -I $H resolve HER2
```

| Command | Prints |
|---|---|
| `resolve SYMBOL\|UniProt\|ENSG` | `EXACT` / `SYNONYM` / other hits, with Ensembl ID |
| `summary ENSG` | Key fields grouped by source (RNA, IHC, MS, IF, blood), prognostic cancers, citation with release |
| `panel ENSG GROUP [--top N]` | Sorted values, tau and HPA category for one dataset. GROUP: `tissue` `sc` `blood` `brain` `brain_sn` `ms` `celltype_ms` |
| `ihc ENSG [tissue ...]` | IHC level per tissue, IHC reliability; cell types for the named tissues |
| `prognostic ENSG [cancer text]` | TCGA and validation cohorts side by side |
| `cancer-ihc ENSG` | IHC in tumors, per antibody, patient counts per level |
| `query "FILTER" [--columns c1,c2] [--limit N]` | Reverse lookup: total count and rows |

Exit code 2 with `ERROR` means the HPA call failed after retries: tell the user and don't
answer from memory. Exit code 1 means a usage error, and the message says what to fix.

For anything the script doesn't cover, read [references/api.md](references/api.md)
(routes, filter syntax, category definitions, response fields) and
[references/columns.md](references/columns.md) (column codes).

## Workflow

Copy this checklist and tick it off:

```
HPA lookup:
- [ ] 1. resolve -> exactly one EXACT gene (or ask the user)
- [ ] 2. fetch the data the question needs (table below)
- [ ] 3. check every claim against "Before answering"
- [ ] 4. write the answer in the matching format, citing release and gene page
```

| Question | Commands after `resolve` |
|---|---|
| Where is gene X expressed? | `summary`, `panel tissue`, `panel sc`, `ihc` (name tissues to see cell types) |
| Which cell types? | `panel sc`; brain: `panel brain_sn`; blood: `panel blood` |
| Which brain region? | `panel brain`, then `panel brain_sn` for cell types |
| Where in the cell? | `summary` (IF block); per-location reliability and cell-cycle phase are only on `https://www.proteinatlas.org/{ENSG}-{SYMBOL}/subcellular` |
| Secreted, or in plasma? | `summary` (blood block), `ihc` for the producing tissue |
| Prognostic in cancer Y? | `prognostic ENSG Y` |
| Expressed in tumor type Y? | `summary` (RNA cancer block), `cancer-ihc` |
| Which genes are enriched in Z? | `query "<filter>"`, filters in [references/api.md](references/api.md) |

### Before answering

Check each claim in the draft. If one fails, go back to step 2.

- The gene came from an `EXACT` row, or the user chose among `SYNONYM` rows.
- Each claim names its source: RNA, IHC, MS or plasma.
- Each number has its unit, and each category is HPA's own term.
- IHC claims carry the IHC reliability; IF locations carry a reliability at the right level
  (pitfall 6).
- Prognosis gives both cohorts.
- Your own inferences are marked as yours.

## Pitfalls

1. **Synonyms.** `gene_name:` matches synonyms too: `ALB` also finds FBF1, and `HER2` finds
   ERBB2 only as a synonym. If there is no `EXACT` row and several `SYNONYM` rows, ask.
2. **"Specific nTPM" fields are partial.** They are filled only for elevated tissues: TP53's
   is null because it is everywhere, not because it is absent. Their keys can be tissue
   groups: GFAP `{"brain": 15929}` is its spinal cord value, and cerebral cortex is 2,345.
   Take levels from `panel`.
3. **Three protein sources.** Report each separately from RNA.
   - IHC (`ihc`) answers "is the protein in this tissue".
   - `Protein tissue specificity` and `... specific Intensity` are MS, not IHC. INS is MS
     "Not detected" but IHC high in pancreatic islets. ERBB2 is MS "Tissue enriched" in
     lymphoid tissue from one spleen value, while spleen IHC is "not detected".
   - Secreted proteins differ: ALB (198,524 nTPM in liver) is IHC "not detected" in liver
     because it leaves the cell, while CRP stains high in hepatocytes.
4. **Secretion and plasma.** A null `Secretome location` means not predicted secreted,
   which is most genes, not missing data. Plasma MS also detects proteins that leak or are
   shed (GFAP 67 µg/L, TNNT2 72 ng/L), so a `Secreted to blood` filter misses injury
   markers such as troponins. `Conc. blood IM` is a literature immunoassay value, not a
   reference range.
5. **Units.** Tissue, blood and brain RNA: nTPM. Single cell and single nuclei: nCPM.
   Cancer: pTPM. MS: intensity, comparable within a gene only. Plasma: pg/L (ALB 4.25e13
   pg/L = 42.5 g/L).
6. **Reliability belongs to an antibody or a location.**
   - `Reliability (IH)` goes with IHC claims. Call "Uncertain" weak evidence.
   - `Reliability (IF)` is gene-level. TP53 is Enhanced overall, but per location it is
     nucleoplasm Enhanced, cytosol Supported, vesicles Approved, and that breakdown is only
     on the `/subcellular` page. Don't attach the gene-level score to additional
     locations: fetch the page, or say the per-location score wasn't checked.
   - Antibodies can disagree in tumors. For CA9 in renal cancer, one antibody stains 0/12
     patients and another 11/12. Report every antibody `cancer-ihc` lists.
7. **Categories are fixed terms** (Tissue enriched, Group enriched, Tissue enhanced, Low
   tissue specificity). Don't upgrade "enhanced" to "specific". Distribution counts tissues
   ≥ 1 nTPM, so "Tissue enriched" and "Detected in many" can both hold. Definitions,
   including the specificity score, are in [references/api.md](references/api.md).
8. **Look-alike datasets differ.**
   - Brain: the consensus `tissue` brain values and `panel brain` disagree (GFAP cortex
     2,345 vs 8,063 nTPM). Use `panel brain` for regions and name the dataset.
   - `RNA tissue cell type enrichment` is bulk deconvolution and can contradict single
     cell (INS lists adrenal medulla, which has 0 nCPM in single cell). Use `panel sc` for
     cell types.
   - Single cell: low values in cells next to a very high producer may be ambient RNA
     (SFTPC about 100 nCPM in lung immune cells). Mark this as your inference.
9. **Prognostic = survival association in TCGA RNA**, log-rank p < 0.001, with a high/low
   split chosen per gene. "Potential" = one cohort, "validated" = both. CA9 in clear cell
   renal carcinoma is favorable in TCGA (p = 5.2e-8) but unprognostic in validation
   (p = 0.035). HPA's RNA "high" group is not a pathology report's IHC "high".
10. **GRCh38.** Other tools in this toolkit, such as SweFreq, use GRCh37; don't mix
    coordinates.
11. **Scope.** Normal expression and research associations only. No diagnosis, no prognosis
    for a person, no treatment advice.

## Answer formats

**One gene** (default; adapt the bullets to the question):

> **ALB** (albumin, ENSG00000163631, UniProt P02768)
> - RNA, tissue: Tissue enriched in liver, 198,524 nTPM (tau 0.87); next highest pancreas
>   1,481 nTPM.
> - RNA, single cell: Cell type enriched in hepatocytes, 83,726 nCPM.
> - Protein, IHC: liver "not detected" (reliability Enhanced), expected for a secreted
>   protein.
> - Protein, plasma: secreted to blood, 42.5 g/L (immunoassay).
>
> One or two sentences of interpretation, with your own inferences marked.
>
> *Source: Human Protein Atlas v26.0, https://www.proteinatlas.org/ENSG00000163631-ALB.
> CC BY-SA 4.0. Research use.*

**Gene list:** the exact filter, the total count, then a table of gene, Ensembl ID, ranking
value and unit. Say what the filter leaves out (pitfall 4).

**Prognosis:** one line per cancer with direction, TCGA p, validation p (or "no
validation cohort") and HPA's label.

**A patient asking about their own case:** answer the general question, such as whether
the gene is normally in that tissue and what HPA's cohorts show, without predicting their
outcome. Say the data are group-level RNA associations, that pathology reports use IHC
with different cut-offs, and that their care team weighs it with tumor type, grade and
stage.

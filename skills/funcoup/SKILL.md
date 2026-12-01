---
name: funcoup
description: Queries FunCoup 6 (funcoup.org; Sonnhammer lab, Stockholm University / SciLifeLab), genome-wide functional association networks for 23 species plus 618 orthology-transferred species. Links cover physical interaction, complex and pathway co-membership, and directed gene regulation, each scored with a PPV confidence and per-evidence support. Use when the user asks for the functional or interaction partners of a gene, a network connecting or expanding a gene list (DE genes, GWAS hits, screen hits), whether two genes are linked and on what evidence, which targets a transcription factor regulates, candidate disease genes or a disease module (MaxLink, TOPAS), network-based KEGG pathway enrichment, whether a subnetwork is conserved in another species, or a network for a non-model organism, or mentions FunCoup.
---

# FunCoup functional association networks

Terms used throughout:

- **link**: one gene pair FunCoup predicts to work together. **Link class**: the kind of
  link, named after the gold standard it was trained on (PPI, Complex, Metabolic, Signaling,
  Operon, Regulatory). The API reports only each link's strongest class.
- **known** / **predicted**: the pair is / is not in that class's curated gold standard.
- **PPV** (0.5-1): link confidence, precision against the gold standards. **FBS**: summed
  log-likelihood ratios (**LLR**) of the evidence; positive LLR supports, negative opposes.
- **evidence type**: one of 10 data kinds, e.g. PIN physical interaction, GRG ChIP-seq.
  **Source species**: the species the evidence comes from (via orthologs).
- **query genes**: the genes the user gives.

## Run the script

Run `scripts/funcoup.py` for every lookup; don't hand-write URLs. It needs only Python 3
and network access to `funcoup.org`.

```bash
F=~/.claude/skills/funcoup/scripts/funcoup.py   # elsewhere: this skill's scripts/funcoup.py
python3 -I $F network JUN -s 9606
```

Calls take 15-100 s (MaxLink and TOPAS several minutes), and the server sometimes stalls.
Tell the user before running, put all genes in one call, run one call at a time, and give
Bash a 600000 ms timeout. If Bash moves a slow call to the background, wait for it to
finish and read its output; don't start the same call again.

| Command | Prints |
|---|---|
| `species [NAME]` | Taxid and origin (Evidence / Orthology); no NAME lists the 23 evidence species |
| `resolve GENES -s TAXID` | OK / AMBIGUOUS / NOT FOUND per input, with UniProt ID |
| `network GENES -s TAXID [options]` | Genes (degree, qlinks = links to query genes) and links (direction, link class, PPV, FBS, known/predicted, top evidence types, source species) |
| `link A B -s TAXID [--details]` | One link with every evidence LLR; `--details` adds the data behind each (PubMed IDs, GO terms, ChIP-seq experiments). Internally a 2-gene network call at PPV 0.5 |
| `enrich GENES -s TAXID` | KEGG pathways significant (FWER < 0.05) by ANUBIX network crosstalk and/or EASE gene overlap |

`network` options, defaults as on the website: `--conf` PPV cutoff (0.95), `--depth` 0-3 (1),
`--nodes` genes added per step, 1-50 (15), `--algo group|local|maxlink|topas` (group),
`--no-common`, `--maxlink-p` (0.05), `--connectors` for TOPAS (2), `--compare TAXID,...`,
`--transferred-evidence`, `--align-orthologs`, `--tissue TEXT`, `--enrich`, `--top N` rows
(60), `--save FILE.json`. GENES: comma- or space-separated symbols, UniProt, Ensembl or NCBI IDs.

Exit codes: **1** fix the command (the message says how) or an ambiguous gene name (every
command stops on one after printing the matches),
**2** the FunCoup call failed: tell the user and don't answer from memory, **3** FunCoup has
no link for this query, which is itself the answer.

## Workflow

```
FunCoup lookup:
- [ ] 1. Taxid (`species NAME` if unsure); note Evidence or Orthology origin
- [ ] 2. Run the command for the question (table below)
- [ ] 3. AMBIGUOUS or NOT FOUND? Ask the user, rerun with the UniProt ID
- [ ] 4. Check the draft against "Before answering"; if a check fails, go back to step 2
- [ ] 5. Answer in the matching format with parameters and citation
```

| Question | Command |
|---|---|
| Partners of gene X | `network X -s T` (`--nodes 30` for more) |
| How do my genes connect to each other? | `network G1,G2,... -s T --depth 0` |
| Expand a related list (DE, GWAS, screen) | `network LIST -s T --conf 0.9`; genes with qlinks >= 2 are shared neighbours |
| Unrelated query genes, partners of each | `network LIST -s T --algo local` |
| Are X and Y linked, and on what evidence? | `link X Y -s T --details` |
| Which genes does TF X regulate? | `network X -s T --nodes 30`; report `->` links from X |
| Candidate genes for a long disease list | `network LIST -s T --algo maxlink` |
| Module from sparse, poorly connected genes | `network LIST -s T --algo topas --conf 0.9` |
| Conserved in another species? | `network LIST -s 9606 --compare 6239` |
| Only genes expressed in tissue Z | add `--tissue Z` |
| Which pathways is my list linked to? | `enrich LIST -s T`; for a subnetwork, `network ... --enrich` |

PPV cutoff: keep 0.95 for a clean picture; use 0.85-0.9 to explore. FunCoup 6 stores only
links with PPV >= 0.85, so lower cutoffs should not add links.

### Before answering

- Every query gene is in the result or reported as NOT FOUND.
- The parameters (species, algorithm, PPV cutoff, depth, nodes per step) are stated.
- Every link claim gives its link class and known/predicted.
- Arrows are described as regulation (TF to target), never activation, inhibition or
  signalling order.
- Interpretation beyond the output is marked as yours.

## Pitfalls

1. **Orthology species** (618) take UniProt IDs only and copy the network of the closest
   evidence species. Say which species stands in and that every link is inferred.
2. **Ambiguous names.** The API would silently use every matching protein; the script stops
   and lists them. Ask which one, naming each by UniProt entry and protein name. FunCoup
   holds proteins only, so a non-coding name (e.g. "MIR" for a microRNA) can match
   unrelated proteins: say so. Synonyms resolve (HER2 -> ERBB2) and are reported.
3. **Scores.** PPV is a class-level precision, not a probability for that pair. FBS is
   unbounded: compare it only within one network. A PPV flagged as set by gold standard
   membership is a floor for curated pairs, not an estimate from the evidence.
4. **No link does not mean unrelated.** FunCoup predicts, is incomplete for little-studied
   genes and shares few links with STRING or HumanNet. Say "no link in FunCoup at PPV >= x"
   and suggest STRING as a second opinion.
5. **Directions** come only from the Regulatory gold standard or GRG ChIP-seq evidence, in
   13 species. An undirected link can still be regulatory.
6. **Degree and qlinks count within the returned subnetwork**, which depends on the
   parameters. Don't call a gene a genome-wide hub from them.
7. **Source species.** Many human links rest mostly on mouse, fly or yeast evidence. Say so
   when that is the main support.
8. **Algorithms fail differently.** MaxLink finds nothing for disconnected query genes (use
   TOPAS); `local` grows fast; depth 0 needs two or more genes. If MaxLink or TOPAS time
   out, offer group search or the website.
9. **Enrichment** is KEGG only, evidence species only, and lists only FWER < 0.05. ANUBIX
   always uses links at PPV >= 0.95, whatever `--conf` is. ANUBIX
   flags far more pathways than EASE on hub-rich subnetworks (JUN's 11 genes: 109 vs 27).
   Lead with pathways significant by both. `network ... --enrich` also tests the genes
   FunCoup added.
10. **Website only**: restricting to evidence types or link classes. Point to the advanced
    search on https://funcoup.org or the FunCoup Cytoscape app. `--tissue` filters genes by
    HPA/Bgee expression; links are not tissue-specific.
11. **Scope.** Research hypotheses only, not evidence for diagnosis or treatment.

## Answer formats

Adapt the default to the question:

> **FunCoup 6, human, group search, PPV >= 0.95, depth 1, 10 genes per step.** JUN's
> subnetwork has 11 genes and 30 links: 18 directed; 16 known, 12 known in another link
> class, 2 predicted.
>
> | Partner | Link | Link class | PPV | Status | Main evidence |
> |---|---|---|---|---|---|
> | FOS | JUN -- FOS | PPI | 1.00 | known | physical interaction, co-localization |
> | SPI1 | JUN -> SPI1 | Regulatory | 1.00 | known | physical interaction, ChIP-seq |
>
> One or two sentences of interpretation, marked as yours. Not found: ... .
>
> *Source: FunCoup 6, https://funcoup.org (Buzzao et al. 2025, Nucleic Acids Res 53:D658).
> CC BY-SA 4.0. Predicted associations, research use only.*

**Example: one link.** "Is ESR1 linked to CTNNB1?" -> `link ESR1 CTNNB1 -s 9606 --details`:

> ESR1 -> CTNNB1 (directed: ESR1 regulates CTNNB1), link class Regulatory, PPV 1.00,
> FBS 4.62, known. Main evidence: physical interaction (LLR +2.96, one mouse study, PMID
> 18202148), co-localization (+0.75), phylogenetic profile (+0.47). Mouse evidence
> outweighs human (+3.03 vs +1.60).

**Example: enrichment.** "Which pathways tie BRCA1, BRCA2, PALB2, RAD51C, ATM and CHEK2
together?" -> `enrich BRCA1,BRCA2,PALB2,RAD51C,ATM,CHEK2 -s 9606`:

> Significant by both methods: homologous recombination (hsa03440; ANUBIX FWER 9.2e-9,
> 79 cross-links vs 9.2 expected; EASE FWER 2.4e-8, 5 of 6 genes) and Fanconi anemia
> (hsa03460). Cell cycle (hsa04110) is significant by ANUBIX only (FWER 5.2e-3), so it is
> network proximity, not membership.

**MaxLink, TOPAS, comparative:** name the algorithm and its settings, then list query
genes, added genes (MaxLink FDR, or "connector" for TOPAS) and genes not found.

## Reference files

- [references/interpreting.md](references/interpreting.md): read when explaining scores,
  evidence types, link classes, directions, species, algorithms or enrichment methods.
- [references/api.md](references/api.md): read only when the script can't do the task:
  every endpoint, parameter order, response fields and error behaviour.

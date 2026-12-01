# Interpreting FunCoup 6 results

## Contents
- Scores: PPV, FBS, LLR
- Evidence types
- Link classes and known/predicted
- Directions
- Species: evidence-based and orthology-transferred
- Search algorithms
- Enrichment methods
- How FunCoup compares with other networks
- Older FunCoup versions
- Citation

## Scores: PPV, FBS, LLR

- **LLR**: for each evidence type and each source species, the log-likelihood ratio that the
  pair is functionally linked versus not, learned per link class against its gold standard.
  Positive supports the link, negative argues against it. Several datasets of the same
  type are down-weighted for redundancy.
- **FBS** (final Bayesian score): the sum of LLRs across evidence types. Unbounded; compare
  only within one network.
- **PPV**: FBS mapped to precision by fitting a logistic curve to gold standard positives
  versus an equal number of random pairs. 0.5 = no better than chance, 1 = all gold
  standard pairs at that score are true. It is a class-level estimate, not a probability
  for one pair.
- FunCoup 6 keeps a link only if its PPV is >= 0.85 in at least one link class. The website
  bands are 0.85-0.9 low, 0.9-0.95 medium, > 0.95 high.
- Links in 1, 2, 3 or 4+ gold standards get a floor PPV of 0.85, 0.90, 0.95 or 1.0
  (`isPPVgoldstandard`), unless the evidence gives a higher PPV.

## Evidence types

| Code | Evidence | Source |
|---|---|---|
| DOM | domain-domain interaction | UniDomInt, Pfam |
| GIN | genetic interaction profile similarity | BioGRID |
| GRG | gene regulation: TF ChIP-seq peaks (human, mouse, worm, fly) | ENCODE |
| MEX | mRNA co-expression in healthy samples | GEO, Expression Atlas |
| MIR | shared miRNA regulation | microRNA.org |
| PEX | protein co-expression | PaxDB |
| PHP | phylogenetic profile similarity (co-conservation) | InParanoiDB 9 |
| PIN | physical interaction | iRefIndex |
| SCL | subcellular co-localization | Gene Ontology |
| TFB | shared transcription factor binding | TFLink |

GIN, GRG, MEX, MIR, PEX, PIN and TFB are also transferred between species through
InParanoiDB orthologs. Most species get over half their evidence this way, so the source
species column matters: a human link can rest mainly on mouse or yeast data.

## Link classes and known/predicted

| Link class | Gold standard |
|---|---|
| PPI | iRefIndex physical interactions seen in 2+ experiments |
| Complex | iRefIndex, CORUM, ComplexPortal (complexes up to 100 proteins) |
| Metabolic | co-membership of a KEGG metabolic pathway |
| Signaling | co-membership of a KEGG signaling pathway |
| Operon | OperonDB, bacteria only |
| Regulatory | TF-target pairs: TRRUST + RegNetwork (human, mouse), RegulonDB (E. coli), Yeastract (yeast) |

Each link is scored separately per class; the API returns only the class with the highest
PPV. `known` = the pair is in that class's gold standard; `known (other class)` = it is in
another class's gold standard; `predicted` = in no gold standard, a novel prediction.

## Directions

A link is drawn as directed (`A -> B`, A regulates B) when the pair is in the Regulatory
gold standard with a direction, or when GRG ChIP-seq evidence shows A's binding at B with
LLR above the direction threshold (default 1), and the link passes the PPV cutoff. FunCoup
6 has 964,037 directed links in 13 species, 501,720 of them in human (873 TFs, 15,018
targets). Directions say nothing about activation or repression.

## Species: evidence-based and orthology-transferred

23 evidence-based species, trained on their own and transferred data:

| Taxid | Species | Taxid | Species |
|---|---|---|---|
| 9606 | Homo sapiens | 7227 | Drosophila melanogaster |
| 10090 | Mus musculus | 6239 | Caenorhabditis elegans |
| 10116 | Rattus norvegicus | 3702 | Arabidopsis thaliana |
| 9913 | Bos taurus | 39947 | Oryza sativa japonica |
| 9615 | Canis lupus familiaris | 559292 | Saccharomyces cerevisiae |
| 9823 | Sus scrofa | 284812 | Schizosaccharomyces pombe |
| 9031 | Gallus gallus | 44689 | Dictyostelium discoideum |
| 7955 | Danio rerio | 36329 | Plasmodium falciparum |
| 7719 | Ciona intestinalis | 83333 | Escherichia coli K12 |
| 224308 | Bacillus subtilis | 83332 | Mycobacterium tuberculosis |
| 243232 | Methanocaldococcus jannaschii | 273057 | Saccharolobus solfataricus |

The 23rd is the SARS-CoV-2-human network (2,879 links, scored with human gold standards).
The species API lists it as taxid 2697049, but the website's search form uses `SARSCOV2`
and a PPV of 0.3, which is below the API's 0.5 minimum. Network queries for it are
untested: if 2697049 fails, try `SARSCOV2`.

618 orthology-transferred species (all of InParanoiDB 9): the whole network of the closest
evidence species is copied onto orthologs, keeping the original scores. Query them with
UniProt IDs. They have no pathway enrichment, and every link is an inference from
another species.

Tissue annotation (`--tissue`) comes from HPA and Bgee for 10 species; pathway
annotation is KEGG.

## Search algorithms

- **group** (default): adds the N genes most strongly linked to the query genes. With
  common-neighbour priority (default on) genes linked to several query genes rank first.
  For related genes.
- **local**: adds N partners for each query gene separately. For unrelated genes; the
  network grows quickly.
- **MaxLink** (Östlund et al. 2010; Guala et al. 2014): candidates with significantly more
  links to a long query list than chance (hypergeometric test, BH FDR and Bonferroni).
  Outputs links to the query (`maxlink_in`) and FDR per candidate. Finds nothing when the
  query genes are disconnected.
- **TOPAS** (Buzzao et al. 2022): joins query genes through at most K connector genes into
  one module. Works on sparse sets: for 21 biliary cirrhosis genes with only 6 links among
  them it added 11 connectors, where MaxLink found none.
- **Comparative**: finds orthologs of the query in other species and shows ortholog pairs
  next to functional links. By default only species-specific evidence is used, so shared
  links reflect real conservation, not orthology transfer. "Align orthologs only" maps the
  query's network onto orthologs; off expands each species independently.

## Enrichment methods

- **ANUBIX**: network enrichment. Counts links between the gene set and each KEGG pathway
  (observed crosstalk) against a degree-aware null (expected crosstalk). It finds pathways
  the genes are wired to without being members of, and is permissive on hub-rich sets.
- **EASE**: overlap enrichment, a conservative Fisher test (overlap minus one).
- Only pathways with FWER < 0.05 in at least one method are returned. BinoX is switched off.
- For deeper analysis (Reactome, WikiPathways), point to PathBIX (pathbix.sbc.su.se).

## How FunCoup compares with other networks

In the FunCoup 6 benchmark (disease gene recovery for 110 ORPHANET diseases by network
propagation), FunCoup 6 had the highest median performance gain against STRING v12,
HumanNet v3 and FunCoup 5, but performance varied by disease. The networks share few
links: among the top 100,000 links, FunCoup 6's Jaccard index is 0.08 with HumanNet and
0.13 with STRING. Users pick FunCoup for eukaryote-focused evidence, non-model vertebrate
networks, directed regulatory links and crosstalk enrichment, and often run STRING as well.

## Older FunCoup versions

<details>
<summary>FunCoup 1-5 scores and addresses</summary>

- FunCoup 2-3 scored links as **pfc** (probability of functional coupling, 0-1); papers
  using cut-offs of 0.1-0.8 refer to pfc, not PPV. Some papers used FBS cut-offs (e.g.
  FBS > 7). Neither maps directly onto FunCoup 6 PPV.
- FunCoup 5 (2021) had 22 species, few directed links and binned training.
- Old addresses: funcoup.sbc.su.se, funcoup2.sbc.su.se, funcoup4/5.scilifelab.se. Old
  networks are on https://funcoup.org/archive/.
</details>

## Citation

Buzzao D, Persson E, Guala D, Sonnhammer ELL (2025) FunCoup 6: advancing functional
association networks across species with directed links and improved user experience.
Nucleic Acids Res 53(D1):D658-D671, doi:10.1093/nar/gkae1021. MaxLink users also cite
Östlund et al. 2010. Cytoscape app: Buzzao et al. 2025, Bioinformatics 41:btae739.
Licence CC BY-SA 4.0.

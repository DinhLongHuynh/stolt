---
name: swefreq
description: Look up how common a genetic variant is in the Swedish population using SweFreq (NBIS/SciLifeLab), covering the SweGen and ACpop cohorts. Use when asked about allele frequencies in Swedes or Scandinavians, Swedish controls or background frequency for a variant, rsID or gene, or a comparison of SweGen with ACpop (northern Sweden, Västerbotten).
---

# SweFreq: allele frequencies in Swedish cohorts

SweFreq is run by NBIS/SciLifeLab. Its API is public JSON and needs no login.
It answers one question well: **how common is this variant in Swedes?**

## Cohorts

| Cohort | People | Who | API |
|---|---|---|---|
| **SweGen** | 1,000 | Cross-section of Sweden | yes |
| **ACpop** | 300 | Västerbotten, northern Sweden | yes, but **no rsIDs** |
| Genome of Sweden (GoS) | 576 | SCAPIS biobank, long-read | **no** (don't try) |

## Calling the API

Base URL `https://swefreq.nbis.se/api/dataset`, where `{ds}` is `SweGen` or `ACpop`. Use
`curl -s` or any HTTP tool.

| Goal | GET |
|---|---|
| Resolve a gene, rsID or variant | `/{ds}/browser/search/{term}` → `{type, value}` |
| One variant (both cohorts) | `/{ds}/browser/variant/{chrom-pos-ref-alt}` (404 = absent) |
| Gene info (strand) | `/{ds}/browser/gene/{ENSG}` |
| All variants in a gene | `/{ds}/browser/variants/gene/{ENSG}` |
| Variants in a region | `/{ds}/browser/variants/region/{chrom-start-stop}` |
| Current data release | `/{ds}/versions` (the entry with `current: true`) |
| GRCh38 → GRCh37 | `https://rest.ensembl.org/map/human/GRCh38/{chr}:{pos}..{pos}:1/GRCh37?content-type=application/json` |
| rsID position (GRCh37) | `https://grch37.rest.ensembl.org/variation/human/{rsid}?content-type=application/json` |

Responses are long. Print only what you need, e.g. for one variant:

```bash
curl -s https://swefreq.nbis.se/api/dataset/SweGen/browser/variant/17-7579472-G-C | python3 -c '
import json, sys
v = json.load(sys.stdin)["variant"]
print(v["variantId"], v["rsid"], v["filter"], v["alleleCount"], "/", v["alleleNum"], v["alleleFreq"])
for csq, a in v["annotations"].items():
    for t in a["transcripts"]:
        if t["canonical"] == "YES": print(a["gene"]["name"], csq, t["modification"])
for name, d in v["popFreq"]["datasets"].items():
    print(name, d["acs"], "/", d["ans"], d["freq"], "hom_alleles:", d["homs"])'
```

Filters for genes and regions, response fields, and the cohort test:
[references/api.md](references/api.md).

**Network:** you need access to `swefreq.nbis.se`, plus `rest.ensembl.org` and
`grch37.rest.ensembl.org` for the Ensembl calls. In a sandbox with an egress allowlist
(e.g. claude.ai), these domains must be allowed. If a call fails with a proxy or 403
error, tell the user and don't guess frequencies.

## Pitfalls (read before answering)

1. **The genome build is GRCh37**, while most tools today use GRCh38. TP53 rs1042522 is
   at 17:7,579,472 in SweFreq. Its GRCh38 position (17:7,676,154) lands in a different
   gene (DNAH2). Use the rsID when you have one. Otherwise convert with Ensembl `map`
   first, and say in the answer that you converted the coordinates.
2. **Check what the search matched.** A result of type `region` or `not_found` is not a
   match. A `gene` hit can be an alias (`X` returns PSMB5), so confirm the gene name with
   `/browser/gene/{ENSG}`.
3. **Strand.** On a minus-strand gene, the genomic alleles are the reverse complement of
   the coding alleles. TP53 genomic G>C is c.215C>G, which is p.Pro72Arg (P72R).
4. **AF is the frequency of the ALT allele, and it can be above 0.5.** rs1042522 ALT (C,
   Arg72) is the *major* allele in Swedes. Name the allele you are reporting.
5. **Report counts, not just AF.** Each person has two copies, so AF 0.7545 means 1,509 of
   2,000 alleles. With small numbers, say so: ACpop has only 600 alleles.
6. **Filter status.** `filter` other than `PASS` means the variant failed QC. Say so, and
   drop such variants from gene lists by default (report how many you dropped).
   `popFreq` has no filter, so get ACpop's from `/ACpop/browser/variant/...`.
7. **Homozygotes.** `homs` and `homCount` count homozygous **alleles**: divide by 2 for
   people. rs1042522 shows 1,132 in SweGen, which is 566 people. ACpop always reports 0,
   which means "unknown".
8. **ACpop has no rsIDs.** Resolve the rsID in SweGen, then query ACpop by
   chrom-pos-ref-alt. Or read ACpop from SweGen's `popFreq`.
9. **Absent does not mean zero.** A missing variant may be very rare, may have failed QC,
   or may have wrong-build coordinates. SweFreq may also store it under **another rsID or
   indel spelling**: CFTR F508del (rs113993960) is rs199826652, `7-117199644-ATCT-A`. If
   the search returns `not_found`, get the position from Ensembl, list
   `/browser/variants/region/` ±10 bp, and match by HGVS (e.g. p.Phe508del).
10. **Scope.** These are population frequencies for research. For a clinical question
    (pathogenic? screening?), give the frequencies and say whether the variant is common
    or rare, then refer the decision to the lab's classification (ClinVar, ACMG) and
    clinical genetics. Do not make the pathogenicity or screening call yourself.

## Steps

- **rsID → frequency:** search in SweGen → `variant/{value}`. `popFreq` gives both cohorts.
- **Gene → variants:** search → `variants/gene/{ENSG}`, keep PASS rows with `HGVSp`, sort
  by `alleleFreq`. Get the strand from `gene/{ENSG}`.
- **GRCh38 coordinates:** Ensembl `map` → check the ref allele → `variant/{chrom-pos-ref-alt}`.
- **Comparing cohorts:** give both AF values with their counts. Call them "similar" or
  "different" only after the allele-count z-test in [references/api.md](references/api.md),
  and say the test is rough. Don't explain a difference with facts you didn't look up.
- **Citing the source:** get the release from `/{ds}/versions` for each cohort you report.

## Answer format

> **rs1042522** (TP53 c.215C>G, p.Pro72Arg; GRCh37 17-7579472-G-C)
> - SweGen: AF 0.7545 (1,509/2,000 alleles), PASS
> - ACpop (Västerbotten): AF 0.67 (402/600 alleles), PASS
>
> One or two sentences of interpretation.
>
> *Source: SweFreq (NBIS/SciLifeLab), SweGen release 20251201, ACpop release 20190207,
> GRCh37. Population frequency for research use, not clinical interpretation.*

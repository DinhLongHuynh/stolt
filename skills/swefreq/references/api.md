# SweFreq API reference

Base URL: `https://swefreq.nbis.se/api/dataset`. Public, no login. `{ds}` is `SweGen` or `ACpop`.
All coordinates are GRCh37. Below, `B=https://swefreq.nbis.se/api/dataset`.

## Routes

| Route | Returns |
|---|---|
| `$B` | All datasets: size, sequencing, current release, DOI |
| `$B/{ds}/versions` | Releases; the one with `current: true` is the release served |
| `$B/{ds}/browser/search/{term}` | `{type, value}`: see the search types below |
| `$B/{ds}/browser/gene/{ENSG}` | `gene`: name, chrom, start, stop, **strand**, canonicalTranscript |
| `$B/{ds}/browser/variants/gene/{ENSG}` | `variants`: every variant in the gene, PASS and non-PASS |
| `$B/{ds}/browser/variants/region/{chrom-start-stop}` | `variants`: same fields as gene variants |
| `$B/{ds}/browser/variant/{chrom-pos-ref-alt}` | `variant`: one variant. HTTP 404 with an empty body if absent |

## Search types

| `type` | Meaning | What to do |
|---|---|---|
| `gene` | `value` is an ENSG ID | Confirm the name via `/browser/gene/{value}` (aliases: `X` returns PSMB5) |
| `variant` | `value` is chrom-pos-ref-alt | Query `/browser/variant/{value}` |
| `transcript` | `value` is an ENST ID | |
| `region` | Fallback for coordinate-like input, e.g. `17:7579472` or `1` | Not a match; give ref and alt too |
| `not_found` | Nothing matched | Check the build, the rsID (see the mismatch section), and that you didn't search an rsID in ACpop |

The search ignores case and accepts `chr17-7579472-G-C`. rsIDs resolve only in SweGen. An
unknown gene name such as `P53` returns `not_found`; the correct symbol is `TP53`.

## Variant response, key fields

```
variant.variantId, rsid (null in ACpop), filter ("PASS" or a VQSR tranche)
variant.alleleCount / alleleNum / alleleFreq      ALT allele in this cohort
variant.annotations.{consequence}.gene.name
variant.annotations.{consequence}.transcripts[]   canonical == "YES"; modification = HGVSp
variant.popFreq.datasets.{SweGen,ACpop}           acs, ans, freq, homs (no filter)
```

`popFreq` lists every cohort that has the variant, so one SweGen call answers "SweGen vs
ACpop". For ACpop's filter status, query ACpop's own record.

`homs` and `homCount` count homozygous **alleles**, 2 per person; the API's own header says
"Number of Homozygous Alleles". Divide by 2 to get people. Check: SweGen rs1042522 has
homs 1,132, which is 566 people; Hardy–Weinberg expects 0.7545² × 1,000 ≈ 569. ACpop
`homs` is always 0, which means not reported.

## Gene and region variants, key fields

`variantId, rsid, majorConsequence, HGVSc, HGVSp (canonical transcript), alleleCount,
alleleNum, alleleFreq, homCount, filter`. On minus-strand genes, `HGVSc` is already in coding
orientation. Some rows have no `HGVSc`, so use `.get()`.

### Filter: coding variants in a gene, most common first

```bash
B=https://swefreq.nbis.se/api/dataset
ENSG=$(curl -s $B/SweGen/browser/search/TP53 | python3 -c 'import json,sys; print(json.load(sys.stdin)["value"])')
curl -s $B/SweGen/browser/variants/gene/$ENSG | python3 -c '
import json, sys
rows = json.load(sys.stdin)["variants"]
ok = [r for r in rows if r["filter"] == "PASS"]
print(len(rows), "variants,", len(rows) - len(ok), "non-PASS dropped")
for r in sorted([r for r in ok if r.get("HGVSp")], key=lambda r: -r["alleleFreq"])[:15]:
    print(r["variantId"], r["rsid"], r.get("HGVSc"), r["HGVSp"], r["alleleCount"], "/",
          r["alleleNum"], r["alleleFreq"], "hom_people:", r["homCount"] // 2)'
```

### Filter: what SweFreq has around a position (rsID or indel mismatch)

```bash
curl -s $B/SweGen/browser/variants/region/7-117199635-117199658 | python3 -c '
import json, sys
for r in json.load(sys.stdin)["variants"]:
    print(r["variantId"], r["rsid"], r.get("HGVSc"), r.get("HGVSp"), r["alleleCount"], "/",
          r["alleleNum"], r["filter"])'
```

## Ensembl calls

Position of an rsID (GRCh37):
```bash
curl -s "https://grch37.rest.ensembl.org/variation/human/rs113993960?content-type=application/json" | python3 -c '
import json, sys
for m in json.load(sys.stdin)["mappings"]:
    if m["assembly_name"] == "GRCh37": print(m["location"], m["allele_string"])'
```

GRCh38 → GRCh37 for one position:
```bash
curl -s "https://rest.ensembl.org/map/human/GRCh38/17:7676154..7676154:1/GRCh37?content-type=application/json" | python3 -c '
import json, sys
m = json.load(sys.stdin)["mappings"][0]["mapped"]; print(m["seq_region_name"], m["start"])'
```

## Comparing two cohorts (rough allele-count z-test)

```bash
python3 -c 'from math import sqrt, erfc
a, n, b, m = 1509, 2000, 402, 600   # SweGen AC/AN, ACpop AC/AN
p = (a + b) / (n + m); z = (a / n - b / m) / sqrt(p * (1 - p) * (1 / n + 1 / m))
print("diff", round(a / n - b / m, 4), "z", round(z, 2), "p", "%.2g" % erfc(abs(z) / sqrt(2)))'
```

This treats the two alleles in a person as independent and ignores sampling design. Say so
when you report it.

## rsID and indel mismatches

SweFreq's rsIDs come from an older dbSNP, and its indels may be left-aligned differently
from Ensembl's. Example: CFTR F508del is rs113993960 at 7:117199645-117199648 (TCTT/T) in
Ensembl. SweFreq stores it as rs199826652, `7-117199644-ATCT-A`, p.Phe508del, at
20/2,000 = 0.01 in SweGen and 6/600 = 0.01 in ACpop. Searching rs113993960 gives
`not_found`. To find it, list the region ±10 bp and match by HGVS.

## Worked example: TP53 rs1042522

- Search `rs1042522` in SweGen returns variant `17-7579472-G-C`. In ACpop it returns `not_found`.
- Gene ENSG00000141510, strand `-`. Genomic G>C = c.215C>G = p.Pro72Arg.
- SweGen: 1,509/2,000 = 0.7545, 566 homozygous people (homs = 1,132 alleles), PASS (release 20251201).
- ACpop: 402/600 = 0.67, PASS (release 20190207).
- Difference: z = 4.11, p ≈ 4×10⁻⁵ (rough).
- The GRCh38 position 17:7,676,154 maps to GRCh37 17:7,579,472. Querying SweFreq with the
  GRCh38 position gives `not_found`.

## Citation

SweGen: Ameur et al., *Eur J Hum Genet* 2017, doi:10.1038/ejhg.2017.130.
ACpop: doi:10.17044/NBIS/G000005.

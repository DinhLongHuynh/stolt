# SweFreq MCP server

An MCP server for [SweFreq](https://swefreq.nbis.se) (NBIS/SciLifeLab), which holds allele
frequencies for Swedish population cohorts:

- **SweGen:** 1,000 people from across Sweden
- **ACpop:** 300 people from Västerbotten
- **Genome of Sweden (GoS):** has no API access, so it isn't covered

All coordinates are GRCh37. The server is self-contained: `server.py` plus its own API
client, `swefreq_client.py`, which uses only the Python standard library.

## Run

```bash
uv run --quiet MCP/swefreq/server.py          # stdio; uv installs `mcp` on first run
claude mcp add swefreq -- uv run --quiet /abs/path/to/MCP/swefreq/server.py
```

You can test the client without MCP:
`python3 MCP/swefreq/swefreq_client.py variant rs1042522`

## Tools

| Tool | Does |
|---|---|
| `variant_frequency(query, dataset)` | Takes an rsID or GRCh37 `chrom-pos-ref-alt`. Returns AF, allele count and number, filter, homozygous people, gene and protein change, the other cohort, and a rough cohort comparison (z-test) |
| `gene_variants(gene, dataset, coding_only, pass_only, limit)` | Variants in a gene, most common first, with strand; reports how many failed QC |
| `search(term, dataset)` | Resolves a gene, rsID or variant, and warns on `region` or `not_found` results and on alias hits |
| `liftover(chrom, pos, from_build)` | GRCh38 ↔ GRCh37 via Ensembl REST |
| `list_datasets()` | Cohorts, sizes, current releases |

Every result includes `cohort`, `release` and `build`.

The server handles these data quirks for the agent:
- It converts homozygous alleles to people.
- It resolves rsIDs for ACpop through SweGen.
- When there's no exact match, it lists `variants_nearby`, because SweFreq may store a
  variant under another rsID or indel spelling (e.g. F508del).

## Network

The server calls `swefreq.nbis.se`, `rest.ensembl.org` and `grch37.rest.ensembl.org`.

## Citation

- SweGen: Ameur et al., *Eur J Hum Genet* 2017, doi:10.1038/ejhg.2017.130
- ACpop: doi:10.17044/NBIS/G000005

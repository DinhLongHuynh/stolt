# Explorer

One gene in, one picture out. The explorer runs a fixed plan of MCP tool calls across the toolkit in parallel and streams each answer to the page as soon as it arrives. Then a small LLM writes a short briefing that cites a service for each fact.

| Question | Service and tool |
|---|---|
| What is it? | `hpa.gene_summary` |
| Where in the body? | `hpa.expression_panel` |
| What does the protein look like? | `phobius.predict_uniprot` |
| Who does it work with? | `funcoup.get_network` |
| How does it vary in Swedes? | `swefreq.gene_variants` |
| SciLifeLab datasets and papers | `data-repository.search_items`, `publications.search_publications` |
| Virus link (ACE2 → SARS-CoV-2) | `pathogens.count_genomic_data`, `pathogens.wastewater`, `data-repository.search_items` |

## Staying under 30 seconds

- The MCP servers are imported once, and each call runs in its own thread.
- A call still running at the deadline (`EXPLORER_DEADLINE`, 8 s) is replaced by its recorded answer from `snapshots/<GENE>.json`, and the page labels it "recorded". FunCoup usually takes about a minute, so it comes from the snapshot.
- The briefing comes from `copilot -p` with `EXPLORER_MODEL` (default `claude-haiku-4.5`) and a timeout of `EXPLORER_LLM_TIMEOUT` (15 s). It only sees the collected facts. Without an LLM (`EXPLORER_LLM=0`), a template writes it.

A live ACE2 run takes about 19 s: 9 live calls plus 1 recorded.

## Run

```bash
# in the app: open http://localhost:8080/explorer?gene=ACE2 (tick "recorded data" if the network is down)
uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python app/server.py

# command line
uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python -m agents.explorer ACE2            # live
python -m agents.explorer ACE2 --offline --no-llm --html ace2.html                           # standalone page from the snapshot
uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python -m agents.explorer ACE2 --record --deadline 120   # refresh the snapshot
```

# stolt: SciLifeLab AgentToolKit

AI agents built on open-weight or frontier models are already good at reasoning. What they lack is access to specific, high-quality data and the know-how to use it. Sweden has that data through SciLifeLab. This repo gives agents a **toolkit** for reaching it.

Service integrations can include a standalone skill, an MCP server, or both. Each can be used independently. Check the skill instructions and the MCP tool list for supported operations:

| Piece          | Folder              | What it does                                                                                     |
| -------------- | ------------------- | ------------------------------------------------------------------------------------------------ |
| **MCP server** | `MCP/<service>/`    | Exposes the service's API as tools that any MCP client can call                                  |
| **Skill**      | `skills/<service>/` | Tells the agent when to use the service, how to call the API directly, the pitfalls, and how to report results |

## Services

| Service                            | Provider          | What it answers                                    | Skill                                       | MCP                            | Status     | Date         |
| ---------------------------------- | ----------------- | -------------------------------------------------- | ------------------------------------------- | ------------------------------ | ---------- | ------------ |
| [SweFreq](https://swefreq.nbis.se) | NBIS / SciLifeLab | How common is a variant in Swedes (SweGen, ACpop)? | [`skills/swefreq`](skills/swefreq/SKILL.md) | [`MCP/swefreq`](MCP/swefreq/)  | developing | Nov 29, 2026 |
| [Phobius](https://phobius.sbc.su.se) | Stockholm Bioinformatics Centre | Does a protein have transmembrane helices or a signal peptide, and what is its topology? | [`skills/phobius`](skills/phobius/SKILL.md) | [`MCP/phobius`](MCP/phobius/) | developing | Dec 1, 2026 |
| [Swedish Pathogens Portal](https://www.pathogens.se) | SciLifeLab Data Centre (data: ENA, SLU, Europe PMC) | What genomic data exist for a pathogen in Sweden? How much virus is in Swedish wastewater now? | [`skills/pathogens`](skills/pathogens/SKILL.md) | [`MCP/pathogens`](MCP/pathogens/) | developing | Dec 1, 2026 |
| [SBDI](https://biodiversitydata.se) | SBDI / SciLifeLab | Where, when and how often has a species been recorded in Sweden? Red-listed, invasive? | [`skills/sbdi`](skills/sbdi/SKILL.md) | [`MCP/sbdi`](MCP/sbdi/) | developing | Dec 1, 2026 |
| [SciLifeLab Publications](https://publications.scilifelab.se) | SciLifeLab Data Centre | Which papers used a SciLifeLab facility, and how many per year or facility? | [`skills/publications`](skills/publications/SKILL.md) | [`MCP/publications`](MCP/publications/) | developing | Dec 1, 2026 |
| [AIDA Data Hub](https://datahub.aida.scilifelab.se) | AIDA / SciLifeLab | Which medical imaging datasets (radiology, pathology) exist for AI, and how to get access? | [`skills/aida-datahub`](skills/aida-datahub/SKILL.md) | [`MCP/aida-datahub`](MCP/aida-datahub/) | developing | Dec 1, 2026 |
| [SciLifeLab Data Repository](https://figshare.scilifelab.se) | SciLifeLab Data Centre (Figshare) | Which SciLifeLab datasets, software and files exist on a topic, under which licence and version? | [`skills/data-repository`](skills/data-repository/SKILL.md) | [`MCP/data-repository`](MCP/data-repository/) | developing | Dec 1, 2026 |
| [Metabolic Atlas](https://metabolicatlas.org/) | NBIS / SciLifeLab | Which genome-scale metabolic models are available, and what versions do they have? | [`skills/metabolic-atlas`](skills/metabolic-atlas/SKILL.md) | [`MCP/metabolic-atlas`](MCP/metabolic-atlas/) | developing | Dec 1, 2026 |
| [SciLifeLab Serve](https://serve.scilifelab.se/) | SciLifeLab Data Centre | Which public research apps and models are hosted, and how can I use them? | [`skills/scilifelab-serve`](skills/scilifelab-serve/SKILL.md) | [`MCP/scilifelab-serve`](MCP/scilifelab-serve/) | developing | Dec 1, 2026 |
| [BioImage Model Zoo](https://bioimage.io/) | AI4Life | Which microscopy models match my task and input format? | [`skills/bioimage-model-zoo`](skills/bioimage-model-zoo/SKILL.md) | [`MCP/bioimage-model-zoo`](MCP/bioimage-model-zoo/) | developing | Dec 1, 2026 |

More services will be added.

## Layout

```
skills/<service>/          One skill per service (Agent Skills format)
  SKILL.md                 Frontmatter (name, description) + instructions
  references/              Longer detail the skill points to
  requirements.txt         Python dependencies, if any
MCP/<service>/             One MCP server per service
  server.py                FastMCP server, one tool per API call
  <service>_client.py      API logic (standard library only)
  requirements.txt         Python dependencies
eval/                      Evaluation data
agents/maintainer/         Checks every skill and MCP server, repairs breakage
agents/explorer/           One gene in, one cross-service picture out (app: /explorer)
```

## Using a skill

Install the service's `skills/<service>/` folder into your agent's skill directory, or point the agent directly to its `SKILL.md`. The examples call public endpoints with curl. No MCP connection is required.

## Using an MCP server

Start one server per service and assign each its own port:

```bash
cd MCP/metabolic-atlas
DO_NOT_TRACK=1 HOST=127.0.0.1 PORT=8100 uv run --python 3.12 --with-requirements requirements.txt server.py
```

Connect a Streamable HTTP MCP client to `http://127.0.0.1:8100/mcp`. Metabolic Atlas, SciLifeLab Serve and BioImage Model Zoo bind to loopback by default. For remote deployment, specify the listener with `HOST`, terminate HTTPS at the ingress and configure authorization before exposing the endpoint. If the deployment requires a bearer token, supply it through the MCP client's secret configuration. Keep it out of skills, prompts and tracked files. The upstream public lookups require no credentials.

## Browse and download packages

From the repository root, run `DO_NOT_TRACK=1 HOST=127.0.0.1 PORT=8000 uv run --python 3.12 app/server.py`. Open the [catalogue](http://127.0.0.1:8000/) to download a Skill or MCP server ZIP or expand a service's installation instructions.

To enable the **Run Human-GEM check** button, start the Metabolic Atlas server on port 8100 as above. From the repository root, start the catalogue with MCP support instead:

```bash
DO_NOT_TRACK=1 HOST=127.0.0.1 PORT=8000 STOLT_LOCAL_MCP_PORT=8100 \
  uv run --python 3.12 --with-requirements MCP/metabolic-atlas/requirements.txt app/server.py
```

The button connects to the local MCP server, lists tools and looks up Human-GEM against the live public API.

## Adding a service

1. Copy the templates, using the same folder name for both:
   ```bash
   cp -r skills/example-skill skills/<service>
   cp -r MCP/example-mcp MCP/<service>
   ```
2. **Skill:** fill in the `name` and `description` frontmatter in `SKILL.md`. Keep the body short (when to use it, how to call the API, pitfalls, answer format) and move long detail into `references/`. List any Python dependencies in `requirements.txt`.
3. **MCP server:** put the API logic in a client module and keep `server.py` thin, one `@mcp.tool()` per call. Tool docstrings and the server's `instructions=` string are what the agent reads, so put the domain caveats there. Return provenance with every result. Keep the `__main__` block that reads `MCP_TRANSPORT`, `HOST` and `PORT`, and list dependencies in `requirements.txt`.
4. Keep the skill and the server in sync: both encode the same domain rules, so a change to one usually needs the same change to the other.
5. Add a row to the Services table above.
6. Teach the maintainer the new service: `python -m agents.maintainer.learn -s <service>`.

## Keeping it working

APIs change, and skills and servers break quietly. `agents/maintainer/` checks the whole toolkit and helps fix it:

- **check** (deterministic, offline in replay mode): MCP contract, skill code blocks, response shapes, eval answers, built-in probes. Each service gets GREEN, STALE or BROKEN.
- **learn** and **repair** use `copilot -p` by default, or any CLI agent via `MT_AGENT_CMD`. A repair only counts if the gate passes: no new failures anywhere, and no edits to fixtures or the checker itself. It then opens a draft PR.
- A GitHub Action runs the check every night, and the app shows the result as a health table.

```bash
uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python -m agents.maintainer.check --mode replay
```

See [agents/maintainer/README.md](agents/maintainer/README.md) for details and the demo.

The app has a browser terminal for it at `/terminal` (localhost only; `STOLT_TERMINAL=0` turns it off). It runs a fixed list of maintainer commands and streams the output.

## Explorer: one gene, every service

`agents/explorer/` asks 7 SciLifeLab services about one gene at the same time, over MCP, and draws the answers as one page: tissues, protein shape, partner network, Swedish data, papers and a short briefing that cites each fact. It takes about 20 s. See [agents/explorer/README.md](agents/explorer/README.md).

```bash
uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python app/server.py   # then open /explorer?gene=ACE2
```

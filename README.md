# stolt: SciLifeLab AgentToolKit

AI agents built on open-weight or frontier models are already good at reasoning. What they lack is access to specific, high-quality data and the know-how to use it. Sweden has that data through SciLifeLab. This repo gives agents a **toolkit** for reaching it.

Each SciLifeLab service ships as two pieces that cover the same API. Use either one, or both together:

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
```

## Using a skill
(instruction comes later)

## Using an MCP server
(instruction comes later)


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

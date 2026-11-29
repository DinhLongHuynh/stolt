# stolt: SciLifeLab AgentToolKit

Agents such as Claude Code, Codex, Gemini CLI and open-weight models are already good at
reasoning. What they lack is access to specific, high-quality data and the know-how to use it.
Sweden has that data through SciLifeLab. This repo gives existing agents a **toolkit** instead
of building yet another agent.

Each SciLifeLab service gets two pieces:

| Piece | Folder | Role | Analogy |
|---|---|---|---|
| **MCP server** | `MCP/<service>/` | Lets any agent call the service's API as tools | the plug |
| **Skill** | `skills/<service>/` | When to use the service, which IDs it takes, how to call it, its pitfalls, how to report results | the manual |

The two are **independent**. A Skill works without its MCP server, and an MCP server works
without its Skill. Use either one alone, or both together.

## Services

| Service | Provider | What it answers | Skill | MCP | Status |
|---|---|---|---|---|---|
| [SweFreq](https://swefreq.nbis.se) | NBIS / SciLifeLab | How common is a variant in Swedes (SweGen, ACpop)? | [`skills/swefreq`](skills/swefreq/SKILL.md) | [`MCP/swefreq`](MCP/swefreq/README.md) | working demo |

More services will be added here.

## Layout

```
skills/<service>/          One Skill per service (Agent Skills format)
  SKILL.md                 When to use it, how to call the API, pitfalls, answer format
  references/              Longer material the agent reads on demand
MCP/<service>/             One MCP server per service
  README.md                Tools, how to run and register it
  server.py                Runs over stdio with `uv run`; declares its own dependencies
.mcp.json                  Registers this repo's MCP servers for Claude Code
.claude/skills/            Symlinks to skills/* so Claude Code finds them in this repo
```

## Using a Skill

- **Claude Code:** open `claude` in this repo, and every Skill under `.claude/skills/` is
  available. To use one elsewhere, copy `skills/<service>/` into that project's
  `.claude/skills/`, or into `~/.claude/skills/` for all projects.
- **claude.ai:** zip the folder (`cd skills && zip -r <service>.zip <service>`) and upload it
  under Settings → Capabilities → Skills. Then allow the service's domains under Settings →
  Capabilities. Each `SKILL.md` lists the domains it needs in its **Network** note. On Team
  and Enterprise plans an admin sets the domains.
- **Other agents** (Codex, Gemini CLI and others): the Skills follow the open Agent Skills
  format, a folder with a `SKILL.md` that has `name` and `description` frontmatter. Put
  the folder wherever that agent looks for skills.

## Using an MCP server

The servers need [`uv`](https://docs.astral.sh/uv/), which installs each server's
dependencies on first run.

- **Claude Code in this repo:** open `claude` and approve the servers listed in `.mcp.json`.
- **Elsewhere:**
  `claude mcp add <service> -- uv run --quiet /abs/path/to/MCP/<service>/server.py`
- **Any other MCP client:** run the same command over stdio.

See each server's README for its tools.

## Adding a service

1. **Skill** in `skills/<service>/`:
   - A `description` that says *when* to use the service, since agents choose Skills by it.
   - The API calls written out (URLs, parameters, which response fields matter), so the
     agent can call the service directly with no helper code.
   - The pitfalls an expert knows and an agent doesn't: identifiers, genome build,
     coordinates, units, quirks in the data.
   - An answer format that cites the source (dataset, release) and states the scope of use.
   - A **Network** note listing every domain the Skill calls.
   - Keep `SKILL.md` short, and put long material in `references/`.
2. **MCP server** in `MCP/<service>/`: a self-contained `server.py` with its own API client.
   Don't import from `skills/`. Every result should carry its provenance (dataset, release).
   Add it to `.mcp.json`.
3. **Wire it up:** symlink the Skill into `.claude/skills/`
   (`ln -s ../../skills/<service> .claude/skills/<service>`) and add a row to the Services
   table.
4. **Test it:** write a few questions with known answers that hit the pitfalls, then run
   them through more than one agent or model, using the Skill alone and the MCP server
   alone.

## Example: why a Skill matters

SweFreq's API is easy to call and easy to misuse. Without the Skill, an agent will typically:

- query with GRCh38 coordinates, though SweFreq uses GRCh37 (TP53 rs1042522 lands in DNAH2);
- report the homozygote field as a count of people, though it counts alleles;
- miss CFTR F508del because SweFreq stores it under a different rsID.

The Skill turns these into rules the agent follows. Ask Claude Code in this repo:

> How common is TP53 rs1042522 in Sweden, and does it differ between SweGen and northern
> Sweden (ACpop)?

Expected answer: SweGen 0.7545 (1,509/2,000 alleles), ACpop 0.67 (402/600). The cohorts
differ (rough test, p ≈ 4×10⁻⁵). The answer should cite releases and GRCh37.

## Data and terms

Each service's data stays with its provider and is used under that provider's terms. Skills
and servers here only read public endpoints. Citations are in each Skill.

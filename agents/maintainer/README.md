# STOLT maintainer

One maintainer for the whole toolkit. It keeps **every** MCP server and skill in this repo working as
upstream APIs change — services don't need to ship anything special for it.

```
discover → learn → check → repair → gate → draft PR
```

| Step | LLM? | What it does |
|---|---|---|
| **discover** | no | Finds every `MCP/<svc>` + `skills/<svc>` + `eval/<svc>.csv`; lists tools via MCP; hashes it all |
| **learn** | yes (`copilot -p`) | New or changed service → writes a few representative tool calls and turns each eval row into a deterministic assertion; records responses (fixtures) and their *shape* (keys and types, not values) |
| **check** | no | Contract, skill, shape and eval layers → `GREEN` / `STALE` / `BROKEN` / `UNREACHABLE` per service |
| **repair** | yes (`copilot -p`) | Failing findings + evidence, grouped by target (code / skill / eval / baseline) → one agent run per target in ONE throwaway worktree, gated once |
| **gate** | no | Accepts a patch only if every failing check comes back **ok** (vanished/skipped = not fixed), **nothing else in the toolkit broke**, replay data is unchanged and only allowed files were touched. The after-check runs the referee from the original checkout (`MT_TOOLKIT_ROOT` = worktree) |

## What it catches

| Drift | Example | Layer | Status | Repair target |
|---|---|---|---|---|
| Schema / shape | Upstream renames `published_date` | shape | BROKEN | server/client code |
| Data | 581 → 640 items, answer is out of date | eval | STALE | eval answer |
| Toolkit | Tool renamed, SKILL.md still names it; code block fails | skill, contract | BROKEN | SKILL.md / re-learn |
| Outage | API down, rate limited | any (live) | UNREACHABLE | none, report only |

Shape checks ignore values, so growing data never raises a false schema alarm.

## Use

```bash
uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python -m agents.maintainer.learn                 # learn new/changed services
uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python -m agents.maintainer.check                 # live check, whole toolkit
uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python -m agents.maintainer.check --mode replay   # offline, deterministic
uv run --python 3.12 --with "fastmcp>=4.2.6,<5" python -m agents.maintainer.repair -s <svc>       # dry run: patch + gate verdict
```

`--mode record|replay|live`: replay uses `agents/maintainer/fixtures/` and never touches the network.
`--drift <case>` (replay only) injects an upstream change from `agents/maintainer/drift/<svc>/<case>.json` — used by
`agents/maintainer/demo.sh` to show red → repair → green.

## Choosing the agent

learn and repair run `copilot -p` by default. To use another CLI agent, set `MT_AGENT_CMD` to a command
template. `{prompt}` is replaced by the prompt as one argument (no shell is used); `{log}` is the transcript
path. Without `{log}`, the agent's output is saved as the transcript.

```bash
MT_AGENT_CMD='claude -p {prompt} --dangerously-skip-permissions'
MT_AGENT_CMD='codex exec {prompt}'
```

Exit code: `0` green, `1` stale/unreachable, `2` broken — easy to run on a schedule (CI cron).

## Safety

- Repairs are **dry-run by default**. `--pr` opens a **draft** PR; never merged automatically.
- The gate rejects patches that edit fixtures, drift cases or baselines when the diagnosis was "code".
- Agents only run in throwaway git worktrees.

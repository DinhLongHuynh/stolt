# Agent brief: STOLT maintainer — coverage & ops

Hand this file to your coding agent as its first instruction. It contains everything needed to do the four
"ops" tasks (fork issues #1–#4 on `squliyev/stolt`) without rediscovering the codebase.

## 1. Context (read once)

STOLT = *SciLifeLab Agent ToolKit*: one MCP server (`MCP/<svc>/server.py`) + one Agent Skill
(`skills/<svc>/SKILL.md`) per SciLifeLab service, optional eval questions in `eval/<svc>.csv`.
The **maintainer** (`maintainer/`) keeps every service in the toolkit working as upstream APIs change:

```
discover → learn (AI, rare) → check (no AI, every run) → repair (AI) → gate (no AI) → draft PR
```

- **check** layers: `contract` (server/skill conventions), `skill` (SKILL.md tool names + code blocks run),
  `shape` (learned tool calls: response keys/types vs baseline), `eval` (learned eval assertions, ±2 %),
  `builtin` (optional service self-tests).
- Status per service: `GREEN` · `STALE` (data drift / out of date / not learned) · `BROKEN` (schema or code
  broke) · `UNREACHABLE` (upstream down / rate-limited — never repaired).
- Modes: `--mode live` (real APIs), `--mode record` (live + save fixtures), `--mode replay` (fixtures only,
  offline, deterministic). Fixtures: `maintainer/fixtures/<svc>/`. Baselines: `maintainer/baselines/<svc>/`.
- Exit codes: `0` GREEN · `1` STALE/UNREACHABLE · `2` BROKEN · `3` usage error.
- Full design: `maintainer/README.md`.

## 2. Setup

```bash
git clone https://github.com/squliyev/stolt && cd stolt
git checkout maintainer && git checkout -b maintainer-ops
uv run --with "fastmcp>=3.0" python -m maintainer.check --mode replay      # ~10 s, offline
```
Expected today: 8 services GREEN; `bioimage-model-zoo`, `metabolic-atlas`, `scilifelab-serve`, `funcoup`
STALE ("not learned yet"; the first three also STALE on contract/`__main__ transport`, a real finding).

Every command runs from the repo root with `uv run --with "fastmcp>=3.0" python -m maintainer.<cmd>`.
`learn` and `repair` need the GitHub Copilot CLI (`copilot` on PATH, logged in).

## 3. Rules (hard)

- Work on `maintainer-ops`; open PRs into **`maintainer`** (not `main`).
- Do **not** edit: `maintainer/core.py`, `check.py`, `gate.py`, `repair.py`, `net.py`, `mcp.py`,
  `learn.py`, `maintainer/layers/**`, `maintainer/drift/**`, or anything under `MCP/` / `skills/` (other teams'
  code). Need a change there? Ask @squliyev in the PR.
- Never commit secrets or `.env`. No new Python dependencies beyond stdlib + `fastmcp`.
- Be gentle with live APIs (Figshare returns 403 after ~250 fast requests): record once, iterate in replay.
- Before every PR: `python -m maintainer.check --mode replay` → GREEN, or every non-GREEN explained in the PR.
- Keep fixtures small (whole folder is ~9 MB today); prefer calls with small page sizes.

## 4. Tasks

### Task 1 — Learn the 4 new services (fork issue #1)
```bash
uv run --with "fastmcp>=3.0" python -m maintainer.learn -s metabolic-atlas
uv run --with "fastmcp>=3.0" python -m maintainer.learn -s bioimage-model-zoo
uv run --with "fastmcp>=3.0" python -m maintainer.learn -s scilifelab-serve
uv run --with "fastmcp>=3.0" python -m maintainer.learn -s funcoup          # funcoup.org was down on 1 Dec
```
- learn runs a `copilot -p` agent (1–2 min) that writes `baselines/<svc>/calls.json` (2–5 cheap tool calls)
  and `eval.json` (one assertion per eval CSV row), then records fixtures, shapes and `skill_blocks.json`,
  then re-checks in replay. **All-or-nothing**: on any failure it keeps the old baseline, saves the agent output
  as `*.rejected.json` and exits non-zero — read the printed reason, fix (usually: a call too big/slow, or an
  assertion that is too strict), re-run. `--no-agent` re-records an existing calls.json/eval.json without AI.
- If a service is down: leave it unlearned (STALE) and say so in the PR; don't fake a baseline.
- **Done when** `check --mode replay -s <svc>` is GREEN except the known contract `__main__ transport` STALE,
  and fixtures for each new service are < ~1 MB (`du -sh maintainer/fixtures/<svc>`).
- Commit only `maintainer/baselines/<svc>/` and `maintainer/fixtures/<svc>/`.

### Task 2 — Nightly live check, GitHub Action (fork issue #2)
Create `.github/workflows/maintainer.yml`:
- triggers: `schedule: cron "0 2 * * *"` + `workflow_dispatch`
- steps: checkout → `astral-sh/setup-uv` → `uv run --with "fastmcp>=3.0" python -m maintainer.check --mode live --json maintainer/report/latest.json`
  (capture exit code; don't let `set -e` stop the remaining steps)
- write the table output to `$GITHUB_STEP_SUMMARY`; upload `maintainer/report/latest.json` as an artifact
- exit 2 (BROKEN) → job fails; exit 1 (STALE/UNREACHABLE) → `::warning::` and job passes; exit 3 → fail
- optional stretch: on BROKEN, create or update ONE issue titled "maintainer: nightly check BROKEN" with
  the table (use `gh issue` with `GITHUB_TOKEN`, `permissions: issues: write`); close it when GREEN
- no secrets, no AI, no repair in CI.
- **Done when** a manual `workflow_dispatch` run on the fork shows the table in the summary and the artifact.

### Task 3 — Status page in `app/` (fork issue #3)
`app/server.py` is a stdlib `http.server` catalogue (routes in `do_GET`: `/`, `/api/catalog`, `/healthz`,
`/files/…`; `index.html` renders the catalogue). Add:
- `GET /api/maintainer` → contents of the report JSON, or `{"status": "no report yet"}` if missing.
  Path: env `MAINTAINER_REPORT`, default `<ROOT>/maintainer/report/latest.json`. Note the `Dockerfile` copies only
  `app/ skills/ MCP/`, so in Docker the file is normally absent → must degrade gracefully.
- a small "Toolkit health" section in `index.html`: table service · status (coloured GREEN/STALE/BROKEN/
  UNREACHABLE) · first 1–2 non-ok findings (`layer/check: detail`) · `checked_at`.
- Report format (from `check --json`): `{"checked_at", "mode", "drift", "overall", "services": {svc: label},
  "findings": [{"service","layer","check","status","detail","evidence","seconds"}]}`; finding `status` is
  lowercase `ok|skip|unreachable|stale|broken`, service labels are uppercase.
- Match the existing code style (stdlib only, no build step). **Done when** the page shows the table with a
  real report and shows "no report yet" without one.

### Task 4 — Report real findings to service owners (fork issue #4)
- Run `check --mode live` (once) and list every non-GREEN finding that is about a *service* (not about
  "not learned yet" or an outage).
- Known: `bioimage-model-zoo`, `metabolic-atlas`, `scilifelab-serve` hard-code `transport="streamable-http"`
  instead of reading `MCP_TRANSPORT` (README "Adding a service" convention) → contract STALE.
- Draft one issue per owning team (title, the maintainer output, the README rule, a one-line fix suggestion) in
  `maintainer/docs/findings-draft.md`. **Do not post** on `DinhLongHuynh/stolt` — @squliyev decides with Long.

## 5. Useful commands

```bash
python -m maintainer.check -s <svc> --mode replay --layers contract,skill   # subset of layers
python -m maintainer.check --mode replay --json /tmp/r.json                   # full JSON report
python -m maintainer.drift                                                    # list drift cases
python -m maintainer.check -s data-repository --mode replay --drift rename-published-date   # demo: BROKEN
python -m unittest discover -s maintainer/tests                               # unit tests
```
(prefix each with `uv run --with "fastmcp>=3.0"`.)

## 6. Gotchas

- Testing offline with a dead proxy also blocks `uv` from PyPI → set `UV_OFFLINE=1` too.
- A finding saying "toolkit changed since learn" or "eval row changed since learn" means re-run `learn -s <svc>`.
- `check` never writes into `MCP/` or `skills/`; if you see `__pycache__` there, delete it, don't commit it.
- Commit style: plain messages, prefix `maintainer:`; no AI co-author trailers.

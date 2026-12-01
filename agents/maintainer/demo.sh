#!/usr/bin/env bash
# STOLT maintainer demo (replay mode: no network, deterministic).
#   1 check data-repository                       -> GREEN
#   2 same with upstream schema drift             -> BROKEN (shape: client code; skill: SKILL.md example)
#   3 ONE repair run: groups findings by target (code, skill, ...), one agent run per target in the
#     same worktree, ONE gate over all of them      -> accept + diff (dry run, branch kept)
#   4 re-check on the fix branch with the drift    -> GREEN (and without drift: still GREEN)
#   5 data drift (--drift more-items)              -> STALE -> repair -> eval row updated   [DEMO_DATA=1]
# Usage: agents/maintainer/demo.sh [--no-agent]   (--no-agent stops after step 2)
# Clean up afterwards with agents/maintainer/reset.sh.
set -uo pipefail
cd "$(dirname "$0")/../.."
SVC=${SVC:-data-repository}
SCHEMA=${SCHEMA_DRIFT:-rename-published-date}
DATA=${DATA_DRIFT:-more-items}
if command -v uv >/dev/null 2>&1; then PY=(uv run -q --python 3.12 --with "fastmcp>=4.2.6,<5" python); else PY=(python3); fi
if [ -t 1 ]; then B=$'\e[1m'; G=$'\e[32m'; R=$'\e[31m'; Y=$'\e[33m'; N=$'\e[0m'; else B= G= R= Y= N=; fi
step() { printf '\n%s== %s ==%s\n' "$B" "$*" "$N"; }
run() { printf '%s$ %s%s\n' "$Y" "$*" "$N"; "$@"; }
# MT_FAKE_CHECK (tests only) swaps in a stand-in checker, same CLI as maintainer.check
if [ -n "${MT_FAKE_CHECK:-}" ]; then read -r -a CHECK <<<"$MT_FAKE_CHECK"; else CHECK=("${PY[@]}" -m agents.maintainer.check); fi
latest_report() { ls -t agents/maintainer/report/repair-"$SVC"-*[0-9].json 2>/dev/null | head -1; }

step "1. check $SVC (replay)  -> expect GREEN"
run "${CHECK[@]}" -s "$SVC" --mode replay
echo "exit $?"

step "2. upstream schema drift '$SCHEMA'  -> expect BROKEN"
"${PY[@]}" -m agents.maintainer.drift -s "$SVC"
run "${CHECK[@]}" -s "$SVC" --mode replay --drift "$SCHEMA"
rc=$?; echo "exit $rc"
[ "$rc" -eq 2 ] || printf '%swarning: expected BROKEN (exit 2); are baselines/fixtures for %s in place?%s\n' "$R" "$SVC" "$N"
[ "${1:-}" = "--no-agent" ] && exit 0

step "3. ONE repair run for $SVC: every failing target fixed in one throwaway worktree, one gate (dry run)"
run "${PY[@]}" -m agents.maintainer.repair -s "$SVC" --mode replay --drift "$SCHEMA" --keep
rc=$?
REP=$(latest_report)
if [ "$rc" -ne 0 ] || [ -z "$REP" ]; then printf '%srepair did not get accepted (exit %s); see %s%s\n' "$R" "$rc" "$REP" "$N"; exit "$rc"; fi
WT=$("${PY[@]}" -c "import json,sys; print(json.load(open(sys.argv[1]))['worktree'])" "$REP")
BR=$("${PY[@]}" -c "import json,sys; print(json.load(open(sys.argv[1]))['branch'])" "$REP")
TG=$("${PY[@]}" -c "import json,sys; print(json.load(open(sys.argv[1]))['target'])" "$REP")
printf '%sgate: accept (targets %s) -> branch %s%s\n' "$G" "$TG" "$BR" "$N"
git --no-pager log -1 --format='%s%n%b' "$BR"

step "4. re-check on the fix branch with the same drift  -> expect GREEN"
(cd "$WT" && run "${CHECK[@]}" -s "$SVC" --mode replay --drift "$SCHEMA"; echo "exit $?")
step "   ... and without drift (backward compatible)  -> expect GREEN"
(cd "$WT" && run "${CHECK[@]}" -s "$SVC" --mode replay; echo "exit $?")

if [ "${DEMO_DATA:-0}" = "1" ]; then
  step "5. data drift '$DATA'  -> expect STALE, then repair the eval row"
  run "${CHECK[@]}" -s "$SVC" --mode replay --drift "$DATA"
  run "${PY[@]}" -m agents.maintainer.repair -s "$SVC" --mode replay --drift "$DATA"
fi
step "done. agents/maintainer/reset.sh removes the fix branches/worktrees and reports."

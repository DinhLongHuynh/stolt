#!/usr/bin/env bash
# Undo demo side effects: maintainer-fix/* branches + their worktrees, and repair/check reports.
set -uo pipefail
cd "$(dirname "$0")/../.."
git worktree list --porcelain | awk '/^worktree /{wt=$2} /^branch refs\/heads\/maintainer-fix\//{print wt}' |
  while read -r wt; do echo "remove worktree $wt"; git worktree remove --force "$wt"; done
git worktree prune
git for-each-ref --format='%(refname:short)' 'refs/heads/maintainer-fix/*' |
  while read -r br; do echo "delete branch $br"; git branch -D "$br" >/dev/null; done
rm -f agents/maintainer/report/repair-*.json agents/maintainer/report/repair-*.md
rmdir "$(dirname "$PWD")/.stolt-maintainer-wt" 2>/dev/null || true
echo "reset done"

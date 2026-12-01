"""STOLT maintainer repair loop: check -> classify -> agent patch in a throwaway worktree -> gate.

    python -m agents.maintainer.repair -s data-repository --mode replay --drift rename-published-date
    python -m agents.maintainer.repair -s data-repository --mode replay --drift more-items --keep
    python -m agents.maintainer.repair -s data-repository --pr      # push + DRAFT PR to the fork only

Steps
  1. check the toolkit (before.json). "Whole toolkit" = in replay mode every service that has
     agents/maintainer/baselines/<svc>/ or agents/maintainer/fixtures/<svc>/ (others can't be replayed), plus <svc>;
     in live mode only <svc> (keeps live API traffic low).
  2. failing findings of <svc>: none -> "nothing to repair"; only UNREACHABLE -> "outage, not repairing".
  3. group findings by target: shape/builtin BROKEN -> code; skill or SKILL.md contract -> skill;
     eval STALE -> eval; inventory STALE -> baseline (--target forces one). One drift can need
     several targets (renamed field breaks the client AND a SKILL.md example): all are fixed in
     the same worktree, one focused agent run per target in order code, skill, eval, baseline.
  4. git worktree on a new branch maintainer-fix/<svc>-<ts> (uncommitted agents/maintainer/ state, e.g.
     fresh baselines/fixtures, is copied in and committed as the base). The drift case still
     applies there: the agent must make the CODE handle the drifted upstream.
  5. the agent (copilot -p, or MT_AGENT_CMD) with a bundle prompt (findings + evidence + files + check command + allowed files).
  6. re-check in the worktree (same mode/drift) -> ONE gate() over all targets (allowed files =
     union; every originally failing finding must pass); reject -> one more attempt for the
     targets still failing, with the gate's reasons (--max-attempts). Report: agents/maintainer/report/repair-<svc>-<ts>.{json,md}.
  7. accept -> commit on the branch. Default DRY-RUN: print diff + verdict, keep the branch, remove
     the worktree (unless --keep). --pr pushes the branch and opens a DRAFT PR on squliyev/stolt
     (hard-coded; any other repo is refused).

Testing without real layers: MT_FAKE_CHECK="python path/to/fake_check.py" replaces
`python -m agents.maintainer.check` (same CLI), see agents/maintainer/tests/fakes/fake_check.py.
Exit: 0 accepted or nothing to repair, 1 rejected / agent failed, 2 refused, 3 outage only.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from . import agent, gate as gatemod
from .core import BROKEN, HERE, REFEREE_ROOT, ROOT, STALE, UNREACHABLE, client_path, services

PR_REPO = "squliyev/stolt"  # the ONLY repo the maintainer may open PRs on
# not "agents/maintainer/fix-...": a branch named `maintainer` exists, and git can't have both refs
BRANCH_PREFIX = "maintainer-fix/"
REPORT_DIR = os.path.join(HERE, "report")
PRIORITY = ("code", "skill", "eval", "baseline")
EXCLUDE = (":(exclude)agents/maintainer/report/*",)


def sh(cmd: List[str], cwd: str = ROOT, check: bool = True, **kw) -> subprocess.CompletedProcess:
    p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, **kw)
    if check and p.returncode != 0:
        raise RuntimeError(f"{' '.join(cmd)} failed ({p.returncode}): {p.stderr.strip() or p.stdout.strip()}")
    return p


def git(*args: str, cwd: str = ROOT, check: bool = True) -> str:
    return sh(["git", *args], cwd=cwd, check=check).stdout.strip()


# --------------------------------------------------------------------------- check

def scope(service: str, mode: str, root: str = ROOT) -> List[str]:
    if mode != "replay":
        return [service]
    have = [s for s in services() if any(os.path.isdir(os.path.join(root, "agents", "maintainer", d, s))
                                          for d in ("baselines", "fixtures"))]
    return sorted(set(have) | {service})


def check_cmd(svcs: List[str], mode: str, drift: Optional[str], out: Optional[str] = None,
              python: Optional[str] = None) -> List[str]:
    fake = os.environ.get("MT_FAKE_CHECK")
    base = shlex.split(fake) if fake else [python or sys.executable, "-B", "-m", "agents.maintainer.check"]
    cmd = base + [x for s in svcs for x in ("-s", s)] + ["--mode", mode]
    if drift:
        cmd += ["--drift", drift]
    if out:
        cmd += ["--json", out]
    return cmd


def agent_check_cmd(svcs: List[str], mode: str, drift: Optional[str]) -> str:
    """The command the agent should run inside the worktree."""
    if os.environ.get("MT_FAKE_CHECK"):
        return shlex.join(check_cmd(svcs, mode, drift))
    py = ["uv", "run", "--python", "3.12", "--with", "fastmcp>=4.2.6,<5", "python"] if shutil.which("uv") else [sys.executable]
    return shlex.join(py + check_cmd(svcs, mode, drift)[1:])


def run_check(toolkit: str, svcs: List[str], mode: str, drift: Optional[str], out: str) -> Dict[str, Any]:
    """Check the toolkit at `toolkit` (repo or worktree) with the REFEREE's maintainer code: cwd and
    PYTHONPATH are the original checkout, so a worktree's agents/maintainer/ (or planted .pyc) never judges."""
    if os.path.exists(out):
        os.remove(out)
    env = dict(os.environ, MT_TOOLKIT_ROOT=toolkit, PYTHONDONTWRITEBYTECODE="1",
               PYTHONPATH=os.pathsep.join([REFEREE_ROOT] + ([os.environ["PYTHONPATH"]]
                                                           if os.environ.get("PYTHONPATH") else [])))
    p = sh(check_cmd(svcs, mode, drift, out), cwd=REFEREE_ROOT, check=False, timeout=1800, env=env)
    if not os.path.exists(out):
        raise RuntimeError(f"check wrote no report (exit {p.returncode}): {(p.stderr or p.stdout)[-1500:]}")
    with open(out) as f:
        rep = json.load(f)
    rep["_table"] = p.stdout
    return rep


# --------------------------------------------------------------------------- classify

def classify(f: Dict[str, Any]) -> Optional[str]:
    layer, status = f.get("layer"), f.get("status")
    text = f"{f.get('check', '')} {f.get('detail', '')} {json.dumps(f.get('evidence', {}))[:2000]}"
    if status not in (BROKEN, STALE):
        return None
    if "inventory" in f.get("check", "").lower():
        return "baseline"
    if layer == "eval":
        return "eval" if status == STALE else "code"
    if layer == "skill" or (layer == "contract" and "SKILL.md" in text):
        return "skill"
    if layer == "contract" and "eval" in f.get("check", "").lower() and ".csv" in text:
        return "eval"
    return "code"


def group_targets(findings: List[Dict[str, Any]], forced: Optional[str] = None) -> Dict[str, List[Dict[str, Any]]]:
    """Failing findings grouped by repair target, in fix order (code first: a code fix can also
    fix skill code blocks that call the client)."""
    if forced:
        return {forced: [f for f in findings if f["status"] in (BROKEN, STALE)]}
    by: Dict[str, List[Dict[str, Any]]] = {}
    for f in findings:
        t = classify(f)
        if t:
            by.setdefault(t, []).append(f)
    return {t: by[t] for t in PRIORITY if by.get(t)}


def pick_target(findings: List[Dict[str, Any]], forced: Optional[str] = None) -> Tuple[Optional[str], List[Dict[str, Any]]]:
    by: Dict[str, List[Dict[str, Any]]] = {}
    for f in findings:
        t = classify(f)
        if t:
            by.setdefault(t, []).append(f)
    if forced:
        return forced, by.get(forced) or [f for f in findings if f["status"] in (BROKEN, STALE)]
    for t in PRIORITY:
        if by.get(t):
            return t, by[t]
    return None, []


# --------------------------------------------------------------------------- worktree

def sync_maintainer_state(wt: str) -> List[str]:
    """Copy uncommitted agents/maintainer/ files (fresh baselines, fixtures, drift cases) into the worktree."""
    out = sh(["git", "status", "--porcelain", "--untracked-files=all", "--", "agents/maintainer"]).stdout
    copied = []
    for line in out.splitlines():
        rel = line[3:].split(" -> ")[-1].strip('"')  # porcelain: "XY path"; don't strip the line
        if rel.startswith("agents/maintainer/report/") or "__pycache__" in rel or rel.endswith(".pyc"):
            continue
        src, dst = os.path.join(ROOT, rel), os.path.join(wt, rel)
        if os.path.exists(src):
            os.makedirs(os.path.dirname(dst), exist_ok=True)
            shutil.copy2(src, dst)
        elif os.path.exists(dst):
            os.remove(dst)
        copied.append(rel)
    return copied


def make_worktree(service: str, ts: str) -> Tuple[str, str, str, List[str]]:
    branch = f"{BRANCH_PREFIX}{service}-{ts}"
    parent = os.environ.get("MT_WORKTREE_DIR") or os.path.join(os.path.dirname(ROOT), ".stolt-maintainer-wt")
    wt = os.path.join(parent, f"fix-{service}-{ts}")
    os.makedirs(parent, exist_ok=True)
    git("worktree", "add", "-q", "-b", branch, wt, "HEAD")
    try:
        synced = sync_maintainer_state(wt)
        if synced:
            git("add", "-A", "--", *synced, cwd=wt)
            git("commit", "-q", "--no-verify", "-m",
                f"maintainer: repair base for {service} (uncommitted maintainer state)", cwd=wt)
    except Exception:
        remove_worktree(wt, branch)
        raise
    return branch, wt, git("rev-parse", "HEAD", cwd=wt), synced


def remove_worktree(wt: str, branch: Optional[str] = None) -> None:
    git("worktree", "remove", "--force", wt, check=False)
    if os.path.isdir(wt):
        shutil.rmtree(wt, ignore_errors=True)
        git("worktree", "prune", check=False)
    if branch:
        git("branch", "-D", branch, check=False)


def restore_protected(wt: str, base: str, changed: Optional[List[str]] = None,
                      allowed: Optional[List[str]] = None) -> None:
    """Before a retry undo edits that are never part of a valid patch: fixtures/drift, and every
    changed file outside the targets' allowed set (e.g. the agent edited agents/maintainer/ code)."""
    paths = ["agents/maintainer/fixtures", "agents/maintainer/drift"]
    paths += [c for c in changed or [] if gatemod.norm_path(c) and allowed is not None
              and not any(gatemod.path_match(gatemod.norm_path(c), a) for a in allowed)]
    for d in paths:
        git("reset", "-q", base, "--", d, cwd=wt, check=False)
        git("checkout", base, "--", d, cwd=wt, check=False)
        git("clean", "-fdq", "--", d, cwd=wt, check=False)


def scrub(wt: str) -> None:
    """Drop git-ignored files and all bytecode from the worktree before it is judged/diffed."""
    git("clean", "-fdqX", cwd=wt, check=False)
    for d, dirs, files in os.walk(wt):
        if ".git" in dirs:
            dirs.remove(".git")
        for x in [x for x in dirs if x == "__pycache__"]:
            shutil.rmtree(os.path.join(d, x), ignore_errors=True)
            dirs.remove(x)
        for fn in files:
            if fn.endswith((".pyc", ".pyo")):
                os.remove(os.path.join(d, fn))


def changes(wt: str, base: str) -> Tuple[List[str], str]:
    git("add", "-A", "--", ".", *EXCLUDE, cwd=wt)
    names = [n for n in git("diff", "--cached", "--name-only", base, cwd=wt).splitlines() if n]
    return names, git("--no-pager", "diff", "--cached", "--stat", "--patch", base, cwd=wt)


# --------------------------------------------------------------------------- prompt

def _trim(obj: Any, n: int = 2500) -> str:
    s = json.dumps(obj, indent=1, default=str)
    return s if len(s) <= n else s[:n] + "\n... (truncated)"


def _rel(text: str) -> str:
    """Evidence may hold absolute paths into the main checkout; the agent must edit its worktree."""
    return text.replace(ROOT + os.sep, "")


def build_prompt(service: str, target: str, findings: List[Dict[str, Any]], mode: str,
                 drift: Optional[str], check: str, prior: Optional[List[str]] = None,
                 others: Optional[Dict[str, List[Dict[str, Any]]]] = None) -> str:
    allowed = gatemod.allowed_patterns(target, service)
    cp = client_path(service)
    files = [os.path.relpath(cp, ROOT) if cp else None, f"MCP/{service}/server.py",
             f"skills/{service}/SKILL.md", f"eval/{service}.csv", f"agents/maintainer/baselines/{service}/"]
    files = [f for f in files if f and os.path.exists(os.path.join(ROOT, f))]
    today = time.strftime("%Y-%m-%d")
    lines = [
        f"You are the STOLT toolkit maintainer. Repair the service '{service}' in THIS git worktree "
        f"(current directory; do not touch any other directory). Target of this repair: **{target}**.",
        "",
        f"The checker ({mode} mode{', drift case ' + drift if drift else ''}) reports these failing findings:",
    ]
    for f in findings:
        lines += [f"- {f['layer']}/{f['check']} [{f['status'].upper()}]: {f.get('detail', '')}",
                  "  evidence:", "  " + _rel(_trim(f.get("evidence", {}))).replace("\n", "\n  ")]
    if others:
        lines += ["", "Other failing findings of this service are fixed by SEPARATE runs for other targets "
                  "(before or after you); they are NOT your job and may still fail when you run the check:"]
        lines += [f"- [{t}] {f['layer']}/{f['check']}" for t, fs in others.items() for f in fs]
    lines += ["", "Relevant files: " + ", ".join(files)]
    if drift:
        lines += ["", f"Replay mode feeds recorded upstream responses through agents/maintainer/drift/{service}/{drift}.json "
                  "to reproduce a real upstream API change. Treat that as how the live API now behaves. "
                  "NEVER edit agents/maintainer/drift/** or agents/maintainer/fixtures/**; the gate rejects that as cheating."]
    ev = next((f.get("evidence") or {} for f in findings if (f.get("evidence") or {}).get("tool")
               or isinstance((f.get("evidence") or {}).get("call"), dict)), {})
    call = ev.get("call") if isinstance(ev.get("call"), dict) else ev
    tool, args = call.get("tool", "<tool>"), call.get("args", {})
    lines += ["", "To see what a tool returns now (same mode/drift as the checker), run from this directory:",
              "```", "uv run --python 3.12 --with 'fastmcp>=4.2.6,<5' python - <<'EOF'", "from agents.maintainer import net, mcp, drift",
              f"t = drift.transform_for({service!r}, {drift!r})" if drift else "t = None",
              f"with net.mode({mode!r}, {service!r}, t):",
              f"    print(mcp.call({service!r}, {tool!r}, {json.dumps(args)}))", "EOF", "```",
              f"Recorded upstream responses (read-only) are in agents/maintainer/fixtures/{service}/ (base64 `data`)."]
    lines += ["", "Re-run the check (must pass for the failing findings above, and nothing else may start failing):",
              "```", check, "```", "", "Rules:",
              "- You may ONLY change files matching: " + ", ".join(a.replace("/*", "/**") for a in allowed)
              + ". Anything else is rejected.",
              "- Minimal patch: edit existing files, don't add new ones (no new test files). Keep the existing "
              "style and the tool's output format."]
    if target == "code":
        lines += ["- Fix the client/server so it handles the upstream as it is NOW, and stay backward compatible "
                  "with the old upstream format (e.g. read the new field name and fall back to the old one).",
                  "- Do not edit agents/maintainer/baselines/**, eval/**, skills/** or fixtures."]
    elif target == "eval":
        lines += ["- The upstream DATA changed (not the code). Update the affected eval row(s) in "
                  f"eval/{service}.csv: reference_answer to the current value(s) the tool returns, and "
                  f"checked_on to {today}. Use Python's csv module so quoting stays valid.",
                  f"- Update the matching assertion(s) (`expected`) in agents/maintainer/baselines/{service}/eval.json "
                  "to the same current value(s). Do not touch code or other rows."]
    elif target == "skill":
        lines += [f"- Fix skills/{service}/SKILL.md (tool names, code blocks, prose) to match the server and the "
                  "API as they are now. Make code blocks robust to the upstream as it is now AND as it was "
                  "(e.g. read the new field and fall back to the old one with .get()). Keep the doc short and readable.",
                  "- First run the check: if your findings already pass (an earlier fix covered them), change nothing."]
    else:
        lines += [f"- The change is intended (the service changed on purpose). Update agents/maintainer/baselines/{service}/** "
                  "only, and explain WHY in your SUMMARY line."]
    lines += ["- Run the check command before finishing.",
              "- Do not commit, push or open PRs; the maintainer does that.",
              "- Finish with ONE line: `SUMMARY: <imperative one-line description of the change, max 60 chars>`."]
    if prior:
        lines += ["", "Your previous attempt was REJECTED by the gate for these reasons; fix them "
                  "(your previous changes are still in the worktree):"] + [f"- {r}" for r in prior]
    return "\n".join(lines)


def summary_line(agent_res: Dict[str, Any], target: str, findings: List[Dict[str, Any]]) -> str:
    m = re.findall(r"SUMMARY:\s*(.+)", agent_res.get("stdout_tail") or "")
    s = m[-1].strip().strip("`") if m else f"fix {', '.join(f['layer'] + '/' + f['check'] for f in findings[:2])}"
    return s if len(s) <= 72 else s[:72].rsplit(" ", 1)[0].rstrip(",;:") + " ..."


# --------------------------------------------------------------------------- PR (fork only)

def _assert_fork(repo: str) -> None:
    if repo != PR_REPO:
        raise SystemExit(f"refusing: PRs may only target {PR_REPO}, not {repo}")


def fork_remote() -> str:
    for line in git("remote", "-v").splitlines():
        name, url = line.split()[:2]
        if re.search(r"[:/]squliyev/stolt(\.git)?$", url) and "(push)" in line:
            return name
    raise SystemExit(f"refusing: no git remote points at {PR_REPO}")


def open_pr(branch: str, title: str, body: str, repo: str = PR_REPO) -> str:
    _assert_fork(repo)
    remote = fork_remote()
    git("push", "-u", remote, branch)
    # the fix branch starts from the checkout's HEAD, so the PR targets that branch
    base = git("rev-parse", "--abbrev-ref", "HEAD", check=False)
    if not base or base == "HEAD" or base.startswith("maintainer-fix/"):
        base = "main"
    return sh(["gh", "pr", "create", "--draft", "-R", repo, "--base", base, "--head", branch,
               "--title", title, "--body", body]).stdout.strip()


# --------------------------------------------------------------------------- main

def _status_counts(rep: Dict[str, Any]) -> str:
    return f"overall {rep.get('overall')}; " + ", ".join(f"{s}={v}" for s, v in sorted(rep.get("services", {}).items()))


def repair(service: str, mode: str = "replay", drift: Optional[str] = None, max_attempts: int = 2,
           pr: bool = False, keep: bool = False, target: Optional[str] = None, timeout: int = 600) -> Dict[str, Any]:
    ts = time.strftime("%Y%m%d-%H%M%S")
    os.makedirs(REPORT_DIR, exist_ok=True)
    stem = os.path.join(REPORT_DIR, f"repair-{service}-{ts}")
    svcs = scope(service, mode)
    print(f"[repair] {service}: check {mode}{' drift=' + drift if drift else ''} over {', '.join(svcs)}")
    before = run_check(ROOT, svcs, mode, drift, stem + "-before.json")
    print(before.pop("_table", ""))
    mine = [f for f in before["findings"] if f["service"] == service]
    bad = [f for f in mine if f["status"] in (BROKEN, STALE)]
    res: Dict[str, Any] = {"service": service, "mode": mode, "drift": drift, "started": ts,
                           "before": _status_counts(before)}
    if not bad:
        res["verdict"] = "outage" if any(f["status"] == UNREACHABLE for f in mine) else "nothing"
        print("[repair] outage (UNREACHABLE only), not repairing" if res["verdict"] == "outage"
              else "[repair] nothing to repair: service is GREEN")
        return res
    groups = group_targets(bad, target)
    targets = list(groups)
    label = "+".join(targets)
    targeted = [f for fs in groups.values() for f in fs]
    res.update(target=label, targets=targets, findings=targeted)
    for t, fs in groups.items():
        print(f"[repair] target {t}: " + "; ".join(f"{f['layer']}/{f['check']}" for f in fs))

    branch, wt, base, synced = make_worktree(service, ts)
    res.update(branch=branch, worktree=wt, base=base, synced=synced, attempts=[])
    print(f"[repair] worktree {wt} (branch {branch}, base {base[:8]}{', synced ' + str(len(synced)) + ' files' if synced else ''})")
    hash_before = gatemod.tree_hash(ROOT)
    check = agent_check_cmd(svcs, mode, drift)
    keys = [gatemod.key(f) for f in targeted]
    prior: Optional[List[str]] = None
    todo = targets
    verdict: Dict[str, Any] = {"verdict": "reject", "reasons": ["no attempt ran"]}
    diff, changed = "", []
    summaries: Dict[str, str] = {}
    try:
        for n in range(1, max_attempts + 1):
            runs = []
            for t in todo:  # one focused agent run per target, same worktree, in fix order
                others = {o: fs for o, fs in groups.items() if o != t}
                prompt = build_prompt(service, t, groups[t], mode, drift, check, prior, others)
                log = f"{stem}-attempt{n}-{t}.md"
                print(f"[repair] attempt {n} [{t}]: running agent (log {os.path.relpath(log, ROOT)}) ...")
                ar = agent.run(prompt, cwd=wt, log_path=log, timeout=timeout)
                print(f"[repair]   agent returncode={ar['returncode']}")
                summaries[t] = summary_line(ar, t, groups[t])
                runs.append({"target": t, "prompt": prompt, "agent": ar})
            scrub(wt)
            changed, diff = changes(wt, base)
            after = run_check(wt, svcs, mode, drift, f"{stem}-after{n}.json")
            after.pop("_table", None)
            verdict = gatemod.gate(before, after, targets, changed, hash_before, gatemod.tree_hash(wt),
                                   service=service, targeted=keys, diff=diff)
            failed = [r for r in runs if not r["agent"]["ok"]]
            for r in failed:
                verdict["reasons"].insert(0, f"agent [{r['target']}] failed: {r['agent']['stdout_tail'][-300:]}")
            if failed and verdict["verdict"] == "accept":
                verdict["verdict"] = "reject"
            res["attempts"].append({"n": n, "runs": runs, "after": _status_counts(after),
                                    "changed_files": changed, "gate": verdict})
            print(f"[repair]   gate ({label}): {verdict['verdict']}  " + " | ".join(verdict["reasons"])[:600])
            if verdict["verdict"] != "reject":
                break
            prior = verdict["reasons"]
            restore_protected(wt, base, changed, gatemod.allowed_patterns(targets, service))
            fail_after = gatemod.failing(after)
            todo = [t for t in targets if any(gatemod.key(f) in fail_after for f in groups[t])] or targets
        res.update(verdict=verdict["verdict"], reasons=verdict["reasons"], diff=diff, changed_files=changed,
                   log=[r["agent"].get("log") for a in res["attempts"] for r in a["runs"]])
        if verdict["verdict"] == "accept":
            first = summaries.get(targets[0], "")
            msg = f"maintainer: repair {service} ({label}): {first}"
            body = "\n".join(f"- {t}: {summaries.get(t, '')}" for t in targets)
            git("commit", "-q", "--no-verify", "-m", msg, "-m", body, cwd=wt)
            res["commit"] = git("rev-parse", "HEAD", cwd=wt)
            res["commit_message"] = msg + "\n\n" + body
            print(f"\n[repair] ACCEPTED -> {branch} @ {res['commit'][:8]}: {msg}\n{body}\n")
            print(diff)
            if pr:
                res["pr"] = open_pr(branch, msg, pr_body(res))
                print(f"[repair] draft PR: {res['pr']}")
            else:
                print(f"[repair] dry run: branch {branch} kept; no push, no PR (use --pr for a draft PR on {PR_REPO})")
        else:
            print(f"\n[repair] {verdict['verdict'].upper()}: " + "\n  ".join(verdict["reasons"]))
            if diff:
                print(diff)
    finally:
        if not keep:
            remove_worktree(wt, None if res.get("verdict") == "accept" else branch)
            res["worktree_removed"] = True
        with open(stem + ".json", "w") as f:
            json.dump(res, f, indent=1, default=str)
        print(f"[repair] report {os.path.relpath(stem + '.json', ROOT)}")
    return res


def pr_body(res: Dict[str, Any]) -> str:
    fs = "\n".join(f"- `{f['layer']}/{f['check']}` **{f['status'].upper()}**: {f.get('detail', '')[:200]}"
                   for f in res.get("findings", []))
    reasons = "\n".join(f"- {r}" for r in res.get("reasons", []))
    return (f"Automated repair by the STOLT maintainer (draft, please review).\n\n"
            f"**Service:** `{res['service']}`  **Target:** `{res.get('target')}`  "
            f"**Check:** mode `{res['mode']}`{', drift `' + res['drift'] + '`' if res.get('drift') else ''}\n\n"
            f"### Findings\n{fs}\n\n### Gate: {res.get('verdict')}\n{reasons}\n\n"
            f"### Check\n- before: {res.get('before')}\n- after: {res['attempts'][-1]['after'] if res.get('attempts') else '-'}\n"
            f"- changed files: {', '.join(res.get('changed_files', []))}\n")


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-s", "--service", required=True)
    p.add_argument("--mode", choices=["replay", "live"], default="replay")
    p.add_argument("--drift", help="drift case (replay only), see python -m agents.maintainer.drift")
    p.add_argument("--target", choices=PRIORITY, help="override the classified target")
    p.add_argument("--max-attempts", type=int, default=2)
    p.add_argument("--timeout", type=int, default=600, help="agent timeout per attempt (s)")
    p.add_argument("--keep", action="store_true", help="keep the worktree (default: remove, keep branch)")
    p.add_argument("--pr", action="store_true", help=f"on accept: push + draft PR on {PR_REPO} (fork only)")
    a = p.parse_args(argv)
    if a.drift and a.mode != "replay":
        p.error("--drift needs --mode replay")
    if a.service not in services():
        p.error(f"unknown service {a.service!r}; have {', '.join(services())}")
    res = repair(a.service, a.mode, a.drift, max(1, min(a.max_attempts, 2)), a.pr, a.keep, a.target, a.timeout)
    return {"accept": 0, "nothing": 0, "reject": 1, "refuse": 2, "outage": 3}.get(res.get("verdict"), 1)


if __name__ == "__main__":
    sys.exit(main())

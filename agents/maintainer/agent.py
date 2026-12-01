"""Run a headless CLI agent for the maintainer's learn and repair steps.

The command comes from MT_AGENT_CMD, a template split with shlex (no shell). `{prompt}` becomes the
prompt as one argument; `{log}` becomes the absolute transcript path. Default: copilot -p.
Examples:
  MT_AGENT_CMD='claude -p {prompt} --dangerously-skip-permissions'
  MT_AGENT_CMD='codex exec {prompt}'
"""
from __future__ import annotations

import os
import shlex
import shutil
import subprocess
from typing import Any, Dict, List, Optional

DEFAULT_CMD = "copilot -p {prompt} --allow-all --share {log}"


def template() -> str:
    return os.environ.get("MT_AGENT_CMD", "").strip() or DEFAULT_CMD


def name() -> str:
    """Executable of the configured agent command (first token)."""
    parts = shlex.split(template())
    return parts[0] if parts else ""


def build_cmd(prompt: str, log_path: str, tmpl: Optional[str] = None) -> List[str]:
    """argv for the agent. Placeholders are replaced per token, so the prompt is always one argument."""
    log = os.path.abspath(log_path)
    # {log} first, so text inside the prompt is never treated as a placeholder
    return [tok.replace("{log}", log).replace("{prompt}", prompt)
            for tok in shlex.split(tmpl if tmpl is not None else template())]


def available() -> bool:
    exe = name()
    return bool(exe) and shutil.which(exe) is not None


def run(prompt: str, cwd: str, log_path: str, timeout: int = 600,
        extra_args: Optional[list] = None) -> Dict[str, Any]:
    """Run the agent command in cwd. Transcript goes to log_path (markdown): written by the agent if the
    template has `{log}`, otherwise its stdout+stderr are saved there. extra_args are appended as-is.
    Returns {ok, returncode, log, stdout_tail}. Never raises on agent failure or timeout."""
    if not available():
        return {"ok": False, "returncode": None, "log": None,
                "stdout_tail": f"agent command not found: {name() or '(empty MT_AGENT_CMD)'}"}
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    tmpl = template()
    cmd = build_cmd(prompt, log_path, tmpl) + (extra_args or [])
    own_log = "{log}" not in tmpl
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        out, err, rc = p.stdout or "", p.stderr or "", p.returncode
    except subprocess.TimeoutExpired as e:
        out = e.stdout.decode(errors="replace") if isinstance(e.stdout, bytes) else (e.stdout or "")
        err = e.stderr.decode(errors="replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
        if own_log:
            _write_log(log_path, cmd[0], None, out, err)
        return {"ok": False, "returncode": None, "log": log_path, "stdout_tail": f"timeout after {timeout}s"}
    if own_log:
        _write_log(log_path, cmd[0], rc, out, err)
    return {"ok": rc == 0, "returncode": rc, "log": log_path, "stdout_tail": out[-2000:] + err[-1000:]}


def _write_log(path: str, exe: str, rc: Optional[int], out: str, err: str) -> None:
    code = "timeout" if rc is None else str(rc)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f"# Agent transcript\n\n- command: `{os.path.basename(exe)}`\n- exit code: {code}\n\n"
                f"## stdout\n\n```\n{out}\n```\n\n## stderr\n\n```\n{err}\n```\n")

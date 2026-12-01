"""Run a headless Copilot CLI agent (`copilot -p`) for the maintainer's learn and repair steps."""
from __future__ import annotations

import os
import shutil
import subprocess
from typing import Any, Dict, Optional


def available() -> bool:
    return shutil.which("copilot") is not None


def run(prompt: str, cwd: str, log_path: str, timeout: int = 600,
        extra_args: Optional[list] = None) -> Dict[str, Any]:
    """Run `copilot -p <prompt> --allow-all` in cwd. Transcript goes to log_path (markdown).
    Returns {ok, returncode, log, stdout_tail}. Never raises on agent failure or timeout."""
    if not available():
        return {"ok": False, "returncode": None, "log": None, "stdout_tail": "copilot CLI not found"}
    os.makedirs(os.path.dirname(os.path.abspath(log_path)), exist_ok=True)
    cmd = ["copilot", "-p", prompt, "--allow-all", "--share", os.path.abspath(log_path)] + (extra_args or [])
    try:
        p = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
        return {"ok": p.returncode == 0, "returncode": p.returncode, "log": log_path,
                "stdout_tail": (p.stdout or "")[-2000:] + (p.stderr or "")[-1000:]}
    except subprocess.TimeoutExpired:
        return {"ok": False, "returncode": None, "log": log_path, "stdout_tail": f"timeout after {timeout}s"}

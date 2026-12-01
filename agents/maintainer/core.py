"""Shared types and helpers for the STOLT maintainer (stdlib only)."""
from __future__ import annotations

import importlib.util
import os
import sys
import time
from typing import Any, Dict, List, Optional

# Never leave .pyc files in other teams' service folders (also inherited by subprocesses).
sys.dont_write_bytecode = True
os.environ.setdefault("PYTHONDONTWRITEBYTECODE", "1")

# HERE / REFEREE_ROOT: the maintainer code that judges (fixtures, drift cases, sitecustomize, reports).
# ROOT: the toolkit under test (MCP/, skills/, eval/, agents/maintainer/baselines/). Normally the same
# checkout; repair points MT_TOOLKIT_ROOT at its worktree so the agent's patch can't edit the referee.
HERE = os.path.dirname(os.path.abspath(__file__))
REFEREE_ROOT = os.path.dirname(os.path.dirname(HERE))  # repo root (agents/maintainer/..)
ROOT = os.path.abspath(os.environ.get("MT_TOOLKIT_ROOT") or REFEREE_ROOT)
MCP_DIR = os.path.join(ROOT, "MCP")
SKILLS_DIR = os.path.join(ROOT, "skills")
EVAL_DIR = os.path.join(ROOT, "eval")
BASELINES_DIR = os.path.join(ROOT, "agents", "maintainer", "baselines")
SKIP = {"example-mcp"}

# Finding status, worst last. Service status = worst finding.
OK, SKIPPED, UNREACHABLE, STALE, BROKEN = "ok", "skip", "unreachable", "stale", "broken"
# UNREACHABLE = upstream outage / rate limit in live mode: reported, never repaired.
_RANK = {OK: 0, SKIPPED: 0, UNREACHABLE: 1, STALE: 2, BROKEN: 3}
LABEL = {OK: "GREEN", SKIPPED: "GREEN", UNREACHABLE: "UNREACHABLE", STALE: "STALE", BROKEN: "BROKEN"}


def finding(service: str, layer: str, check: str, status: str, detail: str = "",
            evidence: Optional[Dict[str, Any]] = None, seconds: float = 0.0) -> Dict[str, Any]:
    """One check result. `evidence` holds what a repairer needs (urls, expected vs got, paths)."""
    return {"service": service, "layer": layer, "check": check, "status": status,
            "detail": detail, "evidence": evidence or {}, "seconds": round(seconds, 2)}


def worst(statuses: List[str]) -> str:
    return max(statuses, key=lambda s: _RANK[s]) if statuses else OK


def services() -> List[str]:
    return sorted(d for d in os.listdir(MCP_DIR)
                  if d not in SKIP and os.path.isfile(os.path.join(MCP_DIR, d, "server.py")))


def client_path(service: str) -> Optional[str]:
    d = os.path.join(MCP_DIR, service)
    hits = sorted(f for f in os.listdir(d) if f.endswith("_client.py"))
    return os.path.join(d, hits[0]) if hits else None


def load_module(service: str, filename: str, fresh: bool = True):
    """Import MCP/<service>/<filename> by path (fresh copy each call so replay/drift is clean)."""
    d = os.path.join(MCP_DIR, service)
    path = os.path.join(d, filename)
    name = f"_mt_{service.replace('-', '_')}_{filename[:-3]}"
    if d not in sys.path:
        sys.path.insert(0, d)
    if not fresh and name in sys.modules:
        return sys.modules[name]
    for k in [k for k in sys.modules if k == filename[:-3]]:
        del sys.modules[k]  # server.py does `import <x>_client`; force re-import too
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


def load_client(service: str, fresh: bool = True):
    p = client_path(service)
    return load_module(service, os.path.basename(p), fresh) if p else None


class Timer:
    def __enter__(self):
        self.t0 = time.monotonic()
        return self

    def __exit__(self, *a):
        self.seconds = time.monotonic() - self.t0


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())

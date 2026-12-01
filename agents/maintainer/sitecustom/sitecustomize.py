"""Auto-imported by Python when agents/maintainer/sitecustom is on PYTHONPATH (skill layer subprocesses).

Installs maintainer.net record/replay (+ drift) for the whole process from env:
MT_MODE (live|record|replay), MT_SERVICE, MT_DRIFT (optional case), MT_ROOT (repo root).
So a SKILL.md code block run in a subprocess sees the same fixtures as the in-process checks.
"""
import atexit
import os
import sys

for _k, _v in {"AIDA_DISK_CACHE": "0", "PUBLICATIONS_NO_CACHE": "1"}.items():
    os.environ.setdefault(_k, _v)  # client disk caches would hide drift (same knobs as agents/maintainer/mcp.py)

_mode, _svc = os.environ.get("MT_MODE"), os.environ.get("MT_SERVICE")
if _mode in ("record", "replay") and _svc:
    _root = os.environ.get("MT_ROOT")
    if _root and _root not in sys.path:
        sys.path.append(_root)
    try:
        from agents.maintainer import net as _net

        _transform = None
        if os.environ.get("MT_DRIFT"):
            try:
                from agents.maintainer import drift as _drift
                _transform = _drift.transform_for(_svc, os.environ["MT_DRIFT"])
            except ImportError:
                pass
        _cm = _net.mode(_mode, _svc, _transform)
        _cm.__enter__()
        atexit.register(_cm.__exit__, None, None, None)
    except Exception as _e:  # never break the user's program; the marker makes it visible
        print(f"MT_SITECUSTOMIZE_FAILED {type(_e).__name__}: {_e}", file=sys.stderr)

"""STOLT maintainer checker: is each service still GREEN, or STALE / BROKEN?

    python -m agents.maintainer.check                       # all services, live
    python -m agents.maintainer.check -s data-repository --mode replay --drift rename-published-date
    python -m agents.maintainer.check --layers contract --json agents/maintainer/report/latest.json

Exit code: 0 all green, 1 something stale/unreachable, 2 something broken, 3 usage error.
Layers (each module exposes `run(service: str, ctx: dict) -> list[finding]`):
  contract  server/skill/eval conventions                       (layers/contract.py)
  skill     SKILL.md tool names exist + code blocks run           (layers/skill.py)
  shape     learned tool calls: response shape vs baseline        (layers/shape.py)
  eval      learned eval assertions still hold (data drift)       (layers/eval.py)
  builtin   optional service hooks (PROBES / selftest / ...)      (layers/builtin.py)
See ~/.../files/maintainer/DESIGN.md for the full design.
"""
from __future__ import annotations

import argparse
import importlib
import json
import sys
import traceback
from typing import Any, Dict, List

from . import net
from .core import BROKEN, LABEL, Timer, finding, now, services, worst

LAYERS = ["contract", "skill", "shape", "eval", "builtin"]


def run_service(service: str, layers: List[str], ctx: Dict[str, Any]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    transform = None
    if ctx.get("drift"):
        from . import drift  # builder C
        transform = drift.transform_for(service, ctx["drift"])
    with net.mode(ctx["mode"], service, transform):
        for layer in layers:
            with Timer() as t:
                try:
                    mod = importlib.import_module(f".layers.{layer}", __package__)
                    out.extend(mod.run(service, ctx))
                except Exception as e:  # a crashing layer is itself a finding, never a crash
                    out.append(finding(service, layer, "layer crashed", BROKEN, f"{type(e).__name__}: {e}",
                                       {"traceback": traceback.format_exc(limit=5)}, t.seconds if hasattr(t, "seconds") else 0))
    return out


def report(findings: List[Dict[str, Any]], ctx: Dict[str, Any]) -> Dict[str, Any]:
    by: Dict[str, List[Dict[str, Any]]] = {}
    for f in findings:
        by.setdefault(f["service"], []).append(f)
    svc = {s: LABEL[worst([f["status"] for f in fs])] for s, fs in by.items()}
    overall = LABEL[worst([f["status"] for f in findings])]
    return {"checked_at": now(), "mode": ctx["mode"], "drift": ctx.get("drift"),
            "overall": overall, "services": svc, "findings": findings}


def table(rep: Dict[str, Any]) -> str:
    lines = [f"STOLT maintainer  {rep['checked_at']}  mode={rep['mode']}"
             + (f" drift={rep['drift']}" if rep.get("drift") else "")]
    for s, status in sorted(rep["services"].items()):
        bad = [f for f in rep["findings"] if f["service"] == s and f["status"] in ("stale", "broken")]
        lines.append(f"  {status:<11} {s}")
        for f in bad:
            lines.append(f"         └ {f['layer']}/{f['check']}: {f['detail'][:110]}")
    lines.append(f"overall: {rep['overall']}")
    return "\n".join(lines)


class _Parser(argparse.ArgumentParser):
    def error(self, message):  # exit 3: usage errors must not look like 2 = BROKEN
        self.print_usage(sys.stderr)
        self.exit(3, f"{self.prog}: error: {message}\n")


def main(argv=None) -> int:
    p = _Parser(prog="python -m agents.maintainer.check", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-s", "--service", action="append", help="service folder name (repeatable); default all")
    p.add_argument("--layers", default=",".join(LAYERS))
    p.add_argument("--mode", choices=["live", "record", "replay"], default="live")
    p.add_argument("--drift", help="drift case name (replay only), see agents/maintainer/drift/<svc>/ (python -m agents.maintainer.drift)")
    p.add_argument("--json", help="write the full report JSON here")
    a = p.parse_args(argv)
    if a.drift and a.mode != "replay":
        p.error("--drift needs --mode replay")
    ctx = {"mode": a.mode, "drift": a.drift}
    layers = [l.strip() for l in a.layers.split(",") if l.strip()]
    if not layers:
        p.error(f"--layers is empty (choose from {','.join(LAYERS)})")
    unknown = [l for l in layers if l not in LAYERS]
    if unknown:
        p.error(f"unknown layer(s) {', '.join(unknown)} (choose from {','.join(LAYERS)})")
    known_svcs = services()
    bad = [s for s in (a.service or []) if s not in known_svcs]
    if bad:
        p.error(f"unknown service(s) {', '.join(bad)} (have: {', '.join(known_svcs)})")
    if a.drift:
        try:
            from . import drift
            cases = drift.all_cases()
        except Exception as e:
            p.error(f"--drift unavailable: {type(e).__name__}: {e}")
        if not any(a.drift in cs for cs in cases.values()):
            have = "; ".join(f"{s}: {', '.join(cs)}" for s, cs in cases.items()) or "none"
            p.error(f"unknown drift case {a.drift!r} (known: {have})")
    findings: List[Dict[str, Any]] = []
    for s in a.service or services():
        findings.extend(run_service(s, layers, ctx))
    rep = report(findings, ctx)
    if a.json:
        with open(a.json, "w") as f:
            json.dump(rep, f, indent=1)
    print(table(rep))
    return {"GREEN": 0, "UNREACHABLE": 1, "STALE": 1, "BROKEN": 2}[rep["overall"]]


if __name__ == "__main__":
    sys.exit(main())

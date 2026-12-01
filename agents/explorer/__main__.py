"""CLI: python -m agents.explorer ACE2 [--offline] [--record] [--no-llm] [--html out.html]"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys

import time

from .explorer import DEADLINE, ROOT, run, warm


def main() -> int:
    ap = argparse.ArgumentParser(prog="python -m agents.explorer", description=__doc__)
    ap.add_argument("gene", nargs="?", default="ACE2")
    ap.add_argument("--offline", action="store_true", help="replay the recorded snapshot, no network")
    ap.add_argument("--record", action="store_true", help="save live results as the gene's snapshot")
    ap.add_argument("--no-llm", action="store_true", help="template briefing instead of copilot -p")
    ap.add_argument("--deadline", type=float, default=DEADLINE)
    ap.add_argument("--html", help="write a standalone page (the app's explorer view with these results)")
    a = ap.parse_args()

    events = []

    def emit(e):
        events.append(e)
        if e["type"] == "start":
            print(f"  … {e['id']:<15} {json.dumps(e['args'])[:70]}", flush=True)
        elif e["type"] == "result":
            print(f"  {'✓' if e['source'] == 'live' else '↺' if e['source'] == 'snapshot' else '✗'} "
                  f"{e['id']:<15} {e.get('service', ''):<16} {e['source']:<8} {e['seconds']:>5}s", flush=True)
        elif e["type"] == "summary":
            print(f"\n{e['text']}\n  — {e['by']}", flush=True)
        elif e["type"] == "done":
            print(f"\ndone in {e['seconds']}s: {e['calls']} calls, {e['services']} services, "
                  f"{e['live']} live, {e['snapshot']} snapshot", flush=True)

    if not a.offline:
        t = time.monotonic()
        warm()
        print(f"servers loaded in {time.monotonic() - t:.1f}s (the app does this once at start-up)", flush=True)
    asyncio.run(run(a.gene, emit, deadline=a.deadline, offline=a.offline, llm=not a.no_llm, record=a.record))
    if a.html:
        page = open(os.path.join(ROOT, "app", "explorer.html"), encoding="utf-8").read()
        inject = "<script>window.STOLT_EVENTS = " + json.dumps(events, ensure_ascii=False).replace("</", "<\\/") + ";</script>"
        with open(a.html, "w", encoding="utf-8") as f:
            f.write(page.replace("<!--STOLT_EVENTS-->", inject))
        print(f"wrote {a.html}")
    return 0


if __name__ == "__main__":
    code = main()
    sys.stdout.flush()
    os._exit(code)  # a timed-out service client may still hold a non-daemon worker thread

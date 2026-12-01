"""python3 shim for skill code blocks: strip isolation flags (-I -E -s), then exec MT_PYTHON."""
import os
import sys

args, rest = [], sys.argv[1:]
while rest and rest[0].startswith("-") and rest[0] not in ("-", "-c", "-m") and not rest[0].startswith("--"):
    a = rest.pop(0)
    if a[1:2] in ("W", "X") or a[1:] == "W" or a[1:] == "X":  # options with a value
        args.append(a)
        if len(a) == 2 and rest:
            args.append(rest.pop(0))
        continue
    kept = "".join(c for c in a[1:] if c not in "IEs")
    if kept:
        args.append("-" + kept)
exe = os.environ.get("MT_PYTHON") or sys.executable
os.execv(exe, [exe] + args + rest)

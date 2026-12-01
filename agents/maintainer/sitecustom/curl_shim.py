"""Minimal curl for SKILL.md code blocks, built on urllib so maintainer.net record/replay/drift applies.

Supports what the toolkit skills use: -s -S -f -L -G -A -X -H -d/--data* --data-urlencode -o -m/--max-time
--retry --retry-delay (others are accepted and ignored). Exit codes follow curl: 22 HTTP error with -f,
6/7 network error, 28 timeout. Errors always print an `MT_CURL ...` line on stderr so the skill layer can
tell "not recorded" / outage from a genuinely broken block.
"""
import os
import socket
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

WITH_ARG_LONG = {"--user-agent", "--request", "--header", "--data", "--data-raw", "--data-binary",
                 "--data-ascii", "--data-urlencode", "--output", "--max-time", "--retry", "--retry-delay",
                 "--connect-timeout", "--write-out", "--user", "--referer", "--cookie", "--retry-max-time",
                 "--url", "--proxy", "--cacert", "--form"}
WITH_ARG_SHORT = set("AXHdomwuebxFT")


def _read_data(v: str, binary: bool) -> str:
    if v.startswith("@"):
        src = sys.stdin.buffer.read() if v == "@-" else open(v[1:], "rb").read()
        s = src.decode("utf-8", "replace")
        return s if binary else s.replace("\r", "").replace("\n", "")
    return v


def _urlencode(v: str) -> str:
    q = lambda s: urllib.parse.quote(s, safe="")
    if v.startswith("="):
        return q(v[1:])
    if "@" in v and ("=" not in v or v.index("@") < v.index("=")):
        name, f = v.split("@", 1)
        content = sys.stdin.read() if f == "-" else open(f).read()
        return (name + "=" if name else "") + q(content)
    if "=" in v:
        name, content = v.split("=", 1)
        return name + "=" + q(content)
    return q(v)


def parse(argv):
    o = {"headers": [], "data": [], "get": False, "fail": False, "method": None, "out": None,
         "timeout": 60.0, "retry": 0, "retry_delay": 1.0, "url": None, "ua": "curl/8 (stolt-maintainer)"}
    i = 0
    while i < len(argv):
        a = argv[i]
        i += 1
        opts = []
        if a.startswith("--"):
            name, _, val = a.partition("=")
            if name in WITH_ARG_LONG:
                if not _:
                    val = argv[i] if i < len(argv) else ""
                    i += 1
            opts.append((name, val))
        elif a.startswith("-") and len(a) > 1:
            j = 1
            while j < len(a):
                c = a[j]
                if c in WITH_ARG_SHORT:
                    val = a[j + 1:] if j + 1 < len(a) else (argv[i] if i < len(argv) else "")
                    if j + 1 >= len(a):
                        i += 1
                    opts.append(("-" + c, val))
                    break
                opts.append(("-" + c, None))
                j += 1
        else:
            o["url"] = a
            continue
        for k, v in opts:
            if k in ("-A", "--user-agent"):
                o["ua"] = v
            elif k in ("-X", "--request"):
                o["method"] = v
            elif k in ("-H", "--header"):
                o["headers"].append(v)
            elif k in ("-d", "--data", "--data-ascii"):
                o["data"].append(_read_data(v, False))
            elif k in ("--data-raw",):
                o["data"].append(v)
            elif k == "--data-binary":
                o["data"].append(_read_data(v, True))
            elif k == "--data-urlencode":
                o["data"].append(_urlencode(v))
            elif k in ("-G", "--get"):
                o["get"] = True
            elif k in ("-f", "--fail", "--fail-with-body"):
                o["fail"] = True
            elif k in ("-o", "--output"):
                o["out"] = v
            elif k in ("-m", "--max-time"):
                o["timeout"] = float(v)
            elif k == "--retry":
                o["retry"] = int(v)
            elif k == "--retry-delay":
                o["retry_delay"] = float(v)
            elif k == "--url":
                o["url"] = v
    return o


def main(argv) -> int:
    o = parse(argv)
    if not o["url"]:
        print("MT_CURL no URL given", file=sys.stderr)
        return 2
    url, body = o["url"], None
    if not url.startswith(("http://", "https://")):
        url = "http://" + url
    if o["data"]:
        joined = "&".join(o["data"])
        if o["get"]:
            url += ("&" if "?" in url else "?") + joined
        else:
            body = joined.encode()
    method = o["method"] or ("POST" if body is not None else "GET")
    headers = {"User-Agent": o["ua"]}
    for h in o["headers"]:
        k, _, v = h.partition(":")
        headers[k.strip()] = v.strip()
    if body is not None and not any(k.lower() == "content-type" for k in headers):
        headers["Content-Type"] = "application/x-www-form-urlencoded"
    replay = os.environ.get("MT_MODE") == "replay"
    for attempt in range(o["retry"] + 1):
        req = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=o["timeout"]) as r:
                raw, status = r.read(), getattr(r, "status", 200)
        except urllib.error.HTTPError as e:
            raw, status = e.read(), e.code
        except urllib.error.URLError as e:
            if type(e).__name__ == "ReplayMiss":
                print(f"MT_CURL MT_REPLAY_MISS {method} {url}", file=sys.stderr)
                return 7
            if attempt < o["retry"] and not replay:
                time.sleep(o["retry_delay"])
                continue
            timeout = isinstance(getattr(e, "reason", None), socket.timeout)
            print(f"MT_CURL network error {method} {url}: {e}", file=sys.stderr)
            return 28 if timeout else 7
        except (socket.timeout, TimeoutError) as e:
            if attempt < o["retry"] and not replay:
                time.sleep(o["retry_delay"])
                continue
            print(f"MT_CURL timeout {method} {url}: {e}", file=sys.stderr)
            return 28
        if status >= 500 and attempt < o["retry"] and not replay:
            time.sleep(o["retry_delay"])
            continue
        break
    if status >= 400:
        print(f"MT_CURL HTTP {status} {method} {url}", file=sys.stderr)
        if o["fail"]:
            return 22
    if o["out"] and o["out"] != "-":
        with open(o["out"], "wb") as f:
            f.write(raw)
    else:
        sys.stdout.buffer.write(raw)
        sys.stdout.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

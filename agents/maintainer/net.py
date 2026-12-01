"""Record / replay / drift for every stdlib-urllib client, by patching OpenerDirector.open.

urllib.request.urlopen and build_opener(...).open both end in OpenerDirector.open, so one patch
covers all STOLT clients. Fixtures: fixtures/<service>/<key>.json = {url, method, body, status,
headers, data(base64)}. Drift: fixtures/<service>/drift/<case>.json describes JSON edits applied
to matching replayed responses (see drift.py).
"""
from __future__ import annotations

import base64
import email.message
import hashlib
import io
import json
import os
import re
import urllib.error
import urllib.request
from contextlib import contextmanager
from typing import Any, Callable, Dict, Optional

from .core import HERE

FIXTURES = os.path.join(HERE, "fixtures")
_orig_open = urllib.request.OpenerDirector.open


_DEFAULT_ACCEPT = {"", "*/*", "application/json"}
_BOUNDARY = re.compile(rb"^--(-*[\w.'()+,/:=?-]{8,70})\r\n")


def key_for(method: str, url: str, body: Optional[bytes], accept: Optional[str] = None) -> str:
    """Fixture key. Accept is part of the key only when it is not a default (absent, */*, JSON),
    so existing fixtures stay valid. A random multipart boundary is normalised."""
    if body:
        m = _BOUNDARY.match(body)
        if m:
            body = body.replace(m.group(1), b"BOUNDARY")
    extra = f" accept={accept}" if (accept or "").strip().lower() not in _DEFAULT_ACCEPT else ""
    h = hashlib.sha1(f"{method} {url}{extra}".encode() + (body or b"")).hexdigest()[:16]
    return h


def _status(path: str) -> Optional[int]:
    try:
        with open(path) as f:
            return int(json.load(f)["status"])
    except (OSError, ValueError, KeyError, TypeError):
        return None


def _req_parts(fullurl, data):
    if isinstance(fullurl, urllib.request.Request):
        accept = fullurl.get_header("Accept") or fullurl.unredirected_hdrs.get("Accept")
        return fullurl.get_method(), fullurl.full_url, fullurl.data if data is None else data, accept
    return ("POST" if data else "GET"), fullurl, data, None


class _Resp(io.BytesIO):
    def __init__(self, url: str, status: int, headers: Dict[str, str], body: bytes):
        super().__init__(body)
        self.url, self.status, self.code = url, status, status
        self.headers = email.message.Message()
        for k, v in headers.items():
            self.headers[k] = v
        self.msg = "OK"

    def getcode(self):
        return self.status

    def geturl(self):
        return self.url

    def info(self):
        return self.headers

    def getheader(self, name, default=None):
        return self.headers.get(name, default)

    def __enter__(self):
        return self

    def __exit__(self, *a):
        self.close()


class ReplayMiss(urllib.error.URLError):
    pass


@contextmanager
def mode(kind: str, service: str, transform: Optional[Callable[[str, Any], Any]] = None):
    """kind: 'live' (no patch), 'record' (live + save), 'replay' (fixtures only, no network).
    transform(url, parsed_json) -> new json, applied in replay (drift injection)."""
    if kind == "live":
        yield
        return
    folder = os.path.join(FIXTURES, service)
    os.makedirs(folder, exist_ok=True)

    def patched(self, fullurl, data=None, timeout=None, *a, **kw):
        method, url, body, accept = _req_parts(fullurl, data)
        path = os.path.join(folder, key_for(method, url, body, accept) + ".json")
        if kind == "replay":
            if not os.path.exists(path):
                raise ReplayMiss(f"no fixture for {method} {url}")
            with open(path) as f:
                fx = json.load(f)
            raw = base64.b64decode(fx["data"])
            if transform is not None:
                try:
                    raw = json.dumps(transform(url, json.loads(raw))).encode()
                except ValueError:
                    pass
            if fx["status"] >= 400:
                raise urllib.error.HTTPError(url, fx["status"], "replayed", fx["headers"], io.BytesIO(raw))
            return _Resp(url, fx["status"], fx["headers"], raw)
        # record
        try:
            resp = _orig_open(self, fullurl, data, timeout) if timeout is not None else _orig_open(self, fullurl, data)
            raw, status, headers = resp.read(), getattr(resp, "status", 200), dict(resp.headers.items())
        except urllib.error.HTTPError as e:
            raw, status, headers = e.read(), e.code, dict(e.headers.items()) if e.headers else {}
        old = _status(path)
        if not (status >= 400 and old is not None and old < 400):  # never replace a good recording with an error
            with open(path, "w") as f:
                json.dump({"method": method, "url": url, "accept": accept,
                           "body": body.decode("utf-8", "replace") if body else None,
                           "status": status, "headers": headers,
                           "data": base64.b64encode(raw).decode()}, f, indent=1)
        if status >= 400:
            raise urllib.error.HTTPError(url, status, "recorded", headers, io.BytesIO(raw))
        return _Resp(url, status, headers, raw)

    urllib.request.OpenerDirector.open = patched
    try:
        yield
    finally:
        urllib.request.OpenerDirector.open = _orig_open

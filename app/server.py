from __future__ import annotations

import ast
import asyncio
import io
import json
import mimetypes
import os
import re
import subprocess
import sys
import threading
import time
import tomllib
import zipfile
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

APP_DIR = Path(__file__).resolve().parent
ROOT = Path(os.getenv("CATALOG_ROOT", APP_DIR.parent)).resolve()
SKILLS_DIR = ROOT / "skills"
MCP_DIR = ROOT / "MCP"
SHOW_EXAMPLES = os.getenv("SHOW_EXAMPLES", "") not in ("", "0", "false")
# Where install prompts tell agents to download from. Set REPO_URL="" to use this app's own links.
REPO_URL = os.getenv("REPO_URL", "https://github.com/DinhLongHuynh/stolt")
REPO_BRANCH = os.getenv("REPO_BRANCH", "main")
LOCAL_MCP_PORT = os.getenv("STOLT_LOCAL_MCP_PORT")
HUMAN_GEM_SOURCE = "https://metabolicatlas.org/api/v2/repository/integrated_models/Human-GEM"
IGNORED = {"__pycache__", ".DS_Store", ".git", ".venv", "node_modules"}
CODE_ROOT = APP_DIR.parent  # where agents/ lives (CATALOG_ROOT may point elsewhere)
REPORT = ROOT / "agents/maintainer/report/latest.json"


# ---------------------------------------------------------------- scanning


def _entries(base: Path) -> list[Path]:
    if not base.is_dir():
        return []
    dirs = [d for d in sorted(base.iterdir()) if d.is_dir() and d.name not in IGNORED]
    if not SHOW_EXAMPLES:
        dirs = [d for d in dirs if not d.name.startswith("example")]
    return dirs


def _files(folder: Path) -> list[Path]:
    out = []
    for p in sorted(folder.rglob("*")):
        rel = p.relative_to(folder)
        if p.is_file() and not any(part in IGNORED or part.endswith(".pyc") for part in rel.parts):
            out.append(p)
    return out


def _frontmatter(text: str) -> tuple[dict, str]:
    m = re.match(r"^---\s*\n(.*?)\n---\s*\n?", text, re.S)
    if not m:
        return {}, text
    meta = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith((" ", "\t", "#")):
            key, val = line.split(":", 1)
            meta[key.strip()] = val.strip().strip("\"'")
    return meta, text[m.end():]


def scan_skills() -> list[dict]:
    skills = []
    for d in _entries(SKILLS_DIR):
        skill_md = d / "SKILL.md"
        if not skill_md.is_file():
            continue
        meta, body = _frontmatter(skill_md.read_text(encoding="utf-8"))
        title = next((ln[2:].strip() for ln in body.splitlines() if ln.startswith("# ")), "")
        skills.append({
            "id": d.name,
            "name": meta.get("name", d.name),
            "title": title,
            "description": meta.get("description", ""),
            **dependencies(d),
            "files": [str(p.relative_to(d)) for p in _files(d)],
            "path": f"skills/{d.name}",
        })
    return skills


def _pep723_deps(source: str) -> list[str] | None:
    m = re.search(r"^# /// script\s*$(.*?)^# ///\s*$", source, re.S | re.M)
    if not m:
        return None
    toml = "\n".join(ln[2:] if ln.startswith("# ") else ln.lstrip("#") for ln in m.group(1).splitlines())
    try:
        return list(tomllib.loads(toml).get("dependencies", []))
    except tomllib.TOMLDecodeError:
        return None


def _requirements(path: Path) -> list[str]:
    deps = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.split(" #", 1)[0].strip()
        if line and not line.startswith(("#", "-")):  # skip comments and pip options like -r / --index-url
            deps.append(line)
    return deps


def dependencies(folder: Path, source: str = "") -> dict:
    """Declared Python dependencies of a skill or MCP folder.

    Looks for pyproject.toml ([project].dependencies), then requirements.txt, then a
    PEP 723 header in `source`. `deps_file` says which one was used (None if none).
    """
    pyproject = folder / "pyproject.toml"
    if pyproject.is_file():
        try:
            project = tomllib.loads(pyproject.read_text(encoding="utf-8")).get("project", {})
            return {"dependencies": list(project.get("dependencies", [])), "deps_file": "pyproject.toml",
                    "requires_python": project.get("requires-python", "")}
        except tomllib.TOMLDecodeError:
            pass
    req = folder / "requirements.txt"
    if req.is_file():
        return {"dependencies": _requirements(req), "deps_file": "requirements.txt", "requires_python": ""}
    inline = _pep723_deps(source)
    if inline is not None:
        return {"dependencies": inline, "deps_file": "inline", "requires_python": ""}
    return {"dependencies": [], "deps_file": None, "requires_python": ""}


def _literal(node: ast.AST) -> str:
    try:
        val = ast.literal_eval(node)
        return val if isinstance(val, str) else ""
    except ValueError:
        return ""


def _is_tool_decorator(dec: ast.AST) -> bool:
    target = dec.func if isinstance(dec, ast.Call) else dec
    return isinstance(target, ast.Attribute) and target.attr == "tool"


def _parse_server(path: Path) -> dict | None:
    """Read a FastMCP server file without executing it."""
    source = path.read_text(encoding="utf-8")
    if "FastMCP(" not in source:
        return None
    try:
        tree = ast.parse(source)
    except SyntaxError:
        return None
    info = {"entry": path.name, "server_name": "", "instructions": "", "tools": [],
            **dependencies(path.parent, source)}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) == "FastMCP":
            if node.args:
                info["server_name"] = _literal(node.args[0])
            for kw in node.keywords:
                if kw.arg == "name":
                    info["server_name"] = _literal(kw.value)
                elif kw.arg == "instructions":
                    info["instructions"] = _literal(kw.value)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and any(
            _is_tool_decorator(d) for d in node.decorator_list
        ):
            params = []
            for a, default in zip(node.args.args, [None] * (len(node.args.args) - len(node.args.defaults)) + node.args.defaults):
                p = a.arg + (f": {ast.unparse(a.annotation)}" if a.annotation else "")
                if default is not None:
                    p += f" = {ast.unparse(default)}"
                params.append(p)
            info["tools"].append({
                "name": node.name,
                "signature": f"{node.name}({', '.join(params)})",
                "doc": ast.get_docstring(node) or "",
            })
    return info


def scan_mcp() -> list[dict]:
    servers = []
    for d in _entries(MCP_DIR):
        candidates = sorted(d.glob("*.py"), key=lambda p: (p.name != "server.py", p.name))
        info = next((i for i in map(_parse_server, candidates) if i), None)
        if not info:
            continue
        servers.append({
            "id": d.name,
            "name": info["server_name"] or d.name,
            **info,
            "files": [str(p.relative_to(d)) for p in _files(d)],
            "path": f"MCP/{d.name}",
        })
    return servers


# ---------------------------------------------------------------- HTTP


def repo_info() -> dict | None:
    """Parse REPO_URL (https or git@ form) into the pieces the prompts need."""
    m = re.match(r"^(?:https://github\.com/|git@github\.com:)([\w.-]+)/([\w.-]+?)(?:\.git)?/?$", REPO_URL.strip())
    if not m:
        return None
    owner, name = m.groups()
    return {"owner": owner, "name": name, "branch": REPO_BRANCH,
            "url": f"https://github.com/{owner}/{name}"}


def _safe_path(rel: str) -> Path | None:
    """Resolve a repo-relative path; only files under skills/ or MCP/ are served."""
    p = (ROOT / rel).resolve()
    for base in (SKILLS_DIR.resolve(), MCP_DIR.resolve()):
        if p.is_relative_to(base) and p.is_file() and not any(part in IGNORED for part in p.parts):
            return p
    return None


def _zip_folder(folder: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for p in _files(folder):
            zf.write(p, f"{folder.name}/{p.relative_to(folder)}")
    return buf.getvalue()


REPORT_LABELS = ("BROKEN", "STALE", "UNREACHABLE", "GREEN")
FINDING_DETAILS = {
    "ok": "",
    "skip": "",
    "stale": "This check needs attention. See the local report for details.",
    "unreachable": "The check could not reach its upstream service.",
    "broken": "This check failed. See the local report for details.",
}
FINDING_LABELS = {"ok": "GREEN", "skip": "GREEN", "stale": "STALE",
                  "unreachable": "UNREACHABLE", "broken": "BROKEN"}
FINDING_LAYERS = {"contract", "skill", "shape", "eval", "builtin"}


def public_maintainer_report(data: object) -> dict:
    """Build the public report from structured fields and fixed diagnostic text."""
    if not isinstance(data, dict):
        raise ValueError("Expected a JSON report object")
    checked_at, mode, overall, services, findings = (
        data[key] for key in ("checked_at", "mode", "overall", "services", "findings")
    )
    if not (
        isinstance(checked_at, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", checked_at)
        and mode in ("live", "replay", "record")
        and overall in REPORT_LABELS
        and isinstance(services, dict) and services
        and all(re.fullmatch(r"[a-z0-9][a-z0-9-]*", name) and label in REPORT_LABELS
                for name, label in services.items())
        and overall == next(label for label in REPORT_LABELS if label in services.values())
        and isinstance(findings, list)
    ):
        raise ValueError("Invalid maintainer report fields")

    drift = data.get("drift")
    if drift is not None and not (isinstance(drift, str) and re.fullmatch(r"[a-z0-9-]+", drift)):
        raise ValueError("Invalid drift name")

    projected = []
    service_labels = {}
    for finding in findings:
        if not isinstance(finding, dict):
            raise ValueError("Invalid maintainer finding")
        service, layer, check, status, seconds = (
            finding[key] for key in ("service", "layer", "check", "status", "seconds")
        )
        if (service not in services or layer not in FINDING_LAYERS or status not in FINDING_DETAILS
                or not isinstance(check, str) or type(seconds) not in (int, float)):
            raise ValueError("Invalid maintainer finding fields")
        label = FINDING_LABELS[status]
        service_labels[service] = min(
            label, service_labels.get(service, "GREEN"), key=REPORT_LABELS.index
        )
        detail = FINDING_DETAILS[status]
        if (layer, check, status) == ("contract", "__main__ transport", "stale"):
            detail = "Server entry point misses the MCP_TRANSPORT default of streamable-http."
        elif layer in ("shape", "eval") and check == "baseline" and status == "stale":
            raw_detail = finding.get("detail")
            detail = "Service baseline needs to be refreshed."
            if isinstance(raw_detail, str) and raw_detail.startswith("not learned yet:"):
                detail = "Service baseline has not been learned yet."
        # Built-in hooks can supply check names. Keep those labels local as well.
        if layer == "builtin" or not re.fullmatch(r"[A-Za-z0-9_ .():-]{1,120}", check):
            check = "built-in check" if layer == "builtin" else "check"
        projected.append({"service": service, "layer": layer, "check": check,
                          "status": status, "detail": detail, "seconds": seconds})
    if service_labels != services:
        raise ValueError("Service labels do not match maintainer findings")
    return {"checked_at": checked_at, "mode": mode, "drift": drift,
            "overall": overall, "services": services, "findings": projected}


def read_public_maintainer_report(path: Path) -> dict:
    def invalid_constant(value: str) -> None:
        raise ValueError(f"Invalid JSON constant: {value}")

    data = json.loads(path.read_text(encoding="utf-8"), parse_constant=invalid_constant)
    return public_maintainer_report(data)


def maintainer_report() -> bytes:
    report_path = Path(os.getenv("MAINTAINER_REPORT") or REPORT)
    try:
        return json.dumps(read_public_maintainer_report(report_path), allow_nan=False).encode()
    except FileNotFoundError:
        return b'{"status": "no report yet"}'
    except (OSError, ValueError, RecursionError, TypeError, KeyError):
        return b'{"status": "report unavailable"}'


# ---------------------------------------------------------------- agents: explorer + terminal

EXPLORER_SLOTS = threading.BoundedSemaphore(2)
TERMINAL_LOCK = threading.Lock()
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
DEMO_SERVICE, DEMO_DRIFT = "data-repository", "rename-published-date"


def _py(*args: str) -> list[str]:
    return [sys.executable, "-u", *args]


def terminal_tasks() -> dict:
    """Whitelisted maintainer commands the browser terminal may run (no free-form shell)."""
    return {
        "check": {"label": "Check all services", "note": "replay, offline, ~30 s",
                  "argv": _py("-m", "agents.maintainer.check", "--mode", "replay", "--json", str(REPORT))},
        "break": {"label": "Simulate an API change", "note": f"{DEMO_SERVICE}: field renamed, ~5 s",
                  "argv": _py("-m", "agents.maintainer.check", "--mode", "replay", "-s", DEMO_SERVICE, "--drift", DEMO_DRIFT)},
        "repair-demo": {"label": "Repair the simulated break", "note": "coding agent + gate, 1-5 min",
                        "argv": _py("-m", "agents.maintainer.repair", "-s", DEMO_SERVICE, "--mode", "replay", "--drift", DEMO_DRIFT)},
        "repair": {"label": "Repair a STALE service", "note": "real fix on a throwaway branch, 1-5 min", "service": True,
                   "argv": _py("-m", "agents.maintainer.repair", "--mode", "replay", "-s")},
        "live": {"label": "Live check (real APIs)", "note": "one service, ~20 s", "service": True,
                 "argv": _py("-m", "agents.maintainer.check", "--mode", "live", "-s")},
    }


def terminal_allowed(handler: BaseHTTPRequestHandler) -> bool:
    return os.getenv("STOLT_TERMINAL", "1") not in ("0", "false") and handler.client_address[0] in ("127.0.0.1", "::1")


def _warm_explorer() -> None:
    try:
        from agents.explorer.explorer import warm
        warm()
    except Exception as error:  # the catalogue must work without the explorer
        print(f"explorer not available: {error}", flush=True)


class Handler(BaseHTTPRequestHandler):
    server_version = "stolt-catalog/0.1"

    def _send(self, body: bytes, ctype: str, status: int = 200, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _sse_start(self) -> None:
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

    def _sse(self, data: dict, event: str | None = None) -> None:
        msg = (f"event: {event}\n" if event else "") + "data: " + json.dumps(data, ensure_ascii=False) + "\n\n"
        self.wfile.write(msg.encode())
        self.wfile.flush()

    def _explore(self, query: dict) -> None:
        from agents.explorer.explorer import GENE_RE, run
        gene = (query.get("gene") or ["ACE2"])[0].strip()
        self._sse_start()
        if not GENE_RE.match(gene):
            return self._sse({"error": "Use a gene symbol such as ACE2."}, "fail")
        if not EXPLORER_SLOTS.acquire(blocking=False):
            return self._sse({"error": "Two explorations are already running. Try again in a few seconds."}, "fail")
        try:
            asyncio.run(run(gene, self._sse, offline=(query.get("offline") or ["0"])[0] == "1"))
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            EXPLORER_SLOTS.release()

    def _terminal(self, query: dict) -> None:
        self._sse_start()
        tasks = terminal_tasks()
        name = (query.get("task") or [""])[0]
        task = tasks.get(name)
        if not task:
            return self._sse({"error": "Unknown task."}, "fail")
        argv = list(task["argv"])
        if task.get("service"):
            svc = (query.get("service") or [""])[0]
            if svc not in {e["id"] for e in scan_mcp()}:
                return self._sse({"error": "Unknown service."}, "fail")
            argv.append(svc)
        if not TERMINAL_LOCK.acquire(blocking=False):
            return self._sse({"error": "Another command is still running."}, "fail")
        t0 = time.monotonic()
        proc = None
        try:
            shown = " ".join(["python"] + argv[2:]).replace(str(REPORT), "agents/maintainer/report/latest.json")
            self._sse({"line": f"$ {shown}", "cmd": True})
            env = dict(os.environ, PYTHONUNBUFFERED="1", PYTHONPATH=str(CODE_ROOT))
            proc = subprocess.Popen(argv, cwd=CODE_ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, bufsize=1, errors="replace")
            for line in proc.stdout:
                line = ANSI.sub("", line.rstrip("\n"))
                if "WARNING" in line and "server.py" in line:
                    continue
                self._sse({"line": line})
            code = proc.wait()
            self._sse({"exit": code, "seconds": round(time.monotonic() - t0, 1)}, "end")
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            if proc and proc.poll() is None:
                proc.kill()
            TERMINAL_LOCK.release()

    def _not_found(self) -> None:
        self._send(b"not found\n", "text/plain; charset=utf-8", HTTPStatus.NOT_FOUND)

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        url = urlparse(self.path)
        path, query = unquote(url.path), parse_qs(url.query)
        local_check = bool(LOCAL_MCP_PORT) and self.server.server_address[0] == "127.0.0.1"

        if path in ("/", "/index.html"):
            self._send((APP_DIR / "index.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/catalog":
            data = {"repo": repo_info(), "skills": scan_skills(), "mcp": scan_mcp(), "local_check": local_check}
            self._send(json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8")
        elif path in ("/explorer", "/explorer.html"):
            self._send((APP_DIR / "explorer.html").read_bytes(), "text/html; charset=utf-8")
        elif path in ("/terminal", "/terminal.html"):
            self._send((APP_DIR / "terminal.html").read_bytes(), "text/html; charset=utf-8")
        elif path == "/api/explore":
            self._explore(query)
        elif path == "/api/terminal/tasks":
            data = {"enabled": terminal_allowed(self), "services": [e["id"] for e in scan_mcp()],
                    "tasks": {k: {"label": v["label"], "note": v["note"], "service": bool(v.get("service"))}
                              for k, v in terminal_tasks().items()}}
            self._send(json.dumps(data).encode(), "application/json; charset=utf-8")
        elif path == "/api/terminal" and terminal_allowed(self):
            self._terminal(query)
        elif path == "/api/maintainer":
            self._send(maintainer_report(), "application/json; charset=utf-8")
        elif path == "/api/local-check" and local_check:
            try:
                data = asyncio.run(check_metabolic_atlas())
                status = HTTPStatus.OK
            except Exception as error:
                self.log_error("Local MCP check failed (%s)", type(error).__name__)
                data = {"error": "The Human-GEM tool call failed. Check the local MCP server and try again."}
                status = HTTPStatus.BAD_GATEWAY
            self._send(json.dumps(data).encode(), "application/json; charset=utf-8", status)
        elif path == "/healthz":
            self._send(b"ok\n", "text/plain")
        elif path.startswith("/files/"):
            p = _safe_path(path[len("/files/"):])
            if not p:
                return self._not_found()
            ctype = mimetypes.guess_type(p.name)[0] or "text/plain"
            if ctype.startswith("text/") or p.suffix in (".md", ".py", ".json", ".toml", ".yaml", ".yml"):
                ctype = "text/plain; charset=utf-8"
            self._send(p.read_bytes(), ctype)
        elif m := re.fullmatch(r"/download/(skill|mcp)/([\w.-]+)\.zip", path):
            kind, name = m.groups()
            base = SKILLS_DIR if kind == "skill" else MCP_DIR
            known = {e["id"] for e in (scan_skills() if kind == "skill" else scan_mcp())}
            if name not in known:
                return self._not_found()
            self._send(_zip_folder(base / name), "application/zip",
                       extra={"Content-Disposition": f'attachment; filename="{name}-{kind}.zip"'})
        else:
            self._not_found()


async def check_metabolic_atlas() -> dict:
    from fastmcp import Client

    async with Client(f"http://127.0.0.1:{int(LOCAL_MCP_PORT)}/mcp", timeout=25) as client:
        tools = [tool.name for tool in await client.list_tools()]
        if not {"list_models", "get_model"} <= set(tools):
            raise ValueError("Missing expected Metabolic Atlas tools")
        result = (await client.call_tool("get_model", {"name": "Human-GEM"})).data
        model = result["model"]
        if (
            model["short_name"] != "Human-GEM"
            or model["sample"]["organism"] != "Homo sapiens"
            or not model["version"]
            or result["source"] != HUMAN_GEM_SOURCE
        ):
            raise ValueError("Unexpected Human-GEM record")
        return {
            "tools": tools,
            "model": model["short_name"],
            "version": model["version"],
            "organism": model["sample"]["organism"],
            "source": HUMAN_GEM_SOURCE,
        }


def main() -> None:
    host = os.getenv("HOST", "0.0.0.0")
    port = int(os.getenv("PORT", 8080))
    print(f"Catalog of {ROOT} on http://{host}:{port}", flush=True)
    if str(CODE_ROOT) not in sys.path:
        sys.path.insert(0, str(CODE_ROOT))
    threading.Thread(target=_warm_explorer, daemon=True).start()
    ThreadingHTTPServer((host, port), Handler).serve_forever()


if __name__ == "__main__":
    main()

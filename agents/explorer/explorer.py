"""STOLT explorer: one gene in, one cross-service story out, within ~30 s.

A fixed plan of MCP tool calls runs in parallel (in-process threads, see call.py). Results stream
out as events the moment they arrive. A call still running at the deadline is abandoned and replaced by
the recorded snapshot (clearly labelled), so a slow service never makes the audience wait. Finally a
small LLM (`copilot -p`) writes a short briefing from the results; without it, a template does.

Events (dicts): plan, start, result, summary, done.  Used by app/server.py (/api/explore) and the CLI.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import sys
import tempfile
import threading
import time
from typing import Any, Callable, Dict, List, Optional

from . import call

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SNAPSHOTS = os.path.join(HERE, "snapshots")
GENE_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9-]{0,14}$")
DEADLINE = float(os.getenv("EXPLORER_DEADLINE", "8"))      # seconds before a call falls back to its snapshot
LLM_MODEL = os.getenv("EXPLORER_MODEL", "claude-haiku-4.5")
LLM_TIMEOUT = float(os.getenv("EXPLORER_LLM_TIMEOUT", "15"))

# Genes with a pathogen story: the Pathogens Portal panel only appears for these.
PATHOGEN_LINKS = {"ACE2": "SARS-CoV-2", "TMPRSS2": "SARS-CoV-2", "NRP1": "SARS-CoV-2", "BSG": "SARS-CoV-2"}

Emit = Callable[[Dict[str, Any]], None]


def plan(gene: str) -> List[Dict[str, Any]]:
    """The tool calls for one gene. `after` = wait for that step; `args` may be a function of earlier results."""
    g = gene.upper()
    steps = [
        {"id": "gene", "service": "hpa", "tool": "gene_summary", "args": {"gene": g}, "why": "What is it?"},
        {"id": "tissues", "service": "hpa", "tool": "expression_panel", "args": {"gene": g, "top": 15},
         "why": "Where in the body?"},
        {"id": "topology", "service": "phobius", "tool": "predict_uniprot", "after": "gene",
         "args": lambda r: {"accessions": _uniprot(r.get("gene"))[:1]} if _uniprot(r.get("gene")) else None,
         "why": "What does the protein look like?"},
        {"id": "network", "service": "funcoup", "tool": "get_network",
         "args": {"genes": g, "taxid": "9606", "confidence": 0.8, "nodes_per_step": 10, "max_links": 30,
                  "species_specific_evidence": False}, "why": "Who does it work with?"},
        {"id": "variants", "service": "swefreq", "tool": "gene_variants", "args": {"gene": g, "limit": 100},
         "why": "How does it vary in Swedes?"},
        {"id": "datasets", "service": "data-repository", "tool": "search_items", "args": {"query": g, "limit": 8},
         "why": "SciLifeLab datasets"},
        {"id": "papers", "service": "publications", "tool": "search_publications", "args": {"terms": g, "limit": 8},
         "why": "SciLifeLab papers"},
    ]
    pathogen = PATHOGEN_LINKS.get(g)
    if pathogen:
        steps += [
            {"id": "genomes", "service": "pathogens", "tool": "count_genomic_data", "args": {"pathogen": pathogen},
             "why": f"{pathogen} data from Sweden"},
            {"id": "wastewater", "service": "pathogens", "tool": "wastewater", "args": {"target": pathogen, "weeks": 26},
             "why": f"{pathogen} in Swedish wastewater"},
            {"id": "virus_datasets", "service": "data-repository", "tool": "search_items",
             "args": {"query": pathogen, "limit": 5}, "why": f"SciLifeLab {pathogen} datasets"},
        ]
    return steps


def _uniprot(gene_summary: Any) -> List[str]:
    ids = ((gene_summary or {}).get("identity") or {}).get("Uniprot") if isinstance(gene_summary, dict) else None
    return [ids] if isinstance(ids, str) else list(ids or [])


def _is_error(r: Any) -> bool:
    return r is None or (isinstance(r, dict) and "error" in r and len(r) <= 2)


def snapshot_path(gene: str) -> str:
    return os.path.join(SNAPSHOTS, f"{gene.upper()}.json")


def load_snapshot(gene: str) -> Dict[str, Any]:
    try:
        with open(snapshot_path(gene)) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


async def _call(service: str, tool: str, args: dict, timeout: float) -> Any:
    """Run the call in a daemon thread; at the deadline we stop waiting (the thread is abandoned)."""
    loop = asyncio.get_running_loop()
    fut = loop.create_future()

    def work():
        try:
            out = call.call(service, tool, args)
        except Exception as e:
            out = {"error": f"{type(e).__name__}: {e}"}
        loop.call_soon_threadsafe(lambda: fut.done() or fut.set_result(out))

    threading.Thread(target=work, daemon=True, name=f"explorer-{service}-{tool}").start()
    return await asyncio.wait_for(fut, max(timeout, 0.1))


def warm(services=("hpa", "phobius", "funcoup", "swefreq", "data-repository", "publications", "pathogens")) -> None:
    """Import the servers ahead of time (the app does this at start-up)."""
    for s in services:
        try:
            call.server(s)
        except Exception:
            pass


async def run(gene: str, emit: Emit, deadline: float = DEADLINE, offline: bool = False, llm: bool = True,
              record: bool = False) -> Dict[str, Any]:
    gene = gene.strip().upper()
    if not GENE_RE.match(gene):
        raise ValueError("gene must be a gene symbol such as ACE2")
    steps = plan(gene)
    snap = load_snapshot(gene)
    snap_results = snap.get("results", {})
    results: Dict[str, Any] = {}
    meta: Dict[str, Dict[str, Any]] = {}
    ready = {s["id"]: asyncio.Event() for s in steps}
    t0 = time.monotonic()
    emit({"type": "plan", "gene": gene, "deadline": deadline, "offline": offline,
          "snapshot_taken": snap.get("taken"),
          "steps": [{k: s[k] for k in ("id", "service", "tool", "why")} for s in steps]})

    async def do(step: Dict[str, Any]) -> None:
        sid = step["id"]
        try:
            if step.get("after"):
                await ready[step["after"]].wait()
            args = step["args"](results) if callable(step["args"]) else step["args"]
            if args is None:
                meta[sid] = {"source": "skipped"}
                emit({"type": "result", "id": sid, "source": "skipped", "seconds": 0, "data": None})
                return
            emit({"type": "start", "id": sid, "args": args, "at": round(time.monotonic() - t0, 2)})
            started = time.monotonic()
            data, source = None, "live"
            if offline:
                data, source = snap_results.get(sid), "snapshot"
                await asyncio.sleep(0.15)  # keep the trace readable when replaying
            else:
                try:
                    data = await _call(step["service"], step["tool"], args, deadline - (time.monotonic() - t0))
                except asyncio.TimeoutError:
                    data, source = None, "timeout"
                if _is_error(data) and sid in snap_results:
                    data, source = snap_results[sid], "snapshot"
            if data is None and source == "snapshot":
                source = "missing"
            results[sid] = data
            meta[sid] = {"source": source, "seconds": round(time.monotonic() - started, 1), "args": args}
            emit({"type": "result", "id": sid, "service": step["service"], "tool": step["tool"], "source": source,
                  "seconds": meta[sid]["seconds"], "data": data})
        finally:
            ready[sid].set()

    await asyncio.gather(*(do(s) for s in steps))
    facts = brief_facts(gene, results)
    text, by = None, "template"
    if llm:
        text = await llm_summary(gene, facts)
        by = f"copilot -p · {LLM_MODEL}" if text else by
    if not text:
        text = template_summary(gene, facts)
    emit({"type": "summary", "text": text, "by": by, "facts": facts})
    total = round(time.monotonic() - t0, 1)
    sources = [m["source"] for m in meta.values()]
    emit({"type": "done", "seconds": total, "calls": len(steps), "live": sources.count("live"),
          "snapshot": sources.count("snapshot"), "services": len({s["service"] for s in steps})})
    if record and not offline:
        live = {sid: results[sid] for sid, m in meta.items() if m["source"] == "live"}
        merged = dict(snap_results, **live)
        os.makedirs(SNAPSHOTS, exist_ok=True)
        with open(snapshot_path(gene), "w") as f:
            json.dump({"gene": gene, "taken": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), "results": merged},
                      f, indent=1, ensure_ascii=False)
    return {"gene": gene, "results": results, "meta": meta, "summary": text, "seconds": total}


# ---------------------------------------------------------------- briefing


def brief_facts(gene: str, r: Dict[str, Any]) -> Dict[str, Any]:
    """Small, citation-ready facts for the LLM (it never sees raw payloads)."""
    f: Dict[str, Any] = {"gene": gene}
    if PATHOGEN_LINKS.get(gene):
        f["known_link"] = f"{gene} is used by {PATHOGEN_LINKS[gene]} to enter human cells (curated in the explorer plan)"
    g = r.get("gene") if isinstance(r.get("gene"), dict) else {}
    ident = g.get("identity") or {}
    if ident:
        f["hpa"] = {"description": ident.get("Gene description"), "chromosome": ident.get("Chromosome"),
                    "protein_class": (ident.get("Protein class") or [])[:3],
                    "single_cell": (g.get("rna_single_cell") or {}).get("RNA single cell type specific nCPM")}
    t = r.get("tissues") if isinstance(r.get("tissues"), dict) else {}
    if t.get("top"):
        f["hpa_tissues_nTPM"] = {x["name"]: x["value"] for x in t["top"][:5]}
    p = r.get("topology") if isinstance(r.get("topology"), dict) else {}
    if p.get("predictions"):
        f["phobius"] = p["predictions"][0].get("summary")
    n = r.get("network") if isinstance(r.get("network"), dict) else {}
    if n.get("genes"):
        f["funcoup_partners"] = [x["gene"] for x in n["genes"] if not x.get("query")][:10]
    v = r.get("variants") if isinstance(r.get("variants"), dict) else {}
    if "variants_total" in v:
        f["swefreq_variants_in_swegen"] = v["variants_total"]
    for key, name in (("datasets", "data_repository"), ("virus_datasets", "data_repository_pathogen")):
        d = r.get(key) if isinstance(r.get(key), dict) else {}
        if "total_matches" in d:
            f[name] = {"matches": d["total_matches"], "titles": [i["title"] for i in d.get("items", [])[:3]]}
    pb = r.get("papers") if isinstance(r.get("papers"), dict) else {}
    if "matched_count" in pb:
        f["publications"] = {"matches": pb["matched_count"],
                             "titles": [x["title"] for x in pb.get("publications", [])[:3]]}
    gc = r.get("genomes") if isinstance(r.get("genomes"), dict) else {}
    if gc.get("counts"):
        f["pathogens_ena_sweden"] = gc["counts"]
    w = r.get("wastewater") if isinstance(r.get("wastewater"), dict) else {}
    if w.get("latest_by_site"):
        latest = {k: v.get("pmmov_normalised") for k, v in w["latest_by_site"].items()
                  if isinstance(v, dict) and v.get("pmmov_normalised") is not None}
        if latest:
            top = max(latest, key=latest.get)
            f["wastewater"] = {"sites": len(w["latest_by_site"]), "highest_site_now": top,
                               "weeks": len(w.get("weeks", []))}
    return f


async def llm_summary(gene: str, facts: Dict[str, Any]) -> Optional[str]:
    if not shutil.which("copilot") or os.getenv("EXPLORER_LLM", "1") in ("0", "false"):
        return None
    prompt = (
        "Write a 3-sentence briefing for a general audience at a SciLifeLab hackathon about the gene "
        f"{gene}. Use ONLY these facts, which came from SciLifeLab services via MCP tools, and name the "
        "service in brackets after each fact, e.g. [Human Protein Atlas]. Plain English, no markdown, "
        "no lists, no preamble, do not use any tools.\n\nFACTS:\n" + json.dumps(facts, ensure_ascii=False))
    with tempfile.TemporaryDirectory() as tmp:
        try:
            proc = await asyncio.create_subprocess_exec(
                "copilot", "-p", prompt, "--model", LLM_MODEL, "-s", cwd=tmp,
                stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
            out, _ = await asyncio.wait_for(proc.communicate(), LLM_TIMEOUT)
        except (asyncio.TimeoutError, OSError):
            try:
                proc.kill()
            except Exception:
                pass
            return None
    text = (out or b"").decode("utf-8", "replace").strip()
    return text if proc.returncode == 0 and 40 < len(text) < 1500 else None


def template_summary(gene: str, f: Dict[str, Any]) -> str:
    parts = []
    h = f.get("hpa") or {}
    if h.get("description"):
        parts.append(f"{gene} ({h['description']}) sits on chromosome {h.get('chromosome')} [Human Protein Atlas].")
    if f.get("hpa_tissues_nTPM"):
        parts.append("It is most expressed in " + ", ".join(list(f["hpa_tissues_nTPM"])[:3]) + " [Human Protein Atlas].")
    if f.get("phobius"):
        parts.append(f["phobius"] + " [Phobius].")
    if f.get("funcoup_partners"):
        parts.append("Its closest functional partners include " + ", ".join(f["funcoup_partners"][:4]) + " [FunCoup].")
    if f.get("wastewater"):
        parts.append(f"The linked virus is tracked in wastewater at {f['wastewater']['sites']} Swedish sites "
                     "[Swedish Pathogens Portal].")
    return " ".join(parts) or f"No results for {gene}."

#!/usr/bin/env python3
"""FunCoup 6 (funcoup.org) API helper: species, gene resolution, subnetworks, single links.

Standard library only. Every command calls the live API at https://funcoup.org, which is
slow (15-80 s per call) and sometimes stops answering for minutes.

Exit codes: 0 ok, 1 usage error (fix the command), 2 FunCoup call failed (tell the user),
3 the query ran but FunCoup has no links for it (a real, reportable answer).
"""
import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

BASE = "https://funcoup.org"
UA = {"User-Agent": "funcoup-skill/1.0 (python-urllib)"}
# Observed call times: 15-100 s for gene, species, network and link-detail calls. 300 s leaves
# room for a busy server without hanging an agent indefinitely.
TIMEOUT_S = 300
# One retry: the server sometimes stalls for minutes, so more retries mostly add waiting.
RETRIES = 1
RETRY_WAIT_S = 15
# MaxLink and TOPAS compute statistics server-side; an 8-gene MaxLink query passed 240 s.
# 540 s stays under the 600 s Bash limit an agent can request; no retry (a rerun repeats it).
SLOW_TIMEOUT_S = 540
# The species list (641 entries) takes about 70 s to fetch and changes only with a release.
CACHE = Path.home() / ".cache" / "funcoup-skill"
SPECIES_TTL_S = 7 * 24 * 3600
# Output limits keep tables readable in an agent's context: long descriptions and evidence
# lists (miRNA and TF IDs can run to hundreds) are cut, not dropped silently.
DESC_CHARS = 70
DETAIL_CHARS = 400

EVIDENCE = {
    "DOM": "domain-domain interaction", "GIN": "genetic interaction profile",
    "GRG": "gene regulation (ChIP-seq)", "MEX": "mRNA co-expression",
    "MIR": "shared miRNA regulation", "PEX": "protein co-expression",
    "PHP": "phylogenetic profile", "PIN": "physical interaction",
    "SCL": "subcellular co-localization", "TFB": "shared TF binding",
}
ALGOS = ("group", "local", "maxlink", "topas")


def die(msg, code=1):
    print("ERROR:", msg, file=sys.stderr)
    if code == 2:
        print("The FunCoup call failed. Tell the user; don't answer from memory.", file=sys.stderr)
    sys.exit(code)


def get(path, timeout=TIMEOUT_S, retries=RETRIES):
    url = BASE + path
    print("# GET", urllib.parse.unquote(url)[:400], file=sys.stderr)
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", "replace").strip()
            if "No links could be found" in body:
                die("FunCoup found no links for this query at these settings. "
                    "Lower --conf (minimum 0.5), add --depth 1, or check the genes with `resolve`.", 3)
            if e.code < 500 or attempt == retries:
                die(f"HTTP {e.code} for {url[:300]}: {body[:200] or 'no message'}. FunCoup answers "
                    "most bad input (unknown gene, wrong species, bad parameter) with a bare HTTP 500.", 2)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as e:
            if attempt == retries:
                die(f"network error ({getattr(e, 'reason', e)}) for {url[:300]}. funcoup.org is often "
                    "slow or briefly unresponsive; try again in a few minutes.", 2)
        print(f"# retrying in {RETRY_WAIT_S} s", file=sys.stderr)
        time.sleep(RETRY_WAIT_S)


def q(s):
    return urllib.parse.quote(str(s), safe=",")


def split_genes(args):
    genes = []
    for a in args:
        genes += [g for g in a.replace(";", ",").replace(" ", ",").split(",") if g]
    if not genes:
        die("give at least one gene")
    return genes


# ---------------------------------------------------------------- species

def load_species():
    CACHE.mkdir(parents=True, exist_ok=True)
    f = CACHE / "species.json"
    if f.exists() and time.time() - f.stat().st_mtime < SPECIES_TTL_S:
        return json.loads(f.read_text())
    data = json.loads(get("/api/json/species/"))
    f.write_text(json.dumps(data))
    return data


def species_name(taxid):
    try:
        sp = load_species().get(str(taxid))
    except SystemExit:
        return "?"
    return f"{sp['name']} [{sp['origin']}]" if sp else "not in FunCoup"


def cmd_species(text):
    data = load_species()
    ev = {k: v for k, v in data.items() if v["origin"] == "Evidence"}
    print(f"FunCoup 6: {len(data)} species, {len(ev)} evidence-based, "
          f"{len(data) - len(ev)} orthology-transferred")
    if text:
        t = text.lower()
        rows = {k: v for k, v in data.items()
                if t == k or t in v["name"].lower() or t in (v["common_name"] or "").lower()}
        if not rows:
            print(f"No species matches '{text}'. FunCoup covers the 23 evidence species and the "
                  "InParanoiDB 9 species; a closely related species may stand in (say so).")
            return
    else:
        rows = ev
        print("Evidence-based species (search a name to find orthology-transferred ones):")
    print("taxid\tname\tcommon name\torigin")
    for k, v in sorted(rows.items(), key=lambda kv: kv[1]["name"]):
        print(f"{k}\t{v['name']}\t{v['common_name']}\t{v['origin']}")


# ---------------------------------------------------------------- genes

def gene_lookup(genes, taxid):
    path = f"/api/json/gene/{q(','.join(genes))}&{q(taxid)}/"
    return json.loads(get(path))


def split_desc(desc):
    """'MLXIP_HUMAN MLX-interacting protein' -> ('MLXIP_HUMAN', 'MLX-interacting protein')."""
    entry, _, name = (desc or "").partition(" ")
    return (entry, name) if "_" in entry else ("", desc or "")


def cmd_resolve(genes, taxid):
    d = gene_lookup(genes, taxid)
    print(f"Species {taxid}: {species_name(taxid)}")
    print("status\tinput\tUniProt\tUniProt entry\tprotein name\tmatched as")
    for m in d.get("successfulMappings", []):
        print("\t".join(["OK", m["input"], m["output"], *split_desc(m.get("description")), m["type"]]))
    amb = d.get("ambiguousMappings", [])
    for group in amb:
        for m in group:
            print("\t".join(["AMBIGUOUS", m["input"], m["output"], *split_desc(m.get("description")), "name match"]))
    for g in d.get("unsuccessfulMappings", []):
        print(f"NOT FOUND\t{g}")
    if amb:
        die("ambiguous name(s) above: ask the user which protein they mean (FunCoup holds "
            "proteins only, so a microRNA or other non-coding name can match unrelated proteins)")


def resolve_for_query(genes, taxid, allow_missing=True):
    """Map inputs to UniProt IDs. Stop on ambiguity: the network endpoint would silently use
    every matching protein."""
    d = gene_lookup(genes, taxid)
    amb = d.get("ambiguousMappings", [])
    if amb:
        lines = [f"  {m['input']} -> {m['output']} ({' | '.join(x for x in split_desc(m.get('description')) if x)})"
                 for g in amb for m in g]
        die("ambiguous gene name(s); ask the user which one, then pass its UniProt ID:\n" + "\n".join(lines))
    missing = d.get("unsuccessfulMappings", [])
    if missing:
        print(f"# NOT FOUND in FunCoup for taxid {taxid}, left out: {', '.join(missing)}", file=sys.stderr)
        if not allow_missing:
            die(f"not found: {', '.join(missing)}")
    ids, label = [], {}
    for m in d.get("successfulMappings", []):
        if m["output"] not in ids:
            ids.append(m["output"])
        label.setdefault(m["output"], m["input"])
    if not ids:
        die("none of the genes were found in FunCoup for this species. Check the taxid with "
            "`species`; orthology-transferred species accept UniProt IDs only.")
    return ids, label, missing


# ---------------------------------------------------------------- network

def network_json(ids, taxid, conf, grg, slot, nodes, algo, prio, compare, ind, orth):
    comp = ",".join(compare) if compare else "''"
    path = (f"/api/json/network/{q(','.join(ids))}&{q(taxid)}&{conf}&{grg}&{slot}&{nodes}&{algo}"
            f"&{prio}&{q(comp)}&{ind}&{orth}/")
    slow = algo in ("maxlink", "topas")
    print(f"# {algo} search; this can take {'up to 9 minutes' if slow else '1-2 minutes'}", file=sys.stderr)
    d = get(path, timeout=SLOW_TIMEOUT_S if slow else TIMEOUT_S, retries=0 if slow else RETRIES)
    return json.loads(d), BASE + path


def symbol(n):
    m = n.get("mappings") or {}
    return m.get("Gene_Symbol") or m.get("queryId") or n.get("uniprotID") or "?"


def link_parts(key, link, nodes):
    a, b = key.split("|")
    d = link.get("direction", 0)
    if d == 2:
        a, b, arrow = b, a, "->"
    elif d == 3:
        arrow = "->"
    elif d == 5:
        arrow = "<->"
    else:
        arrow = "--"
    return a, b, arrow


def top_llrs(items, n=3):
    pos = sorted(((e["type"], float(e["llr"])) for e in items if float(e["llr"]) > 0),
                 key=lambda x: -x[1])
    return ", ".join(f"{t} {v:.2f}" for t, v in pos[:n]) or "-"


def known_label(s):
    return {"This": "known", "Other": "known (other class)"}.get(s.get("known"), "predicted")


def print_network(d, url, params, top):
    nodes, links = d["nodes"], d["links"]
    fl = {k: l for k, l in links.items() if l.get("value") != "orthoLink"}
    ortho = [k for k, l in links.items() if l.get("value") == "orthoLink"]
    query = {k for k, n in nodes.items() if str(n.get("queryNode")) == "True"}
    taxa = {n["species"]["taxId"] for n in nodes.values()}
    print("# FunCoup 6 subnetwork | " + " | ".join(f"{k}={v}" for k, v in params.items()))
    print(f"# API: {url}")
    n_dir = sum(1 for l in fl.values() if l.get("direction"))
    status = [l["scoresPerGoldStandard"].get("known") for l in fl.values()]
    print(f"{len(nodes)} genes ({len(query)} query), {len(fl)} links: {n_dir} directed; "
          f"{status.count('This')} known, {status.count('Other')} known (other class), "
          f"{len(status) - status.count('This') - status.count('Other')} predicted"
          + (f", {len(ortho)} ortholog pairs" if ortho else ""))

    qlinks = {k: 0 for k in nodes}
    for key in fl:
        a, b = key.split("|")
        if b in query:
            qlinks[a] += 1
        if a in query:
            qlinks[b] += 1
    print("\nGENES (* = query; qlinks = links to query genes)")
    hdr = "gene\tUniProt\tEnsembl\tdegree\tqlinks"
    ml = any(n.get("maxlinkScore") not in (None, "-", "") for n in nodes.values())
    if ml:
        hdr += "\tmaxlink_in\tmaxlink_FDR"
    if len(taxa) > 1:
        hdr += "\ttaxid"
    print(hdr + "\tdescription")
    order = sorted(nodes, key=lambda k: (k not in query, -qlinks[k], -int(nodes[k].get("degree") or 0)))
    for k in order:
        n = nodes[k]
        m = n.get("mappings") or {}
        row = [("*" if k in query else "") + symbol(n), m.get("UniProtID", ""), m.get("Ensembl", ""),
               str(n.get("degree", "")), str(qlinks[k])]
        if ml:
            row += [str(n.get("maxlinkScore", "")), str(n.get("maxlinkFdr", ""))]
        if len(taxa) > 1:
            row.append(str(n["species"]["taxId"]))
        print("\t".join(row + [(n.get("description") or "")[:DESC_CHARS]]))

    print(f"\nLINKS (sorted by PPV, then FBS; showing {min(top, len(fl))} of {len(fl)})")
    print("gene A\tdir\tgene B\tlink class\tPPV\tFBS\tstatus\ttop evidence (LLR)\tsource species (LLR)")
    rows = sorted(fl.items(), key=lambda kv: (-float(kv[1]["scoresPerGoldStandard"]["ppv"]),
                                               -float(kv[1]["scoresPerGoldStandard"]["fbs"])))
    for key, l in rows[:top]:
        s = l["scoresPerGoldStandard"]
        a, b, arrow = link_parts(key, l, nodes)
        print("\t".join([symbol(nodes[a]), arrow, symbol(nodes[b]), s["type"], f"{float(s['ppv']):.3f}",
                         str(s["fbs"]), known_label(s), top_llrs(s.get("evidenceLlrs", [])),
                         top_llrs(s.get("evidenceSpecies", []), 2)]))
    if ortho:
        print("\nORTHOLOG PAIRS")
        for key in ortho:
            a, b = key.split("|")
            print(f"{symbol(nodes[a])} ({nodes[a]['species']['taxId']})\t~\t"
                  f"{symbol(nodes[b])} ({nodes[b]['species']['taxId']})")
    print("\n# Source: FunCoup 6 (Buzzao et al. 2025, NAR 53:D658), https://funcoup.org, CC BY-SA 4.0")


def cmd_network(genes, o):
    taxid = o["species"]
    algo = o["algo"]
    if algo not in ALGOS:
        die(f"--algo must be one of {', '.join(ALGOS)}")
    conf = float(o["conf"])
    if not 0.5 <= conf <= 1:
        die("--conf (PPV) must be between 0.5 and 1")
    depth = int(o["depth"])
    if algo in ("group", "local") and not 0 <= depth <= 3:
        die("--depth must be 0-3")
    if depth == 0 and len(genes) < 2 and algo in ("group", "local"):
        die("--depth 0 returns only links among the query genes; give at least two genes")
    if algo in ("maxlink", "topas") and len(genes) < 2:
        die(f"{algo} needs a list of related genes (ideally 10 or more), not one gene")
    nodes = int(o["nodes"])
    if not 1 <= nodes <= 50:
        die("--nodes must be 1-50 (the website's range)")
    # The API reuses the depth parameter: MaxLink takes its hypergeometric cutoff there, TOPAS its
    # maximum number of connectors on a shortest path between two seeds.
    slot = {"maxlink": o["maxlink_p"], "topas": o["connectors"]}.get(algo, depth)
    compare = [c for c in (o["compare"] or "").split(",") if c]
    if o["no_resolve"]:
        ids, missing = genes, []
    else:
        ids, _, missing = resolve_for_query(genes, taxid)
    params = {"query": ",".join(genes), "taxid": f"{taxid} ({species_name(taxid)})", "algo": algo,
              "PPV>=": conf}
    if algo in ("group", "local"):
        params.update({"depth": depth, "nodes/step": nodes})
    if algo == "group":
        params["common-neighbours"] = "off" if o["no_common"] else "on"
    if algo == "maxlink":
        params.update({"hypergeom p": o["maxlink_p"], "max candidates": nodes})
    if algo == "topas":
        params["max connectors"] = o["connectors"]
    params["direction LLR>"] = o["grg"]
    if compare:
        params["compare"] = ",".join(compare)
        params["species-specific evidence"] = "off" if o["transferred_evidence"] else "on"
        params["align orthologs only"] = "on" if o["align_orthologs"] else "off"
    if missing:
        params["not found"] = ",".join(missing)
    d, url = network_json(ids, taxid, conf, o["grg"], slot, nodes, algo,
                          "off" if o["no_common"] else "on", compare,
                          "off" if o["transferred_evidence"] else "on",
                          "on" if o["align_orthologs"] else "off")
    if o["save"]:
        Path(o["save"]).write_text(json.dumps(d))
        print(f"# raw JSON saved to {o['save']}", file=sys.stderr)
    if o["tissue"]:
        d, params["tissue"] = filter_tissue(d, o["tissue"])
    print_network(d, url, params, int(o["top"]))
    if o["enrich"]:
        print()
        fl = [k for k, n in d["nodes"].items() if str(n["species"]["taxId"]) == str(taxid)]
        print_enrichment(fl, taxid, int(o["top"]), "the subnetwork above")


def filter_tissue(d, text):
    """Keep query genes plus genes annotated (HPA/Bgee) as expressed in a matching tissue,
    as the website's tissue filter does. Links themselves are not tissue-specific."""
    t = text.lower()
    all_t = sorted({x for n in d["nodes"].values() for x in n.get("tissues") or []})
    hits = [x for x in all_t if t in x.lower()]
    if not hits:
        die(f"no gene here has a tissue matching '{text}'. Tissues in this network: "
            + (", ".join(all_t[:80]) or "none (no tissue annotation for this species)"))
    keep = {k for k, n in d["nodes"].items() if str(n.get("queryNode")) == "True"
            or any(x in hits for x in n.get("tissues") or [])}
    dropped = len(d["nodes"]) - len(keep)
    nodes = {k: n for k, n in d["nodes"].items() if k in keep}
    links = {k: l for k, l in d["links"].items() if all(x in keep for x in k.split("|"))}
    for k, n in nodes.items():
        n["degree"] = sum(1 for key in links if k in key.split("|") and links[key].get("value") != "orthoLink")
    return {"nodes": nodes, "links": links}, f"{'/'.join(hits)} ({dropped} genes without it removed)"


# ---------------------------------------------------------------- single link

def cmd_link(a, b, taxid, details):
    ids, label, missing = resolve_for_query([a, b], taxid, allow_missing=False)
    if len(ids) < 2:
        die(f"{a} and {b} map to the same protein ({ids[0]})")
    d, url = network_json(ids, taxid, 0.5, 1, 0, 15, "group", "on", [], "on", "on")
    nodes = d["nodes"]
    by_uni = {(n.get("mappings") or {}).get("UniProtID"): k for k, n in nodes.items()}
    ka, kb = by_uni.get(ids[0]), by_uni.get(ids[1])
    key = next((k for k in (f"{ka}|{kb}", f"{kb}|{ka}") if k in d["links"]), None)
    if not key:
        die(f"no FunCoup link between {a} and {b} at PPV >= 0.5, the lowest cutoff the API allows", 3)
    l = d["links"][key]
    s = l["scoresPerGoldStandard"]
    x, y, arrow = link_parts(key, l, nodes)
    print(f"{symbol(nodes[x])} {arrow} {symbol(nodes[y])}   species {taxid} ({species_name(taxid)})")
    print(f"link class: {s['type']}   PPV {float(s['ppv']):.3f}   FBS {s['fbs']}   {known_label(s)}"
          + ("\n(PPV is a floor set by gold standard membership: 0.85/0.90/0.95/1.0 for a pair in "
             "1/2/3/4+ gold standards, not estimated from the evidence)" if s.get("isPPVgoldstandard") else ""))
    if arrow != "--":
        print("direction: " + ("both ways" if arrow == "<->" else
              f"{symbol(nodes[x])} regulates {symbol(nodes[y])}") + " (ChIP-seq GRG evidence and/or regulatory gold standard)")
    print("\nevidence type\tLLR\tmeaning")
    for e in sorted(s.get("evidenceLlrs", []), key=lambda e: -float(e["llr"])):
        if float(e["llr"]) != 0:
            print(f"{e['type']}\t{float(e['llr']):+.3f}\t{EVIDENCE.get(e['type'], '')}")
    sp = [e for e in s.get("evidenceSpecies", []) if float(e["llr"]) != 0]
    if sp:
        print("\nsource species\tLLR")
        for e in sorted(sp, key=lambda e: -float(e["llr"])):
            print(f"{e['type']}\t{float(e['llr']):+.3f}")
    print("\n(positive LLR supports the link, negative argues against it; the API returns only "
          "the strongest link class)")
    if details:
        dd = json.loads(get(f"/api/json/linkdetails/{key.split('|')[0]}&{key.split('|')[1]}&{q(s['type'])}/"))
        print("\nEVIDENCE DETAILS (datasets behind each LLR)")
        print("evidence\tLLR\tfrom species\tdetail")
        for ev in dd.get("evidenceDetails", []):
            info = re.sub(r"<[^>]+>", "", str(ev.get("info", "")))
            print(f"{ev.get('type', '?')}\t{ev.get('llr', '?')}\t{ev.get('species', '')}\t{info[:DETAIL_CHARS]}{'...' if len(info) > DETAIL_CHARS else ''}")
    print(f"\n# API: {url}")
    print("# Source: FunCoup 6 (Buzzao et al. 2025, NAR 53:D658), https://funcoup.org, CC BY-SA 4.0")


# ---------------------------------------------------------------- enrichment

def internal_ids(uniprots, taxid):
    body = get(f"/api/tsv/geneQuery/{q(taxid)}&{q(','.join(uniprots))}/").decode("utf-8", "replace")
    ids = {}
    for line in body.splitlines():
        f = line.split("\t")
        if len(f) >= 3 and not line.startswith("#") and f[2] in uniprots:
            ids[f[2]] = f[1]
    return ids


def print_enrichment(ids, taxid, top, label):
    sp = load_species().get(str(taxid))
    if sp and sp["origin"] != "Evidence":
        die("pathway enrichment exists only for the 23 evidence-based species, not for "
            f"orthology-transferred {sp['name']}")
    d = json.loads(get(f"/enrichment/{q(','.join(ids))}&{q(taxid)}"))
    per = d.get("enrichmentsPerSpecies") or []
    if not per:
        die("FunCoup returned no enrichment block for this species", 2)
    s = per[0]
    rows = s.get("pathways", [])
    n_a = sum(isinstance(r.get("anubix"), dict) for r in rows)
    n_e = sum(isinstance(r.get("ease"), dict) for r in rows)
    print(f"# KEGG enrichment of {len(ids)} genes ({label}), {s.get('speciesName')}; "
          "ANUBIX = network crosstalk (links at the server's fixed PPV cutoff, 0.95 per the paper), "
          "EASE = gene overlap; FWER < 0.05 only")
    print(f"{len(rows)} pathways significant: {n_a} by ANUBIX, {n_e} by EASE, "
          f"{sum(isinstance(r.get('anubix'), dict) and isinstance(r.get('ease'), dict) for r in rows)} by both")
    if not rows:
        print("No KEGG pathway is significant at FWER < 0.05 with either method.")
        return
    print(f"\nKEGG\tpathway\tANUBIX FWER\tcrosstalk obs/exp\tEASE FWER\toverlap   (showing {min(top, len(rows))})")
    code = s.get("speciesNameShort", "map")
    for r in rows[:top]:
        a, e = r.get("anubix"), r.get("ease")
        print("\t".join([code + r["pathway_id"], r["pathway_name"],
                         f"{a['fwer']:.1e}" if isinstance(a, dict) else "-",
                         f"{a['observed_crosstalk']}/{a['expected_crosstalk']}" if isinstance(a, dict) else "-",
                         f"{e['fwer']:.1e}" if isinstance(e, dict) else "-",
                         str(e["overlap"]) if isinstance(e, dict) else "-"]))
    print("\n# Source: FunCoup 6 enrichment (ANUBIX: Castresana-Aguirre et al. 2020; EASE), KEGG; "
          "https://funcoup.org")


def cmd_enrich(genes, taxid, top):
    uni, _, missing = resolve_for_query(genes, taxid)
    ids = internal_ids(uni, taxid)
    lost = [u for u in uni if u not in ids]
    if lost:
        print(f"# no internal FunCoup ID for {', '.join(lost)}, left out", file=sys.stderr)
    if not ids:
        die("none of the genes could be mapped for enrichment")
    print_enrichment(list(ids.values()), taxid, top,
                     "input list" + (f"; not found: {', '.join(missing + lost)}" if missing or lost else ""))


# ---------------------------------------------------------------- main

USAGE = """usage:
  funcoup.py species [TEXT]
  funcoup.py resolve GENES -s TAXID
  funcoup.py network GENES -s TAXID [--conf 0.95] [--depth 1] [--nodes 15]
             [--algo group|local|maxlink|topas] [--no-common] [--maxlink-p 0.05]
             [--connectors 2] [--grg 1] [--compare TAXID[,TAXID]] [--transferred-evidence]
             [--align-orthologs] [--tissue TEXT] [--enrich] [--top 60] [--save FILE.json]
             [--no-resolve]
  funcoup.py link GENE_A GENE_B -s TAXID [--details]
  funcoup.py enrich GENES -s TAXID [--top 60]
GENES: comma- or space-separated symbols, UniProt, Ensembl or NCBI gene IDs."""

FLAGS = {"--enrich", "--no-common", "--transferred-evidence", "--align-orthologs", "--no-resolve", "--details"}
# Defaults match the funcoup.org search form; --top 60 rows covers a default network
# (15 genes per step rarely gives more than 60 links) without flooding the context.
DEFAULTS = {"species": "", "conf": "0.95", "depth": "1", "nodes": "15", "algo": "group",
            "maxlink_p": "0.05", "connectors": "2", "grg": "1", "compare": "", "top": "60",
            "save": "", "tissue": "", "no_common": False, "transferred_evidence": False,
            "align_orthologs": False, "no_resolve": False, "details": False, "enrich": False}


def parse(argv):
    pos, o, i = [], dict(DEFAULTS), 0
    while i < len(argv):
        a = argv[i]
        if a in FLAGS:
            o[a[2:].replace("-", "_")] = True
        elif a in ("-s", "--species"):
            o["species"] = argv[i + 1]
            i += 1
        elif a.startswith("--"):
            k = a[2:].replace("-", "_")
            if k not in DEFAULTS or i + 1 >= len(argv):
                die(f"unknown or incomplete option {a}\n{USAGE}")
            o[k] = argv[i + 1]
            i += 1
        else:
            pos.append(a)
        i += 1
    return pos, o


def main(argv):
    if not argv or argv[0] in ("-h", "--help"):
        print(USAGE)
        return
    cmd, rest = argv[0], argv[1:]
    pos, o = parse(rest)
    if cmd in ("resolve", "network", "link", "enrich") and not o["species"]:
        die("give the species as an NCBI taxid with -s (human 9606, mouse 10090); find it with `species NAME`")
    if cmd == "species":
        cmd_species(" ".join(pos))
    elif cmd == "resolve":
        cmd_resolve(split_genes(pos), o["species"])
    elif cmd == "network":
        cmd_network(split_genes(pos), o)
    elif cmd == "link":
        g = split_genes(pos)
        if len(g) != 2:
            die("link takes exactly two genes")
        cmd_link(g[0], g[1], o["species"], o["details"])
    elif cmd == "enrich":
        cmd_enrich(split_genes(pos), o["species"], int(o["top"]))
    else:
        die(f"unknown command {cmd}\n{USAGE}")


if __name__ == "__main__":
    main(sys.argv[1:])

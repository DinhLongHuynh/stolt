import json
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from pathlib import Path

BASE = "https://www.proteinatlas.org"
SEARCH = BASE + "/api/search_download.php"
UA = {"User-Agent": "hpa-skill/1.2 (python-urllib)"}
COLUMNS_MD = Path(__file__).resolve().parent.parent / "references" / "columns.md"


TIMEOUT_S = 120
RETRIES = 2
DEFAULT_LIMIT = 50

# group -> (columns.md variable, tau code, summary codes, unit)
GROUPS = {
    "tissue": ("TISSUE_RNA", "t_RNA__tau", "rnats,rnatd,rnatss,rnatsm", "nTPM"),
    "sc": ("SC_RNA", "sc_RNA__tau", "rnascs,rnascd,rnascss,rnascsm", "nCPM"),
    "blood": ("BLOOD_RNA", "blood_RNA__tau", "rnabcs,rnabcd,rnabcss,rnabcsm,rnabls,rnablsm", "nTPM"),
    "brain": ("BRAIN_RNA", "brain_RNA__tau", "rnabrs,rnabrd,rnabrss,rnabrsm", "nTPM"),
    "brain_sn": ("BRAIN_SN_RNA", "Brain_sn_RNA__tau", "rnasnbs,rnasnbd,rnasnbss,rnasnbsm", "nCPM"),
    "ms": ("TISSUE_MS", "t_ms__tau", "prts,prtd,prtss,prtsm", "MS intensity"),
    "celltype_ms": ("CELLTYPE_MS", "ct_dvp__tau", "prcts,prctd,prctss,prctsm", "MS intensity"),
}


def die(msg, network=False):
    """Exit 2 on a failed HPA call (tell the user), 1 on a usage error (fix the command)."""
    print("ERROR:", msg, file=sys.stderr)
    if network:
        print("The HPA call failed. Tell the user; don't answer from memory.", file=sys.stderr)
        sys.exit(2)
    sys.exit(1)


def get(url, params=None, want_headers=False):
    if params:
        url = url + "?" + urllib.parse.urlencode(params)
    print("# GET", urllib.parse.unquote(url)[:300], file=sys.stderr)
    for attempt in range(RETRIES + 1):
        try:
            req = urllib.request.Request(url, headers=UA)
            with urllib.request.urlopen(req, timeout=TIMEOUT_S) as r:
                body = r.read()
                return (body, dict(r.headers)) if want_headers else body
        except urllib.error.HTTPError as e:
            if e.code == 400:
                die(f"HTTP 400 for {url[:200]}: search_download needs search, format, columns and compress")
            if e.code < 500 or attempt == RETRIES:
                die(f"HTTP {e.code} for {url[:200]}", network=True)
        except (urllib.error.URLError, TimeoutError) as e:
            if attempt == RETRIES:
                die(f"network error ({getattr(e, 'reason', e)}) for {url[:200]}", network=True)
        wait = 2 ** (attempt + 1)
        print(f"# retrying in {wait} s", file=sys.stderr)
        time.sleep(wait)


def search(query, columns, want_count=False):
    body, headers = get(SEARCH, {"search": query, "format": "json",
                                  "columns": columns, "compress": "no"}, want_headers=True)
    rows = json.loads(body) if body.strip() else []
    if want_count:
        n = {k.lower(): v for k, v in headers.items()}.get("x-total-results")
        return rows, int(n) if n is not None else len(rows)
    return rows


def group_codes(var):
    text = COLUMNS_MD.read_text(encoding="utf-8")
    m = re.search(rf"^{var}='([^']*)'", text, re.M)
    if not m:
        die(f"{var} not found in {COLUMNS_MD}")
    return m.group(1)


def num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def need_ensg(ensg):
    if not re.fullmatch(r"ENSG\d{11}", ensg or ""):
        die(f"'{ensg}' is not an Ensembl gene ID (ENSG + 11 digits); run `resolve` first")


def gene_json(ensg):
    need_ensg(ensg)
    return json.loads(get(f"{BASE}/{ensg}.json"))


def release():
    """Current release from the releases page; 'unknown' if it can't be read."""
    try:
        html = get(f"{BASE}/about/releases").decode("utf-8", "replace")
        m = re.search(r"version (\d+\.\d+)", html)
        return m.group(1) if m else "unknown"
    except SystemExit:
        return "unknown (check https://www.proteinatlas.org/about/releases)"


# ---------------------------------------------------------------- commands

def cmd_resolve(q):
    if re.fullmatch(r"ENSG\d{11}", q.upper()) or re.fullmatch(r"[OPQ]\d[A-Z0-9]{3}\d|[A-NR-Z]\d[A-Z][A-Z0-9]{2}\d", q.upper()):
        rows = search(q.upper(), "g,gs,eg,up,gd")
    else:
        rows = search(f"gene_name:{q}", "g,gs,eg,up,gd")
    Q = q.upper()
    exact = [r for r in rows if (r["Gene"] or "").upper() == Q or r["Ensembl"] == Q
             or Q in [u.upper() for u in r.get("Uniprot") or []]]
    syn = [r for r in rows if r not in exact and Q in [s.upper() for s in r.get("Gene synonym") or []]]
    for label, group in (("EXACT", exact), ("SYNONYM", syn)):
        for r in group:
            print(f"{label}: {r['Gene']}  {r['Ensembl']}  UniProt {r.get('Uniprot')}  "
                  f"synonyms {r.get('Gene synonym')}  | {r.get('Gene description')}")
    others = [r["Gene"] for r in rows if r not in exact and r not in syn]
    if not exact and not syn:
        print("NO MATCH for", q, "- check the spelling or try a UniProt accession.")
    if not exact and len(syn) > 1:
        print("AMBIGUOUS: several genes list this as a synonym; ask the user which one.")
    if others:
        print("other hits (not this gene):", others)


SUMMARY_FIELDS = [
    ("Identity", ["Gene", "Gene description", "Gene synonym", "Uniprot", "Chromosome",
                  "Position", "Protein class", "Evidence"]),
    ("RNA, tissue (consensus)", ["RNA tissue specificity", "RNA tissue distribution",
                                 "RNA tissue specificity score", "RNA tissue specific nTPM"]),
    ("RNA, single cell type", ["RNA single cell type specificity", "RNA single cell type distribution",
                               "RNA single cell type specificity score", "RNA single cell type specific nCPM"]),
    ("RNA, blood immune cells", ["RNA blood cell specificity", "RNA blood cell specific nTPM",
                                 "RNA blood lineage specificity", "RNA blood lineage specific nTPM"]),
    ("RNA, brain", ["RNA brain regional specificity", "RNA brain regional specific nTPM",
                    "RNA single nuclei brain specificity", "RNA single nuclei brain specific nCPM"]),
    ("RNA, cancer (TCGA)", ["RNA cancer specificity", "RNA cancer specific pTPM"]),
    ("RNA, tissue cell type enrichment (bulk deconvolution, NOT single cell)",
     ["RNA tissue cell type enrichment"]),
    ("Protein, antibody staining (IHC)", ["Reliability (IH)", "Antibody"]),
    ("Protein, mass spectrometry (NOT IHC)", ["Protein tissue specificity", "Protein tissue specific Intensity",
                                              "Protein cell type specificity", "Protein cell type specific Intensity"]),
    ("Subcellular (IF; reliability is gene-level, see pitfall 6)",
     ["Subcellular main location", "Subcellular additional location", "Reliability (IF)",
      "CCD Protein", "CCD Transcript"]),
    ("Secretion and blood", ["Secretome location", "Secretome function",
                             "Blood concentration - Conc. blood IM [pg/L]",
                             "Blood concentration - Conc. blood MS [pg/L]"]),
]


def cmd_summary(ensg):
    d = gene_json(ensg)
    for section, keys in SUMMARY_FIELDS:
        print(f"== {section}")
        for k in keys:
            v = d.get(k)
            if k == "Secretome location" and v is None:
                v = "None (not predicted secreted)"
            print(f"  {k}: {v}")
    print("  note: '... specific nTPM' keys can be tissue GROUPS (e.g. 'brain'); the value is the"
          " highest member tissue. Use `panel` for real per-tissue levels.")
    print("== Cancer prognostics (cancers where either cohort is prognostic; both cohorts shown)")
    _print_prognostic(d, None, only_prognostic=True)
    print(f"== Cite: Human Protein Atlas v{release()}, {BASE}/{d['Ensembl']}-{d['Gene']}")


def cmd_panel(ensg, group, top=15):
    need_ensg(ensg)
    if group not in GROUPS:
        die(f"unknown group {group}; choose from {', '.join(GROUPS)}")
    var, tau, summ, unit = GROUPS[group]
    codes = group_codes(var).split(",")
    rows = search(ensg, ",".join(["g", "eg", tau, summ] + codes))
    if not rows:
        die(f"no row for {ensg}")
    r = rows[0]
    vals, other = [], {}
    for k, v in r.items():
        if k.endswith("]"):
            vals.append((k, num(v)))
        elif k not in ("Gene", "Ensembl"):
            other[k] = v
    print(f"{r['Gene']} {r['Ensembl']} | {group} ({unit})")
    for k, v in other.items():
        print(f"  {k}: {v}")
    if len(vals) != len(codes):
        print(f"  WARNING: asked for {len(codes)} columns, got {len(vals)} (a code was dropped)")
    mix = [kv for kv in vals if "total PBMC" in kv[0]]
    ranked = sorted((kv for kv in vals if kv not in mix and kv[1] is not None), key=lambda x: -x[1])
    for k, v in ranked[:top]:
        print(f"  {v:>14,.1f}  {k}")
    for k, v in mix:
        print(f"  (mixture, not a cell type) {k}: {v}")
    if unit != "MS intensity":
        print(f"  below 1 {unit}: {sum(v < 1 for _, v in ranked)} of {len(ranked)}")
    nulls = [k for k, v in vals if v is None]
    if nulls:
        print(f"  no value (not measured): {len(nulls)}")


def cmd_ihc(ensg, tissues):
    need_ensg(ensg)
    cols = ["g", "relih", "secl", group_codes("TISSUE_IHC")] + [f"ct_APE_{t}" for t in tissues]
    r = search(ensg, ",".join(cols))[0]
    print(f"{r['Gene']} | IHC reliability: {r.get('Reliability (IH)')} | secretome: "
          f"{r.get('Secretome location') or 'None (not predicted secreted)'}")
    by, cells = {}, {}
    for k, v in r.items():
        if k.startswith("Tissue Annotation (IH)"):
            by.setdefault(v or "not annotated", []).append(k.split(" - ", 1)[1])
        elif k.startswith("Tissue Cell type Annotation (IH)") and v:
            cells[k.split(" - ", 1)[1]] = v
    for lvl in ["high", "medium", "low", "not detected", "not annotated"]:
        print(f"  {lvl} ({len(by.get(lvl, []))}): {', '.join(by.get(lvl, []))}")
    if tissues:
        valid = [c[len("t_APE_"):] for c in group_codes("TISSUE_IHC").split(",")]
        bad = [t for t in tissues if t not in valid]
        if bad:
            print(f"  WARNING: no such IHC tissue {bad}. Valid names: {', '.join(valid)}")
        print("  cell types (keys like 'skin 1', 'stomach 2' are separate samples of one tissue):")
        for k, v in cells.items():
            print(f"    {v:>12}  {k}")
        if not cells and not bad:
            print("    none annotated for these tissues")


def _print_prognostic(d, cancer_text, only_prognostic):
    by = {}
    for k, v in d.items():
        m = re.match(r"Cancer prognostics - (.+) \((TCGA|validation)\)$", k)
        if m:
            by.setdefault(m.group(1), {})[m.group(2)] = v
    shown = 0
    for cancer, cohorts in sorted(by.items()):
        if cancer_text and cancer_text.lower() not in cancer.lower():
            continue
        if only_prognostic and not any(v and v.get("is_prognostic") for v in cohorts.values()):
            continue
        shown += 1
        parts = []
        for c in ("TCGA", "validation"):
            v = cohorts.get(c, "absent")
            if v == "absent":
                parts.append(f"{c}: no cohort")
            elif v is None:
                parts.append(f"{c}: no data")
            else:
                parts.append(f"{c}: {(v.get('prognostic type') or '-')}, {v.get('prognostic')}, p={v.get('p_val')}")
        print(f"  {cancer} | " + " | ".join(parts))
    if not shown and not cancer_text:
        print("  none")
    elif not shown:
        print(f"  no cancer matching '{cancer_text}'. Available: {'; '.join(sorted(by))}")


def cmd_prognostic(ensg, cancer_text):
    d = gene_json(ensg)
    print(f"{d['Gene']} {d['Ensembl']} | TCGA RNA, Kaplan-Meier log-rank, HPA cut-off p < 0.001")
    _print_prognostic(d, cancer_text, only_prognostic=False)


def cmd_cancer_ihc(ensg):
    need_ensg(ensg)
    root = ET.fromstring(get(f"{BASE}/{ensg}.xml"))
    blocks = [(ab.get("id"), te) for ab in root.iter("antibody")
              for te in ab.findall("tissueExpression") if te.get("assayType") == "cancer"]
    if not blocks:
        print("no cancer IHC in HPA for this gene")
        return
    print(f"{len(blocks)} antibodies. They can disagree: report each one, don't pick the one you like.")
    for ab_id, te in blocks:
        print(f"== antibody {ab_id}")
        s = te.find("summary")
        if s is not None:
            print("  summary:", (s.text or "").strip())
        for data in te.findall("data"):
            t = data.findtext("tissue")
            for tc in data.findall("tissueCell"):
                lv = {l.text: int(l.get("count", 0)) for l in tc.findall("level") if l.get("type") == "staining"}
                n = sum(lv.values())
                print(f"  {t} ({n} patients): " + ", ".join(f"{k} {v}" for k, v in lv.items()))


def cmd_query(q, columns, limit):
    cols = columns or "g,eg,gd"
    rows, n = search(q, cols, want_count=True)
    print(f"x-total-results: {n}  | query: {q}")
    if n == 0:
        print("0 hits: check field names and category spelling in references/api.md")
    for r in rows[:limit]:
        print("  " + " | ".join(f"{v}" for v in r.values()))
    if n > limit:
        print(f"  ... {n - limit} more (raise --limit)")


def main(argv):
    if len(argv) < 2 or argv[1] in ("-h", "--help"):
        print(__doc__)
        return
    cmd, args = argv[1], argv[2:]

    def opt(name, default):
        if name in args:
            i = args.index(name)
            val = args[i + 1]
            del args[i:i + 2]
            return val
        return default

    if cmd == "resolve":
        cmd_resolve(args[0])
    elif cmd == "summary":
        cmd_summary(args[0])
    elif cmd == "panel":
        top = int(opt("--top", 15))
        cmd_panel(args[0], args[1], top)
    elif cmd == "ihc":
        cmd_ihc(args[0], args[1:])
    elif cmd == "prognostic":
        cmd_prognostic(args[0], " ".join(args[1:]) or None)
    elif cmd == "cancer-ihc":
        cmd_cancer_ihc(args[0])
    elif cmd == "query":
        cols = opt("--columns", None)
        limit = int(opt("--limit", DEFAULT_LIMIT))
        cmd_query(args[0], cols, limit)
    elif cmd == "columns":
        print(group_codes(GROUPS[args[0]][0] if args[0] in GROUPS else args[0]))
    elif cmd == "release":
        print(release())
    else:
        die(f"unknown command {cmd}. Commands: resolve summary panel ihc prognostic "
            "cancer-ihc query columns release")


if __name__ == "__main__":
    main(sys.argv)

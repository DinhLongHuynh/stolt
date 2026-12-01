# Phobius API reference

Server: https://phobius.sbc.su.se (FastAPI, version 2.0.0). OpenAPI: `/openapi.json`, interactive
docs: `/docs`, health: `/healthz`. Standalone package: `/download`.

## JSON API

`POST /api/predict`, `Content-Type: application/json`

| Field | Type | Meaning |
|---|---|---|
| `sequence` | string | One or more proteins in FASTA. A bare sequence (no `>`) gets id `UNNAMED` |
| `plot` | bool, default false | Add `svg`: per-residue posterior plot (~10 kB per protein) |

Response:
```json
{"predictions": [{
  "id": "P00533", "length": 1210, "transmembrane_count": 1,
  "signal_peptide": true, "cleavage_site": 24,
  "topology": "n8-19c24/25o646-667i",
  "features": [{"label": "n", "start": 1, "stop": 7}, {"label": "h", "start": 8, "stop": 19},
               {"label": "c", "start": 20, "stop": 24}, {"label": "C", "start": 25, "stop": 25},
               {"label": "O", "start": 26, "stop": 645}, {"label": "M", "start": 646, "stop": 667},
               {"label": "i", "start": 668, "stop": 1210}]}]}
```

`POST /api/predict.txt` (same body) returns the long UniProt-style feature table as text;
`?format=short` returns one line per protein: `ID  TM  SP(Y/0)  PREDICTION`.

Errors: HTTP 422 (empty sequence, FastAPI validation list in `detail`), 400 (`"Sequence 'x' is
10,001 residues; the limit is 10,000."`), 500 (`"Phobius failed: ..."` — caused by U, O or J).

### Feature labels

| Label | Meaning |
|---|---|
| `n`, `h`, `c` | signal peptide n-, h- (hydrophobic core) and c-region |
| `C` | first residue of the mature protein (after cleavage) |
| `M` | transmembrane helix |
| `i` | cytoplasmic |
| `o` | non-cytoplasmic loop (short) |
| `O` | non-cytoplasmic long domain (also used for whole proteins without TM/SP — meaningless there) |

### Topology string

```
[n<a>-<b>c<x>/<y>] <side> (<start>-<end><side>)*
```
- Optional signal peptide: h-region `a–b`, cleavage between `x` and `y` (`x` = last SP residue).
- `<side>` before each helix: `i` cytoplasmic, `o` non-cytoplasmic. The first side is the
  (mature) N-terminus; the last side is the C-terminus.
- Examples: `o31-58i70-96o…i` (GPCR, N-out, C-in); `n8-19c24/25o646-667i` (type I);
  `i21-43o` (type II / signal anchor); `n7-17c24/25o` (signal peptide only); `i` (nothing found).

Python parser:
```python
import re
m = re.match(r"^(?:n(\d+)-(\d+)c(\d+)/(\d+))?([io])((?:\d+-\d+[io])*)$", topology)
helices = re.findall(r"(\d+)-(\d+)([io])", m.group(6))   # each with the side that follows it
```

## Web-form API (constrained and PolyPhobius)

`POST /predict`, `multipart/form-data`, returns an HTML page. Ask for `format=short` and read the
`<pre>` block; the page text also lists the applied constraints or the number of homologues.

| Field | Values |
|---|---|
| `protseq` | FASTA text (or `protfile` upload) |
| `format` | `short`, `nog` (long, no graphics), `plp` (long + plot), `aplp` (poly, aligned input only) |
| `constrained` | `Y` for a constrained prediction (first sequence only) |
| `M`, `i`, `o` | positions/ranges in membrane, cytoplasmic, non-cytoplasmic: `"1 33-40 C"` (`C` = C-terminus) |
| `S` | `Y` to force an N-terminal signal peptide |
| `poly` | `Y` for PolyPhobius |
| `informat` | `blast` (single sequence; server searches Swiss-Prot) or `align` (aligned FASTA, query first) |

```bash
curl -s https://phobius.sbc.su.se/predict -F protseq="$(cat q.fasta)" -F format=short \
  -F poly=Y -F informat=blast | python3 -c '
import re, sys, html
page = sys.stdin.read()
print(html.unescape(re.sub(r"<[^>]+>", "", re.findall(r"(?s)<pre[^>]*>(.*?)</pre>", page)[0])))
m = re.search(r"Aligned against (\d+) homologues", page); print("homologues:", m and m.group(1))'
```

Note from the server: the automatic search uses Swiss-Prot; the original server used
UniProt/TrEMBL, so PolyPhobius results can differ from older runs. An own alignment is reproducible.

## Test results (Dec 2026, against UniProt)

| Accession | Protein | Phobius | UniProt (evidence) |
|---|---|---|---|
| P07550 | β2-adrenergic receptor | 7 TM, N-out | 7 TM (experimental, structure) |
| P08100 | Rhodopsin | 7 TM | 7 TM |
| P11166 | GLUT1 | 12 TM, N-in | 12 TM |
| P02945 | Bacteriorhodopsin | 7 TM | 7 TM |
| P00533 | EGFR | SP 1–24, 1 TM 646–667 | SP 1–24 (experimental), TM 646–668 (sequence analysis) |
| P05067 | APP | SP 1–17, 1 TM 701–723 | SP 1–17, TM 702–722 |
| P15291 | B4GALT1 (type II) | 1 TM 21–43, N-in | 1 TM |
| P60468 | SEC61B (tail-anchored) | 1 TM 71–90, **N-out (wrong)** | 1 TM, N-in |
| P01308, P02768, P02647, P0AEX9 | insulin, albumin, ApoA1, MalE | SP only, cleavage correct | SP |
| P04406, P0A6F5 | GAPDH, GroEL | nothing | nothing |
| P25705 | ATP5F1A | nothing (transit peptide 1–43 not detected) | transit peptide |
| P0A910, P02931 | OmpA, OmpF | SP, **0 TM** | SP + 8 / 17 beta strands |
| P69801 | PTS ManY | 7 TM; PolyPhobius 9 TM (7 homologues) | 5 TM (curator inference) |

Constrained example: P69801 with `i=1` (N-terminus cytoplasmic) flips the whole topology
(`i5-23o29-46…`) while keeping 7 helices: the orientation was not well determined.

## Input handling observed

| Input | Server behaviour |
|---|---|
| lowercase, spaces, digits, `*`, `.` | ignored / uppercased |
| `B`, `Z`, `X` | accepted as unknown |
| `U`, `O`, `J` | **HTTP 500** — replace with `X` |
| `-` | counted as a residue (length +1) — strip gaps for single sequences |
| DNA (`ATGC…`) | **accepted**, predicted as a protein — check input first |
| duplicate ids | accepted, both returned under the same id |

## UniProt for comparison

`https://rest.uniprot.org/uniprotkb/{acc}.json?fields=sequence,ft_signal,ft_transmem` → features
of type `Signal` and `Transmembrane` (description `Helical` or `Beta stranded`), each with
`evidences[].evidenceCode`:

| Code | Meaning |
|---|---|
| ECO:0000269 | experimental |
| ECO:0007744 / ECO:0007829 | from a 3D structure |
| ECO:0000305 | curator inference |
| ECO:0000250 | by similarity |
| ECO:0000255 / ECO:0000256 | sequence analysis / automatic — a prediction |

Several accessions at once: `/uniprotkb/search?query=accession:P07550 OR accession:P00533&fields=…`
(one malformed accession makes the whole query fail with HTTP 400).

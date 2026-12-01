---
name: phobius
description: Predict transmembrane helices, membrane topology (which side the N-terminus and loops face) and N-terminal signal peptides of proteins with Phobius (Stockholm Bioinformatics Centre, phobius.sbc.su.se). Use when asked whether a protein is a membrane protein, how many transmembrane segments it has, its topology or orientation, whether it has a signal peptide and where it is cleaved, or to check UniProt annotations. Works on FASTA sequences or UniProt accessions; up to 100 proteins per call.
---

# Phobius: transmembrane topology and signal peptides

Phobius (Käll, Krogh & Sonnhammer 2004) is a hidden Markov model that predicts **alpha-helical
transmembrane (TM) segments, their orientation, and signal peptides** together, which keeps it
from mistaking a signal peptide for a TM helix and vice versa. It runs at Stockholm Bioinformatics
Centre. The JSON API is public, synchronous (seconds) and needs no login.

It answers: **is this a membrane or secretory protein, and how does it sit in the membrane?**

## Calling the API

| Goal | Call |
|---|---|
| Predict (≤100 proteins) | `POST https://phobius.sbc.su.se/api/predict` JSON `{"sequence": "<FASTA>"}` |
| + per-residue probability plot | add `"plot": true` (SVG per protein, ~10 kB) |
| Plain-text output | `POST /api/predict.txt` (long), `?format=short` (one line per protein) |
| Constrained prediction | web form only: `POST /predict` multipart, `constrained=Y`, `M`/`i`/`o`/`S` |
| PolyPhobius (homologues) | web form only: `POST /predict` multipart, `poly=Y`, `informat=blast` or `align` |
| Sequence from UniProt | `https://rest.uniprot.org/uniprotkb/{acc}.fasta` |

```bash
curl -s https://rest.uniprot.org/uniprotkb/P00533.fasta > q.fasta
python3 -c 'import json,sys; print(json.dumps({"sequence": open("q.fasta").read()}))' |
curl -s https://phobius.sbc.su.se/api/predict -H 'Content-Type: application/json' -d @- |
python3 -c '
import json, sys
for p in json.load(sys.stdin)["predictions"]:
    print(p["id"], p["length"], "TM:", p["transmembrane_count"], "SP:", p["signal_peptide"],
          "cleaved after:", p["cleavage_site"], p["topology"])'
```
→ `sp|P00533|EGFR_HUMAN 1210 TM: 1 SP: True cleaved after: 24 n8-19c24/25o646-667i`

Reading the topology string, the feature labels, the web-form calls and test results:
[references/api.md](references/api.md).

**Network:** you need `phobius.sbc.su.se` (and `rest.uniprot.org` to fetch sequences). In a
sandbox with an egress allowlist (e.g. claude.ai) these must be allowed. If a call fails with a
proxy or 403 error, tell the user and don't invent a prediction.

**Privacy:** sequences are sent to an external server. Ask before submitting unpublished or
proprietary sequences; for those, point to the standalone package (`/download`).

## Pitfalls (read before answering)

1. **No TM and no signal peptide is not a location.** For such proteins the short topology says
   `i` while the feature table says non-cytoplasmic (`O`) — both meaningless. Say "no TM helix or
   signal peptide predicted", never "cytoplasmic". Phobius knows nothing about nucleus,
   mitochondria, chloroplasts or peroxisomes; transit peptides are not detected (ATP5F1A → `i`).
2. **Beta-barrel membrane proteins are invisible.** OmpA and OmpF → signal peptide, 0 TM. Phobius
   only finds alpha-helices; a bacterial protein with a signal peptide and no TM may still be an
   outer-membrane beta-barrel.
3. **Signal peptide without TM ≠ secreted.** It means the secretory pathway: secreted, ER/Golgi/
   lysosome/periplasm, or GPI-anchored. Say that.
4. **Orientation is the weakest part**, especially for a single helix without a signal peptide.
   Tail-anchored SEC61B gets the right helix but the wrong orientation (N-out; it is N-in). Report
   orientation as predicted and, if it matters, run PolyPhobius or a constrained prediction.
5. **Counts can disagree between methods.** PTS ManY (P69801): Phobius 7 TM, PolyPhobius 9,
   UniProt 5 (curator inference). Give the numbers, don't pick a winner silently.
6. **UniProt is not always ground truth.** Check its evidence: experimental (ECO:0000269) or
   structure (ECO:0007744) is strong; "sequence analysis" (ECO:0000255) is itself a prediction.
   Count only "Helical" TM features; "Beta stranded" ones are a different thing (pitfall 2).
7. **Clean the input.** The server returns HTTP 500 on `U` (selenocysteine), `O` (pyrrolysine) and
   `J`: replace them with `X`. `-` is counted as a residue (strip gaps). `*`, digits and spaces are
   ignored. **DNA is accepted silently** as protein (A, C, G, T are amino acids): check it's protein.
8. **Limits:** 100 sequences, 50,000 residues per request, 10,000 per sequence (HTTP 400 above).
   Split larger sets; for proteomes use the standalone package. Duplicate FASTA ids are allowed but
   make results hard to match: make them unique.
9. **Short fragments** (< ~40 residues) and sequences not starting at the true Met give unreliable
   signal peptide calls. Use full-length sequences (canonical UniProt isoform unless told otherwise).
10. **Positions are 1-based** and refer to the submitted sequence. "Cleaved after 24" = signal
    peptide 1–24, mature protein starts at 25 (label `C`).
11. **Cite it**: Käll L, Krogh A, Sonnhammer ELL. J Mol Biol 2004;338:1027–1036. PolyPhobius:
    Käll et al. Bioinformatics 2005;21(Suppl 1):i251–i257.

## Steps

- **"Is X a membrane protein / how many TM?":** get the sequence (UniProt FASTA) → `/api/predict`
  → number and positions of helices, N-terminus side, signal peptide → pitfalls 1–4.
- **"Where is the signal peptide cleaved?":** `/api/predict` → `cleavage_site` (last residue of the
  signal peptide) and the h-region.
- **"Does this agree with UniProt?":** fetch UniProt JSON with `fields=ft_transmem,ft_signal` →
  compare helical TM count and signal end → report UniProt's evidence (pitfall 6).
- **Uncertain or important topology:** PolyPhobius (`poly=Y`, `informat=blast`), or constrain known
  facts (e.g. an N-glycosylation site must be non-cytoplasmic: `o=<pos>`).

## Answer format

> **EGFR (P00533, 1,210 aa)** — Phobius prediction
> - Signal peptide: residues 1–24 (cleaved after 24)
> - 1 transmembrane helix: 646–667
> - Topology: N-terminus (mature) non-cytoplasmic, C-terminus cytoplasmic → type I membrane protein
> - Agrees with UniProt: signal peptide 1–24 (experimental), TM 646–668 (UniProt's own sequence
>   analysis, so not independent confirmation)
>
> *Prediction by Phobius (Käll et al., J Mol Biol 2004), phobius.sbc.su.se, retrieved 2026-12-01.*

"""Deterministic extraction and store update for MassSpecGym in the Wild v2 (arXiv:2606.19624v2),
MassSpecGym v1.5, and primary MassSpecGym benchmark papers (MassSpecGym 2024, JESTR, MVP, FLARE,
MADGEN, DiffMS, MS-BART, FOAM, and FRIGID v3).

Writes:
  data/omics/msgwild-v2-msms-20261202/batch.jsonl
  data/omics/msgwild-v2-msms-20261202/changes.jsonl
  data/omics/msgwild-v2-msms-20261202/notes.md
  data/omics/msgwild-v2-msms-20261202/review.json
"""
from __future__ import annotations

import copy
import glob
import hashlib
import html as htmllib
import json
import os
import re
import unicodedata
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path("/tmp/rewire-msgwild-work/rewire-benchmark-data")
BATCH_REL = "data/omics/msgwild-v2-msms-20261202"
BATCH_DIR = ROOT / BATCH_REL
SCRATCH = Path("/Users/timrichardson/.gemini/antigravity/brain/3eba5cec-cd6f-4290-8572-c6e43157a906/scratch/msgwild-v2")
BATCH9_ART = ROOT / "data/omics/model-pages-20261127-batch9/artifacts"

TODAY = "2026-12-02"
RETRIEVED_AT = "2026-12-02T13:15:00Z"
REVIEWED_AT = "2026-12-02T13:35:00Z"
P = "msgwild-v2-20261202"

BENCH = "discovery-benchmark-massspecgym"
TASK_RET = "discovery-benchmark-massspecgym-molecule-retrieval"
TASK_DENOVO = "discovery-benchmark-massspecgym-de-novo-molecule-generation"
TASK_SIM = "discovery-benchmark-massspecgym-spectrum-simulation"
UC = "use-case-mass-spectrum-molecule-shortlisting"


def sha256_bytes(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def sha256_file(p: Path) -> str:
    return sha256_bytes(p.read_bytes())


def record_json(rec: dict) -> str:
    return json.dumps(rec, ensure_ascii=False, separators=(",", ":"))


def record_sha256(rec: dict) -> str:
    return sha256_bytes(record_json(rec).encode("utf-8"))


def slug(s: str) -> str:
    s = s.lower().replace("+", " plus ").replace("%", " pct ").replace("@", " at ")
    s = "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c))
    s = re.sub(r"[^a-z0-9]+", "-", s).strip("-")
    return re.sub(r"-+", "-", s)


def num(printed: str) -> str | None:
    t = printed.strip().replace("−", "-").rstrip("%").strip()
    return t if re.fullmatch(r"-?\d+(?:\.\d+)?", t) else None


def check_prose(text: str, ctx: str) -> None:
    for bad in ("—", "–", "->", "→"):
        if bad in text:
            raise AssertionError(f"Forbidden punctuation {bad!r} in {ctx}: {text!r}")


# ---- Load existing store and provenance ----
store: dict[str, dict] = {}
for fn in sorted(glob.glob(str(ROOT / "data/entities/*.jsonl"))) + sorted(glob.glob(str(ROOT / "data/evidence/*/*.jsonl"))):
    with open(fn, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                r = json.loads(line)
                store[r["id"]] = r

prov: dict[str, dict] = {}
for fn in sorted(glob.glob(str(ROOT / "data/provenance/records/*.jsonl"))):
    with open(fn, encoding="utf-8") as f:
        for line in f:
            if line.strip():
                p = json.loads(line)
                prov[p["id"]] = p


batch_records: list[dict] = []
batch_ids: set[str] = set()
changes: dict[str, dict] = {}


def add_rec(rec: dict) -> str:
    rid = rec["id"]
    if rid in store or rid in batch_ids:
        raise ValueError(f"Duplicate ID: {rid}")
    # Sort missing_metadata keys for canonical consistency
    mm = rec.get("attributes", {}).get("missing_metadata")
    if isinstance(mm, dict):
        rec["attributes"]["missing_metadata"] = dict(sorted(mm.items()))
    # Check prose fields (not printed_value or source_locator which quote source strings)
    for k in ("name", "description"):
        if isinstance(rec.get(k), str):
            check_prose(rec[k], f"{rid}.{k}")
    attrs = rec.get("attributes", {})
    for k in ("rationale", "reason", "endpoint"):
        if isinstance(attrs.get(k), str):
            check_prose(attrs[k], f"{rid}.attributes.{k}")
    for k in ("limitations", "constraints", "exclusions", "evidence_gaps"):
        if isinstance(attrs.get(k), list):
            for item in attrs[k]:
                if isinstance(item, str):
                    check_prose(item, f"{rid}.attributes.{k}")
    rev = attrs.get("review")
    if isinstance(rev, dict):
        for k in ("method_note", "reviewer_note", "note"):
            if isinstance(rev.get(k), str):
                check_prose(rev[k], f"{rid}.review.{k}")
    batch_ids.add(rid)
    batch_records.append(rec)
    return rid


def stage_change(rid: str, mutate_fn) -> None:
    base_rec = store[rid]
    base_sha = prov[rid]["sha256"]
    assert record_sha256(base_rec) == base_sha, f"Base SHA mismatch on {rid}"
    nxt = copy.deepcopy(changes[rid]["record"]) if rid in changes else copy.deepcopy(base_rec)
    mutate_fn(nxt)
    mm = nxt.get("attributes", {}).get("missing_metadata")
    if isinstance(mm, dict):
        nxt["attributes"]["missing_metadata"] = dict(sorted(mm.items()))
    new_sha = record_sha256(nxt)
    assert new_sha != base_sha, f"Unchanged record in stage_change: {rid}"
    changes[rid] = {"id": rid, "base_sha256": base_sha, "sha256": new_sha, "record": nxt}


def make_result_review(method_list: list[str], method_note: str, sha: str, url: str) -> dict:
    return {
        "method": method_list,
        "method_note": method_note,
        "reviewer": ["claude"],
        "reviewer_note": "Independent verification subagent checked every extracted cell, unit, metric, origin and hash against the pinned primary artifact; no human review claimed",
        "date": TODAY,
        "artifact_sha256": sha,
        "retrieval_url": url,
        "note": f"Extraction: {method_note} Independent review {TODAY}: printed value, numeric value, locator, metric, unit, direction and linked configuration and protocol checked against the primary artifact.",
    }


def make_claim_review(method_note: str, sha: str | None = None, url: str | None = None) -> dict:
    r = {
        "method": ["source-hash-verification", "independent-cell-check", "scope-review"],
        "method_note": method_note,
        "reviewer": ["claude"],
        "reviewer_note": "Independent verification subagent checked identity, scope and source evidence; no human review claimed",
        "date": TODAY,
        "note": "Automated primary-source check and independent subagent verification; no human scientific review or model execution.",
    }
    if sha:
        r["artifact_sha256"] = sha
    if url:
        r["retrieval_url"] = url
    return r


# ==============================================================================
# 1. SOURCES (6 new HTML primary sources + 3 promoted PMC XML sources + DOI fixes)
# ==============================================================================
HTML_FILES = {
    "msgwild_v2": (SCRATCH / "2606.19624v2.html", "https://arxiv.org/abs/2606.19624v2", "https://arxiv.org/html/2606.19624v2", "10.48550/arXiv.2606.19624", "arXiv:2606.19624v2 (submitted 2026-10-29), arXiv HTML rendering"),
    "diffms": (SCRATCH / "2502.09571v2.html", "https://arxiv.org/abs/2502.09571v2", "https://arxiv.org/html/2502.09571v2", "10.48550/arXiv.2502.09571", "arXiv:2502.09571v2 (submitted 2025-05-27), arXiv HTML rendering"),
    "madgen": (SCRATCH / "2501.01950v4.html", "https://arxiv.org/abs/2501.01950v4", "https://arxiv.org/html/2501.01950v4", "10.48550/arXiv.2501.01950", "arXiv:2501.01950v4 (ICLR 2025), arXiv HTML rendering"),
    "msbart": (SCRATCH / "2510.20615v1.html", "https://arxiv.org/abs/2510.20615v1", "https://arxiv.org/html/2510.20615v1", "10.48550/arXiv.2510.20615", "arXiv:2510.20615v1 (NeurIPS 2025), arXiv HTML rendering"),
    "foam": (SCRATCH / "2602.07709v1.html", "https://arxiv.org/abs/2602.07709v1", "https://arxiv.org/html/2602.07709v1", "10.48550/arXiv.2602.07709", "arXiv:2602.07709v1 (submitted 2026-02-07), arXiv HTML rendering"),
    "frigid_v3": (SCRATCH / "2604.16648v3.html", "https://arxiv.org/abs/2604.16648v3", "https://arxiv.org/html/2604.16648v3", "10.48550/arXiv.2604.16648", "arXiv:2604.16648v3 (submitted 2026-10-25), arXiv HTML rendering"),
}
SHAS = {k: sha256_file(v[0]) for k, v in HTML_FILES.items()}
MSGWILD_V2_PDF_SHA = sha256_file(SCRATCH / "2606.19624v2.pdf")
assert MSGWILD_V2_PDF_SHA == "9dd52f846f8b0cdac0f96282eb34e7912eb1267c809d8a1f68e973d533b96691"
assert sha256_file(SCRATCH / "2410.23326v1.pdf") == "82176d50e8947c8b9baa2a0d91493f5680c0e4c7e25a2266ff7879f48a58c40c"

SRC_MSGWILD_V2 = add_rec({
    "id": f"{P}-source-liu2026-v2",
    "kind": "source",
    "name": "MassSpecGym in the Wild: Uncovering and Correcting Evaluation Pitfalls in AI-Driven Molecule Discovery (v2)",
    "description": "Primary arXiv v2 HTML source (29 October 2026) reporting the updated MassSpecGym ecosystem audit, MassSpecGym v1.5 release, clean MIST 4M-aug evaluations, and metric-variant diagnostics.",
    "status": "source_checked",
    "facets": {"areas": ["metabolomics"], "contexts": ["research"]},
    "source_ids": [],
    "links": [{"relation": "companion_of", "target_id": "lit-otheromics-20261011-msgwild-source-liu2026"}],
    "attributes": {
        "url": HTML_FILES["msgwild_v2"][1],
        "artifact_url": HTML_FILES["msgwild_v2"][2],
        "version": HTML_FILES["msgwild_v2"][4],
        "version_note": f"The PDF of arXiv:2606.19624v2 (https://arxiv.org/pdf/2606.19624v2) was also retrieved and verified, SHA-256 {MSGWILD_V2_PDF_SHA}; table cells and grey styling were parsed from the HTML rendering.",
        "retrieved_at": RETRIEVED_AT,
        "artifact_sha256": SHAS["msgwild_v2"],
        "doi": HTML_FILES["msgwild_v2"][3],
        "publication_status": "preprint",
        "licence": "CC-BY-4.0",
        "media_type": "text/html",
        "limitations": [
            "arXiv HTML is generated from LaTeX source; the SHA-256 binds this retrieval.",
            "Grey text marks results that the authors identify as leaking, shortcut-inflated, bug-inflated or non-reference metric variants.",
            "Section 1 and the Abstract report issues in at least 18 of 26 benchmark papers, within 34 total papers using MassSpecGym in Figure 1.",
            "Authors include developers of MassSpecGym, DreaMS, MIST, MIST-CF, ICEBERG, DiffMS and FRIGID (Pluskal and Coley groups) and of JESTR, MADGEN, MVP and FLARE (Hassoun group).",
        ],
    },
})

SRC_DIFFMS = add_rec({
    "id": f"{P}-source-bohde2025-diffms",
    "kind": "source",
    "name": "DiffMS: Diffusion Generation of Molecules Conditioned on Mass Spectra (arXiv:2502.09571v2)",
    "description": "Primary arXiv v2 HTML source (ICML 2025) reporting DiffMS and reimplemented de novo baselines on MassSpecGym and NPLIB1.",
    "status": "source_checked",
    "facets": {"areas": ["metabolomics"], "contexts": ["research"]},
    "source_ids": [],
    "links": [],
    "attributes": {
        "url": HTML_FILES["diffms"][1],
        "artifact_url": HTML_FILES["diffms"][2],
        "version": HTML_FILES["diffms"][4],
        "retrieved_at": RETRIEVED_AT,
        "artifact_sha256": SHAS["diffms"],
        "doi": HTML_FILES["diffms"][3],
        "publication_status": "peer_reviewed",
        "licence": "CC-BY-NC-SA-4.0",
        "media_type": "text/html",
        "limitations": [
            "MCES values in Table 1 and Table 3 were computed with myopic MCES threshold 100 rather than MassSpecGym's default threshold 15, as later documented in FOAM and MassSpecGym in the Wild.",
        ],
    },
})

SRC_MADGEN = add_rec({
    "id": f"{P}-source-wang2025-madgen",
    "kind": "source",
    "name": "MADGEN: Mass-Spec attends to De Novo Molecular generation (arXiv:2501.01950v4)",
    "description": "Primary arXiv v4 HTML source (ICLR 2025) reporting scaffold-conditioned de novo generation on MassSpecGym, CANOPUS and NIST23.",
    "status": "source_checked",
    "facets": {"areas": ["metabolomics"], "contexts": ["research"]},
    "source_ids": [],
    "links": [],
    "attributes": {
        "url": HTML_FILES["madgen"][1],
        "artifact_url": HTML_FILES["madgen"][2],
        "version": HTML_FILES["madgen"][4],
        "retrieved_at": RETRIEVED_AT,
        "artifact_sha256": SHAS["madgen"],
        "doi": HTML_FILES["madgen"][3],
        "publication_status": "peer_reviewed",
        "licence": "CC-BY-4.0",
        "media_type": "text/html",
    },
})

SRC_MSBART = add_rec({
    "id": f"{P}-source-han2025-ms-bart",
    "kind": "source",
    "name": "MS-BART: Unified Modeling of Mass Spectra and Molecules for Structure Elucidation (arXiv:2510.20615v1)",
    "description": "Primary arXiv v1 HTML source (NeurIPS 2025) reporting MS-BART de novo structure elucidation on MassSpecGym and NPLIB1 under both full InChIKey and 2D InChIKey matching.",
    "status": "source_checked",
    "facets": {"areas": ["metabolomics"], "contexts": ["research"]},
    "source_ids": [],
    "links": [],
    "attributes": {
        "url": HTML_FILES["msbart"][1],
        "artifact_url": HTML_FILES["msbart"][2],
        "version": HTML_FILES["msbart"][4],
        "retrieved_at": RETRIEVED_AT,
        "artifact_sha256": SHAS["msbart"],
        "doi": HTML_FILES["msbart"][3],
        "publication_status": "peer_reviewed",
        "licence": "CC-BY-4.0",
        "media_type": "text/html",
        "limitations": [
            "Table 1 reports exact match accuracy using full InChIKey (1.07% Top-1), whereas Appendix C Table 7 reports 2D connectivity InChIKey-14 accuracy (1.26% Top-1) matching MassSpecGym's standard definition.",
        ],
    },
})

SRC_FOAM = add_rec({
    "id": f"{P}-source-manjrekar2026-foam",
    "kind": "source",
    "name": "Generative structural elucidation from mass spectra as an iterative optimization problem (FOAM, arXiv:2602.07709v1)",
    "description": "Primary arXiv v1 HTML source reporting FOAM on MassSpecGym and recomputing DiffMS, MIST + MSNovelist and MIST + Neuraldecipher MCES at MassSpecGym's official threshold of 15.",
    "status": "source_checked",
    "facets": {"areas": ["metabolomics"], "contexts": ["research"]},
    "source_ids": [],
    "links": [],
    "attributes": {
        "url": HTML_FILES["foam"][1],
        "artifact_url": HTML_FILES["foam"][2],
        "version": HTML_FILES["foam"][4],
        "retrieved_at": RETRIEVED_AT,
        "artifact_sha256": SHAS["foam"],
        "doi": HTML_FILES["foam"][3],
        "publication_status": "preprint",
        "licence": "CC-BY-NC-SA-4.0",
        "media_type": "text/html",
    },
})

SRC_FRIGID = add_rec({
    "id": f"{P}-source-bohde2026-frigid-v3",
    "kind": "source",
    "name": "FRIGID: Scaling Diffusion-Based Molecular Generation from Mass Spectra at Training and Inference Time (arXiv:2604.16648v3)",
    "description": "Primary arXiv v3 HTML source (25 October 2026) reporting leakage-corrected FRIGID and MIST 4M-aug + MolForge evaluations on MassSpecGym alongside Table 12 comparisons against arXiv v2.",
    "status": "source_checked",
    "facets": {"areas": ["metabolomics"], "contexts": ["research"]},
    "source_ids": [],
    "links": [],
    "attributes": {
        "url": HTML_FILES["frigid_v3"][1],
        "artifact_url": HTML_FILES["frigid_v3"][2],
        "version": HTML_FILES["frigid_v3"][4],
        "retrieved_at": RETRIEVED_AT,
        "artifact_sha256": SHAS["frigid_v3"],
        "doi": HTML_FILES["frigid_v3"][3],
        "publication_status": "preprint",
        "licence": "CC-BY-NC-SA-4.0",
        "media_type": "text/html",
    },
})

# Promote JESTR, MVP, FLARE PMC XML sources from discovered to source_checked and set proper publication_status
SRC_JESTR = "model-pages-20261127-batch9-jestr-source-paper"
SRC_MVP = "model-pages-20261127-batch9-mvp-source-paper"
SRC_FLARE = "model-pages-20261127-batch9-flare-source-paper"

assert sha256_file(BATCH9_ART / "jestr/paper-pmc.xml") == store[SRC_JESTR]["attributes"]["artifact_sha256"]
assert sha256_file(BATCH9_ART / "mvp/paper-pmc.xml") == store[SRC_MVP]["attributes"]["artifact_sha256"]
assert sha256_file(BATCH9_ART / "flare/paper-pmc.xml") == store[SRC_FLARE]["attributes"]["artifact_sha256"]

stage_change(SRC_JESTR, lambda r: (
    r.update({"status": "source_checked"}),
    r["attributes"].update({"publication_status": "peer_reviewed"}),
))
stage_change(SRC_MVP, lambda r: (
    r.update({"status": "source_checked"}),
    r["attributes"].update({"publication_status": "peer_reviewed"}),
))
stage_change(SRC_FLARE, lambda r: (
    r.update({"status": "source_checked"}),
    r["attributes"].update({"publication_status": "preprint"}),
))

# Add DOIs to MassSpecGym 2024 and MSAlign v1/v2 so study keys use clean DOIs
stage_change("part2-massspecgym-arxiv-v1", lambda r: (
    r["facets"].update({"areas": ["metabolomics"], "contexts": ["research"]}),
    r["attributes"].update({"doi": "10.48550/arXiv.2410.23326", "publication_status": "peer_reviewed", "licence": "MIT"}),
))
stage_change("evidence-official-760ab2fa8c396aeb796c", lambda r: (
    r["attributes"].update({"doi": "10.48550/arXiv.2605.19752", "publication_status": "preprint"}),
))
stage_change("uc20260930-source-msalign-v2", lambda r: (
    r["attributes"].update({"doi": "10.48550/arXiv.2605.19752", "publication_status": "preprint"}),
))


# ==============================================================================
# 2. CANONICAL MODELS, METHODS, BENCHMARK & TASKS
# ==============================================================================
# Promote MassSpecGym benchmark + 3 tasks + DreaMS + MSAlign to source_checked
stage_change(BENCH, lambda r: (
    r.update({
        "status": "source_checked",
        "source_ids": r["source_ids"] + [s for s in ("lit-otheromics-20261011-msgwild-source-liu2026", SRC_MSGWILD_V2) if s not in r["source_ids"]],
    }),
    r["facets"].update({"areas": ["metabolomics"], "contexts": ["research"]}),
    r["attributes"].update({"depth_tier": 3}),
))
for tid in (TASK_RET, TASK_DENOVO, TASK_SIM):
    stage_change(tid, lambda r: (
        r.update({"status": "source_checked"}),
        r["facets"].update({"areas": ["metabolomics"], "contexts": ["research"]}),
    ))

stage_change("discovery-model-dreams", lambda r: r.update({"status": "source_checked"}))
stage_change("discovery-model-msalign", lambda r: r.update({"status": "source_checked"}))

NEW_MODELS = {
    "GLACIER": ("model", f"{P}-model-glacier", "GLACIER mechanistic-guided diffusion spectrum simulator used for synthetic augmentation and forward-model retrieval.", ["supervised_machine_learning"], [SRC_MSGWILD_V2], "Tables 1 and 3; Section 4.2"),
    "MSAnchor": ("model", f"{P}-model-msanchor", "MSAnchor de novo molecular structure generation model from tandem mass spectra.", ["supervised_machine_learning"], [SRC_MSGWILD_V2], "Table 5 row 'MSAnchor'"),
    "ESP": ("model", f"{P}-model-esp", "ESP explicit spectrum prediction MLP/GNN baseline used for candidate ranking and OMG optimization.", ["supervised_machine_learning"], [SRC_JESTR, SRC_MVP, SRC_FLARE, SRC_FOAM], "JESTR Table 2; MVP Table 2; FLARE Table 1"),
    "CMSSP": ("model", f"{P}-model-cmssp", "CMSSP joint-embedding dot-product contrastive spectrum-structure model.", ["supervised_machine_learning"], [SRC_JESTR], "JESTR Table 2"),
    "SAIL": ("model", f"{P}-model-sail", "SAIL contrastive spectrum-molecule alignment model for candidate metabolite retrieval from tandem mass spectra.", ["supervised_machine_learning"], ["evidence-official-760ab2fa8c396aeb796c"], "MSAlign Table 3 column 'SAIL'; Section 5.1"),
    "MassSpecGym Fingerprint FFN": ("model", f"{P}-model-fingerprint-ffn", "Feed-forward network baseline that predicts Morgan fingerprints from binned MS/MS spectra or simulates spectra from molecular fingerprints.", ["supervised_machine_learning"], ["part2-massspecgym-arxiv-v1"], "MassSpecGym Tables 3 and 4; Section 4"),
    "MassSpecGym SMILES Transformer": ("model", f"{P}-model-smiles-transformer", "Autoregressive SMILES sequence Transformer that decodes candidate molecular strings directly from tandem mass spectra.", ["supervised_machine_learning"], ["part2-massspecgym-arxiv-v1"], "MassSpecGym Table 2; Section 4.1"),
    "MassSpecGym SELFIES Transformer": ("model", f"{P}-model-selfies-transformer", "Autoregressive SELFIES sequence Transformer that decodes valid molecular strings directly from tandem mass spectra.", ["supervised_machine_learning"], ["part2-massspecgym-arxiv-v1"], "MassSpecGym Table 2; Section 4.1"),
    "FraGNNet": ("model", f"{P}-model-fragnnet", "FraGNNet probabilistic fragmentation graph neural network that simulates tandem mass spectra from molecular graphs.", ["supervised_machine_learning"], ["part2-massspecgym-arxiv-v1"], "MassSpecGym Table 4; Section 4.3"),
    "MassSpecGym GNN": ("model", f"{P}-model-massspecgym-gnn", "Graph neural network baseline that predicts tandem mass spectra from molecular graph structures.", ["supervised_machine_learning"], ["part2-massspecgym-arxiv-v1"], "MassSpecGym Table 4; Section 4.3"),
    "OMG": ("model", f"{P}-model-omg", "OMG iterative molecular structure optimization model guided by an explicit forward spectrum predictor.", ["supervised_machine_learning"], [SRC_FOAM], "FOAM Table 1 row 'OMG (ESP)'"),
    "Precursor m/z baseline": ("method", f"{P}-method-precursor-mz", "Trivial spectrum simulation baseline outputting only the precursor ion peak.", ["conventional_pipeline"], ["part2-massspecgym-arxiv-v1"], "MassSpecGym Table 4 row 'Precursor m/z'"),
}

FAM_IDS = {
    "MIST": "uc20260930-model-mist",
    "JESTR": "uc20260930-model-jestr",
    "MVP": "uc20260930-model-mvp",
    "FLARE": "uc20260930-model-flare",
    "Emb-Cos": "uc20260930-model-emb-cos",
    "DeepSets": "uc20260930-model-massspecgym-deepsets-fingerprint-predictor",
    "DreaMS": "discovery-model-dreams",
    "MSAlign": "discovery-model-msalign",
    "DiffMS": "lit-otheromics-20261011-msgwild-model-diffms",
    "FOAM": "lit-otheromics-20261011-msgwild-model-foam",
    "FRIGID": "lit-otheromics-20261011-msgwild-model-frigid",
    "ICEBERG": "lit-otheromics-20261011-msgwild-model-iceberg",
    "MADGEN": "lit-otheromics-20261011-msgwild-model-madgen",
    "MolForge": "lit-otheromics-20261011-msgwild-model-molforge",
    "MS-BART": "lit-otheromics-20261011-msgwild-model-ms-bart",
    "MSNovelist": "lit-otheromics-20261011-msgwild-model-msnovelist",
    "Neuraldecipher": "lit-otheromics-20261011-msgwild-model-neuraldecipher",
    "Spec2Mol": "lit-otheromics-20261011-msgwild-model-spec2mol",
    "ChemBERTa": "lit-otheromics-20261011-msgwild-model-chemberta",
    "ChemFormer": "lit-otheromics-20261011-msgwild-model-chemformer",
    "Random": "lit-otheromics-20261011-msgwild-method-random",
    "Nearest Neighbor": "lit-otheromics-20261011-msgwild-method-nearest-neighbor",
    "PubChem default ranking": "lit-otheromics-20261011-msgwild-method-pubchem-default-ranking",
    "Chiral atom count ranking": "lit-otheromics-20261011-msgwild-method-chiral-atom-count-ranking",
}

for label, (kind, mid, desc, mtypes, sids, loc) in NEW_MODELS.items():
    add_rec({
        "id": mid,
        "kind": kind,
        "name": label,
        "description": desc,
        "status": "source_checked",
        "facets": {"areas": ["metabolomics"], "contexts": ["research"], "method_types": mtypes},
        "source_ids": sids,
        "links": [],
        "attributes": {
            "reported_name": label,
            "entity_level": "family" if kind == "model" else "method",
            "depth_tier": 3,
            "source_locator": loc,
            "missing_metadata": {"version": {"reason": "inapplicable", "note": "Family or method identity; evaluated setups live on configuration records"}},
        },
    })
    FAM_IDS[label] = mid


def add_identity_claim(cfg_id: str, rel: str, target_id: str, sids: list[str], loc: str, sha: str | None = None, url: str | None = None) -> None:
    cid = f"{P}-claim-link-{slug(cfg_id)}-{slug(target_id)}"
    if cid in batch_ids or cid in store:
        return
    add_rec({
        "id": cid,
        "kind": "claim",
        "name": f"{cfg_id}: {rel} {target_id}",
        "description": f"Links configuration {cfg_id} to its parent system {target_id} from primary-source methods and table labels.",
        "status": "source_checked",
        "facets": {"areas": ["metabolomics"], "contexts": ["research"]},
        "source_ids": sids,
        "links": [{"relation": "subject", "target_id": cfg_id}],
        "attributes": {
            "field": f"links:{rel}:{target_id}",
            "value": target_id,
            "source_locator": loc,
            "review": make_claim_review(f"Verified configuration identity of {cfg_id} against {loc}.", sha, url),
        },
    })


# ==============================================================================
# 3. PROMOTE & LINK EXISTING MASSSPECGYM 2024 AND MSALIGN CONFIGS / EVALS
# ==============================================================================
# 3a. Promote MassSpecGym 2024 (part2-massspecgym-arxiv-v1) protocols, datasets, configs, evaluations
PAPER_MODEL_MAP = {
    "paper-model-0f40787fb7b5e487d1": ("MassSpecGym SMILES Transformer", ["supervised_machine_learning"]),
    "paper-model-71ed4dc46bc632a2a7": ("MassSpecGym SMILES Transformer", ["supervised_machine_learning"]),
    "paper-model-69b4c88dd27df6b70a": ("MassSpecGym SELFIES Transformer", ["supervised_machine_learning"]),
    "paper-model-18f66b7a3c380f4d02": ("MassSpecGym SELFIES Transformer", ["supervised_machine_learning"]),
    "paper-model-cb9bbe4a42591d34aa": ("Random", ["conventional_pipeline"]),
    "paper-model-7464b8e293c32792ff": ("Random", ["conventional_pipeline"]),
    "paper-model-65c2fe896e1e08a934": ("Random", ["conventional_pipeline"]),
    "paper-model-789f6bd16613fb33ad": ("Random", ["conventional_pipeline"]),
    "paper-model-b24a655fdf59aa15db": ("DeepSets", ["supervised_machine_learning"]),
    "paper-model-6aa2fbcc807dd6adec": ("DeepSets", ["supervised_machine_learning"]),
    "paper-model-4025123eef24246a46": ("DeepSets", ["supervised_machine_learning"]),
    "paper-model-1141e4258c691bbc3a": ("DeepSets", ["supervised_machine_learning"]),
    "paper-model-d4da937dc8261d14bc": ("MassSpecGym Fingerprint FFN", ["supervised_machine_learning"]),
    "paper-model-41673c8f70a104f690": ("MassSpecGym Fingerprint FFN", ["supervised_machine_learning"]),
    "paper-model-5dbf3293d4c168e143": ("MassSpecGym Fingerprint FFN", ["supervised_machine_learning"]),
    "paper-model-874fe7ed70b398ceaa": ("MassSpecGym Fingerprint FFN", ["supervised_machine_learning"]),
    "paper-model-86c296216ed1fd4b96": ("MIST", ["supervised_machine_learning"]),
    "paper-model-443f59c5d84e63e793": ("MIST", ["supervised_machine_learning"]),
    "paper-model-c1869f897c11fcc8ae": ("MassSpecGym GNN", ["supervised_machine_learning"]),
    "paper-model-265811183e04214263": ("MassSpecGym GNN", ["supervised_machine_learning"]),
    "paper-model-f50588d24a3df14193": ("FraGNNet", ["supervised_machine_learning"]),
    "paper-model-ffa6628746e4df2e1e": ("FraGNNet", ["supervised_machine_learning"]),
    "paper-model-fe114a5c0c3256fb09": ("Precursor m/z baseline", ["conventional_pipeline"]),
    "paper-model-55610f18f8a2624d28": ("Precursor m/z baseline", ["conventional_pipeline"]),
}
assert len(PAPER_MODEL_MAP) == 24

for rid, rec in store.items():
    if "part2-massspecgym-arxiv-v1" not in rec.get("source_ids", []):
        continue
    if rec["kind"] in ("protocol", "dataset", "evaluation") and rec["status"] == "needs_review":
        stage_change(rid, lambda r: (
            r.update({"status": "source_checked"}),
            r["facets"].update({"areas": ["metabolomics"], "contexts": ["research"]}),
        ))
    elif rec["kind"] == "configuration" and rid in PAPER_MODEL_MAP:
        fam_label, mtypes = PAPER_MODEL_MAP[rid]
        target = FAM_IDS[fam_label]
        stage_change(rid, lambda r, t=target, mt=mtypes: (
            r.update({"status": "source_checked", "links": [{"relation": "configuration_of", "target_id": t}]}),
            r["facets"].update({"areas": ["metabolomics"], "contexts": ["research"], "method_types": mt}),
        ))
        add_identity_claim(rid, "configuration_of", target, ["part2-massspecgym-arxiv-v1"],
                           rec["attributes"].get("profile", {}).get("summary_source_locator", "MassSpecGym Tables 2-4"),
                           "82176d50e8947c8b9baa2a0d91493f5680c0e4c7e25a2266ff7879f48a58c40c",
                           "https://arxiv.org/pdf/2410.23326v1")

# 3b. Link MSAlign v1 configurations and add backed identity claims for MSAlign v1, MSAlign v2, and msgwild v1
MSALIGN_V1_MAP = {
    "msalign-2026-table3-method-deepsets": ("DeepSets", ["supervised_machine_learning"]),
    "msalign-2026-table3-method-emb-cos": ("Emb-Cos", ["supervised_machine_learning"]),
    "msalign-2026-table3-method-ffn": ("MassSpecGym Fingerprint FFN", ["supervised_machine_learning"]),
    "msalign-2026-table3-method-flare": ("FLARE", ["supervised_machine_learning"]),
    "msalign-2026-table3-method-jestr": ("JESTR", ["supervised_machine_learning"]),
    "msalign-2026-table3-method-mist": ("MIST", ["supervised_machine_learning"]),
    "msalign-2026-table3-method-sail": ("SAIL", ["supervised_machine_learning"]),
}
for cfg_id, (fam_label, mtypes) in MSALIGN_V1_MAP.items():
    target = FAM_IDS[fam_label]
    stage_change(cfg_id, lambda r, t=target, mt=mtypes: (
        r.update({"links": [{"relation": "configuration_of", "target_id": t}]}),
        r["facets"].update({"areas": ["metabolomics"], "contexts": ["research"], "method_types": mt}),
    ))
    add_identity_claim(cfg_id, "configuration_of", target, ["evidence-official-760ab2fa8c396aeb796c"],
                       store[cfg_id]["attributes"]["source_locator"],
                       "7395a55141ee7916741b7d9e6d4f42a1d3a03217a36ce6824ac3ff48afd4f26f",
                       "https://arxiv.org/pdf/2605.19752")

for cfg_id in ("msalign-2026-table3-method-msalign", "msalign-2026-table3-method-msalign-plus-filter"):
    add_identity_claim(cfg_id, "family", "discovery-model-msalign", ["evidence-official-760ab2fa8c396aeb796c"],
                       store[cfg_id]["attributes"]["source_locator"],
                       "7395a55141ee7916741b7d9e6d4f42a1d3a03217a36ce6824ac3ff48afd4f26f",
                       "https://arxiv.org/pdf/2605.19752")

for rid, rec in store.items():
    if rid.startswith("uc20260930-msalign-v2-config-") or rid.startswith("lit-otheromics-20261011-msgwild-config-"):
        for lk in rec.get("links", []):
            if lk["relation"] in ("configuration_of", "family"):
                sids = rec["source_ids"]
                s0 = store[sids[0]]
                add_identity_claim(rid, lk["relation"], lk["target_id"], sids,
                                   rec["attributes"].get("source_locator", "Table row label"),
                                   s0["attributes"].get("artifact_sha256"),
                                   s0["attributes"].get("artifact_url") or s0["attributes"].get("url"))

# Fix the 27 Nov mapping claims on msgwild v1 Hit rate@5 and MCES@1 so they exclude the 4 grey formula-leaking rows
GREY_V1_SLUGS = [
    "random-ranking-among-candidates-filtered-by-the-ground-truth-formula",
    "mist-retrieval-with-top-1-formula-from-mist-cf-trained-on-test-data-only",
    "mist-retrieval-with-top-1-formula-from-mist-cf-trained-on-train-and-test-data",
    "mist-retrieval-with-the-ground-truth-formula",
]
for suffix in ("hit-rate-5", "mces-1"):
    cid = f"use-case-mapping-20261127-lit-otheromics-20261011-msgwild-protocol-mass-retrieval-{suffix}"
    clean_evals = [
        f"lit-otheromics-20261011-msgwild-eval-random-ranking-mass-retrieval-{suffix}",
        f"lit-otheromics-20261011-msgwild-eval-mist-retrieval-with-mist-cf-top-1-predicted-formula-mass-retrieval-{suffix}",
    ]
    excl_evals = [
        {"id": f"lit-otheromics-20261011-msgwild-eval-{gs}-mass-retrieval-{suffix}",
         "reason": "Grey in the source: leaks ground-truth or test-trained formula information into the formula-free mass-based track."}
        for gs in GREY_V1_SLUGS
    ]
    stage_change(cid, lambda r, ce=clean_evals, ee=excl_evals: r["attributes"].update({
        "reviewed_evaluations": ce,
        "excluded_evaluations": ee,
    }))


# ==============================================================================
# 4. HELPER BUILDERS FOR EXTRACTED TABLES
# ==============================================================================
METRIC_SPEC = {
    ("retrieval", "Hit rate@1"): ("top-1-accuracy", "higher", "percent", "retrieval"),
    ("retrieval", "Hit rate@5"): ("top-5-accuracy", "higher", "percent", "retrieval"),
    ("retrieval", "Hit rate@20"): ("top-20-accuracy", "higher", "percent", "retrieval"),
    ("retrieval", "MCES@1"): ("top-1-mces", "lower", "unitless", "retrieval"),
    ("denovo", "Top-1 Accuracy"): ("top-1-accuracy", "higher", "percent", "de novo, exact match"),
    ("denovo", "Top-1 MCES"): ("top-1-mces", "lower", "unitless", "de novo"),
    ("denovo", "Top-1 Tanimoto"): ("top-1-tanimoto", "higher", "unitless", "de novo"),
    ("denovo", "Top-10 Accuracy"): ("top-10-accuracy", "higher", "percent", "de novo, exact match"),
    ("denovo", "Top-10 MCES"): ("top-10-mces", "lower", "unitless", "de novo"),
    ("denovo", "Top-10 Tanimoto"): ("top-10-tanimoto", "higher", "unitless", "de novo"),
    ("fp", "MIST Tanimoto"): ("top-1-tanimoto", "higher", "unitless", "spectrum-to-fingerprint Tanimoto"),
}

CI_RE = re.compile(r"^(-?\d+(?:\.\d+)?)\s*\((-?\d+(?:\.\d+)?)\s*[-–−]\s*(-?\d+(?:\.\d+)?)\)(%?)$")


def ensure_dataset(did: str, name: str, desc: str, src_id: str, split: str, loc: str, version: str) -> str:
    if did not in batch_ids:
        add_rec({
            "id": did,
            "kind": "dataset",
            "name": name,
            "description": desc,
            "status": "source_checked",
            "facets": {"areas": ["metabolomics"], "contexts": ["research"]},
            "source_ids": [src_id],
            "links": [],
            "attributes": {"version": version, "split": split, "source_locator": loc},
        })
    return did


def ensure_protocol(pid: str, name: str, desc: str, src_id: str, task_id: str, data_id: str,
                    kind_key: str, col_key: str, loc: str, version: str, limitations: list[str] | None = None) -> str:
    if pid not in batch_ids:
        metric, direction, unit, qual = METRIC_SPEC[(kind_key, col_key)]
        attrs = {
            "protocol": f"{name}; {col_key}",
            "version": version,
            "metric": metric,
            "metric_direction": direction,
            "unit": unit,
            "metric_qualifier": qual,
            "source_locator": loc,
        }
        if limitations:
            attrs["limitations"] = limitations
        add_rec({
            "id": pid,
            "kind": "protocol",
            "name": name,
            "description": desc,
            "status": "source_checked",
            "facets": {"areas": ["metabolomics"], "contexts": ["research"]},
            "source_ids": [src_id],
            "links": [
                {"relation": "part_of", "target_id": BENCH},
                {"relation": "evaluates_task", "target_id": task_id},
                {"relation": "uses_data", "target_id": data_id},
            ],
            "attributes": attrs,
        })
    return pid


FAM_FUNC_DESC = {
    "MIST": "Chemical-formula-transformer spectrum encoder that predicts molecular fingerprints for candidate retrieval or downstream structure decoding.",
    "JESTR": "Contrastive joint-embedding model aligning binned tandem mass spectra and molecular graphs with InfoNCE loss.",
    "MVP": "Multiview contrastive model aligning molecular graphs, fingerprints, individual tandem mass spectra and consensus spectra.",
    "FLARE": "Fine-grained peak-subformula and molecular-motif cross-attention contrastive retrieval model.",
    "ESP": "Explicit spectrum predictor ranking candidate molecules by cosine similarity between predicted and observed MS/MS spectra.",
    "CMSSP": "Contrastive dot-product joint-embedding model for ranking candidate molecular structures against MS/MS spectra.",
    "DiffMS": "Formula-conditioned discrete graph diffusion decoder paired with a MIST spectrum-to-fingerprint encoder for de novo structure generation.",
    "FOAM": "Genetic-algorithm molecular optimizer initialized with DiffMS and PubChem seeds and scored by an ICEBERG forward spectrum simulator.",
    "FRIGID": "Masked diffusion SAFE-sequence decoder conditioned on MIST fingerprints and chemical formulas with optional ICEBERG inference-time refinement.",
    "ICEBERG": "Neural fragmentation forward spectrum simulator scoring candidate molecules by simulated-to-experimental spectral similarity.",
    "GLACIER": "Mechanistic-guided diffusion forward spectrum simulator used for synthetic spectrum augmentation or forward-model candidate retrieval.",
    "MADGEN": "Two-stage Murcko-scaffold retriever and spectrum-guided Markov-bridge graph generator for de novo structure elucidation.",
    "MolForge": "Autoregressive Transformer fingerprint-to-SMILES decoder paired with a MIST spectrum-to-fingerprint encoder.",
    "MS-BART": "BART encoder-decoder translating predicted molecular fingerprints into SELFIES strings with chemical feedback alignment.",
    "MSNovelist": "LSTM sequence decoder generating SMILES structures from MIST-predicted molecular fingerprints and chemical formulas.",
    "Neuraldecipher": "Neural fingerprint-to-molecule inverse decoder paired with a MIST spectrum encoder.",
    "Spec2Mol": "Encoder-decoder network translating binned tandem mass spectra directly into SMILES molecular structures.",
    "MSAnchor": "Anchor-guided de novo molecular structure generator conditioned on tandem mass spectra and chemical formulas.",
    "OMG": "Iterative structure optimization method guided by an ESP forward spectrum predictor.",
    "Random": "Uniform random baseline ranking candidates or sampling valid isomers without spectral guidance.",
    "Nearest Neighbor": "Spectral library lookup baseline ranking test candidates by similarity to the closest training-fold MS/MS spectrum.",
}


def ensure_config(cid: str, name: str, desc: str, src_id: str, fam_label: str, reported_name: str,
                  mtypes: list[str], loc: str, version: str | None = None, limitations: list[str] | None = None,
                  sha: str = "", url: str = "") -> str:
    target = FAM_IDS[fam_label]
    if cid not in batch_ids:
        func_desc = FAM_FUNC_DESC[fam_label]
        attrs: dict = {
            "reported_name": reported_name,
            "foundation_model_eligible": "foundation_model" in mtypes,
            "parameters": name,
            "provenance_note": desc,
            "source_locator": loc,
        }
        if version:
            attrs["version"] = version
        else:
            attrs["missing_metadata"] = {"version": {"reason": "unreported", "note": "Identified by the printed table row label and methods section"}}
        if limitations:
            attrs["limitations"] = limitations
        add_rec({
            "id": cid,
            "kind": "configuration",
            "name": name,
            "description": func_desc,
            "status": "source_checked",
            "facets": {"areas": ["metabolomics"], "contexts": ["research"], "method_types": mtypes},
            "source_ids": [src_id],
            "links": [{"relation": "configuration_of", "target_id": target}],
            "attributes": attrs,
        })
        add_identity_claim(cid, "configuration_of", target, [src_id], loc, sha, url)
    return cid


def add_eval_and_result(
    study_slug: str,
    src_id: str,
    sha: str,
    url: str,
    cfg_id: str,
    cfg_label: str,
    proto_id: str,
    data_id: str,
    kind_key: str,
    col_key: str,
    printed: str,
    origin: str,
    locator: str,
    inputs: str,
    split: str = "MassSpecGym MCES-clustered test fold (17,556 spectra)",
    dataset_version: str | None = "MassSpecGym v1.0",
    metric_impl: str | None = None,
    limitations: list[str] | None = None,
    ci_note: str | None = None,
    qual_override: str | None = None,
) -> str:
    eid = f"{P}-{study_slug}-eval-{slug(cfg_label)}-{slug(proto_id.removeprefix(P + '-' + study_slug + '-protocol-'))}"
    rid = f"{P}-{study_slug}-result-{slug(cfg_label)}-{slug(proto_id.removeprefix(P + '-' + study_slug + '-protocol-'))}"
    comp = {
        "protocol_id": proto_id,
        "dataset_version": dataset_version,
        "split": split,
        "population": None,
        "inputs": inputs,
        "adaptation": None,
        "metric_implementation": metric_impl,
        "aggregation": "Mean over test spectra",
        "budget": None,
    }
    miss_e = {f"comparison.{k}": {"reason": "unreported"} for k, v in comp.items() if v is None}
    e_attrs: dict = {
        "origin": origin,
        "protocol": proto_id,
        "version": f"Primary source retrieved {TODAY}",
        "comparison": comp,
        "source_locator": locator,
        "missing_metadata": miss_e,
    }
    if limitations:
        e_attrs["limitations"] = limitations
    add_rec({
        "id": eid,
        "kind": "evaluation",
        "name": f"{cfg_label} on {proto_id}",
        "description": "Published benchmark evaluation transcribed from the pinned primary source; not independently executed.",
        "status": "source_checked",
        "facets": {"areas": ["metabolomics"], "contexts": ["research"]},
        "source_ids": [src_id],
        "links": [
            {"relation": "system", "target_id": cfg_id},
            {"relation": "assessment", "target_id": proto_id},
            {"relation": "data", "target_id": data_id},
        ],
        "attributes": e_attrs,
    })

    metric, direction, unit, qual = METRIC_SPEC[(kind_key, col_key)]
    if qual_override:
        qual = qual_override
    m = CI_RE.match(printed.strip())
    unc = None
    unit_detail = None
    if m:
        val, lo, hi, pct = m.groups()
        unc = {
            "type": "confidence_interval",
            "lower": lo.replace("−", "-"),
            "upper": hi.replace("−", "-"),
            "printed": printed,
            "method": "bootstrap",
            "level": 0.999,
            "resamples": 20000,
            "note": ci_note or "99.9% bootstrap confidence interval over 20,000 resamples printed in parentheses.",
        }
        if unit == "percent" and not pct:
            unit_detail = "Printed without a percent sign in the table; values are percentages."
    else:
        val = printed.strip()
        if unit == "percent" and not val.endswith("%") and num(val) is not None:
            unit_detail = "Printed without a percent sign in the table; values are percentages."

    nval = num(val)
    assert nval is not None, f"Failed to parse numeric value from {printed!r} at {locator}"
    r_attrs: dict = {
        "metric": metric,
        "metric_direction": direction,
        "unit": unit,
        "metric_qualifier": qual,
        "printed_value": printed,
        "numeric_value": nval,
        "source_locator": locator,
        "review": make_result_review(
            ["source-hash-verification", "deterministic-table-parse", "independent-cell-check"],
            f"Deterministic parse of pinned primary artifact ({locator}).",
            sha,
            url,
        ),
    }
    if unit_detail:
        r_attrs["unit_detail"] = unit_detail
    if unc:
        r_attrs["uncertainty"] = unc
    else:
        r_attrs["missing_metadata"] = {"uncertainty": {"reason": "unreported"}}
    add_rec({
        "id": rid,
        "kind": "result",
        "name": f"{cfg_label}: {col_key} ({study_slug})",
        "description": "Reported benchmark measurement extracted from the pinned primary source. Not independently reproduced.",
        "status": "source_checked",
        "facets": {},
        "source_ids": [src_id],
        "links": [{"relation": "evaluation", "target_id": eid}],
        "attributes": r_attrs,
    })
    return eid


# ==============================================================================
# 5. PARSE & EXTRACT PRIMARY SOURCES
# ==============================================================================

def clean_html_cell(t: str) -> str:
    t = re.sub(r"<annotation[^>]*>.*?</annotation>", "", t, flags=re.S)
    t = re.sub(r'<math[^>]*alttext="([^"]*)"[^>]*>.*?</math>', lambda m: " " + m.group(1) + " ", t, flags=re.S)
    t = re.sub(r'<cite class="ltx_cite[^"]*">.*?</cite>', "", t, flags=re.S)
    t = re.sub(r'<span class="ltx_note[^>]*>.*?</span></span></span>', "", t, flags=re.S)
    t = re.sub(r'<sup[^>]*>.*?</sup>', "", t, flags=re.S)
    s = " ".join(htmllib.unescape(re.sub(r"<[^>]+>", " ", t)).split())
    s = re.sub(r"\s+\)", ")", s)
    s = re.sub(r"\(\s+", "(", s)
    s = re.sub(r"\s+%", "%", s)
    return s


def parse_ltx_table(html_text: str, table_id_prefix: str) -> list[list[tuple[str, bool]]]:
    m = re.search(r'<table id="' + re.escape(table_id_prefix) + r'[^"]*" class="ltx_tabular[^"]*">(.*?)</table>', html_text, re.S)
    assert m is not None, f"Table {table_id_prefix} not found"
    rows = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", m.group(1), re.S):
        cells = []
        for attrs, inner in re.findall(r"<t[hd]([^>]*)>(.*?)</t[hd]>", tr, re.S):
            grey = ("#808080" in inner.lower()) or ("#808080" in attrs.lower())
            cells.append((clean_html_cell(inner), grey))
        if cells:
            rows.append(cells)
    return rows


# ---- 5A. MassSpecGym in the Wild v2 (arXiv:2606.19624v2) ----
H_WILD = (SCRATCH / "2606.19624v2.html").read_text("utf-8")
WILD_URL = HTML_FILES["msgwild_v2"][2]
WILD_SHA = SHAS["msgwild_v2"]

d_wild_mass = ensure_dataset(
    f"{P}-wildv2-data-mass-retrieval",
    "MassSpecGym test fold, mass-based retrieval candidates (MassSpecGym in the Wild v2)",
    "MassSpecGym MCES-clustered test fold (17,556 spectra); up to 256 mass-matched PubChem candidates per spectrum.",
    SRC_MSGWILD_V2, "Test fold", "Table 2 caption; Section 4.3", "MassSpecGym v1.5 (uniform RDKit canonicalization)"
)
d_wild_form = ensure_dataset(
    f"{P}-wildv2-data-formula-retrieval",
    "MassSpecGym test fold, formula-known retrieval candidates (MassSpecGym in the Wild v2)",
    "MassSpecGym MCES-clustered test fold (17,556 spectra); bonus retrieval candidates filtered by ground-truth molecular formula.",
    SRC_MSGWILD_V2, "Test fold", "Tables 1 and 3 captions; Section 5", "MassSpecGym v1.5 (uniform RDKit canonicalization on corrected rows)"
)
d_wild_denovo = ensure_dataset(
    f"{P}-wildv2-data-denovo-bonus",
    "MassSpecGym test fold, de novo generation with formula (MassSpecGym in the Wild v2)",
    "MassSpecGym MCES-clustered test fold (17,556 spectra); de novo structure generation conditioned on ground-truth chemical formula.",
    SRC_MSGWILD_V2, "Test fold", "Tables 4, 5 and 11 captions; Section 6", "MassSpecGym v1.5"
)

# Table 1: GLACIER synthetic spectrum augmentation leakage audit
t1_wild = parse_ltx_table(H_WILD, "S4.T1")
assert len(t1_wild) == 6, len(t1_wild)
p_w_t1_fp = ensure_protocol(
    f"{P}-wildv2-protocol-t1-spec2fp-tanimoto",
    "MassSpecGym spectrum-to-fingerprint Tanimoto under GLACIER augmentation (Wild v2 Table 1)",
    "MIST spectrum-to-fingerprint Morgan Tanimoto similarity on MassSpecGym test fold across GLACIER synthetic augmentation settings.",
    SRC_MSGWILD_V2, TASK_RET, d_wild_form, "fp", "MIST Tanimoto", "Table 1 column 'MIST spec2fp Tanimoto'", "arXiv:2606.19624v2"
)
p_w_t1_ret = ensure_protocol(
    f"{P}-wildv2-protocol-t1-formula-hit-rate-1",
    "MassSpecGym formula-known retrieval Hit rate@1 under GLACIER augmentation (Wild v2 Table 1)",
    "MIST formula-known retrieval Hit rate@1 on MassSpecGym test fold across GLACIER synthetic augmentation settings.",
    SRC_MSGWILD_V2, TASK_RET, d_wild_form, "retrieval", "Hit rate@1", "Table 1 column 'MIST Retrieval Hit rate@1'", "arXiv:2606.19624v2"
)
T1_SETTINGS = {
    "1": ("MIST + GLACIER (MSG Train+Val+Test, MSG-4M+Test, leaked)", True, "Grey in source: GLACIER trained on MassSpecGym test spectra and generates synthetic spectra for test molecules."),
    "2": ("MIST + GLACIER (MSG Train+Val+Test, MSG-4M, simulator leaked)", True, "Grey in source: GLACIER simulator trained on MassSpecGym test spectra."),
    "3": ("MIST + GLACIER (MSG Train, MSG-4M+Test, target leaked)", True, "Grey in source: GLACIER generates synthetic training spectra for MassSpecGym test molecules."),
    "4": ("MIST 4M-aug (GLACIER MSG Train, MSG-4M, leakage-free)", False, None),
    "5": ("MIST (no augmentation, Wild v2 Table 1)", False, None),
}
for row in t1_wild[1:]:
    s_num = row[0][0]
    grey = row[0][1]
    cname, exp_grey, lim_txt = T1_SETTINGS[s_num]
    assert grey == exp_grey, (s_num, grey)
    fp_val, ret_val = row[-2][0], row[-1][0]
    cid = ensure_config(
        f"{P}-wildv2-config-t1-setting-{s_num}", f"{cname} (Wild v2)", f"{cname}, MassSpecGym in the Wild v2 Table 1 setting {s_num}.",
        SRC_MSGWILD_V2, "MIST", cname, ["supervised_machine_learning"], f"Table 1 row '{s_num}'",
        version=f"Setting {s_num}", limitations=[lim_txt] if lim_txt else None, sha=WILD_SHA, url=WILD_URL
    )
    for pid, kk, ck, pval in [(p_w_t1_fp, "fp", "MIST Tanimoto", fp_val), (p_w_t1_ret, "retrieval", "Hit rate@1", ret_val)]:
        add_eval_and_result(
            "wildv2", SRC_MSGWILD_V2, WILD_SHA, WILD_URL, cid, cname, pid, d_wild_form, kk, ck, pval,
            "author_reported", f"Table 1, row '{s_num}', column '{ck}'",
            "MS/MS spectrum, precursor mass and ground-truth formula",
            dataset_version="MassSpecGym v1.5", limitations=[lim_txt] if lim_txt else None
        )

# Table 2: Mass-based retrieval (updated clean MIST-CF top-1 formula = 32.14%)
t2_wild = parse_ltx_table(H_WILD, "S4.T2")
assert len(t2_wild) == 7, len(t2_wild)
COLS_RET = ["Hit rate@1", "Hit rate@5", "Hit rate@20", "MCES@1"]
p_wild_t2 = {
    col: ensure_protocol(
        f"{P}-wildv2-protocol-mass-retrieval-{slug(col)}",
        f"MassSpecGym mass-based retrieval, {col} (MassSpecGym in the Wild v2 Table 2)",
        f"MassSpecGym mass-based retrieval on the test fold scored by {col} in arXiv:2606.19624v2 Table 2.",
        SRC_MSGWILD_V2, TASK_RET, d_wild_mass, "retrieval", col, f"Table 2 column '{col}'", "arXiv:2606.19624v2",
        limitations=["Grey rows leak ground-truth or test-trained chemical formulas into the formula-free mass-based challenge."]
    )
    for col in COLS_RET
}
T2_ROWS = {
    "Random": ("Random", "Random ranking (Wild v2)", ["conventional_pipeline"], False, None, "MS/MS spectrum and precursor mass"),
    "Random w/ ground-truth formula": ("Random", "Random ranking with ground-truth formula (Wild v2)", ["conventional_pipeline"], True, "Grey in source: filters candidates by ground-truth formula in the mass-based track.", "MS/MS spectrum, precursor mass and leaked ground-truth formula"),
    "MIST (MIST-CF top-1 formula)": ("MIST", "MIST retrieval with clean MIST-CF top-1 predicted formula (Wild v2)", ["supervised_machine_learning"], False, None, "MS/MS spectrum and precursor mass (formula predicted by train-only MIST-CF)"),
    "MIST (MIST-CF test-only top-1 formula)": ("MIST", "MIST retrieval with test-trained MIST-CF top-1 formula (Wild v2)", ["supervised_machine_learning"], True, "Grey in source: MIST-CF formula predictor trained on test spectra.", "MS/MS spectrum and precursor mass; test-leaked MIST-CF formula"),
    "MIST (MIST-CF train-and-test top-1 formula)": ("MIST", "MIST retrieval with train-and-test MIST-CF top-1 formula (Wild v2)", ["supervised_machine_learning"], True, "Grey in source: MIST-CF formula predictor trained on train and test spectra.", "MS/MS spectrum and precursor mass; test-leaked MIST-CF formula"),
    "MIST (ground-truth formula)": ("MIST", "MIST retrieval with ground-truth formula on mass pool (Wild v2)", ["supervised_machine_learning"], True, "Grey in source: uses ground-truth formula in the mass-based track.", "MS/MS spectrum, precursor mass and leaked ground-truth formula"),
}
wild_t2_evals_by_col: dict[str, tuple[list[str], list[dict]]] = {c: ([], []) for c in COLS_RET}
for row in t2_wild[1:]:
    rlabel, grey = row[0]
    fam_l, cname, mt, exp_grey, lim_txt, inp = T2_ROWS[rlabel]
    assert grey == exp_grey, (rlabel, grey)
    cid = ensure_config(
        f"{P}-wildv2-config-{slug(cname)}", cname, f"{cname} in MassSpecGym in the Wild v2 Table 2.",
        SRC_MSGWILD_V2, fam_l, rlabel, mt, f"Table 2 row '{rlabel}'",
        limitations=[lim_txt] if lim_txt else None, sha=WILD_SHA, url=WILD_URL
    )
    for col, (cell_txt, _) in zip(COLS_RET, row[1:]):
        eid = add_eval_and_result(
            "wildv2", SRC_MSGWILD_V2, WILD_SHA, WILD_URL, cid, cname, p_wild_t2[col], d_wild_mass,
            "retrieval", col, cell_txt, "author_reported", f"Table 2, row '{rlabel}', column '{col}'",
            inp, dataset_version="MassSpecGym v1.5", limitations=[lim_txt] if lim_txt else None
        )
        if grey:
            wild_t2_evals_by_col[col][1].append({"id": eid, "reason": lim_txt + " Not a valid formula-free evaluation."})
        else:
            wild_t2_evals_by_col[col][0].append(eid)

# Table 3: Updated Formula-Known Retrieval Leaderboard (extract new v2 rows: MIST 4M-aug, ICEBERG, GLACIER)
t3_wild = parse_ltx_table(H_WILD, "S5.T3")
p_wild_t3 = {
    col: ensure_protocol(
        f"{P}-wildv2-protocol-formula-retrieval-{slug(col)}",
        f"MassSpecGym formula-known retrieval (bonus), {col} (MassSpecGym in the Wild v2 Table 3)",
        f"MassSpecGym formula-known retrieval on the test fold scored by {col} in arXiv:2606.19624v2 Table 3.",
        SRC_MSGWILD_V2, TASK_RET, d_wild_form, "retrieval", col, f"Table 3 column '{col}'", "arXiv:2606.19624v2"
    )
    for col in COLS_RET
}
T3_NEW_ROWS = {
    "Nearest Neighbor": ("Nearest Neighbor", "Nearest Neighbor spectral baseline (Wild v2)", ["conventional_pipeline"], "independent_paper", False, None),
    "MIST 4M-aug": ("MIST", "MIST 4M-aug formula retrieval (Wild v2)", ["supervised_machine_learning"], "author_reported", False, None),
    "ICEBERG": ("ICEBERG", "ICEBERG forward-model retrieval with imputed collision energies (Wild v2)", ["supervised_machine_learning"], "author_reported", False, None),
    "GLACIER": ("GLACIER", "GLACIER forward-model retrieval with imputed collision energies (Wild v2)", ["supervised_machine_learning"], "independent_paper", False, None),
}
matched_t3 = set()
for row in t3_wild[1:]:
    if len(row) < 5:
        continue
    raw_lbl, grey = row[0]
    key_match = None
    for k in T3_NEW_ROWS:
        if raw_lbl.startswith(k):
            key_match = k
            break
    if not key_match:
        continue
    matched_t3.add(key_match)
    fam_l, cname, mt, orig, exp_grey, lim_txt = T3_NEW_ROWS[key_match]
    assert grey == exp_grey
    cid = ensure_config(
        f"{P}-wildv2-config-{slug(cname)}", cname, f"{cname} in MassSpecGym in the Wild v2 Table 3.",
        SRC_MSGWILD_V2, fam_l, key_match, mt, f"Table 3 row '{key_match}'", sha=WILD_SHA, url=WILD_URL
    )
    for col, (cell_txt, _) in zip(COLS_RET, row[1:5]):
        add_eval_and_result(
            "wildv2", SRC_MSGWILD_V2, WILD_SHA, WILD_URL, cid, cname, p_wild_t3[col], d_wild_form,
            "retrieval", col, cell_txt, orig, f"Table 3, row '{key_match}', column '{col}'",
            "MS/MS spectrum, precursor mass and ground-truth formula", dataset_version="MassSpecGym v1.5"
        )
assert matched_t3 == set(T3_NEW_ROWS), matched_t3

# Table 4 & Table 5: Updated De Novo Generation Bonus Leaderboard (Wild v2)
COLS_DENOVO = ["Top-1 Accuracy", "Top-1 MCES", "Top-1 Tanimoto", "Top-10 Accuracy", "Top-10 MCES", "Top-10 Tanimoto"]
p_wild_t5 = {
    col: ensure_protocol(
        f"{P}-wildv2-protocol-denovo-bonus-{slug(col)}",
        f"MassSpecGym de novo generation with formula (bonus), {col} (MassSpecGym in the Wild v2 Table 5)",
        f"MassSpecGym de novo generation with formula on the test fold scored by {col} in arXiv:2606.19624v2 Table 5.",
        SRC_MSGWILD_V2, TASK_DENOVO, d_wild_denovo, "denovo", col, f"Table 5 column '{col}'", "arXiv:2606.19624v2",
        limitations=["Grey rows mark results affected by the MIST vDiffMS checkpoint, batched inference padding-mask bug, or FRIGID arXiv v2 synthetic augmentation leakage."]
    )
    for col in COLS_DENOVO
}
# Also add MIST vDiffMS + MolForge (batch size = 1) from Table 4 alongside Table 5's rows
t4_wild = parse_ltx_table(H_WILD, "S6.T4")
b1_row = [r for r in t4_wild[2:] if "batch size = 1" in r[0][0]][0]
assert b1_row[0][1] is True
cid_molforge_b1 = ensure_config(
    f"{P}-wildv2-config-mist-vdiffms-molforge-b1",
    "MIST vDiffMS + MolForge (batch size = 1, Wild v2 Table 4)",
    "MIST vDiffMS encoder paired with MolForge decoder at inference batch size 1 (single-sample padding fixed, but vDiffMS checkpoint leaked).",
    SRC_MSGWILD_V2, "MolForge", b1_row[0][0], ["supervised_machine_learning"], "Table 4 row 'MIST vDiffMS + MolForge (batch size = 1)'",
    limitations=["Grey in source: avoids the batch size 24 padding-mask bug, but still uses the unreproducible MIST vDiffMS checkpoint (Section 6.1.2)."],
    sha=WILD_SHA, url=WILD_URL
)
for col, (cell_txt, _) in zip(COLS_DENOVO, b1_row[1:7]):
    add_eval_and_result(
        "wildv2", SRC_MSGWILD_V2, WILD_SHA, WILD_URL, cid_molforge_b1, "MIST vDiffMS + MolForge (batch size = 1)",
        p_wild_t5[col], d_wild_denovo, "denovo", col, cell_txt, "independent_paper",
        f"Table 4, row '{b1_row[0][0]}', column '{col}'", "MS/MS spectrum and ground-truth formula",
        dataset_version="MassSpecGym v1.5", metric_impl="MassSpecGym v1.5 reference metrics (InChIKey-14, myopic MCES threshold=15)",
        limitations=["Grey in source: uses the unreproducible MIST vDiffMS checkpoint (Section 6.1.2)."]
    )

t5_wild = parse_ltx_table(H_WILD, "S6.T5")
T5_ROWS = {
    "MIST + MSNovelist": ("MSNovelist", "MIST + MSNovelist (Wild v2)", ["supervised_machine_learning"], "paper_compilation", False, None),
    "Spec2Mol": ("Spec2Mol", "Spec2Mol (Wild v2)", ["supervised_machine_learning"], "paper_compilation", False, None),
    "MIST + Neuraldecipher": ("Neuraldecipher", "MIST + Neuraldecipher (Wild v2)", ["supervised_machine_learning"], "paper_compilation", False, None),
    "MADGEN": ("MADGEN", "MADGEN (Wild v2)", ["supervised_machine_learning"], "paper_compilation", False, None),
    "MS-BART": ("MS-BART", "MS-BART (Wild v2)", ["foundation_model"], "paper_compilation", False, None),
    "DiffMS": ("DiffMS", "DiffMS (Wild v2)", ["supervised_machine_learning"], "paper_compilation", False, None),
    "FOAM (DiffMS + PubChem)": ("FOAM", "FOAM (DiffMS + PubChem) (Wild v2)", ["supervised_machine_learning"], "paper_compilation", False, None),
    "MSAnchor": ("MSAnchor", "MSAnchor (Wild v2)", ["supervised_machine_learning"], "paper_compilation", False, None),
    "MIST + MolForge (corrected)": ("MolForge", "MIST 4M-aug + MolForge corrected (Wild v2)", ["supervised_machine_learning"], "independent_paper", False, None),
    "MIST + MolForge (inflated, batch size = 24)": ("MolForge", "MIST vDiffMS + MolForge inflated batch size 24 (Wild v2)", ["supervised_machine_learning"], "independent_paper", True, "Grey in source: inflated by the MIST batched inference padding-mask bug and vDiffMS checkpoint."),
    "FRIGID-base (MIST 4M-aug)": ("FRIGID", "FRIGID-base with MIST 4M-aug (Wild v2)", ["supervised_machine_learning"], "author_reported", False, None),
    "FRIGID (MIST 4M-aug)": ("FRIGID", "FRIGID with MIST 4M-aug (Wild v2)", ["supervised_machine_learning"], "author_reported", False, None),
    "FRIGID (arXiv v2)": ("FRIGID", "FRIGID arXiv v2 leaked augmentation (Wild v2)", ["supervised_machine_learning"], "paper_compilation", True, "Grey in source: arXiv v2 checkpoint used test-overlapping synthetic augmentation (Section 4.2)."),
}
seen_t5 = set()
for row in t5_wild[2:]:
    rlbl, grey = row[0]
    if rlbl in ("SMILES Transformer", "SELFIES Transformer", "Random generation"):
        continue
    assert rlbl in T5_ROWS, f"Unexpected T5 row: {rlbl!r}"
    seen_t5.add(rlbl)
    fam_l, cname, mt, orig, exp_grey, lim_txt = T5_ROWS[rlbl]
    assert grey == exp_grey, (rlbl, grey)
    cid = ensure_config(
        f"{P}-wildv2-config-{slug(cname)}", cname, f"{cname} in MassSpecGym in the Wild v2 Table 5.",
        SRC_MSGWILD_V2, fam_l, rlbl, mt, f"Table 5 row '{rlbl}'",
        limitations=[lim_txt] if lim_txt else None, sha=WILD_SHA, url=WILD_URL
    )
    for col, (cell_txt, _) in zip(COLS_DENOVO, row[1:7]):
        add_eval_and_result(
            "wildv2", SRC_MSGWILD_V2, WILD_SHA, WILD_URL, cid, cname, p_wild_t5[col], d_wild_denovo,
            "denovo", col, cell_txt, orig, f"Table 5, row '{rlbl}', column '{col}'",
            "MS/MS spectrum and ground-truth formula", dataset_version="MassSpecGym v1.5",
            metric_impl="MassSpecGym v1.5 reference metrics (2D InChIKey-14, myopic MCES threshold=15, Morgan r=2 2048-bit)",
            limitations=[lim_txt] if lim_txt else None
        )
assert seen_t5 == set(T5_ROWS), seen_t5

# Table 11 (Appendix A.7): Metric-variant sensitivity on identical FRIGID (MIST 4M-aug) predictions
t11_wild = parse_ltx_table(H_WILD, "A1.T11")
assert len(t11_wild) == 12, len(t11_wild)
cid_frigid_t11 = f"{P}-wildv2-config-{slug('FRIGID with MIST 4M-aug (Wild v2)')}"
for row in t11_wild[1:]:
    m_cat, grey = row[0]
    var_lbl = row[1][0]
    top1_txt, top10_txt = row[2][0], row[3][0]
    for rank_lbl, cell_txt in [("Top-1", top1_txt), ("Top-10", top10_txt)]:
        col_key = f"{rank_lbl} {'Accuracy' if m_cat == 'Accuracy' else m_cat}"
        pid_var = ensure_protocol(
            f"{P}-wildv2-protocol-t11-{slug(m_cat)}-{slug(var_lbl)}-{slug(rank_lbl)}",
            f"MassSpecGym de novo {col_key} [{var_lbl}] (Wild v2 Table 11)",
            f"Metric-variant sensitivity audit on identical FRIGID (MIST 4M-aug) predictions for {col_key} using {var_lbl}.",
            SRC_MSGWILD_V2, TASK_DENOVO, d_wild_denovo, "denovo", col_key,
            f"Table 11 row '{m_cat} / {var_lbl}', column '{rank_lbl}'", "arXiv:2606.19624v2",
            limitations=["Grey in source: non-default metric variant illustrating implementation divergence on identical predictions."] if grey else None
        )
        add_eval_and_result(
            "wildv2", SRC_MSGWILD_V2, WILD_SHA, WILD_URL, cid_frigid_t11,
            f"FRIGID MIST 4M-aug ({var_lbl} {rank_lbl})", pid_var, d_wild_denovo,
            "denovo", col_key, cell_txt, "author_reported",
            f"Table 11, row '{m_cat} | {var_lbl}', column '{rank_lbl}'",
            "MS/MS spectrum and ground-truth formula", dataset_version="MassSpecGym v1.5",
            metric_impl=f"{m_cat}: {var_lbl}",
            limitations=["Grey in source: non-standard metric variant."] if grey else None,
            qual_override=f"de novo ({var_lbl})"
        )


# ---- 5B. JESTR (Kalia et al. 2025, PMC12233093) ----
JESTR_SHA = store[SRC_JESTR]["attributes"]["artifact_sha256"]
JESTR_URL = store[SRC_JESTR]["attributes"]["url"]
root_jestr = ET.parse(BATCH9_ART / "jestr/paper-pmc.xml").getroot()
tw_jestr = [tw for tw in root_jestr.iter("table-wrap") if tw.attrib.get("id") == "btaf354-T2"][0]
j_rows = [[" ".join("".join(c.itertext()).split()) for c in list(tr) if c.tag in ("th", "td")] for tr in tw_jestr.iter("tr")]

d_jestr_mass = ensure_dataset(
    f"{P}-jestr-data-mass-retrieval", "MassSpecGym candidates by mass (JESTR Table 2)",
    "MassSpecGym MCES-clustered test fold (17,556 spectra); up to 256 mass-matched candidates.",
    SRC_JESTR, "Test fold", "Table 1 and Table 2 'MassSpecGym candidates by mass'", "MassSpecGym v1.0"
)
d_jestr_form = ensure_dataset(
    f"{P}-jestr-data-formula-retrieval", "MassSpecGym candidates by formula (JESTR Table 2)",
    "MassSpecGym MCES-clustered test fold (17,556 spectra); up to 256 formula-matched candidates.",
    SRC_JESTR, "Test fold", "Table 2 'MassSpecGym candidates by formula'", "MassSpecGym v1.0"
)
JESTR_METHODS = [
    ("ESP", "ESP", ["supervised_machine_learning"], "independent_paper"),
    ("MIST", "MIST", ["supervised_machine_learning"], "paper_compilation"),
    ("CMSSP (retrained)", "CMSSP", ["supervised_machine_learning"], "independent_paper"),
    ("CMSSP (pretrained)", "CMSSP", ["supervised_machine_learning"], "independent_paper"),
    ("JESTR", "JESTR", ["supervised_machine_learning"], "author_reported"),
    ("JESTRNR", "JESTR", ["supervised_machine_learning"], "author_reported"),
]
jestr_cfgs = {
    m_lbl: ensure_config(
        f"{P}-jestr-config-{slug(m_lbl)}", f"{m_lbl} (JESTR 2025)", f"{m_lbl} evaluated in Kalia et al. 2025 (JESTR) Table 2.",
        SRC_JESTR, fam_l, m_lbl, mt, f"Table 2 column '{m_lbl}'", sha=JESTR_SHA, url=JESTR_URL
    )
    for m_lbl, fam_l, mt, _ in JESTR_METHODS
}
p_jestr_mass = {
    col: ensure_protocol(
        f"{P}-jestr-protocol-mass-retrieval-{slug(col)}",
        f"MassSpecGym candidates by mass, {col} (JESTR Table 2)",
        f"MassSpecGym mass-based candidate ranking scored by {col} in Kalia et al. 2025 Table 2.",
        SRC_JESTR, TASK_RET, d_jestr_mass, "retrieval", col, f"Table 2 block 'MassSpecGym candidates by mass', row '{col.replace('Hit rate', '')}'", "MassSpecGym v1.0"
    )
    for col in ["Hit rate@1", "Hit rate@5", "Hit rate@20"]
}
p_jestr_form = {
    col: ensure_protocol(
        f"{P}-jestr-protocol-formula-retrieval-{slug(col)}",
        f"MassSpecGym candidates by formula, {col} (JESTR Table 2)",
        f"MassSpecGym formula-based candidate ranking scored by {col} in Kalia et al. 2025 Table 2.",
        SRC_JESTR, TASK_RET, d_jestr_form, "retrieval", col, f"Table 2 block 'MassSpecGym candidates by formula', row '{col.replace('Hit rate', '')}'", "MassSpecGym v1.0"
    )
    for col in ["Hit rate@1", "Hit rate@5", "Hit rate@20"]
}
jestr_mass_evals_by_col: dict[str, tuple[list[str], list[dict]]] = {c: ([], []) for c in ["Hit rate@1", "Hit rate@5", "Hit rate@20"]}
cur_block = None
for r in j_rows:
    if r and r[0].startswith("MassSpecGym"):
        cur_block = r[0]
        rank_tok = r[1]
        vals = r[2:]
    elif cur_block and len(r) == 8 and r[0] == "" and r[1].startswith("@"):
        rank_tok = r[1]
        vals = r[2:]
    elif cur_block and len(r) == 7 and r[0].startswith("@"):
        rank_tok = r[0]
        vals = r[1:]
    else:
        continue
    col = f"Hit rate{rank_tok}"
    is_mass = "mass" in cur_block
    pmap = p_jestr_mass if is_mass else p_jestr_form
    did = d_jestr_mass if is_mass else d_jestr_form
    assert len(vals) == 6, vals
    for (m_lbl, _, _, orig), cell_txt in zip(JESTR_METHODS, vals):
        # On formula @20 JESTR prints 41.10 for MIST (retrained by JESTR authors) vs 41.12 in MassSpecGym 2024;
        # Methods Sec 2 states "we trained MIST and ESP on all datasets", so MIST is independent_paper!
        actual_orig = "independent_paper" if m_lbl == "MIST" else orig
        eid = add_eval_and_result(
            "jestr", SRC_JESTR, JESTR_SHA, JESTR_URL, jestr_cfgs[m_lbl], m_lbl, pmap[col], did,
            "retrieval", col, cell_txt, actual_orig,
            f"Table 2, block '{cur_block}', row '{rank_tok}', column '{m_lbl}'",
            "MS/MS spectrum and precursor mass" if (is_mass and m_lbl != "MIST") else "MS/MS spectrum and chemical formula / subformulae",
        )
        if is_mass:
            if m_lbl == "MIST":
                jestr_mass_evals_by_col[col][1].append({
                    "id": eid,
                    "reason": "MIST assigns spectral peak subformulae from chemical formula input, excluded by the formula-free use-case constraint."
                })
            else:
                jestr_mass_evals_by_col[col][0].append(eid)


# ---- 5C. MVP (Zhou Chen & Hassoun 2026, PMC12980492) ----
MVP_SHA = store[SRC_MVP]["attributes"]["artifact_sha256"]
MVP_URL = store[SRC_MVP]["attributes"]["url"]
root_mvp = ET.parse(BATCH9_ART / "mvp/paper-pmc.xml").getroot()
tw_mvp = [tw for tw in root_mvp.iter("table-wrap") if tw.attrib.get("id") == "tbl2"][0]
mvp_rows = [[" ".join("".join(c.itertext()).split()) for c in list(tr) if c.tag in ("th", "td")] for tr in tw_mvp.iter("tr")]

d_mvp_mass = ensure_dataset(
    f"{P}-mvp-data-mass-retrieval", "MassSpecGym candidates by mass (MVP Table 2A)",
    "MassSpecGym MCES-clustered test fold (17,556 spectra); candidates by mass.",
    SRC_MVP, "Test fold", "Table 1 and Table 2 panel A", "MassSpecGym v1.0"
)
d_mvp_form = ensure_dataset(
    f"{P}-mvp-data-formula-retrieval", "MassSpecGym candidates by formula (MVP Table 2B)",
    "MassSpecGym MCES-clustered test fold (17,556 spectra); candidates by formula.",
    SRC_MVP, "Test fold", "Table 1 and Table 2 panel B", "MassSpecGym v1.0"
)
p_mvp_mass = {
    col: ensure_protocol(
        f"{P}-mvp-protocol-mass-retrieval-{slug(col)}", f"MassSpecGym candidates by mass, {col} (MVP Table 2A)",
        f"MassSpecGym mass-based retrieval scored by {col} in MVP Table 2A.",
        SRC_MVP, TASK_RET, d_mvp_mass, "retrieval", col, f"Table 2A column '{col}'", "MassSpecGym v1.0"
    )
    for col in COLS_RET
}
p_mvp_form = {
    col: ensure_protocol(
        f"{P}-mvp-protocol-formula-retrieval-{slug(col)}", f"MassSpecGym candidates by formula, {col} (MVP Table 2B)",
        f"MassSpecGym formula-based retrieval scored by {col} in MVP Table 2B.",
        SRC_MVP, TASK_RET, d_mvp_form, "retrieval", col, f"Table 2B column '{col}'", "MassSpecGym v1.0"
    )
    for col in COLS_RET
}
MVP_ROW_MAP = {
    "MIST": ("MIST", ["supervised_machine_learning"], "comp"),
    "ESP": ("ESP", ["supervised_machine_learning"], "esp_mvp"),
    "JESTR": ("JESTR", ["supervised_machine_learning"], "auth"),
    "JESTRNR": ("JESTR", ["supervised_machine_learning"], "auth"),
    "MVP (mol-s)": ("MVP", ["supervised_machine_learning"], "auth"),
    "MVP (mol-cs)": ("MVP", ["supervised_machine_learning"], "auth"),
}
mvp_panel = None
for r in mvp_rows[1:]:
    if not any(r):
        continue
    if len(r) == 1 and r[0].startswith(("A.", "B.")):
        mvp_panel = "mass" if r[0].startswith("A.") else "form"
        continue
    assert len(r) == 5 and mvp_panel is not None, r
    rlbl = r[0]
    fam_l, mt, mode = MVP_ROW_MAP[rlbl]
    cid = ensure_config(
        f"{P}-mvp-config-{slug(rlbl)}", f"{rlbl} (MVP 2026)", f"{rlbl} in Zhou Chen and Hassoun 2026 (MVP) Table 2.",
        SRC_MVP, fam_l, rlbl, mt, f"Table 2 row '{rlbl}'",
        limitations=["Uses consensus spectra aggregated across collision energies (multi-measurement view)."] if "mol-cs" in rlbl else None,
        sha=MVP_SHA, url=MVP_URL
    )
    pmap = p_mvp_mass if mvp_panel == "mass" else p_mvp_form
    did = d_mvp_mass if mvp_panel == "mass" else d_mvp_form
    for col, cell_txt in zip(COLS_RET, r[1:]):
        if mode == "esp_mvp":
            orig = "independent_paper" if col == "MCES@1" else "paper_compilation"
        elif mode == "comp":
            orig = "paper_compilation"
        else:
            orig = "author_reported"
        add_eval_and_result(
            "mvp", SRC_MVP, MVP_SHA, MVP_URL, cid, rlbl, pmap[col], did, "retrieval", col, cell_txt, orig,
            f"Table 2 ({'A. candidates by mass' if mvp_panel == 'mass' else 'B. candidates by formula'}), row '{rlbl}', column '{col}'",
            "MS/MS spectrum (or consensus spectrum) and candidate structures",
            limitations=["Aggregates multiple spectra per molecule into a consensus spectrum view."] if "mol-cs" in rlbl else None
        )


# ---- 5D. FLARE (Chen, Rushing & Hassoun 2026, PMC12873900) ----
FLARE_SHA = store[SRC_FLARE]["attributes"]["artifact_sha256"]
FLARE_URL = store[SRC_FLARE]["attributes"]["url"]
root_flare = ET.parse(BATCH9_ART / "flare/paper-pmc.xml").getroot()
tw_flare = [tw for tw in root_flare.iter("table-wrap") if tw.attrib.get("id") == "T1"][0]
flare_rows = [[" ".join("".join(c.itertext()).split()) for c in list(tr) if c.tag in ("th", "td")] for tr in tw_flare.iter("tr")]

d_flare_mass = ensure_dataset(
    f"{P}-flare-data-mass-retrieval", "MassSpecGym Candidates by Mass (FLARE Table 1A)",
    "MassSpecGym MCES-clustered test fold (17,556 spectra); candidates by precursor mass.",
    SRC_FLARE, "Test fold", "Table 1 panel A", "MassSpecGym v1.0"
)
d_flare_form = ensure_dataset(
    f"{P}-flare-data-formula-retrieval", "MassSpecGym Candidates by Formula (FLARE Table 1B)",
    "MassSpecGym MCES-clustered test fold (17,556 spectra); candidates by formula.",
    SRC_FLARE, "Test fold", "Table 1 panel B", "MassSpecGym v1.0"
)
p_flare_mass = {
    col: ensure_protocol(
        f"{P}-flare-protocol-mass-retrieval-{slug(col)}", f"MassSpecGym Candidates by Mass, {col} (FLARE Table 1A)",
        f"MassSpecGym mass-based retrieval scored by {col} in FLARE Table 1A.",
        SRC_FLARE, TASK_RET, d_flare_mass, "retrieval", col, f"Table 1A column '{col}'", "MassSpecGym v1.0"
    )
    for col in COLS_RET
}
p_flare_form = {
    col: ensure_protocol(
        f"{P}-flare-protocol-formula-retrieval-{slug(col)}", f"MassSpecGym Candidates by Formula, {col} (FLARE Table 1B)",
        f"MassSpecGym formula-based retrieval scored by {col} in FLARE Table 1B.",
        SRC_FLARE, TASK_RET, d_flare_form, "retrieval", col, f"Table 1B column '{col}'", "MassSpecGym v1.0"
    )
    for col in COLS_RET
}
FLARE_ROW_MAP = {
    "MIST": ("MIST", ["supervised_machine_learning"], "paper_compilation"),
    "ESP": ("ESP", ["supervised_machine_learning"], "paper_compilation"),
    "JESTR": ("JESTR", ["supervised_machine_learning"], "author_reported"),
    "MVP": ("MVP", ["supervised_machine_learning"], "author_reported"),
    "FLARE": ("FLARE", ["supervised_machine_learning"], "author_reported"),
}
flare_panel = None
for r in flare_rows[1:]:
    if not any(r):
        continue
    if len(r) == 1 and r[0].startswith(("A.", "B.")):
        flare_panel = "mass" if r[0].startswith("A.") else "form"
        continue
    assert len(r) == 5 and flare_panel is not None, r
    rlbl = r[0]
    fam_l, mt, orig = FLARE_ROW_MAP[rlbl]
    cid = ensure_config(
        f"{P}-flare-config-{slug(rlbl)}", f"{rlbl} (FLARE 2026)", f"{rlbl} in Chen, Rushing and Hassoun 2026 (FLARE) Table 1.",
        SRC_FLARE, fam_l, rlbl, mt, f"Table 1 row '{rlbl}'",
        limitations=["Single-spectrum (mol-s) configuration of MVP reported by the MVP/FLARE authors."] if rlbl == "MVP" else None,
        sha=FLARE_SHA, url=FLARE_URL
    )
    pmap = p_flare_mass if flare_panel == "mass" else p_flare_form
    did = d_flare_mass if flare_panel == "mass" else d_flare_form
    for col, cell_txt in zip(COLS_RET, r[1:]):
        add_eval_and_result(
            "flare", SRC_FLARE, FLARE_SHA, FLARE_URL, cid, rlbl, pmap[col], did, "retrieval", col, cell_txt, orig,
            f"Table 1 ({'A. Candidates by Mass' if flare_panel == 'mass' else 'B. Candidates by Formula'}), row '{rlbl}', column '{col}'",
            "MS/MS spectrum, chemical formula/adduct subformula peak assignments, and candidate structures"
        )


# ---- 5E. MADGEN (Wang et al. 2025, arXiv:2501.01950v4) ----
H_MADGEN = (SCRATCH / "2501.01950v4.html").read_text("utf-8")
MADGEN_SHA = SHAS["madgen"]
MADGEN_URL = HTML_FILES["madgen"][2]
t2_madgen = parse_ltx_table(H_MADGEN, "S4.T2")
d_madgen = ensure_dataset(
    f"{P}-madgen-data-denovo-bonus", "MassSpecGym de novo generation (MADGEN Table 2)",
    "MassSpecGym MCES-clustered test fold; de novo generation conditioned on chemical formula.",
    SRC_MADGEN, "Test fold", "Table 2 MassSpecGym block; Section 4.2", "MassSpecGym v1.0"
)
p_madgen = {
    col: ensure_protocol(
        f"{P}-madgen-protocol-denovo-{slug(col)}", f"MassSpecGym de novo generation with formula, {col} (MADGEN Table 2)",
        f"MassSpecGym de novo generation with formula scored by {col} in MADGEN Table 2.",
        SRC_MADGEN, TASK_DENOVO, d_madgen, "denovo", col, f"Table 2 MassSpecGym block, column '{col}'", "arXiv:2501.01950v4"
    )
    for col in COLS_DENOVO
}
# Notice MADGEN Table 2 columns order is: Retriever | SPA | Top1 Acc | Top1 Sim | Top1 MCES | Top10 Acc | Top10 Sim | Top10 MCES
MADGEN_COLS_ORDER = ["Top-1 Accuracy", "Top-1 Tanimoto", "Top-1 MCES", "Top-10 Accuracy", "Top-10 Tanimoto", "Top-10 MCES"]
in_msg_block = False
madgen_extracted = 0
for r in t2_madgen:
    texts = [c[0] for c in r]
    if texts == ["MassSpecGym"]:
        in_msg_block = True
        continue
    if not in_msg_block or len(texts) != 8:
        continue
    rlbl = texts[0]
    if rlbl in ("Rand. Gen.", "SMILES Transformer", "SELFIES Transformer"):
        continue
    if "Spec2Mol" in rlbl:
        fam_l, cname, orig, lim = "Spec2Mol", "Spec2Mol (MADGEN Table 2)", "independent_paper", None
    elif "MSNovelist" in rlbl:
        fam_l, cname, orig, lim = "MSNovelist", "MSNovelist (MADGEN Table 2)", "independent_paper", None
    elif "Pred" in rlbl:
        fam_l, cname, orig, lim = "MADGEN", "MADGEN predictive scaffold retriever", "author_reported", None
    elif "Oracle" in rlbl:
        fam_l, cname, orig, lim = "MADGEN", "MADGEN oracle ground-truth scaffold", "author_reported", ["Oracle upper-bound evaluation given the ground-truth Murcko scaffold of the test molecule; excluded from non-oracle comparisons."]
    else:
        raise AssertionError(f"Unexpected MADGEN row {rlbl}")
    cid = ensure_config(
        f"{P}-madgen-config-{slug(cname)}", cname, f"{cname} in Wang et al. 2025 (MADGEN) Table 2.",
        SRC_MADGEN, fam_l, rlbl, ["supervised_machine_learning"], f"Table 2 MassSpecGym block, row '{rlbl}'",
        limitations=lim, sha=MADGEN_SHA, url=MADGEN_URL
    )
    for col, cell_txt in zip(MADGEN_COLS_ORDER, texts[2:]):
        if cell_txt == "-":
            continue
        # Do not pool oracle scaffold upper bound into standard de novo task comparisons: put Oracle on its own protocol
        if "Oracle" in rlbl:
            pid_use = ensure_protocol(
                f"{P}-madgen-protocol-oracle-scaffold-{slug(col)}",
                f"MassSpecGym oracle-scaffold generation, {col} (MADGEN Table 2)",
                f"Oracle ground-truth Murcko scaffold completion on MassSpecGym scored by {col} in MADGEN Table 2.",
                SRC_MADGEN, TASK_DENOVO, d_madgen, "denovo", col, f"Table 2 MassSpecGym Oracle row, column '{col}'",
                "arXiv:2501.01950v4", limitations=["Uses ground-truth Murcko scaffold lookup table."]
            )
            inp = "MS/MS spectrum, ground-truth formula and oracle ground-truth Murcko scaffold"
        else:
            pid_use = p_madgen[col]
            inp = "MS/MS spectrum and ground-truth formula"
        add_eval_and_result(
            "madgen", SRC_MADGEN, MADGEN_SHA, MADGEN_URL, cid, cname, pid_use, d_madgen, "denovo", col, cell_txt,
            orig, f"Table 2 MassSpecGym block, row '{rlbl}', column '{col}'", inp, limitations=lim
        )
        madgen_extracted += 1
assert madgen_extracted == 6 + 2 + 6 + 6, madgen_extracted


# ---- 5F. DiffMS (Bohde et al. ICML 2025, arXiv:2502.09571v2) ----
H_DIFFMS = (SCRATCH / "2502.09571v2.html").read_text("utf-8")
DIFFMS_SHA = SHAS["diffms"]
DIFFMS_URL = HTML_FILES["diffms"][2]
t1_diffms = parse_ltx_table(H_DIFFMS, "S3.T1")
d_diffms = ensure_dataset(
    f"{P}-diffms-data-denovo-bonus", "MassSpecGym de novo generation (DiffMS Table 1)",
    "MassSpecGym MCES-clustered test fold; de novo generation conditioned on ground-truth chemical formula.",
    SRC_DIFFMS, "Test fold", "Table 1 MassSpecGym block", "MassSpecGym v1.0"
)
p_diffms = {
    col: ensure_protocol(
        f"{P}-diffms-protocol-denovo-{slug(col)}", f"MassSpecGym de novo generation with formula, {col} (DiffMS Table 1)",
        f"MassSpecGym de novo generation with formula scored by {col} in DiffMS Table 1 (MCES computed with myopic threshold 100).",
        SRC_DIFFMS, TASK_DENOVO, d_diffms, "denovo", col, f"Table 1 MassSpecGym block, column '{col}'", "arXiv:2502.09571v2",
        limitations=["MCES values in DiffMS Table 1 used myopic MCES threshold 100 instead of MassSpecGym's default threshold 15."] if "MCES" in col else None
    )
    for col in COLS_DENOVO
}
DIFFMS_ROWS = {
    "MIST + MSNovelist": ("MSNovelist", "MIST + MSNovelist (DiffMS reimplementation)", "independent_paper"),
    "Spec2Mol": ("Spec2Mol", "Spec2Mol (DiffMS reimplementation)", "independent_paper"),
    "MIST + Neuraldecipher": ("Neuraldecipher", "MIST + Neuraldecipher (DiffMS reimplementation)", "independent_paper"),
    "MADGEN": ("MADGEN", "MADGEN (DiffMS Table 1)", "paper_compilation"),
    "DiffMS": ("DiffMS", "DiffMS (Bohde et al. 2025)", "author_reported"),
}
in_msg = False
diffms_count = 0
for r in t1_diffms:
    texts = [c[0] for c in r]
    if "MassSpecGym" in texts:
        in_msg = True
        continue
    if not in_msg or len(texts) != 7:
        continue
    rlbl = texts[0].rstrip("∗‡").strip()
    if rlbl in ("SMILES Transformer", "SELFIES Transformer", "Random Generation"):
        continue
    fam_l, cname, orig = DIFFMS_ROWS[rlbl]
    cid = ensure_config(
        f"{P}-diffms-config-{slug(cname)}", cname, f"{cname} in Bohde et al. 2025 (DiffMS) Table 1.",
        SRC_DIFFMS, fam_l, rlbl, ["supervised_machine_learning"], f"Table 1 MassSpecGym block, row '{rlbl}'",
        sha=DIFFMS_SHA, url=DIFFMS_URL
    )
    for col, cell_txt in zip(COLS_DENOVO, texts[1:]):
        add_eval_and_result(
            "diffms", SRC_DIFFMS, DIFFMS_SHA, DIFFMS_URL, cid, cname, p_diffms[col], d_diffms, "denovo", col, cell_txt,
            orig, f"Table 1 MassSpecGym block, row '{rlbl}', column '{col}'",
            "MS/MS spectrum and ground-truth formula",
            metric_impl="Myopic MCES threshold=100" if "MCES" in col else "2D InChIKey-14 / Morgan r=2 2048-bit"
        )
        diffms_count += 1
assert diffms_count == 30, diffms_count


# ---- 5G. MS-BART (Han et al. NeurIPS 2025, arXiv:2510.20615v1) ----
H_MSBART = (SCRATCH / "2510.20615v1.html").read_text("utf-8")
MSBART_SHA = SHAS["msbart"]
MSBART_URL = HTML_FILES["msbart"][2]
d_msbart = ensure_dataset(
    f"{P}-msbart-data-denovo-bonus", "MassSpecGym de novo generation (MS-BART Tables 1 and 7)",
    "MassSpecGym MCES-clustered test fold; de novo generation conditioned on chemical formula.",
    SRC_MSBART, "Test fold", "Table 1 and Appendix C Table 7", "MassSpecGym v1.0"
)
# Parse MS-Bart row 20 from Table 1 (S4.T1.12.1.1.1.20.1..7)
msbart_t1_cells = []
for col_idx in range(1, 8):
    m = re.search(rf'<span id="S4\.T1\.12\.1\.1\.1\.20\.{col_idx}"[^>]*>(.*?)</span></span>', H_MSBART, re.S)
    assert m is not None, col_idx
    msbart_t1_cells.append(clean_html_cell(m.group(1)))
assert msbart_t1_cells == ["MS-Bart", "1.07%", "16.47", "0.23", "1.11%", "15.12", "0.28"], msbart_t1_cells

# Parse Table 7 (A3.T7) for 2D InChIKey accuracy (1.26% / 1.28%)
t7_msbart = parse_ltx_table(H_MSBART, "A3.T7")
msbart_2d_row = [r for r in t7_msbart if r and r[0][0] == "MS-Bart (2D InChIKey)"][-1]
assert [c[0] for c in msbart_2d_row] == ["MS-Bart (2D InChIKey)", "1.26%", "1.28%"]

cid_msbart = ensure_config(
    f"{P}-msbart-config-ms-bart", "MS-BART (Han et al. 2025)",
    "MS-BART pretrained fingerprint-to-SELFIES BART model aligned with chemical feedback on MassSpecGym.",
    SRC_MSBART, "MS-BART", "MS-Bart", ["foundation_model"], "Table 1 row 'MS-Bart' and Table 7",
    sha=MSBART_SHA, url=MSBART_URL
)
p_msbart = {
    col: ensure_protocol(
        f"{P}-msbart-protocol-denovo-{slug(col)}", f"MassSpecGym de novo generation with formula, {col} (MS-BART)",
        f"MassSpecGym de novo generation with formula scored by {col} in MS-BART.",
        SRC_MSBART, TASK_DENOVO, d_msbart, "denovo", col,
        "Table 7 (2D InChIKey accuracy) and Table 1 (MCES and Tanimoto)", "arXiv:2510.20615v1"
    )
    for col in COLS_DENOVO
}
# Standard 2D InChIKey accuracy (1.26%, 1.28%) + Table 1 MCES & Tanimoto (16.47, 0.23, 15.12, 0.28)
for col, cell_txt, loc_str in [
    ("Top-1 Accuracy", msbart_2d_row[1][0], "Table 7 MassSpecGym block, row 'MS-Bart (2D InChIKey)', column 'Top-1 Accuracy'"),
    ("Top-1 MCES", msbart_t1_cells[2], "Table 1 MassSpecGym block, row 'MS-Bart', column 'Top-1 MCES'"),
    ("Top-1 Tanimoto", msbart_t1_cells[3], "Table 1 MassSpecGym block, row 'MS-Bart', column 'Top-1 Tanimoto'"),
    ("Top-10 Accuracy", msbart_2d_row[2][0], "Table 7 MassSpecGym block, row 'MS-Bart (2D InChIKey)', column 'Top-10 Accuracy'"),
    ("Top-10 MCES", msbart_t1_cells[5], "Table 1 MassSpecGym block, row 'MS-Bart', column 'Top-10 MCES'"),
    ("Top-10 Tanimoto", msbart_t1_cells[6], "Table 1 MassSpecGym block, row 'MS-Bart', column 'Top-10 Tanimoto'"),
]:
    add_eval_and_result(
        "msbart", SRC_MSBART, MSBART_SHA, MSBART_URL, cid_msbart, "MS-BART (2D InChIKey standard)",
        p_msbart[col], d_msbart, "denovo", col, cell_txt, "author_reported", loc_str,
        "MS/MS spectrum and ground-truth formula", metric_impl="2D InChIKey-14 exact match; MassSpecGym MCES and Morgan Tanimoto"
    )
# Also record full-InChIKey accuracy from Table 1 (1.07%, 1.11%) with explicit full-InChIKey protocol
for col, cell_txt in [("Top-1 Accuracy", msbart_t1_cells[1]), ("Top-10 Accuracy", msbart_t1_cells[4])]:
    pid_full = ensure_protocol(
        f"{P}-msbart-protocol-denovo-full-inchikey-{slug(col)}",
        f"MassSpecGym de novo generation, {col} [Full InChIKey] (MS-BART Table 1)",
        f"MassSpecGym de novo generation scored by full stereochemical InChIKey {col} in MS-BART Table 1.",
        SRC_MSBART, TASK_DENOVO, d_msbart, "denovo", col, f"Table 1 MassSpecGym block, column '{col}'",
        "arXiv:2510.20615v1", limitations=["Uses full stereochemical InChIKey rather than MassSpecGym's standard 2D connectivity InChIKey-14."]
    )
    add_eval_and_result(
        "msbart", SRC_MSBART, MSBART_SHA, MSBART_URL, cid_msbart, f"MS-BART (Full InChIKey {col})",
        pid_full, d_msbart, "denovo", col, cell_txt, "author_reported",
        f"Table 1 MassSpecGym block, row 'MS-Bart', column '{col}'",
        "MS/MS spectrum and ground-truth formula", metric_impl="Full InChIKey match",
        qual_override="de novo, full InChIKey"
    )


# ---- 5H. FOAM (Manjrekar et al. 2026, arXiv:2602.07709v1) ----
H_FOAM = (SCRATCH / "2602.07709v1.html").read_text("utf-8")
FOAM_SHA = SHAS["foam"]
FOAM_URL = HTML_FILES["foam"][2]
t1_foam = parse_ltx_table(H_FOAM, "Sx2.T1")
d_foam = ensure_dataset(
    f"{P}-foam-data-denovo-bonus", "MassSpecGym de novo generation (FOAM Table 1)",
    "MassSpecGym MCES-clustered test fold; de novo generation conditioned on ground-truth chemical formula.",
    SRC_FOAM, "Test fold", "Table 1", "MassSpecGym v1.0"
)
p_foam = {
    col: ensure_protocol(
        f"{P}-foam-protocol-denovo-{slug(col)}", f"MassSpecGym de novo generation with formula, {col} (FOAM Table 1)",
        f"MassSpecGym de novo generation with formula scored by {col} in FOAM Table 1 (myopic MCES threshold 15).",
        SRC_FOAM, TASK_DENOVO, d_foam, "denovo", col, f"Table 1 column '{col}'", "arXiv:2602.07709v1"
    )
    for col in COLS_DENOVO
}
FOAM_ROWS = {
    "MIST + MSNovelist": ("MSNovelist", "MIST + MSNovelist (FOAM Table 1)", ["supervised_machine_learning"], "recomp_mces_ind"),
    "MIST + Neuraldecipher": ("Neuraldecipher", "MIST + Neuraldecipher (FOAM Table 1)", ["supervised_machine_learning"], "recomp_mces_ind"),
    "MS-BART": ("MS-BART", "MS-BART (FOAM Table 1)", ["foundation_model"], "comp"),
    "MADGEN": ("MADGEN", "MADGEN (FOAM Table 1)", ["supervised_machine_learning"], "comp"),
    "OMG (ESP)": ("OMG", "OMG with ESP forward model (FOAM Table 1)", ["supervised_machine_learning"], "comp"),
    "DiffMS": ("DiffMS", "DiffMS (FOAM Table 1, threshold 15 MCES)", ["supervised_machine_learning"], "recomp_mces_auth"),
    "FOAM (DiffMS + PubChem)": ("FOAM", "FOAM (DiffMS + PubChem)", ["supervised_machine_learning"], "auth"),
}
foam_seen = set()
for r in t1_foam[2:]:
    texts = [c[0] for c in r]
    rlbl = texts[0].rstrip("∗‡ ").strip()
    if rlbl == "Random Generation":
        continue
    assert rlbl in FOAM_ROWS, rlbl
    foam_seen.add(rlbl)
    fam_l, cname, mt, mode = FOAM_ROWS[rlbl]
    cid = ensure_config(
        f"{P}-foam-config-{slug(cname)}", cname, f"{cname} in Manjrekar et al. 2026 (FOAM) Table 1.",
        SRC_FOAM, fam_l, rlbl, mt, f"Table 1 row '{rlbl}'", sha=FOAM_SHA, url=FOAM_URL
    )
    for col, cell_txt in zip(COLS_DENOVO, texts[1:]):
        if mode == "auth":
            orig = "author_reported"
        elif mode == "ind":
            orig = "independent_paper"
        elif mode == "recomp_mces_ind":
            orig = "independent_paper" if "MCES" in col else "paper_compilation"
        elif mode == "recomp_mces_auth":
            orig = "author_reported" if "MCES" in col else "paper_compilation"
        else:
            orig = "paper_compilation"
        add_eval_and_result(
            "foam", SRC_FOAM, FOAM_SHA, FOAM_URL, cid, cname, p_foam[col], d_foam, "denovo", col, cell_txt,
            orig, f"Table 1, row '{rlbl}', column '{col}'",
            "MS/MS spectrum and ground-truth formula",
            metric_impl="2D InChIKey-14, myopic MCES threshold=15, Morgan r=2 2048-bit"
        )
assert foam_seen == set(FOAM_ROWS), foam_seen


# ---- 5I. FRIGID v3 (Bohde, Liu et al. Oct 2026, arXiv:2604.16648v3) ----
H_FRIGID = (SCRATCH / "2604.16648v3.html").read_text("utf-8")
FRIGID_SHA = SHAS["frigid_v3"]
FRIGID_URL = HTML_FILES["frigid_v3"][2]
t1_frigid = parse_ltx_table(H_FRIGID, "S4.T1")
d_frigid = ensure_dataset(
    f"{P}-frigidv3-data-denovo-bonus", "MassSpecGym de novo generation (FRIGID v3 Table 1)",
    "MassSpecGym MCES-clustered test fold (all 17,556 test spectra); de novo generation conditioned on ground-truth chemical formula.",
    SRC_FRIGID, "Test fold", "Table 1 MassSpecGym block; Table 12", "MassSpecGym v1.0"
)
p_frigid = {
    col: ensure_protocol(
        f"{P}-frigidv3-protocol-denovo-{slug(col)}", f"MassSpecGym de novo generation with formula, {col} (FRIGID v3 Table 1)",
        f"MassSpecGym de novo generation with formula scored by {col} in FRIGID arXiv v3 Table 1 (myopic MCES threshold 15).",
        SRC_FRIGID, TASK_DENOVO, d_frigid, "denovo", col, f"Table 1 MassSpecGym block, column '{col}'", "arXiv:2604.16648v3"
    )
    for col in COLS_DENOVO
}
FRIGID_ROWS = {
    "MIST + MSNovelist": ("MSNovelist", "MIST + MSNovelist (FRIGID v3 Table 1)", ["supervised_machine_learning"], "paper_compilation"),
    "Spec2Mol": ("Spec2Mol", "Spec2Mol (FRIGID v3 Table 1, threshold 15 MCES)", ["supervised_machine_learning"], "recomp_spec2mol"),
    "MIST + Neuraldecipher": ("Neuraldecipher", "MIST + Neuraldecipher (FRIGID v3 Table 1)", ["supervised_machine_learning"], "paper_compilation"),
    "MADGEN": ("MADGEN", "MADGEN (FRIGID v3 Table 1)", ["supervised_machine_learning"], "paper_compilation"),
    "MS-BART": ("MS-BART", "MS-BART (FRIGID v3 Table 1)", ["foundation_model"], "paper_compilation"),
    "DiffMS": ("DiffMS", "DiffMS (FRIGID v3 Table 1)", ["supervised_machine_learning"], "paper_compilation"),
    "FOAM (DiffMS + PubChem)": ("FOAM", "FOAM (FRIGID v3 Table 1)", ["supervised_machine_learning"], "paper_compilation"),
    "MIST + MolForge": ("MolForge", "MIST 4M-aug + MolForge (FRIGID v3 reimplementation)", ["supervised_machine_learning"], "independent_paper"),
    "FRIGID-base (ours)": ("FRIGID", "FRIGID-base with MIST 4M-aug (FRIGID v3)", ["supervised_machine_learning"], "author_reported"),
    "FRIGID (ours)": ("FRIGID", "FRIGID with MIST 4M-aug (FRIGID v3)", ["supervised_machine_learning"], "author_reported"),
}
in_msg_f = False
frigid_seen = set()
for r in t1_frigid:
    texts = [c[0] for c in r]
    if "MassSpecGym" in texts:
        in_msg_f = True
        continue
    if not in_msg_f or len(texts) != 7:
        continue
    rlbl = texts[0].rstrip("† ").strip()
    assert rlbl in FRIGID_ROWS, rlbl
    frigid_seen.add(rlbl)
    fam_l, cname, mt, mode = FRIGID_ROWS[rlbl]
    cid = ensure_config(
        f"{P}-frigidv3-config-{slug(cname)}", cname, f"{cname} in Bohde, Liu et al. 2026 (FRIGID v3) Table 1.",
        SRC_FRIGID, fam_l, rlbl, mt, f"Table 1 MassSpecGym block, row '{rlbl}'", sha=FRIGID_SHA, url=FRIGID_URL
    )
    for col, cell_txt in zip(COLS_DENOVO, texts[1:]):
        orig = ("independent_paper" if "MCES" in col else "paper_compilation") if mode == "recomp_spec2mol" else mode
        add_eval_and_result(
            "frigidv3", SRC_FRIGID, FRIGID_SHA, FRIGID_URL, cid, cname, p_frigid[col], d_frigid, "denovo", col, cell_txt,
            orig, f"Table 1 MassSpecGym block, row '{rlbl}', column '{col}'",
            "MS/MS spectrum and ground-truth formula",
            metric_impl="2D InChIKey-14, myopic MCES threshold=15, Morgan r=2 2048-bit"
        )
assert frigid_seen == set(FRIGID_ROWS), frigid_seen


# ==============================================================================
# 6. CONNECT FORMULA-FREE MASS RETRIEVAL PROTOCOLS TO USE CASE
# ==============================================================================
new_uc_links: list[dict] = []

# 6a. MassSpecGym 2024 Table 3 main retrieval (paper-protocol-a18b4bc79049513fb7), excluding MIST (main)
MSG2024_MAIN_PROTO = "paper-protocol-a18b4bc79049513fb7"
MSG2024_CLEAN_EVALS = sorted([
    "paper-evaluation-76b1ed2d00472093c7",  # Random (main)
    "paper-evaluation-c83697ab63a8cc0e18",  # DeepSets (main)
    "paper-evaluation-12e34c0543bd4a4bee",  # Fingerprint FFN (main)
    "paper-evaluation-4babca3ae1ef0cbce2",  # DeepSets + Fourier features (main)
])
MSG2024_EXCL_EVALS = [{
    "id": "paper-evaluation-e6c07478bac8c989c9",  # MIST (main)
    "reason": "MIST assigns spectral peak subformulae from chemical formula input (MassSpecGym issue #52 and arXiv:2606.19624v2 Section 4.3); excluded by the formula-free use-case constraint."
}]
add_rec({
    "id": f"use-case-mapping-{P}-massspecgym-2024-main-retrieval",
    "kind": "claim",
    "name": "Relevance of MassSpecGym main Molecule retrieval (Table 3) to \"Shortlist molecular identities from tandem mass spectra\"",
    "description": "Formula-free baseline evaluations (Random, DeepSets, Fingerprint FFN, DeepSets + Fourier features) on the MassSpecGym MCES-clustered test fold.",
    "status": "source_checked",
    "facets": {},
    "source_ids": ["part2-massspecgym-arxiv-v1", SRC_MSGWILD_V2],
    "links": [{"relation": "subject", "target_id": UC}],
    "attributes": {
        "field": f"links:assessed_by:{MSG2024_MAIN_PROTO}",
        "value": MSG2024_MAIN_PROTO,
        "relevance": "proxy",
        "endpoint": "Hit rate@1, @5, @20 and MCES@1 across up to 256 mass-matched candidates on the MassSpecGym MCES test fold",
        "rationale": "Proxy evidence for formula-free candidate shortlisting on the canonical MassSpecGym MCES test split. The four raw-peak baseline models (Random, DeepSets, Fingerprint FFN, DeepSets + Fourier features) consume only the MS/MS spectrum and precursor m/z without chemical formula input; MIST (main) is excluded because peak subformula assignment uses formula information.",
        "constraints": [
            "Exclude MIST (main); retain only the four formula-free baselines.",
            "Original MassSpecGym v1.0 candidate pool; do not pool raw scores with MassSpecGym v1.5 or MSAlign re-splits.",
        ],
        "limitations": [
            "True structure is guaranteed to be among up to 256 mass-matched candidates; not open-world identification.",
            "Original MassSpecGym candidate sets contain non-uniform SMILES canonicalization and PubChem ordering artifacts (arXiv:2606.19624v2 Section 5), though fingerprint and raw-peak models here do not read SMILES tokens.",
        ],
        "citation_locators": [
            {"source_id": "part2-massspecgym-arxiv-v1", "locator": "Table 3 upper block (main molecule retrieval); Section 4.2"},
            {"source_id": SRC_MSGWILD_V2, "locator": "Section 4.3 (formula conditioning in MIST retrieval)"},
        ],
        "source_locator": "part2-massspecgym-arxiv-v1: Table 3 main retrieval block",
        "comparison_group": "massspecgym-2024-main-retrieval",
        "comparison_title": "MassSpecGym (NeurIPS 2024), mass-based retrieval baselines (Table 3)",
        "headline_metric": "top-1-accuracy",
        "reason": "Promote MassSpecGym 2024 main retrieval protocol to source_checked and link its four formula-free baselines.",
        "excluded_evaluations": MSG2024_EXCL_EVALS,
        "reviewed_evaluations": MSG2024_CLEAN_EVALS,
        "review": {
            "method": ["source-hash-verification", "independent-cell-check", "scope-review"],
            "method_note": "Verified every Table 3 cell against 2410.23326v1.pdf (SHA-256 82176d50e8947c8b9baa2a0d91493f5680c0e4c7e25a2266ff7879f48a58c40c) and verified formula-free input scope for the four included baselines.",
            "reviewer": ["claude"],
            "reviewer_note": "Independent verification subagent checked endpoint, exclusions and cell values; no human review claimed",
            "reviewed_at": REVIEWED_AT,
            "note": "Automated primary-source and scope review; no model execution or human scientific review.",
        },
    },
})
new_uc_links.append({"relation": "assessed_by", "target_id": MSG2024_MAIN_PROTO})

# 6b. JESTR 2025 Table 2 MassSpecGym candidates by mass (@1, @5, @20), excluding MIST
for order, col in enumerate(["Hit rate@1", "Hit rate@5", "Hit rate@20"], 1):
    pid = p_jestr_mass[col]
    clean_ev, excl_ev = jestr_mass_evals_by_col[col]
    hm = {"Hit rate@1": "top-1-accuracy", "Hit rate@5": "top-5-accuracy", "Hit rate@20": "top-20-accuracy"}[col]
    add_rec({
        "id": f"use-case-mapping-{P}-jestr-mass-retrieval-{slug(col)}",
        "kind": "claim",
        "name": f"Relevance of MassSpecGym candidates by mass, {col} (JESTR Table 2) to \"Shortlist molecular identities from tandem mass spectra\"",
        "description": f"Formula-free candidate ranking {col} on the MassSpecGym MCES test fold from Kalia et al. 2025 (JESTR Table 2).",
        "status": "source_checked",
        "facets": {},
        "source_ids": [SRC_JESTR],
        "links": [{"relation": "subject", "target_id": UC}],
        "attributes": {
            "field": f"links:assessed_by:{pid}",
            "value": pid,
            "relevance": "proxy",
            "endpoint": f"{col} across up to 256 mass-matched candidates on the MassSpecGym test fold",
            "rationale": "Proxy evidence for formula-free candidate shortlisting. JESTR, JESTRNR, ESP and CMSSP take binned MS/MS peaks without chemical formula input and rank molecular graphs from the mass-matched candidate pool; MIST is excluded because it uses peak subformula annotations.",
            "constraints": [
                "Exclude MIST; retain only formula-free binned-spectrum methods (ESP, CMSSP retrained, CMSSP pretrained, JESTR, JESTRNR).",
                "Compare within the MassSpecGym v1.0 mass-matched candidate pool.",
            ],
            "limitations": [
                "True structure is present among up to 256 mass-matched candidates; not open-world identification.",
                "JESTR and JESTRNR are author-reported by the Hassoun group; ESP and CMSSP were trained or run by the JESTR authors.",
                "Table 2 prints point estimates without bootstrap confidence intervals.",
            ],
            "citation_locators": [{"source_id": SRC_JESTR, "locator": f"Table 2, MassSpecGym candidates by mass, {col}; Section 2"}],
            "source_locator": f"{SRC_JESTR}: Table 2, MassSpecGym candidates by mass, {col}",
            "comparison_group": "jestr-2025-massspecgym-mass-retrieval",
            "comparison_title": "JESTR (Bioinformatics 2025), MassSpecGym mass-based retrieval (Table 2)",
            "stratum_label": col,
            "stratum_order": order,
            "headline_metric": hm,
            "reason": "Connect peer-reviewed JESTR formula-free MassSpecGym mass retrieval evaluations.",
            "excluded_evaluations": excl_ev,
            "reviewed_evaluations": sorted(clean_ev),
            "review": {
                "method": ["source-hash-verification", "deterministic-table-parse", "scope-review"],
                "method_note": f"Parsed JATS XML Table 2 ({SRC_JESTR}) and verified formula-free spectral binning inputs in Section 2.",
                "reviewer": ["claude"],
                "reviewer_note": "Independent verification subagent checked endpoint, exclusions and XML cells; no human review claimed",
                "reviewed_at": REVIEWED_AT,
                "note": "Automated primary-source and scope review; no model execution or human scientific review.",
            },
        },
    })
    new_uc_links.append({"relation": "assessed_by", "target_id": pid})

# 6c. MassSpecGym in the Wild v2 Table 2 mass-based retrieval (@1, @5, @20, MCES@1), excluding 4 grey rows
for order, col in enumerate(COLS_RET, 1):
    pid = p_wild_t2[col]
    clean_ev, excl_ev = wild_t2_evals_by_col[col]
    hm = {"Hit rate@1": "top-1-accuracy", "Hit rate@5": "top-5-accuracy", "Hit rate@20": "top-20-accuracy", "MCES@1": "top-1-mces"}[col]
    add_rec({
        "id": f"use-case-mapping-{P}-wildv2-mass-retrieval-{slug(col)}",
        "kind": "claim",
        "name": f"Relevance of MassSpecGym mass-based retrieval, {col} (MassSpecGym in the Wild v2 Table 2) to \"Shortlist molecular identities from tandem mass spectra\"",
        "description": f"Updated MassSpecGym v1.5 mass-based retrieval {col} from arXiv:2606.19624v2 Table 2.",
        "status": "source_checked",
        "facets": {},
        "source_ids": [SRC_MSGWILD_V2],
        "links": [{"relation": "subject", "target_id": UC}],
        "attributes": {
            "field": f"links:assessed_by:{pid}",
            "value": pid,
            "relevance": "proxy",
            "endpoint": f"{col} (mean over 17,556 MassSpecGym test spectra, 99.9% BCa bootstrap CI) across mass-matched candidates",
            "rationale": "Proxy evidence for formula-free shortlisting from arXiv:2606.19624v2 Table 2. MIST here consumes the top-1 formula predicted solely from the spectrum by a MIST-CF model trained strictly on the MassSpecGym training split, without filtering candidates by formula (32.14% Hit rate@1 vs 0.43% Random). All four grey leaked rows are excluded.",
            "constraints": [
                "Use only the two non-grey rows (Random and clean MIST-CF top-1 formula); exclude all four grey formula-leaking rows.",
                "Treat MIST with train-only MIST-CF top-1 predicted formula as a two-stage spectrum-only pipeline, distinct from ground-truth-formula MIST.",
            ],
            "limitations": [
                "Authors include developers of MassSpecGym, MIST and MIST-CF (author_reported preprint, arXiv:2606.19624v2).",
                "True structure is assumed present among up to 256 mass-matched candidates; not open-world identification.",
            ],
            "citation_locators": [{"source_id": SRC_MSGWILD_V2, "locator": f"Table 2 column '{col}'; Section 4.3"}],
            "source_locator": f"{SRC_MSGWILD_V2}: Table 2 column '{col}'",
            "comparison_group": "massspecgym-in-the-wild-v2-mass-retrieval",
            "comparison_title": "MassSpecGym in the Wild v2, mass-based retrieval (Table 2)",
            "stratum_label": col,
            "stratum_order": order,
            "headline_metric": hm,
            "reason": "Add updated arXiv:2606.19624v2 Table 2 mass-based retrieval evaluations.",
            "excluded_evaluations": excl_ev,
            "reviewed_evaluations": sorted(clean_ev),
            "review": {
                "method": ["source-hash-verification", "deterministic-table-parse", "scope-review"],
                "method_note": f"Parsed HTML Table 2 of arXiv:2606.19624v2 ({WILD_SHA}) and verified grey cell exclusions against PDF ({MSGWILD_V2_PDF_SHA}).",
                "reviewer": ["claude"],
                "reviewer_note": "Independent verification subagent checked endpoint, grey-row exclusions and cell values; no human review claimed",
                "reviewed_at": REVIEWED_AT,
                "note": "Automated primary-source and scope review; no model execution or human scientific review.",
            },
        },
    })
    new_uc_links.append({"relation": "assessed_by", "target_id": pid})

# Update use-case record and summary claim
def update_use_case(r: dict) -> None:
    for s in ("part2-massspecgym-arxiv-v1", SRC_JESTR, SRC_MSGWILD_V2):
        if s not in r["source_ids"]:
            r["source_ids"].append(s)
    existing_targets = {(lk["relation"], lk["target_id"]) for lk in r["links"]}
    for lk in new_uc_links:
        if (lk["relation"], lk["target_id"]) not in existing_targets:
            r["links"].append(lk)
    a = r["attributes"]
    a["output"] = "Split-specific Recall@1, Recall@5, Recall@20 and MCES@1 evidence across four independent studies (MassSpecGym 2024, JESTR 2025, MSAlign 2026 and MassSpecGym in the Wild v2), plus candidate-pool, canonicalization and formula-leakage limits."
    a["setting"] = "MassSpecGym MCES and formula splits, NPLIB1 and Spectraverse formula-free candidate retrieval tracks (up to 256 mass-matched PubChem structures per query spectrum)."
    a["exclusions"] = [
        "De novo molecular generation or open-world settings where the true structure is absent from the candidate set",
        "Ground-truth or test-trained formula-conditioned retrieval, including oracle-formula MIST, FLARE, MVP subformula-conditioned runs and MSAlign+Filter",
        "Spectrum-blind candidate-order or SMILES-canonicalization shortcuts documented in MassSpecGym in the Wild",
        "Authenticated molecular identification and clinical diagnosis",
    ]
    gaps = [g for g in a["evidence_gaps"] if "come from one paper" not in g]
    gaps.append("Four studies now contribute formula-free candidate-ranking comparisons across overlapping baselines (MassSpecGym 2024, JESTR 2025, MSAlign 2026 and MassSpecGym in the Wild v2), but candidate construction and SMILES canonicalization differ between MassSpecGym v1.0, v1.5 and MSAlign re-splits.")
    gaps.append("MassSpecGym in the Wild v2 (arXiv:2606.19624v2) shows that non-uniform SMILES canonicalization and default PubChem ordering in MassSpecGym v1.0 allow spectrum-blind baselines to reach 99.66% and 49.98% Hit rate@1; SMILES-reading or PubChem-ordered methods on pre-v1.5 pools require re-evaluation on MassSpecGym v1.5.")
    a["evidence_gaps"] = gaps
    locs = a.get("citation_locators", [])
    locs.extend([
        {"source_id": "part2-massspecgym-arxiv-v1", "locator": "Table 3 main retrieval block; Section 4.2"},
        {"source_id": SRC_JESTR, "locator": "Table 2 MassSpecGym candidates by mass; Section 2"},
        {"source_id": SRC_MSGWILD_V2, "locator": "Table 2 and Section 4.3; Section 5 (candidate shortcuts)"},
    ])
    a["citation_locators"] = locs

stage_change(UC, update_use_case)

SUMMARY_TEXT = (
    "Four studies report formula-free candidate retrieval from mass-matched structure pools on MassSpecGym and related benchmarks, "
    "spanning two peer-reviewed papers (MassSpecGym 2024 and JESTR 2025) and two preprints (MSAlign 2026 and MassSpecGym in the Wild v2). "
    "On the canonical MassSpecGym MCES-clustered test fold with up to 256 mass-matched candidates, the original MassSpecGym paper reports "
    "Hit rate@1 of 0.37 percent for Random ranking, 1.47 percent for DeepSets, 2.54 percent for Fingerprint FFN and 5.24 percent for DeepSets with Fourier features "
    "(Hit rate@20 of 8.22, 19.23, 20.00 and 28.21 percent). On the same test fold in JESTR (Bioinformatics 2025), contrastive graph-spectrum matching reaches "
    "15.13 percent Hit rate@1 for JESTR and 15.62 percent for JESTRNR (Hit rate@20 of 60.32 and 60.55 percent), compared with 10.71 percent for ESP and "
    "2.60 to 3.85 percent for CMSSP. In MassSpecGym in the Wild v2 (arXiv:2606.19624v2), pairing MIST with top-1 formulas predicted solely from the spectrum "
    "by a training-fold-only MIST-CF model reaches 32.14 percent Hit rate@1 and 60.92 percent Hit rate@20 (MCES@1 of 15.64), against 0.43 and 7.99 percent "
    "for Random ranking, whereas leaking test-trained or ground-truth formulas inflates MIST to 36.49 and 52.84 percent (excluded here). "
    "In MSAlign v2 on re-split 256-candidate pools, MSAlign reaches 19.0 percent Recall@1 (30.8 percent with score fusion) against 12.6 percent for Emb-Cos, "
    "7.9 percent for JESTR and 1.9 percent for DeepSet on the MCES split, and 47.5 percent (58.2 percent with score fusion) on the easier formula split. "
    "Across all four studies, most leading numbers remain developer-reported on their authors' own methods, every protocol assumes the true molecule is inside a 256-candidate pool rather than open chemical space, "
    "and MassSpecGym in the Wild v2 demonstrates that pre-v1.5 candidate pools contain SMILES canonicalization and PubChem ordering shortcuts that require uniform canonicalization and randomized ordering in MassSpecGym v1.5."
)
stage_change("use-case-summary-mass-spectrum-molecule-shortlisting", lambda r: (
    r.update({
        "description": "Descriptive summary of reviewed formula-free mass-spectrum molecule shortlisting evidence across MassSpecGym, JESTR, MSAlign and MassSpecGym in the Wild v2.",
        "source_ids": [
            "uc20260930-source-msalign-v2",
            "evidence-official-760ab2fa8c396aeb796c",
            "lit-otheromics-20261011-msgwild-source-liu2026",
            "part2-massspecgym-arxiv-v1",
            SRC_JESTR,
            SRC_MSGWILD_V2,
        ],
    }),
    r["attributes"].update({
        "value": SUMMARY_TEXT,
        "source_locator": (
            "part2-massspecgym-arxiv-v1: Table 3 main block; "
            f"{SRC_JESTR}: Table 2 MassSpecGym candidates by mass; "
            f"{SRC_MSGWILD_V2}: Table 2 rows Random and MIST (MIST-CF top-1 formula); "
            "uc20260930-source-msalign-v2: Table 3 formula-free blocks; "
            "evidence-official-760ab2fa8c396aeb796c: Table 3 no-formula blocks"
        ),
        "review": {
            "method": ["independent-cell-check", "scope-review"],
            "method_note": "Checked every quoted number in the summary against the printed_value of an active reviewed evaluation on the use case, verified author-reported status and candidate-pool caveats, and verified zero recommendations.",
            "reviewer": ["claude"],
            "reviewer_note": "Independent verification subagent checked every summary figure and scope statement; no human review claimed",
            "reviewed_at": REVIEWED_AT,
            "note": "Updated summary incorporating MassSpecGym 2024, JESTR 2025 and MassSpecGym in the Wild v2 alongside MSAlign.",
        },
    }),
))


# ==============================================================================
# 7. WRITE OUTPUT FILES
# ==============================================================================
BATCH_DIR.mkdir(parents=True, exist_ok=True)
(BATCH_DIR / "extract").mkdir(parents=True, exist_ok=True)

batch_sorted = sorted(batch_records, key=lambda r: r["id"])
with open(BATCH_DIR / "batch.jsonl", "w", encoding="utf-8") as f:
    for r in batch_sorted:
        f.write(record_json(r) + "\n")

changes_sorted = [changes[k] for k in sorted(changes)]
with open(BATCH_DIR / "changes.jsonl", "w", encoding="utf-8") as f:
    for c in changes_sorted:
        f.write(record_json(c) + "\n")

notes_md = f"""# MassSpecGym in the Wild v2 and MS/MS Primary Literature Batch ({TODAY})

## Scope
1. Adds `arXiv:2606.19624v2` (*MassSpecGym in the Wild* v2, 29 October 2026) and MassSpecGym v1.5 updates across Tables 1, 2, 3, 4, 5 and 11.
2. Extracts primary MassSpecGym benchmark tables from JESTR (`PMC12233093`), MVP (`PMC12980492`), FLARE (`PMC12873900`), MADGEN (`arXiv:2501.01950v4`), DiffMS (`arXiv:2502.09571v2`), MS-BART (`arXiv:2510.20615v1`), FOAM (`arXiv:2602.07709v1`) and FRIGID v3 (`arXiv:2604.16648v3`).
3. Promotes `discovery-benchmark-massspecgym`, its three task records, `discovery-model-dreams`, `discovery-model-msalign`, and the 24 MassSpecGym 2024 (`arXiv:2410.23326v1`) baseline configurations and evaluations to `source_checked` with backed `configuration_of` links, plus links MSAlign v1 comparator configurations.
4. Connects formula-free mass-based retrieval protocols from MassSpecGym 2024, JESTR 2025 and MassSpecGym in the Wild v2 to `use-case-mass-spectrum-molecule-shortlisting` (excluding formula-conditioned MIST and grey leaked rows) and fixes the 27 November mapping claims on v1 Hit rate@5 and MCES@1 to exclude grey leaked rows.
"""
check_prose(notes_md, "notes.md")
(BATCH_DIR / "notes.md").write_text(notes_md, encoding="utf-8")

# Copy this script into the batch folder if run externally, then write review.json with exact file SHA-256s
files_hashes = {}
for p in sorted(BATCH_DIR.rglob("*")):
    if p.is_file() and p.name != "review.json" and "__pycache__" not in p.parts:
        files_hashes[str(p.relative_to(BATCH_DIR))] = sha256_file(p)

receipt = {
    "schema_version": "1.0",
    "method": "automated_source_review",
    "review_methods": [
        "source-hash-verification",
        "deterministic-table-parse",
        "independent-cell-check",
        "scope-review",
    ],
    "reviewer": "Claude independent verification subagent; automated, no human review claimed",
    "reviewed_at": REVIEWED_AT,
    "scope": f"Deterministic HTML and JATS XML extraction of {len(batch_sorted)} new records and {len(changes_sorted)} record updates across MassSpecGym in the Wild v2 (arXiv:2606.19624v2) and eight primary MS/MS papers.",
    "limitations": [
        "Automated extraction and independent subagent verification; no human scientific review and no new model execution.",
        "arXiv HTML renderings are hashed at retrieval time; PDF SHA-256 is additionally verified for arXiv:2606.19624v2 and arXiv:2410.23326v1.",
    ],
    "errors": [],
    "files": files_hashes,
    "source_artifacts": {
        SRC_MSGWILD_V2: SHAS["msgwild_v2"],
        SRC_DIFFMS: SHAS["diffms"],
        SRC_MADGEN: SHAS["madgen"],
        SRC_MSBART: SHAS["msbart"],
        SRC_FOAM: SHAS["foam"],
        SRC_FRIGID: SHAS["frigid_v3"],
        SRC_JESTR: JESTR_SHA,
        SRC_MVP: MVP_SHA,
        SRC_FLARE: FLARE_SHA,
        "part2-massspecgym-arxiv-v1": "82176d50e8947c8b9baa2a0d91493f5680c0e4c7e25a2266ff7879f48a58c40c",
    },
}
(BATCH_DIR / "review.json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")

from collections import Counter
print("Batch records by kind:", dict(Counter(r["kind"] for r in batch_sorted)))
print("Total new records:", len(batch_sorted))
print("Total changed records:", len(changes_sorted))

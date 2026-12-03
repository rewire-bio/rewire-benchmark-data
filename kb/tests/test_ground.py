"""Unit and end-to-end tests for rule-based configuration grounding (`kb/ground.py`)."""

from __future__ import annotations

import copy
import gzip
import hashlib
import io
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

KB_DIR = Path(__file__).resolve().parents[1]
TOOLS_DIR = KB_DIR / "tools"
REPO_ROOT = KB_DIR.parent
for path_str in (str(REPO_ROOT), str(TOOLS_DIR)):
    if path_str not in sys.path:
        sys.path.insert(0, path_str)

import check_pr_public_records as cpr  # noqa: E402
from kb import ground  # noqa: E402
from kb import grounding_rules  # noqa: E402
from kb import ingest  # noqa: E402
from kb import promote  # noqa: E402
from kb import verify  # noqa: E402
from kb.queries import public_ids  # noqa: E402


FIXTURE_DIR = KB_DIR / "tests/fixtures/ingest_paper"


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _shard_of(rid: str) -> str:
    return _sha256_text(rid)[:1]


def _seed_store_dirs(root: Path) -> None:
    for rel in (
        "data/entities",
        "data/evidence/evaluations",
        "data/evidence/results",
        "data/provenance/records",
        "data/archive/objects",
        "data/omics/layers",
    ):
        (root / rel).mkdir(parents=True, exist_ok=True)
    for meta in ("vocab", "ontology"):
        tgt = root / "data" / meta
        if not tgt.exists():
            shutil.copytree(REPO_ROOT / "data" / meta, tgt)


def _write_store_records_with_prov(root: Path, records: list[dict], added_in: str = "seed-batch") -> None:
    by_path: dict[Path, list[dict]] = {}
    prov_by_path: dict[Path, list[dict]] = {}
    for rec in records:
        rid = str(rec["id"])
        kind = str(rec["kind"])
        if kind in {"evaluation", "result", "claim"}:
            fpath = root / f"data/evidence/{kind}s/{_shard_of(rid)}.jsonl"
        else:
            fpath = root / f"data/entities/{kind}s.jsonl"
        by_path.setdefault(fpath, []).append(rec)
        ppath = root / f"data/provenance/records/{_shard_of(rid)}.jsonl"
        line = json.dumps(rec, ensure_ascii=False, separators=(",", ":"))
        prov_by_path.setdefault(ppath, []).append({
            "id": rid,
            "sha256": _sha256_text(line),
            "added_in": added_in,
            "added_by": "records:add",
            "changed_by": [],
        })

    for fpath, recs in by_path.items():
        fpath.parent.mkdir(parents=True, exist_ok=True)
        existing = {}
        if fpath.is_file():
            for line in fpath.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    r = json.loads(line)
                    existing[r["id"]] = r
        for r in recs:
            existing[r["id"]] = r
        ordered = [existing[k] for k in sorted(existing)]
        fpath.write_text(
            "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in ordered),
            encoding="utf-8",
        )

    for ppath, rows in prov_by_path.items():
        ppath.parent.mkdir(parents=True, exist_ok=True)
        existing_p = {}
        if ppath.is_file():
            for line in ppath.read_text(encoding="utf-8").splitlines():
                if line.strip():
                    p = json.loads(line)
                    existing_p[p["id"]] = p
        for p in rows:
            existing_p.setdefault(p["id"], p)
        ordered_p = [existing_p[k] for k in sorted(existing_p)]
        ppath.write_text(
            "".join(json.dumps(p, ensure_ascii=False, separators=(",", ":")) + "\n" for p in ordered_p),
            encoding="utf-8",
        )


def _write_fake_records_cli(script_path: Path) -> list[str]:
    """Create a lightweight Python stand-in for `npm run records --` that enforces provenance hashes."""
    code = """
import hashlib, json, sys
from pathlib import Path

args = sys.argv[1:]
root = Path(".")
check_shapes = False
pos = []
i = 0
while i < len(args):
    if args[i] == "--root":
        root = Path(args[i + 1])
        i += 2
    elif args[i] == "--shapes":
        check_shapes = True
        i += 1
    else:
        pos.append(args[i])
        i += 1

assert pos[0] == "change" and pos[3] == "--changes", pos
review_path, batch_dir, changes_file = pos[1], pos[2], Path(pos[4])
change_rows = [json.loads(l) for l in changes_file.read_text("utf-8").splitlines() if l.strip()]

def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()

# Map every existing store record and provenance line
rec_paths = list((root / "data/entities").glob("*.jsonl")) + list((root / "data/evidence").rglob("*.jsonl"))
recs = {}
rec_file_of = {}
for p in rec_paths:
    for line in p.read_text("utf-8").splitlines():
        if line.strip():
            r = json.loads(line)
            recs[r["id"]] = r
            rec_file_of[r["id"]] = p

prov_paths = sorted((root / "data/provenance/records").glob("*.jsonl"))
provs = {}
prov_file_of = {}
for p in prov_paths:
    for line in p.read_text("utf-8").splitlines():
        if line.strip():
            pr = json.loads(line)
            provs[pr["id"]] = pr
            prov_file_of[pr["id"]] = p

by_rec_file = {}
by_prov_file = {}
for row in change_rows:
    cid = row["id"]
    stored = recs[cid]
    pr = provs[cid]
    assert pr["sha256"] == row["base_sha256"], (cid, pr["sha256"], row["base_sha256"])
    next_rec = row["record"]
    next_line = json.dumps(next_rec, ensure_ascii=False, separators=(",", ":"))
    assert sha(next_line) == row["sha256"]
    assert row["sha256"] != pr["sha256"], f"{cid} unchanged"
    recs[cid] = next_rec
    pr["sha256"] = row["sha256"]
    pr["changed_by"].append({"step": "records:change", "inputs": batch_dir, "date": "2026-12-03", "review": review_path})
    by_rec_file[rec_file_of[cid]] = True
    by_prov_file[prov_file_of[cid]] = True

for rf in by_rec_file:
    subset = sorted((r for rid, r in recs.items() if rec_file_of[rid] == rf), key=lambda r: r["id"])
    rf.write_text("".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\\n" for r in subset), "utf-8")
for pf in by_prov_file:
    subset = sorted((pr for rid, pr in provs.items() if prov_file_of[rid] == pf), key=lambda pr: pr["id"])
    pf.write_text("".join(json.dumps(pr, ensure_ascii=False, separators=(",", ":")) + "\\n" for pr in subset), "utf-8")
print("Wrote 0 quads: 0 records to check, 0 link targets.")
print(f"Recorded changes to {len(change_rows)} records from {changes_file}.")
"""
    script_path.write_text(code.strip() + "\n", encoding="utf-8")
    return [sys.executable, str(script_path)]


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _model_record(
    rid: str,
    name: str,
    source_id: str,
    *,
    aliases: list[str] | None = None,
    checkpoints: list[dict] | None = None,
    status: str = "source_checked",
    extra_links: list[dict] | None = None,
    extra_sources: list[str] | None = None,
) -> dict:
    attrs: dict = {"depth_tier": 1, "entity_level": "family"}
    if aliases is not None:
        attrs["aliases"] = aliases
    if checkpoints is not None:
        attrs["checkpoints"] = checkpoints
    return {
        "id": rid,
        "kind": "model",
        "name": name,
        "description": f"{name} is a synthetic sequence model.",
        "status": status,
        "facets": {"areas": ["dna-genomes"], "contexts": ["research"]},
        "source_ids": [source_id, *(extra_sources or [])],
        "links": list(extra_links or []),
        "attributes": attrs,
    }


def _config_record(
    cid: str,
    name: str,
    source_id: str,
    *,
    reported_name: str | None = None,
    description: str | None = None,
    provenance_note: str | None = None,
) -> dict:
    attrs: dict = {"source_locator": f"Table 1, row '{reported_name or name}'"}
    if reported_name is not None:
        attrs["reported_name"] = reported_name
    if provenance_note is not None:
        attrs["provenance_note"] = provenance_note
    return {
        "id": cid,
        "kind": "configuration",
        "name": name,
        "description": description or f"{name} configuration evaluated in synthetic table.",
        "status": "needs_review",
        "facets": {"areas": ["dna-genomes"], "contexts": ["research"]},
        "source_ids": [source_id],
        "links": [],
        "attributes": attrs,
    }


class GroundingUnitTests(unittest.TestCase):
    def test_shared_rules_parity_with_verify(self) -> None:
        self.assertIs(verify._reported_name_matches_parent, grounding_rules._reported_name_matches_parent)
        self.assertIs(verify.VERSION_VARIANT_TAIL_TOKENS, grounding_rules.VERSION_VARIANT_TAIL_TOKENS)
        self.assertIs(verify._norm_model_raw_tokens, grounding_rules._norm_model_raw_tokens)
        self.assertIs(verify._is_version_or_variant_tail_token, grounding_rules._is_version_or_variant_tail_token)

    def test_rule1_alias_visibility_and_version_variant_conflicts(self) -> None:
        recs_list = [
            {
                "id": "src-seed",
                "kind": "source",
                "name": "Seed source",
                "description": "Seed source.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"url": "https://example.org/seed", "retrieved_at": "2026-12-01", "version": "1"},
            },
            _model_record("model-dnabert", "DNABERT", "src-seed", aliases=["DNA-BERT"]),
            _model_record("model-esm-1b", "ESM-1b", "src-seed"),
            _model_record("model-genie-3", "Genie 3", "src-seed"),
            {
                "id": "method-genie3",
                "kind": "method",
                "name": "GENIE3",
                "description": "Gene regulatory network inference by tree ensemble regression.",
                "status": "source_checked",
                "facets": {},
                "source_ids": ["src-seed"],
                "links": [],
                "attributes": {},
            },
            _model_record(
                "model-dnabert-unchecked-alias",
                "Unchecked Alias Name",
                "src-seed",
                status="discovered",
                extra_links=[{"relation": "alias_of", "target_id": "model-dnabert"}],
            ),
            _model_record(
                "model-dnabert-checked-alias",
                "Checked Alias Name",
                "src-seed",
                status="source_checked",
                extra_links=[{"relation": "alias_of", "target_id": "model-dnabert"}],
            ),
        ]
        recs = {r["id"]: r for r in recs_list}
        store = ground.build_store_index(recs)

        d1 = ground.decide_configuration(_config_record("cfg-exact", "DNA-BERT", "src-seed"), store)
        self.assertEqual(d1["decision"], "grounded")
        self.assertEqual(d1["rule"], "rule_1_exact_name_or_alias")
        self.assertEqual(d1["parent_id"], "model-dnabert")

        d_checked_alias = ground.decide_configuration(
            _config_record("cfg-checked-alias", "Checked Alias Name", "src-seed"), store
        )
        self.assertEqual(d_checked_alias["decision"], "grounded")
        self.assertEqual(d_checked_alias["parent_id"], "model-dnabert")

        d_unchecked_alias = ground.decide_configuration(
            _config_record("cfg-unchecked-alias", "Unchecked Alias Name", "src-seed"), store
        )
        self.assertNotEqual(d_unchecked_alias["parent_id"], "model-dnabert")

        # Version/variant conflict remains undecided listing candidate.
        d_ver = ground.decide_configuration(_config_record("cfg-dnabert2", "DNABERT-2", "src-seed"), store)
        self.assertEqual(d_ver["decision"], "undecided")
        self.assertEqual([c["id"] for c in d_ver["candidates"]], ["model-dnabert"])

        d_esm1v = ground.decide_configuration(_config_record("cfg-esm1v", "ESM-1v", "src-seed"), store)
        self.assertEqual(d_esm1v["decision"], "undecided")
        self.assertEqual([c["id"] for c in d_esm1v["candidates"]], ["model-esm-1b"])

        # Cross-kind numeric fusion: GENIE3 matches method GENIE3, never Genie 3 model.
        d_genie3 = ground.decide_configuration(_config_record("cfg-genie3", "GENIE3", "src-seed"), store)
        self.assertEqual(d_genie3["decision"], "baseline_or_method")
        self.assertIsNone(d_genie3["parent_id"])

    def test_rule2_checkpoint_extension_and_shared_base_ambiguity(self) -> None:
        recs_list = [
            {
                "id": "src-seed",
                "kind": "source",
                "name": "Seed source",
                "description": "Seed source.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"url": "https://example.org/seed", "retrieved_at": "2026-12-01", "version": "1"},
            },
            _model_record(
                "model-carp",
                "CARP",
                "src-seed",
                checkpoints=[{"checkpoint": "carp_640M", "parameters": 643000000}],
            ),
            # Two models share the same base name, only one has checkpoints recorded.
            _model_record(
                "model-shared-v1",
                "DualGen",
                "src-seed",
                checkpoints=[],
            ),
            _model_record(
                "model-shared-v2",
                "DualGen",
                "src-seed",
                checkpoints=[{"checkpoint": "DualGen-3B", "parameters": 3000000000}],
            ),
        ]
        store = ground.build_store_index({r["id"]: r for r in recs_list})

        d_carp = ground.decide_configuration(_config_record("cfg-carp640", "CARP (640M)", "src-seed"), store)
        self.assertEqual(d_carp["decision"], "grounded")
        self.assertEqual(d_carp["rule"], "rule_2_name_plus_size_or_checkpoint")
        self.assertEqual(d_carp["parent_id"], "model-carp")
        self.assertEqual(d_carp["checkpoint"], "carp_640M")

        # Unknown tail tokens not present in recorded checkpoints must not ground via Rule 2.
        d_carp_extra = ground.decide_configuration(
            _config_record("cfg-carp-extra", "CARP-640M likelihood", "src-seed"), store
        )
        self.assertEqual(d_carp_extra["decision"], "undecided")

        # Shared base name must stay undecided rather than picking whichever record lists checkpoints.
        d_dual = ground.decide_configuration(_config_record("cfg-dual-3b", "DualGen-3B", "src-seed"), store)
        self.assertEqual(d_dual["decision"], "undecided")
        self.assertEqual(sorted(c["id"] for c in d_dual["candidates"]), ["model-shared-v1", "model-shared-v2"])

    def test_rule3_source_evidence_disambiguates_and_ignores_promoted_text(self) -> None:
        xml_doc = """<?xml version="1.0" encoding="UTF-8"?>
<article>
  <front><article-meta>
    <article-id pub-id-type="doi">10.9999/paper.rule3</article-id>
    <title-group><article-title>Comparison of sequence models</article-title></title-group>
  </article-meta></front>
  <body>
    <sec><title>Results</title>
      <p>We evaluated SharedBERT (https://github.com/org-b/sharedbert-b) alongside UnlinkedAliasModel.</p>
      <table-wrap id="tab1"><label>Table 1</label>
        <table><thead><tr><th>Model</th><th>AUROC</th></tr></thead>
        <tbody>
          <tr><td>SharedBERT<xref ref-type="bibr" rid="r2">2</xref></td><td>0.880</td></tr>
          <tr><td>DifferentAliasModel<xref ref-type="bibr" rid="r3">3</xref></td><td>0.810</td></tr>
        </tbody></table>
      </table-wrap>
    </sec>
  </body>
  <back><ref-list>
    <ref id="r2">Team B (2024) SharedBERT B. <pub-id pub-id-type="doi">10.1000/model.b</pub-id></ref>
    <ref id="r3">Team C (2024) TargetThree. <pub-id pub-id-type="doi">10.1000/model.c</pub-id></ref>
  </ref-list></back>
</article>
""".encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_store_dirs(root)
            art_sha = hashlib.sha256(xml_doc).hexdigest()
            cache_file = root / f"data/archive/cache/{art_sha[:2]}/{art_sha}.gz"
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_bytes(gzip.compress(xml_doc))

            src_a = {
                "id": "src-model-a",
                "kind": "source",
                "name": "Model A source",
                "description": "Source for Model A.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"url": "https://github.com/org-a/sharedbert-a", "doi": "10.1000/model.a", "retrieved_at": "2026-12-01", "version": "1"},
            }
            src_b = {
                "id": "src-model-b",
                "kind": "source",
                "name": "Model B source",
                "description": "Source for Model B.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"url": "https://github.com/org-b/sharedbert-b", "doi": "10.1000/model.b", "retrieved_at": "2026-12-01", "version": "1"},
            }
            src_c = {
                "id": "src-model-c",
                "kind": "source",
                "name": "Model C source",
                "description": "Source for Model C.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"url": "https://github.com/org-c/model-c", "doi": "10.1000/model.c", "retrieved_at": "2026-12-01", "version": "1"},
            }
            src_paper = {
                "id": "src-paper-r3",
                "kind": "source",
                "name": "Comparison paper",
                "description": "Comparison paper XML.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {
                    "url": "https://example.org/paper",
                    "artifact_sha256": art_sha,
                    "media_type": "application/xml",
                    "doi": "10.9999/paper.rule3",
                    "retrieved_at": "2026-12-01",
                    "version": "1",
                },
            }
            model_a = _model_record("model-shared-a", "SharedBERT", "src-model-a", checkpoints=[{"checkpoint": "shared-a", "code_url": "https://github.com/org-a/sharedbert-a"}])
            model_b = _model_record("model-shared-b", "SharedBERT", "src-model-b", checkpoints=[{"checkpoint": "shared-b", "code_url": "https://github.com/org-b/sharedbert-b"}])
            model_c = _model_record("model-target-c", "TargetThree", "src-model-c")

            store = ground.build_store_index({r["id"]: r for r in (src_a, src_b, src_c, src_paper, model_a, model_b, model_c)})
            source_docs = {"src-paper-r3": ground._load_source_doc_info(src_paper, "src-paper-r3", root)}
            import xml.etree.ElementTree as ET
            raw_xmls = {"src-paper-r3": ET.fromstring(xml_doc.decode("utf-8"))}

            # Rule 3 disambiguates SharedBERT via XML table row citation DOI & repo.
            cfg_b = _config_record("cfg-shared-b", "SharedBERT", "src-paper-r3")
            dec_b = ground.decide_configuration(
                cfg_b,
                store,
                row_locations=[("src-paper-r3", 0, "Table 1, row 'SharedBERT'")],
                source_docs=source_docs,
                raw_xml_roots=raw_xmls,
            )
            self.assertEqual(dec_b["decision"], "grounded")
            self.assertEqual(dec_b["rule"], "rule_3_source_identifier")
            self.assertEqual(dec_b["parent_id"], "model-shared-b")

            # Rule 3 never trusts identifiers written only in the promoted configuration's own text.
            cfg_spoof = _config_record(
                "cfg-spoof",
                "SharedBERT",
                "src-paper-r3",
                description="Evaluated SharedBERT from https://github.com/org-a/sharedbert-a and 10.1000/model.a.",
                provenance_note="10.1000/model.a",
            )
            dec_spoof = ground.decide_configuration(
                cfg_spoof,
                store,
                row_locations=[],  # no source table/row citation
                source_docs=source_docs,
                raw_xml_roots=raw_xmls,
            )
            self.assertEqual(dec_spoof["decision"], "undecided")
            self.assertEqual(sorted(c["id"] for c in dec_spoof["candidates"]), ["model-shared-a", "model-shared-b"])

            # When source DOI points to a model whose name does not match reported_name per verify rules, stay undecided.
            cfg_mismatch = _config_record("cfg-mismatch", "DifferentAliasModel", "src-paper-r3")
            dec_mismatch = ground.decide_configuration(
                cfg_mismatch,
                store,
                row_locations=[("src-paper-r3", 0, "Table 1, row 'DifferentAliasModel'")],
                source_docs=source_docs,
                raw_xml_roots=raw_xmls,
            )
            self.assertEqual(dec_mismatch["decision"], "undecided")
            self.assertEqual(dec_mismatch["candidates"][0]["id"], "model-target-c")

    def test_rule4_tiebreak_stays_undecided_and_new_model_and_baselines(self) -> None:
        xml_doc = """<?xml version="1.0" encoding="UTF-8"?>
<article>
  <front><article-meta>
    <article-id pub-id-type="doi">10.9999/paper.novel</article-id>
    <title-group><article-title>NovelRibo: a transformer for RNA methylation</article-title></title-group>
  </article-meta></front>
  <body>
    <sec><title>Methods</title>
      <p>Here we propose NovelRibo, a foundation model for RNA site prediction. Code is available at https://github.com/testorg/novelribo.</p>
    </sec>
  </body>
</article>
""".encode("utf-8")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _seed_store_dirs(root)
            art_sha = hashlib.sha256(xml_doc).hexdigest()
            cache_file = root / f"data/archive/cache/{art_sha[:2]}/{art_sha}.gz"
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_bytes(gzip.compress(xml_doc))

            src_seed = {
                "id": "src-seed",
                "kind": "source",
                "name": "Seed source",
                "description": "Seed source.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"url": "https://example.org/seed", "retrieved_at": "2026-12-01", "version": "1"},
            }
            src_novel = {
                "id": "src-novel",
                "kind": "source",
                "name": "NovelRibo paper",
                "description": "NovelRibo XML.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"url": "https://example.org/novel", "artifact_sha256": art_sha, "media_type": "application/xml", "doi": "10.9999/paper.novel", "retrieved_at": "2026-12-01", "version": "1"},
            }
            m1 = _model_record("model-dup-1", "DupModel", "src-seed")
            m2 = _model_record("model-dup-2", "DupModel", "src-seed")
            store = ground.build_store_index({r["id"]: r for r in (src_seed, src_novel, m1, m2)})
            source_docs = {"src-novel": ground._load_source_doc_info(src_novel, "src-novel", root)}
            import xml.etree.ElementTree as ET
            raw_xmls = {"src-novel": ET.fromstring(xml_doc.decode("utf-8"))}

            # Consult model reader among >=2 candidates; stays undecided with recommendation.
            dec_dup = ground.decide_configuration(
                _config_record("cfg-dup", "DupModel", "src-novel"),
                store,
                allow_model_tiebreak=True,
                model_fn=lambda **kw: {"recommended_candidate_id": "model-dup-2", "rationale": "closer match", "model": "test-double", "request_id": "req_1"},
            )
            self.assertEqual(dec_dup["decision"], "undecided")
            self.assertEqual(dec_dup["recommendation"]["candidate_id"], "model-dup-2")
            self.assertIsNone(dec_dup["parent_id"])

            # Novel model proposal stays ungrounded with structured proposal metadata.
            dec_new = ground.decide_configuration(
                _config_record("cfg-novel", "NovelRibo", "src-novel"),
                store,
                source_docs=source_docs,
                raw_xml_roots=raw_xmls,
            )
            self.assertEqual(dec_new["decision"], "new_model")
            self.assertIsNone(dec_new["parent_id"])
            self.assertEqual(dec_new["proposal"]["name"], "NovelRibo")
            self.assertIn("testorg/novelribo", dec_new["proposal"]["identifiers"]["github_repos"])
            self.assertEqual(dec_new["proposal"]["citation"]["doi"], "10.9999/paper.novel")

            # Ablations and classical baselines map to baseline_or_method.
            for label in ("NovelRibo-exclude-LM", "GloVe + MLP", "Word2Vec + Transformer + MLP", "Logistic regression"):
                dec_bm = ground.decide_configuration(_config_record("cfg-bm", label, "src-novel"), store)
                self.assertEqual(dec_bm["decision"], "baseline_or_method", msg=label)

    def test_end_to_end_apply_verifier_pr_gate_idempotence_and_ambiguity(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scratch = root / "scratch"
            _seed_store_dirs(scratch)

            seed_src = {
                "id": "seed-source",
                "kind": "source",
                "name": "Seed models source",
                "description": "Seed models source.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"url": "https://example.org/models", "retrieved_at": "2026-12-01", "version": "1"},
            }
            parent_synth = _model_record(
                "parent-synthdna",
                "SynthDNA",
                "seed-source",
                checkpoints=[{"checkpoint": "SynthDNA-Base"}, {"checkpoint": "SynthDNA-Large"}],
            )
            parent_lk = _model_record(
                "parent-linearkmer",
                "LinearKmer",
                "seed-source",
                aliases=["LinearKmer-Ref"],
            )
            _write_store_records_with_prov(scratch, [seed_src, parent_synth, parent_lk], added_in="seed")

            ing_dir = root / "ing"
            prom_dir = root / "prom"
            subprocess.run(
                [sys.executable, str(KB_DIR / "ingest.py"), str(FIXTURE_DIR), "--root", str(scratch), "--out", str(ing_dir), "--date", "2026-12-03"],
                check=True,
                stdout=subprocess.DEVNULL,
            )
            subprocess.run(
                [sys.executable, str(KB_DIR / "promote.py"), str(ing_dir), "--root", str(scratch), "--out", str(prom_dir), "--no-label", "--no-audit"],
                check=True,
                stdout=subprocess.DEVNULL,
            )

            # Add promoted batch (ungrounded configurations, needs_review results) and check all sources at HEAD^0.
            batch_recs = [json.loads(l) for l in (prom_dir / "batch.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            src_path = scratch / "data/entities/sources.jsonl"
            all_srcs = [json.loads(l) for l in src_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            for srec in all_srcs:
                srec["status"] = "source_checked"
            src_path.write_text("".join(json.dumps(s, ensure_ascii=False, separators=(",", ":")) + "\n" for s in sorted(all_srcs, key=lambda r: r["id"])), encoding="utf-8")
            # Refresh provenance hashes for any source updated to source_checked.
            for pf in sorted((scratch / "data/provenance/records").glob("*.jsonl")):
                prows = [json.loads(l) for l in pf.read_text(encoding="utf-8").splitlines() if l.strip()]
                for srec in all_srcs:
                    if _shard_of(srec["id"]) == pf.stem:
                        sline = json.dumps(srec, ensure_ascii=False, separators=(",", ":"))
                        existing_p = next((p for p in prows if p["id"] == srec["id"]), None)
                        if existing_p is not None:
                            existing_p["sha256"] = _sha256_text(sline)
                        else:
                            prows.append({"id": srec["id"], "sha256": _sha256_text(sline), "added_in": "ci-fixture-source", "added_by": "records:add", "changed_by": []})
                prows.sort(key=lambda r: r["id"])
                pf.write_text("".join(json.dumps(p, ensure_ascii=False, separators=(",", ":")) + "\n" for p in prows), encoding="utf-8")
            _write_store_records_with_prov(scratch, batch_recs, added_in="ci-fixture-promote")
            for obj_file in (scratch / "data/archive/objects").glob("*.jsonl"):
                rows = [json.loads(l) for l in obj_file.read_text(encoding="utf-8").splitlines() if l.strip()]
                for r in rows:
                    r["origin"] = "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC9999999/fullTextXML"
                obj_file.write_text("".join(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n" for r in rows), encoding="utf-8")

            # Clean build artifact before git commit; never commit data/archive/cache/.
            shutil.rmtree(scratch / "kb/build", ignore_errors=True)
            _git(scratch, "init", "-q")
            _git(scratch, "config", "user.email", "test@rewire.it")
            _git(scratch, "config", "user.name", "Test User")
            _git(
                scratch,
                "add",
                "data/entities",
                "data/evidence",
                "data/provenance",
                "data/vocab",
                "data/ontology",
                "data/archive/objects",
                "data/omics",
            )
            _git(scratch, "commit", "-q", "-m", "base promoted unparented fixture")

            dec_dir = scratch / ground.DECISION_STORE_REL
            # Run 1 (no apply): idempotence & rule checks.
            g1 = ground.ground_batch(ing_dir, prom_dir, root=scratch, decision_dir=dec_dir, out_dir=root / "g1", date_str="2026-12-03")
            self.assertEqual(g1["counts"]["grounded"], 3, msg=g1)
            by_rep = {d["reported_name"]: d for d in g1["decisions"]}
            self.assertEqual(by_rep["SynthDNA-Base"]["parent_id"], "parent-synthdna")
            self.assertEqual(by_rep["SynthDNA-Base"]["rule"], "rule_2_name_plus_size_or_checkpoint")
            self.assertEqual(by_rep["SynthDNA-Large"]["parent_id"], "parent-synthdna")
            self.assertEqual(by_rep["LinearKmer-Ref"]["parent_id"], "parent-linearkmer")
            self.assertEqual(by_rep["LinearKmer-Ref"]["rule"], "rule_1_exact_name_or_alias")

            files_before = {p: p.read_bytes() for p in sorted(dec_dir.rglob("*.json"))}
            # Run 2 with a different date must produce identical IDs and change zero bytes.
            g2 = ground.ground_batch(ing_dir, prom_dir, root=scratch, decision_dir=dec_dir, out_dir=root / "g2", date_str="2026-12-04")
            self.assertEqual([d["decision_id"] for d in g1["decisions"]], [d["decision_id"] for d in g2["decisions"]])
            files_after = {p: p.read_bytes() for p in sorted(dec_dir.rglob("*.json"))}
            self.assertEqual(files_before, files_after)

            fake_records_cmd = _write_fake_records_cli(root / "fake_records.py")
            # Redirecting child stdout keeps `kb/ground.py --json` output clean during --apply.
            stdout_buf = io.StringIO()
            stderr_buf = io.StringIO()
            with redirect_stdout(stdout_buf), redirect_stderr(stderr_buf):
                cli_rc = ground.main(
                    [
                        str(ing_dir),
                        str(prom_dir),
                        "--root",
                        str(scratch),
                        "--decision-dir",
                        str(dec_dir),
                        "--out",
                        str(root / "g_apply"),
                        "--date",
                        "2026-12-03",
                        "--json",
                    ]
                )
            self.assertEqual(cli_rc, 0)
            cli_payload = json.loads(stdout_buf.getvalue())
            self.assertEqual(cli_payload["counts"]["grounded"], 3)

            # Apply parent links via records -- change stand-in while ensuring child stdout goes to stderr.
            def _apply_via_json_stdout_check() -> dict:
                out_buf = io.StringIO()
                err_buf = io.StringIO()
                orig_apply = ground.apply_grounding_decisions

                def _wrapped_apply(*args, **kwargs):
                    kwargs["records_cmd"] = fake_records_cmd
                    return orig_apply(*args, **kwargs)

                ground.apply_grounding_decisions = _wrapped_apply
                try:
                    with redirect_stdout(out_buf), redirect_stderr(err_buf):
                        rc = ground.main(
                            [
                                str(ing_dir),
                                str(prom_dir),
                                "--root",
                                str(scratch),
                                "--decision-dir",
                                str(dec_dir),
                                "--out",
                                str(root / "g_apply"),
                                "--apply",
                                "--batch-name",
                                "ci-fixture-ground",
                                "--date",
                                "2026-12-03",
                                "--json",
                            ]
                        )
                    self.assertEqual(rc, 0)
                finally:
                    ground.apply_grounding_decisions = orig_apply
                self.assertIn("Recorded changes to 1 records", err_buf.getvalue())
                return json.loads(out_buf.getvalue())

            g_applied = _apply_via_json_stdout_check()
            self.assertEqual(len(g_applied["applied_ids"]), 3)

            # Applying a second time is idempotent and changes nothing.
            prov_before = {p: p.read_bytes() for p in sorted((scratch / "data/provenance/records").glob("*.jsonl"))}
            g_reapply = ground.ground_batch(
                ing_dir,
                prom_dir,
                root=scratch,
                decision_dir=dec_dir,
                out_dir=root / "g_reapply",
                apply=True,
                batch_name="ci-fixture-ground",
                date_str="2026-12-03",
                records_cmd=fake_records_cmd,
            )
            self.assertEqual(g_reapply["applied_ids"], [])
            prov_after = {p: p.read_bytes() for p in sorted((scratch / "data/provenance/records").glob("*.jsonl"))}
            self.assertEqual(prov_before, prov_after)

            # Verify and apply cleared verdicts with live model test double.
            def live_double(**kwargs):
                claims_txt = kwargs["user_payload"].split("<promoted_claims_data>\n", 1)[1].split("\n</promoted_claims_data>", 1)[0]
                claims = json.loads(claims_txt)
                outcomes = [{"result_id": c["result_id"], "verdict": "confirmed", "reason": "", "mismatched_fields": []} for c in claims]
                return {
                    "outcomes": outcomes,
                    "model": kwargs["model_id"],
                    "request_id": "req_ground_test",
                    "raw_response": {"id": "msg_ground_1", "model": kwargs["model_id"], "content": [{"type": "text", "text": json.dumps({"outcomes": outcomes})}]},
                }

            v_summary = verify.verify_batch(
                ing_dir,
                prom_dir,
                root=scratch,
                out_dir=root / "ver_out",
                model_id="claude-haiku-4-5-20251001",
                allow_live_model=True,
                model_fn=live_double,
                date_str="2026-12-03",
            )
            self.assertEqual(v_summary["counts"]["cleared"], 2, msg=v_summary)

            # Apply cleared status on result records via fake_records_cmd and run PR gate checks.
            verify.apply_cleared_verdicts(
                v_summary,
                "ci-fixture-verify",
                root=scratch,
                records_cmd=fake_records_cmd,
            )
            _git(
                scratch,
                "add",
                "data/entities",
                "data/evidence",
                "data/provenance",
                "data/archive/objects",
                "data/omics",
            )
            _git(scratch, "commit", "-q", "-m", "grounded and cleared fixture batch")

            report = cpr.check_pr_public_changes(scratch, "HEAD^0", "HEAD", require_archive=False)
            self.assertEqual(report.failed_promoted, [], msg=report.failure_reasons)
            head_snap = cpr.load_store_snapshot(scratch)
            head_pub = public_ids(head_snap.rows, head_snap.sources, head_snap.links)
            self.assertTrue({r["id"] for r in batch_recs} <= head_pub)

            # Negative ambiguity test: second model with same name leaves configs undecided and tables unsure.
            scratch_amb = root / "scratch_amb"
            _seed_store_dirs(scratch_amb)
            shutil.copytree(scratch / "data/archive/cache", scratch_amb / "data/archive/cache", dirs_exist_ok=True)
            shutil.copytree(scratch / "data/archive/objects", scratch_amb / "data/archive/objects", dirs_exist_ok=True)
            parent_synth_dup = _model_record(
                "parent-synthdna-dup",
                "SynthDNA",
                "seed-source",
                checkpoints=[{"checkpoint": "SynthDNA-Base"}, {"checkpoint": "SynthDNA-Large"}],
            )
            batch_ungrounded = [json.loads(l) for l in (prom_dir / "batch.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            for rec in batch_ungrounded:
                if rec.get("kind") == "configuration":
                    rec["links"] = []
            prom_amb = root / "prom_amb"
            prom_amb.mkdir(parents=True, exist_ok=True)
            (prom_amb / "batch.jsonl").write_text(
                "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in batch_ungrounded),
                encoding="utf-8",
            )
            _write_store_records_with_prov(scratch_amb, [*all_srcs, parent_synth, parent_synth_dup, parent_lk, *batch_ungrounded])

            g_amb = ground.ground_batch(
                ing_dir,
                prom_amb,
                root=scratch_amb,
                decision_dir=root / "dec_amb",
                out_dir=root / "g_amb",
                apply=True,
                batch_name="ci-ambig-ground",
                date_str="2026-12-03",
                records_cmd=fake_records_cmd,
            )
            amb_by_rep = {d["reported_name"]: d for d in g_amb["decisions"]}
            self.assertEqual(amb_by_rep["SynthDNA-Base"]["decision"], "undecided")
            self.assertEqual(sorted(c["id"] for c in amb_by_rep["SynthDNA-Base"]["candidates"]), ["parent-synthdna", "parent-synthdna-dup"])
            self.assertEqual(amb_by_rep["SynthDNA-Large"]["decision"], "undecided")
            self.assertEqual(amb_by_rep["LinearKmer-Ref"]["decision"], "grounded")

            v_amb = verify.verify_batch(
                ing_dir,
                prom_amb,
                root=scratch_amb,
                verdict_dir=root / "ver_amb",
                out_dir=root / "ver_amb_out",
                allow_live_model=True,
                model_fn=live_double,
                date_str="2026-12-03",
            )
            self.assertEqual(v_amb["counts"]["cleared"], 0)
            self.assertEqual(v_amb["counts"]["unsure"], 3)
            for idx in (0, 1):
                tbl = next(t for t in v_amb["tables"] if t["table_index"] == idx)
                self.assertEqual(tbl["verdict"], "unsure")
                self.assertTrue(
                    any("configuration is not grounded" in r for o in tbl["outcomes"] for r in (o.get("reasons") or [])),
                    msg=tbl,
                )


if __name__ == "__main__":
    unittest.main()

"""Unit tests for kb/promote.py (shape, system resolution, label cache, validation, determinism)."""
from __future__ import annotations

import collections
import gzip
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

import kb.extract as kb_extract
import kb.ingest as kb_ingest
import kb.promote as kb_promote
from kb.tools.ingest_twice import _init_temp_git_store

REPO_ROOT = Path(__file__).resolve().parents[2]
PAPER_FIXTURE = REPO_ROOT / "kb" / "tests" / "fixtures" / "ingest_paper"


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows),
        encoding="utf-8",
    )


def _git_commit_all(root: Path, message: str) -> str:
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()


class PromoteUnitTests(unittest.TestCase):
    def test_fixture_shapes_exclusions_and_twice_is_once(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-fixture-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            ing_dir = t / "ing"
            kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=ing_dir, root=root, date_str="2026-12-02")

            p1 = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom1",
                root=root,
                store_commit="commit-1",
                use_label_stage=False,
                run_audit=True,
            )
            p2 = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom2",
                root=root,
                store_commit="commit-1",
                use_label_stage=False,
                run_audit=True,
            )
            self.assertEqual((t / "prom1" / "batch.jsonl").read_bytes(), (t / "prom2" / "batch.jsonl").read_bytes())
            self.assertEqual((t / "prom1" / "promote.json").read_bytes(), (t / "prom2" / "promote.json").read_bytes())
            self.assertEqual(p1["batch_sha256"], p2["batch_sha256"])
            self.assertEqual(p1["output_sha256"], p2["output_sha256"])
            self.assertEqual([tb["shape"] for tb in p1["tables"]], ["systems_in_rows", "systems_in_columns", "refused"])
            self.assertEqual(p1["totals"]["kept_cells"], 14)
            self.assertEqual(p1["totals"]["excluded_cells"], 13)
            self.assertEqual(p1["totals"]["needs_parent"], 3)
            self.assertEqual(p1["totals"]["protocols_created"], 2)
            self.assertEqual(p1["totals"]["protocols_reused"], 0)
            self.assertEqual(p1["totals"]["records"], 26)
            self.assertEqual(p1["checks"]["audit"]["new_findings"].get("placeholder-or-contradictory-value", []), [])
            self.assertEqual(p1["checks"]["audit"]["new_findings"].get("setting-class-mismatch", []), [])

            recs = [json.loads(line) for line in (t / "prom1" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            self.assertEqual(len(recs), 26)
            for rec in recs:
                self.assertEqual(rec["status"], "needs_review")
                self.assertEqual(rec["attributes"].get("promoted_by"), "kb/promote.py")
                if rec["kind"] == "configuration":
                    self.assertEqual(rec["links"], [])
                if rec["kind"] == "protocol":
                    self.assertIn("task_link_exemption", rec["attributes"])
                    self.assertFalse(rec["attributes"]["pipeline_table"]["matched_to_shared_task"])
                if rec["kind"] == "result":
                    self.assertTrue(rec["attributes"].get("candidate_id"))
                    span = rec["attributes"].get("span")
                    self.assertIsInstance(span, dict)
                    self.assertTrue(span.get("layer_sha256"))
                    self.assertTrue(span.get("exact"))

            # Output hash excludes store_commit and python version (placed under unhashed environment).
            self.assertEqual(p1["environment"]["store_commit"], "commit-1")
            p_other_commit = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom_commit2",
                root=root,
                store_commit="commit-2",
                use_label_stage=False,
                run_audit=True,
            )
            self.assertEqual(p1["output_sha256"], p_other_commit["output_sha256"])

            # Simulate prom1 added into the store SQLite copy, then promote again:
            # batch.jsonl is byte-identical and needs_parent still reports 3 unparented records.
            updated_db = t / "updated.sqlite"
            orig_cwd = Path.cwd()
            try:
                os.chdir(root)
                conn = sqlite3.connect(updated_db)
                kb_promote.kb_migrate.load(conn)
                kb_promote.kb_migrate.derive(conn)
                conn.commit()
                kb_promote.insert_records_into_db(conn, root, recs)
                conn.close()
            finally:
                os.chdir(orig_cwd)

            p_after = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom_after",
                root=root,
                db_path=updated_db,
                store_commit="commit-2",
                use_label_stage=False,
                run_audit=True,
            )
            self.assertEqual((t / "prom1" / "batch.jsonl").read_bytes(), (t / "prom_after" / "batch.jsonl").read_bytes())
            self.assertEqual(p_after["totals"]["configurations_new"], 0)
            self.assertEqual(p_after["totals"]["needs_parent"], 3)

    def test_no_cross_paper_model_matching_and_suggestions_unapplied(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-sys-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)

            other_source = "source-aaaaaaaaaaaaaaaaaaaa"
            _write_jsonl(
                root / "data" / "entities" / "sources.jsonl",
                [
                    {
                        "id": other_source,
                        "kind": "source",
                        "name": "Prior paper",
                        "description": "Prior synthetic study.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [],
                        "links": [],
                        "attributes": {"url": "https://example.org/prior", "retrieved_at": "2026-12-01"},
                    }
                ],
            )
            _write_jsonl(
                root / "data" / "entities" / "models.jsonl",
                [
                    {
                        "id": "model-exact-synthbase",
                        "kind": "model",
                        "name": "SynthDNA Base",
                        "description": "Canonical synthetic model for exact and normalised matching.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [other_source],
                        "links": [],
                        "attributes": {"depth_tier": 1, "entity_level": "model", "access": "open_weights"},
                    },
                    {
                        "id": "model-loose-prefix",
                        "kind": "model",
                        "name": "LinearKmer",
                        "description": "Shorter model name that must not loosely match LinearKmer-Ref.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [other_source],
                        "links": [],
                        "attributes": {"depth_tier": 1, "entity_level": "model", "access": "open_weights"},
                    },
                ],
            )
            # Another paper's configuration named SynthDNA-Large must NOT be reused for our paper.
            _write_jsonl(
                root / "data" / "entities" / "configurations.jsonl",
                [
                    {
                        "id": "configuration-otherpaper0000000001",
                        "kind": "configuration",
                        "name": "SynthDNA-Large",
                        "description": "Configuration belonging to a different paper.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [other_source],
                        "links": [],
                        "attributes": {"reported_name": "SynthDNA-Large", "configuration_type": "reported_configuration"},
                    }
                ],
            )
            commit = _git_commit_all(root, "seed models and foreign config")

            ing_dir = t / "ing"
            kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=ing_dir, root=root, date_str="2026-12-02")
            receipt = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom",
                root=root,
                store_commit=commit,
                use_label_stage=False,
                run_audit=True,
            )
            recs = [json.loads(line) for line in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            new_configs = {r["attributes"]["reported_name"]: r for r in recs if r["kind"] == "configuration"}

            # Every system becomes a study-scoped configuration with no parent link;
            # normalised/exact matches are recorded as unapplied suggestions only.
            self.assertIn("SynthDNA-Base", new_configs)
            self.assertIn("SynthDNA-Large", new_configs)
            self.assertIn("LinearKmer-Ref", new_configs)
            for cfg in new_configs.values():
                self.assertEqual(cfg["links"], [])
            evals = [r for r in recs if r["kind"] == "evaluation"]
            sys_targets = {lk["target_id"] for e in evals for lk in e["links"] if lk["relation"] == "system"}
            self.assertNotIn("model-exact-synthbase", sys_targets)
            self.assertNotIn("model-loose-prefix", sys_targets)
            self.assertNotIn("configuration-otherpaper0000000001", sys_targets)
            self.assertEqual(receipt["totals"]["needs_parent"], 3)

            t0_sugg = receipt["tables"][0]["system_suggestions"]
            synth_sugg = [s for s in t0_sugg if s["reported_name"] == "SynthDNA-Base"]
            self.assertTrue(synth_sugg)
            self.assertEqual(synth_sugg[0]["suggested_target_id"], "model-exact-synthbase")
            self.assertFalse(synth_sugg[0]["applied"])

    def test_drops_cell_without_span_and_refuses_ambiguous_shape(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-span-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            ing_dir = t / "ing"
            kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=ing_dir, root=root, date_str="2026-12-02")

            cand_path = ing_dir / "candidates.jsonl"
            rows = [json.loads(line) for line in cand_path.read_text("utf-8").splitlines() if line.strip()]
            # Drop span on the very first Table 1 result candidate.
            dropped_cid = None
            for row in rows:
                if row["anchor"]["index"] == 0 and row["metric"]["decided"] == "auroc" and row["numeric_value"]:
                    row["span"] = None
                    dropped_cid = row["candidate_id"]
                    break
            self.assertIsNotNone(dropped_cid)
            cand_path.write_text("".join(kb_promote.js_dumps(r) + "\n" for r in rows), encoding="utf-8")

            receipt = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom",
                root=root,
                store_commit="commit-1",
                use_label_stage=False,
                run_audit=False,
            )
            self.assertEqual(receipt["totals"]["kept_cells"], 13)
            t0_excl = {e["candidate_id"]: e["reason"] for e in receipt["tables"][0]["excluded_cells"]}
            self.assertEqual(t0_excl.get(dropped_cid), "missing_span")

            # Shape classification refuses a table with neither metric nor system axis.
            ambiguous_rows = [
                {
                    "anchor": {"caption": "Summary table.", "label": "Table 1"},
                    "row_label": "Alpha",
                    "column_header": ["Beta"],
                    "model": {"decided": None},
                    "metric": {"decided": None},
                }
            ]
            res = kb_promote._classify_table_shape(
                ambiguous_rows,
                metric_labels={},
            )
            self.assertEqual(res["shape"], "refused")

            # Also refuses when both rows and columns resolve to metrics cleanly without systems.
            both_metrics_rows = [
                {
                    "anchor": {"caption": "Metric cross-tabulation.", "label": "Table 2"},
                    "row_label": "AUROC",
                    "column_header": ["Spearman"],
                    "model": {"decided": None},
                    "metric": {"decided": None},
                }
            ]
            res_both = kb_promote._classify_table_shape(
                both_metrics_rows,
                metric_labels={"auroc": ["auroc"], "spearman": ["spearman-correlation"]},
            )
            self.assertEqual(res_both["shape"], "refused")

    def test_a_comparison_table_is_not_read_as_conditions_of_the_system_in_its_caption(self) -> None:
        # An empty stub header, baselines as rows, and a caption that names only the paper's method.
        # Reading the rows as conditions would put each baseline's numbers on that method.
        def rows(labels: list[str], caption: str) -> list[dict]:
            return [
                {
                    "anchor": {"caption": caption, "label": "Table 2"},
                    "row_label": label,
                    "column_header": ["AUROC"],
                    "model": {"decided": None},
                    "metric": {"decided": None},
                }
                for label in labels
            ]

        metrics = {"auroc": ["auroc"]}
        systems = ["DeepNovo", "Basset", "DeepSEA"]
        comparison = kb_promote._classify_table_shape(
            rows(["DeepNovo", "Basset", "DeepSEA"], "Comparison of DeepNovo with existing methods."),
            metric_labels=metrics,
            paper_system_labels=systems,
        )
        self.assertEqual(comparison["shape"], "refused")
        self.assertIn("are themselves systems of this paper", comparison["reason"])
        self.assertIsNone(comparison["fixed_system"])

        # One baseline row is enough: its numbers would still land on the wrong system.
        one_baseline = kb_promote._classify_table_shape(
            rows(["Short reads", "Basset"], "Performance of DeepNovo by read length."),
            metric_labels=metrics,
            paper_system_labels=systems,
        )
        self.assertEqual(one_baseline["shape"], "refused")

        # Rows that are not systems are still read as conditions of the one system the caption names.
        conditions = kb_promote._classify_table_shape(
            rows(["Original samples", "Adversarial samples"], "Performance of DeepNovo under perturbation."),
            metric_labels=metrics,
            paper_system_labels=systems,
        )
        self.assertEqual(conditions["shape"], "conditions_in_rows")
        self.assertEqual(conditions["fixed_system"], "DeepNovo")

    def test_axis_rules_multi_stub_intervals_and_already_in_store(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-multi-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            html_file = t / "multi.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Table 1. Main comparison across systems.</caption>
  <thead><tr><th>Model</th><th>AUROC</th></tr></thead>
  <tbody>
    <tr><td>AlphaNet</td><td>0.915 [0.90, 0.93]</td></tr>
    <tr><td>BetaNet</td><td>0.880 (95% CI 0.85-0.91)</td></tr>
    <tr><td>Mean</td><td>0.897</td></tr>
    <tr><td>Average</td><td>0.897</td></tr>
    <tr><td>Test</td><td>0.900</td></tr>
    <tr><td>Validation</td><td>0.890</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. Evaluation condition comparison for AlphaNet across datasets.</caption>
  <thead><tr><th>Condition</th><th>Dataset</th><th>MCC</th><th>AUROC</th></tr></thead>
  <tbody>
    <tr><td>Zero-shot</td><td>DS1</td><td>0.51</td><td>0.82</td></tr>
    <tr><td>Fine-tuned</td><td>DS1</td><td>0.63</td><td>0.88</td></tr>
    <tr><td>Zero-shot</td><td>DS2</td><td>0.49</td><td>0.79</td></tr>
    <tr><td>Fine-tuned</td><td>DS2</td><td>0.67</td><td>0.91</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 3. Model performance on SJC using different loss functions.</caption>
  <thead><tr><th>Loss functions</th><th>MCC</th><th>AUROC</th></tr></thead>
  <tbody>
    <tr><td>Focal Loss</td><td>0.52</td><td>0.91</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 4. Unmarked transposed runs.</caption>
  <thead><tr><th>Metric</th><th>Run A</th><th>Run B</th></tr></thead>
  <tbody>
    <tr><td>AUROC</td><td>0.70</td><td>0.71</td></tr>
  </tbody>
</table>
</body></html>
""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            ing_rec = kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-02")
            receipt = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom",
                root=root,
                use_label_stage=False,
                run_audit=True,
            )
            shapes = [tb["shape"] for tb in receipt["tables"]]
            self.assertEqual(shapes, ["systems_in_rows", "conditions_in_rows", "refused", "refused"])

            # Table 1: unlabelled interval refused, explicit 95% CI preserved, Mean/Average/Test/Validation excluded.
            t0_excl = {e["row_label"]: e["reason"] for e in receipt["tables"][0]["excluded_cells"]}
            self.assertTrue(t0_excl["AlphaNet"].startswith("unclassified_interval:"))
            for bad_row in ("Mean", "Average", "Test", "Validation"):
                self.assertEqual(t0_excl[bad_row], f"non_result_row:{bad_row}")

            recs = [json.loads(line) for line in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            beta_res = [r for r in recs if r["kind"] == "result" and r["attributes"]["printed_value"].startswith("0.880")]
            self.assertEqual(len(beta_res), 1)
            self.assertEqual(beta_res[0]["attributes"]["uncertainty"]["type"], "confidence_interval")
            self.assertEqual(beta_res[0]["attributes"]["uncertainty"]["lower"], "0.85")
            self.assertEqual(beta_res[0]["attributes"]["uncertainty"]["upper"], "0.91")

            # Table 2: multi-stub conditions produce 4 protocols (no duplicate evaluation metric).
            t1 = receipt["tables"][1]
            self.assertEqual(t1["fixed_system"], "AlphaNet")
            self.assertEqual(len(t1["protocols"]), 4)
            self.assertEqual(t1["totals"]["kept"], 8)

            # Table 3 & 4: refused with row_axis_not_identified / column_axis_not_identified + receipt context.
            t2 = receipt["tables"][2]
            self.assertTrue(t2["shape_reason"].startswith("row_axis_not_identified"))
            self.assertEqual(t2["stub_header"], ["Loss functions"])
            self.assertIn("loss functions", t2["caption"])
            t3 = receipt["tables"][3]
            self.assertTrue(t3["shape_reason"].startswith("column_axis_not_identified"))

            # Reject duplicate active results on the same evaluation, metric, and condition.
            sample_res = beta_res[0]
            dup_res = json.loads(json.dumps(sample_res))
            dup_res["id"] = sample_res["id"] + "-dup"
            val_errs = kb_promote._validate_records_python(
                recs + [dup_res],
                valid_metrics={"auroc", "matthews-correlation-coefficient"},
                valid_units={"fraction", "unitless"},
                valid_directions={"higher"},
                valid_origins={"unreported"},
                valid_missingness={"unextracted", "unreported"},
                metric_directions={"auroc": "higher", "matthews-correlation-coefficient": "higher"},
                existing_ids=set(),
            )
            self.assertTrue(any("duplicate active result" in e for e in val_errs))

            # Hand-entered result already in store for BetaNet (0.880 AUROC) -> skipped as already_in_store.
            sid = ing_rec["sources"][0]["source_id"]
            hand_records = [
                {
                    "id": "model-hand-betanet",
                    "kind": "model",
                    "name": "BetaNet",
                    "description": "BetaNet reference model.",
                    "status": "source_checked",
                    "facets": {},
                    "source_ids": [sid],
                    "links": [],
                    "attributes": {"depth_tier": 1, "entity_level": "model", "access": "open_weights"},
                },
                {
                    "id": "protocol-hand-main",
                    "kind": "protocol",
                    "name": "Hand main protocol",
                    "description": "Hand protocol.",
                    "status": "source_checked",
                    "facets": {},
                    "source_ids": [sid],
                    "links": [],
                    "attributes": {"protocol": "Hand main"},
                },
                {
                    "id": "evaluation-hand-betanet",
                    "kind": "evaluation",
                    "name": "BetaNet hand eval",
                    "description": "Hand evaluation.",
                    "status": "source_checked",
                    "facets": {},
                    "source_ids": [sid],
                    "links": [
                        {"relation": "system", "target_id": "model-hand-betanet"},
                        {"relation": "assessment", "target_id": "protocol-hand-main"},
                    ],
                    "attributes": {"origin": "unreported"},
                },
                {
                    "id": "result-hand-betanet-auroc",
                    "kind": "result",
                    "name": "BetaNet · AUROC",
                    "description": "Hand AUROC.",
                    "status": "source_checked",
                    "facets": {},
                    "source_ids": [sid],
                    "links": [{"relation": "evaluation", "target_id": "evaluation-hand-betanet"}],
                    "attributes": {
                        "metric": "auroc",
                        "metric_direction": "higher",
                        "unit": "fraction",
                        "numeric_value": "0.88",
                        "printed_value": "0.880",
                        "source_locator": "Table 1, row BetaNet",
                    },
                },
                {
                    "id": "configuration-hand-alphanet",
                    "kind": "configuration",
                    "name": "AlphaNet",
                    "description": "Pre-existing hand configuration for AlphaNet.",
                    "status": "source_checked",
                    "facets": {},
                    "source_ids": [sid],
                    "links": [{"relation": "configuration_of", "target_id": "model-hand-betanet"}],
                    "attributes": {"configuration_type": "reported_configuration", "reported_name": "AlphaNet"},
                },
            ]
            hand_db = t / "hand.sqlite"
            orig_cwd = Path.cwd()
            try:
                os.chdir(root)
                conn = sqlite3.connect(hand_db)
                kb_promote.kb_migrate.load(conn)
                kb_promote.kb_migrate.derive(conn)
                conn.commit()
                kb_promote.insert_records_into_db(conn, root, hand_records, paper_source_ids={sid})
                conn.close()
            finally:
                os.chdir(orig_cwd)

            rec_hand = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom_hand",
                root=root,
                db_path=hand_db,
                use_label_stage=False,
                run_audit=True,
            )
            t0_ais = rec_hand["tables"][0]["already_in_store"]
            self.assertEqual(len(t0_ais), 1)
            self.assertEqual(t0_ais[0]["existing_id"], "result-hand-betanet-auroc")
            self.assertEqual(rec_hand["totals"]["already_in_store_cells"], 1)
            hand_batch = [json.loads(line) for line in (t / "prom_hand" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            self.assertNotIn("configuration-hand-alphanet", {r["id"] for r in hand_batch})
            hand_eval_sys = {
                lk["target_id"]
                for r in hand_batch
                if r["kind"] == "evaluation"
                for lk in r["links"]
                if lk["relation"] == "system"
            }
            self.assertEqual(hand_eval_sys, {"configuration-hand-alphanet"})
            self.assertEqual(rec_hand["totals"]["configurations_reused"], 1)
            self.assertEqual(rec_hand["totals"]["needs_parent"], 0)

    def test_label_stage_is_number_free_and_cache_ignores_commit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-label-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            other_source = "source-bbbbbbbbbbbbbbbbbbbb"
            proto_id = "protocol-enhancer-synthetic-test"
            _write_jsonl(
                root / "data" / "entities" / "sources.jsonl",
                [
                    {
                        "id": other_source,
                        "kind": "source",
                        "name": "Existing benchmark source",
                        "description": "Prior source defining synthetic enhancer protocol.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [],
                        "links": [],
                        "attributes": {"url": "https://example.org/bench", "retrieved_at": "2026-12-01"},
                    }
                ],
            )
            _write_jsonl(
                root / "data" / "entities" / "protocols.jsonl",
                [
                    {
                        "id": proto_id,
                        "kind": "protocol",
                        "name": "Classification performance on synthetic enhancer held-out sequences",
                        "description": "Synthetic enhancer classification protocol measuring AUROC, AUPRC, and Accuracy.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [other_source],
                        "links": [],
                        "attributes": {},
                    }
                ],
            )
            frozen_commit = _git_commit_all(root, "seed protocol")

            ing_dir = t / "ing"
            kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=ing_dir, root=root, date_str="2026-12-02")

            seen_payloads: list[dict] = []

            def fake_label(*, api_key: str, model: str, payload: dict) -> dict:
                seen_payloads.append(payload)
                if payload["table_label"] == "Table 1":
                    return {"protocol_id": proto_id, "confidence": 0.95, "reason": "exact enhancer protocol match"}
                return {"protocol_id": None, "confidence": 0.1, "reason": "no shared protocol"}

            cache_dir = t / "label-cache"
            with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}), mock.patch.object(
                kb_promote, "_call_anthropic_label", side_effect=fake_label
            ):
                p1 = kb_promote.promote(
                    ing_dir,
                    out_dir=t / "prom1",
                    root=root,
                    store_commit=frozen_commit,
                    label_cache_dir=cache_dir,
                    run_audit=False,
                )
            self.assertEqual(p1["totals"]["protocols_reused"], 1)
            self.assertEqual(p1["totals"]["protocols_created"], 1)
            self.assertEqual(p1["label_stage"]["calls"], 1)
            # Label payloads never contain cell numeric result values.
            payload_text = json.dumps(seen_payloads)
            for cell_val in ("0.912", "0.874", "0.938", "0.642", "0.734", "0.415"):
                self.assertNotIn(cell_val, payload_text)

            # Advance store commit with this paper's own records committed (still excluded from shortlist).
            _write_jsonl(
                root / "data" / "entities" / "protocols.jsonl",
                [
                    {
                        "id": proto_id,
                        "kind": "protocol",
                        "name": "Classification performance on synthetic enhancer held-out sequences",
                        "description": "Synthetic enhancer classification protocol measuring AUROC, AUPRC, and Accuracy.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [other_source],
                        "links": [],
                        "attributes": {},
                    },
                    {
                        "id": "protocol-same-paper-added",
                        "kind": "protocol",
                        "name": "Same paper new protocol",
                        "description": "Same paper protocol that must be excluded from shortlist.",
                        "status": "needs_review",
                        "facets": {},
                        "source_ids": [json.loads((ing_dir / "ingest.json").read_text("utf-8"))["sources"][0]["source_id"]],
                        "links": [],
                        "attributes": {},
                    },
                ],
            )
            newer_commit = _git_commit_all(root, "add promoted paper records")

            with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}), mock.patch.object(
                kb_promote, "_call_anthropic_label", side_effect=AssertionError("cache should have been hit")
            ):
                p2 = kb_promote.promote(
                    ing_dir,
                    out_dir=t / "prom2",
                    root=root,
                    store_commit=newer_commit,
                    label_cache_dir=cache_dir,
                    run_audit=False,
                )
            self.assertEqual(p2["label_stage"]["calls"], 0)
            self.assertEqual(p2["label_stage"]["cache_hits"], 1)
            self.assertEqual(p2["totals"]["protocols_reused"], 1)

    def test_sheet_title_rows_merged_stubs_and_compound_metric_headers(self) -> None:
        buf = io.BytesIO()
        shared = [
            "Table S4 Average ranking for the evaluated models.",
            "Model",
            "Average ranking",
            "DatasetA",
            "ModelOne",
            "ModelTwo",
            "Table S6 Scores for evaluated models.",
            "Metric",
            "Dataset",
            "ASW",
            "Batch integration",
            "PCR",
            "Table S3 Rankings of median scores across datasets",
            "NMI",
            "tool",
            "BRCA1_FN",
            "BRCA2_FN",
            "BRCA1_positive_LR",
            "rank_MEAN_BA",
            "ALL_total",
            "ToolAlpha",
            "2.10 (1.80-2.50)",
            "0.81 (0.78 - 0.84)",
        ]
        s_idx = {val: i for i, val in enumerate(shared)}

        def c_str(ref: str, val: str) -> str:
            return f'<c r="{ref}" t="s"><v>{s_idx[val]}</v></c>'

        def c_num(ref: str, val: str) -> str:
            return f'<c r="{ref}"><v>{val}</v></c>'

        sheet1 = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            f'<row r="1">{c_str("B1", "Table S4 Average ranking for the evaluated models.")}</row>'
            f'<row r="2">{c_str("A2", "Model")}{c_str("B2", "Average ranking")}{c_str("C2", "DatasetA")}</row>'
            f'<row r="3">{c_str("A3", "ModelOne")}{c_num("B3", "1")}{c_num("C3", "0.91")}</row>'
            f'<row r="4">{c_str("A4", "ModelTwo")}{c_num("B4", "2")}{c_num("C4", "0.84")}</row>'
            "</sheetData></worksheet>"
        )
        sheet2 = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            f'<row r="1">{c_str("A1", "Table S6 Scores for evaluated models.")}</row>'
            f'<row r="2">{c_str("A2", "Metric")}{c_str("B2", "Dataset")}{c_str("C2", "ModelOne")}{c_str("E2", "ModelTwo")}</row>'
            f'<row r="3">{c_str("A3", "ASW")}{c_str("B3", "DatasetA")}{c_num("C3", "0.81")}{c_str("D3", "0.81 (0.78 - 0.84)")}{c_num("E3", "0.75")}</row>'
            f'<row r="4">{c_str("B4", "Dataset")}{c_num("C4", "0.79")}{c_num("E4", "0.72")}</row>'
            f'<row r="5">{c_str("A5", "Batch integration")}{c_str("B5", "DatasetA")}{c_num("C5", "0.68")}{c_num("E5", "0.64")}</row>'
            f'<row r="6">{c_str("A6", "PCR")}{c_str("B6", "DatasetA")}{c_num("C6", "0.55")}{c_num("E6", "0.50")}</row>'
            "</sheetData></worksheet>"
        )
        sheet3 = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            f'<row r="1">{c_str("B1", "Table S3 Rankings of median scores across datasets")}</row>'
            f'<row r="2">{c_str("A2", "Model")}{c_str("B2", "NMI")}{c_str("C2", "ASW")}{c_str("D2", "PCR")}</row>'
            f'<row r="3">{c_str("A3", "ModelOne")}{c_num("B3", "1")}{c_num("C3", "2")}{c_num("D3", "3")}</row>'
            "</sheetData></worksheet>"
        )
        sheet4 = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"><sheetData>'
            f'<row r="1">{c_str("A1", "tool")}{c_str("B1", "BRCA1_FN")}{c_str("C1", "BRCA2_FN")}'
            f'{c_str("D1", "BRCA1_positive_LR")}{c_str("E1", "rank_MEAN_BA")}{c_str("F1", "ALL_total")}</row>'
            f'<row r="2">{c_str("A2", "ToolAlpha")}{c_num("B2", "12")}{c_num("C2", "5")}'
            f'{c_str("D2", "2.10 (1.80-2.50)")}{c_num("E2", "1")}{c_num("F2", "100")}</row>'
            "</sheetData></worksheet>"
        )
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr(
                "xl/workbook.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
                ' xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                "<sheets>"
                '<sheet name="TableS4" sheetId="1" r:id="rId1"/>'
                '<sheet name="TableS6" sheetId="2" r:id="rId2"/>'
                '<sheet name="TableS3" sheetId="3" r:id="rId3"/>'
                '<sheet name="Counts" sheetId="4" r:id="rId4"/>'
                "</sheets></workbook>",
            )
            zf.writestr(
                "xl/_rels/workbook.xml.rels",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Target="worksheets/sheet1.xml"/>'
                '<Relationship Id="rId2" Target="worksheets/sheet2.xml"/>'
                '<Relationship Id="rId3" Target="worksheets/sheet3.xml"/>'
                '<Relationship Id="rId4" Target="worksheets/sheet4.xml"/>'
                "</Relationships>",
            )
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                + "".join(f"<si><t>{s}</t></si>" for s in shared)
                + "</sst>",
            )
            zf.writestr("xl/worksheets/sheet1.xml", sheet1)
            zf.writestr("xl/worksheets/sheet2.xml", sheet2)
            zf.writestr("xl/worksheets/sheet3.xml", sheet3)
            zf.writestr("xl/worksheets/sheet4.xml", sheet4)

        with tempfile.TemporaryDirectory(prefix="promote-xlsx-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            xlsx_path = t / "supp.xlsx"
            xlsx_path.write_bytes(buf.getvalue())
            ing_dir = t / "ing"
            kb_ingest.ingest(str(xlsx_path), out_dir=ing_dir, root=root, date_str="2026-12-03")
            receipt = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom",
                root=root,
                store_commit="commit-1",
                use_label_stage=False,
                run_audit=True,
            )
            by_label = {tb["label"]: tb for tb in receipt["tables"]}
            self.assertEqual(by_label["TableS4"]["shape"], "systems_in_rows")
            self.assertEqual(by_label["TableS4"]["totals"]["kept"], 2)
            # Without unambiguous scIB metrics alongside them, bare ASW and Batch integration are ambiguous and PCR does not resolve.
            self.assertEqual(by_label["TableS6"]["shape"], "refused")
            self.assertTrue(by_label["TableS6"]["shape_reason"].startswith("ambiguous_metric_heading:"))
            self.assertIn("ASW", by_label["TableS6"]["shape_reason"])
            self.assertIn("Batch integration", by_label["TableS6"]["shape_reason"])
            self.assertEqual(by_label["TableS3"]["shape"], "refused")
            self.assertTrue(by_label["TableS3"]["shape_reason"].startswith("ranking_table"))
            self.assertEqual(by_label["Counts"]["shape"], "systems_in_rows")
            self.assertEqual(by_label["Counts"]["totals"]["kept"], 2)
            cnt_excl = {tuple(e["column_header"]): e["reason"] for e in by_label["Counts"]["excluded_cells"]}
            self.assertTrue(cnt_excl[("BRCA1_positive_LR",)].startswith("unclassified_interval:"))
            self.assertEqual(cnt_excl[("rank_MEAN_BA",)], "unresolved_metric:rank_MEAN_BA")

            recs = [json.loads(line) for line in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            s4_ranks = [r for r in recs if r["kind"] == "result" and "sheet 'TableS4'" in r["attributes"]["source_locator"]]
            self.assertEqual(len(s4_ranks), 2)
            self.assertTrue(all(r["attributes"]["metric"] == "rank" for r in s4_ranks))
            fn_results = [r for r in recs if r["kind"] == "result" and r["attributes"]["metric"] == "false-negative-count"]
            self.assertEqual(len(fn_results), 2)
            self.assertTrue(all(r["attributes"]["unit"] == "count" for r in fn_results))

    def test_throughput_and_ppv_header_labels(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-labels-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            html_file = t / "labels.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Table 1. Throughput and precision comparison.</caption>
  <thead><tr><th>Method</th><th>Speed (reads/sec)</th><th>Positive predictive value</th></tr></thead>
  <tbody>
    <tr><td>MetageNN</td><td>1424</td><td>0.91</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(receipt["totals"]["kept_cells"], 2)
            recs = [json.loads(line) for line in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            metrics = {r["attributes"]["metric"] for r in recs if r["kind"] == "result"}
            self.assertEqual(metrics, {"inference-throughput", "precision"})
            units_by_metric = {r["attributes"]["metric"]: r["attributes"]["unit"] for r in recs if r["kind"] == "result"}
            self.assertEqual(units_by_metric["inference-throughput"], "sample-per-second")

    def test_bracket_unit_granularity_and_abbr_prose_headers(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-headers-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            html_file = t / "headers.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Table 1. Pipeline hit-level summary metrics.</caption>
  <thead>
    <tr>
      <th>Method</th>
      <th>Positive predictive value (PPV) [%]</th>
      <th>Sensitivity [%], hit level</th>
      <th>TP (viral mNGS hits with positive PCR result, mixed infections counted as double, out of 15 positive PCRs)</th>
      <th>FN (number of PCR-positive hits not reported by mNGS)</th>
      <th>F1 (macro)</th>
    </tr>
  </thead>
  <tbody>
    <tr><td>Centrifuge</td><td>100</td><td>93.3</td><td>14</td><td>1</td><td>0.85</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. Pipeline sample-level sensitivity.</caption>
  <thead>
    <tr><th>Method</th><th>Overall sensitivity [%], sample level</th></tr>
  </thead>
  <tbody>
    <tr><td>Centrifuge</td><td>92.3</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(receipt["totals"]["kept_cells"], 5)
            tbl0, tbl1 = receipt["tables"][0], receipt["tables"][1]
            self.assertEqual(tbl0["totals"]["kept"], 4)
            excl = {tuple(e["column_header"]): e["reason"] for e in tbl0["excluded_cells"]}
            self.assertEqual(excl[("F1 (macro)",)], "unresolved_metric:F1 (macro)")
            self.assertEqual(tbl1["totals"]["kept"], 1)
            recs = [json.loads(line) for line in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            results = [r["attributes"] for r in recs if r["kind"] == "result"]
            self.assertEqual(
                {r["metric"] for r in results},
                {"precision", "recall", "true-positive-count", "false-negative-count"},
            )
            recall_units = {r["unit"] for r in results if r["metric"] == "recall"}
            self.assertEqual(recall_units, {"percent"})
            prec_units = {r["unit"] for r in results if r["metric"] == "precision"}
            self.assertEqual(prec_units, {"percent"})

    def test_canonical_system_rows_and_caption_metric_2d_and_columns(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-2d-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            existing_models = [
                json.loads(line)
                for line in (root / "data/entities/models.jsonl").read_text("utf-8").splitlines()
                if line.strip()
            ] if (root / "data/entities/models.jsonl").is_file() else []
            for name in ("Centrifuge", "DAMIAN", "DIAMOND", "Random", "ESM-2", "ProtTrans", "Node2Vec", "DeepWalk"):
                existing_models.append({
                    "id": f"model-{name.lower()}",
                    "kind": "model",
                    "name": name,
                    "status": "reviewed",
                    "facets": {},
                    "links": [],
                    "attributes": {},
                })
            _write_jsonl(root / "data/entities/models.jsonl", existing_models)
            _git_commit_all(root, "Add canonical models for shape test")

            html_file = t / "matrices.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Table 1. Pipeline sensitivity comparison without a stub header.</caption>
  <thead><tr><th></th><th>Sensitivity [%], hit level</th></tr></thead>
  <tbody>
    <tr><td>Centrifuge</td><td>93.3</td></tr>
    <tr><td>DAMIAN</td><td>80.0</td></tr>
    <tr><td>DIAMOND</td><td>86.7</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. PPI prediction performance (Hits@100) across backbones and embeddings.</caption>
  <thead>
    <tr><th></th><th></th><th></th><th>Sequence</th><th>Sequence</th></tr>
    <tr><th></th><th></th><th>Random</th><th>ESM-2</th><th>ProtTrans</th></tr>
  </thead>
  <tbody>
    <tr><td>OGBl-ppa</td><td>Node2Vec</td><td>0.0588</td><td>0.1604</td><td>0.1677</td></tr>
    <tr><td></td><td>GS</td><td>0.0104</td><td>0.2421</td><td>0.1383</td></tr>
    <tr><td>HuRI</td><td>Node2Vec</td><td>0.4350</td><td>0.4438</td><td>0.4501</td></tr>
    <tr><td>GS</td><td>0.2082</td><td>0.3000</td><td>0.3100</td><td></td></tr>
    <tr><td></td><td>DeepWalk</td><td>0.1049</td><td>0.2100</td><td>0.2200</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 3. Benchmark performance (Accuracy) by dataset.</caption>
  <thead><tr><th>Dataset</th><th>ESM-2</th><th>ProtTrans</th></tr></thead>
  <tbody>
    <tr><td>HuRI</td><td>0.71</td><td>0.68</td></tr>
    <tr><td>OGBl-ppa</td><td>0.65</td><td>0.61</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            ing_receipt = kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
            self.assertTrue(any(ref["reason"].startswith("misaligned_row:") for ref in ing_receipt["refusals"]))
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            tbl0, tbl1, tbl2 = receipt["tables"][0], receipt["tables"][1], receipt["tables"][2]
            self.assertEqual(tbl0["shape"], "systems_in_rows")
            self.assertEqual(tbl0["totals"]["kept"], 3)

            self.assertEqual(tbl1["shape"], "systems_in_rows_and_columns")
            self.assertEqual(tbl1["totals"]["kept"], 12)
            # Shifted row (GS, 0.2082, 0.3000, 0.3100, "") is refused during markup extraction.
            tbl1_cands = [json.loads(l) for l in (ing_dir / "candidates.jsonl").read_text("utf-8").splitlines() if l.strip()]
            self.assertNotIn("0.3000", {c["printed_value"] for c in tbl1_cands if c["anchor"]["index"] == 1})

            self.assertEqual(tbl2["shape"], "systems_in_columns")
            self.assertEqual(tbl2["totals"]["kept"], 4)

            recs = [json.loads(line) for line in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            by_id = {r["id"]: r for r in recs}
            cfgs = {r["attributes"].get("reported_name") for r in recs if r["kind"] == "configuration"}
            self.assertIn("Node2Vec / ESM-2", cfgs)
            self.assertIn("GS / ESM-2", cfgs)
            self.assertIn("DeepWalk / ProtTrans", cfgs)
            for r in recs:
                if r["kind"] != "result":
                    continue
                if r["attributes"]["printed_value"] in ("0.2421", "0.2200"):
                    self.assertEqual(r["attributes"]["metric"], "hits-at-100")
                    self.assertEqual(r["attributes"]["unit"], "fraction")
                    ev = by_id[r["links"][0]["target_id"]]
                    ds = by_id[[l["target_id"] for l in ev["links"] if l["relation"] == "data"][0]]
                    if r["attributes"]["printed_value"] == "0.2421":
                        self.assertIn("OGBl-ppa", ds["name"])
                    if r["attributes"]["printed_value"] == "0.2200":
                        self.assertIn("HuRI", ds["name"])
                elif r["attributes"]["printed_value"] in ("0.71", "0.68", "0.65", "0.61"):
                    self.assertEqual(r["attributes"]["metric"], "accuracy")
                    self.assertEqual(r["attributes"]["unit"], "fraction")

    def test_numeric_system_stub_excluded_when_present_in_candidates(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-num-stub-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            existing_models = [
                json.loads(line)
                for line in (root / "data/entities/models.jsonl").read_text("utf-8").splitlines()
                if line.strip()
            ] if (root / "data/entities/models.jsonl").is_file() else []
            for name in ("Random", "ESM-2", "ProtTrans", "Node2Vec", "DeepWalk"):
                existing_models.append({
                    "id": f"model-{name.lower()}",
                    "kind": "model",
                    "name": name,
                    "status": "reviewed",
                    "facets": {},
                    "links": [],
                    "attributes": {},
                })
            _write_jsonl(root / "data/entities/models.jsonl", existing_models)
            _git_commit_all(root, "Add canonical models for numeric stub test")

            html_file = t / "ppi.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Table 2. PPI prediction performance (Hits@100) across backbones and embeddings.</caption>
  <thead>
    <tr><th></th><th></th><th>Random</th><th>ESM-2</th><th>ProtTrans</th></tr>
  </thead>
  <tbody>
    <tr><td>OGBl-ppa</td><td>Node2Vec</td><td>0.0588</td><td>0.1604</td><td>0.1677</td></tr>
    <tr><td></td><td>DeepWalk</td><td>0.4350</td><td>0.4438</td><td>0.4501</td></tr>
    <tr><td>HuRI</td><td>0.2082</td><td>0.1049</td><td>0.3000</td><td>0.3100</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            excl = {e["printed_value"]: e["reason"] for e in receipt["tables"][0]["excluded_cells"]}
            self.assertEqual(excl.get("0.3000"), "numeric_system_stub:0.2082")

    def test_refuses_difference_caption_and_handles_large_grid_linearly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-diff-perf-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            html_file = t / "diff.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Table 9. Compositional generalization gap: difference between Pearson R on default and compositional splits.</caption>
  <thead><tr><th>Model</th><th>Drop in R</th></tr></thead>
  <tbody>
    <tr><td>AIDO.RNA</td><td>-0.30</td></tr>
    <tr><td>HyenaDNA</td><td>-0.28</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(receipt["totals"]["kept_cells"], 0)
            self.assertEqual(receipt["tables"][0]["shape"], "refused")

            # Verify _table_stub_info builds cell map once rather than scanning grid cells quadratically.
            n_rows = 2500
            cells = []
            for c_idx, hdr in enumerate(["Assay", "CellLine", "Source", "Score"]):
                cells.append({"row": 0, "column": c_idx, "row_span": 1, "column_span": 1, "header": True, "text": hdr, "start": 0, "end": 1})
            for r_idx in range(1, n_rows + 1):
                cells.append({"row": r_idx, "column": 0, "row_span": 1, "column_span": 1, "header": False, "text": "RNA-seq", "start": 0, "end": 1})
                cells.append({"row": r_idx, "column": 1, "row_span": 1, "column_span": 1, "header": False, "text": f"K562-{r_idx}", "start": 0, "end": 1})
                cells.append({"row": r_idx, "column": 2, "row_span": 1, "column_span": 1, "header": False, "text": "ENCODE", "start": 0, "end": 1})
                cells.append({"row": r_idx, "column": 3, "row_span": 1, "column_span": 1, "header": False, "text": "0", "start": 0, "end": 1})
            grid_table = {
                "index": 1,
                "header_rows": 1,
                "body_start": 1,
                "rows": n_rows + 1,
                "columns": 4,
                "headers": [["Assay"], ["CellLine"], ["Source"], ["Score"]],
                "cells": cells,
            }
            fake_rows = [
                {"candidate_id": f"c-{r}", "position": {"row": r + 1, "column": 4, "basis": "a1"}, "column_header": ["Score"], "row_label": "RNA-seq"}
                for r in range(1, n_rows + 1)
            ]
            ml, _ = kb_promote._load_metric_vocab()
            stub_info = kb_promote._table_stub_info(fake_rows, grid_table=grid_table, metric_labels=ml)
            self.assertEqual(stub_info["stub_cols"], [0, 1, 2])
            self.assertEqual(len(stub_info["row_stubs"]), n_rows)

    def test_refuses_diagnostic_pcr_without_scib_context(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-pcr-context-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            html_file = t / "diag.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Supplementary table 3. Taxonomic classification level for PCR positive target viruses.</caption>
  <thead><tr><th>Level</th><th>Centrifuge</th><th>Fevir</th></tr></thead>
  <tbody>
    <tr><td>species</td><td>13</td><td>12</td></tr>
    <tr><td>serotype</td><td>0</td><td>0</td></tr>
    <tr><td>PCR</td><td>14</td><td>15</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(receipt["totals"]["kept_cells"], 0)
            self.assertEqual(receipt["tables"][0]["shape"], "refused")
            self.assertTrue(receipt["tables"][0]["shape_reason"].startswith("no_metric_axis"))

    def test_shared_metric_heading_fixture_and_scib_context(self) -> None:
        rules_path = REPO_ROOT / "shared" / "omics" / "extract" / "metric-heading-rules.json"
        cases_path = REPO_ROOT / "shared" / "omics" / "extract" / "metric-heading-cases.json"
        rules = json.loads(rules_path.read_text("utf-8"))
        cases = json.loads(cases_path.read_text("utf-8"))
        self.assertEqual(kb_extract.SCIB_CONTEXT_METRICS, frozenset(rules["scib_context_metrics"]))
        self.assertEqual(kb_extract.AMBIGUOUS_METRIC_HEADINGS, frozenset(rules["ambiguous_headings"]))
        ml, _ = kb_promote._load_metric_vocab()
        for case in cases:
            with self.subTest(case=case["name"], printed=case["printed"]):
                dec, matches, cond = kb_extract.resolve_metric_heading(
                    ml, case["printed"], context_metrics=set(case["context_metrics"])
                )
                self.assertEqual({"decided": dec, "matches": matches, "condition": cond}, case["expected"])

    def test_asw_and_batch_integration_refusal_and_table_disambiguation(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-asw-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            html_file = t / "asw.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Table 1. Bare ASW and PCR without disambiguation.</caption>
  <thead><tr><th>Model</th><th>ASW</th><th>PCR</th></tr></thead>
  <tbody><tr><td>scVI</td><td>0.81</td><td>0.55</td></tr></tbody>
</table>
<table>
  <caption>Table 2. Bare Batch integration without disambiguation.</caption>
  <thead><tr><th>Model</th><th>Batch integration</th></tr></thead>
  <tbody><tr><td>scVI</td><td>0.68</td></tr></tbody>
</table>
<table>
  <caption>Table 3. Parent headers disambiguate ASW and activate scIB PCR context.</caption>
  <thead>
    <tr><th>Model</th><th>Biological conservation</th><th>Batch correction</th><th>Batch correction</th></tr>
    <tr><th>Model</th><th>ASW</th><th>ASW</th><th>PCR</th></tr>
  </thead>
  <tbody><tr><td>scVI</td><td>0.81</td><td>0.68</td><td>0.55</td></tr></tbody>
</table>
<table>
  <caption>Table 4. Sibling qualified columns for label and batch ASW.</caption>
  <thead><tr><th>Model</th><th>ASW label</th><th>ASW batch</th></tr></thead>
  <tbody><tr><td>scVI</td><td>0.81</td><td>0.68</td></tr></tbody>
</table>
<table>
  <caption>Table 5. Comparison across models where ASW denotes cell-type average silhouette width and Batch integration (batch ASW).</caption>
  <thead><tr><th>Model</th><th>ASW</th><th>Batch integration</th></tr></thead>
  <tbody><tr><td>scVI</td><td>0.81</td><td>0.68</td></tr></tbody>
</table>
<table>
  <caption>Table 6. Mixed scIB table keeps unambiguous metrics and drops bare ASW and Batch integration.</caption>
  <thead><tr><th>Model</th><th>AvgBIO</th><th>ASW</th><th>Batch integration</th><th>PCR</th></tr></thead>
  <tbody><tr><td>scVI</td><td>0.75</td><td>0.81</td><td>0.68</td><td>0.55</td></tr></tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            t0, t1, t2, t3, t4, t5 = receipt["tables"]

            self.assertEqual(t0["shape"], "refused")
            self.assertTrue(t0["shape_reason"].startswith("ambiguous_metric_heading:"))
            self.assertIn("ASW", t0["shape_reason"])

            self.assertEqual(t1["shape"], "refused")
            self.assertTrue(t1["shape_reason"].startswith("ambiguous_metric_heading:"))
            self.assertIn("Batch integration", t1["shape_reason"])

            self.assertEqual(t2["shape"], "systems_in_rows")
            self.assertEqual(t2["totals"]["kept"], 3)
            self.assertEqual(t3["shape"], "systems_in_rows")
            self.assertEqual(t3["totals"]["kept"], 2)
            self.assertEqual(t4["shape"], "systems_in_rows")
            self.assertEqual(t4["totals"]["kept"], 2)

            self.assertEqual(t5["shape"], "systems_in_rows")
            self.assertEqual(t5["totals"]["kept"], 2)
            t5_excl = {tuple(e["column_header"]): e["reason"] for e in t5["excluded_cells"]}
            self.assertEqual(t5_excl[("ASW",)], "ambiguous_metric_heading:ASW")
            self.assertEqual(t5_excl[("Batch integration",)], "ambiguous_metric_heading:Batch integration")

            recs = [json.loads(line) for line in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            metrics_by_tab = collections.defaultdict(list)
            for r in recs:
                if r["kind"] != "result":
                    continue
                loc = r["attributes"]["source_locator"]
                tname = loc.split(",", 1)[0]
                metrics_by_tab[tname].append(r["attributes"]["metric"])
            self.assertEqual(sorted(metrics_by_tab["Table 3"]), ["scib-asw-batch", "scib-asw-label", "scib-pcr-batch"])
            self.assertEqual(sorted(metrics_by_tab["Table 4"]), ["scib-asw-batch", "scib-asw-label"])
            self.assertEqual(sorted(metrics_by_tab["Table 5"]), ["scib-asw-batch", "scib-asw-label"])
            self.assertEqual(sorted(metrics_by_tab["Table 6"]), ["avg-bio", "scib-pcr-batch"])

    def test_composition_count_tables_generic_names_and_two_metric_captions_refused(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-comp-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            models = [
                json.loads(line)
                for line in (root / "data/entities/models.jsonl").read_text("utf-8").splitlines()
                if line.strip()
            ] if (root / "data/entities/models.jsonl").is_file() else []
            for name in ("Centrifuge", "DIAMOND", "DAMIAN", "GCN", "MLP", "CNN", "Transformer"):
                models.append({
                    "id": f"model-{name.lower()}",
                    "kind": "model",
                    "name": name,
                    "status": "reviewed",
                    "facets": {},
                    "links": [],
                    "attributes": {},
                })
            _write_jsonl(root / "data/entities/models.jsonl", models)
            _git_commit_all(root, "Add tool and generic models")

            html_file = t / "comp.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Table 1. AUROC evaluation performance across models.</caption>
  <thead><tr><th></th><th>GCN</th><th>MLP</th></tr></thead>
  <tbody>
    <tr><td>DatasetA</td><td>0.81</td><td>0.79</td></tr>
    <tr><td>DatasetB</td><td>0.77</td><td>0.83</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 1b. Generic architecture rows without stub header under metric column.</caption>
  <thead><tr><th></th><th>Sensitivity [%]</th></tr></thead>
  <tbody>
    <tr><td>GCN</td><td>81.0</td></tr>
    <tr><td>MLP</td><td>79.0</td></tr>
    <tr><td>CNN</td><td>77.0</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. Dataset composition for Sensitivity benchmark across tools.</caption>
  <thead><tr><th>Tool</th><th>Samples</th><th>Positives</th><th>Negatives</th></tr></thead>
  <tbody>
    <tr><td>Centrifuge</td><td>100</td><td>40</td><td>60</td></tr>
    <tr><td>DIAMOND</td><td>100</td><td>35</td><td>65</td></tr>
    <tr><td>DAMIAN</td><td>100</td><td>45</td><td>55</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 3. Read counts by tool evaluated under AUROC.</caption>
  <thead><tr><th></th><th>Count</th><th>Positives</th><th>Reads</th></tr></thead>
  <tbody>
    <tr><td>Centrifuge</td><td>50</td><td>20</td><td>1000</td></tr>
    <tr><td>DIAMOND</td><td>48</td><td>19</td><td>980</td></tr>
    <tr><td>DAMIAN</td><td>52</td><td>22</td><td>1020</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 3b. Cohort evaluated under AUROC across tools.</caption>
  <thead><tr><th>Tool</th><th>Samples</th><th>Positives</th><th>Negatives</th></tr></thead>
  <tbody>
    <tr><td>Centrifuge</td><td>100</td><td>40</td><td>60</td></tr>
    <tr><td>DIAMOND</td><td>100</td><td>35</td><td>65</td></tr>
    <tr><td>DAMIAN</td><td>100</td><td>45</td><td>55</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 4. Comparison of AUROC and AUPRC across datasets.</caption>
  <thead><tr><th>Model</th><th>DatasetA</th><th>DatasetB</th></tr></thead>
  <tbody>
    <tr><td>Centrifuge</td><td>0.88</td><td>0.91</td></tr>
    <tr><td>DIAMOND</td><td>0.84</td><td>0.87</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(receipt["totals"]["kept_cells"], 0)
            t0, t0b, t1, t2, t2b, t3 = receipt["tables"]
            self.assertEqual(t0["shape"], "refused")
            self.assertTrue(t0["shape_reason"].startswith("no_metric_axis"))
            self.assertEqual(t0b["shape"], "refused")
            self.assertTrue(t0b["shape_reason"].startswith("row_axis_not_identified"))
            self.assertEqual(t1["shape"], "refused")
            self.assertTrue(t1["shape_reason"].startswith("non_result_table"))
            self.assertEqual(t2["shape"], "refused")
            self.assertTrue(t2["shape_reason"].startswith("non_result_table"))
            self.assertEqual(t2b["shape"], "refused")
            self.assertTrue(t2b["shape_reason"].startswith("non_result_table"))
            self.assertEqual(t3["shape"], "refused")
            self.assertTrue(t3["shape_reason"].startswith("ambiguous_caption_metrics"))

    def test_resource_metric_unit_rules_and_store_wide_check(self) -> None:
        # Store-wide check: no result on a resource metric has unit "unitless".
        violations: list[str] = []
        for store_dir in ("data/evidence/results", "data/omics"):
            for fp in sorted((REPO_ROOT / store_dir).rglob("*.jsonl")):
                for line in fp.read_text("utf-8").splitlines():
                    if '"unitless"' not in line or '"result"' not in line:
                        continue
                    rec = json.loads(line)
                    if not isinstance(rec, dict) or rec.get("kind") != "result":
                        continue
                    attrs = rec.get("attributes") or {}
                    if attrs.get("metric") in kb_promote.RESOURCE_METRICS and attrs.get("unit") == "unitless":
                        violations.append(f"{fp.relative_to(REPO_ROOT)}:{rec['id']}:{attrs.get('metric')}")
        self.assertEqual(violations, [])

        with tempfile.TemporaryDirectory(prefix="promote-resource-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            html_file = t / "resources.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Table 1. Header-stated resource units across tools.</caption>
  <thead><tr><th>Method</th><th>Runtime [min]</th><th>Memory (GB)*</th><th>Inference throughput (reads/s)*</th></tr></thead>
  <tbody>
    <tr><td>ToolA</td><td>12.5</td><td>4.2</td><td>1500</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. Inference runtime reported in seconds on an 80 GB A100 GPU.</caption>
  <thead><tr><th>Method</th><th>Runtime</th><th>Peak memory</th></tr></thead>
  <tbody>
    <tr><td>ToolA</td><td>18.4</td><td>6.4</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 3. Mixed inline cell resource units under generic runtime header.</caption>
  <thead><tr><th>Method</th><th>Runtime</th><th>Peak memory</th></tr></thead>
  <tbody>
    <tr><td>ToolA</td><td>171.97</td><td>16 GB</td></tr>
    <tr><td>ToolB</td><td>45 min</td><td>512 MB</td></tr>
    <tr><td>ToolC</td><td>12.3 s</td><td>8.0 GB</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 4. Unreported runtime units must be refused rather than emitted as unitless.</caption>
  <thead><tr><th>Method</th><th>Runtime</th><th>AUROC</th></tr></thead>
  <tbody>
    <tr><td>ToolA</td><td>171.97</td><td>0.91</td></tr>
    <tr><td>ToolB</td><td>210.40</td><td>0.88</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            recs = [json.loads(line) for line in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            by_id = {r["id"]: r for r in recs}
            res_recs = [r for r in recs if r["kind"] == "result"]

            def _cfg_name(result_rec: dict[str, Any]) -> str:
                ev_id = next(l["target_id"] for l in result_rec["links"] if l["relation"] == "evaluation")
                sys_id = next(l["target_id"] for l in by_id[ev_id]["links"] if l["relation"] == "system")
                sys_rec = by_id[sys_id]
                return str((sys_rec.get("attributes") or {}).get("reported_name") or sys_rec["name"])

            self.assertFalse(
                any(
                    r["attributes"]["metric"] in kb_promote.RESOURCE_METRICS and r["attributes"]["unit"] == "unitless"
                    for r in res_recs
                )
            )
            t0, t1, t2, t3 = receipt["tables"]

            # Table 1 reads [min], (GB)*, and (reads/s)*.
            t0_units = {
                r["attributes"]["metric"]: r["attributes"]["unit"]
                for r in res_recs
                if "Table 1" in r["attributes"]["source_locator"]
            }
            self.assertEqual(
                t0_units,
                {"runtime": "minute", "peak-memory": "gigabyte", "inference-throughput": "sample-per-second"},
            )

            # Table 2 reads "runtime reported in seconds" from the caption. Peak memory is refused: "80 GB" there
            # describes the card and does not follow the metric phrase.
            t1_kept = [r for r in res_recs if "Table 2" in r["attributes"]["source_locator"]]
            self.assertEqual([(r["attributes"]["metric"], r["attributes"]["unit"]) for r in t1_kept], [("runtime", "second")])
            t1_excl = {e["column_header"][-1]: e["reason"] for e in t1["excluded_cells"]}
            self.assertEqual(t1_excl["Peak memory"], "missing_resource_unit:peak-memory")

            # Table 3 reads cell text suffixes ("16 GB", "45 min", "512 MB", "12.3 s", "8.0 GB") and refuses "171.97".
            t2_kept = {
                (_cfg_name(r), r["attributes"]["metric"]): r["attributes"]["unit"]
                for r in res_recs
                if "Table 3" in r["attributes"]["source_locator"]
            }
            self.assertEqual(
                t2_kept,
                {
                    ("ToolA", "peak-memory"): "gigabyte",
                    ("ToolB", "runtime"): "minute",
                    ("ToolB", "peak-memory"): "megabyte",
                    ("ToolC", "runtime"): "second",
                    ("ToolC", "peak-memory"): "gigabyte",
                },
            )
            self.assertIn(
                "missing_resource_unit:runtime",
                [e["reason"] for e in t2["excluded_cells"]],
            )

            # Table 4 refuses the missing-unit Runtime column while keeping AUROC.
            t3_kept = [r for r in res_recs if "Table 4" in r["attributes"]["source_locator"]]
            self.assertEqual(len(t3_kept), 2)
            self.assertTrue(all(r["attributes"]["metric"] == "auroc" for r in t3_kept))
            t3_reasons = [e["reason"] for e in t3["excluded_cells"]]
            self.assertEqual(t3_reasons, ["missing_resource_unit:runtime", "missing_resource_unit:runtime"])

            # Validator rejects any resource-metric result carrying unit "unitless".
            bad_res = json.loads(json.dumps(t1_kept[0]))
            bad_res["attributes"]["unit"] = "unitless"
            valid_units = kb_promote._load_valid_concepts("unit")
            valid_metrics = kb_promote._load_valid_concepts("metric")
            valid_dirs = kb_promote._load_valid_concepts("direction")
            valid_origins = kb_promote._load_valid_concepts("origin")
            valid_missing = kb_promote._load_valid_concepts("missingness")
            _, dirs_map = kb_promote._load_metric_vocab()
            problems = kb_promote._validate_records_python(
                [bad_res],
                existing_ids=set(kb_promote.StoreIndex(root, None, "t").statuses),
                valid_metrics=valid_metrics,
                metric_directions=dirs_map,
                valid_units=valid_units,
                valid_directions=valid_dirs,
                valid_origins=valid_origins,
                valid_missingness=valid_missing,
            )
            self.assertTrue(any("must not be promoted as 'unitless'" in p for p in problems))

    def _promote_html(self, t: Path, root: Path, html_body: str, name: str = "fixture") -> tuple[dict, list[dict]]:
        html_file = t / f"{name}.html"
        html_file.write_text(f"<!doctype html>\n<html><body>\n{html_body}\n</body></html>", encoding="utf-8")
        ing_dir = t / f"{name}-ing"
        kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
        receipt = kb_promote.promote(
            ing_dir, out_dir=t / f"{name}-prom", root=root, use_label_stage=False, run_audit=False
        )
        batch = t / f"{name}-prom" / "batch.jsonl"
        recs = (
            [json.loads(line) for line in batch.read_text("utf-8").splitlines() if line.strip()]
            if batch.is_file()
            else []
        )
        return receipt, recs

    def test_resource_unit_is_read_only_where_attached_to_the_heading_or_metric_phrase(self) -> None:
        self.assertEqual(kb_promote.RESOURCE_METRICS, kb_extract.RESOURCE_METRICS)
        unit_labels = kb_extract.load_scheme_labels("unit", REPO_ROOT)

        def context_unit(
            heading: str,
            caption: str = "",
            levels: tuple[str, ...] = (),
            allowed: frozenset[str] = kb_promote.TIME_RESOURCE_UNITS,
        ) -> tuple[str | None, str | None, bool]:
            return kb_promote._extract_resource_unit_from_context(
                metric_heading=heading,
                header_levels=list(levels) or [heading],
                caption=caption,
                allowed_units=allowed,
                unit_labels=unit_labels,
            )

        memory = kb_promote.MEMORY_RESOURCE_UNITS
        no_unit = (None, None, False)
        for heading, caption, allowed in (
            ("Runtime", "Table 3. Runtime of each tool in H. sapiens.", None),
            ("Runtime", "Runtime in M. musculus.", None),
            ("Runtime", "Runtime in S. cerevisiae.", None),
            ("Runtime", "Runtime in D. melanogaster.", None),
            ("Runtime", "Runtime of the model(s) on the test set", None),
            ("Runtime", "Runtime on mass spectrometry (MS) data", None),
            ("Runtime", "Runtime (MS) of each tool", None),
            ("Runtime", "Runtime per sample; min and max over five runs", None),
            ("Runtime", "Runtime in min and max settings", None),
            ("Runtime", "Runtime of each tool, in seconds for none of them", None),
            ("Runtime in H. sapiens", "", None),
            ("Runtime (S)", "", None),
            ("Runtime (H)", "", None),
            ("Runtime(s)", "", None),
            ("Time / s", "", None),
            ("Runtime, min", "", None),
            ("Peak memory", "Peak memory on glioblastoma (GB) samples", memory),
            ("Peak memory", "Peak memory on one GPU (24 GB card)", memory),
            ("Peak memory", "Peak memory on one GPU (80 GB)", memory),
            ("Memory (Gb)", "", memory),
        ):
            with self.subTest(heading=heading, caption=caption):
                self.assertEqual(
                    context_unit(heading, caption, allowed=allowed or kb_promote.TIME_RESOURCE_UNITS), no_unit
                )
        for heading, caption, allowed, unit in (
            ("Runtime (s)", "", None, "second"),
            ("Runtime [min]", "", None, "minute"),
            ("Runtime (h)", "", None, "hour"),
            ("Runtime in min", "", None, "minute"),
            ("Runtime, ms", "", None, "millisecond"),
            ("Runtime in seconds", "", None, "second"),
            ("Runtime (GPU hours)", "", None, "hour"),
            ("Memory(GB)", "", memory, "gigabyte"),
            ("Runtime", "Table 2. Runtime (s) of each tool.", None, "second"),
            ("Runtime", "Runtimes (in minutes) for all tools", None, "minute"),
            ("Runtime", "Runtime is measured in hours.", None, "hour"),
            ("Runtime", "Inference runtime reported in seconds on an 80 GB A100 GPU.", None, "second"),
            ("Peak memory", "Peak memory in GB for each tool", memory, "gigabyte"),
        ):
            with self.subTest(heading=heading, caption=caption):
                self.assertEqual(
                    context_unit(heading, caption, allowed=allowed or kb_promote.TIME_RESOURCE_UNITS),
                    (unit, None, False),
                )
        # Only the level that names the metric, or a level that is nothing but a unit, is read.
        self.assertEqual(context_unit("Runtime", levels=("Runtime", "seconds")), ("second", None, False))
        self.assertEqual(context_unit("Runtime", levels=("Runtime", "(s)")), ("second", None, False))
        self.assertEqual(context_unit("Runtime", levels=("Runtime", "H. sapiens (s)")), no_unit)
        self.assertEqual(context_unit("Runtime", levels=("Runtime", "Second")), no_unit)
        # Promotion passes levels leaf first: min, max and mean under a Runtime group are aggregations.
        for leaf in ("min", "Min", "max", "mean", "d", "h", "s"):
            with self.subTest(leaf=leaf):
                self.assertEqual(context_unit("Runtime", levels=(leaf, "Runtime")), no_unit)
        self.assertEqual(context_unit("Runtime", levels=("minutes", "Runtime")), ("minute", None, False))
        self.assertEqual(context_unit("Runtime", levels=("GPU (s)", "Runtime")), ("second", None, False))
        # Two units compete, and a unit the metric cannot take.
        self.assertEqual(context_unit("Runtime (s) [min]"), (None, None, True))
        self.assertEqual(context_unit("Runtime", "Runtime (s), and for long jobs runtime in minutes"), (None, None, True))
        self.assertEqual(context_unit("Runtime (GB)"), (None, "GB", False))
        self.assertEqual(context_unit("Memory (KB)", allowed=memory), (None, "KB", False))

        # The cell reader keeps the case of a symbol: 16S and 2H are not seconds and hours.
        every = kb_promote.TIME_RESOURCE_UNITS | memory
        for cell, unit in (
            ("45 min", "minute"),
            ("12.3 s", "second"),
            ("1h 30m", "minute"),
            ("1:02:03", "second"),
            ("16 S", None),
            ("2 H", None),
            ("12 MS", None),
            ("5 Mb", None),
            ("5 m", None),
        ):
            with self.subTest(cell=cell):
                self.assertEqual(kb_promote._extract_resource_unit_from_cell(cell, every, unit_labels)[0], unit)
        self.assertIsNone(kb_extract.read_cell_value("16S", resource_units=True))
        self.assertIsNone(kb_extract.read_cell_value("2H", resource_units=True))
        self.assertEqual(kb_extract.read_cell_value("1:02:03", resource_units=True), ("3723", None))
        self.assertEqual(kb_extract.read_cell_value("1h 30m", resource_units=True), ("90", None))

        # Outside a resource metric a unit suffix or unit bracket is not read, as before.
        for cell in ("45 min", "24 h", "16 GB", "$ 120", "45 USD", "300 W", "100 reads/s", "2 days"):
            with self.subTest(cell=cell):
                self.assertIsNone(kb_extract.read_cell_value(cell))
                self.assertIsNotNone(kb_extract.read_cell_value(cell, resource_units=True))
        metric_labels, _ = kb_promote._load_metric_vocab()
        for heading in ("F1 (W)", "RMSD (min)", "Accuracy (H)", "Accuracy (S)", "AUROC (d)"):
            with self.subTest(heading=heading):
                self.assertIsNone(kb_extract.resolve_metric_heading(metric_labels, heading)[0])
        self.assertEqual(kb_extract.resolve_metric_heading(metric_labels, "Runtime (s)")[0], "runtime")
        self.assertEqual(kb_extract.resolve_metric_heading(metric_labels, "Accuracy (%)")[0], "accuracy")
        self.assertEqual(
            kb_promote._unit_for_cell(
                metric_key="auroc",
                numeric_value="850",
                printed_value="850 MB",
                metric_heading="AUROC",
                decided_unit=None,
                unit_labels=unit_labels,
                valid_units=kb_promote._load_valid_concepts("unit"),
            ),
            (None, "unit_suffix_under_non_resource_metric:auroc"),
        )

        with tempfile.TemporaryDirectory(prefix="promote-unit-attach-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            receipt, recs = self._promote_html(
                t,
                root,
                """<table>
  <caption>Table 1. Runtime of each tool in H. sapiens.</caption>
  <thead><tr><th>Method</th><th>Runtime</th><th>AUROC</th></tr></thead>
  <tbody><tr><td>ToolA</td><td>18.4</td><td>0.91</td></tr><tr><td>ToolB</td><td>20.1</td><td>0.88</td></tr></tbody>
</table>
<table>
  <caption>Table 2. Peak memory of the model(s) on one GPU (24 GB card).</caption>
  <thead><tr><th>Method</th><th>Peak memory</th><th>AUROC</th></tr></thead>
  <tbody><tr><td>ToolA</td><td>6.4</td><td>0.91</td></tr><tr><td>ToolB</td><td>7.2</td><td>0.88</td></tr></tbody>
</table>
<table>
  <caption>Table 3. Runtime (s) of each tool, and for long jobs runtime in minutes.</caption>
  <thead><tr><th>Method</th><th>Runtime</th><th>AUROC</th></tr></thead>
  <tbody><tr><td>ToolA</td><td>18.4</td><td>0.91</td></tr><tr><td>ToolB</td><td>20.1</td><td>0.88</td></tr></tbody>
</table>
<table>
  <caption>Table 4. Cost of each tool.</caption>
  <thead><tr><th>Method</th><th>Runtime (GB)</th><th>AUROC</th></tr></thead>
  <tbody><tr><td>ToolA</td><td>18.4</td><td>0.91</td></tr><tr><td>ToolB</td><td>20.1</td><td>0.88</td></tr></tbody>
</table>
<table>
  <caption>Table 6. Brackets that are not units.</caption>
  <thead><tr><th>Method</th><th>Runtime (H)</th><th>Peak memory (Gb)</th><th>Runtime(s)</th><th>AUROC</th></tr></thead>
  <tbody><tr><td>ToolA</td><td>18.4</td><td>6.4</td><td>3.1</td><td>0.91</td></tr></tbody>
</table>
<table>
  <caption>Table 7. Runtime by device.</caption>
  <thead><tr><th rowspan="2">Method</th><th colspan="2">Runtime</th></tr><tr><th>GPU (s)</th><th>CPU (min)</th></tr></thead>
  <tbody><tr><td>ToolA</td><td>18.4</td><td>6.4</td></tr><tr><td>ToolB</td><td>20.1</td><td>7.7</td></tr></tbody>
</table>
<table>
  <caption>Table 5. Unit suffixes under a quality metric and under a resource metric.</caption>
  <thead><tr><th>Method</th><th>AUROC</th><th>Runtime (s)</th><th>F1 (W)</th></tr></thead>
  <tbody><tr><td>ToolA</td><td>850 MB</td><td>45 min</td><td>0.71</td></tr><tr><td>ToolB</td><td>$ 120</td><td>12.3</td><td>0.66</td></tr></tbody>
</table>""",
            )
            results = [r for r in recs if r["kind"] == "result"]

            def kept(table: str) -> list[tuple[str, str]]:
                return sorted(
                    (r["attributes"]["metric"], r["attributes"]["unit"])
                    for r in results
                    if table in r["attributes"]["source_locator"]
                )

            def reasons(index: int) -> set[str]:
                return {e["reason"] for e in receipt["tables"][index]["excluded_cells"]}

            self.assertEqual({m for m, _ in kept("Table 1")}, {"auroc"})
            self.assertEqual(reasons(0), {"missing_resource_unit:runtime"})
            self.assertEqual({m for m, _ in kept("Table 2")}, {"auroc"})
            self.assertEqual(reasons(1), {"missing_resource_unit:peak-memory"})
            self.assertEqual({m for m, _ in kept("Table 3")}, {"auroc"})
            self.assertEqual(reasons(2), {"ambiguous_resource_unit:runtime"})
            self.assertEqual({m for m, _ in kept("Table 4")}, {"auroc"})
            self.assertEqual(reasons(3), {"unsupported_resource_unit:runtime:gigabyte"})
            self.assertEqual({m for m, _ in kept("Table 6")}, {"auroc"})
            self.assertEqual(reasons(4), {"missing_resource_unit:runtime", "missing_resource_unit:peak-memory"})
            self.assertEqual(kept("Table 7"), [("runtime", "minute"), ("runtime", "minute"), ("runtime", "second"), ("runtime", "second")])
            # "850 MB" and "$ 120" under AUROC are not read; "F1 (W)" names no metric.
            self.assertEqual(kept("Table 5"), [("runtime", "minute"), ("runtime", "second")])

    def test_each_ablation_rule_decides_alone_and_domain_words_do_not_refuse(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-ablation-rules-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)

            def table(number: int, caption: str, stub: str, rows: list[str]) -> str:
                body = "".join(f"<tr><td>{r}</td><td>0.{80 + i}</td></tr>" for i, r in enumerate(rows))
                return (
                    f"<table><caption>Table {number}. {caption}</caption>"
                    f"<thead><tr><th>{stub}</th><th>AUROC</th></tr></thead><tbody>{body}</tbody></table>"
                )

            receipt, recs = self._promote_html(
                t,
                root,
                "\n".join(
                    [
                        table(1, "Comparison of AlphaNet with baselines.", "Model", ["AlphaNet", "BaselineNet"]),
                        # Refused, each by one rule only.
                        table(2, "Results for AlphaNet.", "Encoder", ["EncA-9", "EncB-9"]),
                        table(3, "Results for AlphaNet under several settings.", "Setting", ["w/o attention", "Complete"]),
                        table(4, "Results for AlphaNet under several settings.", "Setting", ["No pretraining", "Complete"]),
                        table(5, "Results for AlphaNet by size.", "Size", ["AlphaNet-small", "AlphaNet-large"]),
                        table(6, "Ablation study of AlphaNet.", "Setting", ["Depth four", "Depth eight"]),
                        table(7, "AlphaNet with different backbones.", "Setting", ["First", "Third"]),
                        # Ordinary domain words: read as conditions of AlphaNet.
                        table(8, "Performance of AlphaNet by variant type.", "Variant type", ["SNV", "Indel"]),
                        table(9, "Performance of AlphaNet by consequence.", "Class", ["Missense variant", "Splice region variant"]),
                        table(10, "AUROC of AlphaNet designs with backbone RMSD below two.", "Length", ["Short", "Long"]),
                        table(
                            11,
                            "Performance of AlphaNet on subsets.",
                            "Subset",
                            ["SNVs only", "Coding only", "No family history", "+ strand", "Backbone atoms", "Loss of function"],
                        ),
                        table(12, "Performance of AlphaNet per gene module.", "Gene module", ["Turquoise", "Magenta"]),
                        table(13, "Performance of AlphaNet by component.", "Principal components", ["Ten", "Fifty"]),
                    ]
                ),
            )
            tables = receipt["tables"]
            self.assertEqual(tables[0]["shape"], "systems_in_rows")
            for index, detail in (
                (1, "header ['Encoder'] names a variant, backbone, or ablation axis"),
                (2, "label(s) ['w/o attention'] name variants, backbones, or ablations"),
                (3, "label(s) ['No pretraining'] name variants, backbones, or ablations"),
                (4, "label(s) ['AlphaNet-small', 'AlphaNet-large'] name variants, backbones, or ablations"),
                (5, "the caption describes an ablation, backbone, or variant comparison"),
                (6, "the caption describes an ablation, backbone, or variant comparison"),
            ):
                with self.subTest(table=index + 1):
                    self.assertEqual(tables[index]["shape"], "refused")
                    self.assertTrue(tables[index]["shape_reason"].startswith("row_axis_not_identified"))
                    self.assertIn(detail, tables[index]["shape_reason"])
            for index in range(7, 13):
                with self.subTest(table=index + 1):
                    self.assertEqual(tables[index]["shape"], "conditions_in_rows", tables[index]["shape_reason"])

            by_id = {r["id"]: r for r in recs}

            def system_names(table_label: str) -> set[str]:
                names = set()
                for r in recs:
                    if r["kind"] != "result" or f"{table_label}," not in r["attributes"]["source_locator"] + ",":
                        continue
                    ev_id = next(l["target_id"] for l in r["links"] if l["relation"] == "evaluation")
                    sys_rec = by_id[next(l["target_id"] for l in by_id[ev_id]["links"] if l["relation"] == "system")]
                    names.add(str((sys_rec.get("attributes") or {}).get("reported_name") or sys_rec["name"]))
                return names

            for number in range(2, 8):
                self.assertEqual(system_names(f"Table {number}"), set())
            self.assertEqual(system_names("Table 8"), {"AlphaNet"})
            self.assertEqual(system_names("Table 11"), {"AlphaNet"})

    def test_column_axis_refusals_and_store_names_as_column_headers(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-column-axis-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            models_path = root / "data/entities/models.jsonl"
            models = (
                [json.loads(line) for line in models_path.read_text("utf-8").splitlines() if line.strip()]
                if models_path.is_file()
                else []
            )
            for mid, mname in (("model-storesys-a", "StoreSysA"), ("model-storesys-b", "StoreSysB"), ("model-storesys-c", "StoreSysC")):
                models.append(
                    {"id": mid, "kind": "model", "name": mname, "status": "reviewed", "facets": {}, "links": [], "attributes": {}}
                )
            _write_jsonl(models_path, models)
            _git_commit_all(root, "Add fixture store systems")

            def transposed(number: int, caption: str, columns: list[str], group: str = "") -> str:
                head = "".join(f"<th>{c}</th>" for c in columns)
                if group:
                    header = (
                        f'<tr><th rowspan="2">Metric</th><th colspan="{len(columns)}">{group}</th></tr><tr>{head}</tr>'
                    )
                else:
                    header = f"<tr><th>Metric</th>{head}</tr>"
                rows = "".join(
                    f"<tr><td>{metric}</td>" + "".join(f"<td>0.{60 + 7 * j + i}</td>" for j in range(len(columns))) + "</tr>"
                    for i, metric in enumerate(["AUROC", "MCC"])
                )
                return f"<table><caption>Table {number}. {caption}</caption><thead>{header}</thead><tbody>{rows}</tbody></table>"

            receipt, _ = self._promote_html(
                t,
                root,
                "\n".join(
                    [
                        "<table><caption>Table 1. Comparison of AlphaNet with baselines.</caption>"
                        "<thead><tr><th>Model</th><th>AUROC</th></tr></thead>"
                        "<tbody><tr><td>AlphaNet</td><td>0.91</td></tr><tr><td>BaselineNet</td><td>0.84</td></tr></tbody></table>",
                        transposed(2, "Results for AlphaNet.", ["EncA-9", "EncB-9"], group="Encoder"),
                        transposed(3, "Results for AlphaNet.", ["w/o attention", "No pretraining"]),
                        transposed(4, "Ablation study of AlphaNet.", ["Depth four", "Depth eight"]),
                        transposed(5, "Performance of AlphaNet by variant type.", ["SNV", "Indel"]),
                        transposed(6, "Scores on two cohorts.", ["StoreSysA", "StoreSysB"]),
                        transposed(7, "Scores on five cohorts.", ["StoreSysA", "StoreSysB", "CohortX", "CohortY", "CohortZ"]),
                    ]
                ),
            )
            tables = receipt["tables"]
            for index, detail in (
                (1, "header ['Encoder'] names a variant, backbone, or ablation axis"),
                (2, "name variants, backbones, or ablations"),
                (3, "the caption describes an ablation, backbone, or variant comparison"),
            ):
                with self.subTest(table=index + 1):
                    self.assertEqual(tables[index]["shape"], "refused")
                    self.assertTrue(tables[index]["shape_reason"].startswith("column_axis_not_identified"))
                    self.assertIn(detail, tables[index]["shape_reason"])
            self.assertEqual(tables[4]["shape"], "conditions_in_columns", tables[4]["shape_reason"])
            # Two store names, or a minority of the columns, do not make the columns systems.
            for index in (5, 6):
                with self.subTest(table=index + 1):
                    self.assertEqual(tables[index]["shape"], "refused")
                    self.assertTrue(tables[index]["shape_reason"].startswith("column_axis_not_identified"))

            # A majority of at least three store names does, in a paper that names no other system.
            majority, _ = self._promote_html(
                t,
                root,
                transposed(1, "Scores of three tools.", ["StoreSysA", "StoreSysB", "StoreSysC"]),
                name="majority",
            )
            self.assertEqual(majority["tables"][0]["shape"], "systems_in_columns")
            self.assertIn("3/3 column headers match known systems", majority["tables"][0]["shape_reason"])

    def test_variant_backbone_ablation_row_rules(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-ablation-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            models = [
                json.loads(line)
                for line in (root / "data/entities/models.jsonl").read_text("utf-8").splitlines()
                if line.strip()
            ] if (root / "data/entities/models.jsonl").is_file() else []
            for mid, mname in (("model-alphanet", "AlphaNet"), ("model-backbone-x", "BackboneX"), ("model-backbone-y", "BackboneY")):
                models.append({
                    "id": mid,
                    "kind": "model",
                    "name": mname,
                    "status": "reviewed",
                    "facets": {},
                    "links": [],
                    "attributes": {},
                })
            _write_jsonl(root / "data/entities/models.jsonl", models)
            _git_commit_all(root, "Add fixture models and backbones")

            html_file = t / "ablation.html"
            html_file.write_text(
                """<!doctype html>
<html><body>
<table>
  <caption>Table 1. Comparison of AlphaNet with baselines.</caption>
  <thead><tr><th>Model</th><th>AUROC</th></tr></thead>
  <tbody>
    <tr><td>AlphaNet</td><td>0.91</td></tr>
    <tr><td>BaselineNet</td><td>0.84</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. Backbone comparison for AlphaNet across datasets.</caption>
  <thead><tr><th>Feature extractor</th><th>Dataset</th><th>AUROC</th><th>MCC</th></tr></thead>
  <tbody>
    <tr><td>BackboneX</td><td>DS1</td><td>0.85</td><td>0.52</td></tr>
    <tr><td>BackboneY</td><td>DS1</td><td>0.89</td><td>0.60</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 3. Ablation of AlphaNet components.</caption>
  <thead><tr><th>Component</th><th>AUROC</th></tr></thead>
  <tbody>
    <tr><td>AlphaNet w/o attention</td><td>0.83</td></tr>
    <tr><td>AlphaNet-base</td><td>0.86</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 4. AlphaNet and its ablation variants under a model axis.</caption>
  <thead><tr><th>Model</th><th>AUROC</th></tr></thead>
  <tbody>
    <tr><td>AlphaNet</td><td>0.91</td></tr>
    <tr><td>AlphaNet w/o attention</td><td>0.83</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 5. Performance of AlphaNet on original and adversarial splits.</caption>
  <thead><tr><th>Split</th><th>AUROC</th></tr></thead>
  <tbody>
    <tr><td>Original samples</td><td>0.91</td></tr>
    <tr><td>Adversarial samples</td><td>0.79</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-03")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            shapes = [tb["shape"] for tb in receipt["tables"]]
            self.assertEqual(shapes, ["systems_in_rows", "refused", "refused", "systems_in_rows", "conditions_in_rows"])
            self.assertTrue(receipt["tables"][1]["shape_reason"].startswith("row_axis_not_identified"))
            self.assertTrue(receipt["tables"][2]["shape_reason"].startswith("row_axis_not_identified"))

            recs = [json.loads(line) for line in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            by_id = {r["id"]: r for r in recs}
            res = [r for r in recs if r["kind"] == "result"]

            def _sys_name(result_rec: dict[str, Any]) -> str:
                ev_id = next(l["target_id"] for l in result_rec["links"] if l["relation"] == "evaluation")
                sys_id = next(l["target_id"] for l in by_id[ev_id]["links"] if l["relation"] == "system")
                sys_rec = by_id[sys_id]
                return str((sys_rec.get("attributes") or {}).get("reported_name") or sys_rec["name"])

            t4_names = sorted(_sys_name(r) for r in res if "Table 4" in r["attributes"]["source_locator"])
            self.assertEqual(t4_names, ["AlphaNet", "AlphaNet w/o attention"])
            t5_names = {_sys_name(r) for r in res if "Table 5" in r["attributes"]["source_locator"]}
            self.assertEqual(t5_names, {"AlphaNet"})

    def test_caption_percent_unit_scoping_and_table_guard(self) -> None:
        unit_labels = kb_extract.load_scheme_labels("unit", REPO_ROOT)
        valid_units = kb_promote._load_valid_concepts("unit")
        metric_labels, _ = kb_promote._load_metric_vocab()

        self.assertEqual(
            kb_promote._unit_for_cell(
                metric_key="f1-score",
                numeric_value="93.8",
                printed_value="93.8",
                metric_heading="F1-score (%) performance of different somatic mutation detection methods",
                decided_unit=None,
                unit_labels=unit_labels,
                valid_units=valid_units,
                metric_labels=metric_labels,
                caption_metric_phrase="F1-score",
                is_caption_metric=True,
            ),
            ("percent", None),
        )
        self.assertEqual(
            kb_promote._unit_for_cell(
                metric_key="f1-score",
                numeric_value="0.93",
                printed_value="0.93",
                metric_heading="F1-score on the 5% purity titration",
                decided_unit=None,
                unit_labels=unit_labels,
                valid_units=valid_units,
                metric_labels=metric_labels,
                caption_metric_phrase="F1-score",
                is_caption_metric=True,
            ),
            ("fraction", None),
        )
        self.assertEqual(
            kb_promote._unit_for_cell(
                metric_key="auroc",
                numeric_value="0.91",
                printed_value="0.91",
                metric_heading="AUROC for variants below 1% allele frequency",
                decided_unit=None,
                unit_labels=unit_labels,
                valid_units=valid_units,
                metric_labels=metric_labels,
                caption_metric_phrase="AUROC",
                is_caption_metric=True,
            ),
            ("unitless", None),
        )
        self.assertEqual(
            kb_promote._unit_for_cell(
                metric_key="f1-score",
                numeric_value="0.88",
                printed_value="0.88",
                metric_heading="Accuracy (%) and F1",
                decided_unit=None,
                unit_labels=unit_labels,
                valid_units=valid_units,
                metric_labels=metric_labels,
            ),
            ("fraction", None),
        )
        self.assertEqual(
            kb_promote._unit_for_cell(
                metric_key="perplexity",
                numeric_value="1.5",
                printed_value="1.5",
                metric_heading="CPU time (hours) and maximum memory (GB)",
                decided_unit=None,
                unit_labels=unit_labels,
                valid_units=valid_units,
                metric_labels=metric_labels,
            ),
            ("unitless", None),
        )
        self.assertEqual(
            kb_promote._unit_for_cell(
                metric_key="runtime",
                numeric_value="1.5",
                printed_value="1.5",
                metric_heading="CPU time (hours) and maximum memory (GB)",
                decided_unit=None,
                unit_labels=unit_labels,
                valid_units=valid_units,
                metric_labels=metric_labels,
            ),
            ("hour", None),
        )
        self.assertEqual(
            kb_promote._unit_for_cell(
                metric_key="f1-score",
                numeric_value="91.2",
                printed_value="91.2",
                metric_heading="F1-score (%) performance on Sample+10%WGS",
                decided_unit=None,
                unit_labels=unit_labels,
                valid_units=valid_units,
                metric_labels=metric_labels,
                caption_metric_phrase="F1-score",
                is_caption_metric=True,
            ),
            ("percent", None),
        )

        with tempfile.TemporaryDirectory(prefix="promote-cap-pct-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            html_file = t / "paper.html"
            html_file.write_text(
                """<!doctype html><html><head><title>Caption percent test</title></head><body>
<table>
  <caption>Table 1. Accuracy of models across tumour fractions.</caption>
  <thead><tr><th>Model</th><th>% tumour</th><th>10%WGS</th></tr></thead>
  <tbody>
    <tr><td>ToolA</td><td>0.81</td><td>0.82</td></tr>
    <tr><td>ToolB</td><td>0.79</td><td>0.80</td></tr>
    <tr><td>ToolC</td><td>0.77</td><td>0.78</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. F1-score (%) performance across tools on DREAM3.</caption>
  <thead><tr><th>Model</th><th>SNV</th><th>INDEL</th></tr></thead>
  <tbody>
    <tr><td>ToolA</td><td>0.91</td><td>0.88</td></tr>
    <tr><td>ToolB</td><td>0.85</td><td>0.83</td></tr>
    <tr><td>ToolC</td><td>0.82</td><td>0.79</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-04")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            t0, t1 = receipt["tables"]
            self.assertEqual(t0["shape"], "systems_in_rows")
            self.assertEqual(t0["totals"]["kept"], 6)
            self.assertEqual(t1["shape"], "refused")
            self.assertIn("caption_percent_values_at_most_one", t1["shape_reason"])
            recs = [json.loads(l) for l in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            t0_results = [r for r in recs if r["kind"] == "result"]
            self.assertEqual(len(t0_results), 6)
            self.assertTrue(all(r["attributes"]["unit"] == "fraction" for r in t0_results))

    def test_multi_stub_systems_in_columns_group_leaf_and_guards(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-multi-stub-sys-cols-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            existing_models = [
                json.loads(line)
                for line in (root / "data/entities/models.jsonl").read_text("utf-8").splitlines()
                if line.strip()
            ] if (root / "data/entities/models.jsonl").is_file() else []
            for name in ("VarDict", "DRAGEN", "MuTect2", "Lancet", "Borzoi", "NeuSomatic-S"):
                existing_models.append({
                    "id": f"model-{name.lower()}",
                    "kind": "model",
                    "name": name,
                    "status": "reviewed",
                    "facets": {},
                    "links": [],
                    "attributes": {},
                })
            _write_jsonl(root / "data/entities/models.jsonl", existing_models)
            shared_proto_id = "proto-shared-somatic-eval"
            _write_jsonl(
                root / "data/entities/protocols.jsonl",
                [
                    {
                        "id": shared_proto_id,
                        "kind": "protocol",
                        "name": "Shared somatic mutation calling protocol",
                        "description": "Shared evaluation protocol across SNV and INDEL tables.",
                        "status": "reviewed",
                        "facets": {},
                        "links": [{"relation": "task", "target_id": "task-fixture"}],
                        "attributes": {},
                    }
                ],
            )
            _git_commit_all(root, "Add models and shared protocol for multi-stub systems_in_columns")

            # 1) Multi-stub (Tumor, Normal) with fill-down and two-level group header (NeuSomatic-S DREAM3),
            #    plus one stub=system refusal, one stub=metric/AlphaGenome refusal,
            #    one blank header row refusal, one shifted header row refusal,
            #    and one duplicate condition refusal.
            html_file = t / "multi_stub.html"
            html_file.write_text(
                """<!doctype html><html><body>
<table>
  <caption>Table 1. F1-score (%) performance across callers on WGS pairs (SNVs).</caption>
  <thead>
    <tr><th></th><th></th><th></th><th></th><th colspan="2">NeuSomatic-S</th></tr>
    <tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>DREAM3</th><th>SEQC</th></tr>
  </thead>
  <tbody>
    <tr><td>SampleA</td><td>Norm1</td><td>81.2</td><td>92.1</td><td>94.5</td><td>95.0</td></tr>
    <tr><td></td><td>Norm2</td><td>80.0</td><td>91.0</td><td>93.0</td><td>94.1</td></tr>
    <tr><td>Average</td><td></td><td>80.6</td><td>91.5</td><td>93.7</td><td>94.5</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. F1-score (%) performance across callers when stub has a system.</caption>
  <thead>
    <tr><th>Cohort</th><th>Type</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr>
  </thead>
  <tbody>
    <tr><td>Coh1</td><td>Lancet</td><td>80.1</td><td>90.2</td><td>91.3</td></tr>
    <tr><td>Coh2</td><td>GCN</td><td>79.1</td><td>89.2</td><td>90.3</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 3. F1-score (%) performance with AlphaGenome metric column in stub position 1.</caption>
  <thead>
    <tr><th>Benchmark</th><th>Score</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr>
  </thead>
  <tbody>
    <tr><td>B1</td><td>AUROC</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
    <tr><td>B2</td><td>Borzoi</td><td>80.5</td><td>90.5</td><td>91.5</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 4. F1-score (%) performance with a blank header row.</caption>
  <thead>
    <tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr>
    <tr><th></th><th></th><th></th><th></th><th></th></tr>
  </thead>
  <tbody>
    <tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
    <tr><td>S2</td><td>N2</td><td>82.0</td><td>92.0</td><td>93.0</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 5. F1-score (%) performance with a shifted header row.</caption>
  <thead>
    <tr><th></th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th><th></th></tr>
  </thead>
  <tbody>
    <tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
    <tr><td>S2</td><td>N2</td><td>82.0</td><td>92.0</td><td>93.0</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 6. F1-score (%) performance with duplicate conditions after fill-down.</caption>
  <thead>
    <tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr>
  </thead>
  <tbody>
    <tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
    <tr><td></td><td>N1</td><td>71.0</td><td>81.0</td><td>82.0</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 7. F1-score (%) performance with inline SNV and INDEL banners.</caption>
  <thead>
    <tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr>
  </thead>
  <tbody>
    <tr><td colspan="5">SNVs</td></tr>
    <tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
    <tr><td colspan="5">INDELs</td></tr>
    <tr><td>S1</td><td>N1</td><td>61.0</td><td>71.0</td><td>72.0</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            ing_dir = t / "ing"
            kb_ingest.ingest(str(html_file), out_dir=ing_dir, root=root, date_str="2026-12-04")
            receipt = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            tbls = receipt["tables"]
            self.assertEqual([tb["shape"] for tb in tbls], [
                "systems_in_columns",
                "refused",
                "refused",
                "refused",
                "refused",
                "refused",
                "systems_in_columns",
            ])
            # Table 1: 2 data rows * 4 callers = 8 kept, Average row excluded.
            self.assertEqual(tbls[0]["totals"]["kept"], 8)
            # Table 2 (system in stub), Table 3 (AlphaGenome stub): refused as row_axis_not_identified.
            self.assertTrue(tbls[1]["shape_reason"].startswith("row_axis_not_identified"))
            self.assertTrue(tbls[2]["shape_reason"].startswith("row_axis_not_identified"))
            # Table 4 (blank header row), Table 5 (shifted header row): refused as blank_or_shifted_header_row.
            self.assertTrue(tbls[3]["shape_reason"].startswith("blank_or_shifted_header_row"))
            self.assertTrue(tbls[4]["shape_reason"].startswith("blank_or_shifted_header_row"))
            # Table 6 (duplicate filled condition): refused as duplicate_condition_in_table.
            self.assertIn("duplicate_condition_in_table", tbls[5]["shape_reason"])
            # Table 7 (inline SNV & INDEL banners sharing S1/N1): 6 kept without collision.
            self.assertEqual(tbls[6]["totals"]["kept"], 6)

            recs = [json.loads(l) for l in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            by_id = {r["id"]: r for r in recs}
            cfgs = {r["attributes"].get("reported_name") for r in recs if r["kind"] == "configuration"}
            self.assertIn("NeuSomatic-S DREAM3", cfgs)
            self.assertIn("NeuSomatic-S SEQC", cfgs)
            self.assertNotIn("DREAM3", cfgs)
            self.assertNotIn("SEQC", cfgs)

            t1_results = [r for r in recs if r["kind"] == "result" and "Table 1" in r["attributes"]["source_locator"]]
            self.assertEqual(len(t1_results), 8)
            quals_t1 = {r["attributes"].get("metric_qualifier") for r in t1_results}
            self.assertEqual(
                quals_t1,
                {"Tumor: SampleA; Normal: Norm1", "Tumor: SampleA; Normal: Norm2"},
            )
            for r in t1_results:
                self.assertEqual(r["attributes"]["metric"], "f1-score")
                self.assertEqual(r["attributes"]["unit"], "percent")
                ev = by_id[next(l["target_id"] for l in r["links"] if l["relation"] == "evaluation")]
                cfg = by_id[next(l["target_id"] for l in ev["links"] if l["relation"] == "system")]
                # Group header must not leak into condition/protocol name.
                self.assertNotIn("NeuSomatic-S", r["attributes"].get("metric_qualifier") or "")
                if "DREAM3" in r["attributes"]["source_locator"]:
                    self.assertEqual(cfg["attributes"]["reported_name"], "NeuSomatic-S DREAM3")

            t7_quals = {
                r["attributes"].get("metric_qualifier")
                for r in recs
                if r["kind"] == "result" and "Table 7" in r["attributes"]["source_locator"]
            }
            self.assertEqual(
                t7_quals,
                {"SNVs; Tumor: S1; Normal: N1", "INDELs; Tumor: S1; Normal: N1"},
            )

            # 2) Separate tables without caption-based SNV/INDEL guessing:
            #    distinct tables create distinct protocols cleanly when label-stage is off, while forcing
            #    one shared protocol across unsectioned identical-stub tables triggers duplicate_evaluation_metric
            #    (requiring inline section banners to share one protocol).
            sep_html = t / "snv_indel_sep.html"
            sep_html.write_text(
                """<!doctype html><html><body>
<table>
  <caption>Table 1. F1-score (%) performance across callers (SNVs).</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr></thead>
  <tbody><tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr></tbody>
</table>
<table>
  <caption>Table 2. F1-score (%) performance across callers (INDELs).</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr></thead>
  <tbody><tr><td>S1</td><td>N1</td><td>61.0</td><td>71.0</td><td>72.0</td></tr></tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            sep_ing = t / "sep_ing"
            kb_ingest.ingest(str(sep_html), out_dir=sep_ing, root=root, date_str="2026-12-04")
            sep_prom_distinct = kb_promote.promote(
                sep_ing,
                out_dir=t / "sep_prom_distinct",
                root=root,
                use_label_stage=False,
                run_audit=False,
            )
            self.assertEqual([tb["totals"]["kept"] for tb in sep_prom_distinct["tables"]], [3, 3])
            replies_file = t / "replies.json"
            replies_file.write_text(
                json.dumps({
                    "0": {"protocol_id": shared_proto_id, "confidence": 0.99, "reason": "same protocol"},
                    "1": {"protocol_id": shared_proto_id, "confidence": 0.99, "reason": "same protocol"},
                }),
                encoding="utf-8",
            )
            sep_prom = kb_promote.promote(
                sep_ing,
                out_dir=t / "sep_prom",
                root=root,
                use_label_stage=True,
                replies_path=replies_file,
                run_audit=False,
            )
            self.assertEqual([tb["totals"]["kept"] for tb in sep_prom["tables"]], [3, 0])
            sep_excl = [e for tb in sep_prom["tables"] for e in tb["excluded_cells"]]
            self.assertTrue(any("duplicate_evaluation_metric" in e["reason"] for e in sep_excl))

            # 3) Unplaced blank grouped headers: refuse any caption-metric systems_in_columns table
            #    whenever any value-bearing data column has a blank header path.
            unplaced_html = t / "unplaced.html"
            unplaced_html.write_text(
                """<!doctype html><html><body>
<table>
  <caption>Table 1. F1-score (%) performance with one unplaced value-bearing column.</caption>
  <thead>
    <tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th><th></th></tr>
  </thead>
  <tbody>
    <tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td><td>93.0</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. F1-score (%) performance with too many unplaced columns.</caption>
  <thead>
    <tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th></th><th></th><th></th></tr>
  </thead>
  <tbody>
    <tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td><td>93.0</td><td>94.0</td></tr>
  </tbody>
</table>
</body></html>""",
                encoding="utf-8",
            )
            unp_ing = t / "unp_ing"
            kb_ingest.ingest(str(unplaced_html), out_dir=unp_ing, root=root, date_str="2026-12-04")
            unp_prom = kb_promote.promote(unp_ing, out_dir=t / "unp_prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(unp_prom["tables"][0]["shape"], "refused")
            self.assertTrue(unp_prom["tables"][0]["shape_reason"].startswith("blank_or_shifted_header_row"))
            self.assertEqual(unp_prom["tables"][1]["shape"], "refused")

            # 4) PDF derived JATS grids are loaded by _load_table_grids so stub columns come from the real grid.
            pdf_sha = "a" * 64
            derived_dir = root / "kb/agent/cache/pdf-tables-derived"
            derived_dir.mkdir(parents=True, exist_ok=True)
            jats_body = (
                "<article><body><table-wrap><label>Table S2</label>"
                "<caption><p>F1-score (%) performance (SNVs)</p></caption>"
                "<table><thead>"
                "<tr><th></th><th></th><th></th><th></th><th>NeuSomatic-S</th></tr>"
                "<tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>DREAM3</th></tr>"
                "</thead><tbody>"
                "<tr><td>S1</td><td>N1</td><td>80.1</td><td>91.0</td><td>94.2</td></tr>"
                "</tbody></table></table-wrap></body></article>\n"
            )
            (derived_dir / f"{pdf_sha}.v1.claude-haiku-5-5.json").write_text(
                json.dumps(
                    {
                        "pdf_sha256": pdf_sha,
                        "prompt_version": kb_promote.agent_pdf_tables.PROMPT_VERSION,
                        "confirm_version": kb_promote.agent_pdf_tables.CONFIRM_VERSION,
                        "model": "claude-haiku-5-5",
                        "jats": jats_body,
                    }
                ),
                encoding="utf-8",
            )
            fake_pdf_ext = kb_extract.extract_markup_candidates(
                raw_bytes=jats_body.encode("utf-8"),
                copy_kind="jats_xml",
                source_id="src-pdf-fixture",
                obj_sha=pdf_sha,
                root=root,
            )
            pdf_ing = t / "pdf_ing"
            pdf_ing.mkdir()
            pdf_ing_receipt = {
                "schema_version": "1",
                "kb_ingest_version": "1",
                "study_key": "src-pdf-fixture",
                "sources": [
                    {
                        "source_id": "src-pdf-fixture",
                        "source_key": "src-pdf-fixture",
                        "obtained_via": "pdf",
                        "artifact_sha256": pdf_sha,
                        "media_type": "application/pdf",
                        "layer_entries": fake_pdf_ext["layer_entries"],
                    }
                ],
                "refusals": [],
            }
            (pdf_ing / "ingest.json").write_text(json.dumps(pdf_ing_receipt), encoding="utf-8")
            (pdf_ing / "candidates.jsonl").write_text(
                "\n".join(json.dumps(c) for c in fake_pdf_ext["candidates"]) + "\n",
                encoding="utf-8",
            )
            pdf_prom = kb_promote.promote(pdf_ing, out_dir=t / "pdf_prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(pdf_prom["tables"][0]["shape"], "systems_in_columns")
            self.assertEqual(pdf_prom["tables"][0]["totals"]["kept"], 3)
            pdf_recs = [json.loads(l) for l in (t / "pdf_prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            pdf_res = [r for r in pdf_recs if r["kind"] == "result"]
            self.assertTrue(all(r["attributes"].get("metric_qualifier") == "Tumor: S1; Normal: N1" for r in pdf_res))
            pdf_cfgs = {r["attributes"].get("reported_name") for r in pdf_recs if r["kind"] == "configuration"}
            self.assertEqual(pdf_cfgs, {"VarDict", "DRAGEN", "NeuSomatic-S DREAM3"})


def _setup_store_and_ingest_html(
    tmp_dir: Path,
    *,
    html_text: str,
    model_names: list[str],
    source_id: str = "src-fixture",
    ing_name: str = "ing",
) -> tuple[Path, Path]:
    """Create a schema-clean temporary store, extract HTML candidates, and write ingest artifacts without tsx."""
    root = tmp_dir / "store"
    if not (root / ".git").exists():
        _init_temp_git_store(root)
        entities_dir = root / "data" / "entities"
        models_path = entities_dir / "models.jsonl"
        models = (
            [json.loads(l) for l in models_path.read_text("utf-8").splitlines() if l.strip()]
            if models_path.is_file()
            else []
        )
        existing = {m["name"] for m in models}
        for name in model_names:
            if name in existing:
                continue
            slug = kb_promote._normalise_key(name).replace(" ", "-")
            models.append(
                {
                    "id": f"model-{slug}",
                    "kind": "model",
                    "name": name,
                    "description": f"Fixture model {name}.",
                    "status": "discovered",
                    "facets": {},
                    "source_ids": [],
                    "links": [],
                    "attributes": {},
                }
            )
        _write_jsonl(models_path, models)
        sources_path = entities_dir / "sources.jsonl"
        _write_jsonl(
            sources_path,
            [
                {
                    "id": source_id,
                    "kind": "source",
                    "name": "Fixture study",
                    "description": "Fixture source for promotion tests.",
                    "status": "discovered",
                    "facets": {},
                    "source_ids": [],
                    "links": [],
                    "attributes": {"url": "https://example.org/paper", "source_type": "preprint"},
                }
            ],
        )
        _git_commit_all(root, "Seed fixture models and source without tsx")

    raw_bytes = html_text.encode("utf-8")
    obj_sha = hashlib.sha256(raw_bytes).hexdigest()
    gz_path = root / "data" / "archive" / "cache" / obj_sha[:2] / f"{obj_sha}.gz"
    gz_path.parent.mkdir(parents=True, exist_ok=True)
    gz_path.write_bytes(gzip.compress(raw_bytes))

    ext = kb_extract.extract_markup_candidates(
        raw_bytes=raw_bytes,
        copy_kind="html",
        source_id=source_id,
        obj_sha=obj_sha,
        root=root,
    )
    ing_dir = tmp_dir / ing_name
    ing_dir.mkdir(parents=True, exist_ok=True)
    receipt = {
        "schema_version": "1",
        "kb_ingest_version": "1",
        "study_key": "example.org/paper",
        "sources": [
            {
                "source_id": source_id,
                "source_key": "example.org/paper",
                "obtained_via": "html",
                "artifact_sha256": obj_sha,
                "media_type": "text/html",
                "layer_entries": ext["layer_entries"],
            }
        ],
        "refusals": [],
    }
    (ing_dir / "ingest.json").write_text(json.dumps(receipt), encoding="utf-8")
    (ing_dir / "candidates.jsonl").write_text(
        "\n".join(json.dumps(c) for c in ext["candidates"]) + "\n",
        encoding="utf-8",
    )
    return root, ing_dir


class PromoteReviewFixesTests(unittest.TestCase):
    def test_f22_blank_right_stub_resets_and_does_not_inherit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-f22-") as tmp:
            t = Path(tmp)
            root, ing_dir = _setup_store_and_ingest_html(
                t,
                model_names=["VarDict", "DRAGEN", "MuTect2"],
                html_text="""<!doctype html><html><body>
<table>
  <caption>Table 1. F1-score (%) performance by tumour and normal samples.</caption>
  <thead>
    <tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr>
  </thead>
  <tbody>
    <tr><td>Sample1</td><td>NormA</td><td>80.1</td><td>90.1</td><td>91.1</td></tr>
    <tr><td>Sample2</td><td></td><td>81.2</td><td>91.2</td><td>92.2</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            prom = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(prom["tables"][0]["shape"], "systems_in_columns")
            recs = [json.loads(l) for l in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            quals = {r["attributes"].get("metric_qualifier") for r in recs if r["kind"] == "result"}
            self.assertIn("Tumor: Sample1; Normal: NormA", quals)
            self.assertIn("Tumor: Sample2", quals)
            self.assertNotIn("Tumor: Sample2; Normal: NormA", quals)

    def test_f23_condition_group_over_known_system_preserves_reported_name_and_id(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-f23-") as tmp:
            t = Path(tmp)
            root, ing_g = _setup_store_and_ingest_html(
                t,
                model_names=["Evo 2 7B", "ESM-2", "Borzoi"],
                ing_name="ing_g",
                html_text="""<!doctype html><html><head><title>Paper A</title></head><body>
<table>
  <caption>Table 1. F1-score (%) across models.</caption>
  <thead>
    <tr><th></th><th>With LoRA</th><th>Baseline</th><th>Baseline</th></tr>
    <tr><th>Task</th><th>Evo 2 7B</th><th>ESM-2</th><th>Borzoi</th></tr>
  </thead>
  <tbody>
    <tr><td>Splice</td><td>91.5</td><td>89.0</td><td>88.0</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            _, ing_u = _setup_store_and_ingest_html(
                t,
                model_names=["Evo 2 7B", "ESM-2", "Borzoi"],
                ing_name="ing_u",
                html_text="""<!doctype html><html><head><title>Paper A</title></head><body>
<table>
  <caption>Table 1. F1-score (%) across models.</caption>
  <thead>
    <tr><th>Task</th><th>Evo 2 7B</th><th>ESM-2</th><th>Borzoi</th></tr>
  </thead>
  <tbody>
    <tr><td>Splice</td><td>91.5</td><td>89.0</td><td>88.0</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            prom_g = kb_promote.promote(ing_g, out_dir=t / "prom_g", root=root, use_label_stage=False, run_audit=False)
            prom_u = kb_promote.promote(ing_u, out_dir=t / "prom_u", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(prom_g["tables"][0]["shape"], "systems_in_columns")
            self.assertEqual(prom_u["tables"][0]["shape"], "systems_in_columns")
            recs_g = [json.loads(l) for l in (t / "prom_g" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            cfgs_g = {r["attributes"].get("reported_name") for r in recs_g if r["kind"] == "configuration"}
            self.assertEqual(cfgs_g, {"Evo 2 7B", "ESM-2", "Borzoi"})
            self.assertNotIn("With LoRA Evo 2 7B", cfgs_g)
            evo_res_g = next(
                r for r in recs_g if r["kind"] == "result" and "With LoRA" in (r["attributes"].get("metric_qualifier") or "")
            )
            self.assertEqual(evo_res_g["attributes"]["metric_qualifier"], "Task: Splice | With LoRA")
            by_id_g = {r["id"]: r for r in recs_g}
            ev_g = by_id_g[next(l["target_id"] for l in evo_res_g["links"] if l["relation"] == "evaluation")]
            cfg_g = by_id_g[next(l["target_id"] for l in ev_g["links"] if l["relation"] == "system")]
            self.assertEqual(cfg_g["attributes"]["reported_name"], "Evo 2 7B")

    def test_f24_partial_group_header_and_blank_value_column_refusal(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-f24-") as tmp:
            t = Path(tmp)
            root, ing_dir = _setup_store_and_ingest_html(
                t,
                model_names=["VarDict", "DRAGEN", "MuTect2", "Lancet", "NeuSomatic-S DREAM3"],
                html_text="""<!doctype html><html><body>
<table>
  <caption>Table 1. F1-score (%) callers with missing trailing leaf headers.</caption>
  <thead>
    <tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th><th>Lancet</th><th>DREAM3</th><th></th><th></th></tr>
  </thead>
  <tbody>
    <tr><td>S1</td><td>N1</td><td>80.1</td><td>85.2</td><td>86.3</td><td>87.4</td><td>90.1</td><td>91.2</td><td>92.3</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. F1-score (%) callers with valid partial group header and complete leaf headers.</caption>
  <thead>
    <tr><th></th><th></th><th></th><th></th><th colspan="1">NeuSomatic-S</th></tr>
    <tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>DREAM3</th></tr>
  </thead>
  <tbody>
    <tr><td>S1</td><td>N1</td><td>80.1</td><td>85.2</td><td>90.1</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            prom = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(prom["tables"][0]["shape"], "refused")
            self.assertTrue(prom["tables"][0]["shape_reason"].startswith("blank_or_shifted_header_row"))
            self.assertEqual(prom["tables"][1]["shape"], "systems_in_columns")
            self.assertEqual(prom["tables"][1]["totals"]["kept"], 3)

    def test_f25_caption_metric_keeps_header_percent_and_drops_leading_percent_condition(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-f25-") as tmp:
            t = Path(tmp)
            root, ing_dir = _setup_store_and_ingest_html(
                t,
                model_names=["ESM-2", "ProtTrans"],
                html_text="""<!doctype html><html><body>
<table>
  <caption>Table 4. Accuracy of models on benchmark datasets.</caption>
  <thead><tr><th>Model</th><th>SetA (%)</th><th>SetB (%)</th></tr></thead>
  <tbody>
    <tr><td>ESM-2</td><td>85.3</td><td>75.1</td></tr>
    <tr><td>ProtTrans</td><td>86.4</td><td>76.2</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 5. Accuracy of models across tumour purity.</caption>
  <thead><tr><th>Model</th><th>% tumour</th><th>5% tumour</th></tr></thead>
  <tbody>
    <tr><td>ESM-2</td><td>0.85</td><td>0.75</td></tr>
    <tr><td>ProtTrans</td><td>0.86</td><td>0.76</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            prom = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual([tb["shape"] for tb in prom["tables"]], ["systems_in_rows", "systems_in_rows"])
            recs = [json.loads(l) for l in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            t4_units = {r["attributes"]["unit"] for r in recs if r["kind"] == "result" and "Table 4" in r["attributes"]["source_locator"]}
            t5_units = {r["attributes"]["unit"] for r in recs if r["kind"] == "result" and "Table 5" in r["attributes"]["source_locator"]}
            self.assertEqual(t4_units, {"percent"})
            self.assertEqual(t5_units, {"fraction"})

    def test_f26_no_caption_section_leak_and_duplicate_unsectioned_tables_refused(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-f26-") as tmp:
            t = Path(tmp)
            root, ing_dir = _setup_store_and_ingest_html(
                t,
                model_names=["VarDict", "DRAGEN", "MuTect2"],
                html_text="""<!doctype html><html><body>
<table>
  <caption>Table S2. F1-score (%) performance (SNVs).</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr></thead>
  <tbody><tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr></tbody>
</table>
<table>
  <caption>Table S3. F1-score (%) performance.</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr></thead>
  <tbody><tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr></tbody>
</table>
<table>
  <caption>Table S3. F1-score (%) performance.</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr></thead>
  <tbody><tr><td>S1</td><td>N1</td><td>61.0</td><td>71.0</td><td>72.0</td></tr></tbody>
</table>
<table>
  <caption>Table S4. F1-score (%) performance.</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>UnkA</th><th>UnkB</th></tr></thead>
  <tbody>
    <tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td><td>93.0</td></tr>
    <tr><td>S2</td><td>N2</td><td>82.0</td><td>92.0</td><td>93.0</td><td>94.0</td></tr>
  </tbody>
</table>
<table>
  <caption>Table S4. F1-score (%) performance.</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>UnkA</th><th>UnkB</th></tr></thead>
  <tbody>
    <tr><td>S1</td><td>N1</td><td>-</td><td>81.0</td><td>72.0</td><td>73.0</td></tr>
    <tr><td>S2</td><td>N2</td><td>-</td><td>82.0</td><td>73.0</td><td>74.0</td></tr>
  </tbody>
</table>
<table>
  <caption>Table S5. F1-score (%) continuation.</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr></thead>
  <tbody>
    <tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
    <tr><td>S2</td><td>N2</td><td>82.0</td><td>92.0</td><td>93.0</td></tr>
  </tbody>
</table>
<table>
  <caption>Table S5. F1-score (%) continuation.</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr></thead>
  <tbody>
    <tr><td>S3</td><td>N3</td><td>83.0</td><td>93.0</td><td>94.0</td></tr>
    <tr><td>S4</td><td>N4</td><td>84.0</td><td>94.0</td><td>95.0</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            prom = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(prom["tables"][0]["shape"], "systems_in_columns")
            self.assertEqual(prom["tables"][1]["shape"], "refused")
            self.assertEqual(prom["tables"][2]["shape"], "refused")
            self.assertIn("ambiguous_duplicate_table_without_section", prom["tables"][1]["shape_reason"])
            self.assertEqual(prom["tables"][3]["shape"], "refused")
            self.assertIn("ambiguous_duplicate_table_without_section", prom["tables"][3]["shape_reason"])
            self.assertEqual(prom["tables"][4]["shape"], "refused")
            self.assertEqual(prom["tables"][5]["shape"], "systems_in_columns")
            self.assertEqual(prom["tables"][6]["shape"], "systems_in_columns")
            recs = [json.loads(l) for l in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            s2_quals = {
                r["attributes"].get("metric_qualifier")
                for r in recs
                if r["kind"] == "result" and "Table S2" in r["attributes"].get("source_locator", "")
            }
            self.assertEqual(s2_quals, {"Tumor: S1; Normal: N1"})

    def test_f27_stray_single_cell_body_rows_not_promoted_as_section_condition(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-f27-") as tmp:
            t = Path(tmp)
            root, ing_dir = _setup_store_and_ingest_html(
                t,
                model_names=["VarDict", "DRAGEN", "MuTect2"],
                html_text="""<!doctype html><html><body>
<table>
  <caption>Table 1. F1-score (%) performance with stray prose row and unspanned cell.</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr></thead>
  <tbody>
    <tr><td colspan="5">This sentence explains a footnote that ends in a period and is too long to be a banner.</td></tr>
    <tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
    <tr><td>OnlyOneCell</td></tr>
    <tr><td>S2</td><td>N2</td><td>82.0</td><td>92.0</td><td>93.0</td></tr>
  </tbody>
</table>
<table>
  <caption>Table 2. F1-score (%) performance with a single banner only.</caption>
  <thead><tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr></thead>
  <tbody>
    <tr><td colspan="5">Single Section</td></tr>
    <tr><td>S1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            prom = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual([tb["shape"] for tb in prom["tables"]], ["systems_in_columns", "systems_in_columns"])
            recs = [json.loads(l) for l in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            quals = {r["attributes"].get("metric_qualifier") for r in recs if r["kind"] == "result"}
            self.assertEqual(quals, {"Tumor: S1; Normal: N1", "Tumor: S2; Normal: N2"})

    def test_f28_caption_metric_with_condition_group_over_every_system_promotes(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-f28-") as tmp:
            t = Path(tmp)
            root, ing_dir = _setup_store_and_ingest_html(
                t,
                model_names=["Enformer", "Borzoi"],
                html_text="""<!doctype html><html><body>
<table>
  <caption>Table 1. AUROC (%) across evaluation settings.</caption>
  <thead>
    <tr><th></th><th colspan="2">Zero-shot</th><th colspan="2">Fine-tuned</th></tr>
    <tr><th>Dataset</th><th>Enformer</th><th>Borzoi</th><th>Enformer</th><th>Borzoi</th></tr>
  </thead>
  <tbody>
    <tr><td>K562</td><td>81.0</td><td>83.0</td><td>88.0</td><td>90.0</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            prom = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(prom["tables"][0]["shape"], "systems_in_columns")
            self.assertEqual(prom["tables"][0]["totals"]["kept"], 4)
            recs = [json.loads(l) for l in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            cfgs = {r["attributes"].get("reported_name") for r in recs if r["kind"] == "configuration"}
            quals = {r["attributes"].get("metric_qualifier") for r in recs if r["kind"] == "result"}
            self.assertEqual(cfgs, {"Enformer", "Borzoi"})
            self.assertEqual(quals, {"Dataset: K562 | Zero-shot", "Dataset: K562 | Fine-tuned"})
            self.assertEqual(
                kb_promote._column_system_and_cond(["NewModel", "Zero-shot"], frozenset({"newmodel"})),
                ("NewModel", "Zero-shot"),
            )
            self.assertEqual(
                kb_promote._column_system_and_cond(["NewModel", "Zero-shot"], frozenset()),
                (None, ""),
            )

    def test_f23_group_over_unknown_leaf_is_refused_when_nothing_known_names_the_system(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-f23b-") as tmp:
            t = Path(tmp)
            root, ing_dir = _setup_store_and_ingest_html(
                t,
                model_names=["VarDict", "DRAGEN"],
                html_text="""<!doctype html><html><body>
<table>
  <caption>Table 2. F1-score (%) of callers at normal and low coverage.</caption>
  <thead>
    <tr><th></th><th></th><th></th><th>Low coverage</th></tr>
    <tr><th>Sample</th><th>VarDict</th><th>DRAGEN</th><th>NewCaller</th></tr>
  </thead>
  <tbody>
    <tr><td>S1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
    <tr><td>S2</td><td>82.0</td><td>92.0</td><td>93.0</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            prom = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            tbl = prom["tables"][0]
            self.assertEqual(tbl["shape"], "systems_in_columns")
            self.assertEqual(tbl["totals"]["kept"], 4)
            self.assertEqual(
                {e["printed_value"]: e["reason"] for e in tbl["excluded_cells"]},
                {"92.0": "column_system_unresolved", "93.0": "column_system_unresolved"},
            )
            recs = [json.loads(l) for l in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            cfgs = {r["attributes"].get("reported_name") for r in recs if r["kind"] == "configuration"}
            self.assertEqual(cfgs, {"VarDict", "DRAGEN"})

    def test_f27_sentence_between_sections_is_not_a_section_condition(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-f27b-") as tmp:
            t = Path(tmp)
            root, ing_dir = _setup_store_and_ingest_html(
                t,
                model_names=["VarDict", "DRAGEN", "MuTect2"],
                html_text="""<!doctype html><html><body>
<table>
  <caption>Table 4. F1-score (%) of callers per sample.</caption>
  <thead><tr><th>Sample</th><th>VarDict</th><th>DRAGEN</th><th>MuTect2</th></tr></thead>
  <tbody>
    <tr><td colspan="4">Training cohort</td></tr>
    <tr><td>S1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
    <tr><td colspan="4">Values below were recomputed after filtering</td></tr>
    <tr><td>S2</td><td>82.0</td><td>92.0</td><td>93.0</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            prom = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(prom["tables"][0]["shape"], "systems_in_columns")
            recs = [json.loads(l) for l in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            quals = {r["attributes"].get("metric_qualifier") for r in recs if r["kind"] == "result"}
            self.assertEqual(quals, {"Sample: S1", "Sample: S2"})

    def test_promoted_locators_name_one_cell_under_sections_and_column_groups(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-locator-") as tmp:
            t = Path(tmp)
            root, ing_dir = _setup_store_and_ingest_html(
                t,
                model_names=["VarDict", "NeuNet-S Spike", "NeuNet Spike"],
                html_text="""<!doctype html><html><body>
<table>
  <caption>Table 1. F1-score (%) of callers by variant type.</caption>
  <thead>
    <tr><th></th><th></th><th></th><th>NeuNet-S</th><th>NeuNet</th></tr>
    <tr><th>Tumor</th><th>Normal</th><th>VarDict</th><th>Spike</th><th>Spike</th></tr>
  </thead>
  <tbody>
    <tr><td colspan="5">SNVs</td></tr>
    <tr><td>T1</td><td>N1</td><td>81.0</td><td>91.0</td><td>92.0</td></tr>
    <tr><td colspan="5">INDELs</td></tr>
    <tr><td>T1</td><td>N1</td><td>61.0</td><td>71.0</td><td>72.0</td></tr>
  </tbody>
</table>
</body></html>""",
            )
            cands = [json.loads(l) for l in (ing_dir / "candidates.jsonl").read_text("utf-8").splitlines() if l.strip()]
            self.assertEqual({c.get("row_section") for c in cands}, {"SNVs", "INDELs"})
            self.assertEqual({c["row_label_unresolved"] for c in cands}, {None})
            prom = kb_promote.promote(ing_dir, out_dir=t / "prom", root=root, use_label_stage=False, run_audit=False)
            self.assertEqual(prom["tables"][0]["totals"]["kept"], 6)
            recs = [json.loads(l) for l in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if l.strip()]
            results = [r["attributes"] for r in recs if r["kind"] == "result"]
            locators = sorted(a["source_locator"].split(" (layer ")[0] for a in results)
            self.assertEqual(
                locators,
                sorted(
                    f"Table 1, row '{sec} | T1 | N1', column '{col}'"
                    for sec in ("SNVs", "INDELs")
                    for col in ("VarDict", "NeuNet-S | Spike", "NeuNet | Spike")
                ),
            )
            # The section in the locator is the section promotion puts in the condition.
            for a in results:
                self.assertTrue(a["source_locator"].startswith(f"Table 1, row '{a['metric_qualifier'].split(';')[0]} | "))


if __name__ == "__main__":
    unittest.main()

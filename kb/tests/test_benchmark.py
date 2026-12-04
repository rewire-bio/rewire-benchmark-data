"""Unit tests for the paper intake benchmark harness."""
from __future__ import annotations

import copy
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
import unittest

REPO_ROOT = Path(__file__).resolve().parents[2]
KB_DIR = REPO_ROOT / "kb"
BENCH_DIR = KB_DIR / "benchmark"
for p in (str(REPO_ROOT), str(KB_DIR), str(BENCH_DIR)):
    if p not in sys.path:
        sys.path.insert(0, p)

import check as bench_check  # noqa: E402
import common as bench_common  # noqa: E402
import discrepancies as kb_disc  # noqa: E402
import migrate as kb_migrate  # noqa: E402
import paper_pipeline as kb_pp  # noqa: E402
import select_papers as bench_select  # noqa: E402
import stages as bench_stages  # noqa: E402


class TestSelectionAndCommon(unittest.TestCase):
    def test_committed_papers_jsonl_invariants(self) -> None:
        rows = bench_common.load_selected_papers(bench_common.PAPERS_PATH, split="all")
        self.assertEqual(len(rows), 40)
        self.assertEqual(len({r["source_id"] for r in rows}), 40)
        self.assertEqual(len({r["doi"].lower() for r in rows}), 40)

        dev_ids = {r["source_id"] for r in rows if r["split"] == "dev"}
        test_ids = {r["source_id"] for r in rows if r["split"] == "test"}
        self.assertIn("2ome-lm-2025", dev_ids)
        self.assertIn("clape-smb-2024", dev_ids)
        self.assertNotIn("2ome-lm-2025", test_ids)
        self.assertNotIn("clape-smb-2024", test_ids)
        self.assertEqual(len(dev_ids), 20)
        self.assertEqual(len(test_ids), 20)

        for r in rows:
            self.assertGreaterEqual(r["number_of_gold_results"], 10)
            if r["source_id"] not in bench_select.DEV_PINNED_SOURCES:
                self.assertEqual(r["split"], bench_select.split_from_doi(r["doi"]))

    def test_canonical_hash_order_independent(self) -> None:
        a = {"b": 1, "a": {"y": 2, "x": 3}}
        b = {"a": {"x": 3, "y": 2}, "b": 1}
        self.assertEqual(bench_common.sha256_canonical(a), bench_common.sha256_canonical(b))

    def test_detect_fetch_refused_interstitial(self) -> None:
        html_block = b"<html><body><title>Just a moment</title><p>Verifying you are human. Enable JavaScript.</p></body></html>"
        obj = {"origin": "https://pmc.ncbi.nlm.nih.gov/articles/PMC12208618/", "media_type": "text/html"}
        self.assertEqual(bench_common.detect_fetch_refused(obj, html_block), "interstitial_body")

        body_text = " ".join(["benchmark"] * 400)
        real_html = f"<html><body><h1>Results</h1><p>{body_text}</p></body></html>".encode("utf-8")
        obj_real = {"origin": "https://arxiv.org/html/2506.14796v1", "media_type": "text/html"}
        self.assertIsNone(bench_common.detect_fetch_refused(obj_real, real_html))

    def test_strip_study_from_sqlite_preserves_roots(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            db_path = Path(td) / "test.sqlite"
            conn = sqlite3.connect(db_path)
            conn.executescript(
                """
                CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, description TEXT, status TEXT, facets JSON, attribute_order JSON, extra JSON, top_extra JSON);
                CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);
                CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra JSON);
                CREATE TABLE source_study (source_id TEXT, study_id TEXT);
                CREATE TABLE study (id TEXT PRIMARY KEY);
                CREATE TABLE source (id TEXT PRIMARY KEY);
                CREATE TABLE observation (id TEXT PRIMARY KEY);
                CREATE TABLE evaluation (id TEXT PRIMARY KEY);
                CREATE TABLE claim (id TEXT PRIMARY KEY);
                CREATE TABLE system (id TEXT PRIMARY KEY);
                CREATE TABLE assessment (id TEXT PRIMARY KEY);
                CREATE TABLE dataset (id TEXT PRIMARY KEY);
                CREATE TABLE use_case (id TEXT PRIMARY KEY);
                """
            )
            conn.executemany(
                "INSERT INTO record VALUES (?, ?, ?, '', 'source_checked', '{}', '[]', '{}', NULL)",
                [
                    ("src-1", "source", "Paper 1"),
                    ("src-2", "source", "Paper 2"),
                    ("model-1", "model", "Alpha"),
                    ("cfg-1", "configuration", "Alpha-1B"),
                    ("res-1", "result", "R1"),
                    ("res-2", "result", "R2"),
                ],
            )
            conn.executemany(
                "INSERT INTO record_source VALUES (?, 0, ?)",
                [("model-1", "src-1"), ("cfg-1", "src-1"), ("res-1", "src-1"), ("res-2", "src-2")],
            )
            conn.executemany("INSERT INTO source_study VALUES (?, ?)", [("src-1", "st-1"), ("src-2", "st-2")])
            conn.executemany("INSERT INTO study VALUES (?)", [("st-1",), ("st-2",)])
            conn.executemany("INSERT INTO observation VALUES (?)", [("res-1",), ("res-2",)])
            conn.commit()

            removed = bench_common.strip_study_from_sqlite(conn, {"src-1"})
            self.assertIn("res-1", removed)
            self.assertIn("cfg-1", removed)
            self.assertNotIn("model-1", removed)
            self.assertNotIn("res-2", removed)

            rem_ids = {r[0] for r in conn.execute("SELECT id FROM record").fetchall()}
            self.assertIn("model-1", rem_ids)
            self.assertIn("res-2", rem_ids)
            self.assertNotIn("res-1", rem_ids)
            conn.close()


class TestStageScoringAndFaults(unittest.TestCase):
    def test_cell_matching_and_table_tokens(self) -> None:
        store_res = {
            "attributes": {
                "printed_value": "0.850",
                "numeric_value": "0.85",
                "source_locator": "Supplementary Table 3 (sheet 'SupTable3_Scores'), row 2",
                "source_table": "Table S3",
            }
        }
        cand_exact = {
            "anchor": {"label": "", "caption": "Sheet SupTable3_Scores"},
            "source_locator": "sheet 'SupTable3_Scores', row 'Model A', column 'AUROC'",
            "printed_value": "0.850",
            "numeric_value": "0.85",
        }
        cand_equiv = {
            "anchor": {"label": "Table S3", "caption": ""},
            "source_locator": "Table S3, row 'Model A', column 'AUROC'",
            "printed_value": "0.85",
            "numeric_value": "0.85",
        }
        cand_wrong_table = {
            "anchor": {"label": "Table 1", "caption": ""},
            "source_locator": "Table 1, row 'Model A', column 'AUROC'",
            "printed_value": "0.850",
            "numeric_value": "0.85",
        }
        self.assertEqual(bench_stages._cell_match_kind(store_res, cand_exact), "exact_printed")
        self.assertEqual(bench_stages._cell_match_kind(store_res, cand_equiv), "numeric_equivalent")
        self.assertIsNone(bench_stages._cell_match_kind(store_res, cand_wrong_table))

    def test_seeded_fault_injectors_trigger_qc_rules(self) -> None:
        import random

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data/vocab").parent.mkdir(parents=True, exist_ok=True)
            os.symlink(REPO_ROOT / "data/vocab", root / "data/vocab")
            (root / "data/entities").mkdir(parents=True, exist_ok=True)
            (root / "data/evidence/evaluations").mkdir(parents=True, exist_ok=True)
            (root / "data/evidence/results").mkdir(parents=True, exist_ok=True)

            models = [
                {"id": "model-a", "kind": "model", "name": "ModelAlpha", "status": "source_checked", "facets": {}, "source_ids": ["src-1"], "links": [], "attributes": {}},
                {"id": "model-b", "kind": "model", "name": "ModelBeta", "status": "source_checked", "facets": {}, "source_ids": ["src-1"], "links": [], "attributes": {}},
                {"id": "model-c", "kind": "model", "name": "ModelGamma", "status": "source_checked", "facets": {}, "source_ids": ["src-1"], "links": [], "attributes": {}},
            ]
            datasets = [
                {"id": "ds-grim", "kind": "dataset", "name": "CohortSeventyFive", "status": "source_checked", "facets": {}, "source_ids": ["src-1"], "links": [], "attributes": {"n_samples": 75}},
                {"id": "ds-other", "kind": "dataset", "name": "OtherBench", "status": "source_checked", "facets": {}, "source_ids": ["src-2"], "links": [], "attributes": {"n_samples": 120}},
            ]
            sources = [
                {"id": "src-1", "kind": "source", "name": "Study 1", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {"doi": "10.1000/study1"}},
                {"id": "src-2", "kind": "source", "name": "Study 2", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {"doi": "10.1000/study2"}},
                {"id": "src-3", "kind": "source", "name": "Study 3", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {"doi": "10.1000/study3", "evidence_concerns": [{"message": "disputed"}]}},
            ]
            evals = []
            results = []
            triples = [
                ("s1-a1", "model-a", "ds-grim", "src-1", "auroc", "0.810", "source_checked"),
                ("s1-b1", "model-b", "ds-grim", "src-1", "auroc", "0.600", "source_checked"),
                ("s1-c1", "model-c", "ds-grim", "src-1", "auroc", "0.520", "source_checked"),
                ("s1-a2", "model-a", "ds-other", "src-1", "auroc", "0.820", "source_checked"),
                ("s1-b2", "model-b", "ds-other", "src-1", "auroc", "0.590", "source_checked"),
                ("s2-a1", "model-a", "ds-grim", "src-2", "auroc", "0.830", "source_checked"),
                ("s2-b1", "model-b", "ds-grim", "src-2", "auroc", "0.610", "source_checked"),
                ("s2-a2", "model-a", "ds-other", "src-2", "auroc", "0.840", "source_checked"),
                ("s2-b2", "model-b", "ds-other", "src-2", "auroc", "0.580", "source_checked"),
                ("s3-disp", "model-a", "ds-other", "src-3", "accuracy", "0.550", "disputed"),
            ]
            for tag, mod, ds, src, met, val, st in triples:
                eid = f"ev-{tag}"
                evals.append({
                    "id": eid,
                    "kind": "evaluation",
                    "name": f"Eval {tag}",
                    "status": "source_checked",
                    "facets": {},
                    "source_ids": [src],
                    "links": [{"relation": "system", "target_id": mod}, {"relation": "data", "target_id": ds}],
                    "attributes": {"split": "test", "comparison": {"split": "test"}},
                })
                results.append({
                    "id": f"res-{tag}",
                    "kind": "result",
                    "name": f"Res {tag}",
                    "status": st,
                    "facets": {},
                    "source_ids": [src],
                    "links": [{"relation": "evaluation", "target_id": eid}],
                    "attributes": {"metric": met, "metric_direction": "higher", "unit": "fraction", "numeric_value": val, "printed_value": val},
                })

            (root / "data/entities/models.jsonl").write_text("\n".join(json.dumps(r) for r in models) + "\n", encoding="utf-8")
            (root / "data/entities/datasets.jsonl").write_text("\n".join(json.dumps(r) for r in datasets) + "\n", encoding="utf-8")
            (root / "data/entities/sources.jsonl").write_text("\n".join(json.dumps(r) for r in sources) + "\n", encoding="utf-8")
            (root / "data/evidence/evaluations/0.jsonl").write_text("\n".join(json.dumps(r) for r in evals) + "\n", encoding="utf-8")
            (root / "data/evidence/results/0.jsonl").write_text("\n".join(json.dumps(r) for r in results) + "\n", encoding="utf-8")

            db_path = bench_common.build_base_sqlite(root, root / "kb.sqlite")
            conn = sqlite3.connect(db_path)
            try:
                index = kb_pp.KnowledgeBaseIndex(conn, "paper-new-study")
                donors = bench_stages._find_store_donors(index)
                base_batch = [
                    {"id": "cfg-base", "kind": "configuration", "name": "ModelAlpha", "source_ids": ["src-new"], "links": [], "attributes": {"reported_name": "ModelAlpha", "promoted_by": "kb/promote.py"}},
                    {"id": "ds-base", "kind": "dataset_subset", "name": "OtherBench", "source_ids": ["src-new"], "links": [], "attributes": {"promoted_by": "kb/promote.py"}},
                    {"id": "pr-base", "kind": "protocol", "name": "P1", "source_ids": ["src-new"], "links": [], "attributes": {"promoted_by": "kb/promote.py"}},
                    {"id": "ev-base", "kind": "evaluation", "name": "E1", "source_ids": ["src-new"], "links": [{"relation": "system", "target_id": "cfg-base"}, {"relation": "data", "target_id": "ds-base"}, {"relation": "assessment", "target_id": "pr-base"}], "attributes": {"split": "test", "promoted_by": "kb/promote.py"}},
                    {"id": "res-base", "kind": "result", "name": "R1", "source_ids": ["src-new"], "links": [{"relation": "evaluation", "target_id": "ev-base"}], "attributes": {"metric": "auroc", "metric_direction": "higher", "unit": "fraction", "numeric_value": "0.820", "printed_value": "0.820", "promoted_by": "kb/promote.py"}},
                ]
                expected_qc = {
                    "point_outside_ci": "point-outside-ci",
                    "domain_bounds": "domain-bounds",
                    "topk_inverted": "topk-monotonicity",
                    "grim_impossibility": "grim-granularity",
                    "copied_table": "copied-table-provenance",
                    "copied_disputed_row": "stale-or-concerned-compilation",
                    "system_reordering": "cross-study-ordering-conflict",
                    "value_drift_30pct": "cross-study-value-drift",
                }
                rng = random.Random(42)
                for fk, exp_rule in expected_qc.items():
                    mutated = bench_stages._inject_fault(fk, base_batch, index, donors, rng)
                    self.assertIsNotNone(mutated, f"Injector returned None for {fk}")
                    grounded = kb_pp.ground_promoted_batch(mutated, index)
                    rules = {f["rule"] for f in kb_pp.run_paper_qc(grounded, index)}
                    self.assertIn(exp_rule, rules, f"Expected rule {exp_rule} for fault {fk}, got {rules}")
            finally:
                conn.close()

    def test_baseline_check_pass_and_regression(self) -> None:
        base_sc = {
            "schema_version": "intake-benchmark-scorecard@1",
            "set": "all",
            "stages": ["1", "2", "4", "6"],
            "paper_counts": {"total": 40, "dev": 20, "test": 20},
            "scorecard_sha256": "abc",
            "metrics": {
                "stage1": {"overall": {"table_share": 0.6, "candidate_share": 0.5}, "by_stratum": {}},
                "stage2": {"recall_exact_printed": 0.4, "recall_numeric_equivalent": 0.45},
                "stage4": {
                    "implementations": {
                        "decide_configuration": {
                            "pre554_configurations": {"accuracy_among_decisions": 0.9, "abstention_rate": 0.2}
                        },
                        "verify_name_rule": {
                            "default": {"strict": False, "pre554_configurations": {"pass_rate": 0.7}},
                            "strict": {"strict": True, "pre554_configurations": {"pass_rate": 0.6}},
                        },
                    },
                    "wrong_parent_total": 10,
                },
                "stage6": {
                    "hashes_equal_rate": 1.0,
                    "paper_hashes": {"p1": {"tool_agnostic_sha256": "h1", "pipeline_output_sha256": "h2"}},
                },
            },
        }
        baseline = bench_check.build_baseline_document(base_sc)

        # Identical passes
        v_same = bench_check.compare_against_baseline(base_sc, baseline)
        self.assertTrue(v_same["passed"])
        self.assertEqual(v_same["regressions"], [])

        # Regression in repeatability (even small) fails immediately (tol=0.0)
        bad_rep = json.loads(json.dumps(base_sc))
        bad_rep["metrics"]["stage6"]["hashes_equal_rate"] = 0.975
        v_rep = bench_check.compare_against_baseline(bad_rep, baseline)
        self.assertFalse(v_rep["passed"])
        self.assertEqual(v_rep["regressions"][0]["key"], "stage6.hashes_equal_rate")

        # Higher abstention rate above tolerance (+0.01) fails
        bad_abs = json.loads(json.dumps(base_sc))
        bad_abs["metrics"]["stage4"]["implementations"]["decide_configuration"]["pre554_configurations"]["abstention_rate"] = 0.25
        v_abs = bench_check.compare_against_baseline(bad_abs, baseline)
        self.assertFalse(v_abs["passed"])
        self.assertEqual(v_abs["regressions"][0]["key"], "stage4.decide_configuration.pre554_configurations.abstention_rate")

    def test_run_benchmark_smoke_on_mock_repo(self) -> None:
        import gzip
        import run as bench_run

        xml_bytes = (REPO_ROOT / "kb/tests/fixtures/ingest_paper/paper.xml").read_bytes()
        xml_sha = bench_common.sha256_bytes(xml_bytes)
        html_block = b"<html><body><title>Just a moment</title><p>Verifying you are human. Enable JavaScript.</p></body></html>"
        html_sha = bench_common.sha256_bytes(html_block)

        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "repo"
            root.mkdir()
            for rel in ("kb", "prompts", "shared", "scripts", "data/vocab", "data/ontology"):
                if (REPO_ROOT / rel).exists():
                    (root / rel).parent.mkdir(parents=True, exist_ok=True)
                    os.symlink(REPO_ROOT / rel, root / rel)

            (root / "data/entities").mkdir(parents=True, exist_ok=True)
            (root / "data/evidence/evaluations").mkdir(parents=True, exist_ok=True)
            (root / "data/evidence/results").mkdir(parents=True, exist_ok=True)
            (root / "data/archive/objects").mkdir(parents=True, exist_ok=True)

            # Write archive cache objects & manifests
            for sha, raw in ((xml_sha, xml_bytes), (html_sha, html_block)):
                gz_path = root / "data/archive/cache" / sha[:2] / f"{sha}.gz"
                gz_path.parent.mkdir(parents=True, exist_ok=True)
                gz_path.write_bytes(gzip.compress(raw))
            (root / "data/archive/objects/0.jsonl").write_text(
                json.dumps({"sha256": xml_sha, "media_type": "application/xml", "bytes": len(xml_bytes), "source_ids": ["mock-xml"], "mirrors": [], "origin": "https://example.org/p.xml"}) + "\n"
                + json.dumps({"sha256": html_sha, "media_type": "text/html", "bytes": len(html_block), "source_ids": ["mock-403"], "mirrors": [], "origin": "https://pmc.ncbi.nlm.nih.gov/articles/PMC1/"}) + "\n",
                encoding="utf-8",
            )
            (root / "data/entities/sources.jsonl").write_text(
                json.dumps({"id": "mock-xml", "kind": "source", "name": "Mock XML", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {"doi": "10.1000/xml"}}) + "\n"
                + json.dumps({"id": "mock-403", "kind": "source", "name": "Mock 403", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {"doi": "10.1000/h403"}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/entities/configurations.jsonl").write_text(
                json.dumps({"id": "cfg-mock", "kind": "configuration", "name": "SynthDNA-Base", "status": "source_checked", "facets": {}, "source_ids": ["mock-xml"], "links": [], "attributes": {"reported_name": "SynthDNA-Base"}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/entities/datasets.jsonl").write_text("", encoding="utf-8")
            (root / "data/evidence/evaluations/0.jsonl").write_text(
                json.dumps({"id": "ev-mock", "kind": "evaluation", "name": "E1", "status": "source_checked", "facets": {}, "source_ids": ["mock-xml"], "links": [{"relation": "system", "target_id": "cfg-mock"}], "attributes": {"comparison": {"split": "test"}}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/evidence/results/0.jsonl").write_text(
                json.dumps({"id": "res-mock", "kind": "result", "name": "R1", "status": "source_checked", "facets": {}, "source_ids": ["mock-xml"], "links": [{"relation": "evaluation", "target_id": "ev-mock"}], "attributes": {"metric": "auroc", "metric_direction": "higher", "unit": "fraction", "printed_value": "0.912", "numeric_value": "0.912", "source_locator": "Table 1, row 1"}}) + "\n",
                encoding="utf-8",
            )

            papers_path = Path(td) / "papers.jsonl"
            papers_path.write_text(
                json.dumps({"source_id": "mock-xml", "doi": "10.1000/xml", "archive_key": xml_sha, "stratum": "jats_xml", "subtype": "jats_table_grid", "split": "dev", "number_of_gold_results": 1, "mirrors": [], "media_type": "application/xml"}) + "\n"
                + json.dumps({"source_id": "mock-403", "doi": "10.1000/h403", "archive_key": html_sha, "stratum": "html_403", "subtype": "html_interstitial", "split": "test", "number_of_gold_results": 0, "mirrors": [], "media_type": "text/html"}) + "\n",
                encoding="utf-8",
            )
            out_dir = Path(td) / "out"
            sc = bench_run.run_benchmark(root=root, papers_path=papers_path, split="all", stages=["1", "2", "3", "6", "7"], out_dir=out_dir)
            self.assertTrue((out_dir / "scorecard.json").is_file())
            self.assertTrue((out_dir / "scorecard.md").is_file())
            self.assertEqual(sc["metrics"]["stage1"]["overall"]["with_numeric_candidate"], 1)
            self.assertEqual(sc["metrics"]["stage1"]["by_stratum"]["html_403"]["zero_yield_reasons"].get("fetch_refused"), 1)
            self.assertEqual(sc["metrics"]["stage2"]["matched_exact_printed"], 1)
            self.assertEqual(sc["metrics"]["stage6"]["hashes_equal"], 2)
            for st_num in ("1", "2", "3", "6", "7"):
                self.assertTrue((out_dir / f"stage-{st_num}.json").is_file())
            self.assertTrue((out_dir / "papers" / "mock-xml.json").is_file())

    def _build_git_fixture_repo(self, td: str) -> tuple[Path, Path]:
        import gzip
        import subprocess

        xml_bytes = (REPO_ROOT / "kb/tests/fixtures/ingest_paper/paper.xml").read_bytes()
        xml_sha = bench_common.sha256_bytes(xml_bytes)

        root = Path(td) / "repo"
        root.mkdir()
        for rel in ("kb", "prompts", "shared", "scripts", "data/vocab", "data/ontology"):
            if (REPO_ROOT / rel).exists():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                os.symlink(REPO_ROOT / rel, root / rel)
        for rel in ("data/entities", "data/evidence/evaluations", "data/evidence/results", "data/evidence/claims", "data/archive/objects", "data/omics/layers"):
            (root / rel).mkdir(parents=True, exist_ok=True)

        gz_path = root / "data/archive/cache" / xml_sha[:2] / f"{xml_sha}.gz"
        gz_path.parent.mkdir(parents=True, exist_ok=True)
        gz_path.write_bytes(gzip.compress(xml_bytes))
        (root / "data/archive/objects/0.jsonl").write_text(
            json.dumps({"sha256": xml_sha, "media_type": "application/xml", "bytes": len(xml_bytes), "source_ids": ["mock-xml"], "mirrors": [], "origin": "https://example.org/p.xml"}) + "\n",
            encoding="utf-8",
        )
        (root / "data/entities/sources.jsonl").write_text(
            json.dumps({"id": "mock-xml", "kind": "source", "name": "Mock XML", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {"doi": "10.1000/xml"}}) + "\n",
            encoding="utf-8",
        )
        (root / "data/entities/models.jsonl").write_text(
            json.dumps({"id": "model-synthdna", "kind": "model", "name": "SynthDNA", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {"reported_name": "SynthDNA"}}) + "\n",
            encoding="utf-8",
        )
        (root / "data/entities/configurations.jsonl").write_text(
            json.dumps({"id": "cfg-mock", "kind": "configuration", "name": "SynthDNA-Base", "status": "source_checked", "facets": {}, "source_ids": ["mock-xml"], "links": [{"relation": "configuration_of", "target_id": "model-synthdna"}], "attributes": {"reported_name": "SynthDNA-Base"}}) + "\n",
            encoding="utf-8",
        )
        (root / "data/entities/datasets.jsonl").write_text("", encoding="utf-8")
        (root / "data/evidence/evaluations/0.jsonl").write_text(
            json.dumps({"id": "ev-mock", "kind": "evaluation", "name": "E1", "status": "source_checked", "facets": {}, "source_ids": ["mock-xml"], "links": [{"relation": "system", "target_id": "cfg-mock"}], "attributes": {"comparison": {"split": "test"}}}) + "\n",
            encoding="utf-8",
        )
        (root / "data/evidence/results/0.jsonl").write_text(
            json.dumps({"id": "res-mock", "kind": "result", "name": "R1", "status": "source_checked", "facets": {}, "source_ids": ["mock-xml"], "links": [{"relation": "evaluation", "target_id": "ev-mock"}], "attributes": {"metric": "auroc", "metric_direction": "higher", "unit": "fraction", "printed_value": "0.912", "numeric_value": "0.912", "source_locator": "Table 1, row 1"}}) + "\n",
            encoding="utf-8",
        )
        (root / ".gitignore").write_text("data/archive/cache/\n__pycache__/\n", encoding="utf-8")

        subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
        subprocess.run(
            ["git", "add", ".gitignore", "kb", "prompts", "shared", "scripts", "data/vocab", "data/ontology", "data/entities", "data/evidence", "data/archive/objects"],
            cwd=str(root),
            check=True,
            capture_output=True,
        )
        subprocess.run(
            ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "seed"],
            cwd=str(root),
            check=True,
            capture_output=True,
        )

        papers_path = Path(td) / "papers.jsonl"
        papers_path.write_text(
            json.dumps({"source_id": "mock-xml", "doi": "10.1000/xml", "archive_key": xml_sha, "stratum": "jats_xml", "subtype": "jats_table_grid", "split": "test", "number_of_gold_results": 1, "mirrors": [], "media_type": "application/xml"}) + "\n",
            encoding="utf-8",
        )
        return root, papers_path

    def test_stage5_discrepancies_and_clean_git_status_on_fixture(self) -> None:
        import subprocess
        import run as bench_run

        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._build_git_fixture_repo(td)
            snap = bench_common.StoreSnapshot.load(root)
            base_db = bench_common.build_base_sqlite(root, Path(td) / "base.sqlite")
            raw_bytes = (REPO_ROOT / "kb/tests/fixtures/ingest_paper/paper.xml").read_bytes()
            res = bench_stages._run_paper_pipeline_isolated(
                root=root,
                base_db_path=base_db,
                snapshot=snap,
                source_id="mock-xml",
                archive_key=bench_common.sha256_bytes(raw_bytes),
                raw_bytes=raw_bytes,
                obj_meta={"media_type": "application/xml"},
                run_dir=Path(td) / "run_iso",
            )
            self.assertTrue(res["source_records"])
            for r in res["source_records"]:
                self.assertIn("id", r)
                self.assertEqual(r["kind"], "source")
            # Must not raise KeyError: 'id' when passing linked_records + source_records.
            directions = bench_stages.kb_disc.default_directions(REPO_ROOT / "data/vocab/metric.ttl")
            rules = bench_stages.kb_disc.load_rules(REPO_ROOT)
            hits = bench_stages._run_discrepancies_with_records(
                root=root,
                work_dir=res["work_dir"],
                db_path=res["db_path"],
                records=res["linked_records"] + res["source_records"],
                paper_source_ids=set(res["ingest_source_ids"]) | {"mock-xml"},
                directions=directions,
                rules=rules,
            )
            self.assertIsInstance(hits, list)

            out_dir = Path(td) / "bench_out"
            sc = bench_run.run_benchmark(
                root=root,
                papers_path=papers_path,
                split="all",
                stages=["1", "2", "3", "5", "6", "7"],
                out_dir=out_dir,
            )
            self.assertEqual(sc["failed_stages"], [])
            self.assertEqual(sc["metrics"]["stage5"]["seeded_faults"]["clean_test_papers"], ["mock-xml"])
            self.assertGreater(sc["metrics"]["stage5"]["seeded_faults"]["total_injected"], 0)
            self.assertTrue((out_dir / "stage-5.json").is_file())
            self.assertTrue((out_dir / "samples" / "qc_false_alarms.jsonl").is_file())
            status_out = subprocess.check_output(["git", "status", "--porcelain"], cwd=str(root), text=True)
            self.assertEqual(status_out.strip(), "", f"Expected clean git status, got:\n{status_out}")

    def test_stage4_decide_configuration_and_verifier_strengths(self) -> None:
        import ground as kb_ground

        records_by_id = {
            "model-synth": {
                "id": "model-synth",
                "kind": "model",
                "name": "SynthDNA",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"reported_name": "SynthDNA"},
            },
            "cfg-exact": {
                "id": "cfg-exact",
                "kind": "configuration",
                "name": "SynthDNA",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"reported_name": "SynthDNA"},
            },
            "cfg-adapt": {
                "id": "cfg-adapt",
                "kind": "configuration",
                "name": "SynthDNA (fine-tuned)",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"reported_name": "SynthDNA (fine-tuned)"},
            },
        }
        store = kb_ground.build_store_index({"model-synth": records_by_id["model-synth"]})
        cases = [
            {
                "dataset": "pre554_configurations",
                "case_id": "cfg-exact",
                "reported_name": "SynthDNA",
                "gold_parent_id": "model-synth",
                "gold_root_id": "model-synth",
                "gold_root_name": "SynthDNA",
                "stripped_record": records_by_id["cfg-exact"],
            },
            {
                "dataset": "pre554_configurations",
                "case_id": "cfg-adapt",
                "reported_name": "SynthDNA (fine-tuned)",
                "gold_parent_id": "model-synth",
                "gold_root_id": "model-synth",
                "gold_root_name": "SynthDNA",
                "stripped_record": records_by_id["cfg-adapt"],
            },
        ]
        dc_sum, wrong = bench_stages._score_decide_configuration(cases, store)
        self.assertEqual(dc_sum["correct_parent"], 1)
        self.assertEqual(dc_sum["abstained"], 1)
        self.assertEqual(wrong, [])

        vr_def, _ = bench_stages._score_verifier_name_rule(cases, records_by_id, strict=False)
        vr_str, _ = bench_stages._score_verifier_name_rule(cases, records_by_id, strict=True)
        self.assertEqual(vr_def["matched"], 2)
        self.assertEqual(vr_str["matched"], 1)
        self.assertEqual(vr_str["rejected"], 1)

    def test_stage_failure_resilience_and_resume(self) -> None:
        from unittest import mock
        import run as bench_run

        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._build_git_fixture_repo(td)
            out_dir = Path(td) / "out_resume"

            def boom(**_kwargs):
                raise RuntimeError("synthetic stage4 crash")

            with mock.patch.object(bench_run, "run_stage4_grounding", side_effect=boom):
                sc1 = bench_run.run_benchmark(
                    root=root,
                    papers_path=papers_path,
                    split="all",
                    stages=["1", "4", "6", "7"],
                    out_dir=out_dir,
                )

            self.assertEqual(sc1["failed_stages"], ["stage4"])
            self.assertEqual(sc1["stage_status"]["stage4"]["status"], "failed")
            self.assertIn("synthetic stage4 crash", sc1["stage_status"]["stage4"]["error"]["message"])
            self.assertEqual(sc1["stage_status"]["stage1"]["status"], "ok")
            self.assertEqual(sc1["stage_status"]["stage6"]["status"], "ok")
            self.assertTrue((out_dir / "stage-4.json").is_file())
            self.assertTrue((out_dir / "scorecard.json").is_file())

            fake_s4 = {
                "stage4": {
                    "implementations": {
                        "decide_configuration": {
                            "pre554_configurations": {"total": 1, "correct_parent": 1, "wrong_parent": 0, "abstained": 0, "decisions": 1, "accuracy_among_decisions": 1.0, "abstention_rate": 0.0},
                            "curation_grounding": {"total": 0, "correct_parent": 0, "wrong_parent": 0, "abstained": 0, "decisions": 0, "accuracy_among_decisions": 0.0, "abstention_rate": 0.0},
                        },
                        "verify_name_rule": {
                            "default": {"strict": False, "pre554_configurations": {"total": 1, "matched": 1, "rejected": 0, "pass_rate": 1.0}, "curation_grounding": {"total": 0, "matched": 0, "rejected": 0, "pass_rate": 0.0}},
                            "strict": {"strict": True, "pre554_configurations": {"total": 1, "matched": 1, "rejected": 0, "pass_rate": 1.0}, "curation_grounding": {"total": 0, "matched": 0, "rejected": 0, "pass_rate": 0.0}},
                        },
                    },
                    "wrong_parent_total": 0,
                },
                "wrong_parents": [],
            }
            with mock.patch.object(bench_run, "run_stage4_grounding", return_value=fake_s4), mock.patch.object(
                bench_run, "run_papers_stages_1_2_3_6_7", side_effect=AssertionError("should be skipped by --resume")
            ):
                sc2 = bench_run.run_benchmark(
                    root=root,
                    papers_path=papers_path,
                    split="all",
                    stages=["1", "4", "6", "7"],
                    out_dir=out_dir,
                    resume=True,
                )
            self.assertEqual(sc2["failed_stages"], [])
            self.assertTrue(sc2["stage_status"]["stage1"].get("resumed"))
            self.assertFalse(sc2["stage_status"]["stage4"].get("resumed", False))

    def test_fast_index_and_disc_graph_parity(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, _ = self._build_git_fixture_repo(td)
            # Add a second study with dataset, protocol, use_case, claim, and observation so fast caches exercise all paths.
            (root / "data/entities/sources.jsonl").write_text(
                (root / "data/entities/sources.jsonl").read_text(encoding="utf-8")
                + json.dumps({"id": "donor-src", "kind": "source", "name": "Donor", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {"doi": "10.1000/donor"}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/entities/datasets.jsonl").write_text(
                json.dumps({"id": "ds-1", "kind": "dataset", "name": "BenchDS", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {"sample_size": 100}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/entities/protocols.jsonl").write_text(
                json.dumps({"id": "pr-1", "kind": "protocol", "name": "Prot1", "status": "source_checked", "facets": {}, "source_ids": [], "links": [{"relation": "evaluates_task", "target_id": "task-1"}], "attributes": {}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/entities/tasks.jsonl").write_text(
                json.dumps({"id": "task-1", "kind": "task", "name": "Task1", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/entities/use_cases.jsonl").write_text(
                json.dumps({"id": "uc-1", "kind": "use_case", "name": "UC1", "status": "source_checked", "facets": {}, "source_ids": [], "links": [{"relation": "assessed_by", "target_id": "pr-1"}], "attributes": {}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/entities/configurations.jsonl").write_text(
                (root / "data/entities/configurations.jsonl").read_text(encoding="utf-8")
                + json.dumps({"id": "cfg-donor", "kind": "configuration", "name": "SynthDNA-Donor", "status": "source_checked", "facets": {}, "source_ids": ["donor-src"], "links": [{"relation": "configuration_of", "target_id": "model-synthdna"}], "attributes": {"reported_name": "SynthDNA"}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/evidence/evaluations/0.jsonl").write_text(
                (root / "data/evidence/evaluations/0.jsonl").read_text(encoding="utf-8")
                + json.dumps({"id": "ev-donor", "kind": "evaluation", "name": "EDonor", "status": "source_checked", "facets": {}, "source_ids": ["donor-src"], "links": [{"relation": "system", "target_id": "cfg-donor"}, {"relation": "data", "target_id": "ds-1"}, {"relation": "assessment", "target_id": "pr-1"}], "attributes": {"comparison": {"split": "test"}}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/evidence/results/0.jsonl").write_text(
                (root / "data/evidence/results/0.jsonl").read_text(encoding="utf-8")
                + json.dumps({"id": "res-donor", "kind": "result", "name": "RDonor", "status": "source_checked", "facets": {}, "source_ids": ["donor-src"], "links": [{"relation": "evaluation", "target_id": "ev-donor"}], "attributes": {"metric": "auroc", "metric_direction": "higher", "unit": "fraction", "printed_value": "0.850", "numeric_value": "0.850"}}) + "\n",
                encoding="utf-8",
            )

            snap = bench_common.StoreSnapshot.load(root)
            base_db = bench_common.build_base_sqlite(root, Path(td) / "base.sqlite")
            raw_bytes = (REPO_ROOT / "kb/tests/fixtures/ingest_paper/paper.xml").read_bytes()
            sha = bench_common.sha256_bytes(raw_bytes)
            objs, _ = bench_common.load_archive_index(root)
            res = bench_stages._run_paper_pipeline_isolated(
                root=root,
                base_db_path=base_db,
                snapshot=snap,
                source_id="mock-xml",
                archive_key=sha,
                raw_bytes=raw_bytes,
                obj_meta=objs[sha],
                run_dir=Path(td) / "iso_ref",
            )

            # Reference stripped SQLite & KnowledgeBaseIndex
            ref_db = Path(td) / "ref.sqlite"
            import shutil
            import sqlite3
            shutil.copyfile(base_db, ref_db)
            ref_conn = sqlite3.connect(ref_db)
            try:
                removed_ids = bench_common.strip_study_from_sqlite(ref_conn, {"mock-xml"})
                ref_idx = bench_stages.kb_pp.KnowledgeBaseIndex(ref_conn, "mock-xml")
            finally:
                ref_conn.close()

            wctx = bench_stages._WorkerContext(
                root=root,
                base_db_path=base_db,
                sources_by_id=snap.sources_by_id,
                objs_by_sha=objs,
                load_disc_cache=True,
            )
            try:
                fast_idx = object.__new__(bench_stages.kb_pp.KnowledgeBaseIndex)
                bench_stages._populate_fast_kb_index(fast_idx, wctx.base_kb_cache, wctx.mem_conn, "mock-xml", removed_ids)

                self.assertEqual(fast_idx.records, ref_idx.records)
                self.assertEqual(dict(fast_idx.links_from), dict(ref_idx.links_from))
                self.assertEqual(fast_idx.aliases, ref_idx.aliases)
                self.assertEqual(dict(fast_idx.record_sources), dict(ref_idx.record_sources))
                self.assertEqual(fast_idx.source_study, ref_idx.source_study)
                self.assertEqual(fast_idx.excluded_eval_ids, ref_idx.excluded_eval_ids)
                self.assertEqual(fast_idx.concerned_target_ids, ref_idx.concerned_target_ids)
                self.assertEqual(dict(fast_idx.use_cases_by_protocol), dict(ref_idx.use_cases_by_protocol))
                self.assertEqual(dict(fast_idx.use_cases_by_target), dict(ref_idx.use_cases_by_target))
                self.assertEqual(fast_idx.store_records, ref_idx.store_records)
                self.assertEqual(set(fast_idx.ground_index.models_by_id), set(ref_idx.ground_index.models_by_id))
                self.assertEqual(dict(fast_idx.dataset_by_squash), dict(ref_idx.dataset_by_squash))
                self.assertEqual(fast_idx.eval_data_canon, ref_idx.eval_data_canon)
                self.assertEqual(fast_idx.eval_task, ref_idx.eval_task)
                self.assertEqual(dict(fast_idx.dataset_tasks), dict(ref_idx.dataset_tasks))
                self.assertEqual(fast_idx.protocol_task, ref_idx.protocol_task)
                self.assertEqual(dict(fast_idx.task_to_use_cases), dict(ref_idx.task_to_use_cases))
                self.assertEqual(sorted(fast_idx.other_obs, key=lambda x: x["id"]), sorted(ref_idx.other_obs, key=lambda x: x["id"]))
                self.assertEqual(dict(fast_idx.other_studies_with_root), dict(ref_idx.other_studies_with_root))

                # Reference Graph vs fast Graph
                clean_recs = bench_stages._dedupe_records_by_id(list(res["linked_records"]) + list(res["source_records"]))
                ref_disc_db = Path(td) / "ref_disc.sqlite"
                shutil.copyfile(ref_db, ref_disc_db)
                prev_cwd = Path.cwd()
                os.chdir(res["work_dir"])
                try:
                    dconn = sqlite3.connect(ref_disc_db)
                    try:
                        bench_stages.kb_promote.insert_records_into_db(
                            dconn,
                            res["work_dir"],
                            clean_recs,
                            paper_source_ids=set(res["ingest_source_ids"]) | {"mock-xml"},
                        )
                        ref_graph = bench_stages.kb_disc.Graph(dconn)
                    finally:
                        dconn.close()
                finally:
                    os.chdir(prev_cwd)

                fast_graph = bench_stages._build_fast_disc_graph(
                    wctx.ensure_disc_cache(),
                    wctx.mem_conn,
                    removed_ids,
                    clean_recs,
                    list(res["source_records"]),
                )
                self.assertEqual(fast_graph.public_ids, ref_graph.public_ids)
                self.assertEqual(fast_graph.kind, ref_graph.kind)
                self.assertEqual(fast_graph.facts, ref_graph.facts)
            finally:
                wctx.close()

    def test_parallel_workers_match_serial_and_clean_status(self) -> None:
        import gzip
        import subprocess
        import run as bench_run

        with tempfile.TemporaryDirectory() as td:
            root, _ = self._build_git_fixture_repo(td)
            xml_bytes = (REPO_ROOT / "kb/tests/fixtures/ingest_paper/paper.xml").read_bytes()
            xml2_bytes = xml_bytes.replace(b"<article-title>", b"<article-title>Variant ")
            sha1 = bench_common.sha256_bytes(xml_bytes)
            sha2 = bench_common.sha256_bytes(xml2_bytes)
            gz2 = root / "data/archive/cache" / sha2[:2] / f"{sha2}.gz"
            gz2.parent.mkdir(parents=True, exist_ok=True)
            gz2.write_bytes(gzip.compress(xml2_bytes))
            (root / "data/archive/objects/0.jsonl").write_text(
                (root / "data/archive/objects/0.jsonl").read_text(encoding="utf-8")
                + json.dumps({"sha256": sha2, "media_type": "application/xml", "bytes": len(xml2_bytes), "source_ids": ["mock-xml-2"], "mirrors": [], "origin": "https://example.org/p2.xml"}) + "\n",
                encoding="utf-8",
            )
            (root / "data/entities/sources.jsonl").write_text(
                (root / "data/entities/sources.jsonl").read_text(encoding="utf-8")
                + json.dumps({"id": "mock-xml-2", "kind": "source", "name": "Mock XML 2", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {"doi": "10.1000/xml2"}}) + "\n",
                encoding="utf-8",
            )
            subprocess.run(["git", "add", "data/entities/sources.jsonl", "data/archive/objects/0.jsonl"], cwd=str(root), check=True, capture_output=True)
            subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "second paper"], cwd=str(root), check=True, capture_output=True)

            papers_path = Path(td) / "papers2.jsonl"
            papers_path.write_text(
                json.dumps({"source_id": "mock-xml", "doi": "10.1000/xml", "archive_key": sha1, "stratum": "jats_xml", "subtype": "jats_table_grid", "split": "test", "number_of_gold_results": 1, "mirrors": [], "media_type": "application/xml"}) + "\n"
                + json.dumps({"source_id": "mock-xml-2", "doi": "10.1000/xml2", "archive_key": sha2, "stratum": "jats_xml", "subtype": "jats_table_grid", "split": "test", "number_of_gold_results": 0, "mirrors": [], "media_type": "application/xml"}) + "\n",
                encoding="utf-8",
            )

            sc1 = bench_run.run_benchmark(
                root=root,
                papers_path=papers_path,
                split="all",
                stages=["1", "2", "3", "5", "6", "7"],
                out_dir=Path(td) / "out_w1",
                workers=1,
            )
            sc2 = bench_run.run_benchmark(
                root=root,
                papers_path=papers_path,
                split="all",
                stages=["1", "2", "3", "5", "6", "7"],
                out_dir=Path(td) / "out_w2",
                workers=2,
            )
            self.assertEqual(sc1["cost"]["workers"], 1)
            self.assertEqual(sc2["cost"]["workers"], 2)
            self.assertEqual(sc1["failed_stages"], [])
            self.assertEqual(sc2["failed_stages"], [])
            self.assertEqual(sc1["metrics"], sc2["metrics"])
            self.assertEqual(sc1["scorecard_sha256"], sc2["scorecard_sha256"])
            status_out = subprocess.check_output(["git", "status", "--porcelain"], cwd=str(root), text=True)
            self.assertEqual(status_out.strip(), "")

    def test_stage4_parallel_workers_match_serial(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            root, _ = self._build_git_fixture_repo(td)
            snap = bench_common.StoreSnapshot.load(root)
            base_db = bench_common.build_base_sqlite(root, Path(td) / "base.sqlite")
            pre_cases = [
                {
                    "dataset": "pre554_configurations",
                    "case_id": f"cfg-p-{i}",
                    "reported_name": "SynthDNA" if i % 2 == 0 else f"UnknownModel-{i}",
                    "gold_parent_id": "model-synthdna",
                    "gold_root_id": "model-synthdna",
                    "gold_root_name": "SynthDNA",
                    "stripped_record": {
                        "id": f"cfg-p-{i}",
                        "kind": "configuration",
                        "name": "SynthDNA" if i % 2 == 0 else f"UnknownModel-{i}",
                        "status": "source_checked",
                        "facets": {},
                        "source_ids": [],
                        "links": [],
                        "attributes": {"reported_name": "SynthDNA" if i % 2 == 0 else f"UnknownModel-{i}"},
                    },
                }
                for i in range(65)
            ]
            fake_gold = {
                "pre554_configurations": pre_cases,
                "curation_grounding": [],
                "pre554_exclusions": {},
                "curation_exclusions": {},
            }
            with mock.patch.object(bench_stages, "build_stage4_gold", return_value=fake_gold):
                s1 = bench_stages.run_stage4_grounding(root=root, base_db_path=base_db, snapshot=snap, scratch_dir=Path(td), workers=1)
                s2 = bench_stages.run_stage4_grounding(root=root, base_db_path=base_db, snapshot=snap, scratch_dir=Path(td), workers=2)
            self.assertEqual(s1["stage4"], s2["stage4"])
            self.assertEqual(s1["wrong_parents"], s2["wrong_parents"])

    def test_render_ts_checks_runner_uses_absolute_root_imports(self) -> None:
        script = bench_stages._render_ts_checks_runner(REPO_ROOT)
        for name in ("cli", "ci_and_topk_sanity", "undeclared_compilation", "unmarked_control_winner"):
            target = (REPO_ROOT / "scripts/omics/checks" / name).as_posix()
            self.assertIn(json.dumps(target), script)
            self.assertTrue((REPO_ROOT / "scripts/omics/checks" / f"{name}.ts").is_file())

    def test_committed_baseline_and_adjudication_samples(self) -> None:
        baseline_path = BENCH_DIR / "baseline.json"
        self.assertTrue(baseline_path.is_file())
        doc = json.loads(baseline_path.read_text(encoding="utf-8"))
        self.assertFalse(doc.get("placeholder", False))
        sets = doc.get("sets") or {}
        self.assertIn("all", sets)
        self.assertIn("dev", sets)

        # Partial stage run against dev must fail when baseline stages or metrics are missing.
        dev_partial = {
            "schema_version": sets["dev"]["schema_version"],
            "set": "dev",
            "stages": ["1"],
            "paper_counts": sets["dev"]["paper_counts"],
            "scorecard_sha256": "partial",
            "metrics": {"stage1": sets["dev"]["metrics"]["stage1"]},
        }
        verdict = bench_check.compare_against_baseline(dev_partial, doc)
        self.assertFalse(verdict["passed"])
        self.assertTrue(any(sf["type"] == "missing_stage" for sf in verdict["structural_failures"]))
        self.assertGreater(len(verdict["missing_metrics"]), 0)

        test_sids = {
            p["source_id"]
            for p in bench_common.load_selected_papers(bench_common.PAPERS_PATH, split="test")
        }
        adj_dir = BENCH_DIR / "adjudication"
        for fname in (
            "precision_cells.jsonl",
            "attachment_disagreements.jsonl",
            "grounding_wrong_parents.jsonl",
            "qc_false_alarms.jsonl",
        ):
            fpath = adj_dir / fname
            self.assertTrue(fpath.is_file(), f"Missing adjudication file {fname}")
            for raw in fpath.read_text(encoding="utf-8").splitlines():
                if not raw.strip():
                    continue
                row = json.loads(raw)
                self.assertNotEqual(row.get("split"), "test", f"Test-split row leaked into {fname}")
                self.assertNotIn(row.get("source_id"), test_sids, f"Test paper leaked into {fname}")
                if "table_text" in row:
                    self.assertTrue(row.get("open_access"), f"Non-open-access table_text leaked into {fname}")


class TestRound3Measurements(unittest.TestCase):
    def test_stage2_pairing_position_unique_ambiguous_and_locators(self) -> None:
        # Swapped identical values in the same table pair strictly by position, never cross-wiring.
        gold = [
            {
                "id": "g-r1",
                "attributes": {
                    "source_table": "Table 1",
                    "source_locator": "Table 1, row 'Model A', column 'AUROC'",
                    "printed_value": "0.85",
                    "numeric_value": 0.85,
                },
            },
            {
                "id": "g-r2",
                "attributes": {
                    "source_table": "Table 1",
                    "source_locator": "Table 1, row 'Model B', column 'AUROC'",
                    "printed_value": "0.85",
                    "numeric_value": 0.85,
                },
            },
            # Position absent on candidate side and value unique in table yields unique_value_matched.
            {
                "id": "g-uniq",
                "attributes": {
                    "source_table": "Table 1",
                    "source_locator": "Table 1, row 'Model C', column 'AUROC'",
                    "printed_value": "0.91",
                    "numeric_value": 0.91,
                },
            },
            # Position absent and value duplicated in same table counts as ambiguous (not recall).
            {
                "id": "g-amb1",
                "attributes": {
                    "source_table": "Table 2",
                    "source_locator": "Table 2, value in abstract",
                    "printed_value": "0.70",
                    "numeric_value": 0.70,
                },
            },
            {
                "id": "g-amb2",
                "attributes": {
                    "source_table": "Table 2",
                    "source_locator": "Table 2, value in footnote",
                    "printed_value": "0.70",
                    "numeric_value": 0.70,
                },
            },
            # Spreadsheet locator forms: fig2hi!K7, S1 Table cell B5, and SuppS2 with mean D38.
            {
                "id": "g-fig2hi",
                "attributes": {
                    "source_table": "",
                    "source_locator": "fig2hi!K7",
                    "printed_value": "0.62",
                    "numeric_value": 0.62,
                },
            },
            {
                "id": "g-s1cell",
                "attributes": {
                    "source_table": "",
                    "source_locator": "S1 Table cell B5",
                    "printed_value": "0.73",
                    "numeric_value": 0.73,
                },
            },
            {
                "id": "g-supps2",
                "attributes": {
                    "source_table": "",
                    "source_locator": "SuppS2 Sheet1!A38:E38 (mean D38, SD E38)",
                    "printed_value": "0.88",
                    "numeric_value": 0.88,
                },
            },
            # Unparsed prose/figure locator reported separately.
            {
                "id": "g-unparsed",
                "attributes": {
                    "source_table": "",
                    "source_locator": "Figure 3B",
                    "printed_value": "0.55",
                    "numeric_value": 0.55,
                },
            },
        ]
        cands = [
            # Table 1 candidates in reverse order with wrong order if unpositioned, but row+col fixes pairing.
            {
                "source_locator": "Table 1, row 'Model B', column 'AUROC'",
                "anchor": {"label": "Table 1", "table_index": 0},
                "row_label": "Model B",
                "column_header": ["AUROC"],
                "printed_value": "0.85",
                "numeric_value": 0.85,
            },
            {
                "source_locator": "Table 1, row 'Model A', column 'AUROC'",
                "anchor": {"label": "Table 1", "table_index": 0},
                "row_label": "Model A",
                "column_header": ["AUROC"],
                "printed_value": "0.85",
                "numeric_value": 0.85,
            },
            {
                "source_locator": "Table 1",
                "anchor": {"label": "Table 1", "table_index": 0},
                "printed_value": "0.91",
                "numeric_value": 0.91,
            },
            {
                "source_locator": "Table 2",
                "anchor": {"label": "Table 2", "table_index": 1},
                "printed_value": "0.70",
                "numeric_value": 0.70,
            },
            {
                "source_locator": "Sheet 'fig2hi', cell K7",
                "anchor": {"label": "fig2hi", "table_index": 2},
                "position": {"sheet": "fig2hi", "cell": "K7"},
                "printed_value": "0.62",
                "numeric_value": 0.62,
            },
            {
                "source_locator": "Sheet 'Sheet1', cell B5",
                "anchor": {"label": "Supplementary Table S1", "table_index": 3},
                "position": {"sheet": "Sheet1", "cell": "B5"},
                "printed_value": "0.73",
                "numeric_value": 0.73,
            },
            {
                "source_locator": "Sheet 'Sheet1', cell D38",
                "layer_sha256": "deadbeef1111",
                "anchor": {"label": "Sheet1", "table_index": 4},
                "position": {"sheet": "Sheet1", "cell": "D38"},
                "printed_value": "0.88",
                "numeric_value": 0.88,
            },
            {
                "source_locator": "Sheet 'Sheet1', cell D38",
                "layer_sha256": "deadbeef2222",
                "anchor": {"label": "Sheet1", "table_index": 5},
                "position": {"sheet": "Sheet1", "cell": "D38"},
                "printed_value": "0.88",
                "numeric_value": 0.88,
            },
        ]
        res = bench_stages._pair_paper_cells(
            gold,
            cands,
            container_by_layer_sha={"deadbeef1111": "SuppS2.xlsx", "deadbeef2222": "SuppS4.xlsx"},
        )
        matched_map = {s["id"]: (c, kind, basis) for s, c, kind, basis in res["matches"]}
        self.assertEqual(matched_map["g-r1"][0]["row_label"], "Model A")
        self.assertEqual(matched_map["g-r1"][2], "position_matched")
        self.assertEqual(matched_map["g-r2"][0]["row_label"], "Model B")
        self.assertEqual(matched_map["g-r2"][2], "position_matched")
        self.assertEqual(matched_map["g-uniq"][2], "unique_value")
        self.assertEqual(matched_map["g-fig2hi"][0]["position"]["sheet"], "fig2hi")
        self.assertEqual(matched_map["g-s1cell"][2], "position_matched")
        self.assertEqual(matched_map["g-supps2"][0]["layer_sha256"], "deadbeef1111")
        self.assertEqual(res["position_matched"], 5)
        self.assertEqual(res["unique_value_matched"], 1)
        self.assertEqual(res["ambiguous"], 2)
        self.assertEqual(len(res["unparsed_locators"]), 1)
        self.assertEqual(res["unparsed_locators"][0]["form"], "figure_or_panel")

    def test_open_access_gating_and_dev_adjudication_export(self) -> None:
        import run as bench_run

        self.assertTrue(bench_stages._is_open_access_source({"visibility": "public", "archive_tier": "t0-public"}, {}))
        self.assertTrue(bench_stages._is_open_access_source({"visibility": "public", "archive_tier": "t1-public-nc"}, {}))
        self.assertFalse(bench_stages._is_open_access_source({"visibility": "public", "archive_tier": "t3-verbatim-nd-nc"}, {}))
        self.assertFalse(bench_stages._is_open_access_source({"visibility": "restricted", "archive_tier": "t4-private"}, {}))
        self.assertFalse(
            bench_stages._is_open_access_source(
                {"visibility": "public", "archive_tier": "t0-public"},
                {"attributes": {"licence": "Publisher Copyright - All Rights Reserved"}},
            )
        )
        self.assertFalse(
            bench_stages._is_open_access_source(
                {"visibility": "public", "archive_tier": "t0-public"},
                {"attributes": {"licence": "CC-BY-NC-ND-4.0"}},
            )
        )
        self.assertTrue(
            bench_stages._is_open_access_source(
                {"visibility": "public", "archive_tier": "t0-public"},
                {"attributes": {"licence": "CC-BY-4.0 and open data"}},
            )
        )

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            papers = td_path / "papers.jsonl"
            papers.write_text(
                json.dumps({"source_id": "src-dev-oa", "split": "dev"}) + "\n"
                + json.dumps({"source_id": "src-dev-nd", "split": "dev"}) + "\n"
                + json.dumps({"source_id": "src-test", "split": "test"}) + "\n",
                encoding="utf-8",
            )
            src_samples = td_path / "samples"
            src_samples.mkdir()
            (src_samples / "precision_cells.jsonl").write_text(
                json.dumps({"source_id": "src-dev-oa", "split": "dev", "open_access": True, "table_text": "OA text"}) + "\n"
                + json.dumps({"source_id": "src-dev-nd", "split": "dev", "open_access": False, "table_text": "ND secret text"}) + "\n"
                + json.dumps({"source_id": "src-test", "split": "test", "open_access": True, "table_text": "Test leak"}) + "\n",
                encoding="utf-8",
            )
            dest = td_path / "adj_out"
            counts = bench_run.export_dev_adjudication_samples(src_samples, dest, papers_path=papers)
            self.assertEqual(counts["precision_cells.jsonl"], 2)
            out_rows = [json.loads(l) for l in (dest / "precision_cells.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()]
            self.assertEqual([r["source_id"] for r in out_rows], ["src-dev-oa", "src-dev-nd"])
            self.assertEqual(out_rows[0]["table_text"], "OA text")
            self.assertNotIn("table_text", out_rows[1])

    def test_stage4_wrong_parent_classification_and_curation_drop(self) -> None:
        import gold as bench_gold

        records_by_id = {
            "cfg-1": {"id": "cfg-1", "links": [{"relation": "uses_model", "target_id": "m-used"}]},
        }
        vf_parents = {"m-gold-var": {"m-gold-root"}, "m-gold-child": {"m-gold-var"}}
        vf_children = {"m-gold-root": {"m-gold-var"}, "m-gold-var": {"m-gold-child"}}
        case = {
            "case_id": "cfg-1",
            "gold_root_id": "m-gold-root",
            "gold_parent_id": "m-gold-var",
            "stripped_record": records_by_id["cfg-1"],
        }
        self.assertEqual(
            bench_stages._classify_stage4_wrong_parent(case, "m-used", records_by_id, vf_parents, vf_children),
            "uses_model_target",
        )
        self.assertEqual(
            bench_stages._classify_stage4_wrong_parent(case, "m-gold-child", records_by_id, vf_parents, vf_children),
            "variant_or_family_related",
        )
        self.assertEqual(
            bench_stages._classify_stage4_wrong_parent(case, "m-unrelated", records_by_id, vf_parents, vf_children),
            "wrong",
        )

        # build_stage4_gold explicitly drops curation_grounding rather than scoring duplicate configs.
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "data/entities").mkdir(parents=True)
            (root / "data/entities/models.jsonl").write_text(
                json.dumps({"id": "m-gold-root", "kind": "model", "name": "GoldRoot", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {}}) + "\n",
                encoding="utf-8",
            )
            snap = bench_common.StoreSnapshot.load(root)
            cfg_line = json.dumps({
                "id": "cfg-1",
                "kind": "configuration",
                "name": "Cfg 1",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [{"relation": "configuration_of", "target_id": "m-gold-root"}],
                "attributes": {"reported_name": "Cfg 1"},
            }) + "\n"
            with mock.patch("subprocess.check_output", return_value=cfg_line):
                g4 = bench_gold.build_stage4_gold(root=root, snapshot=snap)
            self.assertTrue(g4["curation_grounding_dropped"])
            self.assertNotIn("curation_grounding", g4)
            self.assertTrue(g4["curation_grounding_drop_reason"])
            self.assertEqual(len(g4["pre554_configurations"]), 1)

    def test_stage3_promote_json_drop_reasons(self) -> None:
        promote_json = {
            "tables": [
                {
                    "table_index": 0,
                    "shape": "refused",
                    "shape_reason": "no_metric_axis: 0/6 column metric hits, 0/4 row metric hits",
                    "kept_cells": [],
                    "excluded_cells": [
                        {"candidate_id": "cand-drop-1", "reason": "no_metric_axis: 0/6 column metric hits, 0/4 row metric hits"},
                    ],
                    "already_in_store": [],
                },
                {
                    "table_index": 1,
                    "shape": "wide",
                    "shape_reason": "column_headers_matched_metrics",
                    "kept_cells": [
                        {"candidate_id": "cand-kept-1", "result_id": "res-kept-1"},
                    ],
                    "excluded_cells": [
                        {"candidate_id": "cand-drop-2", "reason": "duplicate_evaluation_metric:auroc"},
                    ],
                    "already_in_store": [
                        {"candidate_id": "cand-ais-1", "existing_id": "res-old-1"},
                    ],
                },
            ]
        }
        drop_cid, shape_tidx, kept_map = bench_stages._index_promote_report(promote_json)
        self.assertEqual(kept_map["res-kept-1"], "cand-kept-1")
        self.assertEqual(bench_stages._drop_reason_bucket(drop_cid["cand-drop-1"]), "no_metric_axis")
        self.assertEqual(bench_stages._drop_reason_bucket(drop_cid["cand-drop-2"]), "duplicate_evaluation_metric")
        self.assertEqual(bench_stages._drop_reason_bucket(drop_cid["cand-ais-1"]), "already_in_store")
        self.assertEqual(shape_tidx[0], "no_metric_axis: 0/6 column metric hits, 0/4 row metric hits")

    def test_stage5_known_findings_classifications_and_isolation(self) -> None:
        import gold as bench_gold

        snap = bench_common.StoreSnapshot.load(REPO_ROOT)
        kf_all = bench_gold.build_stage5_known_findings(REPO_ROOT, snap, split="all")
        kf_dev = bench_gold.build_stage5_known_findings(REPO_ROOT, snap, split="dev")

        # All 64 store evidence_concerns entries must be covered in the committed classification file.
        ec_store_count = sum(
            len((s.get("attributes") or {}).get("evidence_concerns") or [])
            for s in snap.sources_by_id.values()
        )
        self.assertEqual(sum(kf_all["evidence_concerns_classification_counts"].values()), ec_store_count)
        self.assertGreaterEqual(ec_store_count, 64)

        # Discrepancy review targets + negative controls must come from distinct discrepancies.
        neg_sids = {c["source_id"] for c in kf_all["negative_controls"]}
        self.assertGreaterEqual(len(kf_all["negative_controls"]), 17)
        # dev split must skip all test-paper targets and test-paper negative controls.
        dev_target_sids = {c["source_id"] for c in kf_dev["targets"] if c.get("source_id")}
        test_papers = {p["source_id"] for p in bench_common.load_selected_papers(bench_common.PAPERS_PATH, split="test")}
        self.assertEqual(dev_target_sids & test_papers, set())
        self.assertEqual({c["source_id"] for c in kf_dev["negative_controls"]} & test_papers, set())
        self.assertGreater(len(kf_dev["skipped_test_findings"]), 0)
        self.assertFalse(any(t["source_id"] in test_papers for t in kf_all["targets"]) is False)
        self.assertGreater(len(neg_sids), 0)

        # Study isolation test: stripping {sid} removes that paper's study and its companion,
        # while keeping the other study referenced by a discrepancy claim in SQLite.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "iso_repo"
            (root / "data/entities").mkdir(parents=True)
            (root / "data/claims").mkdir(parents=True)
            (root / "data/entities/sources.jsonl").write_text(
                json.dumps({"id": "s-study-a", "kind": "source", "name": "A", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {}}) + "\n"
                + json.dumps({"id": "s-study-b", "kind": "source", "name": "B", "status": "source_checked", "facets": {}, "source_ids": [], "links": [{"relation": "companion_of", "target_id": "s-study-a"}], "attributes": {}}) + "\n"
                + json.dumps({"id": "s-study-c", "kind": "source", "name": "C (other study)", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {}}) + "\n",
                encoding="utf-8",
            )
            (root / "data/entities/models.jsonl").write_text("", encoding="utf-8")
            (root / "data/entities/results.jsonl").write_text(
                json.dumps({"id": "res-a", "kind": "result", "name": "rA", "status": "source_checked", "facets": {}, "source_ids": ["s-study-a"], "links": [], "attributes": {"numeric_value": "0.8"}}) + "\n"
                + json.dumps({"id": "res-b", "kind": "result", "name": "rB", "status": "source_checked", "facets": {}, "source_ids": ["s-study-b"], "links": [], "attributes": {"numeric_value": "0.75"}}) + "\n"
                + json.dumps({"id": "res-c", "kind": "result", "name": "rC", "status": "source_checked", "facets": {}, "source_ids": ["s-study-c"], "links": [], "attributes": {"numeric_value": "0.6"}}) + "\n",
                encoding="utf-8",
            )
            iso_snap = bench_common.StoreSnapshot.load(root)
            base_db = bench_common.build_base_sqlite(root, Path(td) / "base.sqlite")
            raw_bytes = b"<article>hello</article>"
            sha = bench_common.sha256_bytes(raw_bytes)
            _, work_db, removed = bench_stages.prepare_paper_workspace(
                root=root,
                base_db_path=base_db,
                snapshot=iso_snap,
                source_id="s-study-a",
                archive_key=sha,
                raw_bytes=raw_bytes,
                obj_meta={"sha256": sha, "media_type": "application/xml"},
                work_dir=Path(td) / "work_iso",
                strip_sources={"s-study-a"},
            )
            self.assertIn("res-a", removed)
            self.assertIn("res-b", removed)
            self.assertNotIn("res-c", removed)
            conn = sqlite3.connect(str(work_db))
            rem_ids = {r[0] for r in conn.execute("SELECT id FROM record WHERE kind = 'result'").fetchall()}
            conn.close()
            self.assertEqual(rem_ids, {"res-c"})

    def test_stage5_check_and_target_matching(self) -> None:
        run_res = {
            "qc_findings": [
                {"severity": "high", "rule": "domain-bounds", "record_ids": ["res-other"], "summary": "wrong record"},
                {"severity": "high", "rule": "grim-granularity", "record_ids": ["res-target"], "summary": "right check right record"},
            ],
            "disc_hits": [],
            "ts_hits": [],
        }
        p_idx = {
            "res-target": {"kind": "result", "pv": "0.51", "nv": 0.51, "links": ["ev-target"]},
            "res-other": {"kind": "result", "pv": "0.10", "nv": 0.10, "links": []},
        }
        cands = bench_stages._collect_finding_candidates(run_res)
        # Unrelated check on paper must not count for expected check ['domain-bounds'] targeting 'res-target'.
        hits_wrong_rec = [
            f for f in cands
            if (f["check_keys"] & {"domain-bounds"}) and bench_stages._finding_hits_item_target(f, {"res-target"}, ["0.51"], p_idx)
        ]
        self.assertEqual(hits_wrong_rec, [])
        # Expected check hitting the right record counts.
        hits_right = [
            f for f in cands
            if (f["check_keys"] & {"grim-granularity"}) and bench_stages._finding_hits_item_target(f, {"res-target"}, [], p_idx)
        ]
        self.assertEqual(len(hits_right), 1)

    def test_check_vacuous_missing_denominator_cache_and_not_measured(self) -> None:
        from contextlib import redirect_stdout
        import io
        from unittest import mock

        full_sc = {
            "schema_version": "intake-benchmark-scorecard@1",
            "set": "all",
            "stages": ["1", "2", "3", "4", "5", "6"],
            "paper_counts": {"total": 40, "dev": 20, "test": 20},
            "scorecard_sha256": "full1",
            "input_hashes": {"store_sha256": "store_v1", "code_sha256": "code_v1"},
            "metrics": {
                "stage1": {"overall": {"papers": 40, "table_share": 0.6, "candidate_share": 0.5, "cache_missing": 0}, "by_stratum": {}},
                "stage2": {
                    "gold_results_total": 100,
                    "recall_position_matched": 0.2,
                    "recall_unique_value": 0.1,
                    "recall_exact_printed": 0.25,
                    "recall_numeric_equivalent": 0.3,
                    "without_top3_papers": {"gold_results_total": 50, "recall_headline": 0.2},
                },
                "stage3": {
                    "dataset_linked_to_existing": {"linked": 1, "total": 10, "rate": 0.1},
                    "fields": {
                        "split": {"status": "not_measured", "reason": "not measured: the pipeline does not produce this field"},
                        "dataset_or_subset": {"status": "not_measured", "reason": "not measured: the pipeline does not produce this field"},
                        "metric": {"compared": 10, "both_missing": 0, "agreement_all": 0.8, "agreement_populated": 0.8},
                    },
                },
                "stage4": {
                    "implementations": {
                        "decide_configuration": {"pre554_configurations": {"total": 20, "accuracy_among_decisions": 0.9, "abstention_rate": 0.1}},
                        "verify_name_rule": {
                            "default": {"strict": False, "pre554_configurations": {"total": 20, "pass_rate": 0.7}},
                            "strict": {"strict": True, "pre554_configurations": {"total": 20, "pass_rate": 0.6}},
                        },
                    },
                    "wrong_parent_total": 2,
                },
                "stage5": {
                    "known_findings_overall_non_massspecgym": {"evaluated": 5, "recall": 0.4, "cache_missing": 0},
                    "negative_controls_discrepancy_reviews": {"evaluated": 4, "recall": 0.0, "cache_missing": 0},
                    "seeded_faults": {"eligible_papers": 0, "total_injected": 0, "overall_status": "not measured: 0 eligible clean papers kept promoted cells"},
                    "unmodified_test_flags": {"clean_eligible_papers_count": 0, "total_flags": 0},
                },
                "stage6": {
                    "status": "measured",
                    "papers_checked": 40,
                    "hashes_equal_rate": 1.0,
                    "by_step": {
                        "extraction": {"status": "measured", "papers_with_output": 20, "hashes_equal_rate": 1.0},
                        "promotion": {"status": "not_measured", "papers_with_output": 0, "hashes_equal_rate": None, "reason": "not measured: 0 papers produced promotion output"},
                    },
                    "paper_hashes": {"p1": {"tool_agnostic_sha256": "a1", "pipeline_output_sha256": "p1"}},
                },
            },
        }
        baseline = bench_check.build_baseline_document(full_sc)
        tracked_keys = {t["key"]: t for t in bench_check.extract_tracked_metrics(full_sc)}
        self.assertNotIn("stage3.fields.split.agreement_all", tracked_keys)
        self.assertNotIn("stage3.fields.dataset_or_subset.agreement_all", tracked_keys)
        self.assertIn("stage3.dataset_linked_to_existing.rate", tracked_keys)
        self.assertEqual(tracked_keys["stage5.seeded_faults.smoke_test_pass_share"]["status"], "not_measured")
        self.assertEqual(tracked_keys["stage6.by_step.promotion.hashes_equal_rate"]["status"], "not_measured")

        # 1. All stage metrics removed must fail (vacuous reviewer bug).
        empty_run = {"schema_version": "intake-benchmark-scorecard@1", "set": "all", "stages": [], "metrics": {}}
        v_empty = bench_check.compare_against_baseline(empty_run, baseline)
        self.assertFalse(v_empty["passed"])
        self.assertEqual(len(v_empty["structural_failures"]), 6)
        self.assertGreater(len(v_empty["missing_metrics"]), 0)

        # 2. Removing one baseline metric inside a present stage must fail.
        drop_one = json.loads(json.dumps(full_sc))
        del drop_one["metrics"]["stage2"]["recall_position_matched"]
        v_drop = bench_check.compare_against_baseline(drop_one, baseline)
        self.assertFalse(v_drop["passed"])
        self.assertEqual([m["key"] for m in v_drop["missing_metrics"]], ["stage2.recall_position_matched"])

        # 3. Failed stage must fail even if stage key exists.
        failed_st = json.loads(json.dumps(full_sc))
        failed_st["failed_stages"] = ["stage3"]
        v_fail = bench_check.compare_against_baseline(failed_st, baseline)
        self.assertFalse(v_fail["passed"])
        self.assertEqual(v_fail["structural_failures"][0]["type"], "failed_stage")

        # 4. cache_missing > 0 (e.g. missing archive credentials) must fail and refuse --write-baseline.
        miss_sc = json.loads(json.dumps(full_sc))
        miss_sc["metrics"]["stage1"]["overall"]["cache_missing"] = 5
        v_miss = bench_check.compare_against_baseline(miss_sc, baseline)
        self.assertFalse(v_miss["passed"])
        self.assertEqual(v_miss["structural_failures"][0]["type"], "cache_missing")

        miss_msg = json.loads(json.dumps(full_sc))
        miss_msg["metrics"]["stage5"]["massspecgym_design_set_row"] = {"evaluated": 0, "cache_missing": 1}
        v_msg = bench_check.compare_against_baseline(miss_msg, baseline)
        self.assertFalse(v_msg["passed"])
        self.assertEqual(v_msg["structural_failures"][0]["type"], "cache_missing")

        with tempfile.TemporaryDirectory() as td:
            sc_p = Path(td) / "miss_sc.json"
            base_p = Path(td) / "base.json"
            sc_p.write_text(json.dumps(miss_sc), encoding="utf-8")
            with mock.patch("sys.stderr", io.StringIO()), mock.patch.object(
                sys, "argv", ["check.py", "--scorecard", str(sc_p), "--baseline", str(base_p), "--write-baseline"]
            ):
                self.assertEqual(bench_check.main(), 2)
            self.assertFalse(base_p.exists())

        # 5. Denominator mismatch must fail.
        bad_denom = json.loads(json.dumps(full_sc))
        bad_denom["metrics"]["stage2"]["gold_results_total"] = 80
        v_denom = bench_check.compare_against_baseline(bad_denom, baseline)
        self.assertFalse(v_denom["passed"])
        self.assertEqual(v_denom["denominator_mismatches"][0]["key"], "stage2.recall_position_matched")

        # 6. Transition from not_measured to measured passes and reports change; measured to not_measured fails.
        became_meas = json.loads(json.dumps(full_sc))
        became_meas["metrics"]["stage6"]["by_step"]["promotion"] = {"status": "measured", "papers_with_output": 3, "hashes_equal_rate": 1.0}
        v_bm = bench_check.compare_against_baseline(became_meas, baseline)
        self.assertTrue(v_bm["passed"])
        self.assertTrue(any(c.get("status") == "became_measured" for c in v_bm["changes"]))

        became_nm = json.loads(json.dumps(full_sc))
        became_nm["metrics"]["stage2"]["without_top3_papers"] = {"gold_results_total": 0, "recall_headline": None}
        v_bnm = bench_check.compare_against_baseline(became_nm, baseline)
        self.assertFalse(v_bnm["passed"])

        # 7. Store hash change explains that the gold moved.
        moved_gold = json.loads(json.dumps(full_sc))
        moved_gold["input_hashes"]["store_sha256"] = "store_v2"
        with tempfile.TemporaryDirectory() as td:
            sc_p = Path(td) / "moved.json"
            base_p = Path(td) / "base.json"
            sc_p.write_text(json.dumps(moved_gold), encoding="utf-8")
            base_p.write_text(json.dumps(baseline), encoding="utf-8")
            buf = io.StringIO()
            with mock.patch.object(sys, "argv", ["check.py", "--scorecard", str(sc_p), "--baseline", str(base_p)]):
                with redirect_stdout(buf):
                    rc = bench_check.main()
            self.assertEqual(rc, 0)
            self.assertIn("gold moved", buf.getvalue())

        # 8. Vacuous baseline with zero tracked metrics is rejected cleanly.
        empty_base = bench_check.build_baseline_document({
            "schema_version": "intake-benchmark-scorecard@1",
            "set": "all",
            "stages": [],
            "paper_counts": {},
            "scorecard_sha256": "vac",
            "metrics": {},
        })
        v_vac = bench_check.compare_against_baseline(empty_run, empty_base)
        self.assertFalse(v_vac["passed"])
        self.assertEqual(v_vac["structural_failures"][0]["type"], "empty_baseline_metrics")


class TestRound4Corrections(unittest.TestCase):
    def test_code_derived_checks_and_no_check_implemented_targets(self) -> None:
        import gold as bench_gold
        import run as bench_run

        derived = bench_gold.derive_implemented_check_keys(REPO_ROOT)
        self.assertIn("grim-granularity", derived)
        self.assertIn("copied-table-provenance", derived)
        self.assertIn("discrepancies:two-study-conflict", derived)
        self.assertIn("C15", derived)
        self.assertNotIn("table-arithmetic-consistency", derived)
        self.assertNotIn("control-configuration-detected", derived)

        snap = bench_common.StoreSnapshot.load(REPO_ROOT)
        kf_all = bench_gold.build_stage5_known_findings(REPO_ROOT, snap, split="all")
        kf_dev = bench_gold.build_stage5_known_findings(REPO_ROOT, snap, split="dev")
        self.assertEqual(len(kf_all["no_check_implemented_targets"]), 6)
        no_impl_ids = {t["finding_id"] for t in kf_all["no_check_implemented_targets"]}
        self.assertIn("evidence_concern:gfm-guide-20261014-source-hyenadna-arxiv-v2#0", no_impl_ids)
        self.assertIn("evidence_concern:lit-microbial-20261011-virobench-source-ye2026#0", no_impl_ids)
        self.assertEqual(sum(1 for t in kf_all["targets"] if t["has_implemented_check"]), 11)
        self.assertEqual(sum(1 for t in kf_dev["targets"] if t["has_implemented_check"]), 9)

        # Synthetic repo test: custom paper_pipeline rule is picked up strictly from temp root.
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "mock_repo"
            (root / "kb").mkdir(parents=True)
            (root / "kb/paper_pipeline.py").write_text(
                "def run_paper_qc(grounded, index):\n"
                "    return [{'rule': 'synthetic-high-rule', 'severity': 'high'}, {'rule': 'ignored-info', 'severity': 'info'}]\n",
                encoding="utf-8",
            )
            mock_keys = bench_gold.derive_implemented_check_keys(root)
            self.assertEqual(mock_keys, {"synthetic-high-rule"})

        # Scorecard markdown displays both implemented recall and no-check-implemented count.
        md = bench_run.format_scorecard_markdown({
            "schema_version": "intake-benchmark-scorecard@1",
            "set": "all",
            "stages": ["5"],
            "paper_counts": {"total": 40, "dev": 20, "test": 20},
            "scorecard_sha256": "abc",
            "metrics": {
                "stage5": {
                    "ts_checks_available": True,
                    "discrepancy_review_claim_counts_by_outcome": {},
                    "known_findings_overall_non_massspecgym": {
                        "total_targets": 17,
                        "unique_papers": 8,
                        "evaluated": 11,
                        "no_check_implemented": 6,
                        "no_check_implemented_missing_checks": {"table-arithmetic-consistency": 6},
                        "cache_missing": 0,
                        "funnel": {"total": 11, "paper_readable": 11, "tables_extracted": 5, "cells_promoted": 0, "expected_check_raised": 0},
                        "found": 0,
                        "missed": 11,
                        "recall": 0.0,
                    },
                    "known_findings_by_category": {
                        "evidence_concern_numeric": {
                            "evaluated": 9,
                            "no_check_implemented": 6,
                            "funnel": {"paper_readable": 9, "tables_extracted": 4, "cells_promoted": 0},
                            "found": 0,
                            "recall": 0.0,
                        }
                    },
                    "massspecgym_design_set_row": {"evaluated": 0, "funnel": {}, "found": 0, "recall": None},
                    "seeded_faults": {
                        "smoke_test_label": "fault injectors detected: 8 of 8 (smoke test on 4 development papers)",
                        "eligible_dev_papers": 4,
                        "total_injected": 32,
                        "total_detected_on_injected_record": 32,
                        "by_fault": {},
                    },
                    "unmodified_test_flags": {"clean_eligible_papers_count": 4, "total_flags": 4, "sample_count": 4, "by_check_or_rule": {}},
                }
            },
        })
        self.assertIn("Known-issue targets recall (with implemented check", md)
        self.assertIn("Known-issue targets with no check implemented (outside recall denominator): 6", md)
        self.assertIn("fault injectors detected: 8 of 8 (smoke test on 4 development papers)", md)

    def test_seeded_fault_detection_judged_on_injected_record(self) -> None:
        base_batch = [
            {
                "id": "res-existing",
                "kind": "result",
                "attributes": {"metric": "auroc", "unit": "fraction", "numeric_value": "0.85"},
                "links": [],
            },
            {
                "id": "res-target",
                "kind": "result",
                "attributes": {"metric": "auroc", "unit": "fraction", "numeric_value": "0.80"},
                "links": [],
            },
        ]
        mutated_batch = copy.deepcopy(base_batch)
        mutated_batch[1]["attributes"]["numeric_value"] = "1.42"
        target_ids, pair_roots = bench_stages._seeded_fault_target_ids(base_batch, mutated_batch)
        self.assertEqual(target_ids, {"res-target"})

        # Expected rule firing ONLY on non-injected res-existing must NOT count as detected.
        unrelated_only = bench_stages._evaluate_seeded_fault_findings(
            exp_checks=("domain-bounds", "C14"),
            qc_findings=[{"rule": "domain-bounds", "severity": "high", "record_ids": ["res-existing"]}],
            disc_hits=[],
            ts_hits=[{"check": "C14", "rule": "domain-bounds", "subject": "res-existing"}],
            target_ids=target_ids,
            injected_pair_roots=pair_roots,
        )
        self.assertFalse(unrelated_only["detected"])
        self.assertEqual(unrelated_only["by_check"], {})

        # Expected rule firing on the injected res-target counts as detected.
        on_target = bench_stages._evaluate_seeded_fault_findings(
            exp_checks=("domain-bounds", "C14"),
            qc_findings=[{"rule": "domain-bounds", "severity": "high", "record_ids": ["res-target"]}],
            disc_hits=[],
            ts_hits=[],
            target_ids=target_ids,
            injected_pair_roots=pair_roots,
        )
        self.assertTrue(on_target["detected"])
        self.assertEqual(on_target["by_check"], {"domain-bounds": 1})

        # Top-k TS subject "id1 vs id2" matches added fault results.
        topk_batch = copy.deepcopy(base_batch) + [
            {"id": "res-existing-topk1", "kind": "result", "attributes": {}},
            {"id": "res-existing-topk5", "kind": "result", "attributes": {}},
        ]
        topk_targets, _ = bench_stages._seeded_fault_target_ids(base_batch, topk_batch)
        topk_hit = bench_stages._evaluate_seeded_fault_findings(
            exp_checks=("topk-monotonicity", "C14"),
            qc_findings=[],
            disc_hits=[],
            ts_hits=[{"check": "C14", "rule": "topk-monotonicity", "subject": "res-existing-topk1 vs res-existing-topk5"}],
            target_ids=topk_targets,
            injected_pair_roots=set(),
        )
        self.assertTrue(topk_hit["detected"])

    def test_stage2_col_differs_row_lost_and_leading_decimal(self) -> None:
        gold = [
            # Abbreviated header ("Rec") matching store metric ("UniProtSMB test split Recall") pairs via canonical metric equivalence.
            {
                "id": "g-col-diff",
                "attributes": {
                    "source_table": "Table 4",
                    "source_locator": "Table 4 (Tab4), row 3 GraphBind, column 2: UniProtSMB test split Recall",
                    "printed_value": "0.565 ± 0.020",
                    "numeric_value": 0.565,
                },
            },
            # Genuine column mismatch (shifted column): "ESM-2" vs printed column "Random".
            {
                "id": "g-col-shifted",
                "attributes": {
                    "source_table": "Table 7",
                    "source_locator": "Table 7, row 'N-GCN', column 'ESM-2'",
                    "printed_value": "0.4418",
                    "numeric_value": 0.4418,
                },
            },
            # Value found in table, row label displaced by block header ("HuRI" vs "GCN").
            {
                "id": "g-row-disp",
                "attributes": {
                    "source_table": "Table 5",
                    "source_locator": "Table 5, block 'HuRI', row 'GCN', column 'ESM-IF1'",
                    "printed_value": "0.4968",
                    "numeric_value": 0.4968,
                },
            },
            # Value found in table, candidate row label lost ("") with duplicate value across rows.
            {
                "id": "g-row-blank1",
                "attributes": {
                    "source_table": "Table 5",
                    "source_locator": "Table 5, block 'HuRI', row 'GS', column 'ESM-IF1'",
                    "printed_value": "0.250",
                    "numeric_value": 0.25,
                },
            },
            {
                "id": "g-row-blank2",
                "attributes": {
                    "source_table": "Table 5",
                    "source_locator": "Table 5, block 'OGBl-ppa', row 'MLP', column 'ESM-IF1'",
                    "printed_value": "0.250",
                    "numeric_value": 0.25,
                },
            },
            # Leading decimal point on both gold and candidate sides (e.g. ".615 (.294-1.28)").
            {
                "id": "g-lead-dot-cand",
                "attributes": {
                    "source_table": "Table 6",
                    "source_locator": "Table 6, row 'Cox', column 'HR'",
                    "printed_value": "0.615",
                    "numeric_value": 0.615,
                },
            },
            {
                "id": "g-lead-dot-both",
                "attributes": {
                    "source_table": "Table 6",
                    "source_locator": "Table 6, row 'CoxB', column 'HR'",
                    "printed_value": ".615",
                    "numeric_value": None,
                },
            },
            {
                "id": "g-zero",
                "attributes": {
                    "source_table": "Table 6",
                    "source_locator": "Table 6, row 'Null', column 'HR'",
                    "printed_value": ".000",
                    "numeric_value": 0.0,
                },
            },
        ]
        cands = [
            {
                "source_locator": "Table 4, row 'GraphBind', column 'Rec'",
                "anchor": {"label": "Table 4", "table_index": 0},
                "row_label": "GraphBind",
                "column_header": ["Rec"],
                "printed_value": "0.565 ± 0.020",
                "numeric_value": 0.565,
            },
            {
                "source_locator": "Table 7, row 'N-GCN', column 'Random'",
                "anchor": {"label": "Table 7", "table_index": 3},
                "row_label": "N-GCN",
                "column_header": ["Random"],
                "printed_value": "0.4418",
                "numeric_value": 0.4418,
            },
            {
                "source_locator": "Table 5, row 'HuRI', column 'ESM-IF1'",
                "anchor": {"label": "Table 5", "table_index": 1},
                "row_label": "HuRI",
                "column_header": ["ESM-IF1"],
                "printed_value": "0.4968",
                "numeric_value": 0.4968,
            },
            {
                "source_locator": "Table 5, column 'ESM-IF1'",
                "anchor": {"label": "Table 5", "table_index": 1},
                "row_label": "",
                "column_header": ["ESM-IF1"],
                "printed_value": "0.250",
                "numeric_value": 0.25,
            },
            {
                "source_locator": "Table 5, column 'ESM-IF1'",
                "anchor": {"label": "Table 5", "table_index": 1},
                "row_label": "",
                "column_header": ["ESM-IF1"],
                "printed_value": "0.250",
                "numeric_value": 0.25,
            },
            {
                "source_locator": "Table 6, row 'Cox', column 'HR'",
                "anchor": {"label": "Table 6", "table_index": 2},
                "row_label": "Cox",
                "column_header": ["HR"],
                "printed_value": ".615 (.294-1.28)",
                "numeric_value": None,
            },
            {
                "source_locator": "Table 6, row 'CoxB', column 'HR'",
                "anchor": {"label": "Table 6", "table_index": 2},
                "row_label": "CoxB",
                "column_header": ["HR"],
                "printed_value": ".615 (.294-1.28)",
                "numeric_value": 0.615,
            },
            {
                "source_locator": "Table 6, row 'Null', column 'HR'",
                "anchor": {"label": "Table 6", "table_index": 2},
                "row_label": "Null",
                "column_header": ["HR"],
                "printed_value": "0.000",
                "numeric_value": None,
            },
        ]
        res = bench_stages._pair_paper_cells(gold, cands)
        matched_map = {s["id"]: basis for s, _c, _k, basis in res["matches"]}
        self.assertEqual(matched_map["g-col-diff"], "position_matched")
        self.assertNotIn("g-col-shifted", matched_map)
        self.assertEqual(matched_map["g-lead-dot-cand"], "position_matched")
        self.assertEqual(matched_map["g-lead-dot-both"], "position_matched")
        self.assertEqual(matched_map["g-zero"], "position_matched")
        self.assertEqual(res["position_matched"], 4)
        self.assertEqual(res["same_row_value_col_differs"], 1)
        self.assertEqual(res["value_found_row_lost"], 3)
        self.assertEqual(res["ambiguous"], 0)
        self.assertEqual(bench_stages._leading_number_str(".615 (.294-1.28)"), ".615")

    def test_stage2_metric_column_pairing_guards(self) -> None:
        def gold(gid: str, table: str, column: str, value: str) -> dict:
            return {
                "id": gid,
                "attributes": {
                    "source_table": table,
                    "source_locator": f"{table}, row 'ModelX', column '{column}'",
                    "printed_value": value,
                    "numeric_value": float(value),
                },
            }

        def cand(table: str, index: int, header: list[str], value: str) -> dict:
            return {
                "source_locator": f"{table}, row 'ModelX', column '{' | '.join(header)}'",
                "anchor": {"label": table, "table_index": index},
                "row_label": "ModelX",
                "column_header": header,
                "printed_value": value,
                "numeric_value": float(value),
            }

        golds = [
            # The metric repeats under two groups with one value; the store column names the Test group.
            gold("g-group-named", "Table 1", "Test Recall", "0.90"),
            # The store column names no group, so neither of the two recall columns can be chosen.
            gold("g-group-unnamed", "Table 2", "Recall", "0.90"),
            # A group that is only a substring of the store's group: seen in unseen, test in test-hard.
            gold("g-substring-seen", "Table 3", "Unseen Recall", "0.80"),
            gold("g-substring-test", "Table 4", "Test-hard Recall", "0.80"),
            # The table prints the store's exact column text, with another value in that column.
            gold("g-exact-text-present", "Table 5", "Test Recall", "0.70"),
            # The store's metric has one column in the table, and the value sits under another metric.
            gold("g-other-metric", "Table 6", "Positive predictive value", "0.60"),
            # The store column names two of the table's groups.
            gold("g-two-groups-named", "Table 8", "Hard test Recall", "0.45"),
            # One recall column and the store names it in full.
            gold("g-unique-metric", "Table 7", "Benchmark test split Recall", "0.50"),
        ]
        cands = [
            cand("Table 1", 0, ["Val", "Rec"], "0.90"),
            cand("Table 1", 0, ["Test", "Rec"], "0.90"),
            cand("Table 2", 1, ["Val", "Rec"], "0.90"),
            cand("Table 2", 1, ["Test", "Rec"], "0.90"),
            cand("Table 3", 2, ["Seen", "Rec"], "0.80"),
            cand("Table 3", 2, ["Unseen", "Rec"], "0.55"),
            cand("Table 4", 3, ["Test", "Rec"], "0.80"),
            cand("Table 4", 3, ["Test-hard", "Rec"], "0.55"),
            cand("Table 5", 4, ["Test Recall"], "0.30"),
            cand("Table 5", 4, ["Test", "Rec"], "0.70"),
            cand("Table 6", 5, ["Rec"], "0.60"),
            cand("Table 6", 5, ["Precision"], "0.40"),
            cand("Table 8", 7, ["Test", "Rec"], "0.45"),
            cand("Table 8", 7, ["Hard", "Rec"], "0.45"),
            cand("Table 7", 6, ["Rec"], "0.50"),
        ]
        res = bench_stages._pair_paper_cells(golds, cands)
        matched = {s["id"]: (c["column_header"], basis) for s, c, _k, basis in res["matches"]}
        self.assertEqual(matched.get("g-group-named"), (["Test", "Rec"], "position_matched"))
        self.assertEqual(matched.get("g-unique-metric"), (["Rec"], "position_matched"))
        for refused in (
            "g-group-unnamed",
            "g-substring-seen",
            "g-substring-test",
            "g-exact-text-present",
            "g-other-metric",
            "g-two-groups-named",
        ):
            self.assertNotIn(refused, matched)
        self.assertEqual(res["position_matched"], 2)

        self.assertTrue(bench_stages._prefix_names_group("test", "benchmark test split"))
        self.assertTrue(bench_stages._prefix_names_group("test split", "benchmark test split"))
        self.assertFalse(bench_stages._prefix_names_group("seen", "unseen"))
        self.assertFalse(bench_stages._prefix_names_group("test", "test-hard"))
        self.assertFalse(bench_stages._prefix_names_group("ds1", "ds10"))
        self.assertFalse(bench_stages._prefix_names_group("human", "non-human"))
        self.assertFalse(bench_stages._prefix_names_group("a", "dataset b"))
        self.assertFalse(bench_stages._prefix_names_group("", "test"))

    def test_evidence_concern_refilings_and_stage4_adjusted_accuracy_provenance(self) -> None:
        import gold as bench_gold

        rows = {
            r["concern_id"]: r
            for r in (
                json.loads(line)
                for line in (REPO_ROOT / "kb/benchmark/evidence_concerns_classification.jsonl").read_text(encoding="utf-8").splitlines()
                if line.strip()
            )
        }
        self.assertEqual(rows["lit-interactions-20261011-plmdta-source-marijan2026#0"]["category"], "numeric-pattern")
        self.assertEqual(rows["lit-cells-networks-20261011-ye2026grn-source-ye2026#0"]["category"], "numeric-pattern")
        self.assertEqual(rows["perturbation-ahlmann-20261011-source-data-ed-fig8#0"]["category"], "numeric-pattern")
        self.assertEqual(rows["lit-cells-networks-20261011-chen2026-source-chen2026#0"]["category"], "methodology")
        self.assertEqual(rows["lit-structure-20261011-scaffoldlab-source-zheng2026#0"]["category"], "methodology")

        kf_all = bench_gold.build_stage5_known_findings(REPO_ROOT, split="all")
        kf_dev = bench_gold.build_stage5_known_findings(REPO_ROOT, split="dev")
        ahl_id = "evidence_concern:perturbation-ahlmann-20261011-source-data-ed-fig8#0"
        self.assertIn(ahl_id, {t["finding_id"] for t in kf_all["targets"] if t["has_implemented_check"]})
        self.assertNotIn(ahl_id, {t["finding_id"] for t in kf_dev["targets"]})
        self.assertIn(ahl_id, {s["finding_id"] for s in kf_dev["skipped_test_findings"]})

        # Stage 4 provenance is computed dynamically from data/provenance/records without hard-coded counts.
        import subprocess

        snap = bench_common.StoreSnapshot.load(REPO_ROOT)
        has_pre554 = (
            subprocess.run(
                ["git", "cat-file", "-e", f"{bench_gold.PRE_PR554_COMMIT}^{{commit}}"],
                cwd=str(REPO_ROOT),
                capture_output=True,
            ).returncode
            == 0
        )
        if has_pre554:
            s4_gold = bench_gold.build_stage4_gold(REPO_ROOT, snap)
            prov = bench_stages._compute_stage4_provenance(
                REPO_ROOT, {c["case_id"] for c in s4_gold["pre554_configurations"]}
            )
            self.assertIn("2,626 records:add", prov)
            self.assertIn("243 addUseCaseCoverage", prov)
        else:
            # Shallow checkouts (for example the kb CI job) still verify dynamic provenance reading.
            cfg_ids = {rid for rid, rec in snap.records_by_id.items() if rec.get("kind") == "configuration"}
            prov = bench_stages._compute_stage4_provenance(REPO_ROOT, cfg_ids)
            self.assertIn("records:add", prov)
        with tempfile.TemporaryDirectory() as td:
            pdir = Path(td) / "data/provenance/records"
            pdir.mkdir(parents=True)
            (pdir / "0.jsonl").write_text(
                json.dumps({
                    "id": "c1",
                    "added_by": "records:add",
                    "changed_by": [{"inputs": "data/omics/amp-feng-parent-links-20261201", "review": ""}],
                }) + "\n"
                + json.dumps({
                    "id": "c2",
                    "added_by": "addUseCaseCoverage",
                    "changed_by": [],
                }) + "\n",
                encoding="utf-8",
            )
            dyn_prov = bench_stages._compute_stage4_provenance(Path(td), {"c1", "c2"})
            self.assertIn("2 of 2 cases: 1 records:add, 1 addUseCaseCoverage", dyn_prov)
            self.assertIn("amp-feng-parent-links (1)", dyn_prov)

    def test_test_half_isolation_in_baseline_and_scorecard_md(self) -> None:
        import check as bench_check
        import run as bench_run

        full_all = {
            "schema_version": "intake-benchmark-scorecard@1",
            "set": "all",
            "stages": ["1", "2", "3", "4", "5", "6"],
            "paper_counts": {"total": 2, "dev": 1, "test": 1},
            "scorecard_sha256": "allsha",
            "cost": {
                "total_wall_seconds": 12.0,
                "workers": 1,
                "stages": {
                    "stage5": {
                        "wall_seconds": 5.0,
                        "breakdown_seconds": {
                            "known_findings_pipeline": 4.0,
                            "known_findings_per_item": [{"source_id": "test-p-secret", "pipeline_s": 2.0}],
                        },
                    }
                },
            },
            "metrics": {
                "stage1": {
                    "overall": {"papers": 2, "evaluated": 2, "cache_missing": 0, "with_table": 2, "with_numeric_candidate": 2, "table_share": 1.0, "candidate_share": 1.0, "zero_yield_reasons": {}},
                    "by_stratum": {},
                    "by_split": {
                        "dev": {"papers": 1, "evaluated": 1, "cache_missing": 0, "with_table": 1, "with_numeric_candidate": 1, "table_share": 1.0, "candidate_share": 1.0, "zero_yield_reasons": {}},
                        "test": {"papers": 1, "evaluated": 1, "cache_missing": 0, "with_table": 1, "with_numeric_candidate": 1, "table_share": 1.0, "candidate_share": 1.0, "zero_yield_reasons": {}},
                    },
                    "papers": [
                        {"source_id": "dev-p", "split": "dev", "stratum": "html", "tables": 1, "candidates": 10},
                        {"source_id": "test-p-secret", "split": "test", "stratum": "html", "tables": 2, "candidates": 20},
                    ],
                },
                "stage2": {
                    "gold_results_total": 30,
                    "position_matched": 15,
                    "unique_value_matched": 0,
                    "matched_total": 15,
                    "matched_exact_printed": 15,
                    "ambiguous": 0,
                    "same_row_value_col_differs": 2,
                    "value_found_row_lost": 1,
                    "recall_position_matched": 0.5,
                    "recall_unique_value": 0.0,
                    "recall_exact_printed": 0.5,
                    "recall_numeric_equivalent": 0.5,
                    "unmatched_pipeline_cells": 5,
                    "precision_sample_count": 2,
                    "unparsed_gold_locators": {"total": 2, "by_form": {"figure": 2}, "examples_by_form": {"figure": [{"split": "dev", "source_locator": "dev Fig 1"}, {"split": "test", "source_locator": "secret test Fig 9"}]}},
                    "by_split": {
                        "dev": {"gold_results": 10, "pipeline_candidates": 10, "matched_exact": 5, "position_matched": 5, "unique_value_matched": 0, "ambiguous": 0, "same_row_value_col_differs": 1, "value_found_row_lost": 0, "unparsed_gold_locators": 1},
                        "test": {"gold_results": 20, "pipeline_candidates": 20, "matched_exact": 10, "position_matched": 10, "unique_value_matched": 0, "ambiguous": 0, "same_row_value_col_differs": 1, "value_found_row_lost": 1, "unparsed_gold_locators": 1},
                    },
                    "per_paper": [
                        {"source_id": "dev-p", "split": "dev", "stratum": "html", "gold_results": 10, "pipeline_candidates": 10, "position_matched": 5, "unique_value_matched": 0, "matched_total": 5, "recall_numeric_equiv": 0.5, "ambiguous": 0, "same_row_value_col_differs": 1, "value_found_row_lost": 0, "unparsed_gold_locators": 1},
                        {"source_id": "test-p-secret", "split": "test", "stratum": "html", "gold_results": 20, "pipeline_candidates": 20, "position_matched": 10, "unique_value_matched": 0, "matched_total": 10, "recall_numeric_equiv": 0.5, "ambiguous": 0, "same_row_value_col_differs": 1, "value_found_row_lost": 1, "unparsed_gold_locators": 1},
                    ],
                },
                "stage3": {
                    "matched_cells": 15,
                    "matched_and_promoted": 5,
                    "dropped_in_promote": 10,
                    "fields": {},
                    "disagreement_sample_count": 0,
                    "disagreements_total": 0,
                    "drop_reasons": {"no_metric_axis": 10},
                    "by_split": {
                        "dev": {"papers_with_drops": 0, "matched_cells": 5, "matched_and_promoted": 5, "dropped_in_promote": 0, "reasons": {}},
                        "test": {"papers_with_drops": 1, "matched_cells": 10, "matched_and_promoted": 0, "dropped_in_promote": 10, "reasons": {"no_metric_axis": 10}},
                    },
                    "drop_reasons_by_paper": [
                        {"source_id": "test-p-secret", "split": "test", "matched_cells": 10, "matched_and_promoted": 0, "dropped_in_promote": 10, "reasons": {"no_metric_axis": 10}},
                    ],
                },
                "stage4": {
                    "wrong_parent_total": 1,
                    "implementations": {
                        "decide_configuration": {
                            "pre554_configurations": {
                                "total": 10,
                                "correct_parent": 7,
                                "wrong_parent": 2,
                                "wrong_parent_breakdown": {"uses_model_target": 1, "variant_or_family_related": 0, "wrong": 1},
                                "abstained": 1,
                                "decisions": 9,
                                "accuracy_among_decisions": 0.7778,
                                "strict_wrong_over_decisions": 0.1111,
                                "adjusted_accuracy_among_decisions": 0.8889,
                                "abstention_rate": 0.1,
                            }
                        },
                        "verify_name_rule": {
                            "default": {"label": "default", "pre554_configurations": {"total": 10, "matched": 7, "rejected": 3, "pass_rate": 0.7}},
                            "strict": {"pre554_configurations": {"total": 10, "matched": 6, "rejected": 4, "pass_rate": 0.6}},
                        },
                    },
                },
                "stage5": {
                    "ts_checks_available": True,
                    "discrepancy_review_claim_counts_by_outcome": {},
                    "known_findings_overall_non_massspecgym": {
                        "total_targets": 2,
                        "unique_papers": 2,
                        "evaluated": 2,
                        "no_check_implemented": 0,
                        "no_check_implemented_missing_checks": {},
                        "cache_missing": 0,
                        "funnel": {"total": 2, "paper_readable": 2, "tables_extracted": 1, "cells_promoted": 0, "expected_check_raised": 0},
                        "found": 0,
                        "missed": 2,
                        "recall": 0.0,
                    },
                    "no_check_implemented_targets": [
                        {"finding_id": "nc-dev", "source_id": "dev-p", "split": "dev"},
                        {"finding_id": "nc-test", "source_id": "test-p-secret", "split": "test"},
                    ],
                    "known_findings_by_category": {
                        "evidence_concern_numeric": {
                            "evaluated": 2,
                            "no_check_implemented": 0,
                            "funnel": {"paper_readable": 2, "tables_extracted": 1, "cells_promoted": 0},
                            "found": 0,
                            "recall": 0.0,
                        }
                    },
                    "known_findings_details": {
                        "evidence_concern_numeric": [
                            {"finding_id": "kf-dev", "source_id": "dev-p", "split": "dev"},
                            {"finding_id": "kf-test", "source_id": "test-p-secret", "split": "test"},
                        ],
                    },
                    "massspecgym_design_set_row": {"evaluated": 0, "funnel": {}, "found": 0, "recall": None},
                    "seeded_faults": {
                        "eligible_papers": 1,
                        "eligible_dev_papers": 1,
                        "eligible_test_papers": 0,
                        "clean_eligible_papers": ["dev-p"],
                        "clean_dev_papers": ["dev-p"],
                        "clean_test_papers": [],
                        "smoke_test_label": "fault injectors detected: 8 of 8 (smoke test on 1 development papers)",
                        "fault_injectors_total": 8,
                        "fault_injectors_detected": 8,
                        "fault_injectors_pass_share": 1.0,
                        "total_injected": 8,
                        "total_detected_on_injected_record": 8,
                        "smoke_test_pass_share": 1.0,
                        "by_fault": {},
                    },
                    "unmodified_test_flags": {"clean_eligible_papers_count": 1, "total_flags": 0, "sample_count": 0, "by_check_or_rule": {}},
                },
                "stage6": {
                    "status": "measured",
                    "papers_checked": 2,
                    "hashes_equal": 2,
                    "hashes_equal_rate": 1.0,
                    "mismatches": [],
                    "paper_hashes": {
                        "dev-p": {"tool_agnostic_sha256": "d1", "pipeline_output_sha256": "d1"},
                        "test-p-secret": {"tool_agnostic_sha256": "t1", "pipeline_output_sha256": "t1"},
                    },
                },
            },
        }

        baseline = bench_check.build_baseline_document(full_all)
        bm = baseline["sets"]["all"]["metrics"]
        self.assertEqual([r["source_id"] for r in bm["stage1"]["papers"]], ["dev-p"])
        self.assertEqual([r["source_id"] for r in bm["stage2"]["per_paper"]], ["dev-p"])
        self.assertEqual(bm["stage3"]["drop_reasons_by_paper"], [])
        self.assertEqual([r["source_id"] for r in bm["stage5"]["known_findings_details"]["evidence_concern_numeric"]], ["dev-p"])
        self.assertEqual([r["source_id"] for r in bm["stage5"]["no_check_implemented_targets"]], ["dev-p"])
        self.assertEqual(bm["stage5"]["known_findings_overall_non_massspecgym"]["evaluated"], 2)
        self.assertIn("test-p-secret", bm["stage6"]["paper_hashes"])
        self.assertEqual(bm["stage2"]["by_split"]["test"]["gold_results"], 20)
        # Caller artifact retains full per-paper test detail.
        self.assertEqual(len(full_all["metrics"]["stage2"]["per_paper"]), 2)
        self.assertEqual(len(full_all["metrics"]["stage5"]["known_findings_details"]["evidence_concern_numeric"]), 2)

        md = bench_run.format_scorecard_markdown(full_all)
        self.assertIn("| dev-p |", md)
        self.assertNotIn("test-p-secret", md)
        self.assertNotIn("known_findings_per_item", md)
        self.assertNotIn("secret test Fig 9", md)
        self.assertIn("test (aggregate totals, 1 papers)", md)
        self.assertIn("88.9%", md)

    def test_stage3_promoted_counts_tracked_redaction_and_unmatched_stratified_sample(self) -> None:
        from unittest import mock
        import check as bench_check
        import run as bench_run

        paper_results = []
        # Build two dev papers with multiple tables and one test paper, including unmatched promoted cells.
        for sid, sp, matched_n, unm_n in (
            ("dev-p1", "dev", 2, 70),
            ("dev-p2", "dev", 1, 20),
            ("test-p", "test", 3, 25),
        ):
            prom_rows = []
            for idx in range(matched_n):
                prom_rows.append({
                    "pool": "promoted_output",
                    "source_id": sid,
                    "doi": f"10.1000/{sid}",
                    "split": sp,
                    "stratum": "spreadsheet_or_csv",
                    "open_access": True,
                    "result_id": f"{sid}-m-{idx}",
                    "candidate_id": f"{sid}-cm-{idx}",
                    "table": "Table1",
                    "matched_to_gold": True,
                    "source_locator": f"Table1, cell B{idx + 2}",
                    "printed_value": "0.80",
                    "numeric_value": "0.80",
                    "metric_decided": "auroc",
                    "model_printed": "M1",
                    "unit": "unitless",
                    "direction": "higher",
                })
            for idx in range(unm_n):
                tbl = f"Table{(idx % 4) + 1}"
                prom_rows.append({
                    "pool": "promoted_output",
                    "source_id": sid,
                    "doi": f"10.1000/{sid}",
                    "split": sp,
                    "stratum": "spreadsheet_or_csv",
                    "open_access": True,
                    "result_id": f"{sid}-u-{idx}",
                    "candidate_id": f"{sid}-cu-{idx}",
                    "table": tbl,
                    "matched_to_gold": False,
                    "source_locator": f"{tbl}, cell C{idx + 2}",
                    "printed_value": "0.75",
                    "numeric_value": "0.75",
                    "metric_decided": "auprc",
                    "model_printed": "M2",
                    "unit": "unitless",
                    "direction": "higher",
                })
            paper_results.append({
                "source_id": sid,
                "split": sp,
                "stratum": "spreadsheet_or_csv",
                "input_hash": f"h-{sid}",
                "cache_missing": False,
                "stage1_paper": {"source_id": sid, "split": sp, "stratum": "spreadsheet_or_csv", "tables": 4, "candidates": matched_n + unm_n, "zero_yield_reason": None},
                "tables_n": 4,
                "cands_n": matched_n + unm_n,
                "z_reason": None,
                "gold_results_total": matched_n,
                "excluded_promoted": 0,
                "matched_exact": matched_n,
                "matched_equiv": 0,
                "position_matched": matched_n,
                "unique_value_matched": 0,
                "ambiguous": 0,
                "same_row_value_col_differs": 0,
                "value_found_row_lost": 0,
                "unparsed_locators": [],
                "per_paper_cell_row": {"source_id": sid, "split": sp, "stratum": "spreadsheet_or_csv", "gold_results": matched_n, "pipeline_candidates": matched_n + unm_n, "matched_exact": matched_n, "matched_equiv": 0, "matched_total": matched_n, "position_matched": matched_n, "unique_value_matched": 0, "ambiguous": 0, "same_row_value_col_differs": 0, "value_found_row_lost": 0, "unparsed_gold_locators": 0},
                "unmatched_pool_rows": [],
                "promoted_pool_rows": prom_rows,
                "promoted_results": matched_n + unm_n,
                "promoted_unmatched": unm_n,
                "matched_cells_count": matched_n,
                "matched_and_promoted": matched_n,
                "dropped_in_promote": 0,
                "dataset_linked_count": 0,
                "drop_reasons": {},
                "drop_reasons_exact": {},
                "attach_counts": {f: {"compared": matched_n, "agree": matched_n, "disagree": 0, "both_missing": 0, "store_only": 0, "pipeline_only": 0} for f in ("reported_name", "metric", "direction", "unit")},
                "disagreements_rows": [],
                "repeat_checked": 0,
                "repeat_equal": 0,
                "repeat_mismatch": None,
                "repeat_by_step": {},
                "paper_hash_entry": {"source_id": sid, "tool_agnostic_sha256": f"t-{sid}", "pipeline_output_sha256": f"p-{sid}"},
                "cost_row": {"source_id": sid, "elapsed_s": 0.1, "peak_py_mb": 10.0, "breakdown_s": {}, "repeat_elapsed_s": 0.0},
                "promoted_cache_entry": None,
            })

        with tempfile.TemporaryDirectory() as td:
            papers = [
                {
                    "source_id": pr["source_id"],
                    "split": pr["split"],
                    "stratum": pr["stratum"],
                    "doi": f"10.1000/{pr['source_id']}",
                    "archive_key": f"ak-{pr['source_id']}",
                }
                for pr in paper_results
            ]
            snap = mock.Mock()
            snap.store_commit = "0" * 40
            snap.sources_by_id = {}
            snap.gold_results_by_source = {p["source_id"]: [] for p in papers}
            with mock.patch.object(bench_stages, "load_archive_index", return_value=({}, {})), mock.patch.object(
                bench_stages, "read_archive_bytes", return_value=None
            ), mock.patch.object(
                bench_stages, "_build_paper_gold_bundle", return_value={}
            ), mock.patch.object(bench_stages, "_evaluate_single_paper", side_effect=paper_results):
                out = bench_stages.run_papers_stages_1_2_3_6_7(
                    root=REPO_ROOT,
                    papers=papers,
                    snapshot=snap,
                    base_db_path=Path(td) / "base.sqlite",
                    scratch_dir=Path(td) / "scratch",
                    workers=1,
                )

        s3 = out["stage3"]
        self.assertEqual(s3["promoted_results"], 121)
        self.assertEqual(s3["matched_and_promoted"], 6)
        self.assertEqual(s3["promoted_unmatched"], 115)
        self.assertEqual(len(s3["per_paper"]), 3)
        by_p = {r["source_id"]: r for r in s3["per_paper"]}
        self.assertEqual(by_p["dev-p1"]["promoted_results"], 72)
        self.assertEqual(by_p["dev-p1"]["matched_and_promoted"], 2)
        self.assertEqual(by_p["dev-p1"]["promoted_unmatched"], 70)

        dev_prom_sample = [r for r in out["samples"]["precision_cells"] if r["split"] == "dev" and r["pool"] == "promoted_output"]
        self.assertEqual(len(dev_prom_sample), 60)
        self.assertTrue(all(not r["matched_to_gold"] for r in dev_prom_sample))
        # Stratified across both dev papers and all 4 tables in each paper.
        self.assertEqual({r["source_id"] for r in dev_prom_sample}, {"dev-p1", "dev-p2"})
        self.assertEqual({r["table"] for r in dev_prom_sample if r["source_id"] == "dev-p2"}, {"Table1", "Table2", "Table3", "Table4"})
        self.assertEqual({r["table"] for r in dev_prom_sample if r["source_id"] == "dev-p1"}, {"Table1", "Table2", "Table3", "Table4"})

        sc = {
            "schema_version": "intake-benchmark-scorecard@1",
            "set": "all",
            "stages": ["1", "2", "3", "6"],
            "paper_counts": {"total": 3, "dev": 2, "test": 1},
            "scorecard_sha256": "s3",
            "metrics": {"stage1": out["stage1"], "stage2": out["stage2"], "stage3": s3, "stage6": out["stage6"]},
        }
        tracked = {t["key"]: t for t in bench_check.extract_tracked_metrics(sc)}
        self.assertEqual(tracked["stage3.matched_and_promoted"]["value"], 6.0)
        # A promoted result with no store counterpart is not known to be wrong, so the totals are reported and not gated.
        self.assertNotIn("stage3.promoted_results", tracked)
        self.assertNotIn("stage3.promoted_unmatched", tracked)
        redacted = bench_check._redact_test_per_paper_rows(sc["metrics"])
        self.assertEqual({r["source_id"] for r in redacted["stage3"]["per_paper"]}, {"dev-p1", "dev-p2"})
        md = bench_run.format_scorecard_markdown(sc)
        self.assertIn("Promoted results: 121 (matched and promoted: 6, promoted with no store counterpart: 115)", md)
        self.assertIn("| dev-p1 | dev |", md)
        self.assertNotIn("| test-p | test |", md)

    def test_row_label_parts_ordered_subset_and_table_group_key(self) -> None:
        gold = [
            {
                "id": "g-vs",
                "attributes": {
                    "source_locator": "Table 1, row 'A vs B', column 'F1'",
                    "printed_value": "81.1",
                    "numeric_value": "81.1",
                },
            },
            {
                "id": "g-br",
                "attributes": {
                    "source_locator": "Table 2, row 3 (AWS, DeepVariant), column 'Time'",
                    "printed_value": "12.4",
                    "numeric_value": "12.4",
                },
            },
            {
                "id": "g-br-rev",
                "attributes": {
                    "source_locator": "Table 2, row 4 (DeepVariant, AWS), column 'Time'",
                    "printed_value": "99.9",
                    "numeric_value": "99.9",
                },
            },
            {
                "id": "g-blk-slash",
                "attributes": {
                    "source_locator": "Table 3, block 'HuRI', row 'Node2Vec / Tuned', column 'Hits'",
                    "printed_value": "0.412",
                    "numeric_value": "0.412",
                },
            },
            {
                "id": "g-ambig-row",
                "attributes": {
                    "source_locator": "Table 3, row 'Tuned', column 'Hits'",
                    "printed_value": "0.515",
                    "numeric_value": "0.515",
                },
            },
            {
                "id": "g-dup-fallback",
                "attributes": {
                    "source_locator": "Table 4, row 'Alpha vs Beta', column 'Score'",
                    "printed_value": "0.909",
                    "numeric_value": "0.909",
                },
            },
        ]
        cands = [
            {
                "source_locator": "Table 1, row 'A | B', column 'F1'",
                "layer_sha256": "l" * 64,
                "anchor": {"kind": "table", "index": 0, "label": "Table 1"},
                "position": {"row": 1, "column": 2, "basis": "grid"},
                "row_label": "A",
                "row_label_parts": ["A", "B"],
                "row_label_unresolved": None,
                "column_header": ["F1"],
                "printed_value": "81.1",
                "numeric_value": "81.1",
            },
            {
                "source_locator": "Table 2, row 'AWS | Germline | C6i | DeepVariant', column 'Time'",
                "layer_sha256": "l" * 64,
                "anchor": {"kind": "table", "index": 1, "label": "Table 2"},
                "position": {"row": 1, "column": 4, "basis": "grid"},
                "row_label": "AWS",
                "row_label_parts": ["AWS", "Germline", "C6i", "DeepVariant"],
                "row_label_unresolved": None,
                "column_header": ["Time"],
                "printed_value": "12.4",
                "numeric_value": "12.4",
            },
            {
                "source_locator": "Table 2, row 'AWS | Somatic | GPU | DeepVariant', column 'Time'",
                "layer_sha256": "l" * 64,
                "anchor": {"kind": "table", "index": 1, "label": "Table 2"},
                "position": {"row": 2, "column": 4, "basis": "grid"},
                "row_label": "",
                "row_label_parts": ["GCP", "Germline", "GPU", "DeepVariant"],
                "row_label_unresolved": None,
                "column_header": ["Time"],
                "printed_value": "99.9",
                "numeric_value": "99.9",
            },
            {
                "source_locator": "Table 3, row 'HuRI | Graph | Node2Vec | Tuned', column 'Hits'",
                "layer_sha256": "l" * 64,
                "anchor": {"kind": "table", "index": 2, "label": "Table 3"},
                "position": {"row": 1, "column": 4, "basis": "grid"},
                "row_label": "HuRI",
                "row_label_parts": ["HuRI", "Graph", "Node2Vec", "Tuned"],
                "row_label_unresolved": None,
                "column_header": ["Hits"],
                "printed_value": "0.412",
                "numeric_value": "0.412",
            },
            {
                "source_locator": "Table 3, row 'HuRI | Graph | GS | Tuned', column 'Hits'",
                "layer_sha256": "l" * 64,
                "anchor": {"kind": "table", "index": 2, "label": "Table 3"},
                "position": {"row": 2, "column": 4, "basis": "grid"},
                "row_label": "",
                "row_label_parts": ["HuRI", "Graph", "GS", "Tuned"],
                "row_label_unresolved": None,
                "column_header": ["Hits"],
                "printed_value": "0.515",
                "numeric_value": "0.515",
            },
            {
                "source_locator": "Table 4, row 'Alpha | Beta', column 'Score'",
                "layer_sha256": "l" * 64,
                "anchor": {"kind": "table", "index": 3, "label": "Table 4"},
                "position": {"row": 1, "column": 2, "basis": "grid"},
                "row_label": "Alpha",
                "row_label_parts": ["Alpha", "Beta"],
                "row_label_unresolved": "duplicate_row_label",
                "column_header": ["Score"],
                "printed_value": "0.909",
                "numeric_value": "0.909",
            },
        ]
        # Second physical table with index=4 sharing identical label list ["A", "B"] must not collide with index=0.
        same_parts_other_table = {
            "source_locator": "Table 5, row 'A | B', column 'F1'",
            "layer_sha256": "l" * 64,
            "anchor": {"kind": "table", "index": 4, "label": "Table 5"},
            "position": {"row": 1, "column": 2, "basis": "grid"},
            "row_label": "A",
            "row_label_parts": ["A", "B"],
            "row_label_unresolved": None,
            "column_header": ["F1"],
            "printed_value": "70.0",
            "numeric_value": "70.0",
        }
        all_cands = [*cands, same_parts_other_table]
        # A store label naming fewer parts than the row needs the full row inventory of each table.
        rows_by_table: dict[tuple[int, str], list[list[str]]] = {}
        for c in all_cands:
            rows = rows_by_table.setdefault((c["anchor"]["index"], c["anchor"]["label"]), [])
            if c["row_label_parts"] not in rows:
                rows.append(c["row_label_parts"])
        table_grids = [
            {"index": idx, "tabs": [label.split()[-1].lower()], "sheets": [], "rows": rows}
            for (idx, label), rows in rows_by_table.items()
        ]
        res = bench_stages._pair_paper_cells(gold, all_cands, table_grids=table_grids)
        basis_by_gid = {s["id"]: basis for s, _c, _k, basis in res["matches"]}
        self.assertEqual(basis_by_gid.get("g-vs"), "position_matched")
        self.assertEqual(basis_by_gid.get("g-br"), "position_matched")
        no_inventory = bench_stages._pair_paper_cells(gold, all_cands)
        self.assertNotIn("g-br", {s["id"] for s, _c, _k, _b in no_inventory["matches"]})
        self.assertEqual(basis_by_gid.get("g-blk-slash"), "position_matched")
        self.assertNotIn("g-br-rev", basis_by_gid)
        self.assertNotIn("g-ambig-row", basis_by_gid)
        # Unresolved/duplicate row label returns unknown, letting unique_value fallback succeed.
        self.assertEqual(basis_by_gid.get("g-dup-fallback"), "unique_value")
        self.assertEqual(res["position_matched"], 3)
        self.assertEqual(res["unique_value_matched"], 1)
        self.assertEqual(res["value_found_row_lost"], 2)
        self.assertEqual(bench_stages._cand_table_group_key(cands[0])[:2], ("l" * 64, 0))
        self.assertEqual(bench_stages._cand_table_group_key(same_parts_other_table)[:2], ("l" * 64, 4))

    def test_pairing_partial_row_label_needs_the_printed_row_inventory(self) -> None:
        def gold(row: str) -> dict:
            return {
                "id": "g",
                "attributes": {
                    "source_locator": f"Table 2, row {row}, column 'Time'",
                    "printed_value": "99.9",
                    "numeric_value": "99.9",
                },
            }

        somatic = {
            "source_locator": "Table 2, row 'AWS | Somatic | GPU | DeepVariant', column 'Time'",
            "layer_sha256": "l" * 64,
            "anchor": {"kind": "table", "index": 0, "label": "Table 2"},
            "position": {"row": 2, "column": 4, "basis": "grid"},
            "row_label": "AWS",
            "row_label_parts": ["AWS", "Somatic", "GPU", "DeepVariant"],
            "row_label_unresolved": None,
            "column_header": ["Time"],
            "printed_value": "99.9",
            "numeric_value": "99.9",
        }
        # The paper's AWS, Germline, C6i, DeepVariant row produced no candidate. With no row
        # inventory the Somatic row is the only row seen, which does not make it the row named.
        for row in ("3 (AWS, DeepVariant)", "'DeepVariant'"):
            res = bench_stages._pair_paper_cells([gold(row)], [somatic])
            self.assertEqual(res["matches"], [], row)
            self.assertEqual(res["value_found_row_lost"], 1, row)
        # With the inventory, the Germline row counts and the label is ambiguous.
        both_rows = [{
            "index": 0,
            "tabs": ["2"],
            "sheets": [],
            "rows": [["AWS", "Germline", "C6i", "DeepVariant"], ["AWS", "Somatic", "GPU", "DeepVariant"]],
        }]
        res = bench_stages._pair_paper_cells([gold("3 (AWS, DeepVariant)")], [somatic], table_grids=both_rows)
        self.assertEqual(res["matches"], [])
        only_row = [{**both_rows[0], "rows": [["AWS", "Somatic", "GPU", "DeepVariant"]]}]
        res = bench_stages._pair_paper_cells([gold("3 (AWS, DeepVariant)")], [somatic], table_grids=only_row)
        self.assertEqual([m[3] for m in res["matches"]], ["position_matched"])
        self.assertEqual(res["position_matched_partial_label"], 1)
        # A grid read from a PDF lists only the rows the reader returned, so it is no inventory.
        from_pdf = [{**only_row[0], "complete": False}]
        res = bench_stages._pair_paper_cells([gold("3 (AWS, DeepVariant)")], [somatic], table_grids=from_pdf)
        self.assertEqual(res["matches"], [])
        self.assertEqual(res["value_found_row_lost"], 1)
        # The same grid still supports a label that names the whole row.
        res = bench_stages._pair_paper_cells(
            [gold("'AWS | Somatic | GPU | DeepVariant'")], [somatic], table_grids=from_pdf
        )
        self.assertEqual([m[3] for m in res["matches"]], ["position_matched"])
        self.assertEqual(res["position_matched_partial_label"], 0)

    def test_grid_row_inventory_lists_refused_rows_with_labels_filled_down(self) -> None:
        html = (
            "<html><body><table><thead><tr><th>Platform</th><th>Caller</th><th>Time</th><th>Cost</th></tr></thead>"
            "<tbody>"
            "<tr><td>AWS</td><td>GATK</td><td>10.5</td><td>1.5</td></tr>"
            "<tr><td></td><td>DeepVariant</td><td>12.5</td></tr>"
            "<tr><td>GCP</td><td>GATK</td><td>11.5</td><td>2.5</td></tr>"
            "<tr><td></td><td>DeepVariant</td><td>13.5</td><td>3.5</td></tr>"
            "</tbody></table></body></html>"
        )
        kb_extract = bench_stages.kb_extract
        doc, _ = kb_extract.grid_of(html, "html", "0" * 64)
        rows = kb_extract.grid_row_label_tuples(doc["tables"][0])
        # Row 2 is short and refused. It is listed as printed and with AWS filled down, so the
        # label (AWS, DeepVariant) cannot be read as naming some other row alone.
        self.assertEqual(
            rows,
            [("AWS", "GATK"), ("DeepVariant",), ("AWS", "DeepVariant"), ("GCP", "GATK"), ("GCP", "DeepVariant")],
        )

    def test_pairing_leaf_suffix_column_counts_headings_across_same_label_tables(self) -> None:
        def cand(index: int, header: list[str], value: str) -> dict:
            return {
                "source_locator": f"Table S2, row 'S1', column '{header[-1]}'",
                "layer_sha256": "l" * 64,
                "anchor": {"kind": "table", "index": index, "label": "Table S2"},
                "position": {"row": 1, "column": 1, "basis": "grid"},
                "row_label": "S1",
                "row_label_parts": ["S1"],
                "row_label_unresolved": None,
                "column_header": header,
                "printed_value": value,
                "numeric_value": value,
            }

        gold = [{
            "id": "g-indel",
            "attributes": {
                "source_locator": "Table S2, row 'S1', column 'INDEL F1'",
                "printed_value": "0.9",
                "numeric_value": "0.9",
            },
        }]
        # Two physical tables share the label. Nothing in the second says INDEL, and F1 is not
        # the only F1 heading under that label, so the bare leaf does not stand for 'INDEL F1'.
        res = bench_stages._pair_paper_cells(gold, [cand(1, ["SNV", "F1"], "0.7"), cand(2, ["F1"], "0.9")])
        self.assertEqual(res["matches"], [])
        self.assertEqual(res["same_row_value_col_differs"], 1)

    def test_pairing_store_section_is_a_required_part_of_the_row(self) -> None:
        def gold(gid: str, where: str, value: str) -> dict:
            return {
                "id": gid,
                "attributes": {
                    "source_locator": f"Additional file 2 Table S2, {where}row 'T1 vs N1', column 'ToolA'",
                    "printed_value": value,
                    "numeric_value": value,
                },
            }

        def cand(row: int, value: str, section: str | None) -> dict:
            return {
                **({"row_section": section} if section else {}),
                "source_id": "src-a",
                "source_locator": "Table S2, row 'T1 | N1', column 'ToolA'",
                "layer_sha256": "l" * 64,
                "anchor": {"kind": "table", "index": 0, "label": "Table S2"},
                "position": {"row": row, "column": 2, "basis": "grid"},
                "row_label": "T1",
                "row_label_parts": ["T1", "N1"],
                "row_label_unresolved": None,
                "column_header": ["ToolA"],
                "printed_value": value,
                "numeric_value": value,
            }

        def grid(row_sections: dict[str, str]) -> list[dict]:
            rows = [[*([row_sections[r]] if r in row_sections else []), "T1", "N1"] for r in ("2", "4")]
            return [{
                "source_id": "src-a", "kind": "table", "index": 0, "tabs": ["2", "s2"], "sheets": [],
                "rows": rows, "row_sections": row_sections, "complete": False,
            }]

        snv, indel = cand(2, "91.5", "SNVs"), cand(4, "70.5", "INDELs")
        sectioned = grid({"2": "SNVs", "4": "INDELs"})
        pair = bench_stages._pair_paper_cells

        # Each store result pairs with the row under the section it names, by position.
        res = pair([gold("g-snv", "SNVs section, ", "91.5"), gold("g-indel", "INDELs section, ", "70.5")], [snv, indel], table_grids=sectioned)
        self.assertEqual(
            sorted((s["id"], c["position"]["row"], basis) for s, c, _k, basis in res["matches"]),
            [("g-indel", 4, "position_matched"), ("g-snv", 2, "position_matched")],
        )
        self.assertEqual(res["position_matched_partial_label"], 0)
        # The quoted locator form names a section the same way.
        res = pair([gold("g-q", "section 'INDELs', ", "70.5")], [snv, indel], table_grids=sectioned)
        self.assertEqual([(s["id"], c["position"]["row"]) for s, c, _k, _b in res["matches"]], [("g-q", 4)])

        # Equal value, row and column under the other section is not the store's cell.
        res = pair([gold("g-wrong", "INDELs section, ", "91.5")], [snv, indel], table_grids=sectioned)
        self.assertEqual(res["matches"], [])
        # A candidate with no section does not satisfy a store locator that names one, by position
        # or by unique value, although without the section requirement it would pair on value.
        lone = cand(2, "91.5", None)
        one_row = [{**grid({})[0], "rows": [["T1", "N1"]]}]
        res = pair([gold("g-none", "SNVs section, ", "91.5")], [lone], table_grids=one_row)
        self.assertEqual(res["matches"], [])
        res = pair([gold("g-none", "", "91.5")], [lone], table_grids=one_row)
        self.assertEqual([m[3] for m in res["matches"]], ["position_matched"])

        # A store locator with no section, against rows that differ only by section: the label
        # names two rows, so there is no position match.
        res = pair([gold("g-plain", "", "91.5")], [snv, indel], table_grids=sectioned)
        self.assertEqual([m[3] for m in res["matches"] if m[3] == "position_matched"], [])

    def test_pairing_is_unchanged_for_tables_without_sections(self) -> None:
        gold = [{
            "id": "g1",
            "attributes": {"source_locator": "Table 1, row 'Alpha', column 'AUROC'", "printed_value": "0.88", "numeric_value": "0.88"},
        }]
        cand = {
            "source_id": "src-a",
            "source_locator": "Table 1, row 'Alpha', column 'AUROC'",
            "layer_sha256": "l" * 64,
            "anchor": {"kind": "table", "index": 0, "label": "Table 1"},
            "position": {"row": 1, "column": 1, "basis": "grid"},
            "row_label": "Alpha",
            "row_label_parts": ["Alpha"],
            "row_label_unresolved": None,
            "column_header": ["AUROC"],
            "printed_value": "0.88",
            "numeric_value": "0.88",
        }
        base = {"source_id": "src-a", "kind": "table", "index": 0, "tabs": ["1"], "sheets": [], "rows": [["Alpha"]]}
        counts = ("position_matched", "position_matched_partial_label", "unique_value_matched", "ambiguous", "value_found_row_lost")
        without_key = bench_stages._pair_paper_cells(gold, [cand], table_grids=[base])
        with_empty = bench_stages._pair_paper_cells(gold, [cand], table_grids=[{**base, "row_sections": {}}])
        no_grids = bench_stages._pair_paper_cells(gold, [cand])
        for res in (without_key, with_empty, no_grids):
            self.assertEqual({k: res[k] for k in counts}, {**{k: 0 for k in counts}, "position_matched": 1})

    def test_results_sharing_a_locator_are_counted_per_source(self) -> None:
        rows = [
            {"result_id": "r1", "source_locator": "Table 1, row 'A', column 'F1'"},
            {"result_id": "r2", "source_locator": "Table 1, row 'A', column 'F1'"},
            {"result_id": "r3", "source_locator": "Table 1, row 'B', column 'F1'"},
            {"result_id": "r4", "source_locator": ""},
            {"result_id": "r5", "source_locator": ""},
        ]
        self.assertEqual(bench_stages._results_sharing_a_locator(rows), 2)
        self.assertEqual(bench_stages._results_sharing_a_locator(rows[2:3]), 0)

    def test_stage3_dropped_candidate_does_not_claim_shared_locator_result(self) -> None:
        shared_loc = "Table S2, row 'S1 | N1', column 'DREAM3'"
        snv_res = {
            "id": "result-snv-1",
            "kind": "result",
            "attributes": {"source_locator": shared_loc, "printed_value": "90.1"},
        }
        cand_indel = {
            "candidate_id": "cand-indel",
            "anchor": {"kind": "table", "index": 2},
            "source_locator": shared_loc,
            "printed_value": "90.1",
        }
        cand_snv = {
            "candidate_id": "cand-snv",
            "anchor": {"kind": "table", "index": 1},
            "source_locator": shared_loc,
            "printed_value": "90.1",
        }
        cand_unindexed = {
            "candidate_id": "cand-unindexed",
            "anchor": {"kind": "table", "index": 3},
            "source_locator": "Table S9, row 'Sample', column 'SEQC'",
            "printed_value": "55.0",
        }
        drop_reason_by_cid = {"cand-indel": "no_metric_axis: 0/15 column metric hits"}
        shape_reason_by_tidx = {3: "no_metric_axis: 0/6 column metric hits"}
        prom_results_by_cid = {"cand-snv": snv_res}
        prom_results_by_key = {(shared_loc, "90.1"): [snv_res]}
        used: set[str] = set()

        m_indel, r_indel = bench_stages._match_promoted_result_for_candidate(
            cand_indel,
            c_loc=shared_loc,
            c_pv="90.1",
            prom_results_by_cid=prom_results_by_cid,
            prom_results_by_key=prom_results_by_key,
            scored_records=[snv_res],
            used_prom_ids=used,
            drop_reason_by_cid=drop_reason_by_cid,
            shape_reason_by_tidx=shape_reason_by_tidx,
        )
        self.assertIsNone(m_indel)
        self.assertEqual(r_indel, "no_metric_axis: 0/15 column metric hits")

        m_snv, r_snv = bench_stages._match_promoted_result_for_candidate(
            cand_snv,
            c_loc=shared_loc,
            c_pv="90.1",
            prom_results_by_cid=prom_results_by_cid,
            prom_results_by_key=prom_results_by_key,
            scored_records=[snv_res],
            used_prom_ids=used,
            drop_reason_by_cid=drop_reason_by_cid,
            shape_reason_by_tidx=shape_reason_by_tidx,
        )
        self.assertEqual(m_snv, snv_res)
        self.assertIsNone(r_snv)

        m_unidx, r_unidx = bench_stages._match_promoted_result_for_candidate(
            cand_unindexed,
            c_loc="Table S9, row 'Sample', column 'SEQC'",
            c_pv="55.0",
            prom_results_by_cid=prom_results_by_cid,
            prom_results_by_key=prom_results_by_key,
            scored_records=[snv_res],
            used_prom_ids=used,
            drop_reason_by_cid=drop_reason_by_cid,
            shape_reason_by_tidx=shape_reason_by_tidx,
        )
        self.assertIsNone(m_unidx)
        self.assertEqual(r_unidx, "no_metric_axis: 0/6 column metric hits")

    def test_pairing_unresolved_row_label_still_checks_column_and_subset_parts(self) -> None:
        gold = [
            {
                "id": "g-col-bad",
                "attributes": {
                    "source_locator": "Table 1, row 'Alpha', column 'AUROC'",
                    "printed_value": "0.81",
                    "numeric_value": 0.81,
                },
            },
            {
                "id": "g-row-bad",
                "attributes": {
                    "source_locator": "Table 1, row 'Gamma', column 'Recall'",
                    "printed_value": "0.72",
                    "numeric_value": 0.72,
                },
            },
            {
                "id": "g-agree",
                "attributes": {
                    "source_locator": "Table 1, row 'Delta', column 'F1'",
                    "printed_value": "0.65",
                    "numeric_value": 0.65,
                },
            },
        ]
        cands = [
            {
                "candidate_id": "c-1",
                "anchor": {"label": "Table 1", "index": 0},
                "position": {"row": 1, "column": 1},
                "row_label": "Alpha | 0.50",
                "row_label_parts": ["Alpha", "0.50"],
                "row_label_unresolved": True,
                "column_header": ["Precision"],
                "printed_value": "0.81",
                "numeric_value": 0.81,
            },
            {
                "candidate_id": "c-2",
                "anchor": {"label": "Table 1", "index": 0},
                "position": {"row": 2, "column": 2},
                "row_label": "Beta | 0.50",
                "row_label_parts": ["Beta", "0.50"],
                "row_label_unresolved": True,
                "column_header": ["Recall"],
                "printed_value": "0.72",
                "numeric_value": 0.72,
            },
            {
                "candidate_id": "c-3",
                "anchor": {"label": "Table 1", "index": 0},
                "position": {"row": 3, "column": 3},
                "row_label": "Delta | 0.50",
                "row_label_parts": ["Delta", "0.50"],
                "row_label_unresolved": True,
                "column_header": ["F1"],
                "printed_value": "0.65",
                "numeric_value": 0.65,
            },
        ]
        res = bench_stages._pair_paper_cells(gold, cands)
        matched = {s["id"]: basis for s, _c, _k, basis in res["matches"]}
        self.assertNotIn("g-col-bad", matched)
        self.assertNotIn("g-row-bad", matched)
        self.assertEqual(matched.get("g-agree"), "unique_value")
        self.assertEqual(res["same_row_value_col_differs"], 1)
        self.assertEqual(res["value_found_row_lost"], 1)

    def test_pairing_subset_counts_grid_rows_across_compatible_tables_and_tracks_partial(self) -> None:
        gold = [
            {
                "id": "g-dash-sibling",
                "attributes": {
                    "source_locator": "Table 1, row 'Alpha', column 'AUROC'",
                    "printed_value": "0.91",
                    "numeric_value": 0.91,
                },
            },
            {
                "id": "g-other-t1",
                "attributes": {
                    "source_locator": "Table 1, row 'Beta', column 'AUROC'",
                    "printed_value": "0.84",
                    "numeric_value": 0.84,
                },
            },
            {
                "id": "g-unique-partial",
                "attributes": {
                    "source_locator": "Table 1, row 'Gamma', column 'AUROC'",
                    "printed_value": "0.77",
                    "numeric_value": 0.77,
                },
            },
        ]
        cands = [
            {
                "candidate_id": "c-a",
                "anchor": {"label": "Table 1", "index": 0},
                "position": {"row": 1, "column": 2},
                "row_label": "Alpha | Split 1",
                "row_label_parts": ["Alpha", "Split 1"],
                "column_header": ["AUROC"],
                "printed_value": "0.91",
                "numeric_value": 0.91,
            },
            {
                "candidate_id": "c-b",
                "anchor": {"label": "Table 1", "index": 0},
                "position": {"row": 3, "column": 2},
                "row_label": "Beta | Train",
                "row_label_parts": ["Beta", "Train"],
                "column_header": ["AUROC"],
                "printed_value": "0.84",
                "numeric_value": 0.84,
            },
            {
                "candidate_id": "c-b2",
                "anchor": {"label": "Table 1", "index": 1},
                "position": {"row": 1, "column": 2},
                "row_label": "Beta | Test",
                "row_label_parts": ["Beta", "Test"],
                "column_header": ["AUROC"],
                "printed_value": "0.71",
                "numeric_value": 0.71,
            },
            {
                "candidate_id": "c-g",
                "anchor": {"label": "Table 1", "index": 0},
                "position": {"row": 4, "column": 2},
                "row_label": "Gamma | Train",
                "row_label_parts": ["Gamma", "Train"],
                "column_header": ["AUROC"],
                "printed_value": "0.77",
                "numeric_value": 0.77,
            },
        ]
        # Grid row inventory includes non-numeric ("Alpha", "Split 2") in index=0
        # and compatible second table index=1 holding ("Beta", "Test").
        table_grids = [
            {
                "index": 0,
                "tabs": ["1"],
                "sheets": [],
                "rows": [
                    ["Alpha", "Split 1"],
                    ["Alpha", "Split 2"],
                    ["Beta", "Train"],
                    ["Gamma", "Train"],
                ],
            },
            {
                "index": 1,
                "tabs": ["1"],
                "sheets": [],
                "rows": [["Beta", "Test"]],
            },
        ]
        res = bench_stages._pair_paper_cells(gold, cands, table_grids=table_grids)
        matched = {s["id"]: basis for s, _c, _k, basis in res["matches"]}
        self.assertNotIn("g-dash-sibling", matched)
        self.assertNotIn("g-other-t1", matched)
        self.assertEqual(matched.get("g-unique-partial"), "position_matched")
        self.assertEqual(res["position_matched"], 1)
        self.assertEqual(res["position_matched_partial_label"], 1)
        self.assertEqual(res["value_found_row_lost"], 2)

    def test_pairing_multi_part_direct_row_equality_requires_uniqueness(self) -> None:
        gold = [
            {
                "id": "g-dup-prefix",
                "attributes": {
                    "source_locator": "Table 1, row 'Alpha Train', column 'AUROC'",
                    "printed_value": "0.88",
                    "numeric_value": 0.88,
                },
            }
        ]
        cands = [
            {
                "candidate_id": "c-1",
                "anchor": {"label": "Table 1", "index": 0},
                "position": {"row": 1, "column": 2},
                "row_label": "Alpha Train",
                "row_label_parts": ["Alpha", "Train"],
                "column_header": ["AUROC"],
                "printed_value": "0.88",
                "numeric_value": 0.88,
            },
            {
                "candidate_id": "c-2",
                "anchor": {"label": "Table 1", "index": 0},
                "position": {"row": 2, "column": 2},
                "row_label": "Alpha Train Extra",
                "row_label_parts": ["Alpha", "Train", "Extra"],
                "column_header": ["AUROC"],
                "printed_value": "0.88",
                "numeric_value": 0.88,
            },
        ]
        res = bench_stages._pair_paper_cells(gold, cands)
        self.assertEqual(res["position_matched"], 0)
        self.assertEqual(res["matches"], [])

    def test_cand_table_group_key_uses_anchor_index_over_table_index(self) -> None:
        c0 = {"layer_sha256": "l1", "anchor": {"index": 0, "label": "Table S2"}}
        c1 = {"layer_sha256": "l1", "anchor": {"index": 1, "label": "Table S2"}}
        c2 = {"layer_sha256": "l1", "anchor": {"table_index": 3, "label": "Table 2"}}
        k0 = bench_stages._cand_table_group_key(c0)
        k1 = bench_stages._cand_table_group_key(c1)
        k2 = bench_stages._cand_table_group_key(c2)
        self.assertEqual(k0, ("l1", 0, "Table S2"))
        self.assertEqual(k1, ("l1", 1, "Table S2"))
        self.assertNotEqual(k0, k1)
        self.assertEqual(k2, ("l1", 3, "Table 2"))


if __name__ == "__main__":
    unittest.main()

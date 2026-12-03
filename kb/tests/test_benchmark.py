"""Unit tests for the paper intake benchmark harness."""
from __future__ import annotations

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
                        "ground_promoted_batch": {
                            "pre554_configurations": {"accuracy_among_decisions": 0.9, "abstention_rate": 0.2}
                        }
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
        bad_abs["metrics"]["stage4"]["implementations"]["ground_promoted_batch"]["pre554_configurations"]["abstention_rate"] = 0.25
        v_abs = bench_check.compare_against_baseline(bad_abs, baseline)
        self.assertFalse(v_abs["passed"])
        self.assertEqual(v_abs["regressions"][0]["key"], "stage4.ground_promoted_batch.pre554_configurations.abstention_rate")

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


if __name__ == "__main__":
    unittest.main()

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

        # Partial stage run against dev compares only the stages present.
        dev_partial = {
            "schema_version": sets["dev"]["schema_version"],
            "set": "dev",
            "stages": ["1"],
            "paper_counts": sets["dev"]["paper_counts"],
            "scorecard_sha256": "partial",
            "metrics": {"stage1": sets["dev"]["metrics"]["stage1"]},
        }
        verdict = bench_check.compare_against_baseline(dev_partial, doc)
        self.assertTrue(verdict["passed"])
        self.assertTrue(all(c["key"].startswith("stage1.") for c in verdict["changes"]))
        self.assertGreater(verdict["compared_count"], 0)
        self.assertEqual(verdict["hashes_checked"], 0)

        adj_dir = BENCH_DIR / "adjudication"
        for fname in (
            "precision_cells.jsonl",
            "attachment_disagreements.jsonl",
            "grounding_wrong_parents.jsonl",
            "qc_false_alarms.jsonl",
        ):
            self.assertTrue((adj_dir / fname).is_file(), f"Missing adjudication file {fname}")


if __name__ == "__main__":
    unittest.main()

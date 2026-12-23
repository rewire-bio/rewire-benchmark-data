"""Unit tests for the paper intake benchmark harness."""
from __future__ import annotations

import contextlib
import copy
import io
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import types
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
import publish as bench_publish  # noqa: E402
import select_papers as bench_select  # noqa: E402
import stages as bench_stages  # noqa: E402


def _full_baseline(scorecard: dict) -> dict:
    """A baseline holding the full metrics of one set, to test the metric comparator itself."""
    return {
        "schema_version": "intake-benchmark-baseline@1",
        "tolerances": bench_check.TOLERANCES,
        "sets": {scorecard["set"]: bench_check._strip_transient_cost(scorecard)},
    }


class TestSelectionAndCommon(unittest.TestCase):
    def test_committed_papers_jsonl_invariants(self) -> None:
        rows = bench_common.load_selected_papers(bench_common.PAPERS_PATH, split="all")
        self.assertEqual(len(rows), 121)
        self.assertEqual(len({r["source_id"] for r in rows}), 121)
        self.assertEqual(len({r["doi"].lower() for r in rows}), 121)

        dev_ids = {r["source_id"] for r in rows if r["split"] == "dev"}
        test_ids = {r["source_id"] for r in rows if r["split"] == "test"}
        # dev-gold: held-back papers moved out for the extraction gold standard (kb/gold/selection.json).
        dev_gold_ids = {r["source_id"] for r in rows if r["split"] == "dev-gold"}
        self.assertIn("2ome-lm-2025", dev_ids)
        self.assertIn("clape-smb-2024", dev_ids)
        self.assertNotIn("2ome-lm-2025", test_ids)
        self.assertNotIn("clape-smb-2024", test_ids)
        self.assertEqual(len(dev_ids), 40)
        self.assertEqual(len(test_ids) + len(dev_gold_ids), 81)
        self.assertLessEqual(len(dev_gold_ids), 5)

        for r in rows:
            self.assertIn(r["cohort"], ("v1", "v2"))
            self.assertGreaterEqual(r["number_of_gold_results"], 10)
            if r["source_id"] not in bench_select.DEV_PINNED_SOURCES:
                original = "test" if r["split"] == "dev-gold" else r["split"]
                self.assertEqual(original, bench_select.split_from_doi(r["doi"]))

    def test_cohort_v1_is_the_original_forty_papers(self) -> None:
        import hashlib

        v1 = bench_common.load_selected_papers(bench_common.PAPERS_PATH, cohort="v1")
        self.assertEqual(sum(1 for r in v1 if r["split"] == "dev"), 20)
        self.assertEqual(sum(1 for r in v1 if r["split"] in ("test", "dev-gold")), 20)
        ids = sorted((r["source_id"], "test" if r["split"] == "dev-gold" else r["split"]) for r in v1)
        self.assertEqual(
            hashlib.sha256(json.dumps(ids).encode("utf-8")).hexdigest(),
            "907153a683d73a3f9c6fb8f5b5d5a758896a37e6b7d833c627eac67e40e4eaa4",
        )

    def test_allocate_targets_proportional_with_floor(self) -> None:
        pool = {"html_403": 1, "html": 2, "jats_xml": 45, "pdf_only": 23, "spreadsheet_or_csv": 11}
        kept = {"html_403": 1, "html": 2, "jats_xml": 7, "pdf_only": 4, "spreadsheet_or_csv": 6}
        targets = bench_select.allocate_targets(pool, kept, 40)
        self.assertEqual(sum(targets.values()), 40)
        self.assertEqual(targets, {"html_403": 1, "html": 2, "jats_xml": 21, "pdf_only": 10, "spreadsheet_or_csv": 6})
        for s in pool:
            self.assertGreaterEqual(targets[s], kept[s])
            self.assertLessEqual(targets[s], pool[s])
        # A small stratum reaches the floor of 4 when its pool allows.
        floored = bench_select.allocate_targets({"a": 90, "b": 5}, {}, 20)
        self.assertEqual(floored["b"], 4)
        self.assertEqual(sum(floored.values()), 20)
        # A pool smaller than the target is taken whole.
        self.assertEqual(bench_select.allocate_targets({"a": 3, "b": 2}, {"a": 1}, 100), {"a": 3, "b": 2})

    def test_seen_in_development_flags(self) -> None:
        rows = bench_common.load_selected_papers(bench_common.PAPERS_PATH)
        seen = {r["source_id"] for r in rows if r.get("seen_in_development")}
        self.assertEqual(len(seen), 9)
        self.assertIn("rna-splicing-20261011-alavi2026-source-article", seen)
        self.assertIn("cell-type-20261009-source-wu2025-supp", seen)
        self.assertTrue(all(r["split"] == "test" for r in rows if r.get("seen_in_development")))

    def test_committed_baselines_and_docs_pass_held_back_allowlist(self) -> None:
        self.assertEqual(bench_check.allowlist_audit(BENCH_DIR, REPO_ROOT / "docs" / "intake-benchmark.md"), [])
        for name in ("baseline.json", "baseline-v1.json"):
            doc = json.loads((BENCH_DIR / name).read_text(encoding="utf-8"))
            for set_name, entry in doc["sets"].items():
                if set_name != "dev":
                    self.assertEqual(set(entry) - bench_publish.HELD_BACK_SET_KEYS, set(), (name, set_name))
        v1 = json.loads((BENCH_DIR / "baseline-v1.json").read_text(encoding="utf-8"))
        self.assertEqual(set(v1["sets"]), {"dev"})

    @staticmethod
    def _fixture_full_scorecard() -> tuple[dict, list[dict]]:
        papers = [
            {"source_id": "d1", "split": "dev", "stratum": "html"},
            {"source_id": "t1", "split": "test", "stratum": "html"},
            {"source_id": "t2", "split": "test", "stratum": "pdf_only"},
            {"source_id": "t3", "split": "test", "stratum": "html", "seen_in_development": True},
        ]
        fields = {f: {"agree": 3, "both_missing": 0, "compared": 4} for f in bench_publish.AGREEMENT_FIELDS}

        def rows(extra: dict) -> list[dict]:
            return [{"source_id": p["source_id"], "split": p["split"], "stratum": p["stratum"], **extra} for p in papers]

        scorecard = {
            "schema_version": "intake-benchmark-scorecard@1",
            "set": "all",
            "stages": ["1", "2", "3", "6", "7"],
            "paper_counts": {"total": 4, "dev": 1, "test": 3},
            "scorecard_sha256": "x" * 64,
            "input_hashes": {"store_sha256": "s", "code_sha256": "c"},
            "run_mode": {"fast": False, "paper_filter": None, "cache": False, "cohort": "all"},
            "metadata": {"benchmark_date": "2026-12-07", "python": "3.14"},
            "failed_stages": ["stage5"],
            "stage_status": {"stage5": {"status": "failed", "error": {"message": "ingest of t1 timed out", "traceback": "t1"}}},
            "cost": {
                "total_wall_seconds": 10.0,
                "workers": 2,
                "stage7": {"per_paper": rows({"candidates": 5, "kept_cells": 2})},
                "stages": {"stage5": {"breakdown_seconds": {"known_findings_per_item": [{"source_id": "t1", "kept_cells": 0}]}}},
            },
            "metrics": {
                "stage1": {"papers": rows({"candidates": 1}), "by_stratum": {"html": {"papers": 3}}},
                "stage2": {"per_paper": rows({"gold_results": 10, "matched_total": 4})},
                "stage3": {
                    "per_paper": rows({"matched_and_promoted": 2, "promoted_results": 3, "fields": fields}),
                    "drop_reasons_exact": {"no_metric_axis: header": 1},
                    "by_split": {"test": {"reasons": {"no_metric_axis": 1}}},
                },
                "stage6": {
                    "paper_hashes": {p["source_id"]: {"split": p["split"], "tool_agnostic_sha256": p["source_id"]} for p in papers},
                    "mismatches": [],
                },
            },
        }
        return scorecard, papers

    def test_publish_builder_emits_only_allowlisted_clean_totals(self) -> None:
        scorecard, papers = self._fixture_full_scorecard()
        base_hb = bench_check.committed_set(scorecard, papers)["held_back"]
        pub = bench_publish.published_scorecard(scorecard, papers, base_hb)
        self.assertEqual(bench_check.published_problems(pub, papers), [])
        self.assertEqual(bench_publish.contains_any(pub, {"t1", "t2", "t3"}), [])
        self.assertNotIn("t1", json.dumps(pub))
        hb = pub["held_back"]
        # Clean held-back papers only: t1 and t2, not the seen t3.
        self.assertEqual(hb["papers"], 2)
        self.assertEqual((hb["gold_results"], hb["found"], hb["found_and_promoted"], hb["promoted_results"]), (20, 8, 4, 6))
        self.assertEqual(hb["agreement"]["unit"], 0.75)
        self.assertEqual(hb["repeatability"], {"papers_checked": 2, "hashes_equal": 2})
        self.assertEqual(bench_publish.allowlist_problems(hb, bench_publish.HELD_BACK_ALLOWLIST, "held_back"), [])
        md = bench_publish.published_markdown(pub, bench_publish.seen_held_back_count(papers))
        for sid in ("t1", "t2", "t3"):
            self.assertNotIn(sid, md)
        committed = bench_check.committed_set(scorecard, papers)
        self.assertEqual(set(committed) - bench_publish.HELD_BACK_SET_KEYS, set())
        self.assertNotIn("seen", json.dumps(committed))

    def test_stage5_item_stops_on_ingest_timeout_without_naming_it(self) -> None:
        from unittest import mock

        def raised(sid: str, split: str) -> str:
            task = (sid, "k" * 64, [], [], {}, Path("."), Path("base.sqlite"), Path("scratch"), {}, {}, "h", split)
            with mock.patch.object(bench_stages, "read_archive_bytes", return_value=b"x"), mock.patch.object(
                bench_stages, "_run_paper_pipeline_isolated", return_value={"ingest_timeout": "spawnSync pdftotext ETIMEDOUT"}
            ):
                with self.assertRaises(bench_stages.IngestTimeoutError) as ctx:
                    bench_stages._evaluate_single_kf_item(task, None)  # type: ignore[arg-type]
            return str(ctx.exception)

        self.assertNotIn("held-back-sid", raised("held-back-sid", "test"))
        self.assertIn("a held-back paper", raised("held-back-sid", "test"))
        self.assertIn("dev-sid", raised("dev-sid", "dev"))
        self.assertIn("external-sid", raised("external-sid", "external"))

    def test_nothing_published_when_a_clean_paper_is_missing(self) -> None:
        scorecard, papers = self._fixture_full_scorecard()
        scorecard["failed_stages"] = []
        base = bench_check.committed_set(scorecard, papers)
        short = copy.deepcopy(scorecard)
        m = short["metrics"]
        m["stage2"]["per_paper"] = [r for r in m["stage2"]["per_paper"] if r["source_id"] != "t2"]
        m["stage3"]["per_paper"] = [r for r in m["stage3"]["per_paper"] if r["source_id"] != "t2"]
        m["stage6"]["paper_hashes"].pop("t2")
        pub = bench_publish.published_scorecard(short, papers, base["held_back"])
        self.assertIsNone(pub["held_back"])
        self.assertEqual(pub["held_back_withheld"], bench_publish.WITHHELD_MESSAGE)
        md = bench_publish.published_markdown(pub, 1)
        self.assertNotIn("gold", md)
        self.assertNotIn("found", md)
        res = bench_check.compare_held_back(short, base, papers)
        self.assertIsNone(res["current"])
        self.assertEqual(len(res["failures"]), 1)
        self.assertIn("(1 clean held-back paper(s) missing from the run)", res["failures"][0])
        for n in ("20", "8", "10"):
            self.assertNotIn(f" {n} ", res["failures"][0])
        # A papers.jsonl change of membership withholds totals too.
        flagged = [dict(p, seen_in_development=True) if p["source_id"] == "t2" else p for p in papers]
        self.assertIsNone(bench_publish.published_scorecard(scorecard, flagged, base["held_back"])["held_back"])
        # Publishing with no committed clean set to match shows no totals.
        self.assertIsNone(bench_publish.published_scorecard(scorecard, papers, {"membership_sha256": None})["held_back"])

    def test_membership_change_of_one_or_two_papers_is_refused(self) -> None:
        papers = [{"source_id": f"t{i}", "split": "test", "number_of_gold_results": 10 * (i + 1)} for i in range(5)]
        old_ids = {"t0", "t1", "t2", "t3"}
        new_ids = sorted(p["source_id"] for p in papers)
        old_hb = {"papers": 4, "membership_sha256": bench_publish.membership_sha256(sorted(old_ids)), "gold_results": 100}
        # t4 (gold 50) joins and gold moves by exactly 50: the difference is t4's own figures.
        new_hb = {"papers": 5, "membership_sha256": bench_publish.membership_sha256(new_ids), "gold_results": 150}
        self.assertIsNotNone(bench_check.membership_change_problem(old_hb, new_hb, papers, old_ids))
        # Gold also moved for unchanged papers in the same change: allowed.
        self.assertIsNone(bench_check.membership_change_problem(old_hb, dict(new_hb, gold_results=153), papers, old_ids))
        # Totals withheld for this write (--accept-membership-change): allowed.
        withheld = {k: new_hb[k] for k in ("papers", "membership_sha256")}
        self.assertIsNone(bench_check.membership_change_problem(old_hb, withheld, papers, old_ids))
        # Same membership: nothing to check.
        self.assertIsNone(bench_check.membership_change_problem(new_hb, new_hb, papers, set(new_ids)))

    def test_two_withheld_steps_still_compare_with_the_last_full_write(self) -> None:
        import subprocess

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "kb/benchmark").mkdir(parents=True)

            def git(*args: str) -> None:
                subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)

            git("init", "-q")
            git("config", "user.email", "t@example.org")
            git("config", "user.name", "T")

            def commit(n_clean: int, full: bool) -> list[dict]:
                papers = [{"source_id": f"t{i}", "split": "test", "number_of_gold_results": 10} for i in range(n_clean)]
                ids = sorted(p["source_id"] for p in papers)
                hb = {"papers": n_clean, "membership_sha256": bench_publish.membership_sha256(ids)}
                if full:
                    hb.update({"gold_results": 10 * n_clean, "found": n_clean})
                (root / "kb/benchmark/papers.jsonl").write_text("".join(json.dumps(p) + "\n" for p in papers), encoding="utf-8")
                (root / "kb/benchmark/baseline.json").write_text(json.dumps({"sets": {"all": {"held_back": hb}}}), encoding="utf-8")
                git("add", "-A")
                git("commit", "-q", "-m", f"{n_clean} {full}")
                return papers

            commit(4, True)   # last full write: t0..t3
            commit(5, False)  # t4 joins, totals withheld
            papers = commit(6, False)  # t5 joins, totals withheld
            old_hb, old_ids = bench_check.last_full_held_back("HEAD", "all", root)
            self.assertEqual(old_hb["papers"], 4)
            self.assertEqual(old_ids, {"t0", "t1", "t2", "t3"})
            # A full write over t0..t5 differs from the last full write by 2 papers whose gold explains
            # the whole move, so it would give their own figures.
            ids6 = sorted(p["source_id"] for p in papers)
            full6 = {"papers": 6, "membership_sha256": bench_publish.membership_sha256(ids6), "gold_results": 60, "found": 6}
            self.assertIsNotNone(bench_check.membership_change_problem(old_hb, full6, papers, old_ids))
            # After a third paper joins, the full write is allowed.
            papers7 = papers + [{"source_id": "t6", "split": "test", "number_of_gold_results": 10}]
            ids7 = sorted(p["source_id"] for p in papers7)
            full7 = {"papers": 7, "membership_sha256": bench_publish.membership_sha256(ids7), "gold_results": 70, "found": 7}
            self.assertIsNone(bench_check.membership_change_problem(old_hb, full7, papers7, old_ids))

    def test_count_falls_ignores_values(self) -> None:
        def sc(share: float) -> dict:
            return {"metrics": {"stage1": {"overall": {"papers": 4, "table_share": share, "candidate_share": 0.5}}}}

        self.assertEqual(bench_check.count_falls(sc(0.4), sc(0.5)), 1)
        self.assertEqual(bench_check.count_falls(sc(0.5), sc(0.5)), 0)

    def test_only_one_file_carries_held_back(self) -> None:
        self.assertEqual(bench_check.held_back_carriers(), ["kb/benchmark/baseline.json"])

    def test_allowlist_audit_flags_extra_held_back_keys(self) -> None:
        test_ids = {"t1"}
        bad = {"sets": {"all": {"set": "all", "held_back": {"papers": 5, "by_stratum": {}}, "metrics": {}}}}
        problems = bench_check.baseline_doc_problems("b.json", bad, test_ids)
        self.assertTrue(any("held_back.by_stratum" in p for p in problems), problems)
        self.assertTrue(any("all.metrics" in p for p in problems), problems)
        leaky_dev = {"sets": {"dev": {"metrics": {"stage1": {"papers": [{"source_id": "t1", "split": "test"}]}}}}}
        self.assertEqual(len(bench_check.baseline_doc_problems("b.json", leaky_dev, test_ids)), 2)
        cohort = {"cohort": "v1", "sets": {"all": {"set": "all", "held_back": {"papers": 5}}}}
        self.assertTrue(any("cohort baseline" in p for p in bench_check.baseline_doc_problems("b.json", cohort, test_ids)))

    def test_held_back_gate_on_committed_totals(self) -> None:
        scorecard, papers = self._fixture_full_scorecard()
        scorecard["failed_stages"] = []
        base = bench_check.committed_set(scorecard, papers)
        self.assertEqual(bench_check.compare_held_back(scorecard, base, papers)["failures"], [])
        worse = copy.deepcopy(scorecard)
        for r in worse["metrics"]["stage2"]["per_paper"]:
            r["matched_total"] = 1
        self.assertTrue(any("recall_headline fell" in f for f in bench_check.compare_held_back(worse, base, papers)["failures"]))
        flaky = copy.deepcopy(scorecard)
        flaky["metrics"]["stage6"]["mismatches"] = [{"source_id": "t1"}]
        self.assertTrue(any("repeatability" in f for f in bench_check.compare_held_back(flaky, base, papers)["failures"]))
        failed = copy.deepcopy(scorecard)
        failed["failed_stages"] = ["stage5"]
        self.assertIn("failed stages: stage5", bench_check.compare_held_back(failed, base, papers)["failures"])

    def test_cohort_scorecard_only_matches_its_own_baseline(self) -> None:
        full = {"run_mode": {"cohort": "all"}}
        v1 = {"run_mode": {"cohort": "v1"}}
        self.assertIsNone(bench_check.cohort_mismatch_reason(full, {}, Path("kb/benchmark/baseline.json")))
        self.assertIsNotNone(bench_check.cohort_mismatch_reason(v1, None, Path("kb/benchmark/baseline.json")))
        self.assertIsNotNone(bench_check.cohort_mismatch_reason(full, None, Path("kb/benchmark/baseline-v1.json")))
        self.assertIsNone(bench_check.cohort_mismatch_reason(v1, {"cohort": "v1"}, Path("kb/benchmark/baseline-v1.json")))
        self.assertIsNotNone(bench_check.cohort_mismatch_reason(v1, {}, Path("kb/benchmark/baseline-v1.json")))

    def test_cohort_v2_keeps_v1_rows_and_one_row_per_doi(self) -> None:
        def row(sid: str, doi: str, stratum: str, subtype: str, split: str) -> dict:
            return {
                "source_id": sid, "doi": doi, "stratum": stratum, "subtype": subtype, "split": split,
                "archive_key": sid, "number_of_gold_results": 10, "mirrors": [], "media_type": "",
                "bytes": 0, "origin": "", "selection_rule": f"r:{stratum}",
            }

        v1_rows = [dict(row("kept", "10.1/kept", "jats_xml", "jats_table_grid", "dev"), cohort="v1")]
        buckets = {
            ("jats_xml", "jats_table_grid", "dev"): [
                row("kept", "10.1/kept", "jats_xml", "jats_table_grid", "dev"),
                row("both-xml", "10.1/both", "jats_xml", "jats_table_grid", "dev"),
            ],
            ("spreadsheet_or_csv", "xlsx", "dev"): [row("both-xlsx", "10.1/both", "spreadsheet_or_csv", "xlsx", "dev")],
        }
        added, report = bench_select.select_cohort_v2(v1_rows, buckets)
        self.assertEqual([r["source_id"] for r in added], ["both-xml"])
        self.assertEqual(added[0]["cohort"], "v2")
        self.assertEqual(report["dev"]["pool_by_stratum"]["jats_xml"], 2)
        self.assertEqual(report["dev"]["pool_by_stratum"]["spreadsheet_or_csv"], 0)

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
        baseline = _full_baseline(base_sc)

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

    def test_stage5_resume_requires_the_same_promoted_batches(self) -> None:
        from unittest import mock
        import run as bench_run

        calls: list[int] = []

        def fake_stage5(**kwargs):
            calls.append(len(kwargs["paper_promoted_cache"]))
            return {"stage5": {"split": "all"}, "false_alarm_sample": [], "timing_s": {}}

        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._build_git_fixture_repo(td)
            out_dir = Path(td) / "out_s5"

            def run(resume: bool) -> None:
                with mock.patch.object(bench_run, "run_stage5_quality_checks", side_effect=fake_stage5), mock.patch.object(
                    bench_run, "format_scorecard_markdown", return_value=""
                ):
                    bench_run.run_benchmark(
                        root=root, papers_path=papers_path, split="all", stages=["1", "5"], out_dir=out_dir, resume=resume
                    )

            run(False)
            run(True)
            self.assertEqual(len(calls), 1, "an unchanged resume reuses Stage 5")
            # A paper's promoted batch changes (for example it was missing when Stage 5 last ran).
            ckpt = sorted((out_dir / "papers").glob("*.json"))[0]
            doc = json.loads(ckpt.read_text(encoding="utf-8"))
            doc["promoted_cache_entry"] = {"split": "dev", "batch_records": [{"id": "new"}]}
            ckpt.write_text(json.dumps(doc), encoding="utf-8")
            run(True)
            self.assertEqual(len(calls), 2, "a changed promoted batch reruns Stage 5")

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
        baseline = _full_baseline(full_sc)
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
        empty_base = _full_baseline({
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
        self.assertEqual(sum(1 for t in kf_dev["targets"] if t["has_implemented_check"]), 7)
        # A cohort run never brings a held-back finding into the dev set, whichever cohort its paper is in,
        # and a finding is held back when any of its sources shares a DOI with a held-back paper.
        papers = bench_common.load_selected_papers(bench_common.PAPERS_PATH)
        test_sids = {p["source_id"] for p in papers if p["split"] == "test"}
        test_dois = {p["doi"].lower() for p in papers if p["split"] == "test"}

        def touches_test(item: dict) -> bool:
            for sid in [item.get("source_id"), *(item.get("all_source_ids") or [])]:
                if sid in test_sids:
                    return True
                doi = str(((snap.sources_by_id.get(sid) or {}).get("attributes") or {}).get("doi") or "").lower()
                if doi in test_dois:
                    return True
            return False

        for cohort in ("all", "v1", "v2"):
            kf = bench_gold.build_stage5_known_findings(REPO_ROOT, snap, split="dev", cohort=cohort)
            items = kf["targets"] + kf["negative_controls"] + kf["no_check_implemented_targets"] + kf["massspecgym_design_set"]
            self.assertEqual([i["finding_id"] for i in items if touches_test(i)], [], cohort)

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

        papers = [{"source_id": "dev-p", "split": "dev"}, {"source_id": "test-p-secret", "split": "test"}]
        baseline = bench_check.build_baseline_document(full_all, papers=papers)
        entry = baseline["sets"]["all"]
        self.assertNotIn("metrics", entry)
        self.assertEqual(set(entry) - bench_publish.HELD_BACK_SET_KEYS, set())
        self.assertNotIn("test-p-secret", json.dumps(entry))
        # This fixture lacks Stage 3 rows for its held-back paper, so the clean set is incomplete
        # and no totals are committed.
        self.assertIsNone(entry["held_back"])
        self.assertEqual(entry["held_back_withheld"], bench_publish.WITHHELD_MESSAGE)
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


class TestFastLoopCaches(unittest.TestCase):
    def _make_mock_repo(self, td: str) -> tuple[Path, Path]:
        import gzip

        xml_bytes = (REPO_ROOT / "kb/tests/fixtures/ingest_paper/paper.xml").read_bytes()
        xml_sha = bench_common.sha256_bytes(xml_bytes)

        root = Path(td) / "repo"
        root.mkdir()
        for rel in ("prompts", "shared", "scripts", "lib", "data/vocab", "data/ontology", "node_modules", "package.json", "tsconfig.json"):
            if (REPO_ROOT / rel).exists():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                os.symlink(REPO_ROOT / rel, root / rel)
        shutil.copytree(REPO_ROOT / "kb", root / "kb", ignore=shutil.ignore_patterns("__pycache__", "build"))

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
        papers_path = Path(td) / "papers.jsonl"
        papers_path.write_text(
            json.dumps({"source_id": "mock-xml", "doi": "10.1000/xml", "archive_key": xml_sha, "stratum": "jats_xml", "subtype": "jats_table_grid", "split": "dev", "number_of_gold_results": 1, "mirrors": [], "media_type": "application/xml"}) + "\n",
            encoding="utf-8",
        )
        return root, papers_path

    @staticmethod
    def _copy_linked_inputs(root: Path, rels: tuple[str, ...]) -> None:
        """Replace links into the real repository with copies, so a test can edit them."""
        for rel in rels:
            dst = root / rel
            if dst.is_symlink():
                dst.unlink()
                if (REPO_ROOT / rel).is_dir():
                    shutil.copytree(REPO_ROOT / rel, dst)
                else:
                    shutil.copyfile(REPO_ROOT / rel, dst)

    @contextlib.contextmanager
    def _fast_tools(self):
        """Let fast mode start where tsx or pdftotext is not installed; ingest then uses the Python readers."""
        from unittest import mock
        import run as bench_run

        if bench_stages.kb_ingest.tsx_bin() is not None and shutil.which("pdftotext") is not None:
            yield
        else:
            with mock.patch.object(bench_run, "_check_fast_tools", return_value=None):
                yield

    def _fast_run(self, root: Path, papers_path: Path, out_dir: Path, cache_dir: Path, **kwargs: object) -> dict[str, object]:
        import run as bench_run

        with self._fast_tools():
            return bench_run.run_benchmark(
                root=root, papers_path=papers_path, split="dev", out_dir=out_dir, workers=1, fast=True, cache_dir=cache_dir, **kwargs
            )

    def test_store_stat_cache_and_base_sqlite_staleness(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, _ = self._make_mock_repo(td)
            cache_dir = Path(td) / "cache"
            h1 = bench_common.compute_input_hashes(root, cache_dir=cache_dir)
            h1_again = bench_common.compute_input_hashes(root, cache_dir=cache_dir)
            self.assertEqual(h1["store_sha256"], h1_again["store_sha256"])

            db1, hit1, key1 = bench_common.ensure_cached_base_sqlite(root, cache_dir, h1["store_sha256"])
            self.assertFalse(hit1)
            self.assertTrue(db1.is_file())

            _, hit2, key2 = bench_common.ensure_cached_base_sqlite(root, cache_dir, h1["store_sha256"])
            self.assertTrue(hit2)
            self.assertEqual(key1, key2)

            # Mutating migrate.py invalidates base sqlite key without touching store.
            migrate_path = root / "kb/migrate.py"
            migrate_path.write_text(migrate_path.read_text(encoding="utf-8") + "\n# stale\n", encoding="utf-8")
            _, hit3, key3 = bench_common.ensure_cached_base_sqlite(root, cache_dir, h1["store_sha256"])
            self.assertFalse(hit3)
            self.assertNotEqual(key1, key3)
            self.assertEqual(len(list((cache_dir / "base").rglob("*.sqlite"))), 1)

            # Mutating a store file invalidates the stat-cached store hash and sqlite cache.
            datasets_path = root / "data/entities/datasets.jsonl"
            datasets_path.write_text(
                json.dumps({"id": "ds-1", "kind": "dataset", "name": "D1", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {}}) + "\n",
                encoding="utf-8",
            )
            h2 = bench_common.compute_input_hashes(root, cache_dir=cache_dir)
            self.assertNotEqual(h1["store_sha256"], h2["store_sha256"])
            _, hit4, key4 = bench_common.ensure_cached_base_sqlite(root, cache_dir, h2["store_sha256"])
            self.assertFalse(hit4)
            self.assertNotEqual(key3, key4)
            self.assertEqual(len(list((cache_dir / "base").rglob("*.sqlite"))), 1)

    def test_base_bundle_warm_hit_skips_snapshot_load_and_invalidates(self) -> None:
        from unittest import mock
        import run as bench_run

        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._make_mock_repo(td)
            cache_dir = Path(td) / "cache"
            out1 = Path(td) / "out1"
            out2 = Path(td) / "out2"
            out3 = Path(td) / "out3"

            sc1 = self._fast_run(root, papers_path, out1, cache_dir)
            self.assertFalse(sc1["cost"]["stages"]["base_db_build"]["cached"])
            self.assertFalse(sc1["cost"]["stages"]["base_db_build"]["bundle_cached"])

            with mock.patch.object(bench_common.StoreSnapshot, "load", side_effect=AssertionError("unexpected StoreSnapshot.load")):
                sc2 = self._fast_run(root, papers_path, out2, cache_dir)
            self.assertTrue(sc2["cost"]["stages"]["base_db_build"]["cached"])
            self.assertTrue(sc2["cost"]["stages"]["base_db_build"]["bundle_cached"])
            self.assertEqual(sc1["scorecard_sha256"], sc2["scorecard_sha256"])

            # Mutating gold.py in the mock root invalidates base_bundle_cache_key and prunes old pkl files.
            gold_path = root / "kb/benchmark/gold.py"
            gold_path.write_text(gold_path.read_text(encoding="utf-8") + "\n# stale\n", encoding="utf-8")
            sc3 = self._fast_run(root, papers_path, out3, cache_dir)
            self.assertTrue(sc3["cost"]["stages"]["base_db_build"]["cached"])
            self.assertFalse(sc3["cost"]["stages"]["base_db_build"]["bundle_cached"])
            self.assertEqual(len(list((cache_dir / "base_cache").rglob("*.pkl"))), 2)

    def test_audit_reduced_before_matches_two_pass_and_memo_staleness(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            root, _ = self._make_mock_repo(td)
            base_db = Path(td) / "base.sqlite"
            bench_common.build_base_sqlite(root, base_db)
            cache_dir = Path(td) / "cache"
            store_sha = bench_common.compute_input_hashes(root, cache_dir=cache_dir)["store_sha256"]
            audit_hashes = bench_stages._audit_code_hashes(root)

            def two_pass(conn: sqlite3.Connection, work_dir: Path, recs: list[dict[str, object]], psids: set[str]) -> dict[str, object]:
                proxy = bench_common.IsolatedSqliteConnectionProxy(conn)
                akw = {
                    "boards_path": work_dir / "_bench_absent/boards.json",
                    "discrepancies_path": work_dir / "_bench_absent/discrepancies.json",
                    "archive_cache": work_dir / "data/archive/cache",
                }
                before_res = bench_stages.kb_audit.run_audits(proxy, work_dir, **akw)
                conn.execute("SAVEPOINT twopass")
                try:
                    bench_stages.kb_promote.insert_records_into_db(proxy, work_dir, recs, paper_source_ids=psids)
                    after_res = bench_stages.kb_audit.run_audits(proxy, work_dir, **akw)
                finally:
                    conn.execute("ROLLBACK TO SAVEPOINT twopass")
                    conn.execute("RELEASE SAVEPOINT twopass")
                b_map = bench_stages._finding_sigs(before_res)
                a_map = bench_stages._finding_sigs(after_res)
                batch_ids = {r["id"] for r in recs}
                nf = {}
                for aid in sorted(a_map):
                    _, a_sigs = a_map[aid]
                    _, b_sigs = b_map.get(aid, ("not checked", {}))
                    added = [v for k, v in sorted(a_sigs.items()) if k not in b_sigs and (set(v["record_ids"]) & batch_ids)]
                    if added:
                        nf[aid] = added
                return {"checked": True, "new_findings": nf, "statuses": {aid: a_map[aid][0] for aid in sorted(a_map)}}

            work_dir = Path(td) / "work"
            for rel in bench_common.WRITABLE_DATA_SUBDIRS:
                (work_dir / rel).mkdir(parents=True, exist_ok=True)

            mem_conn = bench_common.clone_sqlite_to_memory(base_db)
            try:
                # 1. Clean batch: no finding touches batch so only 1 run_audits pass runs (never only=set()).
                clean_recs = [
                    {
                        "id": "res-clean-1",
                        "kind": "result",
                        "name": "Clean result",
                        "status": "source_checked",
                        "facets": {},
                        "source_ids": ["mock-xml"],
                        "links": [{"relation": "evaluation", "target_id": "ev-mock"}],
                        "attributes": {
                            "metric": "auprc",
                            "metric_direction": "higher",
                            "unit": "fraction",
                            "printed_value": "0.85",
                            "numeric_value": "0.85",
                            "source_locator": "Table 1, row 2",
                        },
                    }
                ]
                exp_clean = two_pass(mem_conn, work_dir, clean_recs, {"mock-xml"})
                orig_run_audits = bench_stages.kb_audit.run_audits
                call_onlys: list[object] = []

                def spy_audits(*args, **kwargs):
                    call_onlys.append(kwargs.get("only"))
                    return orig_run_audits(*args, **kwargs)

                with mock.patch.object(bench_stages.kb_audit, "run_audits", side_effect=spy_audits):
                    got_clean, mode_clean = bench_stages._execute_worker_batch_audit(
                        mem_conn=mem_conn,
                        root_dir=work_dir,
                        records=clean_recs,
                        paper_source_ids={"mock-xml"},
                        removed_ids=set(),
                        cache_dir=None,
                        store_sha256="",
                        audit_code_hashes=None,
                    )
                self.assertEqual(got_clean, exp_clean)
                self.assertEqual(call_onlys, [None])
                self.assertEqual(mode_clean, "reduced")

                # 2. Seeded finding batch (unparented config): reduced before-pass matches 2-pass AND populates split before-memo.
                def make_unparented_batch(suffix: str, label: str) -> list[dict[str, object]]:
                    cfg_id = f"cfg-unparented-{suffix}"
                    ev_id = f"ev-unparented-{suffix}"
                    res_id = f"res-unparented-{suffix}"
                    return [
                        {
                            "id": cfg_id,
                            "kind": "configuration",
                            "name": label,
                            "status": "source_checked",
                            "facets": {},
                            "source_ids": ["mock-xml"],
                            "links": [],
                            "attributes": {"reported_name": label},
                        },
                        {
                            "id": ev_id,
                            "kind": "evaluation",
                            "name": f"Eval {suffix}",
                            "status": "source_checked",
                            "facets": {},
                            "source_ids": ["mock-xml"],
                            "links": [{"relation": "system", "target_id": cfg_id}],
                            "attributes": {"comparison": {"split": "test"}},
                        },
                        {
                            "id": res_id,
                            "kind": "result",
                            "name": f"Res {suffix}",
                            "status": "source_checked",
                            "facets": {},
                            "source_ids": ["mock-xml"],
                            "links": [{"relation": "evaluation", "target_id": ev_id}],
                            "attributes": {
                                "metric": "auroc",
                                "metric_direction": "higher",
                                "unit": "fraction",
                                "printed_value": "0.88",
                                "numeric_value": "0.88",
                                "source_locator": f"Table 1, row {suffix}",
                            },
                        },
                    ]

                bad_recs = make_unparented_batch("seed1", "OrphanModel-Base")
                exp_bad = two_pass(mem_conn, work_dir, bad_recs, {"mock-xml"})
                self.assertIn("unparented-configurations", exp_bad["new_findings"])

                got_bad_1, mode_1 = bench_stages._execute_worker_batch_audit(
                    mem_conn=mem_conn,
                    root_dir=work_dir,
                    records=bad_recs,
                    paper_source_ids={"mock-xml"},
                    removed_ids=set(),
                    cache_dir=cache_dir,
                    store_sha256=store_sha,
                    audit_code_hashes=audit_hashes,
                )
                self.assertEqual(got_bad_1, exp_bad)
                self.assertEqual(mode_1, "reduced")

                # Full memo hit: neither run_audits nor insert_records_into_db is called.
                with mock.patch.object(bench_stages.kb_audit, "run_audits", side_effect=AssertionError("audit should be memoized")), mock.patch.object(
                    bench_stages.kb_promote, "insert_records_into_db", side_effect=AssertionError("insert should be memoized")
                ):
                    got_bad_2, mode_2 = bench_stages._execute_worker_batch_audit(
                        mem_conn=mem_conn,
                        root_dir=work_dir,
                        records=bad_recs,
                        paper_source_ids={"mock-xml"},
                        removed_ids=set(),
                        cache_dir=cache_dir,
                        store_sha256=store_sha,
                        audit_code_hashes=audit_hashes,
                    )
                self.assertEqual(got_bad_2, exp_bad)
                self.assertEqual(mode_2, "full_memo")

                # Changing a batch field hits before-memo (runs after pass once, zero before pass).
                bad_recs_2 = make_unparented_batch("seed2", "OrphanModel-Large")
                before_calls: list[object] = []

                def spy_before(*args, **kwargs):
                    before_calls.append(kwargs.get("only"))
                    return orig_run_audits(*args, **kwargs)

                with mock.patch.object(bench_stages.kb_audit, "run_audits", side_effect=spy_before):
                    got_bad_3, mode_3 = bench_stages._execute_worker_batch_audit(
                        mem_conn=mem_conn,
                        root_dir=work_dir,
                        records=bad_recs_2,
                        paper_source_ids={"mock-xml"},
                        removed_ids=set(),
                        cache_dir=cache_dir,
                        store_sha256=store_sha,
                        audit_code_hashes=audit_hashes,
                    )
                self.assertEqual(mode_3, "before_memo")
                self.assertEqual(before_calls, [None])
                self.assertEqual(got_bad_3, two_pass(mem_conn, work_dir, bad_recs_2, {"mock-xml"}))

                # Reordering attribute dict keys must miss full_memo (insert_records_into_db persists attribute_order).
                reordered = [
                    {
                        "id": "res-attr-order",
                        "kind": "result",
                        "name": "Order test",
                        "status": "source_checked",
                        "facets": {},
                        "source_ids": ["mock-xml"],
                        "links": [{"relation": "evaluation", "target_id": "ev-mock"}],
                        "attributes": {"reported_name": "A", "metric": "auroc"},
                    }
                ]
                _, m_ord1 = bench_stages._execute_worker_batch_audit(
                    mem_conn=mem_conn, root_dir=work_dir, records=reordered,
                    paper_source_ids={"mock-xml"}, removed_ids=set(),
                    cache_dir=cache_dir, store_sha256=store_sha, audit_code_hashes=audit_hashes,
                )
                self.assertNotEqual(m_ord1, "full_memo")
                reordered_swapped = [{**reordered[0], "attributes": {"metric": "auroc", "reported_name": "A"}}]
                _, m_ord2 = bench_stages._execute_worker_batch_audit(
                    mem_conn=mem_conn, root_dir=work_dir, records=reordered_swapped,
                    paper_source_ids={"mock-xml"}, removed_ids=set(),
                    cache_dir=cache_dir, store_sha256=store_sha, audit_code_hashes=audit_hashes,
                )
                self.assertNotEqual(m_ord2, "full_memo")

                # Staleness on removed_ids, paper_source_ids, sources.jsonl, store_sha256, and kb/discrepancies.py.
                for label in ("removed_ids", "paper_source_ids", "sources", "store_sha", "discrepancies"):
                    r_ids = {"extra-removed"} if label == "removed_ids" else set()
                    p_ids = {"mock-xml", "extra-src"} if label == "paper_source_ids" else {"mock-xml"}
                    s_sha = "deadbeef" * 8 if label == "store_sha" else store_sha
                    if label == "sources":
                        (work_dir / "data/entities/sources.jsonl").write_text('{"id":"src-x","kind":"source"}\n', encoding="utf-8")
                    if label == "discrepancies":
                        dp = root / "kb/discrepancies.py"
                        dp.write_text(dp.read_text(encoding="utf-8") + "\n# audit stale\n", encoding="utf-8")
                        ah = bench_stages._audit_code_hashes(root)
                    else:
                        ah = audit_hashes
                    _, m_stale = bench_stages._execute_worker_batch_audit(
                        mem_conn=mem_conn, root_dir=work_dir, records=bad_recs,
                        paper_source_ids=p_ids, removed_ids=r_ids,
                        cache_dir=cache_dir, store_sha256=s_sha, audit_code_hashes=ah,
                    )
                    self.assertNotEqual(m_stale, "full_memo", f"Expected full memo miss when mutating {label}")
            finally:
                mem_conn.close()

    def test_cache_keys_change_with_each_input_alone(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            root, _ = self._make_mock_repo(td)
            self._copy_linked_inputs(
                root, ("scripts", "shared", "lib", "data/vocab", "data/ontology", "package.json", "tsconfig.json")
            )

            def check(key_fn, rel: str, *, in_key: bool = True) -> None:
                path = root / rel
                original = path.read_bytes()
                before = key_fn()
                path.write_bytes(original + b"\n")
                try:
                    changed = key_fn()
                finally:
                    path.write_bytes(original)
                self.assertEqual(key_fn(), before, f"{rel}: key did not return after the file was restored")
                if in_key:
                    self.assertNotEqual(before, changed, f"{rel} is not in the cache key")
                else:
                    self.assertEqual(before, changed, f"{rel} should not be in the cache key")

            def rel_of(path: Path) -> str:
                return path.relative_to(root).as_posix()

            with mock.patch.object(
                bench_stages.kb_ingest,
                "tool_versions",
                return_value={"kb_ingest": "1", "python": "3.14", "pipeline": "ts-archive-layers-extract", "node": "v22.0.0", "pdftotext": "24.02.0"},
            ):
                def ts_key() -> str:
                    return bench_stages.ingest_code_cache_key(root, bench_date=bench_stages.BENCHMARK_DATE, use_ts=True)

                def py_key() -> str:
                    return bench_stages.ingest_code_cache_key(root, bench_date=bench_stages.BENCHMARK_DATE, use_ts=False)

                for rel in (
                    "kb/ingest.py",
                    "kb/identity.py",
                    "scripts/archive/cli.ts",
                    "scripts/omics/records.ts",
                    rel_of(sorted((root / "shared").rglob("*.ts"))[0]),
                    "lib/omics-profile.ts",
                    rel_of(sorted((root / "data/vocab").glob("*.ttl"))[0]),
                    rel_of(sorted(p for p in (root / "data/ontology").rglob("*") if p.is_file())[0]),
                    "package.json",
                    "tsconfig.json",
                ):
                    check(ts_key, rel)
                # With tsx present kb/ingest.py never calls kb/extract.py; without it the Python readers are used.
                check(ts_key, "kb/extract.py", in_key=False)
                check(py_key, "kb/extract.py")
                check(py_key, "shared/omics/extract/metric-heading-rules.json")
                self.assertNotEqual(ts_key(), bench_stages.ingest_code_cache_key(root, bench_date="2026-12-04", use_ts=True))
                self.assertNotEqual(ts_key(), py_key())

            check(lambda: bench_common.base_sqlite_cache_key(root, "store"), "kb/migrate.py")
            self.assertNotEqual(
                bench_common.base_sqlite_cache_key(root, "store"), bench_common.base_sqlite_cache_key(root, "other store")
            )

            def bundle_key() -> str:
                return bench_stages.base_bundle_cache_key(root, "base", "papers")

            for rel in (
                "kb/paper_pipeline.py",
                "kb/ground.py",
                "kb/grounding_rules.py",
                "kb/benchmark/stages.py",
                "kb/benchmark/common.py",
                "kb/benchmark/gold.py",
                "shared/omics/extract/metric-heading-rules.json",
            ):
                check(bundle_key, rel)
            self.assertNotEqual(bundle_key(), bench_stages.base_bundle_cache_key(root, "other base", "papers"))
            self.assertNotEqual(bundle_key(), bench_stages.base_bundle_cache_key(root, "base", "other papers"))

            for rel in ("kb/audit.py", "kb/audits/split_studies.py", "kb/discrepancies.py", "kb/queries.py"):
                check(lambda: bench_stages._audit_code_hashes(root)["audit_closure_sha256"], rel)

    def test_ingest_cache_staleness_corruption_and_fast_preflight(self) -> None:
        from unittest import mock
        import run as bench_run

        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._make_mock_repo(td)
            cache_dir = Path(td) / "cache"

            def run(name: str) -> dict[str, object]:
                return self._fast_run(root, papers_path, Path(td) / name, cache_dir)

            sc1 = run("out1")
            p1 = sc1["cost"]["stage7"]["per_paper"][0]
            self.assertFalse(p1["ingest_cached"])

            with mock.patch.object(bench_stages.kb_ingest, "ingest", side_effect=AssertionError("ingest should hit cache")):
                sc2 = run("out2")
            p2 = sc2["cost"]["stage7"]["per_paper"][0]
            self.assertTrue(p2["ingest_cached"])
            self.assertEqual(p2["breakdown_s"]["ingest"], 0.0)
            self.assertEqual(sc1["scorecard_sha256"], sc2["scorecard_sha256"])

            # The cache is warm and kb/ingest.py is the only file edited, so a miss here is caused by that edit.
            ingest_py = root / "kb/ingest.py"
            ingest_py.write_text(ingest_py.read_text(encoding="utf-8") + "\n# ingest stale\n", encoding="utf-8")
            sc3 = run("out3")
            self.assertFalse(sc3["cost"]["stage7"]["per_paper"][0]["ingest_cached"])
            self.assertTrue(run("out3b")["cost"]["stage7"]["per_paper"][0]["ingest_cached"])

            # A corrupt entry is not served: the run falls back to a cold ingest and replaces the entry.
            entry_dirs = [d for d in (cache_dir / "ingest").iterdir() if d.is_dir()]
            self.assertGreaterEqual(len(entry_dirs), 1)
            latest_entry = max(entry_dirs, key=lambda d: d.stat().st_mtime)
            cand_cached = latest_entry / "out/candidates.jsonl"
            cand_cached.write_bytes(cand_cached.read_bytes() + b"\n")
            sc4 = run("out4")
            self.assertFalse(sc4["cost"]["stage7"]["per_paper"][0]["ingest_cached"])
            self.assertEqual(sc1["scorecard_sha256"], sc4["scorecard_sha256"])
            sc5 = run("out5")
            self.assertTrue(sc5["cost"]["stage7"]["per_paper"][0]["ingest_cached"])
            self.assertEqual(sc1["scorecard_sha256"], sc5["scorecard_sha256"])
            self.assertEqual([d.name for d in (cache_dir / "ingest").iterdir() if d.name.startswith(".")], [])

            # --fast scores the development papers unless the held-back half is asked for by name.
            for held_back in ("all", "test"):
                with self.assertRaisesRegex(ValueError, "include-held-back"):
                    bench_run.run_benchmark(
                        root=root, papers_path=papers_path, split=held_back, out_dir=Path(td) / "out-held", workers=1, fast=True, cache_dir=cache_dir
                    )
            with self._fast_tools(), self.assertRaisesRegex(ValueError, "Unknown --paper"):
                bench_run.run_benchmark(
                    root=root, papers_path=papers_path, split="all", out_dir=Path(td) / "out-held", workers=1, fast=True,
                    cache_dir=cache_dir, include_held_back=True, paper_ids=["missing-id"],
                )
            self.assertFalse((Path(td) / "out-held").exists())

            # Fast-mode preflight checks must abort cleanly on ARCHIVE_CACHE, missing tsx, missing pdftotext, bad stage, or missing cache bytes.
            with mock.patch.dict(os.environ, {"ARCHIVE_CACHE": str(Path(td) / "ext_cache")}):
                with self.assertRaises(RuntimeError):
                    bench_run.run_benchmark(
                        root=root, papers_path=papers_path, split="dev", out_dir=Path(td) / "out5", workers=1, fast=True, cache_dir=cache_dir
                    )
            with mock.patch.dict(os.environ, {}, clear=False):
                os.environ.pop("ARCHIVE_CACHE", None)
                with mock.patch.object(bench_run.kb_ingest, "tsx_bin", return_value=None):
                    with self.assertRaises(RuntimeError):
                        bench_run.run_benchmark(
                            root=root, papers_path=papers_path, split="dev", out_dir=Path(td) / "out6", workers=1, fast=True, cache_dir=cache_dir
                        )
                with mock.patch.object(bench_run.kb_ingest, "tsx_bin", return_value=Path("/tmp/fake-tsx")), mock.patch.object(
                    bench_run.shutil, "which", return_value=None
                ):
                    with self.assertRaises(RuntimeError):
                        bench_run.run_benchmark(
                            root=root, papers_path=papers_path, split="dev", out_dir=Path(td) / "out7", workers=1, fast=True, cache_dir=cache_dir
                        )
                with mock.patch.object(bench_run.kb_ingest, "tsx_bin", return_value=Path("/tmp/fake-tsx")), mock.patch.object(
                    bench_run.shutil, "which", return_value="/usr/bin/pdftotext"
                ):
                    with self.assertRaises(ValueError):
                        bench_run.run_benchmark(
                            root=root, papers_path=papers_path, split="dev", stages=["1", "4"], out_dir=Path(td) / "out8", workers=1, fast=True, cache_dir=cache_dir
                        )
                    with self.assertRaises(ValueError):
                        bench_run.run_benchmark(
                            root=root, papers_path=papers_path, split="dev", out_dir=Path(td) / "out9", workers=1, fast=True, paper_ids=["missing-id"], cache_dir=cache_dir
                        )
                    for gz in (root / "data/archive/cache").rglob("*.gz"):
                        gz.unlink()
                    with self.assertRaises(RuntimeError):
                        bench_run.run_benchmark(
                            root=root, papers_path=papers_path, split="dev", out_dir=Path(td) / "out10", workers=1, fast=True, cache_dir=cache_dir
                        )

    @unittest.skipUnless(
        bench_stages.kb_ingest.tsx_bin() is not None and shutil.which("pdftotext") is not None,
        "requires node_modules/.bin/tsx and pdftotext",
    )
    def test_fast_mode_with_tsx_excludes_extract_and_hits_caches(self) -> None:
        from unittest import mock
        import run as bench_run

        if bench_stages.kb_ingest.tsx_bin() is None or shutil.which("pdftotext") is None:
            self.skipTest("requires node_modules/.bin/tsx and pdftotext")

        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._make_mock_repo(td)
            cache_dir = Path(td) / "cache"
            out1 = Path(td) / "out1"
            out2 = Path(td) / "out2"

            with mock.patch.object(bench_stages.kb_extract, "extract_sheet_candidates", side_effect=AssertionError("kb_extract must not run with tsx")), mock.patch.object(
                bench_stages.kb_extract, "extract_markup_candidates", side_effect=AssertionError("kb_extract must not run with tsx")
            ):
                sc1 = bench_run.run_benchmark(
                    root=root, papers_path=papers_path, split="dev", out_dir=out1, workers=1, fast=True, cache_dir=cache_dir
                )
            p1 = sc1["cost"]["stage7"]["per_paper"][0]
            self.assertFalse(p1["ingest_cached"])
            self.assertEqual(p1["peak_py_mb"], 0.0)

            # Mutating kb/extract.py must NOT invalidate ingest cache when tsx is active.
            extract_py = root / "kb/extract.py"
            extract_py.write_text(extract_py.read_text(encoding="utf-8") + "\n# extract rule edit\n", encoding="utf-8")

            with mock.patch.object(bench_common.StoreSnapshot, "load", side_effect=AssertionError("unexpected StoreSnapshot.load")), mock.patch.object(
                bench_stages.kb_ingest, "ingest", side_effect=AssertionError("ingest should hit cache")
            ):
                sc2 = bench_run.run_benchmark(
                    root=root, papers_path=papers_path, split="dev", out_dir=out2, workers=1, fast=True, cache_dir=cache_dir
                )
            p2 = sc2["cost"]["stage7"]["per_paper"][0]
            self.assertTrue(sc2["cost"]["stages"]["base_db_build"]["cached"])
            self.assertTrue(sc2["cost"]["stages"]["base_db_build"]["bundle_cached"])
            self.assertTrue(p2["ingest_cached"])
            self.assertEqual(p2["breakdown_s"]["ingest"], 0.0)
            self.assertEqual(sc1["scorecard_sha256"], sc2["scorecard_sha256"])

    def test_ingest_cache_refuses_transient_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            out_dir = tp / "out"
            work_dir = tp / "work"
            entry_dir = tp / "cache/ingest/timeoutkey"
            out_dir.mkdir(parents=True)
            work_dir.mkdir(parents=True)
            cand_path = out_dir / "candidates.jsonl"
            cand_path.write_bytes(b"")
            cand_sha = bench_common.sha256_bytes(b"")
            (out_dir / "ingest.json").write_text(
                json.dumps({
                    "candidates_sha256": cand_sha,
                    "refusals": [{"copy_kind": "pdf", "reason": "pdf normaliser failed: spawnSync pdftotext ETIMEDOUT"}],
                }),
                encoding="utf-8",
            )
            bench_stages._save_ingest_cache(entry_dir, out_dir=out_dir, work_dir=work_dir, ingest_key="timeoutkey")
            self.assertFalse(entry_dir.exists())

            # A member that timed out while other members gave layers is listed only in unsupported.jsonl.
            partial = {
                "candidates_sha256": cand_sha,
                "refusals": [{"copy_kind": "text-utf8@1", "reason": "no_grid", "detail": "normaliser=text-utf8@1"}],
            }
            (out_dir / "ingest.json").write_text(json.dumps(partial), encoding="utf-8")
            self.assertFalse(bench_stages._ingest_run_saw_timeout(partial, work_dir))
            layers_dir = work_dir / "data/omics/layers"
            layers_dir.mkdir(parents=True)
            unsupported = layers_dir / "unsupported.jsonl"
            unsupported.write_text(
                json.dumps({"object_sha256": "a" * 64, "reason": "raster image"}) + "\n"
                + json.dumps({"object_sha256": "b" * 64, "reason": "pdf normaliser failed: spawnSync pdftotext ETIMEDOUT"}) + "\n",
                encoding="utf-8",
            )
            self.assertTrue(bench_stages._ingest_run_saw_timeout(partial, work_dir))
            bench_stages._save_ingest_cache(entry_dir, out_dir=out_dir, work_dir=work_dir, ingest_key="timeoutkey")
            self.assertFalse(entry_dir.exists())

            unsupported.write_text(json.dumps({"object_sha256": "a" * 64, "reason": "raster image"}) + "\n", encoding="utf-8")
            self.assertFalse(bench_stages._ingest_run_saw_timeout(partial, work_dir))
            bench_stages._save_ingest_cache(entry_dir, out_dir=out_dir, work_dir=work_dir, ingest_key="timeoutkey")
            self.assertTrue((entry_dir / "manifest.json").is_file())

    def test_timeout_retry_only_in_cached_fast_loop(self) -> None:
        from unittest import mock

        class FirstAttemptUsed(Exception):
            pass

        class TimedOutResult(dict):
            def __getitem__(self, key: str) -> object:
                if key == "ingest_timeout":
                    return True
                raise FirstAttemptUsed(key)

            def get(self, key: str, default: object = None) -> object:
                raise FirstAttemptUsed(key)

        def run_dirs(
            *, cache_dir: Path | None, repeats: int, td: str, raises: type[BaseException] = FirstAttemptUsed
        ) -> list[str]:
            calls: list[str] = []

            def fake_run(**kwargs: object) -> dict[str, object]:
                calls.append(Path(str(kwargs["run_dir"])).name)
                return TimedOutResult()

            ctx = types.SimpleNamespace(cache_dir=cache_dir, objs_by_sha={})
            with mock.patch.object(bench_stages, "_run_paper_pipeline_isolated", side_effect=fake_run), mock.patch.object(
                bench_stages, "read_archive_bytes", return_value=b"bytes"
            ), self.assertRaises(raises):
                bench_stages._evaluate_single_paper(
                    paper={"source_id": "p1", "stratum": "pdf_only", "split": "dev", "archive_key": "k" * 64},
                    root=Path(td),
                    base_db_path=Path(td) / "base.sqlite",
                    scratch_dir=Path(td) / "scratch",
                    repeats=repeats,
                    input_hash="h",
                    worker_ctx=ctx,  # type: ignore[arg-type]
                    gold_bundle={"study_sources": []},
                )
            return calls

        with tempfile.TemporaryDirectory() as td:
            # Normal path: a timed-out ingest stops the run instead of being scored or repeated.
            self.assertEqual(run_dirs(cache_dir=None, repeats=1, td=td, raises=bench_stages.IngestTimeoutError), ["run1"])
            self.assertEqual(run_dirs(cache_dir=None, repeats=2, td=td, raises=bench_stages.IngestTimeoutError), ["run1"])
            # Cached fast loop: one retry of the first run, then the run stops if it timed out again.
            self.assertEqual(
                run_dirs(cache_dir=Path(td) / "cache", repeats=1, td=td, raises=bench_stages.IngestTimeoutError),
                ["run1", "run1"],
            )

    def test_cache_dir_needs_fast_and_never_meets_a_repeat_run(self) -> None:
        from unittest import mock
        import run as bench_run

        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._make_mock_repo(td)
            cache_dir = Path(td) / "cache"
            out_dir = Path(td) / "out"
            for stages in (None, ["1", "2", "3", "7"]):
                with self.assertRaisesRegex(ValueError, "requires --fast"):
                    bench_run.run_benchmark(
                        root=root, papers_path=papers_path, split="dev", stages=stages, out_dir=out_dir, workers=1, cache_dir=cache_dir
                    )
            self.assertFalse(cache_dir.exists())
            self.assertFalse(out_dir.exists())

            with self.assertRaisesRegex(ValueError, "repeat"):
                bench_stages.run_papers_stages_1_2_3_6_7(
                    root=root, base_db_path=Path(td) / "base.sqlite", snapshot=None, papers=[], scratch_dir=Path(td) / "scratch",
                    repeats=2, cache_dir=cache_dir,
                )

            env_cache = Path(td) / "env-cache"
            argv = ["run.py", "--root", str(root), "--papers", str(papers_path), "--out", str(out_dir)]
            with mock.patch.dict(os.environ, {"INTAKE_BENCH_CACHE": str(env_cache)}):
                err = io.StringIO()
                with mock.patch.object(sys, "argv", argv + ["--cache-dir", str(cache_dir)]), contextlib.redirect_stderr(err):
                    self.assertEqual(bench_run.main(), 2)
                self.assertIn("--cache-dir requires --fast", err.getvalue())

                # Without --fast the environment variable is not read, and the set defaults to all.
                seen: list[dict[str, object]] = []

                def fake_benchmark(**kwargs: object) -> dict[str, object]:
                    seen.append(kwargs)
                    return {"scorecard_sha256": "x", "failed_stages": []}

                with mock.patch.object(bench_run, "run_benchmark", side_effect=fake_benchmark), contextlib.redirect_stdout(io.StringIO()):
                    with mock.patch.object(sys, "argv", argv):
                        self.assertEqual(bench_run.main(), 0)
                    with mock.patch.object(sys, "argv", argv + ["--fast", "--paper", "mock-xml"]):
                        self.assertEqual(bench_run.main(), 0)
                self.assertIsNone(seen[0]["cache_dir"])
                self.assertFalse(seen[0]["fast"])
                self.assertEqual(seen[0]["split"], "all")
                self.assertEqual(seen[1]["cache_dir"], env_cache)
                self.assertEqual(seen[1]["split"], "dev")
                self.assertFalse(seen[1]["include_held_back"])
            self.assertFalse(env_cache.exists())
            self.assertFalse(cache_dir.exists())

    def test_scorecard_run_mode_and_baseline_refusal(self) -> None:
        from unittest import mock
        import run as bench_run

        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._make_mock_repo(td)
            cache_dir = Path(td) / "cache"
            stages = ["1", "2", "3", "7"]
            normal = bench_run.run_benchmark(root=root, papers_path=papers_path, split="dev", stages=stages, out_dir=Path(td) / "normal", workers=1)
            subset = bench_run.run_benchmark(
                root=root, papers_path=papers_path, split="dev", stages=stages, out_dir=Path(td) / "subset", workers=1, paper_ids=["mock-xml"]
            )
            fast = self._fast_run(root, papers_path, Path(td) / "fast", cache_dir)

            self.assertEqual(normal["run_mode"], {"fast": False, "paper_filter": None, "cache": False, "cohort": "all"})
            self.assertEqual(subset["run_mode"], {"fast": False, "paper_filter": ["mock-xml"], "cache": False, "cohort": "all"})
            self.assertEqual(fast["run_mode"], {"fast": True, "paper_filter": None, "cache": True, "cohort": "all"})
            # The marker is outside the hashed part, so equal results keep equal hashes.
            self.assertEqual(normal["scorecard_sha256"], fast["scorecard_sha256"])
            self.assertEqual(normal["scorecard_sha256"], subset["scorecard_sha256"])

            normal_md = (Path(td) / "normal/scorecard.md").read_text(encoding="utf-8")
            fast_md = (Path(td) / "fast/scorecard.md").read_text(encoding="utf-8")
            self.assertNotIn("Run mode", normal_md)
            self.assertRegex(normal_md, r"Max Python traced allocation: \d")
            self.assertIn("Run mode:** fast", fast_md)
            self.assertIn("Max Python traced allocation: not measured in fast mode", fast_md)

            self.assertIsNone(bench_check.baseline_refusal_reason(normal))
            self.assertIsNone(bench_check.baseline_refusal_reason({k: v for k, v in normal.items() if k != "run_mode"}))
            self.assertIn("--fast", bench_check.baseline_refusal_reason(fast) or "")
            self.assertIn("--paper", bench_check.baseline_refusal_reason(subset) or "")
            self.assertIn("caches", bench_check.baseline_refusal_reason({"run_mode": {"cache": True}}) or "")

            baseline = Path(td) / "baseline.json"

            def write_baseline(primary: str, dev: str | None = None) -> tuple[int, str]:
                argv = ["check.py", "--write-baseline", "--baseline", str(baseline), "--scorecard", str(Path(td) / primary / "scorecard.json")]
                if dev is not None:
                    argv += ["--dev-scorecard", str(Path(td) / dev / "scorecard.json")]
                err = io.StringIO()
                with mock.patch.object(sys, "argv", argv), contextlib.redirect_stderr(err), contextlib.redirect_stdout(io.StringIO()):
                    return bench_check.main(), err.getvalue()

            for primary, dev in (("fast", None), ("subset", None), ("normal", "fast"), ("normal", "subset")):
                code, err_text = write_baseline(primary, dev)
                self.assertEqual(code, 2, (primary, dev))
                self.assertIn("Refusing --write-baseline", err_text)
                self.assertFalse(baseline.exists(), (primary, dev))
            code, _ = write_baseline("normal", "normal")
            self.assertEqual(code, 0)
            self.assertTrue(baseline.is_file())

    def test_two_checkouts_share_a_cache_dir_without_pruning_each_other(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            (Path(td) / "a").mkdir()
            (Path(td) / "b").mkdir()
            root_a, papers_a = self._make_mock_repo(str(Path(td) / "a"))
            root_b, papers_b = self._make_mock_repo(str(Path(td) / "b"))
            (root_b / "data/entities/datasets.jsonl").write_text(
                json.dumps({"id": "ds-b", "kind": "dataset", "name": "DB", "status": "source_checked", "facets": {}, "source_ids": [], "links": [], "attributes": {}}) + "\n",
                encoding="utf-8",
            )
            cache_dir = Path(td) / "cache"

            sc_a = self._fast_run(root_a, papers_a, Path(td) / "out-a1", cache_dir)
            self.assertFalse(sc_a["cost"]["stages"]["base_db_build"]["cached"])
            files_a = sorted(p for p in cache_dir.rglob("*") if p.is_file() and p.suffix in (".sqlite", ".pkl"))
            self.assertEqual(len(files_a), 3)

            sc_b = self._fast_run(root_b, papers_b, Path(td) / "out-b1", cache_dir)
            self.assertFalse(sc_b["cost"]["stages"]["base_db_build"]["cached"])
            self.assertNotEqual(sc_a["input_hashes"]["store_sha256"], sc_b["input_hashes"]["store_sha256"])
            for path in files_a:
                self.assertTrue(path.is_file(), f"the other checkout's run removed {path.name}")

            sc_a2 = self._fast_run(root_a, papers_a, Path(td) / "out-a2", cache_dir)
            self.assertTrue(sc_a2["cost"]["stages"]["base_db_build"]["cached"])
            self.assertTrue(sc_a2["cost"]["stages"]["base_db_build"]["bundle_cached"])
            self.assertEqual(sc_a["scorecard_sha256"], sc_a2["scorecard_sha256"])
            self.assertEqual(len(list(cache_dir.rglob("*.sqlite"))), 2)
            self.assertEqual(len(list(cache_dir.rglob("*.pkl"))), 4)

    def test_normal_path_audits_every_batch_twice_in_full(self) -> None:
        from unittest import mock
        import run as bench_run

        import functools

        def audit_events(run) -> list[tuple[object, ...]]:
            events: list[tuple[object, ...]] = []
            orig_audits = bench_stages.kb_audit.run_audits
            orig_insert = bench_stages.kb_promote.insert_records_into_db

            # Plain wrappers, not mocks: the fast loop's memo key reads the insert function's source.
            @functools.wraps(orig_audits)
            def spy_audits(*args, **kwargs):
                events.append(("audit", tuple(sorted(kwargs))))
                return orig_audits(*args, **kwargs)

            @functools.wraps(orig_insert)
            def spy_insert(*args, **kwargs):
                events.append(("insert",))
                return orig_insert(*args, **kwargs)

            with mock.patch.object(bench_stages.kb_audit, "run_audits", spy_audits), mock.patch.object(
                bench_stages.kb_promote, "insert_records_into_db", spy_insert
            ):
                sc = run()
            self.assertEqual(sc["failed_stages"], [])
            return events, sc

        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._make_mock_repo(td)
            normal_events, normal = audit_events(
                lambda: bench_run.run_benchmark(
                    root=root, papers_path=papers_path, split="dev", stages=["1", "2", "3", "7"], out_dir=Path(td) / "normal", workers=1
                )
            )
            batches = normal_events.count(("insert",))
            self.assertGreaterEqual(batches, 1)
            # As kb/promote.py does: every audit before the insert, then every audit after it, no `only`.
            self.assertEqual(normal_events, [("audit", ()), ("insert",), ("audit", ())] * batches)
            for row in normal["cost"]["stage7"]["per_paper"]:
                self.assertNotIn("audit_mode", row)
                self.assertNotIn("audit_cached", row)

            fast_events, fast = audit_events(lambda: self._fast_run(root, papers_path, Path(td) / "fast", Path(td) / "cache"))
            self.assertEqual(fast_events[0], ("insert",))
            self.assertEqual(fast["scorecard_sha256"], normal["scorecard_sha256"])

    def test_normal_path_loads_the_store_before_any_timer(self) -> None:
        from unittest import mock
        import run as bench_run

        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._make_mock_repo(td)
            order: list[str] = []
            orig_load = bench_common.StoreSnapshot.load.__func__
            orig_hashes = bench_run.compute_input_hashes
            orig_counter = bench_run.time.perf_counter

            def spy_load(cls, *args, **kwargs):
                order.append("load")
                return orig_load(cls, *args, **kwargs)

            def spy_hashes(*args, **kwargs):
                order.append("input_hashes")
                return orig_hashes(*args, **kwargs)

            def spy_counter():
                if not order or order[-1] != "timer":
                    order.append("timer")
                return orig_counter()

            with mock.patch.object(bench_common.StoreSnapshot, "load", classmethod(spy_load)), mock.patch.object(
                bench_run, "compute_input_hashes", side_effect=spy_hashes
            ):
                with mock.patch.object(bench_run.time, "perf_counter", side_effect=spy_counter):
                    bench_run.run_benchmark(
                        root=root, papers_path=papers_path, split="dev", stages=["1", "2", "3", "7"], out_dir=Path(td) / "out", workers=1
                    )
            # The run's own start time is taken first; the store is loaded before input hashing and any stage timer.
            self.assertEqual(order[:3], ["timer", "load", "input_hashes"])
            self.assertEqual(order.count("load"), 1)

            # As on main, a store that cannot be loaded stops the run instead of failing the paper stages.
            with mock.patch.object(bench_common.StoreSnapshot, "load", side_effect=RuntimeError("store broken")):
                with self.assertRaisesRegex(RuntimeError, "store broken"):
                    bench_run.run_benchmark(
                        root=root, papers_path=papers_path, split="dev", stages=["1", "2", "3", "7"], out_dir=Path(td) / "out2", workers=1
                    )

    def test_cache_pruning_by_age_and_size_spares_live_runs(self) -> None:
        day = 86400.0
        now = 1_000_000_000.0

        def make(path: Path, size: int, age_days: float, *, directory: bool = False) -> Path:
            if directory:
                path.mkdir(parents=True)
                (path / "manifest.json").write_bytes(b"x" * size)
                os.utime(path / "manifest.json", (now - age_days * day,) * 2)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(b"x" * size)
            os.utime(path, (now - age_days * day,) * 2)
            return path

        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            old = {
                "gone checkout base": make(cache / "base/aaaaaaaaaaaa/k1.sqlite", 10, 20),
                "gone checkout bundle": make(cache / "base_cache/aaaaaaaaaaaa/b1.kb.pkl", 10, 20),
                "layout before the split": make(cache / "base/0123abcd.sqlite", 10, 30),
                "old ingest entry": make(cache / "ingest/oldkey", 10, 15, directory=True),
                "old audit memo": make(cache / "audit/full_old.json", 10, 15),
                "old stat file": make(cache / "store_hash_stat_aaaaaaaaaaaa.json", 10, 15),
            }
            recent = {
                "recent base": make(cache / "base/bbbbbbbbbbbb/k2.sqlite", 10, 1),
                "recent ingest entry": make(cache / "ingest/newkey", 10, 2, directory=True),
                "recent audit memo": make(cache / "audit/before_new.json", 10, 3),
            }
            rep = bench_common.prune_cache_dir(cache, now=now)
            for label, path in old.items():
                self.assertFalse(path.exists(), label)
            for label, path in recent.items():
                self.assertTrue(path.exists(), label)
            self.assertFalse((cache / "base/aaaaaaaaaaaa").exists())
            self.assertEqual(rep["kept_bytes"], 30)

            # Over the size cap, the least recently used entries go first.
            bench_common.prune_cache_dir(cache, now=now, max_bytes=20)
            self.assertFalse(recent["recent audit memo"].exists())
            self.assertTrue(recent["recent base"].exists())
            self.assertTrue(recent["recent ingest entry"].exists())

            # A live run in another process keeps its checkout's base files and whatever it used after it started,
            # however old or large. A registration whose process has exited protects nothing.
            live_base = make(cache / "base/cccccccccccc/k3.sqlite", 10, 40)
            used_by_live = make(cache / "ingest/livekey", 10, 30, directory=True)
            os.utime(used_by_live, (now - 0.25 * day,) * 2)
            dead_base = make(cache / "base/dddddddddddd/k4.sqlite", 10, 40)
            (cache / "active").mkdir()
            (cache / "active/live.json").write_text(
                json.dumps({"pid": os.getppid(), "tag": "cccccccccccc", "started": now - 0.5 * day}), encoding="utf-8"
            )
            finished = subprocess.run([sys.executable, "-c", "import os; print(os.getpid())"], capture_output=True, text=True, check=True)
            dead_reg = cache / "active/dead.json"
            dead_reg.write_text(
                json.dumps({"pid": int(finished.stdout), "tag": "dddddddddddd", "started": now - 50 * day}), encoding="utf-8"
            )
            bench_common.prune_cache_dir(cache, now=now, max_bytes=0)
            self.assertTrue(live_base.exists())
            self.assertTrue(used_by_live.exists())
            self.assertFalse(dead_base.exists())
            self.assertFalse(recent["recent base"].exists())
            self.assertFalse(dead_reg.exists())

    def test_cache_pruning_never_follows_symlinks_out_of_the_cache(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            outside = Path(td) / "outside"
            outside.mkdir()
            month_ago = bench_common.time.time() - 30 * 86400
            precious = {}
            for name in ("precious.sqlite", "data.json", "bundle.kb.pkl", "store_hash_stat_x.json"):
                precious[name] = outside / name
                precious[name].write_bytes(b"keep")
            (outside / "entry").mkdir()
            (outside / "entry/manifest.json").write_bytes(b"keep")
            for p in list(precious.values()) + [outside / "entry", outside / "entry/manifest.json"]:
                os.utime(p, (month_ago, month_ago))
            for kind in ("base", "base_cache", "ingest"):
                (cache / kind).mkdir(parents=True)
            (cache / "base/ffffffffffff").symlink_to(outside, target_is_directory=True)
            (cache / "base_cache/ffffffffffff").symlink_to(outside, target_is_directory=True)
            (cache / "base/old.sqlite").symlink_to(precious["precious.sqlite"])
            (cache / "audit").symlink_to(outside, target_is_directory=True)
            (cache / "ingest/key").symlink_to(outside / "entry", target_is_directory=True)
            (cache / "store_hash_stat_aaaaaaaaaaaa.json").symlink_to(precious["store_hash_stat_x.json"])
            real_old = cache / "base/eeeeeeeeeeee/real.sqlite"
            real_old.parent.mkdir()
            real_old.write_bytes(b"x")
            os.utime(real_old, (month_ago, month_ago))

            rep = bench_common.prune_cache_dir(cache, max_bytes=0)
            for name, path in precious.items():
                self.assertTrue(path.is_file(), name)
            self.assertTrue((outside / "entry/manifest.json").is_file())
            self.assertEqual(rep["removed"], [str(real_old)])
            # Each layer holds on its own: listing skips links, and removal refuses a path through one.
            self.assertEqual(bench_common._scan(cache / "base", files=False), [])
            self.assertEqual(bench_common._scan(cache / "base", files=True), [])
            self.assertEqual(bench_common._scan(cache / "audit", files=True), [])
            for path in (cache / "base/ffffffffffff/precious.sqlite", cache / "audit/data.json", cache / "ingest/key", cache / "base/old.sqlite"):
                self.assertFalse(bench_common._remove_unit(path, cache.resolve()), path)
            self.assertFalse(bench_common._remove_unit(outside / "data.json", cache.resolve()))
            for name, path in precious.items():
                self.assertTrue(path.is_file(), name)
            # The links themselves stay: removing them is the owner's choice.
            self.assertTrue((cache / "base/ffffffffffff").is_symlink())
            self.assertTrue((cache / "audit").is_symlink())

            # A cache directory reached through a symlink is pruned inside its real location only.
            link_cache = Path(td) / "link-cache"
            link_cache.symlink_to(cache, target_is_directory=True)
            real_old.parent.mkdir(exist_ok=True)
            real_old.write_bytes(b"x")
            os.utime(real_old, (month_ago, month_ago))
            bench_common.prune_cache_dir(link_cache, max_bytes=0)
            self.assertFalse(real_old.exists())
            for name, path in precious.items():
                self.assertTrue(path.is_file(), name)

    def test_prune_holds_the_cache_lock_and_rechecks_before_removing(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            cache.mkdir()
            holder = subprocess.Popen(
                [
                    sys.executable, "-c",
                    "import sys, time; sys.path.insert(0, sys.argv[1]); import common\n"
                    "with common.cache_lock(__import__('pathlib').Path(sys.argv[2])):\n"
                    "    print('held', flush=True); time.sleep(1.5)\n",
                    str(KB_DIR / "benchmark"), str(cache),
                ],
                stdout=subprocess.PIPE, text=True,
            )
            try:
                self.assertEqual(holder.stdout.readline().strip(), "held")
                t0 = bench_common.time.time()
                bench_common.register_cache_run(cache, Path(td))
                waited = bench_common.time.time() - t0
            finally:
                holder.wait(timeout=30)
                holder.stdout.close()
            self.assertGreater(waited, 0.8, "registration did not wait for the lock")
            (cache / "active" / f"{os.getpid()}.json").unlink()

            holder = subprocess.Popen(
                [
                    sys.executable, "-c",
                    "import sys, time; sys.path.insert(0, sys.argv[1]); import common\n"
                    "with common.cache_lock(__import__('pathlib').Path(sys.argv[2])):\n"
                    "    print('held', flush=True); time.sleep(1.5)\n",
                    str(KB_DIR / "benchmark"), str(cache),
                ],
                stdout=subprocess.PIPE, text=True,
            )
            try:
                self.assertEqual(holder.stdout.readline().strip(), "held")
                t0 = bench_common.time.time()
                bench_common.prune_cache_dir(cache)
                waited = bench_common.time.time() - t0
            finally:
                holder.wait(timeout=30)
                holder.stdout.close()
            self.assertGreater(waited, 0.8, "prune did not wait for the lock")

            # A live run (started an hour ago) uses an old entry while the prune is running: it stays.
            day = 86400.0
            now = bench_common.time.time()
            old_a = cache / "ingest/aaaa"
            old_b = cache / "ingest/bbbb"
            for p in (old_a, old_b):
                p.mkdir(parents=True)
                (p / "manifest.json").write_bytes(b"x")
                os.utime(p, (now - 20 * day,) * 2)
            (cache / "active/live.json").write_text(
                json.dumps({"pid": os.getppid(), "tag": "cccccccccccc", "started": now - 3600}), encoding="utf-8"
            )
            orig_remove = bench_common._remove_unit
            first = []

            def remove_and_use_the_other(path: Path, root: Path) -> bool:
                if not first:
                    first.append(path)
                    other = old_b if path == old_a else old_a
                    bench_common.touch_cache_entry(other)
                return orig_remove(path, root)

            with mock.patch.object(bench_common, "_remove_unit", side_effect=remove_and_use_the_other):
                bench_common.prune_cache_dir(cache)
            self.assertEqual(len(first), 1)
            self.assertFalse(first[0].exists())
            self.assertTrue((old_b if first[0] == old_a else old_a).exists())

    def test_two_runs_starting_together_keep_each_others_base_files(self) -> None:
        script = (
            "import os, sys, time\n"
            "from pathlib import Path\n"
            "sys.path.insert(0, sys.argv[1]); import common\n"
            "cache, root, go = Path(sys.argv[2]), Path(sys.argv[3]), float(sys.argv[4])\n"
            "while time.time() < go: time.sleep(0.005)\n"
            "common.register_cache_run(cache, root)\n"
            "common.prune_cache_dir(cache, max_bytes=0)\n"
            "mine = cache / 'base' / common.cache_root_tag(root) / 'k.sqlite'\n"
            "had = mine.is_file()\n"
            "if had: common.touch_cache_entry(mine)\n"
            "time.sleep(0.5)\n"
            "print('ok' if (not had or mine.is_file()) else 'lost')\n"
        )
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            month_ago = bench_common.time.time() - 30 * 86400
            roots = [Path(td) / "a", Path(td) / "b"]
            for root in roots:
                root.mkdir()
                base = cache / "base" / bench_common.cache_root_tag(root) / "k.sqlite"
                base.parent.mkdir(parents=True)
                base.write_bytes(b"x" * 1000)
                # Newer than the ingest entries, so a size prune reaches the base files last.
                os.utime(base, (month_ago + 20 * 86400,) * 2)
            # Plenty of old entries so that each prune takes a while.
            for i in range(200):
                entry = cache / "ingest" / f"e{i:03d}"
                entry.mkdir(parents=True)
                (entry / "manifest.json").write_bytes(b"x" * 100)
                os.utime(entry, (month_ago, month_ago))
            go = bench_common.time.time() + 1.0
            procs = [
                subprocess.Popen(
                    [sys.executable, "-c", script, str(KB_DIR / "benchmark"), str(cache), str(root), str(go)],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                )
                for root in roots
            ]
            outs = [p.communicate(timeout=60) for p in procs]
            for (out, err), proc in zip(outs, procs):
                self.assertEqual(proc.returncode, 0, err)
                self.assertEqual(out.strip(), "ok")
            self.assertEqual(list((cache / "ingest").iterdir()), [])

    def test_cache_lock_without_flock_warns_and_continues(self) -> None:
        from unittest import mock

        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            err = io.StringIO()
            with mock.patch.object(bench_common.fcntl, "flock", side_effect=OSError(45, "Operation not supported")), contextlib.redirect_stderr(err):
                bench_common.register_cache_run(cache, Path(td))
                rep = bench_common.prune_cache_dir(cache)
            self.assertEqual(rep["removed"], [])
            self.assertTrue((cache / "active" / f"{os.getpid()}.json").is_file())
            self.assertIn("continuing without the lock", err.getvalue())
            (cache / "active" / f"{os.getpid()}.json").unlink()

    def test_damaged_and_reused_registrations(self) -> None:
        day = 86400.0
        now = 1_000_000_000.0
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td) / "cache"
            entry = cache / "base/aaaaaaaaaaaa/k.sqlite"
            entry.parent.mkdir(parents=True)
            entry.write_bytes(b"x")
            os.utime(entry, (now - 30 * day,) * 2)
            (cache / "active").mkdir()
            damaged = cache / "active/1.json"
            damaged.write_text("{not json", encoding="utf-8")
            partial = cache / "active/2.json"
            partial.write_text(json.dumps({"tag": "aaaaaaaaaaaa"}), encoding="utf-8")
            bench_common.prune_cache_dir(cache, now=now)
            self.assertFalse(damaged.exists())
            self.assertFalse(partial.exists())
            self.assertFalse(entry.exists(), "a damaged registration must not protect anything")

            # A pid reused by an unrelated live process is treated as live: the entry is kept, which is safe.
            entry.parent.mkdir(parents=True, exist_ok=True)
            entry.write_bytes(b"x")
            os.utime(entry, (now - 30 * day,) * 2)
            reused = cache / "active/3.json"
            reused.write_text(json.dumps({"pid": os.getppid(), "tag": "aaaaaaaaaaaa", "started": now - 60 * day}), encoding="utf-8")
            bench_common.prune_cache_dir(cache, now=now)
            self.assertTrue(entry.exists())
            self.assertTrue(reused.exists())

    def test_fast_run_registers_marks_use_and_prunes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root, papers_path = self._make_mock_repo(td)
            cache = Path(td) / "cache"
            registration = cache / "active" / f"{os.getpid()}.json"
            self._fast_run(root, papers_path, Path(td) / "out1", cache)
            self.assertTrue(registration.is_file())
            entries = [p for p in cache.rglob("*") if "active" not in p.relative_to(cache).parts]
            self.assertTrue(any(p.parent.name == "audit" for p in entries))

            # Every entry was last used ten days ago; an orphan from a deleted checkout a month ago.
            ten_days_ago = bench_common.time.time() - 10 * 86400
            for p in entries:
                os.utime(p, (ten_days_ago, ten_days_ago))
            orphan = cache / "base/eeeeeeeeeeee/old.sqlite"
            orphan.parent.mkdir(parents=True)
            orphan.write_bytes(b"x")
            os.utime(orphan, (ten_days_ago - 20 * 86400,) * 2)
            registration.unlink()

            # The warm run prunes the orphan only, and marks every entry it uses.
            sc2 = self._fast_run(root, papers_path, Path(td) / "out2", cache)
            self.assertFalse(orphan.exists())
            self.assertTrue(sc2["cost"]["stages"]["base_db_build"]["cached"])
            self.assertTrue(sc2["cost"]["stages"]["base_db_build"]["bundle_cached"])
            self.assertTrue(all(r["ingest_cached"] for r in sc2["cost"]["stage7"]["per_paper"]))

            # Ten days on, entries the warm run used are ten days old and stay; unmarked ones would be twenty.
            registration.unlink()
            bench_common.prune_cache_dir(cache, now=bench_common.time.time() + 10 * 86400)
            self.assertTrue(list(cache.glob("store_hash_stat_*.json")), "the store hash file was used but pruned")
            sc3 = self._fast_run(root, papers_path, Path(td) / "out3", cache)
            self.assertTrue(sc3["cost"]["stages"]["base_db_build"]["cached"])
            self.assertTrue(sc3["cost"]["stages"]["base_db_build"]["bundle_cached"])
            self.assertTrue(all(r["ingest_cached"] for r in sc3["cost"]["stage7"]["per_paper"]))
            self.assertTrue(all(r.get("audit_cached") is not False for r in sc3["cost"]["stage7"]["per_paper"]))

    def test_compare_runs_equality_and_failure_modes(self) -> None:
        import compare_runs as bench_cmp

        def make_run_dir(base: Path, *, sid: str = "p1", cost_elapsed: float = 1.2, matched_exact: int = 3, sample_bytes: bytes = b"{}\n", warm: bool = True) -> None:
            (base / "papers").mkdir(parents=True, exist_ok=True)
            (base / "samples").mkdir(parents=True, exist_ok=True)
            paper = {
                "source_id": sid,
                "split": "dev",
                "matched_exact": matched_exact,
                "paper_hash_entry": {"candidates_sha256": "aaa", "promote_output_sha256": "bbb"},
                "cost_row": {"source_id": sid, "elapsed_s": cost_elapsed, "kept_cells": 2, "ingest_cached": warm, "audit_cached": warm},
                "worker_peak_rss_mb": 100.0 + cost_elapsed,
                "input_hash": f"h-{cost_elapsed}",
                "repeat_checked": 1 if cost_elapsed > 2 else 0,
                "repeat_equal": 1 if cost_elapsed > 2 else 0,
                "repeat_mismatch": None,
                "repeat_by_step": {"extraction": [True, True]},
            }
            (base / "papers" / f"{sid}.json").write_text(json.dumps(paper), encoding="utf-8")
            sc = {
                "metrics": {
                    "stage1": {"overall": {"with_table": 1}},
                    "stage2": {"matched_exact_printed": matched_exact},
                    "stage3": {"matched_and_promoted": 2},
                },
                "cost": {"stages": {"base_db_build": {"cached": warm, "bundle_cached": warm}}},
            }
            (base / "scorecard.json").write_text(json.dumps(sc), encoding="utf-8")
            for sname in ("precision_cells.jsonl", "attachment_disagreements.jsonl"):
                (base / "samples" / sname).write_bytes(sample_bytes)

        with tempfile.TemporaryDirectory() as td:
            root_td = Path(td)
            dir_full = root_td / "full"
            dir_fast = root_td / "fast"
            make_run_dir(dir_full, cost_elapsed=5.0, warm=False)
            make_run_dir(dir_fast, cost_elapsed=0.4, warm=True)

            ok = bench_cmp.compare_run_dirs(dir_full, dir_fast, assert_warm_b=True)
            self.assertTrue(ok["equal"], ok)
            self.assertEqual(ok["papers_compared"], 1)

            # Mutating a non-cost paper field fails.
            dir_bad_paper = root_td / "bad_paper"
            make_run_dir(dir_bad_paper, matched_exact=4, warm=True)
            bad_p = bench_cmp.compare_run_dirs(dir_full, dir_bad_paper)
            self.assertFalse(bad_p["equal"])
            self.assertTrue(any("papers/p1.json" in e for e in bad_p["errors"]))

            # Mutating sample bytes fails even when JSON metrics match.
            dir_bad_sample = root_td / "bad_sample"
            make_run_dir(dir_bad_sample, sample_bytes=b'{"x":1}\n', warm=True)
            bad_s = bench_cmp.compare_run_dirs(dir_full, dir_bad_sample)
            self.assertFalse(bad_s["equal"])
            self.assertTrue(any("samples/" in e for e in bad_s["errors"]))

            # --subset checks only dir_b's papers against dir_a, and catches --assert-warm-b failure.
            make_run_dir(dir_full, sid="p2", cost_elapsed=3.0, warm=False)
            make_run_dir(dir_full, sid="p1", cost_elapsed=5.0, warm=False)
            dir_sub = root_td / "sub"
            make_run_dir(dir_sub, sid="p1", cost_elapsed=0.2, warm=False)
            sub_ok = bench_cmp.compare_run_dirs(dir_full, dir_sub, subset=True)
            self.assertTrue(sub_ok["equal"], sub_ok)
            sub_cold_fail = bench_cmp.compare_run_dirs(dir_full, dir_sub, subset=True, assert_warm_b=True)
            self.assertFalse(sub_cold_fail["equal"])
            self.assertTrue(any("ingest_cached=True" in e for e in sub_cold_fail["errors"]))

    @staticmethod
    def _write_run_dir(base: Path, sids: tuple[str, ...], *, warm: bool = True, stages: tuple[str, ...] = ("stage1", "stage2", "stage3"), agnostic: str = "ta", pipeline: str = "po", store: str = "store-1") -> None:
        (base / "papers").mkdir(parents=True, exist_ok=True)
        (base / "samples").mkdir(parents=True, exist_ok=True)
        for sid in sids:
            paper = {
                "source_id": sid,
                "split": "dev",
                "paper_hash_entry": {"tool_agnostic_sha256": f"{agnostic}-{sid}", "pipeline_output_sha256": f"{pipeline}-{sid}"},
                "cost_row": {"source_id": sid, "kept_cells": 2, "ingest_cached": warm, "audit_cached": warm},
            }
            (base / "papers" / f"{sid}.json").write_text(json.dumps(paper), encoding="utf-8")
        sc = {
            "metrics": {st: {"n": len(sids)} for st in stages},
            "cost": {"stages": {"base_db_build": {"cached": warm, "bundle_cached": warm}}},
            "input_hashes": {"store_sha256": store},
        }
        (base / "scorecard.json").write_text(json.dumps(sc), encoding="utf-8")
        for sname in ("precision_cells.jsonl", "attachment_disagreements.jsonl"):
            (base / "samples" / sname).write_bytes(b"{}\n")

    def _compare_cli(self, *argv: object) -> tuple[int, str]:
        import compare_runs as bench_cmp

        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = bench_cmp.main([str(a) for a in argv])
        return code, out.getvalue()

    def test_compare_runs_never_reports_equal_when_nothing_was_compared(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            full = tp / "full"
            self._write_run_dir(full, ("p1", "p2"), warm=False)
            good = tp / "good"
            self._write_run_dir(good, ("p1", "p2"))
            code, text = self._compare_cli(full, good, "--assert-warm-b")
            self.assertEqual(code, 0, text)
            self.assertTrue(text.startswith("EQUAL"), text)
            self.assertIn("papers=2", text)

            empty_a = tp / "empty-a"
            empty_b = tp / "empty-b"
            empty_a.mkdir()
            empty_b.mkdir()
            no_papers_a = tp / "no-papers-a"
            no_papers_b = tp / "no-papers-b"
            self._write_run_dir(no_papers_a, ())
            self._write_run_dir(no_papers_b, ())
            one = tp / "one"
            self._write_run_dir(one, ("p1",))
            other = tp / "other"
            self._write_run_dir(other, ("p9",))
            no_stage = tp / "no-stage"
            self._write_run_dir(no_stage, ("p1", "p2"), stages=("stage1", "stage2"))
            cold = tp / "cold"
            self._write_run_dir(cold, ("p1", "p2"), warm=False)
            no_scorecard = tp / "no-scorecard"
            self._write_run_dir(no_scorecard, ("p1", "p2"))
            (no_scorecard / "scorecard.json").unlink()

            cases: list[tuple[str, tuple[object, ...], str]] = [
                ("both directories empty", (empty_a, empty_b), "Missing papers directory"),
                ("both directories empty, subset", (empty_a, empty_b, "--subset"), "Missing papers directory"),
                ("candidate directory empty", (full, empty_b), "Missing papers directory"),
                ("reference directory empty", (empty_a, good), "Missing papers directory"),
                ("papers directories hold no files", (no_papers_a, no_papers_b), "No saved paper JSON files"),
                ("papers directories hold no files, subset", (no_papers_a, no_papers_b, "--subset"), "No saved paper JSON files"),
                ("candidate has no papers", (full, no_papers_b), "No saved paper JSON files"),
                ("subset against a reference with no papers", (no_papers_a, one, "--subset"), "missing from baseline run"),
                ("subset paper absent from the reference", (full, other, "--subset"), "missing from baseline run"),
                ("paper missing from the candidate", (full, one), "Paper file sets differ"),
                ("paper missing from the reference", (one, good), "Paper file sets differ"),
                ("no paper in common", (one, other), "Paper file sets differ"),
                ("scorecard stage missing", (full, no_stage), "Missing stage3"),
                ("scorecard missing", (full, no_scorecard), "Missing scorecard.json"),
                ("caches were cold", (full, cold, "--assert-warm-b"), "cached=True"),
            ]
            for label, argv, expected in cases:
                code, text = self._compare_cli(*argv)
                self.assertEqual(code, 1, f"{label}: {text}")
                self.assertTrue(text.startswith("DIFF"), f"{label}: {text}")
                self.assertNotIn("EQUAL", text, label)
                self.assertIn(expected, text, label)

            import compare_runs as bench_cmp

            cold_rep = bench_cmp.compare_run_dirs(full, cold, assert_warm_b=True)
            for expected in ("warm base sqlite hit", "warm base bundle hit", "ingest_cached=True", "audit_cached=True"):
                self.assertTrue(any(expected in e for e in cold_rep["errors"]), expected)

    def test_compare_run_with_baseline_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            tp = Path(td)
            run_dir = tp / "run"
            self._write_run_dir(run_dir, ("p1", "p2"), warm=False)
            baseline = tp / "baseline.json"

            def write_baseline(hashes: dict[str, dict[str, str]], *, store: str = "store-1", split: str = "dev") -> None:
                baseline.write_text(
                    json.dumps({"sets": {split: {"input_hashes": {"store_sha256": store}, "metrics": {"stage6": {"paper_hashes": hashes}}}}}),
                    encoding="utf-8",
                )

            same = {sid: {"tool_agnostic_sha256": f"ta-{sid}", "pipeline_output_sha256": f"po-{sid}"} for sid in ("p1", "p2")}
            write_baseline(same)
            code, text = self._compare_cli(run_dir, "--baseline", baseline)
            self.assertEqual(code, 0, text)
            self.assertTrue(text.startswith("EQUAL"), text)
            self.assertIn("tool_agnostic=2/2, pipeline_output=2/2, store_matches_baseline=True", text)

            # Another machine's tool versions change only the pipeline output hash, which is reported and not failed.
            tools = {sid: {**h, "pipeline_output_sha256": "other"} for sid, h in same.items()}
            write_baseline(tools, store="store-2")
            code, text = self._compare_cli(run_dir, "--baseline", baseline)
            self.assertEqual(code, 0, text)
            self.assertIn("pipeline_output=0/2, store_matches_baseline=False", text)
            self.assertIn("only pipeline_output_sha256 differs", text)

            failing: list[tuple[str, dict[str, dict[str, str]], str, str]] = [
                ("output differs", {**same, "p2": {**same["p2"], "tool_agnostic_sha256": "changed"}}, "dev", "p2: tool_agnostic_sha256 differs"),
                ("paper missing from the run", {**same, "p3": same["p1"]}, "dev", "Paper sets differ from baseline"),
                ("paper missing from the baseline", {"p1": same["p1"]}, "dev", "Paper sets differ from baseline"),
                ("baseline has no hashes", {}, "dev", "no stage6.paper_hashes"),
                ("baseline has no such set", same, "all", "no stage6.paper_hashes"),
            ]
            for label, hashes, split, expected in failing:
                write_baseline(hashes, split=split)
                code, text = self._compare_cli(run_dir, "--baseline", baseline)
                self.assertEqual(code, 1, f"{label}: {text}")
                self.assertTrue(text.startswith("DIFF"), f"{label}: {text}")
                self.assertIn(expected, text, label)

            write_baseline(same)
            empty = tp / "empty"
            self._write_run_dir(empty, ())
            missing_cache = tp / "missing-cache"
            self._write_run_dir(missing_cache, ("p1", "p2"))
            (missing_cache / "papers/p2.json").write_text(json.dumps({"source_id": "p2", "cache_missing": True}), encoding="utf-8")
            for label, directory, expected in (
                ("run has no papers", empty, "No saved paper JSON files"),
                ("run has no papers directory", tp / "absent", "Missing papers directory"),
                ("a paper was not run", missing_cache, "p2: no paper_hash_entry"),
            ):
                code, text = self._compare_cli(directory, "--baseline", baseline)
                self.assertEqual(code, 1, f"{label}: {text}")
                self.assertNotIn("EQUAL", text, label)
                self.assertIn(expected, text, label)


class TestNormalPathCheck(unittest.TestCase):
    """kb/benchmark/normal_path_check.py, the CI step that compares the normal path with main."""

    def setUp(self) -> None:
        import normal_path_check

        self.npc = normal_path_check
        self.td = tempfile.TemporaryDirectory()
        self.tp = Path(self.td.name)
        self.run_dir = self.tp / "run"
        TestFastLoopCaches._write_run_dir(self.run_dir, ("p1", "p2"), warm=False, store="store-pr")
        self.reference_runs: list[dict[str, object]] = []

    def tearDown(self) -> None:
        self.td.cleanup()

    @staticmethod
    def _baseline_doc(*, store: str, changed_sid: str | None = None) -> str:
        hashes = {sid: {"tool_agnostic_sha256": f"ta-{sid}", "pipeline_output_sha256": f"po-{sid}"} for sid in ("p1", "p2")}
        if changed_sid:
            hashes[changed_sid]["tool_agnostic_sha256"] = "old"
        return json.dumps({"sets": {"dev": {"input_hashes": {"store_sha256": store}, "metrics": {"stage6": {"paper_hashes": hashes}}}}})

    def _baseline(self, *, store: str, changed_sid: str | None = None) -> Path:
        path = self.tp / "baseline.json"
        path.write_text(self._baseline_doc(store=store, changed_sid=changed_sid), encoding="utf-8")
        return path

    def _check(
        self,
        *,
        baseline: Path | None,
        changed: list[str] | None,
        reference_agnostic: str = "ta",
        labels: list[str] | None = None,
        root: Path | None = None,
    ) -> tuple[int, list[str]]:
        from unittest import mock

        def fake_prepare(root: Path, base_ref: str, ref_dir: Path, *, same_npm_inputs: bool) -> tuple[str, str]:
            self.reference_runs.append({"same_npm_inputs": same_npm_inputs})
            return "b" * 40, "linked" if same_npm_inputs else "installed"

        def fake_run(ref_dir: Path, papers: Path, out_dir: Path, workers: int) -> float:
            TestFastLoopCaches._write_run_dir(out_dir, ("p1", "p2"), warm=False, store="store-pr", agnostic=reference_agnostic)
            return 1.0

        patches = [
            mock.patch.object(self.npc, "prepare_reference_checkout", side_effect=fake_prepare),
            mock.patch.object(self.npc, "run_reference", side_effect=fake_run),
        ]
        if changed is not None:
            patches.append(mock.patch.object(self.npc, "changed_paths", return_value=changed))
        with contextlib.ExitStack() as stack, contextlib.redirect_stdout(io.StringIO()):
            for p in patches:
                stack.enter_context(p)
            return self.npc.check(
                root=root or self.tp, run_dir=self.run_dir, baseline=baseline, base_ref="HEAD^1",
                work_dir=self.tp / "work", workers=1, labels=labels or [],
            )

    def _git_repo(self) -> Path:
        repo = self.tp / "repo"
        repo.mkdir()
        for args in (("init", "-q"), ("config", "user.email", "t@example.org"), ("config", "user.name", "T")):
            subprocess.run(["git", *args], cwd=repo, check=True)
        return repo

    @staticmethod
    def _commit(repo: Path, files: dict[str, str | None], message: str) -> None:
        for rel, text in files.items():
            path = repo / rel
            if text is None:
                subprocess.run(["git", "rm", "-q", rel], cwd=repo, check=True)
                continue
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
            subprocess.run(["git", "add", rel], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", message], cwd=repo, check=True)

    def test_same_store_and_equal_hashes_need_no_reference_run(self) -> None:
        code, summary = self._check(baseline=self._baseline(store="store-pr"), changed=["kb/ground.py"])
        self.assertEqual(code, 0)
        self.assertIn("equal", summary[0])
        self.assertEqual(self.reference_runs, [])

    def test_other_store_with_code_change_runs_the_base_commit(self) -> None:
        code, summary = self._check(baseline=self._baseline(store="store-main"), changed=["kb/promote.py", "data/entities/x.jsonl"])
        self.assertEqual(code, 0)
        self.assertEqual(self.reference_runs, [{"same_npm_inputs": True}])
        self.assertIn("base commit bbbbbbbbbbbb", summary[0])

        self.reference_runs.clear()
        code, summary = self._check(
            baseline=self._baseline(store="store-main"), changed=["kb/promote.py"], reference_agnostic="main-output"
        )
        self.assertEqual(code, 1)
        self.assertEqual(len(self.reference_runs), 1)
        self.assertTrue(any("tool_agnostic_sha256 differs from reference run" in line for line in summary))

    def test_stale_baseline_on_the_same_store_is_settled_by_the_base_commit(self) -> None:
        code, _ = self._check(baseline=self._baseline(store="store-pr", changed_sid="p2"), changed=["shared/x.ts"])
        self.assertEqual(code, 0)
        self.assertEqual(len(self.reference_runs), 1)

    def test_inputs_outside_the_store_hash_always_run_the_base_commit(self) -> None:
        # The baseline matches on the same store, but these inputs are not in the store hash.
        for changed in (
            ["kb/promote.py", "kb/benchmark/baseline.json"],
            ["package-lock.json"],
            ["package.json"],
            ["tsconfig.json"],
            ["data/ontology/mapping.json"],
            ["data/vocab/readme.md"],
            ["prompts/grounding.md"],
            ["kb/benchmark/papers.jsonl"],
        ):
            self.reference_runs.clear()
            code, _ = self._check(baseline=self._baseline(store="store-pr"), changed=changed)
            self.assertEqual(code, 0, changed)
            self.assertEqual(len(self.reference_runs), 1, changed)
            npm_changed = any(p in ("package.json", "package-lock.json") for p in changed)
            self.assertEqual(self.reference_runs[0]["same_npm_inputs"], not npm_changed, changed)

    def test_skip_only_when_every_path_is_store_or_never_read(self) -> None:
        for changed in (
            [],
            ["data/entities/x.jsonl", "data/vocab/v.ttl", "kb/curation/c.txt", "docs/intake-benchmark.md", "inbox/p.md"],
            ["website/index.html", ".github/workflows/data.yml", "README.md", "tests/a.test.ts"],
        ):
            self.reference_runs.clear()
            code, summary = self._check(baseline=self._baseline(store="store-main"), changed=changed)
            self.assertEqual(code, 0)
            self.assertEqual(self.reference_runs, [])
            self.assertIn("skipped", summary[0])
        for path in (
            "kb/ground.py", "shared/a.ts", "scripts/b.ts", "lib/c.ts", "prompts/p.md", "package-lock.json",
            "tsconfig.json", "data/ontology/mapping.json", "data/vocab/notes.json", "kb/benchmark/papers.jsonl",
            ".github/workflows/intake-benchmark.yml", "newdir/x.py", "data/research/r.json", "kb_notes.md",
        ):
            self.assertTrue(self.npc.touches_pipeline([path]), path)
            self.assertTrue(self.npc.touches_pipeline(["docs/x.md", path]), path)

    def test_rename_out_of_the_pipeline_counts_both_paths(self) -> None:
        repo = self._git_repo()
        # Rename detection on, as in git's default porcelain configuration.
        subprocess.run(["git", "config", "diff.renames", "true"], cwd=repo, check=True)
        self._commit(repo, {"kb/rules.py": "RULES = 1\n" * 20, "docs/a.md": "a\n"}, "base")
        subprocess.run(["git", "mv", "kb/rules.py", "docs/rules.py"], cwd=repo, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "move"], cwd=repo, check=True)
        paths = self.npc.changed_paths(repo, "HEAD^1")
        self.assertIn("kb/rules.py", paths)
        self.assertIn("docs/rules.py", paths)
        self.assertTrue(self.npc.touches_pipeline(paths))

    def test_baseline_comes_from_the_base_commit(self) -> None:
        repo = self._git_repo()
        rel = "kb/benchmark/baseline.json"
        # Main's baseline records other output; the pull request rewrites it to match its own run.
        self._commit(repo, {rel: self._baseline_doc(store="store-pr", changed_sid="p2"), "kb/promote.py": "a\n"}, "base")
        self._commit(repo, {rel: self._baseline_doc(store="store-pr"), "kb/promote.py": "b\n"}, "pull request")
        self.assertEqual(
            json.loads(self.npc.base_baseline(repo, "HEAD^1", self.tp / "b.json").read_text(encoding="utf-8")),
            json.loads(self._baseline_doc(store="store-pr", changed_sid="p2")),
        )
        code, summary = self._check(baseline=None, changed=None, root=repo, reference_agnostic="main-output")
        self.assertEqual(code, 1)
        self.assertEqual(len(self.reference_runs), 1)
        self.assertIn("differs", summary[0])

        # Code change only, base baseline equal on the same store: settled without a reference run.
        repo2 = self.tp / "repo2"
        shutil.move(str(repo), str(repo2))
        self._commit(repo2, {"kb/promote.py": "c\n", rel: self._baseline_doc(store="store-pr", changed_sid="p2")}, "restore")
        self._commit(repo2, {rel: self._baseline_doc(store="store-pr")}, "main refreshes")
        self._commit(repo2, {"kb/promote.py": "d\n"}, "code only")
        self.reference_runs.clear()
        code, summary = self._check(baseline=None, changed=None, root=repo2)
        self.assertEqual(code, 0)
        self.assertEqual(self.reference_runs, [])
        self.assertIn("kb/benchmark/baseline.json of HEAD^1", summary[0])

    def test_reference_gets_the_base_commit_dependencies(self) -> None:
        from unittest import mock

        root = self.tp / "pr"
        ref = self.tp / "ref"
        (root / "node_modules/.bin").mkdir(parents=True)
        ref.mkdir()
        self.assertEqual(self.npc.install_reference_dependencies(root, ref, same_npm_inputs=True), "linked")
        self.assertTrue((ref / "node_modules").is_symlink())
        (ref / "node_modules").unlink()
        with mock.patch.object(self.npc.subprocess, "run") as run:
            self.assertEqual(self.npc.install_reference_dependencies(root, ref, same_npm_inputs=False), "installed")
        self.assertEqual(run.call_args.args[0][:2], ["npm", "ci"])
        self.assertEqual(run.call_args.kwargs["cwd"], ref)
        self.assertFalse((ref / "node_modules").exists())

    def test_development_set_change_needs_the_label(self) -> None:
        baseline = self._baseline(store="store-pr")
        (self.run_dir / "papers/p2.json").unlink()
        TestFastLoopCaches._write_run_dir(self.run_dir, ("p3",), warm=False, store="store-pr")
        (self.run_dir / "papers/p2.json").unlink(missing_ok=True)
        self.assertEqual(self.npc.dev_set_change(self.run_dir, baseline), (["p3"], ["p2"]))

        code, summary = self._check(baseline=baseline, changed=["kb/benchmark/papers.jsonl"])
        self.assertEqual(code, 1)
        self.assertEqual(self.reference_runs, [])
        self.assertIn("development set changed", summary[0])
        self.assertIn("added ['p3'], removed ['p2']", summary[0])

        code, summary = self._check(baseline=baseline, changed=["kb/benchmark/papers.jsonl"], labels=["intake-output-change"])
        self.assertEqual(len(self.reference_runs), 1)
        self.assertIn("Development set changed, accepted by the intake-output-change label.", summary[0])
        self.assertIn("- added: p3", summary)
        self.assertIn("- removed: p2", summary)

    def test_workflow_starts_for_every_pipeline_input(self) -> None:
        text = (REPO_ROOT / ".github/workflows/intake-benchmark.yml").read_text(encoding="utf-8")
        lists: dict[str, list[str]] = {}
        event = None
        in_paths = False
        for line in text.splitlines():
            if line.startswith("  ") and not line.startswith("    ") and line.strip().endswith(":"):
                event = line.strip()[:-1]
                in_paths = False
            elif line.strip() == "paths:":
                in_paths = True
                lists[event] = []
            elif in_paths and line.strip().startswith("- "):
                lists[event].append(line.strip()[2:].strip('"'))
            elif in_paths and line.strip():
                in_paths = False
        self.assertEqual(sorted(lists), ["pull_request", "push"])
        self.assertEqual(lists["pull_request"], lists["push"])

        def triggers(path: str) -> bool:
            return any(path.startswith(p[:-2]) if p.endswith("/**") else path == p for p in lists["pull_request"])

        code_dirs = ["kb/", "scripts/omics/", "shared/omics/extract/"]  # compute_input_hashes' code hash
        ingest_key_dirs = ["scripts/", "shared/", "lib/", "data/vocab/", "data/ontology/"]
        inputs = [e for e in self.npc.FORCE_REFERENCE_INPUTS] + code_dirs + ingest_key_dirs
        for entry in inputs:
            probe = entry + "x.py" if entry.endswith("/") else entry
            self.assertTrue(triggers(probe), entry)
        for path in ("kb/ground.py", "shared/omics/extract/a.ts", "scripts/omics/b.ts", "lib/omics-profile.ts",
                     "package-lock.json", "tsconfig.json", "prompts/p.md", "data/ontology/mapping.json",
                     ".github/workflows/intake-benchmark.yml"):
            self.assertTrue(triggers(path), path)
            self.assertTrue(self.npc.touches_pipeline([path]), path)

    def test_label_accepts_a_difference_and_lists_it(self) -> None:
        baseline = self._baseline(store="store-main")
        code, summary = self._check(baseline=baseline, changed=["kb/ground.py"], reference_agnostic="main-output", labels=["intake-output-change"])
        self.assertEqual(code, 0)
        self.assertIn("accepted by the intake-output-change label", summary[0])
        self.assertIn("- p1", summary)
        self.assertIn("- p2", summary)
        code, _ = self._check(baseline=baseline, changed=["kb/ground.py"], reference_agnostic="main-output", labels=["other"])
        self.assertEqual(code, 1)

    def test_reference_run_on_another_store_fails(self) -> None:
        import compare_runs as bench_cmp

        ref = self.tp / "ref"
        TestFastLoopCaches._write_run_dir(ref, ("p1", "p2"), warm=False, store="store-other")
        rep = bench_cmp.compare_dir_to_reference_run(self.run_dir, ref)
        self.assertFalse(rep["equal"])
        self.assertTrue(any("reference run used another store" in e for e in rep["errors"]))
        TestFastLoopCaches._write_run_dir(ref, ("p1", "p2"), warm=False, store="store-pr")
        self.assertTrue(bench_cmp.compare_dir_to_reference_run(self.run_dir, ref)["equal"])
        (ref / "papers/p2.json").write_text(json.dumps({"source_id": "p2", "cache_missing": True}), encoding="utf-8")
        rep = bench_cmp.compare_dir_to_reference_run(self.run_dir, ref)
        self.assertFalse(rep["equal"])
        self.assertTrue(any("no paper_hash_entry in the reference run" in e for e in rep["errors"]))

    def test_copy_store_makes_the_store_identical(self) -> None:
        src = self.tp / "src"
        dst = self.tp / "dst"
        for root, files in (
            (src, {"data/entities/a.jsonl": "new a", "data/evidence/x/e.jsonl": "e", "kb/curation/c.txt": "c"}),
            (dst, {"data/entities/a.jsonl": "old a", "data/entities/gone.jsonl": "gone", "kb/ground.py": "code"}),
        ):
            for rel, text in files.items():
                (root / rel).parent.mkdir(parents=True, exist_ok=True)
                (root / rel).write_text(text, encoding="utf-8")
        self.npc.copy_store(src, dst)
        self.assertEqual(
            bench_common.compute_input_hashes(dst)["store_sha256"], bench_common.compute_input_hashes(src)["store_sha256"]
        )
        self.assertFalse((dst / "data/entities/gone.jsonl").exists())
        self.assertEqual((dst / "kb/ground.py").read_text(encoding="utf-8"), "code")


def _load_origin_main_ground() -> types.ModuleType | None:
    """kb/ground.py as committed on origin/main, executed in memory; None when the ref is not fetched."""
    name = "ground_origin_main"
    if name in sys.modules:
        return sys.modules[name]
    try:
        src = subprocess.run(
            ["git", "show", "origin/main:kb/ground.py"],
            cwd=REPO_ROOT, capture_output=True, text=True, check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return None
    mod = types.ModuleType(name)
    mod.__file__ = str(KB_DIR / "ground.py")
    sys.modules[name] = mod
    try:
        exec(compile(src, "origin/main:kb/ground.py", "exec"), mod.__dict__)
    except BaseException:
        del sys.modules[name]
        raise
    return mod


class TestGroundEvidenceMatchesMain(unittest.TestCase):
    """The grounder must give main's citations, notes and decision_id while GROUNDER_VERSION is unchanged."""

    def setUp(self) -> None:
        self.head = bench_stages.kb_ground
        self.main = _load_origin_main_ground()
        if self.main is None:
            if os.environ.get("REQUIRE_MAIN_GROUND_PARITY"):
                self.fail("origin/main:kb/ground.py is not available; fetch origin/main")
            self.skipTest("origin/main is not fetched in this checkout")
        if self.main.GROUNDER_VERSION != self.head.GROUNDER_VERSION:
            self.skipTest("GROUNDER_VERSION differs from origin/main, so decision ids are expected to change")

    def _doc(self, source_id: str, *, paragraphs: list[str], row_xrefs: dict[tuple[int, str], list[str]]):
        refs = {
            "r12": {"text": "Zhou et al. DNABERT-2 2023", "dois": ["10.1000/dnabert2"]},
            "r15": {"text": "Other ref 2022", "dois": ["10.1000/other"]},
        }
        return self.head._SourceDocInfo(
            source_id=source_id,
            artifact_sha256="0" * 64,
            media_type="application/xml",
            paper_doi="10.1000/paper",
            paper_title="Paper",
            abstract_text="",
            refs_by_id=refs,
            footnotes_by_id={},
            paragraphs=[(p, [], []) for p in paragraphs],
            table_row_xrefs=row_xrefs,
            table_row_footnotes={},
            availability_urls=[],
            availability_sentences=[],
            plain_text=" ".join(paragraphs),
        )

    def _assert_same(self, name: str, locations: list[tuple[str, int, str]], docs: dict[str, object]) -> dict[str, object]:
        ev_main = self.main._extract_source_evidence_for_row(name, locations, docs, {})
        ev_head = self.head._extract_source_evidence_for_row(name, locations, docs, {}, doc_sentence_cache={})
        self.assertEqual(ev_head, ev_main)
        cfg = {
            "id": "cfg-parity",
            "kind": "configuration",
            "name": name,
            "status": "candidate",
            "facets": {},
            "source_ids": sorted({loc[0] for loc in locations}),
            "links": [],
            "attributes": {"reported_name": name},
        }
        dec_main = self.main.decide_configuration(
            cfg, self.main.build_store_index({}), row_locations=locations, source_docs=docs, raw_xml_roots={}
        )
        dec_head = self.head.decide_configuration(
            cfg, self.head.build_store_index({}), row_locations=locations, source_docs=docs, raw_xml_roots={},
            doc_sentence_cache={},
        )
        self.assertEqual(dec_head["decision_id"], dec_main["decision_id"])
        self.assertEqual(dec_head, dec_main)
        return ev_main

    def test_system_in_two_tables_of_one_source(self) -> None:
        norm = self.head._gr._norm_model_tokens("DNABERT-2")
        text = "We compare DNABERT-2 [[XREF:r12]] on tasks."
        locations = [("A", 0, "Table 1"), ("A", 1, "Table 2")]

        both = self._doc("A", paragraphs=[text], row_xrefs={(1, norm): ["r15", "r12"]})
        ev = self._assert_same("DNABERT-2", locations, {"A": both})
        self.assertEqual(ev["citations"], ["Zhou et al. DNABERT-2 2023", "Other ref 2022"])
        self.assertEqual(ev["notes"], ["table 2 row xref r15", "text citation r12 next to 'DNABERT-2'"])

        later_table_only = self._doc("A", paragraphs=[text], row_xrefs={(1, norm): ["r12"]})
        ev = self._assert_same("DNABERT-2", locations, {"A": later_table_only})
        self.assertEqual(ev["notes"], ["text citation r12 next to 'DNABERT-2'"])

    def test_system_in_two_sources(self) -> None:
        norm = self.head._gr._norm_model_tokens("DNABERT-2")
        doc_a = self._doc("A", paragraphs=["We compare DNABERT-2 [[XREF:r12]] on tasks."], row_xrefs={})
        doc_b = self._doc("B", paragraphs=["DNABERT-2 [[XREF:r15]] is a baseline."], row_xrefs={(0, norm): ["r12", "r15"]})
        self._assert_same("DNABERT-2", [("A", 0, "Table 1"), ("B", 0, "Table 1")], {"A": doc_a, "B": doc_b})


if __name__ == "__main__":
    unittest.main()

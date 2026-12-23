"""The version drift audit's matching of tests across two versions of a paper."""

from __future__ import annotations

import sqlite3
import unittest
from pathlib import Path

from kb.audits import AuditContext
from kb.audits import version_cell_drift as drift
from kb.tests.test_audits import add_result, add_source, create_schema


class VersionDrift(unittest.TestCase):
    def test_names_are_compared_without_versions_or_brackets(self):
        self.assertEqual(drift._norm_system_label(None), "")
        self.assertEqual(drift._norm_system_label(" DeepSet  [Paper v2]"), "deepsets")
        self.assertEqual(drift._norm_dataset(None), "")
        self.assertEqual(drift._norm_dataset("MassSpecGym v1.2 (test)"), "massspecgym test")

    def test_two_tests_match_by_record_setting_or_dataset(self):
        def test(assessment, setting=None, sig=("", "", False), benchmark=None):
            return {"assessment_id": assessment, "setting_id": setting, "test_sig": sig, "benchmark_id": benchmark}

        same = drift._compatible_tests
        self.assertTrue(same(test("p1"), test("p1")))
        self.assertTrue(same(test("p1", "setting"), test("p2", "setting")))
        self.assertTrue(same(test("p1", sig=("norman19", "", False)), test("p2", sig=("norman19", "", False))))
        self.assertFalse(
            same(test("p1", sig=("norman19", "no-formula", False)), test("p2", sig=("norman19", "", False)))
        )
        self.assertFalse(
            same(
                test("p1", sig=("norman19", "", False), benchmark="b1"),
                test("p2", sig=("norman19", "", False), benchmark="b2"),
            )
        )
        self.assertFalse(same(test("p1"), test("p2")), "nothing names the dataset")
        self.assertTrue(drift._scale_close(0.0, 0.0))
        self.assertFalse(drift._scale_close(0.0, 0.1))

    def test_a_store_without_the_tables_is_not_checked(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        result = drift.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual(result.status, "not checked")
        self.assertIn("missing database tables: record", result.reason)

    def test_a_result_both_versions_cite_and_equal_zeros_are_not_drift(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        create_schema(db)
        add_source(db, "s-v1", "Paper V1", "https://arxiv.org/pdf/2605.19752", study_id="st-v")
        add_source(db, "s-v2", "Paper V2", "https://arxiv.org/pdf/2605.19752v2", study_id="st-v")
        db.execute(
            "INSERT INTO record (id, kind, name, status) VALUES ('sys1', 'model', 'Model', 'source_checked'), ('p1', 'protocol', 'Test one', 'source_checked')"
        )
        db.execute("INSERT INTO system (id, root_id) VALUES ('sys1', 'sys1')")
        db.execute("INSERT INTO assessment (id) VALUES ('p1')")
        add_source(db, "s-v3", "Paper V3", "https://arxiv.org/pdf/2605.19752v3", study_id="st-v")
        add_source(db, "s-w1", "Other V1", "https://arxiv.org/pdf/2606.00001v1", study_id="st-w")
        add_source(db, "s-w2", "Other V2", "https://arxiv.org/pdf/2606.00001v2", study_id="st-w")
        add_source(db, "s-else", "Unrelated", "https://journal.example/else", study_id="st-else")
        add_result(db, "r-zero-1", "e1", "sys1", "p1", "error", "unitless", 0.0, "0", sources=["s-v1", "s-v3"])
        add_result(db, "r-zero-2", "e2", "sys1", "p1", "error", "unitless", 0.0, "0.0", sources=["s-v2"])
        add_result(db, "r-both", "e3", "sys1", "p1", "error", "unitless", 0.0, "0", sources=["s-v1", "s-v2"])
        add_result(db, "r-else", "e5", "sys1", "p1", "error", "unitless", 9.0, "9", sources=["s-else"])
        add_result(db, "r-w1", "e6", "sys1", "p1", "error", "unitless", 1.0, "1", sources=["s-w1"])
        add_result(db, "r-w2", "e7", "sys1", "p1", "error", "unitless", None, "not reported", sources=["s-w2"])
        result = drift.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual((result.status, result.findings), ("checked", []))
        add_result(db, "r-drift", "e4", "sys1", "p1", "error", "unitless", 1.0, "1", sources=["s-v2"])
        result = drift.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual(
            [f.record_ids for f in result.findings],
            [["r-drift", "r-zero-1"]],
            "found through two version pairs, reported once",
        )

    def test_a_store_with_no_paper_in_two_versions_has_nothing_to_compare(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        create_schema(db)
        result = drift.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual((result.status, result.summary), ("checked", {"version_pairs": 0, "differences": 0}))


if __name__ == "__main__":
    unittest.main()

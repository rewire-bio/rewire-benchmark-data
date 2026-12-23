"""The small command line scripts over the store: kb/inventory.py, kb/report.py and the runner in
kb/audit.py. Each runs here on a store or database of a few rows made for the test."""

from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from kb import audit, inventory, report
from kb.audits import AuditResult, Finding


def run(main, *argv: str) -> str:
    out = io.StringIO()
    with mock.patch.object(sys, "argv", ["prog", *argv]), contextlib.redirect_stdout(out):
        main()
    return out.getvalue()


class InTempDir(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        cwd = os.getcwd()
        self.addCleanup(os.chdir, cwd)
        os.chdir(self.root)


class Inventory(InTempDir):
    def test_value_types_are_named_in_plain_words(self):
        values = [True, 3, 0.5, "x", [1], {"a": 1}, None]
        self.assertEqual(
            [inventory.kind_of(v) for v in values],
            ["true/false", "number", "number", "text", "list", "object", "null"],
        )

    def test_every_kind_attribute_link_and_status_is_counted(self):
        (self.root / "data/entities").mkdir(parents=True)
        (self.root / "data/evidence/batch").mkdir(parents=True)
        (self.root / "data/entities/models.jsonl").write_text(
            json.dumps({"id": "m1", "kind": "model", "status": "active", "attributes": {"parameters": 5, "open": True}})
            + "\n\n"
            + json.dumps({"id": "m2", "kind": "model", "status": "active", "attributes": {"parameters": "5M"}})
            + "\n"
        )
        (self.root / "data/evidence/batch/results.jsonl").write_text(
            json.dumps(
                {
                    "id": "r1",
                    "kind": "result",
                    "status": "reviewed",
                    "links": [
                        {"relation": "of_system", "target_id": "m1"},
                        {"relation": "from_source", "target_id": "gone"},
                    ],
                }
            )
            + "\n"
        )
        text = run(inventory.main)
        self.assertIn("| model | 2 | 2 | 0 |", text)
        self.assertIn("| result | 1 | 0 | 2 |", text)
        self.assertIn("Total: 3 records.", text)
        self.assertIn("Status: `active` 2", text)
        self.assertIn("| parameters | 2 | 100% | number, text |", text)
        self.assertIn("| open | 1 | 50% | true/false |", text)
        self.assertIn("| of_system | model | 1 |", text)
        self.assertIn("| from_source | missing | 1 |", text)


def report_db(path: Path) -> None:
    """Two studies that measured models A and B in one setting and order them differently."""
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE record (id, name);
        CREATE TABLE source_study (source_id, study_id);
        CREATE TABLE protocol_setting (protocol_id, setting_id, grade, metric);
        CREATE TABLE observation_v (study_id, assessment_id, root_id, root_name, metric, value, origin);
        CREATE TABLE setting_cell_v (setting_id, root_id, root_name, metric, study_id, highest);
        INSERT INTO record VALUES ('src-1', 'First paper'), ('src-3', 'Third paper');
        INSERT INTO source_study VALUES ('src-1', 'study-1'), ('src-3', 'study-3');
        INSERT INTO protocol_setting VALUES ('p1', 'setting-x', 'same', NULL), ('p2', 'setting-x', 'near', NULL);
        INSERT INTO observation_v VALUES
          ('study-1', 'p1', 'a', 'Model A', 'auroc', 0.9, 'paper'),
          ('study-1', 'p1', 'a', 'Model A', 'auroc', 0.8, 'paper'),
          ('study-1', 'p1', 'b', 'Model B', 'auroc', 0.7, 'paper'),
          ('study-2', 'p2', 'a', 'Model A', 'auroc', 0.6, 'paper'),
          ('study-2', 'p2', 'b', 'Model B', 'auroc', 0.7, 'paper'),
          ('study-3', 'p9', 'c', 'Model C', 'auroc', 0.5, 'paper');
        INSERT INTO setting_cell_v VALUES
          ('setting-x', 'a', 'Model A', 'auroc', 'study-1', 0.9),
          ('setting-x', 'b', 'Model B', 'auroc', 'study-1', 0.7),
          ('setting-x', 'a', 'Model A', 'auroc', 'study-2', 0.6),
          ('setting-x', 'b', 'Model B', 'auroc', 'study-2', 0.7);
        """
    )
    db.commit()
    db.close()


class Report(InTempDir):
    def setUp(self):
        super().setUp()
        self.db = self.root / "kb.sqlite"
        report_db(self.db)

    def test_a_study_is_set_beside_the_others_that_measured_the_same(self):
        text = run(report.main, "src-1", "--db", str(self.db))
        self.assertIn("# First paper", text)
        self.assertIn("Study `study-1`: 3 results for 2 models or methods on 1 tests.", text)
        self.assertIn("## Numbers another study also reports: 2", text)
        self.assertIn("| setting-x | Model A | auroc | 0.8 to 0.9 | 1 | 0.6 |", text)
        self.assertIn("| setting-x | Model B | auroc | 0.7 | 1 | 0.7 |", text)
        self.assertIn("## Pairs it orders differently from another study: 1", text)
        self.assertIn(
            "- setting-x, auroc: this study puts Model A ahead of Model B; 1 other study does the opposite.", text
        )

    def test_a_study_nobody_else_measured_has_nothing_to_compare(self):
        text = run(report.main, "src-3", "--db", str(self.db))
        self.assertIn("## Numbers another study also reports: 0", text)
        self.assertNotIn("| Setting or protocol |", text)
        self.assertIn("## Pairs it orders differently from another study: 0", text)

    def test_an_unknown_source_stops_with_its_name(self):
        with self.assertRaisesRegex(SystemExit, "No source nope"):
            run(report.main, "nope", "--db", str(self.db))


def finding(audit_id: str, record: str) -> Finding:
    return Finding(audit_id=audit_id, rule="rule", record_ids=[record], values={}, action=f"fix {record}")


def results() -> list[AuditResult]:
    return [
        AuditResult(audit_id="a1", statement="s", status="checked", needs=[], findings=[finding("a1", "rec1")]),
        AuditResult(
            audit_id="a2", statement="s", status="checked", needs=[], findings=[finding("a2", "rec2")], advisory=True
        ),
        AuditResult(audit_id="a3", statement="s", status="not checked", needs=["boards"], reason="no boards file"),
    ]


class AuditRunner(InTempDir):
    def setUp(self):
        super().setUp()
        self.db = self.root / "kb.sqlite"
        sqlite3.connect(self.db).close()
        self.baseline = self.root / "audits" / "baseline.json"
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("GITHUB_ACTIONS", None)

    def main(self, *argv: str, found: list[AuditResult] | None = None) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(audit, "run_audits", return_value=results() if found is None else found),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            code = audit.main(["--db", str(self.db), "--baseline", str(self.baseline), *argv])
        return code, out.getvalue(), err.getvalue()

    def test_a_baseline_that_does_not_exist_is_empty(self):
        self.assertEqual(audit.load_baseline(self.baseline), {})

    def test_a_new_finding_fails_and_an_advisory_one_does_not(self):
        code, out, _ = self.main()
        self.assertEqual(code, 1)
        self.assertIn("[a1] checked: 1 findings (new=1, fixed=0, baseline=0)", out)
        self.assertIn(f"  NEW {finding('a1', 'rec1').finding_id} (rule) [rec1]: fix rec1", out)
        self.assertIn("[a2] [advisory] checked: 1 findings (new=1, fixed=0, baseline=0)", out)
        self.assertIn("[a3] NOT CHECKED: no boards file", out)
        code, _, _ = self.main(found=results()[1:])
        self.assertEqual(code, 0)

    def test_new_findings_are_marked_as_errors_on_github(self):
        os.environ["GITHUB_ACTIONS"] = "true"
        _, out, _ = self.main()
        self.assertIn("  ::error::NEW ", out)

    def test_a_written_baseline_accepts_the_findings_and_reports_fixed_ones(self):
        code, out, _ = self.main("--write-baseline")
        self.assertEqual(code, 0)
        self.assertIn("[a1] checked: 1 findings (new=0, fixed=0, baseline=1)", out)
        self.assertEqual(sorted(audit.load_baseline(self.baseline)), ["a1", "a2", "a3"])
        code, out, _ = self.main(found=[AuditResult(audit_id="a1", statement="s", status="checked", needs=[])])
        self.assertEqual(code, 0)
        self.assertIn("  FIXED (1 resolved since baseline): ", out)

    def test_a_baseline_written_for_some_audits_keeps_the_others(self):
        self.main("--write-baseline")
        before = audit.load_baseline(self.baseline)
        replaced = AuditResult(
            audit_id="a1", statement="s", status="checked", needs=[], findings=[finding("a1", "rec9")]
        )
        with mock.patch.object(audit, "ALL_AUDITS", [mock.Mock(id="a1")]):
            code, _, _ = self.main("--write-baseline", "--only", "a1", found=[replaced])
        self.assertEqual(code, 0)
        after = audit.load_baseline(self.baseline)
        self.assertEqual(after["a1"], {finding("a1", "rec9").finding_id})
        self.assertEqual(after["a2"], before["a2"])

    def test_the_json_report_says_whether_the_run_failed(self):
        path = self.root / "out" / "report.json"
        self.main("--json", str(path))
        written = json.loads(path.read_text())
        self.assertTrue(written["failed"])
        self.assertEqual([a["diff"]["new"] for a in written["audits"]][2], [])
        self.assertEqual(len(written["audits"][0]["diff"]["new"]), 1)

    def test_an_unknown_audit_or_a_missing_database_is_refused(self):
        code, _, err = self.main("--only", "no-such-audit")
        self.assertEqual(code, 2)
        self.assertIn("Unknown audit id(s): no-such-audit", err)
        self.db.unlink()
        code, _, err = self.main()
        self.assertEqual(code, 2)
        self.assertIn("Database not found", err)

    def test_only_the_named_audits_run(self):
        ran = []

        def make(name: str) -> mock.Mock:
            return mock.Mock(id=name, run=lambda ctx: ran.append(name) or name)

        with mock.patch.object(audit, "ALL_AUDITS", [make("x"), make("y")]):
            self.assertEqual(audit.run_audits(db=None, root=self.root, only={"y"}), ["y"])
            self.assertEqual(audit.run_audits(db=None, root=self.root), ["x", "y"])
        self.assertEqual(ran, ["y", "x", "y"])


if __name__ == "__main__":
    unittest.main()

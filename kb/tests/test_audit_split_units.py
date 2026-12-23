"""Pairs the split-studies audit must leave alone or report by a weaker rule, on a small store:
linked companions, one DOI under two records, a title match with nothing else, a DOI named in a
description, and a result that cites a paper and an unnamed copy of it."""

from __future__ import annotations

import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_audits import add_result, add_source, create_schema  # noqa: E402

from kb.audits import AuditContext  # noqa: E402
from kb.audits import split_studies  # noqa: E402


class SplitStudyPairs(unittest.TestCase):
    def test_each_pair_is_reported_by_the_strongest_rule_that_holds(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        create_schema(db)
        sources = [
            ("title-a", "A Title Shared By Two Records", "https://journal.example/a", None, None),
            ("title-b", "A Title Shared By Two Records", "https://other.example/b", "10.1000/title", None),
            ("part-a", "Two Parts Of One Study Record", "https://journal.example/m", None, None),
            ("part-b", "Two Parts Of One Study Record", "https://journal.example/n", None, None),
            ("doi-a", "One Paper Entered Twice Over", "https://journal.example/c", "10.1000/same", None),
            ("doi-b", "One Paper Entered Twice Over", "https://journal.example/d", "https://doi.org/10.1000/same.", None),
            ("linked-a", "A Paper And Its Later Version", "https://journal.example/e", None, None),
            ("linked-b", "A Paper And Its Later Version", "https://journal.example/f", None, None),
            ("names-a", "The Preprint", "https://server.example/g", "10.1000/preprint", "Published as doi:10.1000/journal; this is doi:10.1000/preprint."),
            ("names-b", "The Journal Article", "https://journal.example/h", "10.1000/journal", None),
            ("copy", "Tables From The Paper", "https://files.example/i", None, None),
            ("paper", "The Paper Itself", "https://journal.example/j", "10.1000/paper", None),
            ("supplement", "Supplementary Tables", "https://files.example/k", None, None),
            ("main", "The Main Article", "https://journal.example/l", "10.1000/main", None),
        ]  # fmt: skip
        for sid, name, url, doi, description in sources:
            add_source(
                db, sid, name, url, doi=doi, study_id="study-parts" if sid.startswith("part-") else f"study-{sid}"
            )
            db.execute("UPDATE record SET description = ? WHERE id = ?", (description, sid))
        db.execute(
            "INSERT INTO link (from_id, position, relation, to_id) VALUES ('linked-b', 0, 'supersedes', 'linked-a'), ('supplement', 0, 'companion_of', 'main')"
        )
        db.execute(
            "INSERT INTO record (id, kind, name, status) VALUES ('m1', 'model', 'M1', 'source_checked'), ('p1', 'protocol', 'P1', 'source_checked')"
        )
        db.execute("INSERT INTO system (id, root_id) VALUES ('m1', 'm1')")
        db.execute("INSERT INTO assessment (id) VALUES ('p1')")
        cited = [
            ["title-a"],
            ["title-b"],
            ["doi-a"],
            ["doi-b"],
            ["linked-a"],
            ["linked-b"],
            ["names-a"],
            ["names-b"],
            ["copy", "paper"],
            ["supplement", "main"],
            ["paper"],
            ["title-a", "title-b"],
            ["part-a"],
            ["part-b"],
        ]
        for i, source_ids in enumerate(cited):
            add_result(db, f"r{i}", f"e{i}", "m1", "p1", "auroc", "unitless", 0.5, "0.5", sources=source_ids)

        with tempfile.TemporaryDirectory() as tmp:
            findings_path, boards_path = Path(tmp) / "discrepancies.json", Path(tmp) / "boards.json"
            study = {"role": "consensus", "source_ids": ["title-a"]}
            findings_path.write_text(json.dumps({"discrepancies": [
                {"id": "settled", "resolved": True, "studies": [{"key": "a", **study}, {"key": "b", "role": "consensus", "source_ids": ["title-b"]}]},
                {"id": "one-study-twice", "studies": [{"key": "a", **study}, {"key": "a", "role": "consensus", "source_ids": ["title-b"]}]},
                {"id": "one-per-role", "studies": [{"key": "a", **study}, {"key": "b", "role": "outlier", "source_ids": ["title-b"]}]},
                {"id": "split", "studies": [{"key": "a", **study}, {"key": "b", "role": "consensus", "source_ids": ["title-b"]}]},
            ]}))  # fmt: skip
            boards_path.write_text(json.dumps({"boards": [{
                "use_case": "uc1", "studies": {"a": {"source_ids": ["title-a"]}, "b": {"source_ids": ["title-b"]}},
                "rows": [{"model_id": "m1", "studies": {"a": 1}}, {"model_id": "m2", "studies": {"a": 1, "b": 1}}],
            }]}))  # fmt: skip
            result = split_studies.run(
                AuditContext(db=db, root=Path(tmp), boards_path=boards_path, discrepancies_path=findings_path)
            )

        self.assertEqual(
            {tuple(f.record_ids): f.rule for f in result.findings},
            {
                ("title-a", "title-b"): "same-title",
                ("names-a", "names-b"): "preprint-version",
                ("copy", "paper"): "co-cited-paper",
            },
        )
        named = next(f for f in result.findings if f.rule == "preprint-version")
        self.assertEqual(named.values["signals"], ["named-doi:10.1000/journal"])
        self.assertEqual(result.summary["inflated_discrepancy_ids"], ["split"])
        self.assertEqual(result.summary["board_rows_inflated"], 1)
        self.assertEqual(result.summary["discrepancies_inflated"], 1)
        self.assertEqual(split_studies.normalize_title(None), "")
        self.assertEqual(split_studies.normalize_title("A Study (bioRxiv v2)"), "a study")


if __name__ == "__main__":
    unittest.main()

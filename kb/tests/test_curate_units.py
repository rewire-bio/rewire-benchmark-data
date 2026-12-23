"""The curation loader refuses rows that point at records the database does not hold; the search
index and the collation key on their smallest inputs."""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "kb"))
import collation  # noqa: E402
import curate  # noqa: E402
import search  # noqa: E402


class CurationPointsAtRecords(unittest.TestCase):
    def test_a_fact_row_for_a_record_the_database_lacks_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "page.json").write_text(json.dumps({"record_id": "m-gone", "structured": [{"checkpoint": "base"}]}))
            db = sqlite3.connect(":memory:")
            db.execute("CREATE TABLE record (id TEXT PRIMARY KEY, extra TEXT)")
            tables = {"checkpoint": (f"{tmp}/*.json", "model_id", ["checkpoint"], "checkpoints")}
            with mock.patch.object(curate, "STRUCTURED", tables), self.assertRaises(SystemExit) as stop:
                curate.load_structured(db)
        self.assertEqual(str(stop.exception), "1 rows of checkpoint point at records that do not exist")

    def test_a_protocol_link_to_a_record_the_database_lacks_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            links, path = Path(tmp, "protocol_settings.jsonl"), Path(tmp, "kb.sqlite")
            links.write_text(json.dumps({"protocol_id": "p-gone", "setting_id": "s1", "grade": "near"}) + "\n")
            db = sqlite3.connect(path)
            db.execute("CREATE TABLE record (id TEXT PRIMARY KEY, extra TEXT)")
            db.commit()
            db.close()
            tables = {"protocol_setting": (str(links), ["protocol_id", "setting_id", "grade"])}
            with mock.patch.object(curate, "TABLES", tables), mock.patch.object(curate, "STRUCTURED", {}), \
                    mock.patch.object(sys, "argv", ["curate.py", "--db", str(path)]), \
                    contextlib.redirect_stdout(io.StringIO()), self.assertRaises(SystemExit) as stop:
                curate.main()
        self.assertEqual(str(stop.exception), "1 protocol links point at records that do not exist")


class SmallestInputs(unittest.TestCase):
    def test_text_without_a_word_adds_nothing_to_the_search_index(self) -> None:
        index = search.SearchIndex()
        index.add("m1", "name", " - ")
        self.assertEqual((index.docs, dict(index.postings)), ({}, {}))

    def test_every_compatibility_form_has_a_sort_key(self) -> None:
        for ch in sorted(collation.COMPAT):
            self.assertTrue(collation.locale_key_simple(ch), ch)


if __name__ == "__main__":
    unittest.main()

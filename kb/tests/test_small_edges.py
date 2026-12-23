"""Small refusals and fallbacks: the agent's model client, the duplicate search, and the check that
the database gives back the store's records."""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "kb"))
import duplicates  # noqa: E402
import migrate  # noqa: E402
from queries import ID  # noqa: E402

from kb.archive_agent import llm  # noqa: E402

DB = ROOT / "kb" / "build" / "kb.sqlite"


class ModelClient(unittest.TestCase):
    def test_a_request_is_posted_with_the_key_and_read_as_json(self):
        class Response:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def read(self):
                return b'{"choices": []}'

        client = llm.LLM(cap_usd=1.0, api_key="secret")
        with mock.patch.object(llm.urllib.request, "urlopen", return_value=Response()) as opened:
            self.assertEqual(client._http_post({"model": "m"}), {"choices": []})
        request = opened.call_args[0][0]
        self.assertEqual(
            (request.full_url, request.get_header("Authorization"), json.loads(request.data)),
            (llm.ENDPOINT, "Bearer secret", {"model": "m"}),
        )

    def test_no_key_means_no_model_and_a_broken_object_is_passed_over(self):
        with self.assertRaisesRegex(llm.ModelUnavailable, "OPENROUTER_API_KEY is not set"):
            llm.LLM(cap_usd=1.0, api_key="").ask_json("system", "user")
        self.assertEqual(llm.parse_json_object('first {not: json} then {"b": 1}'), {"b": 1})
        self.assertEqual(llm.parse_json_object('{"a": [1, 2]} trailing'), {"a": [1, 2]})


class Index:
    labels = {ID + "model-a": "Alpha Net", ID + "model-b": "Alpha Net v2"}


class Records:
    kind_class = {"model": "rb:Model"}
    index = Index()

    def __init__(self, hits=None):
        self.hits = hits

    def search(self, label, types=None, limit=20):
        if self.hits is None:
            raise ValueError("text must contain at least one letter or digit")
        return {"results": self.hits}

    def name_of(self, record_id):
        return ("model", Index.labels.get(ID + record_id))


class DuplicateSearch(unittest.TestCase):
    def test_a_draft_without_a_name_has_no_duplicates(self):
        rules = duplicates.Duplicates(Records([]))
        self.assertEqual(rules.possible({"id": "d", "name": None}, {}), ([], 0))
        self.assertEqual(rules.possible({"id": "d", "name": "?!"}, {}), ([], 0))

    def test_a_search_that_refuses_the_name_still_leaves_the_same_name_rule(self):
        found, omitted = duplicates.Duplicates(Records(None)).possible(
            {"id": "d", "name": "alpha-net", "kind": "model"}, {}
        )
        self.assertEqual([(f["id"], f["match"]) for f in found], [("model-a", "same name")])
        self.assertEqual(omitted, 0)

    def test_hits_that_are_the_draft_itself_or_not_records_are_passed_over(self):
        def hit(iri, label):
            return {"iri": iri, "label": label, "matched": ["label"], "score": 1.0}

        hits = [
            hit(ID + "model-b", "Alpha Net v2"),
            hit(ID + "discrepancy/1", "Alpha Net v2"),
            hit("https://elsewhere.example/x", "Alpha Net v2"),
            hit(ID + "model-a", "Alpha Net"),
        ]
        found, _ = duplicates.Duplicates(Records(hits)).possible(
            {"id": "model-b", "name": "Alpha Net v2", "kind": "model"}, {}
        )
        self.assertEqual([(f["id"], f["match"], f["rank"]) for f in found], [("model-a", "search", 1)])


class Rebuild(unittest.TestCase):
    def test_a_build_replaces_the_file_that_was_there(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        out = folder / "kb.sqlite"
        out.write_text("not a database")
        with (
            mock.patch.object(sys, "argv", ["migrate.py", "--out", str(out)]),
            mock.patch.object(migrate, "load", return_value=0),
            mock.patch.object(migrate, "derive"),
            contextlib.redirect_stdout(io.StringIO()) as said,
            self.assertRaises(SystemExit) as stop,
        ):
            migrate.main()
        self.assertEqual(stop.exception.code, 0)
        self.assertIn("Loaded 0 records", said.getvalue())
        self.assertNotEqual(out.read_bytes(), b"not a database")


@unittest.skipUnless(DB.exists(), "needs kb/build/kb.sqlite")
class StoreCheck(unittest.TestCase):
    def test_a_record_the_database_gives_back_differently_is_named(self):
        files = migrate.store_files(ROOT)
        self.assertTrue(files and all(os.path.isfile(f) for f in files))
        with contextlib.chdir(ROOT):
            self.assertEqual(migrate.store_files(), [os.path.relpath(f, ROOT) for f in files])
        with open(files[0]) as handle:
            first = json.loads(handle.readline())
        changed = {**first, "name": str(first.get("name")) + " (changed)"}
        db = sqlite3.connect(f"file:{DB}?mode=ro", uri=True)
        self.addCleanup(db.close)
        out = io.StringIO()
        with (
            mock.patch.object(migrate, "read_records", return_value=iter([first, changed])),
            contextlib.redirect_stdout(out),
        ):
            self.assertFalse(migrate.check(db))
        self.assertIn(f"  differs: {first['id']} in ['name']", out.getvalue())
        self.assertIn("Checked 2 records against the store: 1 differ", out.getvalue())


if __name__ == "__main__":
    unittest.main()

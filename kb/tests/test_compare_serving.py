"""Unit tests for kb/tools/compare_serving.py."""
from __future__ import annotations

import contextlib
import gzip
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS_DIR = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS_DIR))

import compare_serving  # noqa: E402


def _make_gz(text: str, compresslevel: int = 6, mtime: int = 0) -> bytes:
    return gzip.compress(text.encode("utf-8"), compresslevel=compresslevel, mtime=mtime)


def _create_db(
    path: Path,
    *,
    page_size: int = 4096,
    meta_rows: list[tuple[str, str]] | None = None,
    blob_rows: list[tuple[str, bytes]] | None = None,
    record_rows: list[tuple[str, str, str, bytes, int | None]] | None = None,
    extra_sql: str = "",
) -> None:
    if path.exists():
        path.unlink()
    db = sqlite3.connect(path)
    db.executescript(
        f"""
        PRAGMA page_size = {page_size};
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE blobs (key TEXT PRIMARY KEY, value BLOB NOT NULL);
        CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, gz BLOB NOT NULL, depth_tier INTEGER);
        CREATE INDEX records_kind ON records (kind, id);
        {extra_sql}
        """
    )
    if meta_rows:
        db.executemany("INSERT INTO meta VALUES (?, ?)", meta_rows)
    if blob_rows:
        db.executemany("INSERT INTO blobs VALUES (?, ?)", blob_rows)
    if record_rows:
        db.executemany("INSERT INTO records VALUES (?, ?, ?, ?, ?)", record_rows)
    db.commit()
    db.close()


class CompareServingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def _run_main(self, argv: list[str]) -> tuple[int, str]:
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            code = compare_serving.main(argv)
        return code, buf.getvalue()

    def test_ignores_page_layout_row_order_gzip_headers_and_whitespace(self) -> None:
        old = self.dir / "old.sqlite"
        new = self.dir / "new.sqlite"
        _create_db(
            old,
            page_size=4096,
            meta_rows=[
                ("release_id", "2026-12-02-abc123def456"),
                ("release_json", '{"release_id":"r1","counts":{"model":1}}'),
            ],
            blob_rows=[("list_entries", _make_gz('[{"id":"a","ok":true}]', compresslevel=9, mtime=100))],
            record_rows=[
                ("rec-1", "model", "source_checked", _make_gz('{"id":"rec-1","tol":0.00001}', 9, 100), 1),
                ("rec-2", "result", "source_checked", _make_gz('{"id":"rec-2","n":10}', 9, 100), None),
            ],
        )
        _create_db(
            new,
            page_size=8192,
            meta_rows=[
                ("release_json", '{ "release_id": "r1", "counts": { "model": 1 } }'),
                ("release_id", "2026-12-02-abc123def456"),
            ],
            blob_rows=[("list_entries", _make_gz('[ { "id": "a", "ok": true } ]', compresslevel=1, mtime=999))],
            record_rows=[
                ("rec-2", "result", "source_checked", _make_gz('{"id": "rec-2", "n": 10}', 1, 999), None),
                ("rec-1", "model", "source_checked", _make_gz('{"id": "rec-1", "tol": 0.00001}', 1, 999), 1),
            ],
        )
        schema_problems, reports = compare_serving.compare_files(old, new)
        self.assertEqual(schema_problems, [])
        self.assertTrue(all(r.ok for r in reports))
        by_name = {r.name: r for r in reports}
        self.assertEqual(by_name["meta"].equal, 2)
        self.assertEqual(by_name["blobs"].equal, 1)
        self.assertEqual(by_name["records"].equal, 2)
        self.assertEqual(self._run_main([str(old), str(new)])[0], 0)

    def test_detects_missing_extra_and_differing_rows_capped_at_max_diffs(self) -> None:
        old = self.dir / "old.sqlite"
        new = self.dir / "new.sqlite"
        _create_db(
            old,
            record_rows=[
                ("a", "model", "source_checked", _make_gz('{"v":1}'), 1),
                ("b", "model", "source_checked", _make_gz('{"v":2}'), 1),
                ("c", "model", "source_checked", _make_gz('{"v":3}'), 1),
                ("d", "model", "source_checked", _make_gz('{"v":4}'), 1),
                ("only-old", "model", "source_checked", _make_gz('{"v":5}'), 1),
            ],
        )
        _create_db(
            new,
            record_rows=[
                ("a", "model", "source_checked", _make_gz('{"v":10}'), 1),
                ("b", "model", "source_checked", _make_gz('{"v":20}'), 1),
                ("c", "model", "source_checked", _make_gz('{"v":30}'), 1),
                ("d", "model", "source_checked", _make_gz('{"v":40}'), 1),
                ("only-new", "model", "source_checked", _make_gz('{"v":6}'), 2),
            ],
        )
        schema_problems, reports = compare_serving.compare_files(old, new, max_diffs=3)
        self.assertEqual(schema_problems, [])
        rec = {r.name: r for r in reports}["records"]
        self.assertFalse(rec.ok)
        self.assertEqual(rec.equal, 0)
        self.assertEqual(rec.differing, 4)
        self.assertEqual(rec.missing_old, 1)
        self.assertEqual(rec.missing_new, 1)
        self.assertEqual(len(rec.examples), 3)
        code, out = self._run_main([str(old), str(new)])
        self.assertEqual(code, 1)
        self.assertIn("records: equal=0, differing=4, missing_old=1, missing_new=1", out)

    def test_distinguishes_bool_from_int_empty_object_from_list_key_order_and_float_format(self) -> None:
        cases = [
            ("bool_vs_int", '{"x":true}', '{"x":1}', "type"),
            ("obj_vs_list", '{"x":{}}', '{"x":[]}', "type"),
            ("key_order", '{"a":1,"b":2}', '{"b":2,"a":1}', "key order"),
            ("number_format", '{"tol":0.00001}', '{"tol":1e-05}', "number"),
        ]
        for label, old_json, new_json, expected_hint in cases:
            with self.subTest(label=label):
                old = self.dir / f"{label}_old.sqlite"
                new = self.dir / f"{label}_new.sqlite"
                _create_db(old, record_rows=[("r1", "model", "source_checked", _make_gz(old_json), None)])
                _create_db(new, record_rows=[("r1", "model", "source_checked", _make_gz(new_json), None)])
                _, reports = compare_serving.compare_files(old, new)
                rec = {r.name: r for r in reports}["records"]
                self.assertEqual(rec.differing, 1)
                self.assertIn(expected_hint, rec.examples[0])

    def test_detects_schema_and_index_differences(self) -> None:
        old = self.dir / "old.sqlite"
        new = self.dir / "new.sqlite"
        _create_db(old, extra_sql="CREATE TABLE extra_old (id TEXT PRIMARY KEY);")
        _create_db(new, extra_sql="CREATE INDEX extra_idx ON records (status);")
        schema_problems, _ = compare_serving.compare_files(old, new)
        self.assertTrue(any("extra_old" in p for p in schema_problems))
        self.assertTrue(any("indexes differ" in p for p in schema_problems))
        self.assertEqual(self._run_main([str(old), str(new)])[0], 1)

    def test_ignore_meta_key_only_ignores_matching_presence(self) -> None:
        old = self.dir / "old.sqlite"
        new = self.dir / "new.sqlite"
        _create_db(old, meta_rows=[("generator_sha256", "aaa"), ("release_id", "r1")])
        _create_db(new, meta_rows=[("generator_sha256", "bbb"), ("release_id", "r1")])
        self.assertEqual(self._run_main([str(old), str(new)])[0], 1)
        self.assertEqual(self._run_main([str(old), str(new), "--ignore-meta-key", "generator_sha256"])[0], 0)

        new_missing = self.dir / "new_missing.sqlite"
        _create_db(new_missing, meta_rows=[("release_id", "r1")])
        self.assertEqual(self._run_main([str(old), str(new_missing), "--ignore-meta-key", "generator_sha256"])[0], 1)

    def test_handles_corrupt_gzip_and_invalid_json_cleanly(self) -> None:
        old = self.dir / "old.sqlite"
        new = self.dir / "new.sqlite"
        _create_db(old, record_rows=[("r1", "model", "source_checked", _make_gz('{"ok":1}'), None)])
        _create_db(new, record_rows=[("r1", "model", "source_checked", b"not-gzip", None)])
        _, reports = compare_serving.compare_files(old, new)
        rec = {r.name: r for r in reports}["records"]
        self.assertEqual(rec.differing, 1)
        self.assertIn("invalid new gzip", rec.examples[0])

        _create_db(new, record_rows=[("r1", "model", "source_checked", _make_gz("{not json"), None)])
        _, reports = compare_serving.compare_files(old, new)
        rec = {r.name: r for r in reports}["records"]
        self.assertEqual(rec.differing, 1)
        self.assertIn("invalid JSON", rec.examples[0])


if __name__ == "__main__":
    unittest.main()

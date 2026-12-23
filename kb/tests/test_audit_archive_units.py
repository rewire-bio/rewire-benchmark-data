"""Edges of the fold audit and of the archived-file lookup it reads through (kb/audits/archive.py):
files that cannot be read, tables without identifiers, and files found beside the records."""

from __future__ import annotations

import hashlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_audits import add_source, create_schema  # noqa: E402

from kb.audits import AuditContext  # noqa: E402
from kb.audits import archive, folds_share_identifiers as folds  # noqa: E402


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def layer(
    path: Path | None, data: bytes = b"", member: str | None = None, origin: str = "https://example.org/train.csv"
) -> archive.ArchivedLayer:
    return archive.ArchivedLayer(
        "bm",
        "Benchmark",
        "src",
        sha(data),
        sha(data),
        member,
        origin,
        "text/csv",
        "public",
        "raw",
        path is not None,
        "archive-cache",
        path,
    )


def zipped(members: dict[str, str]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        for name, text in members.items():
            zf.writestr(name, text)
    return buffer.getvalue()


class ArchivedFiles(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def stored(self, name: str, data: bytes) -> Path:
        path = self.tmp / name
        path.write_bytes(data)
        return path

    def test_a_file_is_read_only_when_it_is_there_and_hashes_to_its_key(self):
        data = b"id,fold\nA,train\n"
        path = self.stored("plain.csv", data)
        self.assertEqual(archive.read_archived_bytes(layer(path, data)), data)
        self.assertIsNone(archive.read_archived_bytes(layer(None, data)))
        self.assertIsNone(archive.read_archived_bytes(layer(self.tmp / "absent.csv", data)))
        self.assertIsNone(archive.read_archived_bytes(layer(path, b"other bytes")))
        packed = zipped({"folds/train.csv": "id\nA\n"})
        zip_path = self.stored("splits.zip", packed)
        self.assertEqual(archive.read_archived_bytes(layer(zip_path, packed, "folds/train.csv")), b"id\nA\n")
        self.assertIsNone(archive.read_archived_bytes(layer(zip_path, packed, "folds/absent.csv")))

    def test_files_are_matched_to_a_kind_by_name_type_and_source(self):
        match = archive._matches_kind
        self.assertTrue(match("split_files", "https://x.org/data.csv", None, ["src-cv-folds"], "text/csv"))
        self.assertFalse(match("split_files", "https://x.org/train.pdf", None, [], "application/pdf"))
        self.assertTrue(match("candidate_files", "https://x.org/decoys.sdf", None, [], ""))
        self.assertTrue(match("candidate_files", "https://x.org/data.bin", None, ["src-candidates"], ""))
        self.assertFalse(match("candidate_files", "https://x.org/data.bin", None, ["src"], ""))
        self.assertTrue(match("benchmark_tables", "https://x.org/archive.zip", "tables/results.tsv", [], ""))
        self.assertTrue(match("benchmark_tables", "https://x.org/download?id=1", None, [], "text/csv"))
        self.assertFalse(match("benchmark_tables", "https://x.org/paper.pdf", None, [], "application/pdf"))
        with self.assertRaisesRegex(ValueError, "Unknown archived file kind: 'figures'"):
            match("figures", "", None, [], "")

    def test_a_zip_gives_its_tables_and_an_unreadable_file_gives_none(self):
        packed = zipped({"b/test.tsv": "id\nB\n", "a/train.csv": "id\nA\n", "readme.txt": "x", "empty/": ""})
        path = self.stored("unnamed.bin", packed)
        tables = folds._iter_tables_from_layer(layer(path, packed, origin="https://example.org/download?id=7"))
        self.assertEqual(tables, [("a/train.csv", b"id\nA\n"), ("b/test.tsv", b"id\nB\n")])
        self.assertEqual(folds._iter_tables_from_layer(layer(self.tmp / "absent.csv")), [])
        self.assertEqual(folds._parse_delimited(" \n,\n"), ([], []))
        self.assertEqual(folds._parse_delimited("id\tfold\nA\ttrain\n"), (["id", "fold"], [["A", "train"]]))

    def test_tables_without_identifiers_in_two_folds_cannot_be_checked(self):
        def check(*tables: tuple[str, str]):
            layers = [
                layer(self.stored(f"t{i}.csv", text.encode()), text.encode(), origin=origin)
                for i, (origin, text) in enumerate(tables)
            ]
            return folds._check_benchmark_layers("bm", "Benchmark", layers)

        self.assertEqual(check(("train.csv", "id,label\n"), ("test.csv", "name,label\nA,1\n")), ("unusable", []))
        self.assertEqual(
            check(("train.csv", "id,label\nA,1\n")), ("unusable", []), "one fold has nothing to share with"
        )
        status, found = check(
            ("train.csv", "label,id\n1,A\n0\n1, \n1,B\n"),
            ("test.csv", "label,id\n1,B\n"),
            ("valid.csv", "label,id\n1,C\n"),
        )
        self.assertEqual(status, "checked")
        self.assertEqual(found[0].values["sample_shared_identifiers"], ["B"])
        self.assertEqual(found[0].values["fold_pair_overlaps"], {"test+train": 1})
        self.assertEqual(check(("train.csv", "id\nA\n"), ("test.csv", "id\nB\n")), ("checked", []))

    def test_the_audit_says_why_no_benchmark_was_checked(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        create_schema(db)
        text = b"name,label\nA,1\n"
        unusable = archive.ArchiveResolution(
            "split_files", True, True, True, {"bm": [layer(self.stored("t.csv", text), text)]}
        )
        nothing = archive.ArchiveResolution("split_files", True, True, True, {})
        for resolution, reason, listed in (
            (unusable, "lacked a recognized identifier column", ["bm"]),
            (nothing, "no archived split files matched", []),
        ):
            with mock.patch.object(folds, "resolve_benchmark_files", return_value=resolution):
                result = folds.run(AuditContext(db=db, root=self.tmp))
            self.assertEqual(result.status, "not checked")
            self.assertIn(reason, result.reason)
            self.assertEqual(result.summary["benchmarks_without_usable_id_folds"], listed)

    def test_a_file_kept_beside_the_records_is_used_when_the_cache_lacks_it(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        create_schema(db)
        train, test = b"id\nA\n", b"id\nA\n\n"
        (self.tmp / "review").mkdir()
        (self.tmp / "review" / "train_split.csv").write_bytes(train)
        db.execute(
            "INSERT INTO record (id, kind, name, status) VALUES ('bm', 'benchmark', 'Benchmark', 'source_checked')"
        )
        add_source(
            db,
            "src-train",
            "Train",
            "https://example.org/train_split.csv",
            extra={"review_artifact": "review/train_split.csv"},
        )
        add_source(
            db, "src-test", "Test", "https://example.org/test_split.csv", extra={"review_artifact": "review/absent.csv"}
        )
        db.execute(
            "INSERT INTO record_source (record_id, position, source_id) VALUES ('bm', 0, 'src-train'), ('bm', 1, 'src-test')"
        )
        objects = self.tmp / "data" / "archive" / "objects"
        objects.mkdir(parents=True)
        (self.tmp / "data" / "omics" / "layers").mkdir(parents=True)
        (self.tmp / "data" / "omics" / "layers" / "registry.jsonl").write_text("\n")
        entries = [
            {"sha256": sha(train), "origin": "https://example.org/train_split.csv", "media_type": "text/csv", "source_ids": ["src-train", "src-train"]},
            {"sha256": sha(test), "origin": "https://example.org/test_split.csv", "media_type": "text/csv", "source_ids": ["src-test"]},
            {"sha256": sha(b"not kept"), "origin": "https://example.org/valid_split.csv", "media_type": "text/csv", "source_ids": ["src-train"], "archive_tier": "t5-no-store"},
            {"sha256": sha(b"no benchmark"), "origin": "https://example.org/fold.csv", "media_type": "text/csv", "source_ids": ["src-elsewhere"]},
            {"sha256": sha(b"both"), "origin": "https://example.org/cv_folds.csv", "media_type": "text/csv", "source_ids": ["src-train", "src-test"]},
            {"sha256": sha(b"paper"), "origin": "https://example.org/paper.pdf", "media_type": "application/pdf", "source_ids": ["src-train"]},
        ]  # fmt: skip
        (objects / "objects.jsonl").write_text("\n".join(json.dumps(e) for e in entries) + "\n\n")
        resolution = archive.resolve_benchmark_files(db, self.tmp, "split_files")
        found = {
            item.origin.rsplit("/", 1)[1]: (item.source_id, item.local_source) for item in resolution.by_benchmark["bm"]
        }
        expected = {
            "train_split.csv": ("src-train", "review-artifact"),
            "test_split.csv": ("src-test", None),
            "cv_folds.csv": ("src-test", None),
        }
        self.assertEqual(found, expected, "a file two sources of one benchmark cite is listed once")
        self.assertEqual(len(resolution.by_benchmark["bm"]), 3)
        self.assertEqual(list(resolution.by_benchmark), ["bm"])
        self.assertFalse(resolution.cache_present)


if __name__ == "__main__":
    unittest.main()

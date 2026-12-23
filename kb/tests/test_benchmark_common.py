"""The shared readers in kb/benchmark/common.py: archived bytes from the cache or the release
mirror, the archive index, and the snapshot of the record store."""

import gzip
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "benchmark"))

import common

RAW = b"a table of results\n"
KEY = hashlib.sha256(RAW).hexdigest()


class Response:
    def __init__(self, body: bytes):
        self.body = body

    def read(self) -> bytes:
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class ArchiveBytes(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ARCHIVE_CACHE", None)

    def put(self, key: str, raw: bytes) -> Path:
        path = common.cached_object_path(key, self.root)
        path.parent.mkdir(parents=True)
        path.write_bytes(gzip.compress(raw))
        return path

    def test_the_cache_is_under_the_repository_unless_the_environment_names_one(self):
        self.assertEqual(common.cache_root(self.root), self.root / "data/archive/cache")
        os.environ["ARCHIVE_CACHE"] = "/somewhere/else"
        self.assertEqual(common.cache_root(self.root), Path("/somewhere/else"))

    def test_an_object_is_filed_under_the_first_two_characters_of_its_key(self):
        self.assertEqual(
            common.cached_object_path(KEY, self.root),
            self.root / "data/archive/cache" / KEY[:2] / f"{KEY}.gz",
        )

    def test_a_key_that_is_not_a_sha256_is_refused(self):
        with self.assertRaises(ValueError):
            common.cached_object_path("../../etc/passwd", self.root)

    def test_bytes_are_read_from_the_cache_and_checked_against_the_key(self):
        self.assertIsNone(common.read_archive_bytes(KEY, self.root))
        self.put(KEY, RAW)
        self.assertEqual(common.read_archive_bytes(KEY, self.root), RAW)

    def test_cached_bytes_that_do_not_match_the_key_raise(self):
        self.put(KEY, b"something else")
        with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
            common.read_archive_bytes(KEY, self.root)

    def test_a_cached_object_is_not_downloaded_again(self):
        self.put(KEY, RAW)
        with mock.patch.object(common.urllib.request, "urlopen") as urlopen:
            self.assertTrue(common.fetch_public_release_object(KEY, self.root))
        urlopen.assert_not_called()

    def test_a_downloaded_object_is_verified_and_cached(self):
        with mock.patch.object(common.urllib.request, "urlopen", return_value=Response(gzip.compress(RAW))) as urlopen:
            self.assertTrue(common.fetch_public_release_object(KEY, self.root))
        request = urlopen.call_args.args[0]
        self.assertTrue(request.full_url.endswith(f"/archive/objects-{KEY[0]}/{KEY}.gz"))
        self.assertEqual(common.read_archive_bytes(KEY, self.root), RAW)
        self.assertEqual([p.name for p in common.cached_object_path(KEY, self.root).parent.iterdir()], [f"{KEY}.gz"])

    def test_a_failed_download_caches_nothing(self):
        bad = {
            "the request fails": mock.Mock(side_effect=OSError("no network")),
            "the body is not gzip": mock.Mock(return_value=Response(b"<html>not found</html>")),
            "the bytes do not match the key": mock.Mock(return_value=Response(gzip.compress(b"other"))),
        }
        for name, urlopen in bad.items():
            with self.subTest(name), mock.patch.object(common.urllib.request, "urlopen", urlopen):
                self.assertFalse(common.fetch_public_release_object(KEY, self.root))
                self.assertIsNone(common.read_archive_bytes(KEY, self.root))


def write_jsonl(path: Path, rows: list) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(json.dumps(r) for r in rows) + "\n\n", encoding="utf-8")


class Store(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def test_the_archive_index_is_keyed_by_sha256_and_by_source(self):
        write_jsonl(
            self.root / "data/archive/objects/a.jsonl",
            [
                {"sha256": "a1", "source_ids": ["s1", "s2"]},
                {"sha256": "a2"},
                {"note": "no sha256, so not indexed", "source_ids": ["s3"]},
            ],
        )
        write_jsonl(self.root / "data/archive/objects/b.jsonl", [{"sha256": "b1", "source_ids": ["s1"]}])
        by_sha, by_source = common.load_archive_index(self.root)
        self.assertEqual(sorted(by_sha), ["a1", "a2", "b1"])
        self.assertEqual([o["sha256"] for o in by_source["s1"]], ["a1", "b1"])
        self.assertEqual([o["sha256"] for o in by_source["s2"]], ["a1"])
        self.assertNotIn("s3", by_source)

    def snapshot(self) -> "common.StoreSnapshot":
        write_jsonl(
            self.root / "data/entities/sources.jsonl",
            [
                {"id": "paper", "kind": "source", "attributes": {"doi": " 10.1/ABC "}},
                {"id": "supplement", "kind": "source", "attributes": {"doi": "10.1/abc"}},
                {"id": "other", "kind": "source", "attributes": {"doi": "10.1/xyz"}},
                {"id": "no-doi", "kind": "source"},
            ],
        )
        write_jsonl(
            self.root / "data/entities/rest.jsonl",
            [
                {"id": "m", "kind": "model"},
                {"id": "b", "kind": "baseline"},
                {"id": "d", "kind": "dataset"},
                {"id": "ds", "kind": "dataset_subset"},
                {"id": "e", "kind": "evaluation"},
                {"id": "c", "kind": "claim"},
                {"id": "u", "kind": "use_case"},
            ],
        )
        write_jsonl(
            self.root / "data/evidence/batch/results.jsonl",
            [
                {"id": "r1", "kind": "result", "source_ids": ["paper", "supplement"]},
                {"id": "r2", "kind": "result"},
            ],
        )
        return common.StoreSnapshot.load(self.root)

    def test_the_snapshot_files_each_record_by_kind(self):
        snap = self.snapshot()
        self.assertEqual(len(snap.records_by_id), 13)
        self.assertEqual(sorted(snap.sources_by_id), ["no-doi", "other", "paper", "supplement"])
        self.assertEqual(sorted(snap.systems_by_id), ["b", "m"])
        self.assertEqual(sorted(snap.datasets_by_id), ["d", "ds"])
        self.assertEqual(sorted(snap.evals_by_id), ["e"])
        self.assertEqual(sorted(snap.claims_by_id), ["c"])
        self.assertEqual(sorted(snap.results_by_id), ["r1", "r2"])
        self.assertEqual([r["id"] for r in snap.results_by_source["paper"]], ["r1"])
        self.assertEqual(snap.source_ids_by_doi["10.1/abc"], {"paper", "supplement"})

    def test_sources_with_the_same_doi_are_companions_of_one_study(self):
        snap = self.snapshot()
        self.assertEqual(snap.study_companion_sources({"paper"}), {"paper", "supplement"})
        self.assertEqual(snap.study_companion_sources({"no-doi", "unknown"}), {"no-doi", "unknown"})


if __name__ == "__main__":
    unittest.main()

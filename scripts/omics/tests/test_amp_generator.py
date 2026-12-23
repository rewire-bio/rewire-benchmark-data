"""Bounded regressions for reviewed AMP source bindings and exact CSV values."""
import csv
import gzip
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[3]
GENERATOR_PATH = ROOT / "scripts/omics/build-amp-coverage.py"
NATIVE_ROOT = ROOT / "data/omics/use-case-coverage-amp-20261007"


def batch_records(added_in):
    """Records a batch added, read from the canonical store through provenance."""
    ids = {row["id"] for path in (ROOT / "data/provenance/records").glob("*.jsonl")
           for row in map(json.loads, path.read_text().splitlines()) if row["added_in"] == added_in}
    # Entity kinds are one file each; evidence kinds and provenance are sharded by ID hash.
    paths = [*(ROOT / "data/entities").glob("*.jsonl"), *(ROOT / "data/evidence").glob("*/*.jsonl")]
    return sorted((record for path in paths for record in map(json.loads, path.read_text().splitlines())
                   if record["id"] in ids), key=lambda record: record["id"])


def digest(content):
    return hashlib.sha256(content).hexdigest()


def load_generator():
    spec = importlib.util.spec_from_file_location("amp_generator_under_test", GENERATOR_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class AmpGeneratorRegressionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.generator = load_generator()

    def test_expected_public_hash_is_required_and_original_hash_is_distinct(self):
        raw = b'{"printed_value":"73%","locator":"Table 1"}\n'
        archived = gzip.compress(raw, mtime=0)
        original_hash = digest(b"original retrieved full source")
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "receipt.json.gz").write_bytes(archived)
            with patch.object(self.generator, "ROOT", root), patch.object(self.generator, "ARTIFACT_BINDINGS", {}):
                result = self.generator.bind_artifact("receipt.json.gz", digest(raw), original_hash)
                self.assertEqual(result, (digest(raw), digest(archived), False, original_hash))
                binding = self.generator.ARTIFACT_BINDINGS["receipt.json.gz"]
                self.assertEqual(binding["artifact_sha256"], digest(raw))
                self.assertEqual(binding["archive_sha256"], digest(archived))
                self.assertFalse(binding["matches_original_artifact_sha256"])
                self.generator.ARTIFACT_BINDINGS.clear()
                with self.assertRaisesRegex(ValueError, "expected reviewed value"):
                    self.generator.bind_artifact("receipt.json.gz", digest(b"unreviewed receipt"), original_hash)
                self.assertEqual(self.generator.ARTIFACT_BINDINGS, {})

    def test_a_plain_receipt_takes_its_original_hash_from_the_registry_and_a_missing_one_is_refused(self):
        raw = b'{"printed_value":"73%"}\n'
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            (root / "receipt.facts.json").write_bytes(raw)
            registry = {"receipt.facts.json": {"original_artifact_sha256": digest(b"the full source")}}
            with patch.object(self.generator, "ROOT", root), patch.object(self.generator, "ARTIFACT_BINDINGS", {}), \
                    patch.object(self.generator, "ARCHIVE_TRANSFORM_REGISTRY", registry):
                bound = self.generator.bind_artifact("receipt.facts.json", digest(raw))
                self.assertEqual(bound, (digest(raw), digest(raw), False, digest(b"the full source")))
                with self.assertRaisesRegex(FileNotFoundError, "does not exist: absent.json.gz"):
                    self.generator.bind_artifact("absent.json.gz", digest(raw))

    def test_changed_or_missing_archive_registry_is_rejected(self):
        verified = self.generator._ARCHIVE_TRANSFORM_PATH.read_bytes()
        with tempfile.TemporaryDirectory() as directory:
            registry = Path(directory) / "archive-transformation.json"
            with patch.object(self.generator, "_ARCHIVE_TRANSFORM_PATH", registry):
                with self.assertRaises(FileNotFoundError):
                    self.generator._load_archive_transform_registry()
                registry.write_bytes(verified)
                self.assertEqual(self.generator._load_archive_transform_registry(), self.generator.ARCHIVE_TRANSFORM_REGISTRY)
                registry.write_bytes(verified + b"\n")
                with self.assertRaisesRegex(ValueError, "changed since last reviewed"):
                    self.generator._load_archive_transform_registry()

    def test_claims_csv_preserves_every_canonical_printed_value(self):
        records = batch_records("data/omics/use-case-coverage-amp-20261007/clinical/records.jsonl")
        results = {record["id"]: record for record in records if record["kind"] == "result"}
        with (NATIVE_ROOT / "clinical/claims.csv").open(newline="") as stream:
            reader = csv.DictReader(stream)
            self.assertEqual(reader.fieldnames, ["record_id", "source_id", "locator", "printed_value", "review_scope"])
            rows = list(reader)
        self.assertEqual(len(rows), len(results))
        self.assertEqual({row["record_id"] for row in rows}, set(results))
        for row in rows:
            self.assertNotIn(None, row, row)
            self.assertTrue(all(value is not None for value in row.values()), row)
            record = results[row["record_id"]]
            self.assertEqual(row["printed_value"], record["attributes"]["printed_value"])
            self.assertEqual(row["locator"], record["attributes"]["source_locator"])
            self.assertEqual(row["source_id"], record["source_ids"][0])
            self.assertEqual(row["review_scope"], "automated_source_review")
        self.assertTrue({"23,848", "24,132"}.issubset({row["printed_value"] for row in rows}))

    def test_public_artifact_inventory_and_both_hash_layers_are_bound(self):
        records = batch_records("data/omics/use-case-coverage-amp-20261007/clinical/records.jsonl")
        sources = [record for record in records if record["kind"] == "source"]
        expected_paths = {record["attributes"]["review_artifact"] for record in sources}
        expected_paths.update(f"data/omics/amp-coverage-20261007/feng/{name}" for name in
                              ("fulltext.xml.gz", "selected-rows.json", "review-notes.md"))
        review = json.loads((NATIVE_ROOT / "review-clinical.json").read_text())["checked"]
        raw_hashes = review["bound_artifacts_raw_sha256"]
        archive_hashes = review["bound_artifacts_archive_sha256"]
        self.assertEqual(set(raw_hashes), expected_paths)
        self.assertEqual(set(archive_hashes), expected_paths)
        with (ROOT / "data/omics/archived-copies.jsonl").open() as stream:
            moved = {row["path"]: row for row in map(json.loads, stream)}
        for relative in sorted(expected_paths):
            if relative in moved:  # the bytes are in the private archive; the manifest keeps both digests
                self.assertFalse((ROOT / relative).exists(), relative)
                self.assertEqual(moved[relative]["stored_sha256"], archive_hashes[relative], relative)
                self.assertEqual(moved[relative]["sha256"], raw_hashes[relative], relative)
                continue
            archived = (ROOT / relative).read_bytes()
            raw = gzip.decompress(archived) if relative.endswith(".gz") else archived
            self.assertEqual(digest(archived), archive_hashes[relative], relative)
            self.assertEqual(digest(raw), raw_hashes[relative], relative)
        for source in sources:
            attributes = source["attributes"]
            relative = attributes["review_artifact"]
            self.assertEqual(attributes["artifact_sha256"], raw_hashes[relative])
            self.assertEqual(attributes["archive_sha256"], archive_hashes[relative])
            self.assertEqual(attributes["review_artifact_matches_original_artifact_sha256"],
                             attributes["artifact_sha256"] == attributes["original_artifact_sha256"], source["id"])


class AmpGeneratorWholeRunTests(unittest.TestCase):
    """The generator still writes the committed lane files.

    Its input copies of the papers moved to the archive bucket, so the byte check on them
    is replaced by the hashes the store's source records carry. Everything after that check
    runs as written, into a temporary folder.
    """

    BATCH = "data/omics/use-case-coverage-amp-20261007/clinical/records.jsonl"

    @classmethod
    def setUpClass(cls):
        cls.generator = generator = load_generator()
        cls.store = {record["id"]: record for record in batch_records(cls.BATCH)}
        archive_hashes = {record["attributes"]["review_artifact"]: record["attributes"]["archive_sha256"]
                          for record in cls.store.values() if record["kind"] == "source"}

        def recorded(relpath, expected, known_original_sha256=None):
            transform = generator.ARCHIVE_TRANSFORM_REGISTRY.get(relpath)
            original = known_original_sha256 or (transform["original_artifact_sha256"] if transform else expected)
            archive = archive_hashes.get(relpath, "0" * 64)
            generator.ARTIFACT_BINDINGS[relpath] = {
                "artifact_sha256": expected, "archive_sha256": archive,
                "matches_original_artifact_sha256": expected == original}
            return expected, archive, expected == original, original

        cls.folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.folder.cleanup)
        cls.out = Path(cls.folder.name)
        with patch.object(generator, "bind_artifact", recorded), patch.object(generator, "OUT", cls.out), \
                patch.object(generator, "ARTIFACT_BINDINGS", {}):
            cls.records, drafts = generator.build_all()
            cls.mappings = generator.write_lane(cls.records, drafts)

    def test_every_generated_record_is_in_the_store(self):
        self.assertEqual(len(self.records), 431)
        self.assertEqual({record["id"] for record in self.records}, set(self.store))
        for record in self.records:
            self.assertEqual(record["kind"], self.store[record["id"]]["kind"], record["id"])

    def test_lane_files_are_the_committed_ones(self):
        # The two review files that list the records file differ: the records now live in the store.
        moved = {"clinical/records.jsonl", "review.json", "review-clinical.json"}
        written = {str(path.relative_to(self.out)) for path in self.out.rglob("*") if path.is_file()}
        self.assertEqual(len(written - moved), 20)
        for name in sorted(written - moved):
            self.assertEqual((self.out / name).read_bytes(), (NATIVE_ROOT / name).read_bytes(), name)
        self.assertLessEqual(moved, written)

    def test_mapping_drafts_are_the_committed_ones(self):
        self.assertEqual(json.dumps(self.mappings, indent=2, sort_keys=True) + "\n",
                         (NATIVE_ROOT / "mappings-draft.json").read_text())

    def test_duplicate_record_ids_are_refused(self):
        def twice(records):
            records += [{"id": "same"}, {"id": "same"}]
            return []

        nothing = lambda records: []  # noqa: E731
        with patch.multiple(self.generator, build_oncology_rna=twice, build_pathogens_fragmentomics=nothing,
                            build_methylation_cnv=nothing, build_feng_expansion=nothing):
            with self.assertRaisesRegex(ValueError, "Duplicate canonical record IDs"):
                self.generator.build_all()


if __name__ == "__main__":
    unittest.main()

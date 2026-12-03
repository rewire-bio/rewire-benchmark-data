"""Unit tests for kb/tools/check_promoted_leak.py, including a leak-proof scratch test."""
from __future__ import annotations

import gzip
import json
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KB_DIR = Path(__file__).resolve().parents[1]
TOOLS_DIR = KB_DIR / "tools"
ROOT = KB_DIR.parent
sys.path.insert(0, str(KB_DIR))
sys.path.insert(0, str(TOOLS_DIR))

import check_promoted_leak  # noqa: E402
import discrepancies  # noqa: E402
import migrate  # noqa: E402
import queries  # noqa: E402
import serving  # noqa: E402


def _promoted_chain(result_status: str = "needs_review") -> tuple[list[dict], list[dict]]:
    source = {
        "id": "src-promo-1",
        "kind": "source",
        "name": "Fixture paper",
        "description": "Primary paper.",
        "status": "source_checked",
        "facets": {"areas": ["genomics"]},
        "source_ids": [],
        "links": [],
        "attributes": {
            "url": "https://example.org/paper",
            "version": "v1",
            "retrieved_at": "2026-12-01T00:00:00Z",
            "doi": "10.9999/fixture.1",
            "artifact_sha256": "a" * 64,
        },
    }
    promoted = [
        {
            "id": "promo-cfg-1",
            "kind": "configuration",
            "name": "PromoModel",
            "description": "Configuration evaluated in Fixture paper.",
            "status": "needs_review",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-promo-1"],
            "links": [],
            "attributes": {"configuration_type": "reported_configuration", "promoted_by": "kb/promote.py"},
        },
        {
            "id": "promo-prot-1",
            "kind": "protocol",
            "name": "Promo protocol",
            "description": "Protocol evaluated in Fixture paper.",
            "status": "needs_review",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-promo-1"],
            "links": [],
            "attributes": {"promoted_by": "kb/promote.py"},
        },
        {
            "id": "promo-sub-1",
            "kind": "dataset_subset",
            "name": "Promo subset",
            "description": "Subset evaluated in Fixture paper.",
            "status": "needs_review",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-promo-1"],
            "links": [{"relation": "used_in", "target_id": "promo-prot-1"}],
            "attributes": {"promoted_by": "kb/promote.py"},
        },
        {
            "id": "promo-eval-1",
            "kind": "evaluation",
            "name": "Promo evaluation",
            "description": "Evaluation of PromoModel.",
            "status": "needs_review",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-promo-1"],
            "links": [
                {"relation": "system", "target_id": "promo-cfg-1"},
                {"relation": "assessment", "target_id": "promo-prot-1"},
                {"relation": "data", "target_id": "promo-sub-1"},
            ],
            "attributes": {"origin": "author_reported", "comparison": {}, "promoted_by": "kb/promote.py"},
        },
        {
            "id": "promo-res-1",
            "kind": "result",
            "name": "Promo result",
            "description": "Promoted numeric cell 0.91 for auroc.",
            "status": result_status,
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-promo-1"],
            "links": [{"relation": "evaluation", "target_id": "promo-eval-1"}],
            "attributes": {
                "metric": "auroc",
                "metric_direction": "higher",
                "unit": "unitless",
                "printed_value": "0.91",
                "numeric_value": "0.91",
                "promoted_by": "kb/promote.py",
                "source_locator": "Table 1, row PromoModel, col AUROC",
            },
        },
    ]
    return [source], promoted


def _build_scratch_outputs(tmp: Path, records: list[dict], batch_records: list[dict]) -> tuple[Path, Path, Path]:
    release_id = "2026-12-02-000000000000"
    scratch = tmp / "scratch"
    rel_dir = scratch / "public/omics/releases" / release_id
    rel_dir.mkdir(parents=True, exist_ok=True)
    (scratch / "public/omics/boards").mkdir(parents=True, exist_ok=True)
    (scratch / "public/kg").mkdir(parents=True, exist_ok=True)

    kb_db_path = tmp / "kb.sqlite"
    if kb_db_path.exists():
        kb_db_path.unlink()
    db = sqlite3.connect(kb_db_path)
    try:
        with mock.patch.object(migrate, "read_records", return_value=records):
            migrate.load(db)
        migrate.derive(db)
        db.commit()
        rows = db.execute("SELECT id, kind, name, status FROM record").fetchall()
        sources = db.execute("SELECT record_id, source_id FROM record_source ORDER BY record_id, position").fetchall()
        links = db.execute("SELECT from_id, relation, to_id FROM link ORDER BY from_id, position").fetchall()
        pub_ids = queries.public_ids(rows, sources, links)
    finally:
        db.close()

    public_records = [r for r in records if r["id"] in pub_ids]
    manifest = {
        "schema_version": "1.1",
        "release_id": release_id,
        "released_at": "2026-12-02T00:00:00Z",
        "coverage": {"entity_schema_version": "1.1"},
        "catalogue_sha256": "0" * 64,
    }
    (scratch / "public/omics/manifest.json").write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    (rel_dir / "manifest.json").write_text(json.dumps(manifest) + "\n", encoding="utf-8")
    (rel_dir / "catalogue.json").write_text(
        json.dumps({**manifest, "records": public_records}) + "\n",
        encoding="utf-8",
    )
    (rel_dir / "records.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in public_records),
        encoding="utf-8",
    )
    (rel_dir / "use-cases.json").write_text(
        json.dumps({"schema_version": "1.0", "release_id": release_id, "input_sha256": "0" * 64, "use_cases": [], "mappings": []}),
        encoding="utf-8",
    )
    (scratch / "public/omics/boards" / f"{release_id}.json").write_text(
        json.dumps({"schema_version": 1, "release_id": release_id, "released_at": "2026-12-02T00:00:00Z", "method": "bt", "groups": [], "boards": []}),
        encoding="utf-8",
    )
    disc_path = scratch / "public/kg/discrepancies.json"
    db = sqlite3.connect(f"file:{kb_db_path}?mode=ro", uri=True)
    try:
        graph = discrepancies.Graph(db)
    finally:
        db.close()
    derived = discrepancies.derive(
        graph,
        discrepancies.default_directions(ROOT / "data/vocab/metric.ttl"),
        discrepancies.load_rules(ROOT),
    )
    disc_path.write_text(
        json.dumps({"schema_version": 1, "release_id": release_id, "rules": {}, "excluded": {}, "discrepancies": derived.report}),
        encoding="utf-8",
    )

    serving_db = tmp / "serving.sqlite"
    if serving_db.exists():
        serving_db.unlink()
    serving.build_serving_sqlite(
        db_path=kb_db_path,
        release_dir=rel_dir,
        discrepancies_path=disc_path,
        out_path=serving_db,
    )

    batch_file = tmp / "batch.jsonl"
    batch_file.write_text("".join(json.dumps(r) + "\n" for r in batch_records), encoding="utf-8")
    return scratch, batch_file, serving_db


class CheckPromotedLeakTests(unittest.TestCase):
    def test_assert_batch_gated_requires_all_five_kinds_and_needs_review(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            _, promoted = _promoted_chain("needs_review")
            good = t / "good.jsonl"
            good.write_text("".join(json.dumps(r) + "\n" for r in promoted), encoding="utf-8")
            self.assertEqual(
                check_promoted_leak.assert_batch_gated(good),
                {"promo-cfg-1", "promo-prot-1", "promo-sub-1", "promo-eval-1", "promo-res-1"},
            )

            empty = t / "empty.jsonl"
            empty.write_text("", encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "must not be empty"):
                check_promoted_leak.assert_batch_gated(empty)

            missing_sub = t / "missing_sub.jsonl"
            missing_sub.write_text(
                "".join(json.dumps(r) + "\n" for r in promoted if r["kind"] != "dataset_subset"),
                encoding="utf-8",
            )
            with self.assertRaisesRegex(AssertionError, "dataset_subset"):
                check_promoted_leak.assert_batch_gated(missing_sub)

            checked = t / "checked.jsonl"
            _, promoted_checked = _promoted_chain("source_checked")
            checked.write_text("".join(json.dumps(r) + "\n" for r in promoted_checked), encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "non-needs_review"):
                check_promoted_leak.assert_batch_gated(checked)

    def test_missing_expected_files_fail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            sources, promoted = _promoted_chain("needs_review")
            scratch, batch_file, serving_db = _build_scratch_outputs(t, sources + promoted, promoted)
            rel_id = "2026-12-02-000000000000"
            rel_dir = scratch / "public/omics/releases" / rel_id
            for victim in (
                rel_dir / "use-cases.json",
                rel_dir / "catalogue.json",
                rel_dir / "records.jsonl",
                rel_dir / "manifest.json",
                scratch / "public/omics/boards" / f"{rel_id}.json",
                scratch / "public/kg/discrepancies.json",
            ):
                orig = victim.read_bytes()
                victim.unlink()
                with self.assertRaisesRegex(AssertionError, "expected release artifact missing"):
                    check_promoted_leak.check_leaks(scratch, [batch_file], serving_db)
                victim.write_bytes(orig)

    def test_check_leaks_detects_leaks_in_all_artifacts_and_serving_columns(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            sources, promoted = _promoted_chain("needs_review")
            scratch, batch_file, serving_db = _build_scratch_outputs(t, sources + promoted, promoted)
            rel_id, count = check_promoted_leak.check_leaks(scratch, [batch_file], serving_db)
            self.assertEqual(rel_id, "2026-12-02-000000000000")
            self.assertEqual(count, 5)

            rel_dir = scratch / "public/omics/releases" / rel_id

            # Leak in catalogue.json only (records.jsonl stays clean).
            cat_path = rel_dir / "catalogue.json"
            orig_cat = cat_path.read_text("utf-8")
            cat_data = json.loads(orig_cat)
            cat_data["records"].append(promoted[3])
            cat_path.write_text(json.dumps(cat_data), encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "catalogue.json"):
                check_promoted_leak.check_leaks(scratch, [batch_file], serving_db)
            cat_path.write_text(orig_cat, encoding="utf-8")

            disc_path = scratch / "public/kg/discrepancies.json"
            orig_disc = disc_path.read_text("utf-8")
            disc_path.write_text(json.dumps({"discrepancies": [{"id": "d1", "outlier_results": ["promo-res-1"]}]}), encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "discrepancies.json"):
                check_promoted_leak.check_leaks(scratch, [batch_file], serving_db)
            disc_path.write_text(orig_disc, encoding="utf-8")

            board_path = scratch / "public/omics/boards" / f"{rel_id}.json"
            orig_board = board_path.read_text("utf-8")
            board_path.write_text(json.dumps({"boards": [{"rows": [{"record_ids": ["promo-cfg-1"]}]}]}), encoding="utf-8")
            with self.assertRaisesRegex(AssertionError, "boards file"):
                check_promoted_leak.check_leaks(scratch, [batch_file], serving_db)
            board_path.write_text(orig_board, encoding="utf-8")

            # Leaks inside gzipped columns and unindexed text columns in serving SQLite.
            gz_payload = gzip.compress(b'{"results":["promo-res-1"]}')
            clean_gz = gzip.compress(b'{"results":[]}')
            cases = [
                ("records.gz", "UPDATE records SET gz = ? WHERE id = 'src-promo-1'", (gz_payload,)),
                ("details.gz", "UPDATE details SET gz = ? WHERE id = 'src-promo-1'", (gz_payload,)),
                ("evidence.gz", "UPDATE evidence SET gz = ? WHERE record_id = 'src-promo-1'", (gz_payload,)),
                ("audit_checks.record_id", "INSERT INTO audit_checks VALUES ('promo-res-1', ?)", (clean_gz,)),
                ("audit_checks.gz", "INSERT INTO audit_checks VALUES ('src-promo-1', ?)", (gz_payload,)),
                ("discrepancy_results.result_id", "INSERT INTO discrepancy_results VALUES ('promo-res-1', 'd1', 'outlier')", ()),
            ]
            for expected_msg, sql, params in cases:
                copy_db = t / "serving-copy.sqlite"
                shutil.copy2(serving_db, copy_db)
                conn = sqlite3.connect(copy_db)
                conn.execute(sql, params)
                conn.commit()
                conn.close()
                with self.assertRaisesRegex(AssertionError, expected_msg.replace(".", r"\.")):
                    check_promoted_leak.check_leaks(scratch, [batch_file], copy_db)

    def test_flipping_one_promoted_result_to_source_checked_exposes_chain_and_fails_leak_check(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            sources, promoted_nr = _promoted_chain("needs_review")
            clean_dir = t / "clean"
            clean_dir.mkdir()
            scratch_clean, batch_clean, serving_clean = _build_scratch_outputs(clean_dir, sources + promoted_nr, promoted_nr)
            check_promoted_leak.check_leaks(scratch_clean, [batch_clean], serving_clean)

            # In a scratch copy, flip the promoted result to source_checked while keeping the
            # promoted batch list as the unreviewed IDs under check: the whole chain enters the
            # public set and check_leaks reports it.
            leak_dir = t / "leak"
            leak_dir.mkdir()
            _, promoted_sc = _promoted_chain("source_checked")
            scratch_leak, _, serving_leak = _build_scratch_outputs(leak_dir, sources + promoted_sc, promoted_nr)

            leaked_records = {
                json.loads(line)["id"]
                for line in (scratch_leak / "public/omics/releases/2026-12-02-000000000000/records.jsonl").read_text("utf-8").splitlines()
                if line.strip()
            }
            self.assertEqual(
                leaked_records,
                {"src-promo-1", "promo-cfg-1", "promo-prot-1", "promo-sub-1", "promo-eval-1", "promo-res-1"},
            )
            with self.assertRaisesRegex(AssertionError, "promo-cfg-1.*promo-eval-1.*promo-prot-1.*promo-res-1.*promo-sub-1"):
                check_promoted_leak.check_leaks(scratch_leak, [batch_clean], serving_leak)


if __name__ == "__main__":
    unittest.main()

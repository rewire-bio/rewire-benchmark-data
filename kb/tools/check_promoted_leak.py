"""Check that promoted needs_review batches do not leak into release artifacts.

Usage:
  python3 kb/tools/check_promoted_leak.py --scratch <dir> --batch <batch.jsonl> [--batch <batch.jsonl> ...]
                                          --serving-db <catalogue.sqlite> [--discrepancies <discrepancies.json>]
"""
from __future__ import annotations

import argparse
import gzip
import json
import sqlite3
import sys
from pathlib import Path

GATED_KINDS = ("evaluation", "configuration", "protocol", "dataset_subset", "result")

SERVING_ID_QUERIES = (
    "SELECT id FROM records",
    "SELECT id FROM details",
    "SELECT result_id FROM result_rows",
    "SELECT record_id FROM result_index",
    "SELECT result_id FROM result_index",
    "SELECT record_id FROM evidence",
    "SELECT source_id FROM source_records",
    "SELECT id FROM discrepancies",
    "SELECT result_id FROM discrepancy_results",
    "SELECT system_id FROM discrepancy_systems",
)

SERVING_BLOB_QUERIES = (
    "SELECT value FROM blobs",
    "SELECT gz FROM source_records",
    "SELECT gz FROM use_case_entries",
    "SELECT gz FROM discrepancies",
)


def assert_batch_gated(
    batch_path: Path,
    required_kinds: tuple[str, ...] = GATED_KINDS,
) -> set[str]:
    """Validate that a promoted batch is non-empty, all needs_review, and covers every required gated kind."""
    records = [json.loads(line) for line in batch_path.read_text("utf-8").splitlines() if line.strip()]
    if not records:
        raise AssertionError(f"promoted batch {batch_path} must not be empty")
    not_needs_review = [
        f"{rec.get('id')} ({rec.get('kind')}:{rec.get('status')})"
        for rec in records
        if rec.get("status") != "needs_review"
    ]
    if not_needs_review:
        raise AssertionError(
            f"promoted batch {batch_path} contains non-needs_review records: {', '.join(not_needs_review[:10])}"
        )
    kinds_present = {rec.get("kind") for rec in records}
    missing_kinds = [kind for kind in required_kinds if kind not in kinds_present]
    if missing_kinds:
        raise AssertionError(
            f"promoted batch {batch_path} is missing gated needs_review kind(s): {', '.join(missing_kinds)}"
        )
    return {rec["id"] for rec in records}


def check_leaks(
    scratch: Path,
    batch_paths: list[Path],
    serving_db: Path,
    discrepancies_path: Path | None = None,
    required_kinds: tuple[str, ...] = GATED_KINDS,
) -> tuple[str, int]:
    """Assert that zero IDs from any promoted batch appear in release outputs, boards, discrepancies, or serving SQLite."""
    if not batch_paths:
        raise ValueError("at least one --batch path is required")
    batch_ids: set[str] = set()
    for batch_path in batch_paths:
        batch_ids.update(assert_batch_gated(batch_path, required_kinds=required_kinds))

    manifest = json.loads((scratch / "public/omics/manifest.json").read_text("utf-8"))
    release = manifest["release_id"]
    rel_dir = scratch / "public/omics/releases" / release

    record_ids = {
        json.loads(line)["id"]
        for line in (rel_dir / "records.jsonl").read_text("utf-8").splitlines()
        if line.strip()
    }
    if not record_ids:
        raise AssertionError("records.jsonl must not be empty")
    leaked_records = sorted(batch_ids & record_ids)
    if leaked_records:
        raise AssertionError(f"promoted batch leaked into records.jsonl: {leaked_records}")

    uc_file = rel_dir / "use-cases.json"
    if uc_file.is_file():
        uc_text = uc_file.read_text("utf-8")
        leaked_uc = sorted(bid for bid in batch_ids if bid in uc_text)
        if leaked_uc:
            raise AssertionError(f"promoted record(s) leaked into use-cases.json: {leaked_uc}")

    boards_text = (scratch / "public/omics/boards" / f"{release}.json").read_text("utf-8")
    leaked_boards = sorted(bid for bid in batch_ids if bid in boards_text)
    if leaked_boards:
        raise AssertionError(f"promoted record(s) leaked into boards file: {leaked_boards}")

    disc_file = discrepancies_path if discrepancies_path is not None else (scratch / "public/kg/discrepancies.json")
    disc_text = disc_file.read_text("utf-8")
    disc_data = json.loads(disc_text)
    if not isinstance(disc_data.get("discrepancies"), list):
        raise AssertionError(f"{disc_file} must hold a 'discrepancies' list")
    leaked_disc = sorted(bid for bid in batch_ids if bid in disc_text)
    if leaked_disc:
        raise AssertionError(f"promoted record(s) leaked into discrepancies.json: {leaked_disc}")

    db = sqlite3.connect(f"file:{serving_db}?mode=ro", uri=True)
    try:
        for query in SERVING_ID_QUERIES:
            found = sorted({row[0] for row in db.execute(query)} & batch_ids)
            if found:
                raise AssertionError(f"{serving_db.name} ({query}) leaked promoted IDs: {found}")
        for blob_query in SERVING_BLOB_QUERIES:
            for (raw,) in db.execute(blob_query):
                text = gzip.decompress(raw).decode("utf-8")
                leaked_blob = sorted(bid for bid in batch_ids if bid in text)
                if leaked_blob:
                    raise AssertionError(f"{serving_db.name} ({blob_query}) leaked {leaked_blob}")
    finally:
        db.close()

    return release, len(batch_ids)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check that promoted needs_review records do not leak into release outputs.")
    parser.add_argument("--scratch", type=Path, required=True, help="Scratch repository root with built public/ outputs")
    parser.add_argument("--batch", type=Path, action="append", required=True, dest="batches", help="Promoted batch.jsonl path (repeatable)")
    parser.add_argument("--serving-db", type=Path, required=True, help="Built serving SQLite database path")
    parser.add_argument("--discrepancies", type=Path, default=None, help="Built discrepancies.json path")
    args = parser.parse_args(argv)

    release, total = check_leaks(
        scratch=args.scratch,
        batch_paths=args.batches,
        serving_db=args.serving_db,
        discrepancies_path=args.discrepancies,
    )
    print(
        f"Verified 0 of {total} promoted batch records across {len(args.batches)} batch(es) in release {release} "
        "(records.jsonl, serving, boards, use-cases.json, discrepancies.json)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

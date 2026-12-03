"""Check that promoted needs_review batches do not leak into release artifacts.

Usage:
  python3 kb/tools/check_promoted_leak.py --scratch <dir> --batch <batch.jsonl> [--batch <batch.jsonl> ...]
                                          --serving-db <catalogue.sqlite> [--discrepancies <discrepancies.json>]
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sqlite3
import sys
import zlib
from pathlib import Path
from typing import Any

GATED_KINDS = ("evaluation", "configuration", "protocol", "dataset_subset", "result")
GZIP_MAGIC = b"\x1f\x8b"
_TRIE_END = object()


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


def _compile_bytes_trie(batch_ids: set[str]) -> tuple[re.Pattern[bytes], list[tuple[str, bytes]]]:
    encoded = [(bid, bid.encode("utf-8")) for bid in sorted(batch_ids)]
    trie: dict[Any, Any] = {}
    for _, raw_id in encoded:
        node = trie
        for b in raw_id:
            node = node.setdefault(b, {})
        node[_TRIE_END] = True

    def emit(node: dict[Any, Any]) -> bytes:
        prefix = bytearray()
        while len(node) == 1 and _TRIE_END not in node:
            b, nxt = next(iter(node.items()))
            prefix.append(b)
            node = nxt
        head = re.escape(bytes(prefix)) if prefix else b""
        if list(node.keys()) == [_TRIE_END]:
            return head
        has_end = _TRIE_END in node
        alts = [re.escape(bytes([k])) + emit(node[k]) for k in sorted(k for k in node if k is not _TRIE_END)]
        body = alts[0] if len(alts) == 1 else b"(?:" + b"|".join(alts) + b")"
        tail = b"(?:" + body + b")?" if has_end else body
        return head + tail

    return re.compile(emit(trie)), encoded


def _find_leaks(payload: bytes, pattern: re.Pattern[bytes], encoded_ids: list[tuple[str, bytes]]) -> list[str]:
    if not pattern.search(payload):
        return []
    return [bid for bid, raw_id in encoded_ids if raw_id in payload]


def _decompress_if_gzip(raw: bytes) -> bytes:
    if not raw.startswith(GZIP_MAGIC):
        return raw
    dec = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = dec.decompress(raw)
    if dec.unused_data:
        return gzip.decompress(raw)
    return out


def _require_file(path: Path, label: str) -> Path:
    if not path.is_file():
        raise AssertionError(f"expected release artifact missing ({label}): {path}")
    return path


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
    pattern, encoded_ids = _compile_bytes_trie(batch_ids)

    manifest_file = _require_file(scratch / "public/omics/manifest.json", "manifest.json")
    manifest = json.loads(manifest_file.read_text("utf-8"))
    release = manifest["release_id"]
    rel_dir = scratch / "public/omics/releases" / release
    if not rel_dir.is_dir():
        raise AssertionError(f"expected release folder missing: {rel_dir}")

    rel_manifest_file = _require_file(rel_dir / "manifest.json", "release manifest.json")
    rel_manifest = json.loads(rel_manifest_file.read_text("utf-8"))
    records_file = _require_file(rel_dir / "records.jsonl", "records.jsonl")
    _require_file(rel_dir / "catalogue.json", "catalogue.json")
    _require_file(rel_dir / "use-cases.json", "use-cases.json")
    boards_file = _require_file(scratch / "public/omics/boards" / f"{release}.json", "boards file")
    disc_file = _require_file(
        discrepancies_path if discrepancies_path is not None else (scratch / "public/kg/discrepancies.json"),
        "discrepancies.json",
    )
    _require_file(serving_db, "serving SQLite")

    for declared_name in sorted(set(manifest.get("files") or {}) | set(rel_manifest.get("files") or {})):
        _require_file(rel_dir / declared_name, declared_name)

    record_ids = {
        json.loads(line)["id"]
        for line in records_file.read_text("utf-8").splitlines()
        if line.strip()
    }
    if not record_ids:
        raise AssertionError("records.jsonl must not be empty")

    for rel_file in sorted(p for p in rel_dir.rglob("*") if p.is_file()):
        payload = _decompress_if_gzip(rel_file.read_bytes())
        leaked = _find_leaks(payload, pattern, encoded_ids)
        if leaked:
            raise AssertionError(f"promoted record(s) leaked into {rel_file.relative_to(scratch)}: {leaked}")

    top_catalogue = scratch / "public/omics/catalogue.json"
    if top_catalogue.is_file():
        leaked_top = _find_leaks(top_catalogue.read_bytes(), pattern, encoded_ids)
        if leaked_top:
            raise AssertionError(f"promoted record(s) leaked into public/omics/catalogue.json: {leaked_top}")

    leaked_boards = _find_leaks(boards_file.read_bytes(), pattern, encoded_ids)
    if leaked_boards:
        raise AssertionError(f"promoted record(s) leaked into boards file: {leaked_boards}")

    disc_bytes = disc_file.read_bytes()
    disc_data = json.loads(disc_bytes.decode("utf-8"))
    if not isinstance(disc_data.get("discrepancies"), list):
        raise AssertionError(f"{disc_file} must hold a 'discrepancies' list")
    leaked_disc = _find_leaks(disc_bytes, pattern, encoded_ids)
    if leaked_disc:
        raise AssertionError(f"promoted record(s) leaked into discrepancies.json: {leaked_disc}")

    db = sqlite3.connect(f"file:{serving_db}?mode=ro", uri=True)
    try:
        tables = [
            row[0]
            for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name").fetchall()
        ]
        if not tables:
            raise AssertionError(f"{serving_db.name} contains no tables")
        for table_name in tables:
            quoted = table_name.replace('"', '""')
            cur = db.execute(f'SELECT * FROM "{quoted}"')
            cols = [desc[0] for desc in cur.description]
            for row in cur:
                for col_name, val in zip(cols, row):
                    if val is None:
                        continue
                    if isinstance(val, (bytes, bytearray, memoryview)):
                        payload = _decompress_if_gzip(bytes(val))
                    elif isinstance(val, str):
                        payload = val.encode("utf-8")
                    else:
                        payload = str(val).encode("utf-8")
                    leaked = _find_leaks(payload, pattern, encoded_ids)
                    if leaked:
                        raise AssertionError(
                            f"{serving_db.name} ({table_name}.{col_name}) leaked promoted IDs: {leaked}"
                        )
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
        "(release folder, serving SQLite, boards, discrepancies.json)."
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

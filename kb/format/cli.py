"""python -m kb.format <command>

  check     [--root .] [--baseline kb/format/baseline.json] [--write-baseline]
            Count findings over the whole store; fail if any count rose above the baseline.
  batch     <records.jsonl>... [--root .]
            Check new records (a pipeline record batch) strictly against the store: any finding fails.
  normalise --out <changes.jsonl> [--root .] [--include-pinned]
            Write a changes file that gives every evaluation `comparison` the contract's nine fields.
  parquet   --out <dir> [--root .]
            Write records, evaluations and results as Parquet tables.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from kb.format import check, export, normalise, store

BASELINE = Path(__file__).with_name("baseline.json")


def _records_in(path: Path) -> list[dict]:
    """Records from a JSONL file, or from a pipeline envelope (`payload.records`)."""
    if path.suffix == ".json":
        doc = json.loads(path.read_text(encoding="utf-8"))
        return list((doc.get("payload") or doc).get("records") or [])
    return [record for _, record in store.read_jsonl(path)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m kb.format")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("check")
    p.add_argument("--root", type=Path, default=Path("."))
    p.add_argument("--baseline", type=Path, default=BASELINE)
    p.add_argument("--write-baseline", action="store_true")
    p = sub.add_parser("batch")
    p.add_argument("files", type=Path, nargs="+")
    p.add_argument("--root", type=Path, default=Path("."))
    p = sub.add_parser("normalise")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--root", type=Path, default=Path("."))
    p.add_argument("--include-pinned", action="store_true")
    p = sub.add_parser("parquet")
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--root", type=Path, default=Path("."))
    args = parser.parse_args(argv)

    if args.command == "check":
        records = store.read_store(args.root)
        kinds = {rid: r["kind"] for rid, r in records.items()}
        current = check.counts(check.check_records(records.values(), kinds))
        print(json.dumps(current, indent=1))
        if args.write_baseline:
            args.baseline.write_text(json.dumps(current, indent=1) + "\n")
            return 0
        baseline = json.loads(args.baseline.read_text()) if args.baseline.is_file() else {}
        rose = check.ratchet(current, baseline)
        for line in rose:
            print(f"rose: {line}", file=sys.stderr)
        return 1 if rose else 0

    if args.command == "batch":
        records = store.read_store(args.root)
        new = [r for path in args.files for r in _records_in(path)]
        kinds = {rid: r["kind"] for rid, r in records.items()} | {r["id"]: r["kind"] for r in new}
        findings = check.check_records(new, kinds, new=True)
        for f in findings:
            print(f"{f.rule}\t{f.record_id}\t{f.detail}")
        print(f"{len(new)} records, {len(findings)} findings", file=sys.stderr)
        return 1 if findings else 0

    if args.command == "normalise":
        records = store.read_store(args.root)
        pinned = store.pinned_ids(records.values())
        lines = list(normalise.changes(records.values(), pinned, args.include_pinned))
        args.out.parent.mkdir(parents=True, exist_ok=True)
        with args.out.open("w", encoding="utf-8") as fh:
            for line in lines:
                fh.write(store.serialise(line) + "\n")
        print(f"{len(lines)} evaluations to change, written to {args.out}", file=sys.stderr)
        return 0

    written = export.write_parquet(args.root, args.out)
    print(json.dumps(written))
    return 0

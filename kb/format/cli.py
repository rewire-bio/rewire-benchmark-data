"""python -m kb.format <command>

  check     [--root .] [--baseline kb/format/baseline.json] [--write-baseline]
            Count findings over the whole store; fail if any count rose above the baseline.
  batch     <records.jsonl>... [--root .]
            Check new records (a pipeline record batch) strictly against the store: any finding fails.
  normalise --out <changes.jsonl> [--root .] [--include-pinned]
            Write a changes file that gives every evaluation `comparison` the contract's nine fields.
  parquet   --out <dir> [--root .]
            Write records, evaluations and results as Parquet tables.
  evict     plan --out <plan.jsonl> | stage --plan <plan.jsonl> --objects <dir> | apply --plan <plan.jsonl> --present <keys.txt> |
            restore --objects <dir> [path ...]   (all with [--root .]; kb/format/evict.py)
            Move source copies out of data/omics into the R2 archive, or put them back.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from kb.format import check, evict, export, normalise, store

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
    p = sub.add_parser("evict")
    p.add_argument("action", choices=["plan", "stage", "apply", "restore"])
    p.add_argument("paths", nargs="*")
    p.add_argument("--root", type=Path, default=Path("."))
    p.add_argument("--out", type=Path)
    p.add_argument("--plan", type=Path)
    p.add_argument("--present", type=Path)
    p.add_argument("--objects", type=Path)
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

    if args.command == "evict":
        return _evict(args)

    written = export.write_parquet(args.root, args.out)
    print(json.dumps(written))
    return 0


def _evict(args: argparse.Namespace) -> int:
    if args.action == "plan":
        if not args.out:
            print("evict plan needs --out", file=sys.stderr)
            return 2
        lines = evict.plan(args.root, args.paths or None)
        args.out.write_text("".join(json.dumps(line, sort_keys=True) + "\n" for line in lines))
        missing = [line for line in lines if not line["in_index"]]
        size = sum(line["bytes"] for line in lines)
        print(f"{len(lines)} files, {size / 1e6:.1f} MB; {len(missing)} not in the archive index", file=sys.stderr)
        return 0
    if args.action == "stage":
        if not (args.plan and args.objects):
            print("evict stage needs --plan and --objects", file=sys.stderr)
            return 2
        lines = [json.loads(x) for x in args.plan.read_text().splitlines() if x.strip()]
        staged = evict.stage(args.root, lines, args.objects)
        print(f"staged {len(staged)} objects in {args.objects}", file=sys.stderr)
        return 0
    if args.action == "apply":
        if not (args.plan and args.present):
            print("evict apply needs --plan and --present", file=sys.stderr)
            return 2
        lines = [json.loads(x) for x in args.plan.read_text().splitlines() if x.strip()]
        present = set(args.present.read_text().split())
        moved, left = evict.apply(args.root, lines, present)
        print(f"moved {len(moved)} files, {sum(r['bytes'] for r in moved) / 1e6:.1f} MB; left {len(left)}", file=sys.stderr)
        for line in left:
            print(f"left\t{line['path']}")
        return 0
    if not args.objects:
        print("evict restore needs --objects", file=sys.stderr)
        return 2
    written = evict.restore(args.root, args.objects, args.paths)
    print(f"restored {len(written)} files", file=sys.stderr)
    return 0

#!/usr/bin/env python3
"""Assemble one paper's gold from a single annotator's output, with no merge and no adjudication.

The records have the shape kb/gold/assemble.py writes (SCORER.md section 1) with status "single".
No cell is unresolved: with one annotator there is no dispute to leave open.

    python kb/gold/v2/assemble_single.py --sealed <dir> --annotations <file> --annotator fable \
        --metadata <json file with paper_id, source_id, doi, licence, stratum> --out <gold dir>

Writes <out>/<paper_id>/gold.jsonl, items.json, items.json.gz and metadata.json, the layout
PIPELINE_GOLD_DIR expects (kb/pipeline/stages/extract.py).
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

GOLD = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(GOLD))
sys.path.insert(0, str(GOLD / "annotate"))
import assemble  # noqa: E402
import validate  # noqa: E402


def build(sealed: Path, annotations: Path, annotator: str) -> tuple[list[dict], dict, dict]:
    pre = validate.Prepass(sealed / "grid")
    loaded = validate.load(annotations)
    inventory = {r["item_id"]: r for r in loaded if r.get("record_type") == "inventory_item"}
    checked = validate.check(loaded, pre)
    records = []
    for i, cell in enumerate(checked["expanded"], 1):
        records.append(assemble.gold_record(cell, pre, inventory, annotator, "single", f"c{i:05d}"))
    return records, assemble.items_json(records, pre, []), checked


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sealed", type=Path, required=True)
    ap.add_argument("--annotations", type=Path, required=True)
    ap.add_argument("--annotator", required=True)
    ap.add_argument("--metadata", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    meta = json.loads(args.metadata.read_text())
    records, items, checked = build(args.sealed, args.annotations, args.annotator)
    out = args.out / meta["paper_id"]
    assemble.write(out, records, items)
    raw = (out / "items.json").read_bytes()
    (out / "items.json.gz").write_bytes(gzip.compress(raw, mtime=0))
    counts = {
        "final": len(records),
        "unresolved": sum(r["unresolved"] for r in records),
        "by_kind": dict(sorted(Counter(r["kind"] for r in records).items())),
        "by_category": dict(sorted(Counter(str(r["category"]) for r in records).items())),
        "check_problems": len(checked.get("problems") or []),
    }
    meta = {
        **meta,
        "set": "v2",
        "protocol_version": "1.2",
        "status": "single-annotator",
        "annotators": [args.annotator],
        "adjudicators": [],
        "counts": counts,
        "gold_sha256": hashlib.sha256((out / "gold.jsonl").read_bytes()).hexdigest(),
        "items_sha256": hashlib.sha256(raw).hexdigest(),
    }
    (out / "metadata.json").write_text(json.dumps(meta, indent=2) + "\n")
    print(json.dumps({"paper_id": meta["paper_id"], **counts}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

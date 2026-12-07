#!/usr/bin/env python3
"""Score the candidates left out of the main scoring run for one very large paper, in chunks.

harness.slim_unpairable leaves out of the scored pool the candidates of a paper whose table shares
no table or sheet token with any gold locator. This command scores exactly those candidates with
the benchmark's own pairing function (stages._pair_paper_cells, unchanged), a chunk at a time, and
reports position matches, unique-value matches, the value-found buckets and promoted counts, so
they are measured, not assumed.

Chunking cannot change the result here: every candidate scored by this command sits in a table that
is not compatible with any gold result, so every pairing edge is empty whatever the chunk boundaries.

Usage:
    python kb/model_extract/score_large_table.py --stored <session dir> --sealed <paper folder> --sid <source_id> --out <json> [--chunk 50000]
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--stored", type=Path, required=True)
    ap.add_argument("--sealed", type=Path, required=True)
    ap.add_argument("--sid", required=True)
    ap.add_argument("--tokens", type=Path, required=True, help="gold_table_tokens.json")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--chunk", type=int, default=50000)
    args = ap.parse_args()

    import stages
    from common import REPO_ROOT, StoreSnapshot
    from model_extract import convert as mx_convert
    from model_extract.harness import _check_texts_for, check_candidate, to_record

    gold_tokens = json.loads(args.tokens.read_text())[args.sid]
    tabs, sheets = set(gold_tokens["tabs"]), set(gold_tokens["sheets"]) - {"sheet1"}
    snapshot = StoreSnapshot.load(REPO_ROOT)
    gold = snapshot.checked_gold_results(args.sid)
    texts = _check_texts_for(args.sealed, args.sealed / "work")

    totals = {"candidates": 0, "promoted": 0, "position_matched": 0, "unique_value_matched": 0, "ambiguous": 0,
              "same_row_value_col_differs": 0, "value_found_row_lost": 0, "chunks": 0,
              "value_check_drops": 0}
    buf: list[dict] = []

    def flush() -> None:
        if not buf:
            return
        out = mx_convert.build_outputs(args.sid, buf)
        cands = []
        for c in out["candidates"]:
            a = c.get("anchor") or {}
            t, sh = stages._table_tokens_from_locator(c.get("source_locator") or "", f"{a.get('label') or ''} {a.get('caption') or ''}")
            if not ((t & tabs) or (sh & sheets)):
                cands.append(c)
        keep = {c["candidate_id"] for c in cands}
        pairing = stages._pair_paper_cells(gold, cands)
        totals["chunks"] += 1
        totals["candidates"] += len(cands)
        totals["promoted"] += sum(1 for t in out["promote_json"]["tables"] for k in t["kept_cells"] if k["candidate_id"] in keep)
        for k in ("position_matched", "unique_value_matched", "ambiguous", "same_row_value_col_differs", "value_found_row_lost"):
            totals[k] += int(pairing[k])
        buf.clear()

    with open(args.stored / "candidates.jsonl") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            c = json.loads(line)
            if check_candidate(c, texts):
                totals["value_check_drops"] += 1
                continue
            buf.append(to_record(c, args.sid, args.sealed))
            if len(buf) >= args.chunk:
                flush()
    flush()
    args.out.write_text(json.dumps(totals, indent=1))
    print(json.dumps(totals))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

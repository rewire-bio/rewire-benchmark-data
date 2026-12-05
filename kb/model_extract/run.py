#!/usr/bin/env python3
"""Run the model-first extractor over a benchmark paper set.

Usage:
    python kb/model_extract/run.py --set dev --model gemini-3.8-flash --out <dir> [--store <dir>]

Reads only the archived source bytes of each paper. Store results never enter this command.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from common import PAPERS_PATH, load_selected_papers  # noqa: E402
from model_extract.agents import run_papers  # noqa: E402
from model_extract.client import PRICES, Extractor, cost_usd  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--set", dest="split", choices=("dev", "test", "all"), default="dev")
    ap.add_argument("--model", required=True, choices=sorted(PRICES))
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--store", type=Path, required=True, help="Directory for stored answers and the spend ledger")
    ap.add_argument("--scratch", type=Path, required=True, help="Directory for temporary page images")
    ap.add_argument("--papers", type=Path, default=PAPERS_PATH, help="Paper list (papers.jsonl)")
    ap.add_argument("--paper", action="append", help="Limit to these source ids")
    ap.add_argument("--concurrency", type=int, default=8)
    ap.add_argument("--mode", choices=("single", "two"), default="single",
                    help="single: one structured call per unit; two: read (transcribe) then structure")
    ap.add_argument("--read-model", choices=sorted(PRICES), help="Two-step only: model for the read step (default --model)")
    args = ap.parse_args()
    if args.split != "dev":
        print("Only the development half may be run.", file=sys.stderr)
        return 2

    papers = load_selected_papers(args.papers, split=args.split)
    if args.paper:
        papers = [p for p in papers if p["source_id"] in set(args.paper)]
    args.out.mkdir(parents=True, exist_ok=True)
    args.scratch.mkdir(parents=True, exist_ok=True)
    ex = Extractor(args.model, args.store, concurrency=args.concurrency)
    reader = Extractor(args.read_model, args.store, concurrency=args.concurrency) if args.read_model else None
    t0 = time.perf_counter()
    jobs = asyncio.run(run_papers(papers, ex, args.scratch, args.out, mode=args.mode, reader=reader))
    wall = time.perf_counter() - t0

    rows = []
    for j in jobs:
        st = j.stats
        usd = 0.0
        for step, b in (st.get("by_step") or {}).items():
            m = args.read_model if (step == "read" and args.read_model) else args.model
            usd += cost_usd(m, b)
        rows.append({"source_id": j.paper["source_id"], **{k: v for k, v in st.items() if k != "answer_keys"},
                     "usd": round(usd, 4)})
    summary = {
        "model": args.model,
        "read_model": args.read_model or (args.model if args.mode == "two" else None),
        "mode": args.mode,
        "thinking_level": "LOW",
        "structured_output": "native constrained JSON (response_json_schema), no retry; invalid or cut answers are counted as failures",
        "set": args.split,
        "wall_seconds": round(wall, 1),
        "live_calls": ex.calls + (reader.calls if reader else 0),
        "replayed_calls": ex.replays + (reader.replays if reader else 0),
        "ledger_spend_usd_all_runs": round(ex.spent(), 4),
        "usd": round(sum(r["usd"] for r in rows), 4),
        "input_tokens": sum(r["input_tokens"] for r in rows),
        "output_tokens": sum(r["output_tokens"] for r in rows),
        "thought_tokens": sum(r["thought_tokens"] for r in rows),
        "papers": rows,
    }
    (args.out / "extract-summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: v for k, v in summary.items() if k != "papers"}, indent=2))
    fails = [f for r in rows for f in r["failures"]]
    if fails:
        print(f"{len(fails)} unit failures, first: {fails[:5]}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Count the gold cells the end-to-end scorer can score: primary cells for which the store gives a
system and a metric with a direction. No model.

    python kb/gold/v2/scoreable.py <gold dir> [--per-paper]

Prints totals only unless --per-paper is given. Per-paper figures are not for committing.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from kb.pipeline import e2e, legacy  # noqa: E402


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("gold", type=Path)
    ap.add_argument("--per-paper", action="store_true")
    a = ap.parse_args()

    store = e2e.current_store()
    ledger = legacy.module("ledger")
    total = {"papers": 0, "papers_with_scored_cells": 0, "cells": 0, "primary": 0, "scored": 0}
    for meta in sorted(a.gold.glob("*/metadata.json")):
        m = json.loads(meta.read_text())
        rows, _ = ledger.load_gold(meta.parent)
        key = store.paper_of.get(m["source_id"], m["source_id"])
        truths = e2e.store_truths(store, rows, key)
        primary = e2e.primary(rows)
        scored = sum(truths.get(c["cell_id"], {}).get("direction") in e2e.DIRECTED for c in primary)
        total["papers"] += 1
        total["papers_with_scored_cells"] += scored > 0
        total["cells"] += len(rows)
        total["primary"] += len(primary)
        total["scored"] += scored
        if a.per_paper:
            print(m["paper_id"], len(rows), len(primary), scored)
    print(json.dumps(total))


if __name__ == "__main__":
    main()

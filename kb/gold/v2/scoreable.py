#!/usr/bin/env python3
"""Count the gold cells the end-to-end scorer can score: primary cells for which the store gives a
system and a metric with a direction. No model.

    python kb/gold/v2/scoreable.py <gold dir> [--per-paper] [--systems]

Prints totals only unless --per-paper is given. Per-paper figures are not for committing.

--systems also compares the store's system for each scored cell with the system name the gold read
off the page. "system_name_differs" counts cells where neither name contains the other, as when a
table prints three classifiers and the store holds one record for all of them. Such a cell can be
a fault in the store's records and not in the pipeline.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))

from kb.pipeline import e2e, legacy  # noqa: E402


def norm(name: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", "", (name or "").lower())


def store_names(store, system_id: str) -> set[str]:
    record = store.records.get(system_id) or {}
    attributes = record.get("attributes") or {}
    names = [record.get("name"), attributes.get("reported_name"), *(attributes.get("aliases") or [])]
    return {norm(n) for n in names if isinstance(n, str) and norm(n)}


def name_differs(store, scored_cells: list[tuple[dict, dict]]) -> int:
    differs = 0
    for cell, truth in scored_cells:
        printed = norm((cell.get("semantic") or {}).get("system_printed"))
        if not printed or printed in ("notapplicable", "unreported"):
            continue
        differs += not any(printed in n or n in printed for n in store_names(store, truth["system"]))
    return differs


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("gold", type=Path)
    ap.add_argument("--per-paper", action="store_true")
    ap.add_argument("--systems", action="store_true")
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
        scored_cells = [(c, truths[c["cell_id"]]) for c in primary
                        if truths.get(c["cell_id"], {}).get("direction") in e2e.DIRECTED]
        scored = len(scored_cells)
        total["papers"] += 1
        total["papers_with_scored_cells"] += scored > 0
        total["cells"] += len(rows)
        total["primary"] += len(primary)
        total["scored"] += scored
        line = [m["paper_id"], len(rows), len(primary), scored]
        if a.systems:
            differs = name_differs(store, scored_cells)
            total["system_name_differs"] = total.get("system_name_differs", 0) + differs
            line.append(differs)
        if a.per_paper:
            print(*line)
    print(json.dumps(total))


if __name__ == "__main__":
    main()

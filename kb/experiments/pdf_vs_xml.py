#!/usr/bin/env python3
"""Test a PDF table reader on papers nobody labelled: the article's XML tables are the truth.

For a paper stored as both JATS XML and PDF, the parser reads every table cell of the XML exactly,
with its row labels and column headers. The same tables are printed in the PDF. So the numeric data
cells of the XML tables are a gold set for the PDF reader that costs nothing and can cover every
such paper in the archive, not only the dev papers the rules were tuned on.

A truth cell is found when a PDF cell has the same value and names at least `tau` of the truth
cell's label tokens (the gold scorer's label measure and threshold). Each PDF cell is used once.

    python kb/works/build.py
    python kb/experiments/pdf_vs_xml.py --out <dir>     # every paper whose PDF and XML are on the public mirror

With --any-copy it also takes papers held only in the private archive. Their files must be in the
object cache first (scripts/archive pull, as .github/workflows/pdf-vs-xml.yml does). Only counts
are printed, never source text.
"""
from __future__ import annotations

import argparse
import collections
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for p in (HERE, HERE.parent / "benchmark", HERE.parent / "gold"):
    if str(p) not in sys.path:  # pragma: no cover - depends on what was imported before
        sys.path.insert(0, str(p))

import score as gold_score  # noqa: E402
import sources  # noqa: E402
from arms import pages, pdf_rules  # noqa: E402


def candidates(works: list[dict], any_copy: bool = False) -> list[dict]:
    """Papers with an article PDF and an article XML, both on the public mirror unless `any_copy`."""
    out = []
    for w in works:
        files = [f for f in w["files"] if f["role"] in ("article-pdf", "article-xml")
                 and (any_copy or "github-release" in f["copies"])]
        if w["kind"] == "paper" and {f["role"] for f in files} == {"article-pdf", "article-xml"}:
            out.append({"work_id": w["work_id"], "doi": w["work_id"].split(":", 1)[1],
                        "source_ids": sorted({s for f in files for s in f["source_ids"]}), "files": [
                {"sha256": f["sha256"], "role": "main article", "media_type": f["media_type"],
                 "path": f"article-{i}.{'pdf' if f['role'] == 'article-pdf' else 'xml'}"} for i, f in enumerate(files)]})
    return out


def truth_cells(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["role"] == "data" and r["locator"]["kind"] == "markup_table"
            and pdf_rules.NUMERIC.match((r["value"] or "").strip())]


def compare(truth: list[dict], preds: list[dict], tau: float) -> dict:
    by_value = collections.defaultdict(list)
    for i, p in enumerate(preds):
        by_value[pages.squash(p["value"])].append(i)
    used, value_hits, hits = set(), 0, 0
    tables = collections.defaultdict(lambda: [0, 0])
    for cell in truth:
        tokens = set(gold_score.norm(cell["row_labels"]) + gold_score.norm(cell["column_headers"]))
        options = [i for i in by_value.get(pages.squash(cell["value"]), []) if i not in used]
        value_hits += bool(options)
        best = max(options, key=lambda i: gold_score.label_sim(tokens, gold_score.pred_tokens(preds[i]))[0], default=None)
        found = best is not None and gold_score.label_sim(tokens, gold_score.pred_tokens(preds[best]))[0] >= tau
        if found:
            used.add(best)
            hits += 1
        tables[cell["locator"]["table_id"]][0] += found
        tables[cell["locator"]["table_id"]][1] += 1
    return {"cells": len(truth), "value_in_pdf_reader": value_hits, "value_and_labels": hits,
            "tables": {t: {"hit": h, "cells": n} for t, (h, n) in sorted(tables.items())}}


def main(argv=None) -> int:
    import grid
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--works", type=Path, default=ROOT / "data/archive/works.jsonl")
    ap.add_argument("--any-copy", action="store_true",
                    help="also papers whose files are only in the private archive (pull them into the cache first)")
    ap.add_argument("--list-sources", type=Path, help="write the source ids to pull, one per line, and stop")
    args = ap.parse_args(argv)
    tau = json.loads((HERE.parent / "gold/scorer-threshold.json").read_text())["tau"]
    works = [json.loads(x) for x in args.works.read_text().splitlines() if x.strip()]
    papers = candidates(works, args.any_copy)
    if args.list_sources:
        args.list_sources.write_text("".join(f"{s}\n" for p in papers for s in p["source_ids"]))
        print(len(papers), "papers")
        return 0
    results, missing = {}, []
    for paper in papers:
        if any(sources.release_object(f["sha256"]) is None for f in paper["files"]):
            missing.append(paper["work_id"])
            continue
        folder = args.out / "folders" / paper["work_id"].replace("/", "_").replace(":", "_")
        sources.build_folder(folder, paper, sources.release_object)
        _, rows = grid.run(folder, paper["doi"])
        truth = truth_cells(rows)
        if truth:
            results[paper["work_id"]] = compare(truth, pdf_rules.extract(folder, folder, {}), tau)
    total = {k: sum(r[k] for r in results.values()) for k in ("cells", "value_in_pdf_reader", "value_and_labels")}
    recalls = [r["value_and_labels"] / r["cells"] for r in results.values()]
    summary = {"papers": len(results), "papers_with_a_file_not_in_the_cache": missing, **total, "micro_recall": total["value_and_labels"] / max(total["cells"], 1),
               "macro_recall": sum(recalls) / max(len(recalls), 1), "per_paper": results}
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

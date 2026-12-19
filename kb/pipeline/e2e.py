"""The end-to-end score: how many gold result cells come out of the whole pipeline right.

For each dev gold paper a run took to the records stage, every gold cell of a primary category
(kb/gold/SCORER.md: result, rank, change or difference, derived aggregate, qualitative result) is
traced through the stages, and counts only when every step is right:

    extracted   a value the extractor read is matched to the cell by the gold scorer
    recorded    that value became a result record (attributes.extraction_id)
    linked      the record's evaluation names a system, and where the current store holds the
                result (joined by printed value and labels) it is the store's system; the share
                of those checked cells that agree is reported as `linked_agree_share`
    ready       the result is comparison-ready (kb/compare: metric, direction, unit, system,
                assessment, data, origin)

`e2e` is the share of cells that pass all four; each step's share is reported too, so the stage
that loses most cells is the one to fix. The target is 0.90.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

from kb.pipeline import legacy
from kb.pipeline.contracts import Extraction, RecordBatch, Work
from kb.pipeline.stages.extract import GOLD, extractor, gold_papers, gold_paths, remap

STEPS = ("extracted", "recorded", "linked", "ready")
COUNTS = ("cells", "no_truth", "checked", "agree", *STEPS)


def primary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    kept = legacy.module("score").PRIMARY
    return [r for r in rows if r.get("category") in kept]


def truth_by_cell(store: Any, rows: list[dict[str, Any]], paper: str) -> dict[str, str | None]:
    """The system the current store gives each gold cell, joined by printed value and labels.

    The same join as the linking benchmark's gold set (kb/linking/link_benchmark.py gold_items): a
    store result is joined to the cell with its printed value whose labels appear most in its
    locator, and to none on a tie.
    """
    cells: dict[str, list[dict[str, Any]]] = {}
    for c in rows:
        cells.setdefault(str(c.get("printed_value", "")).strip(), []).append(c)
    out: dict[str, str | None] = {}
    for result in sorted((r for r in store.results if store.paper(r) == paper), key=lambda r: r["id"]):
        a = result.get("attributes") or {}
        options = cells.get(str(a.get("printed_value") or "").strip(), [])
        locator = str(a.get("source_locator") or "").lower()
        ranked = sorted(
            ((sum(lab.lower() in locator for lab in labels(c)), i) for i, c in enumerate(options)), reverse=True
        )
        if not ranked or ranked[0][0] == 0 or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
            continue
        out.setdefault(options[ranked[0][1]]["cell_id"], store.truth(result)["system"])
    return out


def labels(cell: dict[str, Any]) -> list[str]:
    return [x for x in [*(cell.get("row_labels") or []), *(cell.get("column_headers") or [])] if x]


def trace_paper(
    work: Work,
    extraction: Extraction,
    batch: RecordBatch,
    gold_rows: list[dict[str, Any]],
    items: Any,
    store: Any,
    ready: Callable[[Any, list[dict[str, Any]]], dict[str, Any]],
    paths: dict[str, str],
    paper: str,
) -> dict[str, int]:
    """Counts of cells passing each step, cumulatively, for one paper."""
    score = legacy.module("score")
    tau = json.loads((legacy.KB / "gold/scorer-threshold.json").read_text())["tau"]
    ours = {f["sha256"]: f["path"] for f in extractor().paper_files(work.model_dump())}
    preds = remap([r.model_dump() for r in extraction.records], ours, paths)
    matched = {
        m["cell_id"]: m["pred_id"]
        for m in score.score_paper(gold_rows, items, preds, tau)["matches"]
        if m["slot"] in ("point", "stored")
    }
    records = [r.model_dump() for r in batch.records]
    results = {r["attributes"].get("extraction_id"): r for r in records if r["kind"] == "result"}
    view = copy.copy(store)
    view.records = {**store.records, **{r["id"]: r for r in records if r["kind"] != "result"}}
    truths = truth_by_cell(store, gold_rows, paper)
    counts = dict.fromkeys(COUNTS, 0)
    for cell in primary(gold_rows):
        counts["cells"] += 1
        truth = truths.get(cell["cell_id"])
        if truth is None:
            counts["no_truth"] += 1
        pred = matched.get(cell["cell_id"])
        if pred is None:
            continue
        counts["extracted"] += 1
        result = results.get(pred)
        if result is None:
            continue
        counts["recorded"] += 1
        evaluation = view.link(result, "evaluation")
        system = view.system(view.link(evaluation, "system")) if evaluation else None
        if system is None:
            continue
        if truth is not None:
            counts["checked"] += 1
            if system != truth:
                continue
            counts["agree"] += 1
        counts["linked"] += 1
        if ready(view, [result]).get("ready"):
            counts["ready"] += 1
    return counts


@cache
def current_store() -> Any:  # pragma: no cover - reads the whole store; tests pass their own
    return legacy.module("link_store").Store()


def summarise(per_paper: dict[str, dict[str, int]]) -> dict[str, Any]:
    """Shares per step, over all cells and averaged per paper."""
    total = {k: sum(c.get(k, 0) for c in per_paper.values()) for k in COUNTS}
    out: dict[str, Any] = {"papers": len(per_paper), **total}
    out["linked_agree_share"] = round(total["agree"] / total["checked"], 4) if total["checked"] else None
    for step in STEPS:
        out[f"{step}_share"] = round(total[step] / total["cells"], 4) if total["cells"] else None
        shares = [c[step] / c["cells"] for c in per_paper.values() if c["cells"]]
        out[f"{step}_per_paper"] = round(sum(shares) / len(shares), 4) if shares else None
    out["e2e"] = out["ready_share"]
    out["per_paper"] = per_paper
    return out


def score(
    works: list[Work],
    outputs: Callable[[str, Work], Any],
    ready: Callable[[Any, list[dict[str, Any]]], dict[str, Any]] | None = None,
    store: Any = None,
    gold_dir: Path = GOLD,
) -> dict[str, Any] | None:
    """The end-to-end score over the dev gold papers among `works` that have extract and records outputs.

    `outputs(stage, work)` gives the stored outputs. None when no gold paper has both.
    """
    papers = gold_papers(gold_dir)
    ledger = legacy.module("ledger")
    per_paper: dict[str, dict[str, int]] = {}
    for work in works:
        paper = papers.get(work.work_id.lower())
        extraction, batch = outputs("extract", work), outputs("records", work)
        if not paper or extraction is None or batch is None:
            continue
        if ready is None:  # pragma: no cover - the real check, once kb/compare is merged
            ready = legacy.file("compare/compare.py", "kb_compare").ready
        store = store if store is not None else current_store()
        gold_rows, items = ledger.load_gold(gold_dir / paper)
        source = json.loads((gold_dir / paper / "metadata.json").read_text())["source_id"]
        per_paper[work.work_id] = trace_paper(
            work,
            extraction,
            batch,
            gold_rows,
            items,
            store,
            ready,
            gold_paths(paper),
            store.paper_of.get(source, source),
        )
    return summarise(per_paper) if per_paper else None

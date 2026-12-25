"""The end-to-end score: how many gold result cells come out of the whole pipeline right.

For each dev gold paper a run took to the records stage, every gold cell of a primary category
(kb/gold/SCORER.md: result, rank, change or difference, derived aggregate, qualitative result) is
traced through the stages:

    extracted   a value the extractor read is matched to the cell by the gold scorer
    recorded    that value became a result record (attributes.extraction_id)
    linked      the record's evaluation names the right system: the one the current store gives
                the cell (kb/linking/link_benchmark.py cell_truth), or, when only this paper
                supports that system, a new system the writer made (with no configuration_of
                parent, or one the writer also made)
    metric      the result's metric is the one the store gives the cell, or one the vocabulary
                links as close to it (cell_truth "metric_close")
    ready       the result is comparison-ready (kb/compare: metric, direction, unit, system,
                assessment, data, origin)

Whether a system is right can only be checked on the cells the store gives a system for, and
whether one result can be compared with another only where the store gives a metric with a
direction (higher or lower is better), so the score is taken over those cells: `e2e` is the
share of them that pass every step, and each step's share of them is reported, so the stage
that loses most cells is the one to fix. The other cells are reported beside it ("not in the
store", and "undirected" for cells the store holds with no metric direction), with how many of
all cells were extracted and recorded. The target is 0.90.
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

STEPS = ("extracted", "recorded", "linked", "metric", "ready")
DIRECTED = ("higher", "lower")
# Over the cells scored (STEPS), the checkable cells with no direction, and every primary cell (all_*).
COUNTS = ("cells", *STEPS, "undirected", "all_cells", "all_extracted", "all_recorded")

# cell id -> {"system": canonical id, "status": "existing" | "new", and when the store's results
# there agree: "metric", "direction", "unit"}
Truths = dict[str, dict[str, Any]]


def primary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The gold cells that are scored. A cell the gold leaves unresolved is not: the gold scorer
    never scores a match to one (kb/gold/SCORER.md), and a figure the gold holds twice, once
    resolved and once not, would otherwise count the unresolved copy as not extracted."""
    kept = legacy.module("score").PRIMARY
    return [r for r in rows if r.get("category") in kept and not r.get("unresolved")]


def linked(view: Any, target: dict[str, Any] | None, truth: dict[str, Any], made: set[str]) -> bool:
    """Whether the system record a result's evaluation links to is the right one for the cell."""
    if target is None:
        return False
    if truth["status"] == "new":
        parents = [link["target_id"] for link in target.get("links") or [] if link["relation"] == "configuration_of"]
        if target["id"] not in made:
            return False
        if all(p in made for p in parents):
            return names_agree(view, [target, *(view.records.get(p) or {} for p in parents)], truth["system"])
        # A new system hung under a record the store already holds ("VarNet-T" under VarNet) is the
        # new system when its own name says so; the family's name alone does not count for it.
        return names_agree(view, [target], truth["system"])
    return view.system(target) == truth["system"]


def names_agree(view: Any, written: list[dict[str, Any]], system: str) -> bool:
    """Whether a system the writer made is named for the store's system: the words of one of the
    store's names for it (name, reported name) are all among the words of the written name or of
    its parent's, or the other way round. A configuration adds its settings ("RhoMax + retinal" for
    RhoMax), a short form leaves words out ("BLASSO"); a table heading taken for the system
    ("- hit labels" for GLM-5.1) shares no words. With no name in the store, any system the writer
    made counts."""
    tokens = legacy.module("link_store").tokens
    record = view.records.get(system) or {}
    known = [record.get("name"), (record.get("attributes") or {}).get("reported_name")]
    wanted = [set(tokens(n)) for n in known if n and tokens(n)]
    if not wanted:
        return True
    words = [set(tokens(r.get("name") or "")) for r in written]
    return any(w <= have or (have <= w and distinctive(have)) for w in wanted for have in words)


def distinctive(words: set[str]) -> bool:
    """A written name short enough to sit inside the store's ("BLASSO" for "BLASSO rhodopsin
    predictor") still names it when one of its words is a word of three letters or more."""
    return any(len(w) >= 3 and not w.isdigit() for w in words)


def trace_paper(
    work: Work,
    extraction: Extraction,
    batch: RecordBatch,
    gold_rows: list[dict[str, Any]],
    items: Any,
    store: Any,
    ready: Callable[[Any, list[dict[str, Any]]], dict[str, Any]],
    paths: dict[str, str],
    truths: Truths,
) -> dict[str, Any]:
    """Counts of cells passing each step, cumulatively, for one paper, and under "losses" how many
    scored cells each step lost with examples (truth and what the run wrote) to read the cause from."""
    score = legacy.module("score")
    tau = json.loads((legacy.KB / "gold/scorer-threshold.json").read_text())["tau"]
    ours = {f["sha256"]: f["path"] for f in extractor().paper_files(work.model_dump())}
    preds = remap([r.model_dump() for r in extraction.records], ours, paths)
    matched = {
        m["cell_id"]: m["pred_id"]
        for m in score.score_paper(gold_rows, items, preds, tau)["matches"]
        if m["slot"] in ("point", "stored")
    }
    by_pred = {r["pred_id"]: r for r in preds}
    records = [r.model_dump() for r in batch.records]
    results = {r["attributes"].get("extraction_id"): r for r in records if r["kind"] == "result"}
    made = {r["id"] for r in records if r["kind"] != "result"}
    view = copy.copy(store)
    view.records = {**store.records, **{r["id"]: r for r in records if r["kind"] != "result"}}
    counts = dict.fromkeys(COUNTS, 0)
    losses: dict[str, Any] = {}
    for cell in primary(gold_rows):
        truth = truths.get(cell["cell_id"])
        if truth is not None and truth.get("direction") not in DIRECTED:
            counts["undirected"] += 1
            truth = None
        counts["all_cells"] += 1
        counts["cells"] += truth is not None
        pred = matched.get(cell["cell_id"])
        if pred is None:
            continue
        counts["all_extracted"] += 1
        counts["extracted"] += truth is not None
        result = results.get(pred)
        if result is None:
            continue
        counts["all_recorded"] += 1
        if truth is None:
            continue
        counts["recorded"] += 1
        evaluation = view.link(result, "evaluation")
        system = view.link(evaluation, "system") if evaluation else None
        metric = (result.get("attributes") or {}).get("metric")
        written = by_pred.get(pred) or {}
        seen = {
            "cell": cell["cell_id"],
            "value": written.get("value"),
            "labels": (written.get("labels") or [])[:8],
            "table": " ".join(filter(None, [written.get("table_ref"), written.get("context")]))[:120],
            "truth_system": truth.get("system"),
            "truth_status": truth.get("status"),
            "truth_metric": truth.get("metric"),
            "got_system": (system or {}).get("id"),
            "got_system_name": (system or {}).get("name"),
            "got_metric": metric,
        }
        if not linked(view, system, truth, made):
            lose(losses, "linked", seen)
            continue
        counts["linked"] += 1
        if metric != truth.get("metric") and metric not in (truth.get("metric_close") or []):
            lose(losses, "metric", seen)
            continue
        counts["metric"] += 1
        check = ready(view, [result])
        if check.get("ready"):
            counts["ready"] += 1
        else:
            lose(losses, "ready", {**seen, "lacking": [f for f, n in (check.get("lacking") or {}).items() if n]})
    counts["losses"] = losses  # type: ignore[assignment]
    return counts


LOSSES_KEPT = 25  # examples kept per paper and step; the counts are complete


def lose(losses: dict[str, Any], step: str, seen: dict[str, Any]) -> None:
    """Note one cell lost at `step`: every cell is counted, the first LOSSES_KEPT are kept as examples."""
    entry = losses.setdefault(step, {"n": 0, "examples": []})
    entry["n"] += 1
    if len(entry["examples"]) < LOSSES_KEPT:
        entry["examples"].append(seen)


@cache
def current_store() -> Any:  # pragma: no cover - reads the whole store; tests pass their own
    return legacy.module("link_store").Store()


@cache
def support_of(store: Any) -> Any:  # pragma: no cover - the real store; tests pass their own truths
    return legacy.module("link_benchmark").known_elsewhere(store, store.reach())


def store_truths(store: Any, rows: list[dict[str, Any]], paper: str) -> Truths:  # pragma: no cover - as above
    return legacy.module("link_benchmark").cell_truth(store, rows, paper, support_of(store))


def share(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def summarise(per_paper: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Shares per step, over all cells and averaged per paper."""
    total = {k: sum(c.get(k, 0) for c in per_paper.values()) for k in COUNTS}
    out: dict[str, Any] = {
        "papers": len(per_paper),
        **total,
        "not_in_store": total["all_cells"] - total["cells"] - total["undirected"],
    }
    for step in STEPS:
        out[f"{step}_share"] = share(total[step], total["cells"])
        shares = [c[step] / c["cells"] for c in per_paper.values() if c.get("cells")]
        out[f"{step}_per_paper"] = round(sum(shares) / len(shares), 4) if shares else None
    out["all_extracted_share"] = share(total["all_extracted"], total["all_cells"])
    out["all_recorded_share"] = share(total["all_recorded"], total["all_cells"])
    out["e2e"] = out["ready_share"]
    out["per_paper"] = per_paper
    return out


def score(
    works: list[Work],
    outputs: Callable[[str, Work], Any],
    ready: Callable[[Any, list[dict[str, Any]]], dict[str, Any]] | None = None,
    store: Any = None,
    gold_dir: Path = GOLD,
    truths: Callable[[Any, list[dict[str, Any]], str], Truths] = store_truths,
) -> dict[str, Any] | None:
    """The end-to-end score over the dev gold papers among `works` that have extract and records outputs.

    `outputs(stage, work)` gives the stored outputs. None when no gold paper has both.
    """
    papers = gold_papers(gold_dir)
    ledger = legacy.module("ledger")
    per_paper: dict[str, dict[str, Any]] = {}
    for work in works:
        paper = papers.get(work.work_id.lower())
        extraction, batch = outputs("extract", work), outputs("records", work)
        if not paper or extraction is None or batch is None:
            continue
        if ready is None:  # pragma: no cover - the real check
            ready = legacy.file("compare/compare.py", "kb_compare").ready
        store = store if store is not None else current_store()
        gold_rows, items = ledger.load_gold(gold_dir / paper)
        source = json.loads((gold_dir / paper / "metadata.json").read_text())["source_id"]
        key = store.paper_of.get(source, source)
        per_paper[work.work_id] = trace_paper(
            work, extraction, batch, gold_rows, items, store, ready, gold_paths(paper), truths(store, gold_rows, key)
        )
    return summarise(per_paper) if per_paper else None

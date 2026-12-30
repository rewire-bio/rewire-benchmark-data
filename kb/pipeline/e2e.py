"""The end-to-end score: how many gold result cells come out of the whole pipeline right.

For each dev gold paper a run took to the records stage, every gold cell of a primary category
(kb/gold/SCORER.md: result, rank, change or difference, derived aggregate, qualitative result) is
traced through the stages:

    extracted   a value the extractor read is matched to the cell by the gold scorer
    recorded    that value became a result record (attributes.extraction_id), or was folded as a
                second reading of the same value into one that did
    linked      the record's evaluation names the right system: the one the current store gives
                the cell (kb/linking/link_benchmark.py cell_truth), or, when only this paper
                supports that system, a new system the writer made, named for it. Where the
                store's record is coarser than the table or names something the table does not
                print (one record for a paper's three classifiers, the harness for a table of
                models), the system the gold says the cell prints counts too (`as_printed`)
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

A measurement a paper prints twice, in a figure and in a table or the text, is two gold cells and
one result:
`twins` counts it once, by the copy that got furthest. The measure counts too when it is the one
the gold says the cell prints (`as_measured`), and a result right up to the last step that is not
compared by design is set aside, out of the cells scored (`set_aside`).

Three scorings are reported side by side: `PIPELINE_SCORE_STORE_GRAIN=1` is the original (store
system and measure only, every copy counted); `PIPELINE_SCORE_STORE_MEASURE=1` adds the system
rules and the twins; the default adds the measure rule and the setting aside.
"""

from __future__ import annotations

import copy
import difflib
import json
import os
import re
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
COUNTS = (
    "cells", *STEPS, "undirected", "all_cells", "all_extracted", "all_recorded", "printed_twice", "set_aside"
)  # fmt: skip

# cell id -> {"system": canonical id, "status": "existing" | "new", and when the store's results
# there agree: "metric", "direction", "unit"}
Truths = dict[str, dict[str, Any]]


def primary(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The gold cells that are scored. A cell the gold leaves unresolved is not: the gold scorer
    never scores a match to one (kb/gold/SCORER.md), and a figure the gold holds twice, once
    resolved and once not, would otherwise count the unresolved copy as not extracted."""
    kept = legacy.module("score").PRIMARY
    return [r for r in rows if r.get("category") in kept and not r.get("unresolved")]


def store_grain() -> bool:
    return os.environ.get("PIPELINE_SCORE_STORE_GRAIN", "").lower() in ("1", "on", "true")


def store_measure() -> bool:
    """Whether the measure is scored against the store's concept only, and results set aside as
    not comparable count as lost: the scoring before `as_measured`."""
    return store_grain() or os.environ.get("PIPELINE_SCORE_STORE_MEASURE", "").lower() in ("1", "on", "true")


def as_measured(metric: str | None, cell: dict[str, Any], concept: Callable[[str], set[str]] | None) -> bool:
    """Whether the written metric is the measure the gold says the cell prints: the concept the gold
    gives it, or a concept the vocabulary finds named in the gold's printed name of it (`measures`). The store's concept
    can be a reading of the paper (recall, for what the paper prints as per-class accuracy)."""
    sem = cell.get("semantic") or {}
    if not metric or store_measure():
        return False
    printed = sem.get("metric_printed") or ""
    return metric == sem.get("metric_concept") or bool(concept and printed.strip() and metric in concept(printed))


def names_of(record: dict[str, Any]) -> list[str]:
    a = record.get("attributes") or {}
    names = [record.get("name"), a.get("reported_name"), a.get("reported_configuration"), *(a.get("aliases") or [])]
    return [n for n in names if n]


def as_printed(view: Any, target: dict[str, Any], truth: dict[str, Any], printed: str | None) -> bool:
    """Whether the written system is the one the gold says the cell prints, where the store's
    record for the cell goes by no such name: word for word one of the written record's names.
    Where the store's record is named as printed, only that record (or a new one for it) is right."""
    tokens = legacy.module("link_store").tokens
    want = set(tokens(printed or ""))
    if not want or store_grain():
        return False

    def named(record: dict[str, Any]) -> bool:
        return any(set(tokens(n)) == want for n in names_of(record))

    return not named(view.records.get(truth["system"]) or {}) and named(target)


def linked(
    view: Any, target: dict[str, Any] | None, truth: dict[str, Any], made: set[str], printed: str | None = None
) -> bool:
    """Whether the system record a result's evaluation links to is the right one for the cell."""
    if target is None:
        return False
    if as_printed(view, target, truth, printed):
        return True
    if truth["status"] == "new":
        parents = [link["target_id"] for link in target.get("links") or [] if link["relation"] == "configuration_of"]
        if target["id"] not in made:
            return False
        if all(p in made for p in parents):
            return names_agree(view, [target, *(view.records.get(p) or {} for p in parents)], truth["system"])
        # A new system hung under a record the store already holds ("VarNet-T" under VarNet) is the
        # new system when its own name says so and the store's name for it holds the family's:
        # "Protenix (Glide_SP)" under Protenix is not Glide. The family's name alone does not count.
        squash = legacy.module("link_benchmark").squash
        wanted = [squash(n) for n in names_of(view.records.get(truth["system"]) or {})]
        family = [squash(n) for p in parents for n in names_of(view.records.get(p) or {})]
        return any(f and f in w for f in family for w in wanted) and names_agree(view, [target], truth["system"])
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
        return False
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
    concept: Callable[[str], set[str]] | None = None,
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
    if not store_grain():
        # a value read twice (the figure's copy and the table's) is one result: the copy the writer
        # folded away is recorded by the result that stands for it
        by_id = {r["id"]: r for r in results.values()}
        for fate in batch.fates:
            if fate.get("fate") == "duplicate" and fate.get("result") in by_id:
                results.setdefault(fate["pred_id"], by_id[fate["result"]])
    made = {r["id"] for r in records if r["kind"] != "result"}
    view = copy.copy(store)
    view.records = {**store.records, **{r["id"]: r for r in records if r["kind"] != "result"}}
    traced = []
    for cell in primary(gold_rows):
        truth = truths.get(cell["cell_id"])
        undirected = truth is not None and truth.get("direction") not in DIRECTED
        entry: dict[str, Any] = {"cell": cell, "scored": truth is not None and not undirected, "undirected": undirected}
        entry.update(reached=0, passed=0, lost=None)
        traced.append(entry)
        pred = matched.get(cell["cell_id"])
        if pred is None:
            continue
        entry["reached"] = entry["passed"] = 1
        result = results.get(pred)
        if result is None:
            continue
        entry["reached"] = entry["passed"] = 2
        if truth is None or undirected:
            continue
        evaluation = view.link(result, "evaluation")
        system = view.link(evaluation, "system") if evaluation else None
        metric = (result.get("attributes") or {}).get("metric")
        written = by_pred.get(pred) or {}
        printed = (cell.get("semantic") or {}).get("system_printed")
        seen = {
            "cell": cell["cell_id"],
            "value": written.get("value"),
            "labels": (written.get("labels") or [])[:8],
            "table": " ".join(filter(None, [written.get("table_ref"), written.get("context")]))[:120],
            "truth_system": truth.get("system"),
            "truth_status": truth.get("status"),
            "truth_metric": truth.get("metric"),
            "printed_system": printed,
            "got_system": (system or {}).get("id"),
            "got_system_name": (system or {}).get("name"),
            "got_metric": metric,
        }
        if not linked(view, system, truth, made, printed):
            entry["lost"] = ("linked", seen)
            continue
        entry["passed"] = 3
        stored = metric == truth.get("metric") or metric in (truth.get("metric_close") or [])
        if not stored and not as_measured(metric, cell, concept):
            entry["lost"] = ("metric", seen)
            continue
        entry["passed"] = 4
        check = ready(view, [result])
        if check.get("ready"):
            entry["passed"] = 5
        else:
            lacking = [f for f, n in (check.get("lacking") or {}).items() if n]
            entry["lost"] = ("ready", {**seen, "lacking": lacking})
            # Right so far and lacking nothing: a measure that is not compared by design (a count
            # of outcomes has no better direction). Neither a loss nor a success.
            entry["aside"] = not lacking and not store_measure()
    counts = dict.fromkeys(COUNTS, 0)
    losses: dict[str, Any] = {}
    kept = traced if store_grain() else twins(traced)
    # Track extraction recall before cross-kind twin collapsing so missed figure/text copies stay visible.
    counts["all_cells"] = len(traced)
    counts["all_extracted"] = sum(entry["reached"] >= 1 for entry in traced)
    counts["all_recorded"] = sum(entry["reached"] >= 2 for entry in traced)
    for entry in kept:
        counts["undirected"] += entry["undirected"]
        if not entry["scored"]:
            continue
        if entry.get("aside"):
            counts["set_aside"] += 1
        counts["cells"] += 1
        for depth, step in enumerate(STEPS, start=1):
            counts[step] += entry["passed"] >= depth
        if entry["lost"]:
            lose(losses, *entry["lost"])
    counts["printed_twice"] = len(traced) - len(kept)
    counts["losses"] = losses  # type: ignore[assignment]
    return counts


def kind_of(cell: dict[str, Any]) -> str:
    return str(cell.get("kind") or (cell.get("locator") or {}).get("kind") or "")


def twins(traced: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The traced cells with a measurement the paper prints twice counted once. Cells are one
    measurement when the gold gives them the same printed value, system, data and metric and each
    is printed in another kind of place (a figure, a table of the article, a sheet, the text). Two
    sheets or two tables that print the same value under the same names are often two measurements
    (the SNV sheet and the indel sheet), so a group with two copies of one kind is left as it is.
    Of the copies the one kept is a scored one, then the one that got furthest."""
    legacy_squash = legacy.module("link_benchmark").squash
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for entry in traced:
        cell = entry["cell"]
        sem = cell.get("semantic") or {}
        system = legacy_squash(sem.get("system_printed") or "")
        measure = sem.get("metric_concept") or legacy_squash(sem.get("metric_printed") or "")
        key = (
            str(cell.get("printed_value", "")).strip(),
            system,
            legacy_squash(sem.get("dataset_printed") or ""),
            measure,
        )
        groups.setdefault(key if system and key[0] else (id(entry),), []).append(entry)
    dropped: set[int] = set()
    for group in groups.values():
        if len(group) > 1 and len({kind_of(e["cell"]) for e in group}) == len(group):
            best = max(group, key=lambda e: (e["scored"], e["passed"], e["reached"]))
            dropped.update(id(e) for e in group if e is not best)
    return [e for e in traced if id(e) not in dropped]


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


def measures(vocab: Any, printed: str) -> set[str]:
    """The metric concepts a printed name of a measure names. The gold prints the header as the
    paper has it, so the name comes with a qualifier ("Accuracy at | 50% Pairs", "L2 AUROC"), in a
    sentence ("Pearson Correlations of ... estimates by method") or misspelt as the sheet has it
    ("accurracy"): the concept of the whole name, and of every vocabulary label that stands in it
    as words, with a word one slip away from a label read as that label and a plural as its singular."""
    labels = [label for label in vocab.metrics if " " not in label and len(label) >= 6]
    words = []
    for word in re.findall(r"[^\W_]+|[\W_]+", printed):
        near = difflib.get_close_matches(word.casefold(), labels, n=1, cutoff=0.9) if len(word) >= 6 else []
        words.append(near[0] if near and word.casefold() not in vocab.metrics else word)
    spelt = "".join(words)
    single = re.sub(r"\b(\w{4,}[^\Ws])s\b", r"\1", spelt)  # "F1 scores", "Pearson correlations"
    whole = vocab.heading(printed)
    if whole:
        return {whole}
    found = {*vocab.caption_metrics(spelt).values(), *vocab.caption_metrics(single).values()}
    return found if len(found) == 1 else set()


@cache
def printed_measure() -> Callable[[str], set[str]]:  # pragma: no cover - loads the vocabulary; tests pass their own
    vocab = legacy.file("intake/records.py", "kb_intake_records").Vocab()
    return lambda printed: measures(vocab, printed)


def share(n: int, d: int) -> float | None:
    return round(n / d, 4) if d else None


def summarise(per_paper: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """Shares per step, over all cells and averaged per paper."""
    total = {k: sum(c.get(k, 0) for c in per_paper.values()) for k in COUNTS}
    out: dict[str, Any] = {
        "papers": len(per_paper),
        **total,
        "not_in_store": total["all_cells"] - total["printed_twice"] - total["cells"] - total["undirected"],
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
    concept: Callable[[str], set[str]] | None = None,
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
            work, extraction, batch, gold_rows, items, store, ready, gold_paths(paper), truths(store, gold_rows, key),
            concept if concept is not None else printed_measure(),
        )  # fmt: skip
    return summarise(per_paper) if per_paper else None

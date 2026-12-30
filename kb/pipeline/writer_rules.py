"""The record writer's own rules scored on a dev gold paper, with no model call.

The records stage asks models (which labels name a new system, which metric a heading names), so a
change to the writer's rules can only be scored end to end once those questions are answered. This
score leaves the models out: the writer builds the paper's records from the extraction with the
`ranked` matcher, no new systems and its rule for metrics, and kb/intake/eval.py compares the system
label and metric of each written result with what the gold prints for the cell.

    system_named      of the written results whose cell prints a system, the share whose system
                      label is that name or holds it as whole words
    system_agreement  the same, with the label equal to the printed name
    metric_agreement  of those whose printed metric names a vocabulary concept, the share given it
    written           of the gold result cells the extractor found, the share written

The link stage reports these for dev gold papers as `writer_*`, so they are measured on every run,
including runs where the records stage stops for want of API credit, and lists the writer's
commonest wrong answers in its notes.
"""

from __future__ import annotations

import json
from typing import Any

from kb.pipeline import legacy
from kb.pipeline.contracts import Extraction, Work

MEASURES = ("written", "system_named", "system_agreement", "metric_agreement")
KEPT = 8  # wrong answers listed per paper in the stage notes


def score(
    work: Work, extraction: Extraction, cat: Any, document: Any = None
) -> dict[str, float | int | None]:  # pragma: no cover
    """The writer's rules on one dev gold paper ({} for any other paper). Reads the real gold and writer."""
    from kb.pipeline import headings
    from kb.pipeline.stages.extract import GOLD, extractor, gold_papers, gold_paths, remap

    if document is not None:
        extraction = headings.told_apart(extraction, document)

    paper = gold_papers().get(work.work_id.lower())
    if not paper:
        return {}
    folder = GOLD / paper
    meta = json.loads((folder / "metadata.json").read_text())
    gold = [json.loads(x) for x in (folder / "gold.jsonl").read_text().splitlines() if x.strip()]
    ev = legacy.file("intake/eval.py", "kb_intake_eval")
    items = legacy.module("score").load_items(folder / "items.json")
    ours = {f["sha256"]: f["path"] for f in extractor().paper_files(work.model_dump())}
    preds = remap([r.model_dump() for r in extraction.records], ours, gold_paths(paper))
    w = legacy.file("intake/records.py", "kb_intake_records")
    vocab = w.Vocab()
    doc = {"work_id": work.work_id, "extractor_version": extraction.extractor_version, "records": preds}
    built = w.build(
        doc,
        meta["source_id"],
        work.title,
        cat,
        legacy.module("link_match").MATCHERS["ranked"],
        vocab,
        decide=legacy.module("link_match").decisions,
    )
    misses: list[dict] = []
    counts = ev.score_paper(gold, items, preds, built, vocab, misses=misses)
    shares = ev.shares(counts)
    return {
        "writer_gold_results": counts["gold_results"],
        "writer_system_judged": counts["system_judged"],
        **{f"writer_{m}": shares[m] for m in MEASURES},
        "notes": commonest(misses),
    }


def commonest(misses: list[dict], kept: int = KEPT) -> list[str]:
    """The writer's commonest wrong answers, one line each with how many cells it cost:
    'writer metric x40: "Frac. hits (%)" written proportion, gold recall'."""
    tally: dict[tuple[str, str, str, str], int] = {}
    seen: dict[tuple[str, str, str, str], list[str]] = {}
    for m in misses:
        key = (m["what"], m["printed"], m["written"] or "(none)", m["gold"])
        tally[key] = tally.get(key, 0) + 1
        seen.setdefault(key, m.get("labels") or [])
    top = sorted(tally.items(), key=lambda kv: (-kv[1], kv[0]))[:kept]
    return [
        (
            f'writer {what} x{n}: "{printed}" written {written}'
            + (f", gold {gold}" if what == "metric" else "")
            + (f"; labels {' | '.join(seen[key])}"[:200] if seen[key] else "")
        )
        for key, n in top
        for what, printed, written, gold in [key]
    ]

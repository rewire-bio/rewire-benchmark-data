"""Stage mentions: the names a paper prints, and where.

Input: the structured document. Output: one row per mention (kb/pipeline/mentions.py): record names
matched in prose, captions and table labels, the abbreviations the paper defines, and, when a
tagger is named, typed spans it marks in prose and captions. The stage names no record for a value
and changes nothing; its rows are hints for the stages that do.

Free and model-free unless PIPELINE_TAGGER=gliner:<model id> names a span tagger. The tagger runs
on this machine and needs the `gliner` package, which the project does not install.

Eval, free: mentions by source, the distinct records and tagged names found, and the share of the
tagger's body spans that fall in reference lists.
"""

from __future__ import annotations

import functools
import hashlib
import json
import os
import threading
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import mentions
from kb.pipeline.contracts import EvalResult, Mentions, Structured, Work
from kb.pipeline.stage import ROOT, Context, Stage

ENV = "PIPELINE_TAGGER"
LIBRARIES = ("gliner",)
RECORD_FILES = ("models", "methods", "baselines", "pipelines", "datasets", "benchmarks")
THRESHOLD = 0.5
# What the tagger is asked for, and the kind each answer counts as.
LABELS = {
    "machine learning model": "system",
    "computational method or software tool": "system",
    "dataset": "dataset",
    "benchmark": "benchmark",
    "evaluation metric": "metric",
    "prediction task": "task",
}


def chosen(environ: dict[str, str] | None = None) -> tuple[str, str] | None:
    """The span tagger, from PIPELINE_TAGGER=<library>:<model>; None when unset."""
    value = ((os.environ if environ is None else environ).get(ENV) or "").strip()
    if not value:
        return None
    library, _, model = value.partition(":")
    if library not in LIBRARIES or not model:
        raise ValueError(f"{ENV} must be <library>:<model> with library one of {LIBRARIES}, not {value!r}")
    return library, model


@functools.cache
def record_names() -> mentions.Names:  # pragma: no cover - reads the whole store; tests pass their own
    records = []
    for name in RECORD_FILES:
        with (ROOT / f"data/entities/{name}.jsonl").open() as lines:
            records += [json.loads(line) for line in lines if line.strip()]
    return mentions.names(records, mentions.metric_labels((ROOT / "data/vocab/metric.ttl").read_text()))


def names_hash(found: mentions.Names) -> str:
    listed = sorted((key, record, kind, name) for key, held in found.items() for (record, kind), name in held.items())
    return hashlib.sha256(json.dumps(listed).encode()).hexdigest()[:12]


LOADING = threading.Lock()


def gliner(model_id: str) -> mentions.Tagger:  # pragma: no cover - loads model weights
    """The tagger, loaded once for the run. Papers run in threads and share it, one call at a time."""
    with LOADING:  # the first papers of a run ask at the same moment
        return _gliner(model_id)


@functools.cache
def _gliner(model_id: str) -> mentions.Tagger:  # pragma: no cover - loads model weights
    from gliner import GLiNER  # type: ignore[import-not-found]

    model = GLiNER.from_pretrained(model_id)
    one_at_a_time = threading.Lock()

    def tag(texts: list[str]) -> list[list[tuple[int, int, str, float]]]:
        with one_at_a_time:
            found = model.inference(texts, list(LABELS), threshold=THRESHOLD)
        return [[(e["start"], e["end"], LABELS[e["label"]], float(e["score"])) for e in spans] for spans in found]

    return tag


class MentionsStage(Stage):
    name = "mentions"
    folder = "mentions"
    output = Mentions
    needs = ("structure",)

    def settings(self) -> dict[str, Any]:
        tagger = chosen()
        return {"tagger": ":".join(tagger), "labels": LABELS, "threshold": THRESHOLD} if tagger else {}

    def code_files(self) -> list[Path]:
        return [Path(__file__), Path(mentions.__file__)]

    def of_work(self, work: Work) -> Any:
        # The record names are read from the store, not from a stage, so they are part of the key.
        return {"names": names_hash(record_names())}

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Mentions:
        structured = inputs["structure"]
        assert isinstance(structured, Structured)
        found = ctx.settings.get("mention_names", record_names)()
        tagger = chosen()
        tag = ctx.settings.get("tagger", gliner)(tagger[1]) if tagger else None
        return Mentions(
            work_id=work.work_id,
            tagger=":".join(tagger) if tagger else "",
            names=names_hash(found),
            untagged=mentions.untagged(structured.document) if tag else 0,
            mentions=mentions.find(structured.document, found, tag),
        )

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Mentions)
        rows = output.mentions
        tagged = [m for m in rows if m.by == "tagger"]
        printed = [m for m in rows if m.role != "references"]
        metrics: dict[str, float | int | None] = {
            "record_mentions": sum(m.by == "record" for m in rows),
            "records_printed": len({r for m in printed if m.by == "record" for r in m.records}),
            "abbreviations": len({(m.text, m.long) for m in rows if m.by == "abbreviation"}),
            "tagger_mentions": len(tagged) if output.tagger else None,
            "tagged_names": len({mentions.squash(m.text) for m in tagged if m.role != "references"})
            if output.tagger
            else None,
            "tagger_in_references_share": (
                round(sum(m.role == "references" for m in tagged) / len(tagged), 4) if tagged else None
            ),
        }
        return EvalResult(status="measured", metrics=metrics)

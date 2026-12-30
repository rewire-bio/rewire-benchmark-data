"""Stage extract: every printed value in the paper, read by the pinned extractor (kb/extractor/run.py).

Input: the archived paper and its source store. Output: the extractor's document, with the address
of each value in the store (`printed_at`): the extractor says which file and cell, or which
sentence, and `structure.locate` finds the same text there or refuses. A value with no address is
counted by reason in the eval's notes, never dropped. Version: the extractor's own version
(a fingerprint of its code, prompts, model and settings). A document the bucket runner already
stored at `derived/extractions/<version>/` is adopted when it was read from the paper's current
files, so the pipeline does not pay twice for the same paper.

Paid: model calls are made through the extractor's answer cache, inside what is left of the run's
cap. Stored answers replay for free.

Eval, free: shape checks for every paper (values with a file, with labels, with an address, by
kind). For a paper in
the dev gold, recall, precision and F1 on its primary gold cells with the gold scorer
(kb/gold/SCORER.md), the same measure as the extraction ledger.
"""

from __future__ import annotations

import json
import os
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import legacy
from kb.pipeline.contracts import EvalResult, ExtractedValue, Extraction, Structured, Work
from kb.pipeline.stage import Context, Skip, Stage, Stop, out_of_credit
from kb.pipeline.structure.locate import Found, Locator
from kb.pipeline.structure.model import Document

# The gold the stages are scored against: the dev gold in the repository, or another folder of the
# same layout named by PIPELINE_GOLD_DIR, with its file map in PIPELINE_GOLD_SOURCES. Held-back gold
# is scored that way, from outside the repository; only its total is reported (kb/gold/README.md).
GOLD = Path(os.environ.get("PIPELINE_GOLD_DIR") or legacy.KB / "gold/dev")
DEV_SOURCES = Path(os.environ.get("PIPELINE_GOLD_SOURCES") or legacy.KB / "experiments/dev-sources.json")


def extractor():
    return legacy.file("extractor/run.py", "kb_extractor_run")


@cache
def gold_papers(gold_dir: Path = GOLD) -> dict[str, str]:
    """Work id (lower case) to dev gold paper id. An arXiv DOI (10.48550/arXiv.X) is the work arxiv:X."""
    out = {}
    for meta in sorted(gold_dir.glob("*/metadata.json")):
        doc = json.loads(meta.read_text())
        doi = (doc.get("doi") or "").lower()
        if doi.startswith("10.48550/arxiv."):
            out[f"arxiv:{doi.removeprefix('10.48550/arxiv.')}"] = doc["paper_id"]
        elif doi:
            out[f"doi:{doi}"] = doc["paper_id"]
    return out


def gold_paths(paper: str, sources: Path = DEV_SOURCES) -> dict[str, str]:
    """sha256 to the path the gold gives that file."""
    files = json.loads(sources.read_text()).get(paper, {}).get("files", [])
    return {f["sha256"]: f["path"] for f in files}


def remap(records: list[dict[str, Any]], ours: dict[str, str], theirs: dict[str, str]) -> list[dict[str, Any]]:
    """Rewrite each value's file from the extractor's folder layout to the gold's, by file hash.

    `ours` and `theirs` map sha256 to a path; a path ending in / is an unpacked zip.
    """
    moves = [(ours[s], theirs[s]) for s in ours if s in theirs]
    moves.sort(key=lambda m: -len(m[0]))

    def moved(path: str) -> str:
        for a, b in moves:
            if path == a or (a.endswith("/") and path.startswith(a)):
                return b + path[len(a) :]
        return path

    out = []
    for rec in records:
        new = {**rec, "file": moved(rec.get("file") or "") or rec.get("file")}
        ref = rec.get("table_ref")
        if ref and rec.get("file") and ref.startswith(rec["file"]):
            # The scorer finds a table by its reference, which starts with the file's path.
            new["table_ref"] = new["file"] + ref[len(rec["file"]) :]
        out.append(new)
    return out


def place_of(path: str, placed: list[dict[str, Any]]) -> tuple[str | None, str | None, str]:
    """The archived file a value's path is in: its sha256, the member inside it when the file is an
    archive (its path in the extractor's folder ends in /), and why not when there is none."""
    for f in sorted(placed, key=lambda f: -len(f["path"])):
        inside = f["path"].endswith("/") and path.startswith(f["path"])
        if path == f["path"] or inside:
            if "origin" in f:
                return None, None, "read from a code repository, which is not archived"
            return f["sha256"], path[len(f["path"]) :] if inside else None, ""
    return None, None, "the value names no file of the paper"


def located(record: ExtractedValue, locator: Locator, placed: list[dict[str, Any]]) -> Found:
    if record.kind == "figure":
        return locator.figure(getattr(record, "figure_id", None), getattr(record, "caption", None))
    sha, member, why = place_of(record.file or "", placed)
    if sha is None:
        return None, why
    if record.kind == "text":
        return locator.sentence(sha, record.value, getattr(record, "context", None) or "", member=member)
    ref, file = record.table_ref or "", record.file or ""
    sheet = ref[len(file) + 1 :] if ref.startswith(file + "!") else None
    return locator.cell(sha, record.value, member=member, sheet=sheet, at=record.address, labels=record.labels)


def addressed(doc: Extraction, document: Document, placed: list[dict[str, Any]]) -> Extraction:
    """The document with `printed_at` on every value the store prints at the place the extractor
    gave, and the count of the others by reason in `not_addressed`."""
    locator, records, missed = Locator(document), [], {}
    for record in doc.records:
        found, why = located(record, locator, placed)
        if found is None:
            missed[why] = missed.get(why, 0) + 1
        records.append(record.model_copy(update={"printed_at": found}))
    return doc.model_copy(update={"records": records, "not_addressed": dict(sorted(missed.items()))})


def shape(doc: Extraction) -> dict[str, float | int | None]:
    n = len(doc.records)
    kinds: dict[str, int] = {}
    for r in doc.records:
        kinds[r.kind] = kinds.get(r.kind, 0) + 1
    return {
        "values": n,
        "with_file": round(sum(bool(r.file) for r in doc.records) / n, 4) if n else None,
        "with_labels": round(sum(bool(r.labels) for r in doc.records) / n, 4) if n else None,
        "with_address": round(sum(r.printed_at is not None for r in doc.records) / n, 4) if n else None,
        **{f"values_{k}": v for k, v in sorted(kinds.items())},
    }


REREAD = "PIPELINE_EXTRACT_REPOS"


def reread(environ: dict[str, str] | None = None) -> bool:
    """Whether a stored extraction that did not read the work's own repositories is made again."""
    return ((os.environ if environ is None else environ).get(REREAD) or "").strip().lower() in ("1", "on", "true")


class ExtractStage(Stage):
    name = "extract"
    folder = "extract"
    adopt_folder = "extractions"  # where extract-bucket.yml stores bare extraction documents
    output = Extraction
    needs = ("archive", "structure")

    def ready(self) -> str | None:
        return None if legacy.exists("extractor/run.py") else "kb/extractor/run.py is missing"

    def version(self) -> str:
        return extractor().version()

    def code_files(self) -> list[Path]:
        return [legacy.KB / "extractor/run.py", Path(__file__)]

    def of_work(self, work: Work) -> Any:
        """The files the extractor reads and the path it gives each: a file list that changes (a zip
        withdrawn, its members in its place) or is laid out another way is another extraction."""
        return [[f["sha256"], f["path"]] for f in extractor().paper_files(work.model_dump())]

    def finish(self, doc: Extraction, work: Work, inputs: dict[str, BaseModel]) -> Extraction:
        store = inputs["structure"]
        assert isinstance(store, Structured)
        placed = getattr(doc, "files", None) or extractor().paper_files(work.model_dump())
        return addressed(doc, store.document, placed)

    def adopt(self, raw: dict[str, Any], work: Work, inputs: dict[str, BaseModel]) -> Extraction | None:
        """A document the bucket runner stored, when it was made from this paper's current files.

        A repository the work's metadata lists as its own and the document did not read is no
        reason to extract the paper again, unless PIPELINE_EXTRACT_REPOS asks for it: the index
        gained those links for 646 works at once (23 Dec 2026), and a paid extraction of each was
        nobody's decision. The metric agent reads the code live either way."""
        ex = extractor()
        if raw.get("extractor_version") != self.version():
            return None
        files = sorted(f["sha256"] for f in ex.paper_files(work.model_dump()))
        if sorted(raw.get("sources") or []) != files:
            return None
        if reread() and not ex.repositories_read(raw, work.model_dump()):
            return None
        return self.finish(Extraction.model_validate(raw), work, inputs)

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Extraction:
        ex = extractor()
        llm = legacy.module("llm")
        make = ctx.settings.get(
            "session",
            lambda cap: llm.Session(
                ctx.settings.get("cache", legacy.KB / "experiments/.cache"), cap, fallback=llm.FALLBACK
            ),
        )
        session = make(ctx.budget.left)
        read = ctx.settings.get("read_object", ex.sources.release_object)
        try:
            get = ctx.settings.get("get", ex.repo.github_get)
            doc = ex.extract(work.model_dump(), ctx.workdir / "extract", session, read, get=get)
        except llm.BudgetExceeded as stop:
            ctx.budget.charge(session.spent)
            raise Stop(str(stop)) from stop
        except Exception as error:
            if not out_of_credit(error):
                raise
            ctx.budget.charge(session.spent)
            raise Stop(f"the API account has no credit left: {error}") from error
        ctx.budget.charge(session.spent)
        if doc is None:
            raise Skip("a file of the paper is not in the object cache")
        return self.finish(Extraction.model_validate(doc), work, inputs)

    def cost(self, output: BaseModel) -> float:
        assert isinstance(output, Extraction)
        return output.cost_usd

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Extraction)
        metrics = shape(output)
        paper = ctx.settings.get("gold_papers", gold_papers)().get(work.work_id.lower())
        missed = [f"no address, {why}: {n}" for why, n in output.not_addressed.items()]
        if not paper:
            notes = ["not a dev gold paper: shape checks only", *missed]
            return EvalResult(status="measured", metrics=metrics, notes=notes)
        ledger = legacy.module("ledger")
        gold_dir = ctx.settings.get("gold_dir", GOLD)
        gold, items = ledger.load_gold(gold_dir / paper)
        tau = json.loads((legacy.KB / "gold/scorer-threshold.json").read_text())["tau"]
        placed = getattr(output, "files", None) or extractor().paper_files(work.model_dump())
        ours = {f["sha256"]: f["path"] for f in placed}
        theirs = ctx.settings.get("gold_paths", gold_paths)(paper)
        # The gold judges only the files it was labelled from; values from any other file (the PDF
        # kept for figures beside an XML article) are neither right nor wrong by it.
        covered = tuple(path for sha, path in ours.items() if sha in theirs)
        judged = [r.model_dump() for r in output.records if (r.file or "").startswith(covered)]
        metrics["values_outside_gold_files"] = len(output.records) - len(judged)
        preds = remap(judged, ours, theirs)
        scores = ledger.paper_scores(gold, items, preds, tau)
        metrics.update(
            {
                "gold_f1": scores["f1_primary"],
                "gold_recall": scores["recall_primary"],
                "gold_precision": scores["precision_primary"],
                "gold_matched": scores["matched_primary"],
            }
        )
        for kind, c in scores["recall_by_kind"].items():
            metrics[f"gold_recall_{kind}"] = round(c["hit"] / c["units"], 4) if c["units"] else None
        bar = ctx.settings.get("extract_f1_bar")
        status = (
            "measured"
            if bar is None or scores["f1_primary"] is None
            else ("pass" if scores["f1_primary"] >= bar else "fail")
        )
        return EvalResult(status=status, metrics=metrics, notes=[f"dev gold paper {paper}", *missed])

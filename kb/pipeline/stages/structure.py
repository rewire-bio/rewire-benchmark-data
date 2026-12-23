"""Stage structure: the paper's archived files read once into the normalised store.

Input: the archive check. Output: the paper's `Document` (kb/pipeline/structure): every table as
cells and every paragraph as a passage, each with an address into the archived file. Later stages
find and cite content through `structure.store.Index` built from this document; none of them parses
a source file.

Markup, spreadsheets, delimited and text files are read exactly and for free. A PDF's tables need a
reader to propose each grid. The environment variable PIPELINE_TABLE_READER names it: a model id
with a pinned price in kb/pipeline/agent/table_reader.py (the model is shown the page image and its
text layer), `ruling-lines` (free, weak), or nothing, the default, which lists PDFs as unread. A
model costs money: it is charged to the run's budget and stops the run at its cap. The reader is a
setting, so each reader's outputs are stored under their own version.

The article's PDF is not read when the article's markup is held, because it prints the same tables.
A paper with no file the store can read still gets a document, empty and with each file listed as
unread, so the stages after it run and report what they could not address.

Eval, free: every address is followed back to the archived bytes once more, and the paper passes
when all of them hold and the store has at least one table or passage.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline.agent import table_reader
from kb.pipeline.contracts import EvalResult, Structured, Work
from kb.pipeline.stage import Context, Stage, Stop
from kb.pipeline.stages.archive import release_object
from kb.pipeline.structure import pdf, store

MARKUP = ("article-xml", "article-html")
MAX_BYTES = 60_000_000
RULES = "ruling-lines"
CACHE = Path(__file__).resolve().parents[2] / "experiments/.cache"  # kept between runs by the workflow


def chosen_reader() -> str:
    name = os.environ.get("PIPELINE_TABLE_READER") or ""
    if name and name != RULES and name not in table_reader.PRICES:
        raise ValueError(
            f"PIPELINE_TABLE_READER must be {RULES} or one of {', '.join(table_reader.PRICES)}, not {name!r}"
        )
    return name


class StructureStage(Stage):
    name = "structure"
    folder = "structure"
    output = Structured
    needs = ("archive",)

    def code_files(self) -> list[Path]:
        package = Path(store.__file__).parent
        return [Path(__file__), Path(table_reader.__file__), *sorted(package.glob("*.py"))]

    def settings(self) -> dict[str, Any]:
        return {"table_reader": chosen_reader()}

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Structured:
        read = ctx.settings.get("read_object", release_object)
        has_markup = any(f.role in MARKUP for f in work.files)
        files, unread = [], {}
        for f in sorted(work.files, key=lambda f: (f.role, f.sha256)):
            data = None if (f.bytes or 0) > MAX_BYTES else read(f.sha256)
            if data is None:
                unread[f"{f.sha256[:12]}:{f.role}"] = (
                    "larger than the limit" if (f.bytes or 0) > MAX_BYTES else "not held"
                )
            elif f.role == "article-pdf" and has_markup:
                unread[f"{f.sha256[:12]}:{f.role}"] = "the article's markup is read instead"
            else:
                files.append((f.sha256, f.role, f.sha256[:12], data))
        name = chosen_reader()
        reader: Any = None
        if name == RULES:
            reader = pdf.ruled
        elif name:
            make = ctx.settings.get("table_reader", lambda cap: table_reader.Reader(CACHE, cap, name))
            reader = make(ctx.budget.left)
            table_reader.warm(reader, files)
        doc = store.build(work.work_id, files, reader, name)
        spent = float(getattr(reader, "spent", 0.0))
        ctx.budget.charge(spent)
        if getattr(reader, "counts", {}).get("over the cap"):
            raise Stop("the spend cap was reached while reading PDF tables")
        doc.unread.update(unread)
        held = {sha: data for sha, _, _, data in files}
        misses = store.check(doc, held.get)
        if misses:
            raise store.Unfaithful(f"{len(misses)} addresses do not resolve: " + "; ".join(misses[:3]))
        return Structured(document=doc, table_reader=name, cost_usd=round(spent, 6))

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Structured)
        doc = output.document
        read = ctx.settings.get("read_object", release_object)
        misses = store.check(doc, read)
        cells = sum(len(t.cells) for t in doc.tables)
        lost = sum(int(v.split(" of ")[0]) for v in doc.unread.values() if "cells not placed" in v)
        pdfs = sum("no table reader was given" in v for v in doc.unread.values())
        notes = [f"{k}: {v}" for k, v in sorted(doc.unread.items())][:12] + misses[:5]
        return EvalResult(
            # a paper with no table at all and a PDF nobody read the tables of is not yet read
            status="pass" if not misses and (doc.tables or (doc.passages and not pdfs)) else "fail",
            metrics={
                "files": len(doc.files),
                "tables": len(doc.tables),
                "cells": cells,
                "passages": len(doc.passages),
                "unread": len(doc.unread),
                "pdfs_without_a_reader": pdfs,
                "pdf_cells_not_placed": lost,
                "addresses": len(store.addresses(doc)) + len(doc.tables),
                "addresses_resolved": round(1 - len(misses) / max(1, len(store.addresses(doc)) + len(doc.tables)), 4),
            },
            notes=notes,
        )

    def cost(self, output: BaseModel) -> float:
        return output.cost_usd if isinstance(output, Structured) else 0.0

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
from kb.pipeline.structure import read as readers

MARKUP = ("article-xml", "article-html")
MAX_BYTES = 60_000_000
RULES = "ruling-lines"
DOCLING = "docling"
CACHE = Path(__file__).resolve().parents[2] / "experiments/.cache"  # kept between runs by the workflow


def chosen_reader() -> str:
    name = os.environ.get("PIPELINE_TABLE_READER") or ""
    if name and name not in (RULES, DOCLING) and not table_reader.priced(name):
        allowed = ", ".join(table_reader.PRICES)
        raise ValueError(f"PIPELINE_TABLE_READER must be {RULES}, {DOCLING}, or one of {allowed}, not {name!r}")
    return name


def read_in_place(work: Work) -> set[str]:
    """The files of a work that are unpacked copies of members the store reads inside their zip.
    Such a member has one address, the zip's sha256 and its path, so the copy is not read again.
    Members of other packed files, of packed files inside a zip, and members too large to be read
    in place are read as the files they are."""
    packed = {f.sha256: f for f in work.files}
    out = set()
    for f in work.files:
        source = getattr(f, "unpacked_from", None) or {}
        zipped = packed.get(source.get("sha256", ""))
        if (zipped is not None and getattr(zipped, "packed_kind", None) == "zip" and "!/" not in source["member"]
                and (zipped.bytes or 0) <= MAX_BYTES and (f.bytes or 0) <= readers.MAX_MEMBER_BYTES):  # fmt: skip
            out.add(f.sha256)
    return out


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
        pictured: list[str] = []
        tables_only: dict[str, set[str]] = {}
        in_place = read_in_place(work)
        for f in sorted(work.files, key=lambda f: (f.role, f.sha256)):
            if f.sha256 in in_place:
                continue  # read as a member of its zip, which is where its address points (rule A26)
            data = None if (f.bytes or 0) > MAX_BYTES else read(f.sha256)
            if data is None:
                unread[f"{f.sha256[:12]}:{f.role}"] = (
                    "larger than the limit" if (f.bytes or 0) > MAX_BYTES else "not held"
                )
            elif f.role == "article-pdf" and has_markup:
                unread[f"{f.sha256[:12]}:{f.role}"] = "the article's markup is read instead"
                tables_only[f.sha256] = set()
            else:
                files.append((f.sha256, f.role, f.sha256[:12], data))
                pictured += readers.pictured_tables(data) if f.role in MARKUP else []
        # Markup can hold a table as a picture: its numbers are only on the PDF's page. The PDF is
        # then read for those tables, and for them alone where each is told by its label.
        names = {pdf.table_name(label) for label in pictured}
        tables_only = {s: names if all(names) else set() for s in tables_only} if pictured else {}
        for f in work.files:
            if f.sha256 in tables_only:
                unread[f"{f.sha256[:12]}:{f.role}"] = (
                    f"read only for the {len(pictured)} tables the markup holds as pictures"
                )
                files.append((f.sha256, f.role, f.sha256[:12], read(f.sha256)))
        name = chosen_reader()
        reader: Any = None
        if name == RULES:
            reader = pdf.ruled
        elif name == DOCLING:
            reader = ctx.settings.get("table_reader", lambda cap: table_reader.Docling())(ctx.budget.left)
        elif name:
            make = ctx.settings.get("table_reader", lambda cap: table_reader.Reader(CACHE, cap, name))
            reader = make(ctx.budget.left)
            table_reader.warm(reader, [f for f in files if not tables_only.get(f[0])])
        doc = store.build(work.work_id, files, reader, name, tables_only)
        spent = float(getattr(reader, "spent", 0.0))
        ctx.budget.charge(spent)
        counts = getattr(reader, "counts", {})
        if counts.get("over the cap"):
            raise Stop("the spend cap was reached while reading PDF tables")
        if counts.get("no answer"):
            raise Stop(f"the table reader gave no answer on {counts['no answer']} page(s)")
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
        misses = store.check(doc, read, ctx.settings.get("moved"))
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

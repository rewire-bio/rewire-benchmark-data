"""Stage rows: a paper's tables written as rows of the tables a schema file declares.

Input: the structured document. Output: one fit per stored table (kb/pipeline/agent/fit.py: whether
it holds records of the schema, and where each field of a record is printed) and the rows those
fits give, every field read from the grid with the address of its cell.

The stage is not in the default list. A run is given it with `--schema <file>` (kb/pipeline/schema.py);
the file's hash is part of the stage's version, so a changed schema is a new version. The agent that
fits is PIPELINE_ROWS=<provider>:<model>; without it the output holds no fit and no row.

Eval, free: tables fitted and how many hold records, rows by schema table, records not written by
reason, rows that lack a required field, fields the reader gave as text and how many of those the
store prints nowhere, and every
address followed back to its stored cell (fail when one does not lead to the cell's text).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import legacy, readings
from kb.pipeline import schema as schema_mod
from kb.pipeline.agent import blocks, fit, harness, prose, step, store_space
from kb.pipeline.contracts import EvalResult, Extraction, Rows, Structured, Work
from kb.pipeline.stage import Context, Stage, Stop

ENV = "PIPELINE_ROWS"
MAX_TABLES = 60  # tables of one paper; the article's own come first
REBUILT = "values:"  # the id of a sheet kb/pipeline/readings.py rebuilt from extracted values begins with this
STORED_SHARE = 0.8  # a rebuilt sheet with this share of its values in stored cells is a stored table read twice


def chosen(environ: dict[str, str] | None = None) -> tuple[str, str] | None:
    """The agent that fits tables to the schema, from PIPELINE_ROWS=<provider>:<model>; None when unset."""
    value = ((os.environ if environ is None else environ).get(ENV) or "").strip()
    if not value:
        return None
    provider, _, model = value.partition(":")
    if provider not in harness.PROVIDERS or not model:
        raise ValueError(f"{ENV} must be <provider>:<model>, not {value!r}")
    return provider, model


class RowsStage(Stage):
    name = "rows"
    folder = "rows"
    output = Rows
    needs = ("structure",)

    def __init__(self, schema_file: Path, figures: bool = False, text: bool = False, earlier: Path | None = None):
        self.schema_file = Path(schema_file)
        self.schema, self.schema_sha256 = schema_mod.load(self.schema_file)
        self.figures = figures
        self.earlier = earlier  # a root whose stored rows of this schema, of other papers, the reader may look at
        self.text = text  # a paper whose tables gave no row is read for records its running text states
        if figures:
            # the values the extraction read from figures and from tables the store holds no cells
            # of; a paper with no extraction is fitted from its stored tables alone
            self.needs = ("structure", "extract")  # type: ignore[misc]
            self.optional = ("extract",)  # type: ignore[misc]

    def settings(self) -> dict[str, Any]:
        agent = chosen()
        return {
            "schema": self.schema_sha256,
            **({"reader": ":".join(agent)} if agent else {}),
            **({"figures": True} if self.figures else {}),
            **({"text": True} if self.text else {}),
            **({"earlier": fit.digest(self.given_earlier(""))} if self.earlier else {}),
        }

    def code_files(self) -> list[Path]:
        files = [Path(__file__), Path(schema_mod.__file__), Path(fit.__file__), fit.PROMPT, Path(blocks.__file__)]
        files += [Path(readings.__file__)] if self.figures else []
        return [*files, Path(prose.__file__), prose.PROMPT] if self.text else files

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Rows:
        structured = inputs["structure"]
        assert isinstance(structured, Structured)
        agent = chosen()
        named = {"work_id": work.work_id, "schema_name": self.schema.name, "schema_sha256": self.schema_sha256}
        if not agent:
            return Rows(**named)
        document = structured.document
        roles = {f.sha256: f.role for f in document.files}
        filled = [t for t in document.tables if any(c.text.strip() for c in t.cells)]
        # sorted keeps the stored order within the article's tables and within the others
        tables = sorted(filled, key=lambda t: not roles.get(t.address.file, "").startswith("article-"))[:MAX_TABLES]
        sheets: list[Any] = list(tables)
        loose: dict[str, dict[tuple[int, int], Any]] = {}
        extraction = inputs.get("extract")
        if isinstance(extraction, Extraction):
            placed = readings.Placed(extraction, document)
            by_id = {r.pred_id: r for r in extraction.records}
            for pred_id, (sheet, r, c) in placed.at.items():
                if sheet.startswith(REBUILT):
                    loose.setdefault(sheet, {})[(r, c)] = by_id[pred_id]
            printed = {fit.flat(c.text) for t in filled for c in t.cells}
            for sheet, values in list(loose.items()):
                if sum(fit.flat(v.value) in printed for v in values.values()) >= STORED_SHARE * len(values):
                    del loose[sheet]
            rebuilt = [s for s in placed.most(len(placed.sheets)) if s.id in loose]
            sheets += rebuilt[: max(MAX_TABLES - len(sheets), 0)]
        if not sheets and not (self.text and document.passages):
            return Rows(**named, reader=":".join(agent))
        cache = ctx.settings.get("agent_cache", legacy.KB / "experiments/.cache/agent")
        runner = ctx.settings.get("agent_runner", step.runner)(*agent, cache, ctx.budget.cap_usd)
        runner.purse = ctx.budget
        stored_where = fit.printed_in(document.tables, document.passages)
        own = {
            s.id: fit.flat(" ".join([s.label, s.caption, *(c for row in s.rows for c in row)]))
            for s in sheets
            if s.id in loose
        }

        def where(text: str, table: str) -> str | None:
            # a rebuilt sheet's own caption and labels are printed too, in the file it was read from
            return table if fit.flat(text) and fit.flat(text) in own.get(table, "") else stored_where(text, table)

        title = work.title or work.work_id
        rows: list[Any] = []
        dropped: dict[str, int] = {}
        try:
            fits = fit.fit_tables(
                title,
                [s if s.id in loose else fit.whole(blocks.Sheet.of(s), document.passages) for s in sheets],
                store_space.space(document),
                runner,
                self.schema,
                self.schema_sha256,
                where,
                self.given_earlier(work.work_id),
            )
            for made, table in zip(fits, sheets, strict=True):
                more, lost = fit.apply(made, table, self.schema, where, loose.get(table.id))
                rows += more
                for reason, n in lost.items():
                    dropped[reason] = dropped.get(reason, 0) + n
            if self.text and not rows and document.passages:
                rows = prose.rows_of(title, document.passages, runner, self.schema, self.schema_sha256)
        except harness.BudgetExceeded as stop:
            raise Stop(str(stop)) from stop
        finally:
            settled = getattr(runner, "settled", 0.0)
            ctx.budget.own(settled)
            ctx.budget.charge(runner.spent - settled)
        return Rows(
            **named, reader=":".join(agent), fits=fits, rows=rows, dropped=dropped, cost_usd=round(runner.spent, 6)
        )

    def given_earlier(self, work_id: str) -> dict[str, dict[str, int]] | None:
        """For each text field of the schema, the values other papers' stored rows hold and in how many papers."""
        if not self.earlier:
            return None
        from kb.pipeline import database

        held: dict[str, dict[str, set[str]]] = {}
        for paper in database.stored_rows(self.earlier, self.schema_sha256):
            for row in paper.rows if paper.work_id != work_id else []:
                for name, value in row.fields.items():
                    if self.schema.tables[row.table].fields[name].type != "number":
                        held.setdefault(f"{row.table}.{name}", {}).setdefault(value.value, set()).add(paper.work_id)
        return {f: {v: len(w) for v, w in sorted(values.items())} for f, values in sorted(held.items())}

    def cost(self, output: BaseModel) -> float:
        return output.cost_usd if isinstance(output, Rows) else 0.0

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Rows)
        structured = inputs["structure"]
        assert isinstance(structured, Structured)
        stored = {
            (c.address.file, c.address.member, c.address.kind, c.address.value): fit.flat(c.text)
            for t in structured.document.tables
            for c in t.cells
        }
        values = [v for r in output.rows for v in r.fields.values()]
        uncelled = [v for v in values if v.origin]
        # an address is astray when it is no stored cell's, or the cell's text is not in the value
        astray = sum(
            stored.get((a.file, a.member, a.kind, a.value), "\x00") not in fit.flat(v.value)
            for v in values
            if not v.origin
            for a in v.printed_at
        )
        unnamed = sum(not v.records for v in uncelled)
        mixed = sum(
            any(v.origin for v in r.fields.values()) and any(not v.origin and v.printed_at for v in r.fields.values())
            for r in output.rows
        )
        given = [v for v in values if v.given]
        silent = sum(not f.regions and f.holds_records is None for f in output.fits)
        metrics: dict[str, float | int | None] = {
            "tables_fitted": len(output.fits),
            "tables_with_records": sum(bool(f.regions) and f.holds_records is not False for f in output.fits),
            "rows": len(output.rows),
            "records_not_written": sum(output.dropped.values()),
            "rows_without_a_required_field": sum(
                any(s.required and f not in r.fields for f, s in self.schema.tables[r.table].fields.items())
                for r in output.rows
            ),
            "rows_with_one_number_of_several": sum(
                sum(s.type == "number" for s in self.schema.tables[r.table].fields.values()) > 1
                and sum(self.schema.tables[r.table].fields[f].type == "number" for f in r.fields) == 1
                for r in output.rows
            ),
            "fields": len(values),
            "fields_given_as_text": len(given),
            "given_text_printed_nowhere": sum(v.quoted_in is None for v in given),
            "addresses_astray": astray,
            "values_not_from_a_cell": len(uncelled),
            "uncelled_without_an_address": sum(not v.printed_at for v in uncelled),
            "uncelled_without_a_record": unnamed,
            "rows_mixing_cells_and_uncelled": mixed,
            "papers_without_an_extraction": int(self.figures and "extract" not in inputs),
            "sessions_without_a_fit": silent,
        }
        if self.text:
            metrics["rows_from_text"] = sum(all(v.given for v in r.fields.values()) for r in output.rows)
        for name in self.schema.tables:
            metrics[f"rows_{name}"] = sum(r.table == name for r in output.rows)
        notes = [f"{k}: {v}" for k, v in sorted(output.dropped.items())]
        if astray:
            notes.append(f"{astray} addresses do not lead to the cell's text")
        if unnamed or mixed:
            notes.append(f"{unnamed} values off a cell name no extraction record; {mixed} rows mix them with cells")
        if self.figures and "extract" not in inputs:
            notes.append("no stored extraction: rows from the stored tables only")
        return EvalResult(status="fail" if astray or unnamed or mixed else "measured", metrics=metrics, notes=notes)

"""Stage read: each table and figure that holds an extracted value is read once, as a whole.

Input: the structured document and the extraction. Output: one reading per table (kb/pipeline/agent/
blocks.py): whether it reports results, and blocks of cells with their category and where their
subject, quantity and conditions are named. The link and records stages apply the readings to the
extracted values (kb/pipeline/readings.py).

The agent that reads is PIPELINE_TABLE_READING=<provider>:<model>, or the metric agent's when that
is unset; PIPELINE_TABLE_READING=off, or a run with no agent, turns the stage off. Off, its output
holds no table and the stages after it run as they did before.

Eval, free: how many tables were read, how many of the extracted table values a block holds, and
how many sessions ended without saying anything.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import headings, legacy, readings
from kb.pipeline.agent import blocks, harness, step, store_space
from kb.pipeline.contracts import EvalResult, Extraction, Reading, Structured, Work
from kb.pipeline.stage import Context, Stage, Stop

ENV = "PIPELINE_TABLE_READING"
OFF = "off"
MAX_TABLES = 80  # tables and figures of one paper; those with most values are read


def chosen(environ: dict[str, str] | None = None) -> tuple[str, str] | None:
    """The agent that reads tables: PIPELINE_TABLE_READING=<provider>:<model>, or `off`. Unset, it
    is the agent that names metrics (PIPELINE_METRIC_AGENT), so a run with agents reads its tables
    and a run without them does not."""
    env = os.environ if environ is None else environ
    value = (env.get(ENV) or env.get(step.ENV) or "").strip()
    if not value or (env.get(ENV) or "").strip().lower() == OFF:
        return None
    provider, _, model = value.partition(":")
    if provider not in harness.PROVIDERS or not model:
        raise ValueError(f"{ENV} must be <provider>:<model> or {OFF}, not {value!r}")
    return provider, model


class ReadStage(Stage):
    name = "read"
    folder = "read"
    output = Reading
    needs = ("extract", "structure")

    def settings(self) -> dict[str, Any]:
        agent = chosen()
        return {"reader": ":".join(agent)} if agent else {}

    def code_files(self) -> list[Path]:
        on = (
            [
                Path(blocks.__file__),
                blocks.PROMPT,
                Path(readings.__file__),
                Path(headings.__file__),
                legacy.KB / "linking/link_metric.py",
            ]
            if chosen()
            else []
        )
        return [Path(__file__), *on]

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Reading:
        agent = chosen()
        extraction, structured = inputs["extract"], inputs["structure"]
        assert isinstance(extraction, Extraction) and isinstance(structured, Structured)
        if not agent:
            return Reading(work_id=work.work_id)
        document = headings.continued(structured.document)
        tables = readings.Placed(extraction, document).most(MAX_TABLES)
        if not tables:
            return Reading(work_id=work.work_id, reader=":".join(agent))
        vocab = ctx.settings.get("vocab") or legacy.file("intake/records.py", "kb_intake_records").Vocab()
        listing, concepts = legacy.module("link_metric").render_vocabulary(vocab)
        cache = ctx.settings.get("agent_cache", legacy.KB / "experiments/.cache/agent")
        runner = ctx.settings.get("agent_runner", step.runner)(*agent, cache, ctx.budget.cap_usd)
        runner.purse = ctx.budget
        try:
            read = blocks.read_tables(
                work.title or work.work_id, tables, store_space.space(document), runner, listing, concepts
            )
        except harness.BudgetExceeded as stop:
            raise Stop(str(stop)) from stop
        finally:
            settled = getattr(runner, "settled", 0.0)
            ctx.budget.own(settled)
            ctx.budget.charge(runner.spent - settled)
        return Reading(work_id=work.work_id, reader=":".join(agent), tables=read, cost_usd=round(runner.spent, 6))

    def cost(self, output: BaseModel) -> float:
        return output.cost_usd if isinstance(output, Reading) else 0.0

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Reading)
        extraction, structured = inputs["extract"], inputs["structure"]
        assert isinstance(extraction, Extraction) and isinstance(structured, Structured)
        applied, left_out = readings.applied(extraction, output, headings.continued(structured.document))
        in_tables = len(readings.Placed(extraction, headings.continued(structured.document)).at)
        covered = sum(readings.told(r) is not None for r in applied.records) + len(left_out)
        silent = sum(not t.blocks and t.reports_results is None for t in output.tables)
        metrics: dict[str, float | int | None] = {
            "tables_read": len(output.tables),
            "blocks": sum(len(t.blocks) for t in output.tables),
            "table_values": in_tables,
            "values_in_a_block": covered,
            "covered_share": round(covered / in_tables, 4) if in_tables and output.reader else None,
            "not_results": len(left_out),
            "sessions_without_a_reading": silent,
        }
        notes = [f"sessions_without_a_reading: {silent}"] if silent else []
        return EvalResult(status="measured", metrics=metrics, notes=notes)

"""Stage cast: the systems a paper evaluates, listed once for the whole paper.

Input: the structured document, the extraction and the table readings. Output: the cast
(kb/pipeline/agent/cast.py): each system with its spellings, whether it is the paper's own, and
what it is. The records stage holds each value against it (`cast.applied`).

PIPELINE_ELSEWHERE=<root> gives the sessions that list systems a lookup into what the stored runs
of other papers under that root made of a name (kb/pipeline/agent/elsewhere.py).

The stage is off unless PIPELINE_CAST=<provider>:<model> names the agent that lists; off, its
output holds no member and the stages after it run as they did before.

Eval, free: how many members were listed, and how many of the extracted values have a label that
names one.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import headings, legacy, readings
from kb.pipeline.agent import cast, elsewhere, harness, step, store_space
from kb.pipeline.contracts import Cast, EvalResult, Extraction, Reading, Structured, Work
from kb.pipeline.stage import Context, Stage, Stop

ENV = "PIPELINE_CAST"
DATA_ENV = "PIPELINE_CAST_DATA"  # set to 1: one more session lists the data the results were measured on


def with_data(environ: dict[str, str] | None = None) -> bool:
    return ((os.environ if environ is None else environ).get(DATA_ENV) or "").strip() not in ("", "0", "off")


def chosen(environ: dict[str, str] | None = None) -> tuple[str, str] | None:
    """The agent that lists the cast, from PIPELINE_CAST=<provider>:<model>; None when unset."""
    value = ((os.environ if environ is None else environ).get(ENV) or "").strip()
    if not value:
        return None
    provider, _, model = value.partition(":")
    if provider not in harness.PROVIDERS or not model:
        raise ValueError(f"{ENV} must be <provider>:<model>, not {value!r}")
    return provider, model


def setting(environ: dict[str, str] | None = None) -> dict[str, str]:
    """The setting a stage that applies the cast carries in its version."""
    agent = chosen(environ)
    return {"cast": ":".join(agent)} if agent else {}


def as_read(inputs: dict[str, BaseModel]) -> Extraction:
    """The extraction as the table readings have it."""
    extraction, structured, reading = inputs["extract"], inputs["structure"], inputs.get("read")
    assert isinstance(extraction, Extraction) and isinstance(structured, Structured)
    if isinstance(reading, Reading):
        return readings.applied(extraction, reading, headings.continued(structured.document))[0]
    return extraction


class CastStage(Stage):
    name = "cast"
    folder = "cast"
    output = Cast
    needs = ("extract", "structure", "read")

    def settings(self) -> dict[str, Any]:
        agent = chosen()
        if not agent:
            return {}
        return {"caster": ":".join(agent), **({"data": True} if with_data() else {}), **elsewhere.setting()}

    def code_files(self) -> list[Path]:
        on = [Path(cast.__file__), cast.PROMPT, Path(readings.__file__), Path(headings.__file__)] if chosen() else []
        looked = [Path(elsewhere.__file__)] if on and elsewhere.root() else []
        return [Path(__file__), *on, *([cast.DATA_PROMPT] if on and with_data() else []), *looked]

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Cast:
        agent = chosen()
        if not agent:
            return Cast(work_id=work.work_id)
        extraction = as_read(inputs)
        structured = inputs["structure"]
        assert isinstance(structured, Structured)
        if not extraction.records:
            return Cast(work_id=work.work_id, caster=":".join(agent))
        cache = ctx.settings.get("agent_cache", legacy.KB / "experiments/.cache/agent")
        runner = ctx.settings.get("agent_runner", step.runner)(*agent, cache, ctx.budget.cap_usd)
        runner.purse = ctx.budget
        try:
            made = cast.cast_of(
                work.work_id,
                work.title or work.work_id,
                extraction,
                store_space.space(headings.continued(structured.document)),
                runner,
                ":".join(agent),
                with_data(),
                ctx.settings.get("elsewhere", elsewhere.stored)(root) if (root := elsewhere.root()) else None,
            )
        except harness.BudgetExceeded as stop:
            raise Stop(str(stop)) from stop
        finally:
            settled = getattr(runner, "settled", 0.0)
            ctx.budget.own(settled)
            ctx.budget.charge(runner.spent - settled)
        return made.model_copy(update={"cost_usd": round(runner.spent, 6)})

    def cost(self, output: BaseModel) -> float:
        return output.cost_usd if isinstance(output, Cast) else 0.0

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Cast)
        held = cast.applied(as_read(inputs), output)
        notes = [(r.model_extra or {}).get("cast") or {} for r in held.records]
        values = len(held.records)
        outside = sum(bool(n.get("outside")) for n in notes)
        metrics: dict[str, float | int | None] = {
            "members": len(output.members),
            "own": sum(m.own for m in output.members),
            "labels_removed": len(output.not_systems),
            "values": values,
            "values_outside": outside if output.members else None,
            "named_share": round(1 - outside / values, 4) if values and output.members else None,
            "subjects_changed": sum("member" in n for n in notes),
            "sessions_stopped": len(output.stops),
        }
        if output.data:
            on = cast.measured_on(as_read(inputs), output)
            metrics.update(
                data=len(output.data),
                data_parts=sum(d.kind == "part" for d in output.data),
                values_with_data=len(on),
                data_share=round(len(on) / values, 4) if values else None,
            )
        notes_out = [f"sessions_stopped: {len(output.stops)}"] if output.stops else []
        return EvalResult(status="measured", metrics=metrics, notes=notes_out)

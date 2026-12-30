"""Stage compare: the rebuilt records against the current store (kb/compare/compare.py, rebuild thread).

Input: the record batch. Output: for the results the current store pins (reviewed use-case
judgements rest on them), how many the rebuild reproduced, changed or lost; and the share of the
paper's rebuilt results that a comparison can use, with what the others lack
(/mnt/project-files/research/downstream-requirements-2026-12-18.md).

Eval, free: passes when no pinned result is changed or missing. A pinned result found with the
same system and printed value under a new evaluation is "moved", not lost; `repin` maps the old
evaluation to the new one so the judgements resting on it can be repinned. A paper the store pins nothing for
passes on that count, and its comparison-ready share is still reported.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import legacy
from kb.pipeline.contracts import Comparison, EvalResult, RecordBatch, Work
from kb.pipeline.stage import Context, Stage

CHECK = "compare/compare.py"


def check():
    return legacy.file(CHECK, "kb_compare")


@cache
def current() -> tuple[Any, set[str]]:  # pragma: no cover - reads the whole store; tests pass their own
    """The current store and the pinned evaluations, loaded once per process."""
    mod = check()
    return mod.Store(mod.ROOT), mod.pinned_evaluations(mod.ROOT)


class CompareStage(Stage):
    name = "compare"
    folder = "compare"
    output = Comparison
    needs = ("records",)

    def ready(self) -> str | None:
        return None if legacy.exists(CHECK) else "the compare check kb/compare/compare.py is not merged yet (PR 687)"

    def code_files(self) -> list[Path]:
        return [Path(__file__), legacy.KB / CHECK] if legacy.exists(CHECK) else []

    def of_work(self, work: Work) -> Any:
        # Compare reads the current store's entities, claims, evaluations and results (G15).
        return {"entities": legacy.entities(), "work_id": work.work_id}

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Comparison:
        batch = inputs["records"]
        assert isinstance(batch, RecordBatch)
        old, pins = ctx.settings.get("current", current)()
        mod = ctx.settings.get("check", check)()
        out = mod.compare_paper(work.work_id, [r.model_dump() for r in batch.records], old=old, pins=pins)
        return Comparison(
            work_id=work.work_id,
            pinned=out["pinned"],
            comparison_ready=out["comparison_ready"],
            results=out["results"],
            lacking=out["lacking"],
            repin=out.get("repin", {}),
            pinned_mixes_data=batch.pinned_mixes_data,
        )

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Comparison)
        p = output.pinned
        pinned = sum(p.values())
        metrics: dict[str, float | int | None] = {
            "pinned": pinned,
            **{f"pinned_{k}": v for k, v in sorted(p.items())},
            "pinned_reproduced_share": round(p.get("reproduced", 0) / pinned, 4) if pinned else None,
            "pinned_kept_share": round((p.get("reproduced", 0) + p.get("moved", 0)) / pinned, 4) if pinned else None,
            "repinned_evaluations": len(output.repin),
            "comparison_ready": output.comparison_ready,
            "results": output.results,
        }
        lost = p.get("changed", 0) + p.get("missing", 0)
        notes = [f"{n} results lack {field}" for field, n in sorted(output.lacking.items()) if n]
        if lost:
            notes.insert(0, f"{lost} pinned results changed or missing")
        return EvalResult(status="fail" if lost else "pass", metrics=metrics, notes=notes)

"""Stage compare: the rebuilt records against the current store (owned by the rebuild thread).

Input: the record batch. Output: pinned results reproduced, changed and missing, and the share of
results that are comparison-ready (/mnt/project-files/research/downstream-requirements-2026-12-18.md).
The check itself is kb/compare/compare.py; until it is merged this stage runs as a stub, and the
runner says so in every report.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from kb.pipeline import legacy
from kb.pipeline.contracts import Comparison, EvalResult, Work
from kb.pipeline.stage import Context, Stage

CHECK = "compare/compare.py"


class CompareStage(Stage):
    name = "compare"
    folder = "compare"
    output = Comparison
    needs = ("records",)

    def ready(self) -> str | None:
        if not legacy.exists(CHECK):
            return "the compare check kb/compare/compare.py is not merged yet"
        return "kb/compare/compare.py is merged but not wired into the pipeline yet"

    def code_files(self) -> list[Path]:
        return []

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Comparison:
        raise NotImplementedError(self.ready())

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        raise NotImplementedError(self.ready())

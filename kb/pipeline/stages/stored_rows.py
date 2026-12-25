"""The rows stage as its stored outputs are read back, with no schema file."""

from __future__ import annotations

from pathlib import Path

from pydantic import BaseModel

from kb.pipeline.contracts import EvalResult, Rows, Work
from kb.pipeline.stage import Context, Skip, Stage


class StoredRows(Stage):
    """The rows stage as `pipeline serve` and `pipeline export` read it: the stored rows of any
    schema, with no schema file. It writes nothing."""

    name = "rows"
    folder = "rows"
    output = Rows

    def code_files(self) -> list[Path]:
        return []

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Rows:
        raise Skip("rows are written by a run given --schema")

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        return EvalResult(status="measured")

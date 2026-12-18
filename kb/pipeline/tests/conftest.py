from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any, ClassVar

import pytest
from pydantic import BaseModel

from kb.pipeline.contracts import EvalResult, Work
from kb.pipeline.stage import Context, Skip, Stage, Stop

XML = b"""<article><body><p>Model A reached an AUROC of 0.91.</p>
<table-wrap id="t1"><label>Table 1</label><table><thead><tr><th>Model</th><th>AUROC</th></tr></thead>
<tbody><tr><td>A</td><td>0.91</td></tr><tr><td>B</td><td>0.80</td></tr></tbody></table></table-wrap></body></article>"""
SHA = hashlib.sha256(XML).hexdigest()


def make_work(work_id: str = "doi:10.1/x", roles: tuple[str, ...] = ("article-xml",), kind: str = "paper") -> Work:
    return Work(
        work_id=work_id,
        kind=kind,
        title="A paper",
        files=[{"sha256": SHA, "role": r, "media_type": "application/xml", "source_ids": ["src-x"]} for r in roles],
    )


class Out(BaseModel):
    value: int


class Fake(Stage):
    """A stage that adds one to its input; `behaviour` makes it skip, stop or fail."""

    name: ClassVar[str] = "fake"
    folder: ClassVar[str] = "fake"
    output = Out
    calls: int

    def __init__(
        self,
        name: str,
        needs: tuple[str, ...] = (),
        behaviour: str = "",
        not_ready: str | None = None,
        version: str = "v1",
    ):
        self.name, self.folder, self.needs = name, name, needs  # type: ignore[misc]
        self.behaviour, self.not_ready, self._version, self.calls = behaviour, not_ready, version, 0

    def ready(self) -> str | None:
        return self.not_ready

    def code_files(self) -> list[Path]:
        return []

    def version(self) -> str:
        return self._version

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> BaseModel:
        self.calls += 1
        if self.behaviour == "skip":
            raise Skip("nothing to do")
        if self.behaviour == "stop":
            ctx.budget.charge(0.5)
            raise Stop("cap")
        if self.behaviour == "fail":
            raise ValueError("broken")
        if self.behaviour == "pay":
            ctx.budget.charge(0.25)
        base = sum(v.value for v in inputs.values() if isinstance(v, Out))
        return Out(value=base + 1)

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Out)
        return EvalResult(status="pass" if output.value < 3 else "fail", metrics={"value": output.value, "none": None})


@pytest.fixture
def ctx(tmp_path: Path) -> Context:
    return Context(workdir=tmp_path / "work")


def chain(*behaviours: str) -> list[Fake]:
    names = ["a", "b", "c", "d"][: len(behaviours)]
    return [Fake(n, (names[i - 1],) if i else (), b) for i, (n, b) in enumerate(zip(names, behaviours, strict=True))]


@pytest.fixture
def fakes() -> Any:
    return chain

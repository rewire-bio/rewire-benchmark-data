"""The stages in run order. A stage's position here is the only place the order is written."""

from __future__ import annotations

from kb.pipeline.stage import Stage
from kb.pipeline.stages.archive import ArchiveStage
from kb.pipeline.stages.cast import CastStage
from kb.pipeline.stages.compare import CompareStage
from kb.pipeline.stages.embed import EmbedStage
from kb.pipeline.stages.extract import ExtractStage
from kb.pipeline.stages.link import LinkStage
from kb.pipeline.stages.mentions import MentionsStage
from kb.pipeline.stages.read import ReadStage
from kb.pipeline.stages.records import RecordsStage
from kb.pipeline.stages.stored_rows import StoredRows
from kb.pipeline.stages.structure import StructureStage

# Other names people use for where a run starts.
ALIASES = {"intake": "extract", "file": "archive", "write": "records", "build": "records"}


def default() -> list[Stage]:
    return [
        ArchiveStage(),
        StructureStage(),
        MentionsStage(),
        ExtractStage(),
        ReadStage(),
        CastStage(),
        LinkStage(),
        RecordsStage(),
        CompareStage(),
    ]


def passes() -> list[Stage]:
    """The corpus and the per-work passes over it (specification, section 6.3): the stages a run
    given `--passes` runs. A pass is not part of the chain that makes records."""
    return [ArchiveStage(), StructureStage(), MentionsStage(), EmbedStage()]


def served() -> list[Stage]:
    """The stages whose stored outputs are read back: the default list, and the rows a run given
    `--schema` wrote."""
    return [*default(), StoredRows()]


def resolve(name: str, stages: list[Stage]) -> int:
    """The position of a stage by name or alias."""
    name = ALIASES.get(name, name)
    for i, s in enumerate(stages):
        if s.name == name:
            return i
    known = ", ".join([s.name for s in stages] + sorted(ALIASES))
    raise ValueError(f"no stage named {name!r}; stages are {known}")

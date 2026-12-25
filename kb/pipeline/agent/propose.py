"""A schema file proposed from the tables a set of papers prints, for a person to edit.

One session is shown each paper's title and the label, caption and first rows of its tables, with
what the person says they want when they say it. It answers with a schema (kb/pipeline/schema.py),
which is checked as a schema file is before it is accepted.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from kb.pipeline.agent import blocks
from kb.pipeline.agent.harness import Runner, Task
from kb.pipeline.agent.tools import Transcript
from kb.pipeline.schema import Schema
from kb.pipeline.structure.model import Document

PROMPT = Path(__file__).with_name("propose.md")
NUDGE = "You stopped before answering. Call schema with the whole schema."
PAPERS = 15  # papers shown; a topic's papers repeat their layouts
TABLES = 6  # tables shown of one paper
ROWS = 5  # first rows shown of one table
CAPTION = 400
SCHEMA_ARGS = {"type": "object", "properties": {"schema": {"type": "object"}}, "required": ["schema"]}


def shown(papers: list[tuple[str, Document]]) -> str:
    """What the session reads of the papers: the ones with tables first, a few tables of each."""
    lines: list[str] = []
    with_tables = sorted(papers, key=lambda p: not p[1].tables)[:PAPERS]
    for n, (title, document) in enumerate(with_tables, 1):
        lines += [f"## Paper {n}: {title}", ""]
        filled = [t for t in document.tables if any(c.text.strip() for c in t.cells)]
        if not filled:
            lines += ["(no table in the files read)", ""]
        for table in filled[:TABLES]:
            sheet = blocks.Sheet.of(table)
            lines += [
                f"{sheet.label}: {(sheet.caption or '(no caption stored)')[:CAPTION]}",
                blocks.shown(sheet.rows[:ROWS]),
                f"({len(sheet.rows)} rows in all)",
                "",
            ]
    return "\n".join(lines)


def task(papers: list[tuple[str, Document]], wanted: str = "") -> Task:
    """The session. Its one answer is {"schema": a schema file's content}."""
    from claude_agent_sdk import tool

    answers: list[dict] = []
    transcript = Transcript()

    @tool("schema", "Give the schema for these papers.", SCHEMA_ARGS)
    async def schema(args: dict) -> dict:
        given = args.get("schema")
        try:
            made = Schema.model_validate(json.loads(given) if isinstance(given, str) else given)
            text = "Recorded."
            answers[:] = [{"schema": made.model_dump(exclude_defaults=True)}]
        except (ValidationError, ValueError) as error:
            text = f"Refused: {error}"
        transcript.add("schema", args, text)
        return {"content": [{"type": "text", "text": text}]}

    body = shown(papers)
    prompt = (f"What the person wants from these papers: {wanted.strip()}\n\n" if wanted.strip() else "") + body
    key = hashlib.sha256(prompt.encode()).hexdigest()
    return Task(PROMPT.read_text(), prompt, [schema], answers, {"papers": key}, NUDGE, [], transcript,
                answer_tool="schema")  # fmt: skip


def propose(papers: list[tuple[str, Document]], runner: Runner, wanted: str = "") -> Schema | None:
    """The proposed schema, or None when the session gave none."""
    answers: list[Any] = runner.run(task(papers, wanted))["answers"]
    return Schema.model_validate(answers[-1]["schema"]) if answers else None

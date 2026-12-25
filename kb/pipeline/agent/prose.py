"""Records a paper states in its running text, for a paper whose tables gave none.

One session reads the paper's passages against the schema (kb/pipeline/schema.py) and gives each
record as its fields, copied as printed. Nothing is taken on trust: a number has to be printed in
the passage the record names, and any other field somewhere in the paper, or the record is refused.
A field of such a row is a given text (`FieldValue.given`) quoted in a passage, as the texts a table
fit takes from a caption are.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kb.pipeline.agent.fit import flat
from kb.pipeline.agent.harness import Runner, Task
from kb.pipeline.agent.tools import Transcript
from kb.pipeline.contracts import FieldValue, Row
from kb.pipeline.schema import Schema
from kb.pipeline.structure.model import Passage

PROMPT = Path(__file__).with_name("prose.md")  # the instructions; the schema's listing follows them
NUDGE = "You stopped before answering. Call record for each record the text states, or none when it states none."
CHARS = 120_000  # of the paper's text shown; a paper's own text is seldom longer
RECORD_ARGS = {
    "type": "object",
    "properties": {
        "schema_table": {"type": "string"},
        "passage": {"type": "string"},
        "fields": {"type": "object", "additionalProperties": {"type": "string"}},
    },
    "required": ["schema_table", "passage", "fields"],
}
NONE_ARGS = {"type": "object", "properties": {"what": {"type": "string"}}, "required": ["what"]}


def shown(passages: list[Passage]) -> str:
    lines, used, section = [], 0, None
    for p in passages:
        if used + len(p.text) > CHARS:
            lines.append("(the rest of the text is not shown)")
            break
        if p.section != section:
            section = p.section
            lines += ["", f"## {section or '(no heading)'}"]
        lines.append(f"[{p.id}] {p.text}")
        used += len(p.text)
    return "\n".join(lines)


def printed(text: str, body: str, whole: bool) -> bool:
    """Whether a passage prints a text. A number has to be printed whole: 25.3 is not in "25.39"."""
    key = flat(text)
    if not whole:
        return key in body
    return re.search(rf"(?<![\d.]){re.escape(key)}(?!\d|\.\d)", body) is not None


def record_of(args: dict, schema: Schema, texts: dict[str, str], where: Callable[[str], str | None]) -> Row | str:
    """The row a `record` call gives, or why it is refused."""
    table, passage, given = args.get("schema_table"), str(args.get("passage", "")), args.get("fields")
    if table not in schema.tables:
        return f"no table {table!r} in the schema; tables are {', '.join(schema.tables)}"
    if passage not in texts:
        return f"no passage {passage!r}; give the id in square brackets before the passage"
    if not isinstance(given, dict) or not given:
        return "fields must give at least one field of the table"
    spec = schema.tables[table].fields
    fields: dict[str, FieldValue] = {}
    for name, value in given.items():
        text = " ".join(str(value).split()) if value is not None else ""
        if name not in spec:
            return f"no field {name!r} in table {table}; fields are {', '.join(spec)}"
        if not text:
            continue
        number = spec[name].type == "number"
        place = passage if printed(text, texts[passage], number) else None if number else where(text)
        if place is None and number:
            return f"{name}: {text!r} is not printed in passage {passage}; every number of a record is in its passage"
        if place is None:
            return f"{name}: the paper does not print {text!r} in those words; copy it as printed or leave it out"
        if spec[name].values and text not in spec[name].values:
            return f"{name}: {text!r} is not one of {', '.join(spec[name].values)}"
        fields[name] = FieldValue(value=text, given=True, quoted_in=place)
    if not any(spec[f].type == "number" for f in fields) and any(s.type == "number" for s in spec.values()):
        return "a record needs at least one of the table's numbers"
    return Row(table=table, source_table=passage, region=0, fields=fields)


def task(title: str, passages: list[Passage], schema: Schema, schema_sha256: str) -> Task:
    """The session. Its answers are {"kind": "record", "row": a Row as a dict} for each record taken
    and one {"kind": "none"} when the paper states none."""
    from claude_agent_sdk import tool

    texts = {p.id: flat(p.text) for p in passages}
    answers: list[dict] = []
    transcript = Transcript()
    asked_again: set[str] = set()

    def where(text: str) -> str | None:
        key = flat(text)
        return next((i for i, body in texts.items() if key in body), None)

    def said(name: str, args: dict, text: str) -> dict:
        transcript.add(name, args, text)
        return {"content": [{"type": "text", "text": text}]}

    @tool("record", "Give one record of the schema that the paper's text states.", RECORD_ARGS)
    async def record(args: dict) -> dict:
        made = record_of(args, schema, texts, where)
        if isinstance(made, str):
            return said("record", args, f"Refused: {made}")
        key = made.model_dump_json()
        if any(a.get("key") == key for a in answers):
            return said("record", args, "Already recorded.")
        missing = [f for f, s in schema.tables[made.table].fields.items() if s.required and f not in made.fields]
        place = f"{made.table}|{made.source_table}|" + "|".join(
            f"{f}={v.value}" for f, v in sorted(made.fields.items())
        )
        if missing and place not in asked_again:
            asked_again.add(place)
            return said(
                "record",
                args,
                f"Not recorded yet. Required and not given: {', '.join(missing)}. Look in the passages around this "
                "one and in the methods, then call record again: with the field, or the same as now when the paper "
                "does not state it.",
            )
        answers[:] = [a for a in answers if a["kind"] != "none"]
        answers.append({"kind": "record", "key": key, "row": made.model_dump()})
        return said("record", args, f"Recorded record {sum(a['kind'] == 'record' for a in answers)}.")

    @tool("none", "Say that the paper's text states no record of the schema.", NONE_ARGS)
    async def none(args: dict) -> dict:
        if not any(a["kind"] == "record" for a in answers):
            answers[:] = [{"kind": "none", "what": str(args.get("what", ""))}]
        return said("none", args, "Recorded.")

    body = shown(passages)
    return Task(
        PROMPT.read_text() + "\n" + schema.listing() + "\n",
        f"Paper: {title}\n{body}",
        [record, none],
        answers,
        {"text": hashlib.sha256(body.encode()).hexdigest(), "schema": schema_sha256},
        NUDGE,
        [],
        transcript,
        answer_tool="record",
        nudge_tools=["none"],
    )


def rows_of(title: str, passages: list[Passage], runner: Runner, schema: Schema, schema_sha256: str) -> list[Row]:
    """The rows the paper's text states, in the order given; each row's region is its number."""
    answers: list[Any] = runner.run(task(title, passages, schema, schema_sha256))["answers"]
    found = [Row.model_validate(a["row"]) for a in answers if a["kind"] == "record"]
    return [row.model_copy(update={"region": n}) for n, row in enumerate(found)]

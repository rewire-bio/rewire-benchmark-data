"""One reading per table: an agent session sees a whole table and says what its numbers are.

The session is shown the table as a grid with numbered rows and lettered columns, its caption and
footnotes, and can read the paper. It covers the data cells with blocks: rectangles of cells that
share one reading. For each block it gives the kind of number (a result, a difference, a count that
describes the data, a setting), and where the subject, the measured quantity and the conditions of
each cell are named: in a label column of the cell's row, in a header row of its column, or in the
caption or text. This is the shape the gold annotation uses (kb/gold/protocol/PROTOCOL.md, block
records): the grid comes from a parser, the meaning from one reader with the whole table in view.

It replaces decisions the pipeline otherwise takes value by value, each from a fragment: which label
of a value names its system, whether a table holds results, and what a column measures. The prompt
names no field of science and no metric: it asks what was measured, of what, under which conditions,
of any table of reported numbers.
"""

from __future__ import annotations

import re
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kb.pipeline.agent.harness import Runner, Task
from kb.pipeline.agent.metric import read_concept
from kb.pipeline.agent.tools import Transcript, workspace_tools
from kb.pipeline.agent.workspace import Workspace, column_name
from kb.pipeline.contracts import Block, TableReading
from kb.pipeline.structure import store
from kb.pipeline.structure.model import Table

CATEGORIES = ("result", "aggregate", "difference", "rank", "statistic", "descriptive", "setting", "other")
# The categories whose cells are written as results. A change or difference between two subjects
# is one: the store and the gold protocol both count it as a result.
WRITTEN = ("result", "aggregate", "difference")
SHOWN_ROWS = 45  # rows shown whole; of the rows after them only the first cells, which hold the labels
LABEL_CELLS = 3
LISTED_ROWS = 400
LINE_CHARS = 1400
CAPTION_CHARS = 900
FOOTNOTE_CHARS = 500
READING = ("contents", "find", "open", "rows")
AT_ONCE = 5  # sessions of one paper asked at once

PROMPT = Path(__file__).with_name("blocks.md")  # the instructions; the vocabulary listing follows them


@dataclass
class Sheet:
    """What a session is shown of one table: a stored table, or the grid rebuilt from the values
    extracted from a figure or from a table the store holds no cells of (kb/pipeline/readings.py)."""

    id: str
    label: str
    caption: str
    footnotes: str
    rows: list[list[str]]

    @classmethod
    def of(cls, table: Table) -> Sheet:
        return cls(table.id, table.label or table.id, table.caption, table.footnotes, store.grid_of(table))


NUDGE = "You stopped before labelling. Call table, then block for each block of data cells."


def column_index(name: Any) -> int | None:
    """ "A" is 0 and "AA" 26; None for anything that is not a column's letters."""
    text = name.strip().upper() if isinstance(name, str) else ""
    if not text or not text.isalpha() or not text.isascii():
        return None
    n = 0
    for ch in text:
        n = n * 26 + ord(ch) - 64
    return n - 1


def shown(rows: list[list[str]]) -> str:
    """The grid as the session reads it. Every row keeps its first cells, where a table names its
    rows: a reading rests on the labels, and a long table repeats its layout."""
    if not rows:
        return "(empty table)"
    width = max(len(r) for r in rows)
    lines = ["| row | " + " | ".join(column_name(i) for i in range(width)) + " |", "|" + " --- |" * (width + 1)]
    for n, row in enumerate(rows[:LISTED_ROWS]):
        cells = [str(c).replace("|", "/").replace("\n", " ") for c in row] + [""] * (width - len(row))
        if n >= SHOWN_ROWS:
            cells = [*cells[:LABEL_CELLS], *(["..."] if width > LABEL_CELLS else [])]
        lines.append(f"| {n} | " + " | ".join(cells) + " |")
    if len(rows) > SHOWN_ROWS:
        lines.append(
            f"(rows from {SHOWN_ROWS} on show their first {LABEL_CELLS} cells only; the rows tool gives any row)"
        )
    if len(rows) > LISTED_ROWS:
        last = LISTED_ROWS - 1
        lines.append(
            f"({len(rows) - LISTED_ROWS} more rows, to row {len(rows) - 1}; a block that ends on row {last} holds "
            "the rows after it too)"
        )
    return "\n".join(line[:LINE_CHARS] for line in lines)


def reference(ref: Any, rows: list[list[str]]) -> dict[str, Any] | str | None:
    """A session's reference in the contract's form, a string saying what is wrong with it, or None
    for no reference."""
    if ref is None:
        return None
    if isinstance(ref, str):
        return {"text": ref} if ref.strip() else None
    if not isinstance(ref, dict):
        return "a reference is an object or null"
    if isinstance(ref.get("text"), str):
        return {"text": ref["text"]} if ref["text"].strip() else None
    width = max((len(r) for r in rows), default=0)
    if ref.get("from") == "row":
        given = ref.get("columns") if isinstance(ref.get("columns"), list) else [ref.get("column")]
        columns = [column_index(c) for c in given]
        if not columns or any(c is None or c >= width for c in columns):
            return f"no such label column: {given}"
        return {"from": "row", "columns": columns}
    if ref.get("from") == "column":
        row = ref.get("row")
        if not isinstance(row, int) or isinstance(row, bool) or not 0 <= row < len(rows):
            return f"no such header row: {row}"
        return {"from": "column", "row": row}
    return 'a reference is {"from": "row", "columns": [...]}, {"from": "column", "row": n} or {"text": "..."}'


def touches(ref: dict[str, Any] | None, block: dict[str, int]) -> bool:
    """Whether a reference reads a label from inside the block's own data cells."""
    if not ref or "text" in ref:
        return False
    if ref["from"] == "row":
        return any(block["first_col"] <= c <= block["last_col"] for c in ref["columns"])
    return block["first_row"] <= ref["row"] <= block["last_row"]


def block_of(args: dict, rows: list[list[str]], before: list[Block], concepts: list[str]) -> Block | str:
    """The block a session's call describes, or what is wrong with the call, in words the session
    can act on. Checked against the grid as kb/gold/annotate checks block records: the range lies in
    the table, holds a cell with something in it, overlaps no earlier block, and its labels are read
    from outside it."""
    width = max((len(r) for r in rows), default=0)
    first_col, last_col = column_index(args.get("first_col")), column_index(args.get("last_col"))
    first_row, last_row = args.get("first_row"), args.get("last_row")
    if first_col is None or last_col is None or not first_col <= last_col < width:
        last = column_name(max(width - 1, 0))
        return f"Columns {args.get('first_col')} to {args.get('last_col')} are not a range of this table (A to {last})."
    if not all(isinstance(r, int) and not isinstance(r, bool) for r in (first_row, last_row)) or not (
        0 <= first_row <= last_row < len(rows)
    ):
        return f"Rows {first_row} to {last_row} are not a range of this table (0 to {len(rows) - 1})."
    place = {"first_row": first_row, "last_row": last_row, "first_col": first_col, "last_col": last_col}
    if not any(cell.strip() for row in rows[first_row : last_row + 1] for cell in row[first_col : last_col + 1]):
        return "Every cell of that range is empty."
    for n, other in enumerate(before, 1):
        if (
            first_row <= other.last_row
            and other.first_row <= last_row
            and first_col <= other.last_col
            and (other.first_col <= last_col)
        ):
            columns = f"{column_name(other.first_col)} to {column_name(other.last_col)}"
            return (
                f"That range overlaps block {n} (rows {other.first_row} to {other.last_row}, columns {columns}). "
                "Blocks do not overlap."
            )
    if args.get("category") not in CATEGORIES:
        return f"category is one of: {', '.join(CATEGORIES)}."
    refs: dict[str, Any] = {}
    for name in ("subject", "quantity"):
        refs[name] = reference(args.get(name), rows)
    given = args.get("condition") if isinstance(args.get("condition"), list) else []
    conditions = [reference(c, rows) for c in given]
    for name, ref in [*refs.items(), *(("condition", c) for c in conditions)]:
        if isinstance(ref, str):
            return f"{name}: {ref}."
        if touches(ref, place):
            return (
                f"{name} is read from inside the block's own cells. Labels stand outside the data cells: "
                "narrow the block or point at the label column or header row."
            )
    named = args.get("quantity_concepts") if isinstance(args.get("quantity_concepts"), dict) else {}
    told: dict[str, str | None] = {}
    for printed, answer in named.items():
        concept = read_concept(str(answer if answer is not None else "none"), concepts)
        if concept is False:
            return f"{answer!r} is not a concept of the vocabulary. Give a concept's name or number, or null."
        told[str(printed)] = concept
    return Block(
        **place,
        category=args["category"],
        subject=refs["subject"],
        quantity=refs["quantity"],
        concepts=told,
        conditions=[c for c in conditions if c],
        evidence=str(args.get("evidence") or ""),
        note=str(args.get("note") or ""),
    )


def alike(block: Block, rows: list[list[str]]) -> tuple[int, int] | None:
    """Two rows of a block whose cells in one column the block's labels do not tell apart: the same
    subject, quantity and conditions. Such cells would be stored as one fact printed twice."""
    seen: dict[tuple, int] = {}
    for row in range(block.first_row, min(block.last_row, LISTED_ROWS - 1) + 1):
        col = block.first_col
        if not (rows[row][col].strip() if col < len(rows[row]) else ""):
            continue
        key = tuple(named(ref, rows, row, col) for ref in (block.subject, block.quantity, *block.conditions))
        if key in seen:
            return seen[key], row
        seen[key] = row
    return None


REF = {"type": ["object", "null"]}
TABLE_SCHEMA = {
    "type": "object",
    "properties": {"reports_results": {"type": "boolean"}, "what": {"type": "string"}},
    "required": ["reports_results", "what"],
}
BLOCK_SCHEMA = {
    "type": "object",
    "properties": {
        "first_row": {"type": "integer"},
        "last_row": {"type": "integer"},
        "first_col": {"type": "string"},
        "last_col": {"type": "string"},
        "category": {"type": "string", "enum": list(CATEGORIES)},
        "subject": REF,
        "quantity": REF,
        "quantity_concepts": {"type": "object"},
        "condition": {"type": "array"},
        "evidence": {"type": "string"},
        "note": {"type": "string"},
    },
    "required": ["first_row", "last_row", "first_col", "last_col", "category", "subject", "quantity", "evidence"],
}


def task(title: str, table: Sheet, space: Workspace, listing: str, concepts: list[str]) -> Task:
    """The session that reads one table. Its answers are {"kind": "table", ...} once and one
    {"kind": "block", "block": a Block as a dict} per accepted block."""
    from claude_agent_sdk import tool

    rows = table.rows
    answers: list[dict] = []
    doubted: list[tuple[int, int]] = []
    transcript = Transcript()

    def said(text: str) -> dict:
        return {"content": [{"type": "text", "text": text}]}

    @tool("table", "Say once what the whole table is, and whether it reports results.", TABLE_SCHEMA)
    async def whole(args: dict) -> dict:
        answers[:] = [a for a in answers if a["kind"] != "table"]
        answers.append(
            {"kind": "table", "reports_results": bool(args.get("reports_results")), "what": str(args.get("what", ""))}
        )
        transcript.add("table", args, "Recorded.")
        return said("Recorded.")

    @tool("block", "Label one block of data cells.", BLOCK_SCHEMA)
    async def block(args: dict) -> dict:
        before = [Block.model_validate(a["block"]) for a in answers if a["kind"] == "block"]
        made = block_of(args, rows, before, concepts)
        if isinstance(made, str):
            transcript.add("block", args, f"Refused: {made}")
            return said(f"Refused: {made}")
        same = alike(made, rows) if made.category in WRITTEN and made.subject else None
        if same and not doubted:
            # asked once: where the paper does print one fact twice, the same call is taken next time
            doubted.append(same)
            text = (
                f"Refused: rows {same[0]} and {same[1]} get the same subject, quantity and conditions, so their "
                "cells would be one fact printed twice. If something tells them apart (a group label printed once "
                "above or beside them, another label column), add it to the subject when it is part of which "
                "thing was measured, or to condition. If nothing does, call block again unchanged."
            )
            transcript.add("block", args, text)
            return said(text)
        answers.append({"kind": "block", "block": made.model_dump()})  # as stored with the session
        text = f"Recorded block {sum(a['kind'] == 'block' for a in answers)}."
        transcript.add("block", args, text)
        return said(text)

    reading = [t for t in workspace_tools(space, [], concepts, listing, [], transcript=transcript) if t.name in READING]
    prompt = "\n".join(
        [
            f"Paper: {title}",
            f"Table: {table.label} (locator {table.id}, {len(rows)} rows)",
            f"Caption: {(table.caption or '(none stored)')[:CAPTION_CHARS]}",
            f"Footnotes: {(table.footnotes or '(none)')[:FOOTNOTE_CHARS]}",
            "",
            shown(rows),
        ]
    )
    return Task(
        PROMPT.read_text() + listing,
        prompt,
        [*reading, whole, block],
        answers,
        {"workspace": space.key()},
        NUDGE,
        [],
        transcript,
        answer_tool="block",
        nudge_tools=[t.name for t in reading] + ["table"],
    )


def read_tables(
    title: str, tables: list[Sheet], space: Workspace, runner: Runner, listing: str, concepts: list[str]
) -> list[TableReading]:
    """One session per table, AT_ONCE at a time; the readings come back in the tables' order."""

    def one(table: Sheet) -> TableReading:
        made = task(title, table, space, listing, concepts)
        record = runner.run(made)
        answers = record["answers"]
        whole = next((a for a in answers if a["kind"] == "table"), {})
        return TableReading(
            table=table.id,
            reports_results=whole.get("reports_results"),
            what=whole.get("what", ""),
            blocks=[Block.model_validate(a["block"]) for a in answers if a["kind"] == "block"],
            stop=str(record.get("stop") or ""),
        )

    with ThreadPoolExecutor(max_workers=AT_ONCE) as pool:
        return list(pool.map(one, tables))


# ------------------------------------------------------------------------------------------- applying

MARKS = re.compile(r"[\W_]+")


def squash(text: str) -> str:
    return MARKS.sub("", text.casefold())


def label_at(rows: list[list[str]], row: int, col: int, down: bool) -> str:
    """The label at a place of the grid. A label column prints a group's label once, over the rows
    it stands for: an empty place there takes the nearest label above it."""
    text = rows[row][col].strip() if col < len(rows[row]) else ""
    while down and not text and row > 0:
        row -= 1
        text = rows[row][col].strip() if col < len(rows[row]) else ""
    return text


def named(ref: dict[str, Any] | None, rows: list[list[str]], row: int, col: int) -> str:
    """What a reference names for the cell at (row, col)."""
    if not ref:
        return ""
    if "text" in ref:
        return ref["text"].strip()
    if ref["from"] == "row":
        return ", ".join(filter(None, (label_at(rows, row, c, down=True) for c in ref["columns"])))
    return label_at(rows, ref["row"], col, down=False)


def concept_of(block: Block, quantity: str) -> str | None:
    """The concept the session gave the quantity's printed name. Names are compared without marks
    and case: the session writes "scRMSD" for a header the grid holds as "scRMSD ( )"."""
    if quantity in block.concepts:
        return block.concepts[quantity]
    key = squash(quantity)
    return next((c for printed, c in block.concepts.items() if key and squash(printed) == key), None)


def facts(reading: TableReading, rows: list[list[str]], row: int, col: int) -> dict[str, Any] | None:
    """What the reading says of the cell at (row, col), counted from 0: None when no block holds it."""
    # in a table longer than the rows listed, a block that ends on the last listed row runs to the end
    open_end = LISTED_ROWS - 1 if len(rows) > LISTED_ROWS else None
    block = next(
        (
            b
            for b in reading.blocks
            if b.first_row <= row and (row <= b.last_row or b.last_row == open_end) and b.first_col <= col <= b.last_col
        ),
        None,
    )
    if block is None:
        return None
    quantity = named(block.quantity, rows, row, col)
    return {
        "category": block.category,
        "written": block.category in WRITTEN and reading.reports_results is not False,
        "subject": named(block.subject, rows, row, col),
        "quantity": quantity,
        "concept": concept_of(block, quantity) if quantity else None,
        "conditions": [x for x in (named(c, rows, row, col) for c in block.conditions) if x],
        "evidence": block.evidence,
    }

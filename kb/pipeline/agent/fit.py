"""One fit per table: an agent session holds a stored table against a schema file.

The session sees the table as `blocks.py` shows it, and the schema (kb/pipeline/schema.py). It says
whether the table holds records of the schema, and for each region that does: which table of the
schema, whether one record is a cell, a row or a column, and where each field of a record is
printed. `rows` then copies the cells: the session never writes a value from the grid, so every
field read from the grid has the address of its cell.

This is the table reading of `blocks.py` with the fields named by a file. There a record is always
a cell and its fields are always subject, quantity and conditions; here the schema says what the
fields are, and a row may be the record.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

from kb.pipeline.agent import blocks
from kb.pipeline.agent.harness import Runner, Task
from kb.pipeline.agent.tools import Transcript, workspace_tools
from kb.pipeline.agent.workspace import Workspace, column_name
from kb.pipeline.contracts import ExtractedValue, FieldValue, Fit, Region, Row
from kb.pipeline.schema import Schema
from kb.pipeline.structure import store
from kb.pipeline.structure.model import Cell, Table

UNITS = ("cell", "row", "column")
PROMPT = Path(__file__).with_name("fit.md")  # the instructions; the schema's listing follows them
NUDGE = "You stopped before answering. Call table, then records for each region that holds records of the schema."
FORMS = (
    'a field is {"from": "cell"}, {"from": "row", "columns": [...]}, {"from": "column", "row": n}, '
    '{"text": "..."}, a list of these, or null'
)


def field_ref(ref: Any, rows: list[list[str]]) -> dict[str, Any] | str | None:
    """A session's field reference in the contract's form, what is wrong with it, or None."""
    if isinstance(ref, dict) and ref.get("from") == "cell":
        return {"from": "cell"}
    made = blocks.reference(ref, rows)
    return FORMS if isinstance(made, str) and made.startswith("a reference is") else made


def region_of(
    args: dict,
    rows: list[list[str]],
    before: list[Region],
    schema: Schema,
    printed: Callable[[str], bool] = lambda text: True,
) -> Region | str:
    """The region a session's call describes, or what is wrong with the call, in words the session
    can act on. A text is kept only when `printed` finds it in the paper, so a value the session
    gives is always one the paper prints."""
    name = args.get("schema_table")
    if name not in schema.tables:
        return f"schema_table is one of: {', '.join(schema.tables)}."
    unit = args.get("one_record_per")
    if unit not in UNITS:
        return f"one_record_per is one of: {', '.join(UNITS)}."
    width = max((len(r) for r in rows), default=0)
    first_col, last_col = blocks.column_index(args.get("first_col")), blocks.column_index(args.get("last_col"))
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
        same = (other.first_row, other.last_row, other.first_col, other.last_col) == (
            first_row,
            last_row,
            first_col,
            last_col,
        )
        if (
            other.schema_table == name
            and not same
            and first_row <= other.last_row
            and other.first_row <= last_row
            and first_col <= other.last_col
            and other.first_col <= last_col
        ):
            columns = f"{column_name(other.first_col)} to {column_name(other.last_col)}"
            return (
                f"That range overlaps region {n} (rows {other.first_row} to {other.last_row}, columns {columns}). "
                "Regions of one schema table do not overlap."
            )
    given = args.get("fields") if isinstance(args.get("fields"), dict) else {}
    known = schema.tables[name].fields
    unknown = [f for f in given if f not in known]
    if unknown:
        return f"{', '.join(unknown)}: not a field of {name}. Its fields are: {', '.join(known)}."
    fields: dict[str, list[dict[str, Any]]] = {}
    for field, answer in given.items():
        parts: list[dict[str, Any]] = []
        for ref in answer if isinstance(answer, list) else [answer]:
            made = field_ref(ref, rows)
            if isinstance(made, str):
                return f"{field}: {made}."
            if made is None:
                continue
            source = made.get("from")
            if source == "cell" and unit != "cell":
                return (
                    f'{field}: {{"from": "cell"}} is for one_record_per cell. In a {unit}, point at the {OTHER[unit]}.'
                )
            if unit in OTHER and source == OTHER[unit]:
                return (
                    f"{field}: with one record per {unit}, a field stands in the record's own {unit}: "
                    f"point at the {OTHER[unit]} it is printed in, or give a text."
                )
            if unit == "cell" and source != "cell" and blocks.touches(made, place):
                return (
                    f"{field} is read from inside the region's own data cells. Labels stand outside them: "
                    "narrow the region or point at the label column or header row."
                )
            spec = known[field]
            if spec.values and "text" in made:
                listed = next((v for v in spec.values if v.casefold() == made["text"].strip().casefold()), None)
                if listed is None:
                    return f"{field} is one of: {', '.join(spec.values)}."
                made = {"text": listed}
            elif "text" in made and not printed(made["text"]):
                return (
                    f'{field}: "{made["text"]}" is not printed in the paper in those words. Copy the value exactly '
                    "as the caption, a table or the text prints it, give its parts as a list when they are printed "
                    "apart, or give null."
                )
            parts.append(made)
        if parts:
            fields[field] = parts
    of_the_cell = [f for f, parts in fields.items() if any(ref.get("from") == "cell" for ref in parts)]
    if unit == "cell" and not of_the_cell:
        return 'With one record per cell, one field is read from the cell itself: {"from": "cell"}.'
    if len(of_the_cell) > 1:
        return (
            f"{', '.join(of_the_cell)} are all read from the cell itself, and one cell prints one field. When the "
            "fields of one record stand in several cells, the record is the row or the column that holds them: give "
            "one_record_per row or column and point each field at its column or row."
        )
    if not fields:
        return "Give where at least one field is printed."
    return Region(
        schema_table=name,
        unit=unit,
        **place,
        fields=fields,
        evidence=str(args.get("evidence") or ""),
        note=str(args.get("note") or ""),
    )


# what a record's own line is not: in a row a field is found by its column, and the other way round
OTHER = {"row": "column", "column": "row"}

TABLE_SCHEMA = {
    "type": "object",
    "properties": {"holds_records": {"type": "boolean"}, "what": {"type": "string"}},
    "required": ["holds_records", "what"],
}
RECORDS_SCHEMA = {
    "type": "object",
    "properties": {
        "schema_table": {"type": "string"},
        "one_record_per": {"type": "string", "enum": list(UNITS)},
        "first_row": {"type": "integer"},
        "last_row": {"type": "integer"},
        "first_col": {"type": "string"},
        "last_col": {"type": "string"},
        "fields": {"type": "object"},
        "evidence": {"type": "string"},
        "note": {"type": "string"},
    },
    "required": ["schema_table", "one_record_per", "first_row", "last_row", "first_col", "last_col", "fields"],
}


EARLIER_SHOWN = 40
EARLIER_SCHEMA = {
    "type": "object",
    "properties": {
        "field": {"type": "string", "description": "table.field of the schema"},
        "text": {"type": "string", "description": "only values that hold this text; leave out for the most common"},
    },
    "required": ["field"],
}
EARLIER = (
    "\nOther papers have already been read into this schema. Under the grid you are shown the labels of this table "
    "that an earlier paper gave a fuller name for, and earlier lists what they gave for a field (give text to "
    "search it). They show how full a value is wanted (a name with its version or the part of it used, not the "
    "short form a header prints) and how this collection names things. Earlier data is never "
    "a source: every value you give must still be printed by this paper, so when an earlier value is fuller than "
    "the header in front of you, look in the caption and the text for where this paper prints the fuller name.\n"
)


FULLER_SHOWN = 30
WORD = re.compile(r"[^\W_]+")


def fuller(table: blocks.Sheet, earlier: dict[str, dict[str, int]]) -> list[str]:
    """Lines for the task: each label this table prints that an earlier paper's value holds whole
    and says more than, with those fuller values. Numbers and one-letter labels are not labels."""
    printed = {flat(c): c.strip() for row in table.rows for c in row}
    printed |= {flat(table.caption): ""}
    labels = {k: v for k, v in printed.items() if v and len(k) > 1 and not k[:1].isdigit() and WORD.search(k)}
    lines = []
    for field, values in earlier.items():
        for key, label in sorted(labels.items()):
            words = WORD.findall(key)
            more = sorted(
                (v for v in values if flat(v) != key and all(w in WORD.findall(flat(v)) for w in words)),
                key=lambda v: (-values[v], v),
            )
            if more:
                lines.append(f"- {field}: {label!r} here; earlier papers gave {', '.join(repr(v) for v in more[:5])}")
    if not lines:
        return []
    head = "Labels of this table that earlier papers gave a fuller name for (find what this paper prints):"
    return ["", head, *lines[:FULLER_SHOWN]]


def digest(earlier: dict[str, dict[str, int]]) -> str:
    import hashlib
    import json

    return hashlib.sha256(json.dumps(earlier, sort_keys=True).encode()).hexdigest()[:16]


def unsourced(region: Region, schema: Schema) -> list[str]:
    """The required fields of a region's schema table that the region gives no source for."""
    return [
        f for f, spec in schema.tables[region.schema_table].fields.items() if spec.required and f not in region.fields
    ]


def task(
    title: str,
    table: blocks.Sheet,
    space: Workspace,
    schema: Schema,
    schema_sha256: str,
    printed: Callable[[str], bool] = lambda text: True,
    earlier: dict[str, dict[str, int]] | None = None,
) -> Task:
    """The session that fits one table. Its answers are {"kind": "table", ...} once and one
    {"kind": "region", "region": a Region as a dict} per accepted region."""
    from claude_agent_sdk import tool

    rows = table.rows
    answers: list[dict] = []
    transcript = Transcript()
    asked_again: set[tuple] = set()  # the rectangles whose missing required fields were asked for once

    def said(name: str, args: dict, text: str) -> dict:
        transcript.add(name, args, text)
        return {"content": [{"type": "text", "text": text}]}

    @tool("table", "Say once whether the table holds records of the schema, and what it is.", TABLE_SCHEMA)
    async def whole(args: dict) -> dict:
        answers[:] = [a for a in answers if a["kind"] != "table"]
        answers.append(
            {"kind": "table", "holds_records": bool(args.get("holds_records")), "what": str(args.get("what", ""))}
        )
        return said("table", args, "Recorded.")

    @tool("records", "Say where one region of the table holds records of a schema table.", RECORDS_SCHEMA)
    async def records(args: dict) -> dict:
        before = [Region.model_validate(a["region"]) for a in answers if a["kind"] == "region"]
        made = region_of(args, rows, before, schema, printed)
        if isinstance(made, str):
            return said("records", args, f"Refused: {made}")
        place = (made.schema_table, made.first_row, made.last_row, made.first_col, made.last_col)
        missing = unsourced(made, schema)
        if missing and place not in asked_again:
            asked_again.add(place)
            return said(
                "records",
                args,
                f"Not recorded yet. Required and not given: {', '.join(missing)}. Look in the caption, the paragraph "
                "that cites the table and the methods, then call records again with the same rectangle: with the "
                "field, or without it when the paper does not state it.",
            )
        kept = [
            a
            for a, r in zip([a for a in answers if a["kind"] == "region"], before, strict=True)
            if (r.schema_table, r.first_row, r.last_row, r.first_col, r.last_col) != place
        ]
        replaced = len(kept) < len(before)
        answers[:] = [a for a in answers if a["kind"] != "region"] + [
            *kept,
            {"kind": "region", "region": made.model_dump()},
        ]
        return said("records", args, f"{'Replaced' if replaced else 'Recorded'} region {len(kept) + 1}.")

    reading = [t for t in workspace_tools(space, [], [], "", [], transcript=transcript) if t.name in blocks.READING]

    @tool("earlier", "What papers already read gave for one field: its values, most papers first.", EARLIER_SCHEMA)
    async def before(args: dict) -> dict:
        field, text = str(args.get("field", "")), flat(str(args.get("text", "")))
        held = (earlier or {}).get(field)
        if held is None:
            return said("earlier", args, f"No field {field!r}. Fields with earlier values: {', '.join(earlier or {})}")
        found = [(v, n) for v, n in sorted(held.items(), key=lambda e: (-e[1], e[0])) if text in flat(v)]
        shown = "\n".join(f"{v} ({n} papers)" if n > 1 else v for v, n in found[:EARLIER_SHOWN])
        return said("earlier", args, shown or "No earlier value holds that text.")

    if earlier:
        reading = [*reading, before]
    prompt = "\n".join(
        [
            f"Paper: {title}",
            f"Table: {table.label} (locator {table.id}, {len(rows)} rows)",
            f"Caption: {(table.caption or '(none stored)')[: blocks.CAPTION_CHARS]}",
            f"Footnotes: {(table.footnotes or '(none)')[: blocks.FOOTNOTE_CHARS]}",
            "",
            blocks.shown(rows),
            *fuller(table, earlier or {}),
        ]
    )
    return Task(
        PROMPT.read_text() + (EARLIER if earlier else "") + "\n" + schema.listing() + "\n",
        prompt,
        [*reading, whole, records],
        answers,
        {"workspace": space.key(), "schema": schema_sha256, **({"earlier": digest(earlier)} if earlier else {})},
        NUDGE,
        [],
        transcript,
        answer_tool="records",
        nudge_tools=[t.name for t in reading] + ["table"],
    )


def fit_tables(
    title: str,
    tables: list[blocks.Sheet],
    space: Workspace,
    runner: Runner,
    schema: Schema,
    schema_sha256: str,
    where: Callable[[str, str], str | None] = lambda text, table: "",
    earlier: dict[str, dict[str, int]] | None = None,
) -> list[Fit]:
    """One session per table, `blocks.AT_ONCE` at a time; the fits come back in the tables' order.
    `where` says where the store prints a text (`printed_in`): a text it finds nowhere is refused."""

    def one(table: blocks.Sheet) -> Fit:
        made = task(title, table, space, schema, schema_sha256, lambda text: where(text, table.id) is not None, earlier)
        record = runner.run(made)
        answers = record["answers"]
        whole = next((a for a in answers if a["kind"] == "table"), {})
        return Fit(
            table=table.id,
            holds_records=whole.get("holds_records"),
            what=whole.get("what", ""),
            regions=[Region.model_validate(a["region"]) for a in answers if a["kind"] == "region"],
            stop=str(record.get("stop") or ""),
        )

    with ThreadPoolExecutor(max_workers=blocks.AT_ONCE) as pool:
        return list(pool.map(one, tables))


# ------------------------------------------------------------------------------------------- applying

SPACE = re.compile(r"\s+")


QUOTES = str.maketrans({"\u2018": "'", "\u2019": "'", "\u201c": '"', "\u201d": '"'})


def flat(text: str) -> str:
    """A text for comparison: one space between words, straight quotes, no case."""
    return SPACE.sub(" ", text).strip().casefold().translate(QUOTES)


def printed_in(document_tables: list[Table], passages: list[Any]) -> Callable[[str, str], str | None]:
    """A lookup of where the store prints a text the reader gave: the table's own caption, footnotes
    or cells first, then a passage, then another table."""
    captions = {
        t.id: flat(" ".join([t.label, t.caption, t.footnotes, *(c.text for c in t.cells)])) for t in document_tables
    }
    texts = [(p.id, flat(p.text)) for p in passages]

    def where(text: str, table: str) -> str | None:
        key = flat(text)
        if not key:
            return None
        if key in captions.get(table, ""):
            return table
        return next((i for i, body in texts if key in body), None) or next(
            (i for i, body in captions.items() if key in body), None
        )

    return where


def whole(sheet: blocks.Sheet, passages: list[Any]) -> blocks.Sheet:
    """The sheet with its whole caption. A table read from a PDF can hold only the first line of
    its caption, with the full sentence stored as a passage that begins with that line; the rest
    often names what the table measures."""
    start = flat(sheet.caption)
    longer = (p.text for p in passages if start and len(flat(p.text)) > len(start) and flat(p.text).startswith(start))
    full = next(longer, "")
    return replace(sheet, caption=full) if full else sheet


def origin_of(records: list[ExtractedValue]) -> Literal["figure", "text", "table"]:
    """What the values of a rebuilt grid were read from, by the kind the extraction gives them."""
    kinds = {r.kind for r in records}
    return "figure" if "figure" in kinds or not kinds else "text" if kinds == {"text"} else "table"


def cells_of(table: Table) -> dict[tuple[int, int], Cell]:
    """The stored cell at each place of the grid, counted from 0; a spanning cell at every place it covers."""
    at: dict[tuple[int, int], Cell] = {}
    for c in table.cells:
        for i in range(c.row_span):
            for j in range(c.col_span):
                at.setdefault((c.row + i - 1, c.col + j - 1), c)
    return at


def apply(
    fit: Fit,
    table: Table | blocks.Sheet,
    schema: Schema,
    where: Callable[[str, str], str | None] = lambda text, table: None,
    loose: dict[tuple[int, int], ExtractedValue] | None = None,
) -> tuple[list[Row], dict[str, int]]:
    """The rows a fit gives for its table, and the records it did not write, by reason: a record the
    grid gives nothing is not written. A row may lack a required field; the stage counts those.

    A stored table gives each value the address of its cell. A sheet rebuilt from extracted values
    is given with `loose`, the extraction record at each place: its values name those records and
    what they were read from, and a label, which no single record prints, names the records of its
    row."""
    at: dict[tuple[int, int], Any]
    if isinstance(table, blocks.Sheet):
        grid, at = table.rows, dict(loose or {})
    else:
        grid, at = store.grid_of(table), cells_of(table)
    uncelled = isinstance(table, blocks.Sheet)
    rows: list[Row] = []
    dropped: dict[str, int] = {}
    open_end = blocks.LISTED_ROWS - 1 if len(grid) > blocks.LISTED_ROWS else None

    def read(r: int, c: int, down: bool) -> tuple[str, Cell | None]:
        text = grid[r][c].strip() if c < len(grid[r]) else ""
        while down and not text and r > 0:
            r -= 1
            text = grid[r][c].strip() if c < len(grid[r]) else ""
        return text, at.get((r, c)) if text else None

    for n, region in enumerate(fit.regions if fit.holds_records is not False else []):
        spec = schema.tables[region.schema_table].fields
        last_row = len(grid) - 1 if region.last_row == open_end else min(region.last_row, len(grid) - 1)
        lines = range(region.first_row, last_row + 1)
        columns = range(region.first_col, region.last_col + 1)
        if region.unit == "cell":
            places: list[tuple[int | None, int | None]] = [
                (r, c) for r in lines for c in columns if read(r, c, False)[0]
            ]
        elif region.unit == "row":
            places = [(r, None) for r in lines]
        else:
            places = [(None, c) for c in columns]
        for r, c in places:
            fields: dict[str, FieldValue] = {}
            from_grid = 0
            for name, parts in region.fields.items():
                # a name or a note printed once for a group of rows stands for the rows under it; a number does not
                down = spec[name].type != "number"
                texts: list[str] = []
                addresses: list[Any] = []
                records: list[ExtractedValue] = []
                given = ""
                for ref in parts:
                    if "text" in ref:
                        given = given or ref["text"].strip()
                        texts.append(ref["text"].strip())
                        continue
                    if ref["from"] == "cell":
                        found = [read(r, c, False)]  # type: ignore[arg-type]
                    elif ref["from"] == "row":
                        found = [read(r, k, down) for k in ref["columns"]]  # type: ignore[arg-type]
                    else:
                        found = [read(ref["row"], c, False)]  # type: ignore[arg-type]
                    # a number field printed without a digit (a dash, a mark) is empty
                    found = [(t, cell) for t, cell in found if t and (down or any(ch.isdigit() for ch in t))]
                    texts += [t for t, _ in found]
                    if uncelled:
                        records += [cell for _, cell in found if cell is not None]
                    else:
                        addresses += [cell.address for _, cell in found if cell is not None]
                addresses += [record.printed_at for record in records if record.printed_at]
                if addresses or records:
                    from_grid += 1
                if texts and (addresses or given or uncelled):
                    fields[name] = FieldValue(
                        value=", ".join(texts),
                        printed_at=addresses,
                        given=bool(given),
                        quoted_in=where(given, table.id) if given else None,
                        origin=origin_of(records) if uncelled and len(texts) > bool(given) else None,
                        records=[record.pred_id for record in records],
                    )
            if uncelled:
                # a label of a rebuilt grid is the label of the records in its row
                own = list(dict.fromkeys(i for f in fields.values() for i in f.records))
                kinds = [at_record for at_record in at.values() if at_record.pred_id in own]
                for value in fields.values():
                    if value.origin and not value.records:
                        value.records, value.origin = own, origin_of(kinds)
            if not from_grid:
                dropped["empty"] = dropped.get("empty", 0) + 1
            else:
                rows.append(Row(table=region.schema_table, source_table=table.id, region=n, fields=fields))
    return rows, dropped

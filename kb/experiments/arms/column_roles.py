"""Arm: which cells of the machine-readable tables are results, decided one column at a time.

On the dev gold, giving every cell of a column the same result / not-result label is right for
98.9% of table cells (1,174 columns in 135 tables), so the model is asked about columns, not cells.
One call per table shows the header rows and the first data rows. Cells in columns the model calls
`result` are emitted from the pre-pass grid, with the model's metric and unit; nothing else is.

A paper can print one table many times over, cut into a file for each thing measured (856 files of
one supplement, a table per protein). Tables with the same header rows over the same columns are
one shape. Once a shape repeats `same_shape` times, its tables are asked until `agreeing` of them in
a row are answered alike (the same result columns with the same measures); that answer stands for
the rest. About one answer in fifteen differs on a count column, so the run may start at any table,
not only the first. Where no such run comes (sheets with one header row whose measure is said by
each sheet's name), every table of the shape is asked.

A sheet that holds several tables under one another, parted by empty rows and each with its own
header (`block` on the grid's cells), is asked about block by block.
"""
from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from pathlib import Path

import llm
from arms import grid_cells, pages

NAME = "column-roles"
MODELS = ["claude-opus-5-5"]
PROMPT = "prompts/column_roles.md"
PARTS = (grid_cells,)
HERE = Path(__file__).resolve().parents[1]
DEFAULTS = {"sample_rows": 8, "max_cell_chars": 60, "same_shape": 12, "agreeing": 3}
ROLES = ["result", "setting", "count", "identifier", "other"]

SCHEMA = {
    "type": "object",
    "properties": {"columns": {"type": "array", "items": {
        "type": "object",
        "properties": {"column": {"type": "string"}, "role": {"type": "string", "enum": ROLES},
                       "metric": {"type": "string"}, "unit": {"type": "string"}},
        "required": ["column", "role", "metric", "unit"],
        "additionalProperties": False}}},
    "required": ["columns"],
    "additionalProperties": False,
}


def position(locator: dict) -> tuple[int, str]:
    """(row number, column id) of a grid cell. Column ids are sheet letters or markup column numbers."""
    if locator["kind"] == "spreadsheet":
        m = re.fullmatch(r"([A-Z]+)(\d+)", locator["cell"])
        return int(m.group(2)), m.group(1)
    return int(locator["row"]), str(locator["col"])


def column_order(col: str):
    return (0, int(col), "") if col.isdigit() else (1, len(col), col)


def load_tables(prepass_dir: Path) -> dict[str, list[dict]]:
    tables = defaultdict(list)
    with (prepass_dir / "grid.jsonl").open() as fh:
        for line in fh:
            cell = json.loads(line)
            key = part_key(cell)
            if key:
                tables[key].append(cell)
    return tables


def part_key(cell: dict) -> str | None:
    """The table a cell is asked about with: its sheet or markup table, and the block of the sheet
    where the sheet holds several tables under one another, each with its own header."""
    key = grid_cells.table_key(cell["locator"])
    return f"{key} (block {cell['block']})" if key and cell.get("block") else key


def render(cells: list[dict], cfg: dict) -> tuple[str, list[str]]:
    """The table as shown to the model, and the ids of its data columns."""
    rows = defaultdict(dict)
    data_rows, data_cols = set(), set()
    for c in cells:
        r, col = position(c["locator"])
        rows[r][col] = re.sub(r"\s+", " ", c["value"] or "")[: cfg["max_cell_chars"]]
        if c["role"] == "data":
            data_rows.add(r)
            data_cols.add(col)
    cols = sorted({col for r in rows.values() for col in r}, key=column_order)
    first_data = min(data_rows) if data_rows else 0
    shown = [r for r in sorted(rows) if r < first_data] + sorted(data_rows)[: cfg["sample_rows"]]
    lines = ["column ids:\t" + "\t".join(cols)]
    lines += ["\t".join(rows[r].get(col, "") for col in cols) for r in shown]
    return "\n".join(lines), sorted(data_cols, key=column_order)


def shape(cells: list[dict], cfg: dict) -> tuple | None:
    """What two tables must share for one answer to serve both: the columns that hold data and
    the header rows above them, as shown to the model. None for a table with no header row: its
    columns are told apart only by their values."""
    text, data_cols = render(cells, {**cfg, "sample_rows": 0})
    header = text.split("\n")[1:]
    return (tuple(data_cols), tuple(header)) if any(h.strip() for h in header) else None


def used(answer: list[dict]) -> list[tuple[str, str]]:
    """What of an answer reaches a value: the columns called results and the measure of each. Two
    answers that differ only in what they call a column that is no result (a setting or other), or
    in a unit one of them leaves out, say the same thing about the table."""
    return sorted((col["column"], " ".join(col["metric"].lower().split())) for col in answer if col["role"] == "result")


def extract(folder: Path, prepass_dir: Path, config: dict, session, repeat: int) -> list[dict]:
    cfg = {**DEFAULTS, **config}
    model = (config.get("models") or MODELS)[0]
    system = (HERE / PROMPT).read_text()
    roles: dict[tuple[str, str], dict] = {}
    earlier = pages.earlier_names(folder)
    tables = sorted(load_tables(prepass_dir).items())
    shapes = {key: shape(cells, cfg) for key, cells in tables}
    often = {s for s, n in Counter(shapes.values()).items() if s and n >= cfg["same_shape"]}
    stands: dict[tuple, list[dict]] = {}
    said: dict[tuple, list[list[dict]]] = defaultdict(list)
    for key, cells in tables:
        text, data_cols = render(cells, cfg)
        if not data_cols:
            continue
        if shapes[key] in stands:
            roles.update({(key, col["column"]): col for col in stands[shapes[key]]})
            continue
        body = f"\nColumns to label: {', '.join(data_cols)}\n\n{text}"
        name = cells[0]["locator"]["file"]
        source = folder / name
        keyed = key.replace(name, pages.file_sha(source), 1) if source.is_file() else key
        was = pages.earlier_name(earlier, name)
        before = [f"Table: {key.replace(name, was, 1)}{body}"] if was else []
        content = [llm.named_text(f"Table: {key}{body}", f"Table: {keyed}{body}", before)]
        answer = session.ask(model, system, content, SCHEMA, repeat, effort=cfg.get("effort", "high"), max_tokens=16000)
        given = [col for col in (answer["data"] or {}).get("columns", []) if col["column"] in data_cols]
        roles.update({(key, col["column"]): col for col in given})
        if shapes[key] in often:
            said[shapes[key]].append(given)
            last = said[shapes[key]][-cfg["agreeing"] :]
            if given and len(last) == cfg["agreeing"] and all(used(a) == used(last[0]) for a in last):
                stands[shapes[key]] = last[0]
    part = {(grid_cells.table_key(c["locator"]), grid_cells.address_of(c["locator"])): key for key, cells in tables for c in cells}
    preds = []
    for p in grid_cells.extract(folder, prepass_dir, config):
        col = re.fullmatch(r"([A-Z]+)\d+|r\d+c(\d+)", p["address"])
        role = roles.get((part.get((p["table_ref"], p["address"]), p["table_ref"]), col.group(1) or col.group(2)))
        if role and role["role"] == "result":
            preds.append({**p, "metric": role["metric"] or None, "unit": role["unit"] or None})
    return preds

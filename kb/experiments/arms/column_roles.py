"""Arm: which cells of the machine-readable tables are results, decided one column at a time.

On the dev gold, giving every cell of a column the same result / not-result label is right for
98.9% of table cells (1,174 columns in 135 tables), so the model is asked about columns, not cells.
One call per table shows the header rows and the first data rows. Cells in columns the model calls
`result` are emitted from the pre-pass grid, with the model's metric and unit; nothing else is.
"""
from __future__ import annotations

import json
import re
from collections import defaultdict
from pathlib import Path

import llm
from arms import grid_cells, pages

NAME = "column-roles"
MODELS = ["claude-opus-5-5"]
PROMPT = "prompts/column_roles.md"
PARTS = (grid_cells,)
HERE = Path(__file__).resolve().parents[1]
DEFAULTS = {"sample_rows": 8, "max_cell_chars": 60}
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
            key = grid_cells.table_key(cell["locator"])
            if key:
                tables[key].append(cell)
    return tables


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


def extract(folder: Path, prepass_dir: Path, config: dict, session, repeat: int) -> list[dict]:
    cfg = {**DEFAULTS, **config}
    model = (config.get("models") or MODELS)[0]
    system = (HERE / PROMPT).read_text()
    roles: dict[tuple[str, str], dict] = {}
    earlier = pages.earlier_names(folder)
    for key, cells in sorted(load_tables(prepass_dir).items()):
        text, data_cols = render(cells, cfg)
        if not data_cols:
            continue
        body = f"\nColumns to label: {', '.join(data_cols)}\n\n{text}"
        name = cells[0]["locator"]["file"]
        source = folder / name
        keyed = key.replace(name, pages.file_sha(source), 1) if source.is_file() else key
        was = pages.earlier_name(earlier, name)
        before = [f"Table: {key.replace(name, was, 1)}{body}"] if was else []
        content = [llm.named_text(f"Table: {key}{body}", f"Table: {keyed}{body}", before)]
        answer = session.ask(model, system, content, SCHEMA, repeat, effort=cfg.get("effort", "high"), max_tokens=16000)
        for col in (answer["data"] or {}).get("columns", []):
            if col["column"] in data_cols:
                roles[(key, col["column"])] = col
    preds = []
    for p in grid_cells.extract(folder, prepass_dir, config):
        col = re.fullmatch(r"([A-Z]+)\d+|r\d+c(\d+)", p["address"])
        role = roles.get((p["table_ref"], col.group(1) or col.group(2)))
        if role and role["role"] == "result":
            preds.append({**p, "metric": role["metric"] or None, "unit": role["unit"] or None})
    return preds

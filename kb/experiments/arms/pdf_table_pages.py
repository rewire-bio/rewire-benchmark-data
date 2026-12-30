"""Arm: PDF tables transcribed by a model from the page image, checked against the text layer.

A page is sent when it has a table caption or enough numeric rows (`pages.has_table`). The model
sees the page image and the page's text layer, and returns each table as full column headers and
rows. A cell is kept only when its value is in the page's text layer, so the model decides the
structure and the labels but cannot supply a number the page does not hold (a page with no text
layer skips that check). Pages that are not sent, and pages whose call fails, are read by the
geometry rules of `pdf_rules`, so this arm is a complete PDF table reader.
"""
from __future__ import annotations

from pathlib import Path

from arms import pages, pdf_rules

NAME = "pdf-table-pages"
MODELS = ["claude-opus-5-5"]
PROMPT = "prompts/pdf_table_pages.md"
PARTS = (pages, pdf_rules)
HERE = Path(__file__).resolve().parents[1]
DEFAULTS = {**pdf_rules.DEFAULTS, "dpi": 150, "min_rows": 3, "text_layer": True, "ground": True,
            "numeric_only": True, "other_pages": "failed", "min_text_words": 20}

SCHEMA = {
    "type": "object",
    "properties": {"tables": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "caption": {"type": "string"},
            "columns": {"type": "array", "items": {
                "type": "object",
                "properties": {"group": {"type": "string"}, "header": {"type": "string"}},
                "required": ["group", "header"], "additionalProperties": False}},
            "rows": {"type": "array", "items": {
                "type": "object",
                "properties": {"group": {"type": "string"}, "label": {"type": "string"},
                               "cells": {"type": "array", "items": {"type": "string"}}},
                "required": ["group", "label", "cells"], "additionalProperties": False}},
        },
        "required": ["caption", "columns", "rows"], "additionalProperties": False}}},
    "required": ["tables"],
    "additionalProperties": False,
}


def parts(group: str, own: str) -> list[str]:
    """A row's or column's labels, outermost first."""
    return [x.strip() for x in (group, own) if x.strip()]


LABEL_CHARS = 40


def is_number(value: str) -> bool:
    # "613,371 ± 22,439" is one number: the pattern is written for values without spaces
    return bool(pdf_rules.NUMERIC.match("".join(value.split())))


def label_columns(table: dict) -> set[int]:
    """Columns that hold a second row label (a "Precision" column of BF16, FP8): most of their
    filled cells are short text, not numbers."""
    out = set()
    for i in range(len(table["columns"])):
        filled = [row["cells"][i].strip() for row in table["rows"] if i < len(row["cells"]) and row["cells"][i].strip()]
        text = [v for v in filled if not is_number(v) and len(v) <= LABEL_CHARS]
        if len(filled) >= 2 and 2 * len(text) > len(filled):
            out.add(i)
    return out


MOSTLY = 0.8  # of a column's filled cells are numbers: it is a column of values


def stacked(table: dict) -> list[dict]:
    """Two tables printed one above the other under one caption come back as one, the second's
    line of headings as a row. That row starts a new table: its label and every cell are names,
    the cells unlike each other and unlike anything else in their columns, and each column a column
    of numbers, of two rows or more, both above the row and below it. The same rule as `kb.pipeline.structure.pdf.stacked`, on this
    arm's shape of a table."""
    rows = table["rows"]

    def starts(value: str) -> bool:
        return value.strip()[:1].isdigit() or (value.strip()[:1] in "-+\u2212\u00b1(<>~" and any(ch.isdigit() for ch in value[:4]))

    def named(value: str) -> bool:
        return any(ch.isalpha() for ch in value) and not starts(value)

    def numeric(column: list[str]) -> bool:
        filled = [c for c in column if c.strip()]
        return bool(filled) and len([c for c in filled if starts(c)]) >= MOSTLY * len(filled)

    def names(r: int) -> bool:
        cells = rows[r]["cells"]
        label = rows[r]["label"].strip()
        stub_ok = not label or named(label)
        return len(cells) >= 2 and stub_ok and all(named(c) for c in cells)

    for r in range(len(rows) - 3, 1, -1):  # the lowest line of headings first
        cells = [c.strip() for c in rows[r]["cells"]]
        if not names(r) or len({c.lower() for c in cells}) < len(cells):
            continue
        said = {(i, c.strip().lower()) for k, row in enumerate(rows) if k != r for i, c in enumerate(row["cells"])}
        said |= {(i, column["header"].strip().lower()) for i, column in enumerate(table["columns"])}
        if any((i, c.lower()) in said for i, c in enumerate(cells)):
            continue
        start = next((k + 1 for k in range(r - 1, -1, -1) if names(k)), 0)
        parts = (rows[start:r], rows[r + 1 :])
        columns = [[row["cells"][i] for row in part if i < len(row["cells"])] for part in parts for i in range(len(cells))]
        if all(len(part) >= 2 for part in parts) and all(numeric(column) for column in columns):
            below = {**table, "columns": [{"group": "", "header": c} for c in cells], "rows": rows[r + 1 :]}
            return [*stacked({**table, "rows": rows[:r]}), below]
    return [table]


def table_cells(tables: list[dict], cfg: dict) -> list[dict]:
    """A value's row labels are the row's group and label, then the row's cells in label columns
    to the left of the value. `system` is the row's own label."""
    cells = []
    for t in [part for table in tables for part in stacked(table)]:
        labels = label_columns(t) if cfg["numeric_only"] else set()
        for row in t["rows"]:
            for i, (column, value) in enumerate(zip(t["columns"], row["cells"])):
                value = value.strip()
                if not value or (cfg["numeric_only"] and not is_number(value)):
                    continue
                own = parts(row["group"], row["label"])
                more = [row["cells"][j].strip() for j in sorted(labels) if j < i and row["cells"][j].strip()
                        and not is_number(row["cells"][j])]
                cells.append({"value": value, "row": [*own, *more], "system": (own or [None])[-1],
                              "columns": parts(column["group"], column["header"]), "caption": t["caption"]})
    return cells


def grounded(cells: list[dict], words: list[dict], cfg: dict) -> list[dict]:
    if not cfg["ground"] or len(words) < cfg["min_text_words"]:
        return cells
    layer = pages.squash("".join(w["text"] for w in words))

    def printed(value: str) -> bool:
        # a cell may be printed over several lines (a value with its interval under it), with other
        # columns' words between its parts in reading order: each part is then on the page by itself
        return pages.squash(value) in layer or all(pages.squash(part) in layer for part in value.split())

    return [c for c in cells if printed(c["value"])]


def extract(folder: Path, prepass_dir: Path, config: dict, session, repeat: int) -> list[dict]:
    cfg = {**DEFAULTS, **config}
    model = (config.get("models") or MODELS)[0]
    system = (HERE / PROMPT).read_text()
    preds = []
    only = pages.only_tables(folder)
    for path, rel, number, _, page, words, lines in pages.walk(folder, cfg["x_tolerance"], cfg["line_slack"],
                                                              pages.figures_only(folder)):
        wanted = only.get(rel)
        if wanted is not None and not wanted & {pages.table_name(l["text"]) for l in lines}:
            continue  # the markup holds this page's tables with their rows
        cells, sent = None, pages.has_table(lines, cfg["min_rows"])
        if sent:
            content = [pages.page_image(path, number, page, cfg["dpi"])]
            if cfg["text_layer"]:
                content.append({"type": "text", "text": "Text layer of this page, one line per printed line:\n"
                                + "\n".join(l["text"] for l in lines)})
            answer = session.ask(model, system, content, SCHEMA, repeat, effort=cfg.get("effort", "high"),
                                 max_tokens=32000)
            if answer["data"] is not None:
                tables = [t for t in answer["data"]["tables"] if wanted is None or pages.table_name(t["caption"]) in {*wanted, ""}]
                cells = grounded(table_cells(tables, cfg), words, cfg)
        if cells is None:
            rules = cfg["other_pages"] == "rules" or (cfg["other_pages"] == "failed" and sent)
            cells = [{**c, "row": parts("", c["row"]), "columns": parts("", c["columns"])}
                     for c in (pdf_rules.page_cells(words, cfg) if rules else [])]
        for cell in cells:
            preds.append({
                "pred_id": f"m{len(preds):07d}", "kind": "table", "file": rel, "table_ref": None, "address": None,
                "value": cell["value"], "labels": [*cell["row"], *cell["columns"]],
                "row_labels": cell["row"], "column_labels": cell["columns"],
                "context": cell.get("caption") or None, "figure_id": None, "panel": None,
                "metric": None, "system": cell.get("system") or (cell["row"] or [None])[-1], "unit": None, "metric_concept": None,
            })
    return preds

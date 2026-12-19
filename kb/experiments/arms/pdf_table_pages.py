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


def table_cells(tables: list[dict], cfg: dict) -> list[dict]:
    cells = []
    for t in tables:
        for row in t["rows"]:
            for column, value in zip(t["columns"], row["cells"]):
                value = value.strip()
                # "613,371 ± 22,439" is one number: the pattern is written for values without spaces
                if not value or (cfg["numeric_only"] and not pdf_rules.NUMERIC.match("".join(value.split()))):
                    continue
                cells.append({"value": value, "row": parts(row["group"], row["label"]),
                              "columns": parts(column["group"], column["header"]), "caption": t["caption"]})
    return cells


def grounded(cells: list[dict], words: list[dict], cfg: dict) -> list[dict]:
    if not cfg["ground"] or len(words) < cfg["min_text_words"]:
        return cells
    layer = pages.squash("".join(w["text"] for w in words))
    return [c for c in cells if pages.squash(c["value"]) in layer]


def extract(folder: Path, prepass_dir: Path, config: dict, session, repeat: int) -> list[dict]:
    cfg = {**DEFAULTS, **config}
    model = (config.get("models") or MODELS)[0]
    system = (HERE / PROMPT).read_text()
    preds = []
    for path, rel, number, _, page, words, lines in pages.walk(folder, cfg["x_tolerance"], cfg["line_slack"],
                                                              pages.figures_only(folder)):
        cells, sent = None, pages.has_table(lines, cfg["min_rows"])
        if sent:
            content = [pages.page_image(path, number, page, cfg["dpi"])]
            if cfg["text_layer"]:
                content.append({"type": "text", "text": "Text layer of this page, one line per printed line:\n"
                                + "\n".join(l["text"] for l in lines)})
            answer = session.ask(model, system, content, SCHEMA, repeat, effort=cfg.get("effort", "high"),
                                 max_tokens=32000)
            if answer["data"] is not None:
                cells = grounded(table_cells(answer["data"]["tables"], cfg), words, cfg)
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
                "metric": None, "system": (cell["row"] or [None])[-1], "unit": None, "metric_concept": None,
            })
    return preds

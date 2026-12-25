"""Arm: numbers printed inside figures, read by a model from the page image.

A page is sent when it has a figure caption, or is a one-page figure file (`pages.has_figure`).
The model returns each data value printed in a figure (heatmap cells, bar and point labels) with
the figure, panel and the labels that identify it. Axis ticks, legends and scales are not asked
for. Where the figure is drawn as text (most values the model returns are in the page's text
layer), a value that is not in the text layer is dropped; an image-only figure skips that check.

A page whose answer is cut off at the length limit gives nothing (a dense heatmap of several
hundred cells). Such a page is asked once more for the same values as grids, a row of cells for
each row label, which takes about a tenth of the length.
"""
from __future__ import annotations

from pathlib import Path

import llm
from arms import pages, pdf_rules

NAME = "figure-values"
MODELS = ["claude-opus-5-5"]
PROMPT = "prompts/figure_values.md"
PROMPTS = ("prompts/figure_grids.md",)
PARTS = (pages, pdf_rules)
HERE = Path(__file__).resolve().parents[1]
DEFAULTS = {"x_tolerance": 1.0, "line_slack": 3, "dpi": 200, "ground": True, "vector_share": 0.8}

SCHEMA = {
    "type": "object",
    "properties": {"figures": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "figure": {"type": "string"},
            "values": {"type": "array", "items": {
                "type": "object",
                "properties": {"panel": {"type": "string"}, "value": {"type": "string"}, "row": {"type": "string"},
                               "column": {"type": "string"}, "metric": {"type": "string"}},
                "required": ["panel", "value", "row", "column", "metric"], "additionalProperties": False}},
            # asked after the values, so that listing them is the answer's first and main work
            "panels": {"type": "array", "items": {
                "type": "object",
                "properties": {"panel": {"type": "string"}, "title": {"type": "string"}},
                "required": ["panel", "title"], "additionalProperties": False}},
        },
        "required": ["figure", "values", "panels"], "additionalProperties": False}}},
    "required": ["figures"],
    "additionalProperties": False,
}

GRIDS = {
    "type": "object",
    "properties": {"grids": {"type": "array", "items": {
        "type": "object",
        "properties": {
            "figure": {"type": "string"}, "panel": {"type": "string"}, "title": {"type": "string"},
            "metric": {"type": "string"},
            "columns": {"type": "array", "items": {"type": "string"}},
            "rows": {"type": "array", "items": {
                "type": "object",
                "properties": {"label": {"type": "string"}, "cells": {"type": "array", "items": {"type": "string"}}},
                "required": ["label", "cells"], "additionalProperties": False}},
        },
        "required": ["figure", "panel", "title", "metric", "columns", "rows"], "additionalProperties": False}}},
    "required": ["grids"],
    "additionalProperties": False,
}
GRID_TOKENS = 16000


def from_grids(grids: list[dict]) -> list[dict]:
    """Grids in the shape of the first answer: figures, each with its values."""
    figures: dict[str, list[dict]] = {}
    titles: dict[str, dict[str, str]] = {}
    for g in grids:
        values = figures.setdefault(g["figure"], [])
        titles.setdefault(g["figure"], {}).setdefault(g["panel"], g.get("title") or "")
        for row in g["rows"]:
            for i, cell in enumerate(row["cells"]):
                if cell.strip():
                    values.append({"panel": g["panel"], "value": cell, "row": row["label"],
                                   "column": g["columns"][i] if i < len(g["columns"]) else "", "metric": g["metric"]})
    return [{"figure": figure, "panels": [{"panel": p, "title": t} for p, t in titles[figure].items()], "values": values}
            for figure, values in figures.items()]


def titled(fig: dict) -> dict[str, str]:
    """{panel letter: the title printed over it} for the panels of a figure that print one.

    Three confusion matrices side by side print the same row and column labels; only the title over
    each ("B. WGS (SCNA)") says whose results it holds. The page's text layer has no such title when
    the figure is an image, so it is asked of the model that sees the image."""
    return {(p.get("panel") or "").strip(): t for p in fig.get("panels") or [] if (t := (p.get("title") or "").strip())}


def grounded(values: list[dict], words: list[dict], cfg: dict) -> list[dict]:
    """Keeps a panel's values found in the text layer when the panel is drawn as text; all of them
    otherwise. A figure can have one panel drawn as text and the next as an image, and a panel that
    is an image still has some of its numbers elsewhere on the page, so each panel is judged alone
    and only one whose values are nearly all in the text layer loses the rest as misread."""
    if not cfg["ground"] or not values:
        return values
    tokens = {pages.squash(w["text"]) for w in words}
    panels: dict[str, list[bool]] = {}
    for v in values:
        panels.setdefault(v["panel"], []).append(pages.squash(v["value"]) in tokens)
    as_text = {panel for panel, found in panels.items() if sum(found) >= cfg["vector_share"] * len(found)}
    return [v for v in values if v["panel"] not in as_text or pages.squash(v["value"]) in tokens]


def extract(folder: Path, prepass_dir: Path, config: dict, session, repeat: int) -> list[dict]:
    cfg = {**DEFAULTS, **config}
    model = (config.get("models") or MODELS)[0]
    system = (HERE / PROMPT).read_text()
    preds = []
    earlier = pages.earlier_names(folder)
    for path, rel, number, count, page, words, lines in pages.walk(folder, cfg["x_tolerance"], cfg["line_slack"]):
        if not pages.has_figure(lines, path, count):
            continue
        was = pages.earlier_name(earlier, rel)
        content = [pages.page_image(path, number, page, cfg["dpi"]),
                   llm.named_text(f"File name: {path.name}", f"File: {pages.file_sha(path)}",
                                  [f"File name: {Path(was).name}"] if was else [])]
        answer = session.ask(model, system, content, SCHEMA, repeat, effort=cfg.get("effort", "high"),
                             max_tokens=32000)
        figures = (answer["data"] or {}).get("figures", [])
        if answer.get("stop_reason") == "max_tokens":
            again = session.ask(model, (HERE / PROMPTS[0]).read_text(), content, GRIDS, repeat,
                                effort=cfg.get("effort", "high"), max_tokens=GRID_TOKENS)
            figures = from_grids((again["data"] or {}).get("grids", []))
        for fig in figures:
            titles = titled(fig)
            for v in grounded(fig["values"], words, cfg):
                if not v["value"].strip():
                    continue
                # the panel's title stands over the whole panel, as a group heading stands over rows
                title = titles.get((v["panel"] or "").strip(), "")
                over = [title] if title and title not in (v["row"], v["column"], v["metric"]) else []
                preds.append({
                    "pred_id": f"f{len(preds):07d}", "kind": "figure", "file": rel, "table_ref": None, "address": None,
                    "value": v["value"].strip(), "labels": [*over, *(x for x in (v["row"], v["column"]) if x)],
                    "row_labels": [*over, *([v["row"]] if v["row"] else [])], "column_labels": [v["column"]] if v["column"] else [],
                    "context": None, "figure_id": fig["figure"], "panel": v["panel"] or None,
                    "panel_title": title or None, "metric": v["metric"] or None, "system": None, "unit": None, "metric_concept": None,
                })
    return preds

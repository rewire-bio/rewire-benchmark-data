"""Arm: numbers printed in figures that are drawn as text, read from the text layer. No model.

On a page with a figure caption, the figure is taken to be the area above its caption, down from
the previous caption or the top of the page. Every numeric token there, on a line that is mostly
numbers or holds at most `max_words` words, is a value of that figure. No labels are read and axis
ticks are not told apart from data, so this arm shows what the text layer alone gives for figures.
"""
from __future__ import annotations

from pathlib import Path

from arms import pages, pdf_rules

NAME = "figure-rules"
MODELS: list[str] = []
PARTS = (pages, pdf_rules)
DEFAULTS = {"x_tolerance": 1.0, "line_slack": 3, "max_words": 3}


def figure_cells(lines: list[dict], cfg: dict) -> list[dict]:
    cells, start = [], 0
    for i, line in enumerate(lines):
        figure = pages.FIGURE_CAPTION.match(line["text"])
        if figure:
            for body in lines[start:i]:
                if pdf_rules.is_data(body) or len(body["words"]) <= cfg["max_words"]:
                    cells += [{"value": w["text"], "figure": figure.group(0)} for w in body["numeric"]]
        if figure or pdf_rules.CAPTION.match(line["text"]):
            start = i + 1
    return cells


def extract(folder: Path, prepass_dir: Path, config: dict) -> list[dict]:
    cfg = {**DEFAULTS, **config}
    preds = []
    for _, rel, _, _, _, _, lines in pages.walk(folder, cfg["x_tolerance"], cfg["line_slack"]):
        for cell in figure_cells(lines, cfg):
            preds.append({
                "pred_id": f"g{len(preds):07d}", "kind": "figure", "file": rel, "table_ref": None, "address": None,
                "value": cell["value"], "labels": [], "context": None, "figure_id": cell["figure"], "panel": None,
                "metric": None, "system": None, "unit": None, "metric_concept": None,
            })
    return preds

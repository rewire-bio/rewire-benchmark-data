"""Arm: numbers printed inside figures, read by a model from the page image.

A page is sent when it has a figure caption, or is a one-page figure file (`pages.has_figure`).
The model returns each data value printed in a figure (heatmap cells, bar and point labels) with
the figure, panel and the labels that identify it. Axis ticks, legends and scales are not asked
for. Where the figure is drawn as text (most values the model returns are in the page's text
layer), a value that is not in the text layer is dropped; an image-only figure skips that check.
"""
from __future__ import annotations

from pathlib import Path

import llm
from arms import pages, pdf_rules

NAME = "figure-values"
MODELS = ["claude-opus-5-5"]
PROMPT = "prompts/figure_values.md"
PARTS = (pages, pdf_rules)
HERE = Path(__file__).resolve().parents[1]
DEFAULTS = {"x_tolerance": 1.0, "line_slack": 3, "dpi": 200, "ground": True, "vector_share": 0.5}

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
        },
        "required": ["figure", "values"], "additionalProperties": False}}},
    "required": ["figures"],
    "additionalProperties": False,
}


def grounded(values: list[dict], words: list[dict], cfg: dict) -> list[dict]:
    """Keeps values found in the text layer when the figure is drawn as text; all of them otherwise."""
    if not cfg["ground"] or not values:
        return values
    tokens = {pages.squash(w["text"]) for w in words}
    found = [v for v in values if pages.squash(v["value"]) in tokens]
    return found if len(found) >= cfg["vector_share"] * len(values) else values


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
        for fig in (answer["data"] or {}).get("figures", []):
            for v in grounded(fig["values"], words, cfg):
                if not v["value"].strip():
                    continue
                preds.append({
                    "pred_id": f"f{len(preds):07d}", "kind": "figure", "file": rel, "table_ref": None, "address": None,
                    "value": v["value"].strip(), "labels": [x for x in (v["row"], v["column"]) if x],
                    "row_labels": [v["row"]] if v["row"] else [], "column_labels": [v["column"]] if v["column"] else [],
                    "context": None, "figure_id": fig["figure"], "panel": v["panel"] or None,
                    "metric": v["metric"] or None, "system": None, "unit": None, "metric_concept": None,
                })
    return preds

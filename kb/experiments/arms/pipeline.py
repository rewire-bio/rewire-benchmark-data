"""Arm: the four model steps together, one reader per kind of source.

Parser tables with the cells of result columns only (column_roles), PDF tables from the page image
with rules on the other pages (pdf_table_pages), numbers printed in figures (figure_values) and
results in running text (text_results). Each step is the arm of the same name, unchanged, so with
their answers in the cache this arm costs nothing to run and its entry shows what the steps reach
as one pipeline.
"""
from __future__ import annotations

from pathlib import Path

import grid

from arms import captions, column_roles, figure_values, grid_cells, pages, pdf_rules, pdf_table_pages, text_results

NAME = "pipeline"
HERE = Path(__file__).resolve().parents[1]
MODELS = ["claude-opus-5-5"]
STEPS = (column_roles, pdf_table_pages, figure_values, text_results)
PARTS = (*STEPS, grid_cells, pdf_rules, pages, captions, grid)
PROMPTS = tuple(p for step in STEPS for p in (step.PROMPT, *getattr(step, "PROMPTS", ())))


def extract(folder: Path, prepass_dir: Path, config: dict, session, repeat: int) -> list[dict]:
    preds = []
    caption_of = captions.Captions(folder)
    for step in STEPS:
        for p in step.extract(folder, prepass_dir, config, session, repeat):
            preds.append({**p, "pred_id": f"{step.NAME}:{p['pred_id']}", "caption": caption_of(p) or p.get("caption")})
    return grid_cells.joint(preds)

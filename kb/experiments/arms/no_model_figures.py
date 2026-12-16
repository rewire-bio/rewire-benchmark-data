"""Arm: every no-model reader together. Parser tables, PDF tables by geometry, figures drawn as text."""
from __future__ import annotations

from pathlib import Path

from arms import figure_rules, grid_cells, pages, pdf_rules

NAME = "no-model-figures"
MODELS: list[str] = []
PARTS = (grid_cells, pdf_rules, figure_rules, pages)


def extract(folder: Path, prepass_dir: Path, config: dict) -> list[dict]:
    preds = []
    for part in (grid_cells, pdf_rules, figure_rules):
        for p in part.extract(folder, prepass_dir, config):
            preds.append({**p, "pred_id": f"{part.NAME}:{p['pred_id']}"})
    return preds

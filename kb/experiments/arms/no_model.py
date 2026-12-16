"""Arm: the two no-model readers together. Parser tables from the grid, PDF tables by geometry."""
from __future__ import annotations

from pathlib import Path

from arms import grid_cells, pdf_rules

NAME = "no-model"
MODELS: list[str] = []
PARTS = (grid_cells, pdf_rules)


def extract(folder: Path, prepass_dir: Path, config: dict) -> list[dict]:
    preds = []
    for part in PARTS:
        for p in part.extract(folder, prepass_dir, config):
            preds.append({**p, "pred_id": f"{part.NAME}:{p['pred_id']}"})
    return preds

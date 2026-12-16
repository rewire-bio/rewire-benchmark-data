"""Arm: what the curated store already holds for a paper. No model, no reading of the sources.

Every result record whose source_ids include the paper's source id becomes a prediction: its
printed value, with its name, metric qualifier and free-text source locator as labels. This puts
the database built by hand over many harness versions in the same table as the readers that are
meant to replace it. The store keeps selected results, not every cell, so its recall here is a
measure of coverage and its precision a measure of whether what it holds is in the paper.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

NAME = "store-results"
MODELS: list[str] = []
ROOT = Path(__file__).resolve().parents[3]
RESULTS = ROOT / "data/evidence/results"
GOLD = ROOT / "kb/gold/dev"
FIGURE = re.compile(r"^((?:Supplementary |Extended Data )?Fig(?:ure|\.)?\s*S?\d+)\s*([A-Za-z])?\b", re.I)

_by_source: dict[str, list[dict]] | None = None


def by_source(results_dir: Path) -> dict[str, list[dict]]:
    out: dict[str, list[dict]] = {}
    for path in sorted(results_dir.glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                rec = json.loads(line)
                for sid in rec.get("source_ids") or []:
                    out.setdefault(sid, []).append(rec)
    return out


def prediction(rec: dict) -> dict:
    a = rec.get("attributes") or {}
    locator = a.get("source_locator") or ""
    fig = FIGURE.match(locator)
    return {
        "pred_id": rec["id"], "kind": "figure" if fig else "table", "file": None, "table_ref": None, "address": None,
        "value": a.get("printed_value") or "", "labels": [x for x in (locator, rec.get("name"), a.get("metric_qualifier")) if x],
        "context": locator or None, "figure_id": fig.group(1) if fig else None, "panel": (fig.group(2) if fig else None),
        "metric": a.get("metric"), "system": None, "unit": a.get("unit"), "metric_concept": None,
    }


def extract(folder: Path, prepass_dir: Path, config: dict) -> list[dict] | None:
    global _by_source
    meta = Path(config.get("gold", GOLD)) / folder.name / "metadata.json"
    if not meta.is_file():
        return None
    if _by_source is None or config.get("results"):
        _by_source = by_source(Path(config.get("results", RESULTS)))
    records = _by_source.get(json.loads(meta.read_text())["source_id"], [])
    return [prediction(r) for r in sorted(records, key=lambda r: r["id"])] if records else None

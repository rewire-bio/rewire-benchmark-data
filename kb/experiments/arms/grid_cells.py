"""Arm: every data cell of every machine-readable table, straight from the pre-pass grid. No model.

Sampled tables emit only the pre-pass sample, which grid.py fixes from the DOI and the address
before any gold exists. The arm says nothing about which cells are results.
"""
from __future__ import annotations

import json
from pathlib import Path

NAME = "grid-cells"
MODELS: list[str] = []


def address_of(locator: dict) -> str | None:
    if locator.get("kind") == "spreadsheet":
        return locator.get("cell")
    if locator.get("kind") == "markup_table":
        return f"r{locator['row']}c{locator['col']}"
    return None


def table_key(locator: dict) -> str | None:
    if locator.get("kind") == "spreadsheet":
        return f"{locator['file']}!{locator['sheet']}"
    if locator.get("kind") == "markup_table":
        return f"{locator['file']}#{locator['table_id']}"
    return None


def extract(folder: Path, prepass_dir: Path, config: dict) -> list[dict]:
    prepass = json.loads((prepass_dir / "prepass.json").read_text())
    sample = {}
    for fl in prepass["floor"]:
        # The sample exists to bound gold labelling. With max_table_cells set, a table at or under
        # that size is read whole and only larger tables keep their sample.
        whole = config.get("max_table_cells") and (fl.get("size") or {}).get("data_cells", 0) <= config["max_table_cells"]
        if fl.get("sampled_addresses") is not None and not whole:
            sample[fl["table_locator"]] = {a.split("!")[-1] for a in fl["sampled_addresses"]}
    preds = []
    with (prepass_dir / "grid.jsonl").open() as fh:
        for line in fh:
            cell = json.loads(line)
            if cell.get("role") != "data":
                continue
            loc = cell["locator"]
            key, addr = table_key(loc), address_of(loc)
            if key in sample and addr not in sample[key]:
                continue
            preds.append({
                "pred_id": f"g{len(preds):07d}", "kind": "table", "file": loc.get("file"), "table_ref": key,
                "address": addr, "value": cell["value"] + (cell.get("marker") or ""),
                "labels": list(cell.get("row_labels") or []) + list(cell.get("column_headers") or []),
                "row_labels": list(cell.get("row_labels") or []), "column_labels": list(cell.get("column_headers") or []),
                "context": None, "figure_id": None, "panel": None,
                "metric": None, "system": None, "unit": None, "metric_concept": None,
            })
    return preds

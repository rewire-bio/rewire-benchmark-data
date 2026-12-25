"""Arm: every data cell of every machine-readable table, straight from the pre-pass grid. No model.

Sampled tables emit only the pre-pass sample, which grid.py fixes from the DOI and the address
before any gold exists. The arm says nothing about which cells are results.
"""
from __future__ import annotations

import json
import re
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
    preds, place = [], {}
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
            place[preds[-1]["pred_id"]] = position(loc)
    tables: dict[str, list[dict]] = {}
    for pred in preds:
        tables.setdefault(pred["table_ref"], []).append(pred)
    for cells in tables.values():
        title_apart(cells)
        label_columns(cells, place)
    return preds


NUMBER = re.compile(r"^[\s<>~≤≥±+\-−]*\d[\d.,eE+\-−%×x^ ]*$")
# A column header that says its column names what was evaluated.
NAMES_SYSTEM = re.compile(r"^(caller|method|model|tool|algorithm|approach|predictor|classifier|software|pipeline|program)s?$", re.I)


SLASHED = re.compile(r"\s*/\s*")
BRACKETED = re.compile(r"^(.*[(\[])([^()\[\]]*/[^()\[\]]*)([)\]].*)$")


def names_of(heading: str) -> list[str]:
    """The names a heading gives, when it names several measures with a slash. A slash inside a
    bracket splits only what the bracket holds, and each part keeps the words around it:
    "Net speedup (raw / steady)" is "Net speedup (raw)" and "Net speedup (steady)"."""
    depth, cuts = 0, []
    for at, ch in enumerate(heading):
        depth += (ch in "([") - (ch in ")]")
        if ch == "/" and depth == 0:
            cuts.append(at)
    if cuts:
        return [heading[a + 1 : b].strip() for a, b in zip([-1, *cuts], [*cuts, len(heading)])]
    inside = BRACKETED.match(heading)
    if inside and "/" not in inside[1] + inside[3]:
        return [f"{inside[1]}{part}{inside[3]}" for part in SLASHED.split(inside[2].strip())]
    return [heading]


def joint(preds: list[dict]) -> list[dict]:
    """A column headed for two measures at once ("nAUC (%) / FH (%)") prints two numbers in each
    cell ("62.1 / 30.4"). Such a cell is as many values as its heading has names: each number goes
    under its own name, at the cell's address. A heading is split only where every part of it has
    letters and the cell has a number for each, so a fraction under one name ("12/40" under "Solved")
    and a date stay whole."""
    out = []
    for p in preds:
        names = names_of(str((p.get("column_labels") or [""])[-1]).strip())
        numbers = SLASHED.split(str(p.get("value") or "").strip())
        told = len(names) > 1 and len(names) == len(numbers)
        if p.get("kind") != "table" or not told or not all(NUMBER.match(n) for n in numbers) or not all(
            re.search(r"[^\W\d_]", n) for n in names
        ):
            out.append(p)
            continue
        for at, (name, number) in enumerate(zip(names, numbers), 1):
            columns = [*p["column_labels"][:-1], name]
            out.append({**p, "pred_id": f"{p['pred_id']}.{at}", "value": number, "column_labels": columns,
                        "labels": [*(p.get("row_labels") or []), *columns], "metric": name})  # fmt: skip
    return out


def position(locator: dict) -> tuple[int, int] | None:
    """(row, column) of a cell, for cells of a spreadsheet or a markup table."""
    if locator.get("kind") == "markup_table":
        return locator["row"], locator["col"]
    m = re.match(r"([A-Z]+)(\d+)$", locator.get("cell") or "")
    if not m:
        return None
    col = 0
    for ch in m.group(1):
        col = col * 26 + ord(ch) - 64
    return int(m.group(2)), col


def title_apart(cells: list[dict]) -> None:
    """A sheet's title, typed above the header row, reads as the top header of every column. It is
    the table's caption: taken out of the column labels and kept as `caption`, and as `context`,
    which the gold scorer reads when it decides whether a value is outside a table's sample."""
    tops = {(c["column_labels"] or [""])[0] for c in cells}
    if len(tops) != 1 or len(cells) < 2 or any(len(c["column_labels"]) < 2 for c in cells):
        return
    title = tops.pop()
    if len({tuple(c["column_labels"]) for c in cells}) < 2 or not title.strip():
        return
    for c in cells:
        c["column_labels"] = c["column_labels"][1:]
        c["labels"] = [*c["row_labels"], *c["column_labels"]]
        c["caption"] = c["context"] = title.strip()


def label_columns(cells: list[dict], place: dict) -> None:
    """A column of names to the right of a numeric column (dataset, its size, then the tool) is not
    among the leading label columns. Its text labels the numbers to its right in the same row, and
    is the system when its header says so."""
    by_col: dict[int, list[dict]] = {}
    for c in cells:
        if place.get(c["pred_id"]):
            by_col.setdefault(place[c["pred_id"]][1], []).append(c)
    names = [col for col, members in sorted(by_col.items())
             if sum(not NUMBER.match(m["value"]) for m in members) > 0.6 * len(members)]
    for col in names:
        header = (by_col[col][0]["column_labels"] or [""])[-1].strip()
        text = {place[m["pred_id"]][0]: m["value"].strip() for m in by_col[col] if not NUMBER.match(m["value"])}
        for other, members in by_col.items():
            if other <= col or other in names:
                continue
            for m in members:
                name = text.get(place[m["pred_id"]][0])
                if name:
                    m["row_labels"] = [*m["row_labels"], name]
                    m["labels"] = [*m["row_labels"], *m["column_labels"]]
                    if NAMES_SYSTEM.match(header):
                        m["system"] = name

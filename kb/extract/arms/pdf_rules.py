"""Arm: PDF tables read from the text layer by geometry. No model.

Each numeric token on a line that also holds other tokens is a cell. Its row label is the text
left of the first number on the line. Its column headers are the words above it, within
`header_lines` non-numeric lines, that overlap it horizontally, plus any block label line among
them (a line of running words with no column gap). With `pages: "captioned"` only pages
with a line starting "Table N" are read.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

NAME = "pdf-rules"
MODELS: list[str] = []
DEFAULTS = {"x_tolerance": 1.0, "pages": "all", "header_lines": 4, "column_slack": 12, "line_slack": 3, "block_gap": 8}

NUMERIC = re.compile(r"^[\(\[]?[-−+±]?\d[\d,]*(\.\d+)?%?([±/(\[][-−+\d.,%]+[)\]]?)*[)\]]?[*†‡§¶#a-z]?$")
CAPTION = re.compile(r"^(Supplementary |Extended Data |Supp\. )?Table\s*S?\d+", re.I)


def lines_of(words: list[dict], slack: float) -> list[dict]:
    lines: list[dict] = []
    for w in sorted(words, key=lambda w: ((w["top"] + w["bottom"]) / 2, w["x0"])):
        cy = (w["top"] + w["bottom"]) / 2
        if lines and abs(lines[-1]["cy"] - cy) <= slack:
            lines[-1]["words"].append(w)
        else:
            lines.append({"cy": cy, "words": [w]})
    for line in lines:
        line["words"].sort(key=lambda w: w["x0"])
        line["numeric"] = [w for w in line["words"] if NUMERIC.match(w["text"])]
        line["text"] = " ".join(w["text"] for w in line["words"])
    return lines


def is_block_label(line: dict, cfg: dict) -> bool:
    """A line of running words with no number and no column gap: a label for the rows below it."""
    ws = line["words"]
    return not line["numeric"] and all(b["x0"] - a["x1"] <= cfg["block_gap"] for a, b in zip(ws, ws[1:]))


def page_cells(words: list[dict], cfg: dict) -> list[dict]:
    """Cells of one page as {value, row, columns}."""
    lines = lines_of(words, cfg["line_slack"])
    if cfg["pages"] == "captioned" and not any(CAPTION.match(l["text"]) for l in lines):
        return []
    cells = []
    for i, line in enumerate(lines):
        if not line["numeric"] or len(line["words"]) < 2:
            continue
        first = min(line["words"].index(w) for w in line["numeric"])
        row = " ".join(w["text"] for w in line["words"][:first])
        headers, k = [], i - 1
        while k >= 0 and len(headers) < cfg["header_lines"] and not CAPTION.match(lines[k]["text"]):
            if len(lines[k]["numeric"]) * 2 < len(lines[k]["words"]):
                headers.append(lines[k])
            k -= 1
        for w in line["numeric"]:
            cols = []
            for h in headers:
                cols += [x["text"] for x in h["words"]
                         if x["x1"] >= w["x0"] - cfg["column_slack"] and x["x0"] <= w["x1"] + cfg["column_slack"]]
                if is_block_label(h, cfg):
                    cols += [x["text"] for x in h["words"]]
            cells.append({"value": w["text"], "row": row, "columns": " ".join(cols)})
    return cells


def extract(folder: Path, prepass_dir: Path, config: dict) -> list[dict]:
    import pdfplumber
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    cfg = {**DEFAULTS, **config}
    preds = []
    for path in sorted(folder.rglob("*.pdf")):
        rel = path.relative_to(folder).as_posix()
        with pdfplumber.open(path) as pdf:
            for page in pdf.pages:
                for cell in page_cells(page.extract_words(x_tolerance=cfg["x_tolerance"]), cfg):
                    preds.append({
                        "pred_id": f"p{len(preds):07d}", "kind": "table", "file": rel, "table_ref": None,
                        "address": None, "value": cell["value"], "labels": [cell["row"], cell["columns"]],
                        "context": None, "figure_id": None, "panel": None,
                        "metric": None, "system": cell["row"] or None, "unit": None, "metric_concept": None,
                    })
    return preds

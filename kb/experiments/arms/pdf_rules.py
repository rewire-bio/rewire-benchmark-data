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
DEFAULTS = {"x_tolerance": 1.0, "pages": "all", "header_lines": 5, "column_slack": 12, "line_slack": 3, "block_gap": 8,
            "spanning_headers": True, "table_headers": True}

# One printed number, spaces taken out: a sign, digits, a percent sign, then any spread, counts or
# interval behind it ("±0.02", "(±0.003)", "/833", "(36%–43%)", "[0.97–1.00]"), and a footnote mark at the
# end or straight after the percent sign ("16%b(13%–20%)"). An interval joins its ends with any dash.
NUMERIC = re.compile(r"^[\(\[]?[-−+±]?\d[\d,]*(\.\d+)?%?[a-z]?([±/(\[][-−–—+±\d.,%]+[)\]]?)*[)\]]?[*†‡§¶#a-z]?$")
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


def phrases(line: dict, cfg: dict) -> list[dict]:
    """Runs of words with no column gap between them, each with its horizontal centre."""
    out: list[dict] = []
    for w in line["words"]:
        if out and w["x0"] - out[-1]["x1"] <= cfg["block_gap"]:
            out[-1]["words"].append(w["text"])
            out[-1]["x1"] = w["x1"]
        else:
            out.append({"words": [w["text"]], "x0": w["x0"], "x1": w["x1"]})
    for ph in out:
        ph["cx"] = (ph["x0"] + ph["x1"]) / 2
    return out


def spanning_header(line: dict, word: dict, cfg: dict) -> list[str]:
    """A group header centred over several columns: the nearest phrase of a header line that has at
    least two, when the cell lies within half the spacing of the phrases from its centre."""
    ph = [p for p in phrases(line, cfg) if not NUMERIC.match(" ".join(p["words"]))]
    if len(ph) < 2:
        return []
    spacing = min(b["cx"] - a["cx"] for a, b in zip(ph, ph[1:]))
    cx = (word["x0"] + word["x1"]) / 2
    best = min(ph, key=lambda p: abs(p["cx"] - cx))
    return best["words"] if abs(best["cx"] - cx) <= spacing / 2 + cfg["column_slack"] else []


def is_data(line: dict) -> bool:
    return len(line["numeric"]) * 2 >= len(line["words"])


def table_context(lines: list[dict], i: int, cfg: dict) -> tuple[list[str], list[dict]]:
    """The block label and the header lines for data row i.

    Walking up from the row: data rows are passed over; the nearest block label line on the way is
    the row's block label; the first line that is neither is the bottom of the table header, which
    is that line and the non-data lines directly above it, up to `header_lines` or a caption.
    With `table_headers` off, the header is simply the nearest `header_lines` non-data lines.
    """
    if not cfg["table_headers"]:
        headers, k = [], i - 1
        while k >= 0 and len(headers) < cfg["header_lines"] and not CAPTION.match(lines[k]["text"]):
            if not is_data(lines[k]):
                headers.append(lines[k])
            k -= 1
        return [], headers
    block, k = [], i - 1
    while k >= 0 and (is_data(lines[k]) or is_block_label(lines[k], cfg)) and not CAPTION.match(lines[k]["text"]):
        if not block and not is_data(lines[k]):
            block = [w["text"] for w in lines[k]["words"]]
        k -= 1
    headers = []
    while k >= 0 and len(headers) < cfg["header_lines"] and not is_data(lines[k]) and not CAPTION.match(lines[k]["text"]):
        headers.append(lines[k])
        k -= 1
    return block, headers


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
        block, headers = table_context(lines, i, cfg)
        for w in line["numeric"]:
            cols = list(block)
            for h in headers:
                over = [x["text"] for x in h["words"]
                        if x["x1"] >= w["x0"] - cfg["column_slack"] and x["x0"] <= w["x1"] + cfg["column_slack"]]
                if is_block_label(h, cfg):
                    over = [x["text"] for x in h["words"]]
                elif not over and cfg["spanning_headers"]:
                    over = spanning_header(h, w, cfg)
                cols += over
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
                        "row_labels": [cell["row"]] if cell["row"] else [],
                        "column_labels": [cell["columns"]] if cell["columns"] else [],
                        "context": None, "figure_id": None, "panel": None,
                        "metric": None, "system": cell["row"] or None, "unit": None, "metric_concept": None,
                    })
    return preds

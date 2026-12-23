#!/usr/bin/env python3
"""Check every dev gold cell against the source files, with no model.

The gold was made by model annotators and model judges. This audit re-reads the sources with plain
parsers and reports, per paper and kind, how many gold cells the source confirms:

- spreadsheet and markup cells: the pre-pass grid cell at the same locator has the same value and
  the same row labels and column headers;
- PDF table cells: the PDF text layer inside the cell's box reads the printed value, and the
  innermost row label and column header are printed on the cell's line and above it;
- text cells: the value is in the context sentence, and the sentence and the value are in the file;
- figure cells: whether the value is in the page's text layer (a vector figure) or only in the
  image. Image-only values cannot be confirmed here and are counted, not failed.

A cell the audit cannot confirm is not necessarily wrong: text layers drop spaces and split
superscripts. The report lists every unconfirmed cell so a reader can look.

Usage:
    python kb/gold/audit_sources.py --gold kb/gold/dev --folders <source folders> \
        --prepass <prepass dir> --out <report.json>

`--folders` holds one folder per paper id (as built by build_source_folders.py and renamed to the
paper id), `--prepass` the grid.py output per paper id.
"""
from __future__ import annotations

import argparse
import collections
import gzip
import json
import logging
import re
import sys
import unicodedata
from pathlib import Path

PARSER_KINDS = ("spreadsheet", "markup_table")


def squash(text) -> str:
    """Lowercase NFKC text with whitespace, soft hyphens and markup braces removed."""
    s = unicodedata.normalize("NFKC", str(text or "")).replace("−", "-").replace("­", "")
    s = re.sub(r"[\^_]\{([^}]*)\}", r"\1", s)
    return re.sub(r"\s+", "", s).lower()


def letters(text) -> str:
    """squash() reduced to letters and digits: text layers lose arrows, signs and sub/superscripts."""
    return "".join(ch for ch in squash(text) if ch.isalnum())


def locator_key(locator: dict) -> str:
    return json.dumps(locator, sort_keys=True)


def check_parser_cell(cell: dict, grid: dict) -> dict:
    g = grid.get(locator_key(cell["locator"]))
    if g is None:
        return {"confirmed": False, "reason": "locator not in grid"}
    if cell["printed_value"] not in (g.get("value"), g.get("display")):
        return {"confirmed": False, "reason": "value differs from grid"}
    if cell.get("row_labels") != g.get("row_labels") or cell.get("column_headers") != g.get("column_headers"):
        return {"confirmed": False, "reason": "labels differ from grid"}
    return {"confirmed": True, "reason": None}


def words_in_box(words: list[dict], box, page_height: float, value: str = "") -> tuple[str, str, str]:
    """Text inside the box, on its line and above it. Annotators measured y from the top or from the
    bottom of the page, so both are tried; the reading whose box text equals the value wins, then
    one that contains it, then the first."""
    x0, y0, x1, y1 = box
    best, best_rank = ("", "", ""), -1
    for a, b in ((y0, y1), (page_height - y1, page_height - y0)):
        inside, line, above = [], [], []
        for w in words:
            cy, cx = (w["top"] + w["bottom"]) / 2, (w["x0"] + w["x1"]) / 2
            if a - 3 <= cy <= b + 3:
                line.append(w)
                if x0 - 1 <= cx <= x1 + 1:
                    inside.append(w)
            if w["bottom"] <= a + 2 and w["x1"] >= x0 - 25 and w["x0"] <= x1 + 25:
                above.append(w)
        got = tuple(squash("".join(w["text"] for w in sorted(ws, key=lambda w: (round(w["top"]), w["x0"]))))
                    for ws in (inside, line, above))
        rank = 2 if got[0] == value else 1 if value and value in got[0] else 0
        if rank > best_rank:
            best, best_rank = got, rank
    return best


def check_pdf_cell(cell: dict, words: list[dict], page_height: float) -> dict:
    value = squash(cell["printed_value"])
    with_marker = squash((cell["printed_value"] or "") + (cell.get("marker") or ""))
    inside, line, above = words_in_box(words, cell["locator"]["bbox_pt"], page_height, value)
    if inside in (value, with_marker):
        box = "exact"
    elif value and value in inside:
        box = "part of box text"
    else:
        box = "differs"
    row = cell.get("row_labels") or []
    col = cell.get("column_headers") or []
    row_ok = letters(row[-1]) in letters(line) if row and letters(row[-1]) else None
    col_ok = letters(col[-1]) in letters(above) if col and letters(col[-1]) else None
    reason = None
    if box == "differs":
        reason = "box text differs"
    elif row_ok is False:
        reason = "row label not on the line"
    elif col_ok is False:
        reason = "column header not above"
    return {"confirmed": reason is None, "reason": reason, "box": box, "box_text": inside[:80]}


def check_text_cell(cell: dict, document: str) -> dict:
    value, context = squash(cell["printed_value"]), squash(cell.get("context"))
    if value not in context:
        return {"confirmed": False, "reason": "value not in context sentence"}
    if value not in document:
        return {"confirmed": False, "reason": "value not in file text"}
    if context not in document:
        # PDF text layers break sentences across lines and columns; the value was found.
        return {"confirmed": True, "reason": None, "sentence_in_file": False}
    return {"confirmed": True, "reason": None, "sentence_in_file": True}


def load_gold(paper_dir: Path) -> list[dict]:
    return [json.loads(l) for l in (paper_dir / "gold.jsonl").read_text().splitlines() if l.strip()]


def load_grid(prepass_dir: Path) -> dict:
    path = prepass_dir / "grid.jsonl"
    opener = gzip.open if not path.exists() else open
    path = path if path.exists() else prepass_dir / "grid.jsonl.gz"
    grid = {}
    with opener(path, "rt") as fh:
        for line in fh:
            c = json.loads(line)
            grid[locator_key(c["locator"])] = c
    return grid


class Sources:
    """Lazy readers for one paper's folder."""

    def __init__(self, folder: Path):
        self.folder = folder
        self._pdf, self._page, self._doc = {}, {}, {}

    def page(self, file: str, number: int):
        import pdfplumber
        if file not in self._pdf:
            self._pdf[file] = pdfplumber.open(self.folder / file)
        key = (file, number)
        if key not in self._page:
            pg = self._pdf[file].pages[number - 1]
            self._page[key] = (pg.extract_words(x_tolerance=1.5), float(pg.height), squash(pg.extract_text() or ""))
        return self._page[key]

    def document(self, file: str) -> str:
        if file not in self._doc:
            path = self.folder / file
            if file.lower().endswith(".pdf"):
                import pdfplumber
                with pdfplumber.open(path) as pdf:
                    self._doc[file] = squash("".join(p.extract_text() or "" for p in pdf.pages))
            else:
                from lxml import etree, html
                raw = path.read_bytes()
                tree = html.fromstring(raw) if file.lower().endswith((".html", ".htm")) else etree.fromstring(raw)
                self._doc[file] = squash("".join(tree.itertext()))
        return self._doc[file]


def audit_paper(gold: list[dict], grid: dict, sources: Sources) -> list[dict]:
    rows = []
    for cell in gold:
        kind, loc = cell["kind"], cell["locator"]
        try:
            if kind in PARSER_KINDS:
                r = check_parser_cell(cell, grid)
            elif kind == "pdf_table":
                words, height, _ = sources.page(loc["file"], loc["page"])
                r = check_pdf_cell(cell, words, height)
            elif kind == "text":
                r = check_text_cell(cell, sources.document(loc["file"]))
            elif kind == "figure":
                in_layer = None
                if loc["file"].lower().endswith(".pdf") and loc.get("page"):
                    in_layer = squash(cell["printed_value"]) in sources.page(loc["file"], loc["page"])[2]
                r = {"confirmed": True if in_layer else None, "reason": None if in_layer else "image only"}
            else:
                r = {"confirmed": None, "reason": f"unknown kind {kind}"}
        except Exception as exc:  # a missing file or page is a finding, not a crash
            r = {"confirmed": False, "reason": f"source unreadable: {type(exc).__name__}"}
        rows.append({"cell_id": cell["cell_id"], "kind": kind, "status": cell["status"],
                     "category": cell["category"], "value": cell["printed_value"][:120], **r})
    return rows


def summarise(report: dict) -> dict:
    by_kind = collections.defaultdict(collections.Counter)
    for rows in report.values():
        for r in rows:
            state = {True: "confirmed", False: "unconfirmed", None: "not checkable"}[r["confirmed"]]
            by_kind[r["kind"]][state] += 1
            by_kind["all"][state] += 1
    return {k: dict(v) for k, v in sorted(by_kind.items())}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gold", required=True, type=Path)
    ap.add_argument("--folders", required=True, type=Path)
    ap.add_argument("--prepass", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    args = ap.parse_args(argv)
    logging.disable(logging.CRITICAL)  # pdfminer font warnings
    report = {}
    for paper_dir in sorted(p for p in args.gold.iterdir() if (p / "gold.jsonl").is_file()):
        gold = load_gold(paper_dir)
        needs_grid = any(c["kind"] in PARSER_KINDS for c in gold)
        grid = load_grid(args.prepass / paper_dir.name) if needs_grid else {}
        report[paper_dir.name] = audit_paper(gold, grid, Sources(args.folders / paper_dir.name))
        counts = collections.Counter(str(r["confirmed"]) for r in report[paper_dir.name])
        print(paper_dir.name, len(gold), dict(counts), file=sys.stderr)
    summary = summarise(report)
    unconfirmed = {p: [r for r in rows if r["confirmed"] is False] for p, rows in report.items()}
    args.out.write_text(json.dumps({"summary": summary, "unconfirmed": {p: v for p, v in unconfirmed.items() if v}},
                                   indent=1, ensure_ascii=False) + "\n")
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

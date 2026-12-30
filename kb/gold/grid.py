#!/usr/bin/env python3
"""Deterministic pre-pass for the extraction gold standard.

For one paper's source folder (the files the extraction arms receive, with manifest.json) this
writes:

- the inventory floor: every manifest file, every sheet, every JATS table-wrap and
  supplementary-material entry, every HTML table, and every "Table N" or "Supplementary Table N"
  caption line in a PDF text layer;
- the raw grid of every machine-readable table (xlsx, xls, csv, tsv, JATS, HTML): one record per
  valued cell with its locator, stored value, number format, displayed string, value and footnote
  marker, role (header, stub or data), row labels and column headers;
- each table's physical size and, for tables with more than 2,000 valued data cells, the sampled
  addresses.

Nothing here reads the store, an extraction session or any model output. The rules are fixed in
this file and documented in kb/gold/README.md; the output for a given folder is byte-identical on
every run with the pinned dependencies in kb/gold/requirements.txt.

Usage:
    python kb/gold/grid.py --folder <source folder> --paper-key <lowercase DOI> --out <dir>
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import hashlib
import io
import json
import math
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:  # pragma: no cover - only when run as a script
    sys.path.insert(0, str(HERE))
from equivalence import canonical  # noqa: E402

SAMPLE_THRESHOLD = 2000
SAMPLE_SIZE = 200
PAPER_CAP = 3000
PARSER_VERSION = "gold-grid-2"
NUMERIC = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:e-?\d+)?%?")
MARKER_SYMBOLS = "*†‡§¶#"
CAPTION = re.compile(r"^\s*((?:Supplementary|Supplemental|Extended Data)\s+)?Table\s+(S?\d+[A-Za-z]?)\b", re.I)


# ----------------------------------------------------------------- number formats (spreadsheets)

def _general(v: float) -> str:
    if isinstance(v, bool):
        return "TRUE" if v else "FALSE"
    if isinstance(v, int) or (isinstance(v, float) and v.is_integer() and abs(v) < 1e11):
        return str(int(v))
    s = f"{v:.10g}"
    if "e" in s:
        mant, exp = s.split("e")
        s = f"{mant}E{'-' if exp.startswith('-') else '+'}{abs(int(exp)):02d}"
    return s


def display(value, fmt: str | None) -> str:
    """Displayed string for a stored spreadsheet value under its number format.

    Covers General, text, fixed decimals, thousands separators, percent and scientific formats,
    and dates. Any other format falls back to General; the stored value is always kept beside it.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    fmt = (fmt or "General").split(";")[0]
    fmt = re.sub(r"\[[^\]]*\]", "", fmt)
    fmt = re.sub(r'"[^"]*"', "", fmt).replace("\\", "").replace("_)", "").replace("*", "").strip()
    if fmt in ("", "General", "@"):
        return _general(value)
    v = float(value)
    m = re.fullmatch(r"([#0,]*0)(?:\.(0+))?E\+?0+", fmt, flags=re.I)
    if m:
        d = len(m.group(2) or "")
        mant, exp = f"{v:.{d}E}".split("E")
        return f"{mant}E{'-' if exp.startswith('-') else '+'}{abs(int(exp)):02d}"
    m = re.fullmatch(r"([#0,]*0)(?:\.(0+))?%", fmt)
    if m:
        d = len(m.group(2) or "")
        return f"{v * 100:{',' if ',' in m.group(1) else ''}.{d}f}%"
    m = re.fullmatch(r"([#0,]*0)(?:\.(0+|#+|0+#+))?", fmt)
    if m:
        dec = m.group(2) or ""
        d = len(dec)
        s = f"{v:{',' if ',' in m.group(1) else ''}.{d}f}"
        if "#" in dec:
            keep = dec.count("0")
            whole, _, frac = s.partition(".")
            frac = frac.rstrip("0")
            frac = frac + "0" * max(0, keep - len(frac))
            s = whole + ("." + frac if frac else "")
        return s
    return _general(value)


def stored_text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, float):
        return repr(value) if not value.is_integer() else str(int(value)) if abs(value) < 1e16 else repr(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    return str(value)


# ------------------------------------------------------------------------------- generic helpers

def col_letter(c: int) -> str:
    s = ""
    while c:
        c, r = divmod(c - 1, 26)
        s = chr(65 + r) + s
    return s


def is_numeric(text: str | None) -> bool:
    if text is None or not str(text).strip():
        return False
    p = canonical(str(text)).point
    return bool(p and NUMERIC.fullmatch(p))


def split_marker_text(text: str) -> tuple[str, str | None]:
    """Symbol footnote markers at either end (protocol 4.3 test 3). Letters are never split here."""
    t = text.strip()
    tail = re.search(f"[{re.escape(MARKER_SYMBOLS)}]+$", t)
    head = re.match(f"^[{re.escape(MARKER_SYMBOLS)}]+", t)
    markers = []
    if tail and t[: tail.start()].strip():
        markers.append(tail.group(0))
        t = t[: tail.start()].rstrip()
    if head and t[head.end():].strip():
        markers.insert(0, head.group(0))
        t = t[head.end():].lstrip()
    return t, ",".join(markers) or None


def later_blocks(grid: dict, rows: list[int], cols: list[int], header_rows: set[int], numeric_share) -> dict[int, list[int]]:
    """A sheet can hold several tables under one another, parted by an empty row, each with its
    own header (the panels of a figure in one source-data sheet). A later block starts at the first
    row after an empty row that holds no number, and its header is that row and the rows after it
    up to the first row that is at least half numeric. Without a row of numbers before the next
    empty row it is no table (a note under the data). {first row: its header rows}."""

    def valued(r: int) -> list[dict]:
        return [grid[(r, c)] for c in cols if (r, c) in grid and grid[(r, c)]["display"].strip()]

    full = [r for r in rows if valued(r)]
    out: dict[int, list[int]] = {}
    for at, r in enumerate(full):
        if at == 0 or full[at - 1] == r - 1 or r in header_rows or numeric_share(valued(r)) > 0:
            continue
        heads = []
        for k in full[at:]:
            if heads and k != heads[-1] + 1:
                break  # the next empty row
            if numeric_share(valued(k)) >= 0.5:
                out[r] = heads
                break
            heads.append(k)
    return out


def assign_roles(grid: dict[tuple[int, int], dict], covered: dict, header_rows: set[int] | None) -> None:
    """Role rule (README, "Parser roles").

    Header rows: the rows the markup puts in thead, or, without markup, the leading rows before the
    first row whose valued cells are at least half numeric. Stub columns: leading columns, left of
    the first column whose valued cells below the header are at least half numeric. A body row
    with exactly one valued cell, in the first stub column or spanning the full width, is a block
    label. A later label column that splits a side-by-side table is a stub too, and labels the
    cells to its right. Everything else is data.
    """
    rows = sorted({r for r, _ in covered})
    cols = sorted({c for _, c in covered})

    def numeric_share(cells):
        cells = [x for x in cells if x["display"].strip()]
        return (sum(is_numeric(x["value"]) for x in cells) / len(cells)) if cells else 0.0

    later: dict[int, list[int]] = {}  # the first row of each later block, with its header rows
    if header_rows is None:
        header_rows = set()
        for r in rows:
            share = numeric_share([grid[(r, c)] for c in cols if (r, c) in grid])
            if share >= 0.5:
                break
            header_rows.add(r)
        if len(header_rows) == len(rows):
            header_rows = {rows[0]} if rows else set()
        later = later_blocks(grid, rows, cols, header_rows, numeric_share)
    block_of = {}
    for start in sorted(later):
        block_of.update({r: start for r in rows if r >= start})
    headed = header_rows | {r for heads in later.values() for r in heads}
    body = [r for r in rows if r not in headed]
    stub_cols = []
    for c in cols:
        share = numeric_share([grid[(r, c)] for r in body if (r, c) in grid])
        if share >= 0.5:
            break
        stub_cols.append(c)
    if len(stub_cols) == len(cols):
        stub_cols = stub_cols[:1]
    # Two tables printed side by side: a label column further right, with numeric columns on both
    # sides, whose data columns to the right repeat a header from the left. Cells right of it take
    # their row label from it, not from the leading stub columns.
    def leaf(c):
        heads = [covered[(hr, c)]["display"].strip() for hr in sorted(header_rows) if (hr, c) in covered]
        return heads[-1] if heads else ""

    inner_stubs = []
    data_cols = [c for c in cols if c not in stub_cols]
    is_num = {c: numeric_share([grid[(r, c)] for r in body if (r, c) in grid]) >= 0.5 for c in data_cols}
    for c in data_cols:
        valued = [grid[(r, c)] for r in body if (r, c) in grid and grid[(r, c)]["display"].strip()]
        left = {leaf(j) for j in data_cols if j < c and is_num[j]} - {""}
        right = {leaf(j) for j in data_cols if j > c and is_num[j]} - {""}
        if stub_cols and valued and not is_num[c] and left & right:
            inner_stubs.append(c)
    block_rows = set()
    for r in body:
        valued = [c for c in cols if (r, c) in grid and grid[(r, c)]["display"].strip()]
        if len(valued) == 1 and (valued[0] == (stub_cols[0] if stub_cols else cols[0]) or grid[(r, valued[0])].get("full_width")) and len(cols) > 1:
            block_rows.add(r)
    for (r, c), cell in grid.items():
        if r in headed:
            cell["role"] = "header"
        elif r in block_rows or c in stub_cols or c in inner_stubs:
            cell["role"] = "stub"
        else:
            cell["role"] = "data"
        cell["_block_row"] = r in block_rows
    # Labels. Spanned positions repeat the anchor's text (protocol 3.2: a span applies to every
    # position it covers); blank positions stay "".
    def text_at(r, c):
        x = covered.get((r, c))
        return x["display"] if x else ""

    # A header row of a later block that holds one cell is the block's title ("excl. human reads"
    # over its own line of headings): it names every value of the block, as a block label does.
    titles = {r for heads in later.values() for r in heads if len([c for c in cols if text_at(r, c).strip()]) == 1}
    current_block: list[str] = []
    for r in rows:
        if r in block_rows or r in titles:
            current_block = [text_at(r, c) for c in cols if text_at(r, c).strip()][:1]
        for c in cols:
            cell = grid.get((r, c))
            if not cell or cell["role"] != "data":
                continue
            own = [sc for sc in inner_stubs if sc < c][-1:] or stub_cols
            cell["row_labels"] = list(current_block) + [text_at(r, sc) for sc in own]
            heads = [hr for hr in later[block_of[r]] if hr not in titles] if r in block_of else sorted(header_rows)
            cell["column_headers"] = [text_at(hr, c) for hr in heads]
    for n, start in enumerate(sorted(later), 2):
        for (r, _), cell in grid.items():
            if block_of.get(r) == start:
                cell["block"] = n
    for cell in grid.values():
        cell.pop("_block_row", None)
        cell.setdefault("row_labels", [])
        cell.setdefault("column_headers", [])
    return None


def span_index(anchors: dict) -> dict:
    """Every position a spanning cell covers, mapped to that cell (protocol 3.2)."""
    out = {}
    for (r, c), cell in anchors.items():
        for dr in range(cell.get("_rowspan", 1)):
            for dc in range(cell.get("_colspan", 1)):
                out.setdefault((r + dr, c + dc), cell)
    return out


def finish_table(anchors: dict, header_rows: set[int] | None) -> tuple[list[dict], dict]:
    covered = span_index(anchors)
    assign_roles(anchors, covered, header_rows)
    cells = []
    for (r, c), cell in sorted(anchors.items()):
        for k in ("_rowspan", "_colspan", "full_width"):
            cell.pop(k, None)
        if cell["display"].strip():
            cells.append(cell)
    size = {"rows": 1 + max([k[0] for k in covered] or [-1]), "cols": 1 + max([k[1] for k in covered] or [-1]),
            "valued_cells": len(cells), "data_cells": sum(1 for x in cells if x["role"] == "data")}
    return cells, size


# ------------------------------------------------------------------------------- spreadsheets

def full(grid: dict, most: int | None) -> bool:
    """Whether a sheet being read already holds `most` cells. A reader asks before each row, so the
    sheet is cut between rows. A longer sheet is per-item data, and its first rows show what it
    holds; read whole, one of 2.8 million cells made a 2.3 GB grid."""
    return most is not None and len(grid) >= most


def sheet_table(rel: str, name: str | None, hidden: bool, cut: int | None) -> dict:
    table = {"kind": "sheet", "file": rel, "sheet": name, "hidden": hidden, "table_locator": f"{rel}!{name}" if name else rel}
    return {**table, "rows_from_not_read": cut} if cut else table


def xlsx_tables(path: Path, rel: str, most: int | None = None):
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True)
    for ws in wb.worksheets:
        grid = {}
        merged = {}
        cut = None
        for rng in ws.merged_cells.ranges:
            merged[(rng.min_row, rng.min_col)] = (rng.max_row - rng.min_row + 1, rng.max_col - rng.min_col + 1)
        for number, row in enumerate(ws.iter_rows(), start=1):
            if full(grid, most):
                cut = number
                break
            for cell in row:
                if cell.value is None or (isinstance(cell.value, str) and not cell.value.strip()):
                    continue
                shown = display(cell.value, cell.number_format)
                value, marker = (split_marker_text(shown) if isinstance(cell.value, str) else (shown, None))
                rs, cs = merged.get((cell.row, cell.column), (1, 1))
                grid[(cell.row, cell.column)] = {
                    "locator": {"kind": "spreadsheet", "file": rel, "sheet": ws.title, "cell": f"{col_letter(cell.column)}{cell.row}"},
                    "stored": stored_text(cell.value), "number_format": cell.number_format, "display": shown,
                    "value": value, "marker": marker, "_rowspan": rs, "_colspan": cs}
        cells, size = finish_table(grid, None)
        yield sheet_table(rel, ws.title, ws.sheet_state != "visible", cut), cells, size


def xls_tables(path: Path, rel: str, most: int | None = None):
    import xlrd
    wb = xlrd.open_workbook(str(path), formatting_info=True)
    for sh in wb.sheets():
        merged = {(r0 + 1, c0 + 1): (r1 - r0, c1 - c0) for r0, r1, c0, c1 in sh.merged_cells}
        grid = {}
        cut = None
        for r in range(sh.nrows):
            if full(grid, most):
                cut = r + 1
                break
            for c in range(sh.ncols):
                cell = sh.cell(r, c)
                if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
                    continue
                v = cell.value
                fmt = wb.format_map[wb.xf_list[cell.xf_index].format_key].format_str if cell.xf_index is not None else "General"
                if cell.ctype == xlrd.XL_CELL_DATE:
                    try:
                        v = xlrd.xldate.xldate_as_datetime(v, wb.datemode)
                    except Exception:
                        pass
                elif cell.ctype == xlrd.XL_CELL_BOOLEAN:
                    v = bool(v)
                elif cell.ctype == xlrd.XL_CELL_ERROR:
                    v = xlrd.error_text_from_code.get(v, "#ERR")
                if isinstance(v, str) and not v.strip():
                    continue
                shown = display(v, fmt)
                value, marker = (split_marker_text(shown) if isinstance(v, str) else (shown, None))
                rs, cs = merged.get((r + 1, c + 1), (1, 1))
                grid[(r + 1, c + 1)] = {
                    "locator": {"kind": "spreadsheet", "file": rel, "sheet": sh.name, "cell": f"{col_letter(c + 1)}{r + 1}"},
                    "stored": stored_text(v), "number_format": fmt, "display": shown, "value": value, "marker": marker,
                    "_rowspan": rs, "_colspan": cs}
        cells, size = finish_table(grid, None)
        yield sheet_table(rel, sh.name, bool(sh.visibility), cut), cells, size


def delimited_tables(path: Path, rel: str, delim: str, most: int | None = None):
    raw = path.read_bytes()
    text = raw.decode("utf-8-sig", errors="replace").replace("\x00", "")
    grid = {}
    cut = None
    try:
        parsed = list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))
    except csv.Error:
        parsed = []
    for r, row in enumerate(parsed, start=1):
        if full(grid, most):
            cut = r
            break
        for c, v in enumerate(row, start=1):
            if not v.strip():
                continue
            value, marker = split_marker_text(v)
            grid[(r, c)] = {"locator": {"kind": "spreadsheet", "file": rel, "sheet": None, "cell": f"{col_letter(c)}{r}"},
                            "stored": v, "number_format": None, "display": v, "value": value, "marker": marker}
    cells, size = finish_table(grid, None)
    yield sheet_table(rel, None, False, cut), cells, size


# ------------------------------------------------------------------------------------ markup

def _local(tag) -> str:
    return tag.split("}", 1)[-1].lower() if isinstance(tag, str) else ""


# A formula in markup holds what is printed and, beside it, the source it was typeset from.
SOURCE_OF_FORMULA = ("annotation", "annotation-xml")
# Journal XML gives one formula in several forms side by side (<alternatives>): one is read, the
# text form before MathML, never the TeX or the picture.
SEVERAL_FORMS = "alternatives"
READ_FIRST = ("textual-form", "math")
NOT_PRINTED = ("tex-math", "inline-graphic", "graphic")


def _one_form(el):
    forms = [c for c in el if isinstance(c.tag, str)]
    for name in READ_FIRST:
        for c in forms:
            if _local(c.tag) == name:
                return c
    return next((c for c in forms if _local(c.tag) not in NOT_PRINTED), None)


def _cell_text(el) -> tuple[str, str | None]:
    """Text of a table cell, with superscripts as ^{...}, and trailing footnote markers split.

    A marker is a trailing <xref>, or a trailing <sup> that does not follow "10" (an exponent),
    or trailing marker symbols (protocol 4.3).
    """
    parts: list[tuple[str, str]] = []

    def walk(node, in_sup=False):
        name = _local(node.tag)
        if name in ("xref",):
            t = "".join(node.itertext()).strip()
            if t:
                parts.append(("xref", t))
        elif name == "sup":
            t = "".join(node.itertext()).strip()
            if t:
                parts.append(("sup", t))
        elif name == "sub":
            t = "".join(node.itertext()).strip()
            if t:
                parts.append(("text", "_{" + t + "}"))
        elif name in ("br",):
            parts.append(("text", " "))
        elif name in SOURCE_OF_FORMULA:
            pass  # the formula's TeX beside its printed form: "±" would read "±\pm"
        elif name == SEVERAL_FORMS:
            form = _one_form(node)  # one formula in several forms: "-0.016" would read "-0.016-0.016"
            if form is not None:
                walk(form)
        else:
            if node.text:
                parts.append(("text", node.text))
            for ch in node:
                walk(ch)
                if ch.tail:
                    parts.append(("text", ch.tail))

    if el.text:
        parts.append(("text", el.text))
    for ch in el:
        walk(ch)
        if ch.tail:
            parts.append(("text", ch.tail))
    markers: list[str] = []
    while parts:
        kind, t = parts[-1]
        if kind == "text" and not t.strip():
            parts.pop()
            continue
        before = "".join(x[1] for x in parts[:-1]).rstrip()
        if kind == "xref" or (kind == "sup" and not before.endswith("10")):
            if not before.strip():
                break
            markers.insert(0, t.strip(",; "))
            parts.pop()
            continue
        break
    text = ""
    for kind, t in parts:
        text += ("^{" + t + "}") if kind == "sup" else t
    text = re.sub(r"\s+", " ", text).strip()
    text, sym = split_marker_text(text) if text else (text, None)
    if sym:
        markers.insert(0, sym)
    return text, ",".join(markers) or None


def markup_table(table_el, rel: str, table_id: str, ns_html: bool):
    grid = {}
    occupied: set[tuple[int, int]] = set()
    header_rows: set[int] = set()
    row_els = []
    for sect in ("thead", "tbody", "tfoot", None):
        for tr in table_el.iter():
            if _local(tr.tag) != "tr":
                continue
            parent = _local(tr.getparent().tag)
            owner = tr
            nested = False
            while owner is not None and owner is not table_el:
                owner = owner.getparent()
                if owner is not None and _local(owner.tag) == "table" and owner is not table_el:
                    nested = True
            if nested:
                continue
            if (sect is None and parent not in ("thead", "tbody", "tfoot")) or parent == sect:
                row_els.append((tr, parent == "thead"))
    ncols_total = 0
    for r, (tr, in_head) in enumerate(row_els):
        c = 0
        all_th = True
        for td in tr:
            if _local(td.tag) not in ("td", "th"):
                continue
            all_th &= _local(td.tag) == "th"
            while (r, c) in occupied:
                c += 1
            rs = int(re.sub(r"\D", "", td.get("rowspan") or "1") or 1)
            cs = int(re.sub(r"\D", "", td.get("colspan") or "1") or 1)
            text, marker = _cell_text(td)
            for dr in range(rs):
                for dc in range(cs):
                    occupied.add((r + dr, c + dc))
            grid[(r, c)] = {"locator": {"kind": "markup_table", "file": rel, "table_id": table_id, "row": r, "col": c},
                            "stored": None, "number_format": None, "display": text, "value": text, "marker": marker,
                            "_rowspan": rs, "_colspan": cs}
            c += cs
        ncols_total = max(ncols_total, c)
        if in_head:
            header_rows.add(r)
    for (r, c), cell in grid.items():
        cell["full_width"] = c == 0 and cell.get("_colspan", 1) >= ncols_total > 1
    has_thead = bool(header_rows)
    cells, size = finish_table(grid, header_rows if has_thead else None)
    return cells, size


def jats_tables(path: Path, rel: str):
    from lxml import etree
    tree = etree.parse(str(path), etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False, no_network=True))
    root = tree.getroot()
    wraps = [e for e in root.iter() if _local(e.tag) == "table-wrap"]
    for k, tw in enumerate(wraps):
        base = tw.get("id") or f"table-wrap[{k}]"
        label = " ".join("".join(x.itertext()).strip() for x in tw if _local(x.tag) == "label")
        tables = [t for t in tw.iter() if _local(t.tag) == "table"]
        if not tables:
            yield {"kind": "markup_table", "file": rel, "table_id": base, "label": label or None, "has_grid": False,
                   "table_locator": f"{rel}#{base}"}, [], {"rows": 0, "cols": 0, "valued_cells": 0, "data_cells": 0}
        for j, t in enumerate(tables):
            tid = base if len(tables) == 1 else f"{base}#{j}"
            cells, size = markup_table(t, rel, tid, False)
            yield {"kind": "markup_table", "file": rel, "table_id": tid, "label": label or None, "has_grid": True,
                   "table_locator": f"{rel}#{tid}"}, cells, size


def jats_supplements(path: Path, rel: str) -> list[dict]:
    from lxml import etree
    tree = etree.parse(str(path), etree.XMLParser(recover=True, huge_tree=True, resolve_entities=False, no_network=True))
    out = []
    for k, e in enumerate(x for x in tree.getroot().iter() if _local(x.tag) == "supplementary-material"):
        href = None
        for a in e.iter():
            for key, val in a.attrib.items():
                if key.endswith("href"):
                    href = href or val
        label = " ".join("".join(x.itertext()).strip() for x in e if _local(x.tag) == "label")
        out.append({"kind": "supplementary_entry", "file": rel, "entry_id": e.get("id") or f"supplementary-material[{k}]",
                    "label": label or None, "href": href})
    return out


def html_tables(path: Path, rel: str):
    import lxml.html
    doc = lxml.html.fromstring(path.read_bytes())
    tables = [e for e in doc.iter() if _local(e.tag) == "table"]
    for k, t in enumerate(tables):
        tid = t.get("id") or f"table[{k}]"
        cap = next((("".join(x.itertext())).strip() for x in t if _local(x.tag) == "caption"), None)
        cells, size = markup_table(t, rel, tid, True)
        yield {"kind": "markup_table", "file": rel, "table_id": tid, "label": cap or None, "has_grid": True,
               "table_locator": f"{rel}#{tid}"}, cells, size


# ---------------------------------------------------------------------------------------- PDF

def pdf_captions(path: Path, rel: str) -> tuple[list[dict], int]:
    import pdfplumber
    out = []
    with pdfplumber.open(str(path)) as pdf:
        n = len(pdf.pages)
        for i, page in enumerate(pdf.pages, start=1):
            text = page.extract_text() or ""
            for line in text.splitlines():
                m = CAPTION.match(line)
                if m:
                    out.append({"kind": "pdf_caption", "file": rel, "page": i, "label": m.group(0).strip(),
                                "line": line.strip()[:200]})
    return out, n


# ------------------------------------------------------------------------------------ driver

def sniff(path: Path) -> str:
    head = path.read_bytes()[:2048]
    name = path.name.lower()
    if head.startswith(b"%PDF"):
        return "pdf"
    if head.startswith(b"PK") and name.endswith(".xlsx"):
        return "xlsx"
    if head.startswith(b"PK") and name.endswith(".docx"):
        return "docx"
    if head.startswith(b"\xd0\xcf\x11\xe0") and name.endswith(".xls"):
        return "xls"
    low = head.lower()
    if name.endswith(".xml") or (b"<article" in low and b"<!doctype html" not in low and b"<html" not in low):
        return "jats"
    if name.endswith((".html", ".htm")) or b"<html" in low or b"<!doctype html" in low:
        return "html"
    if name.endswith(".tsv") or name.endswith(".tab"):
        return "tsv"
    if name.endswith(".csv"):
        return "csv"
    if name.endswith(".txt"):
        return "txt"
    return "other"


def sample_addresses(paper_key: str, table: dict, cells: list[dict], n: int) -> list[str]:
    def addr(cell):
        loc = cell["locator"]
        return f"{loc['sheet']}!{loc['cell']}" if loc["kind"] == "spreadsheet" else f"r{loc['row']}c{loc['col']}"
    keyed = sorted(((hashlib.sha256(f"{paper_key}|{table['file']}|{table['table_locator']}|{addr(c)}".encode()).hexdigest(), addr(c))
                    for c in cells if c["role"] == "data"))
    return sorted(a for _, a in keyed[:n])


def run(folder: Path, paper_key: str, most: int | None = None) -> tuple[dict, list[dict]]:
    """The floor and the grid of a paper's folder. With `most`, a sheet is read up to the row at
    which it holds that many cells, and its floor entry says from which row it was not read."""
    manifest = json.loads((folder / "manifest.json").read_text())
    files = []
    for f in manifest["files"]:
        if f.get("unpacked_from_zip"):
            for m in f["members"]:
                files.append({"path": m, "zip": f["path"], "sha256": hashlib.sha256((folder / m).read_bytes()).hexdigest()})
        else:
            files.append({"path": f["path"], "zip": None, "sha256": f["sha256"]})
    floor, tables, grid_rows = [], [], []
    for f in sorted(files, key=lambda x: x["path"]):
        p = folder / f["path"]
        kind = sniff(p)
        floor.append({"floor_id": f"F{len(floor) + 1:03d}", "kind": "file", "file": f["path"], "format": kind, "sha256": f["sha256"]})
        gens = []
        try:
            if kind == "xlsx":
                gens = xlsx_tables(p, f["path"], most)
            elif kind == "xls":
                gens = xls_tables(p, f["path"], most)
            elif kind in ("csv", "tsv"):
                gens = delimited_tables(p, f["path"], "," if kind == "csv" else "\t", most)
            elif kind == "jats":
                gens = jats_tables(p, f["path"])
                for s in jats_supplements(p, f["path"]):
                    floor.append({"floor_id": f"F{len(floor) + 1:03d}", **s})
            elif kind == "html":
                gens = html_tables(p, f["path"])
            elif kind == "pdf":
                caps, pages = pdf_captions(p, f["path"])
                floor[-1]["pages"] = pages
                for c in caps:
                    floor.append({"floor_id": f"F{len(floor) + 1:03d}", **c})
            for table, cells, size in gens:
                fid = f"F{len(floor) + 1:03d}"
                floor.append({"floor_id": fid, **{k: v for k, v in table.items()}, "size": size})
                tables.append({"floor_id": fid, "table": table, "cells": cells, "size": size})
        except Exception as e:  # recorded, never silent
            floor[-1]["parse_error"] = f"{type(e).__name__}: {e}"[:300]
    # Sampling (README, "Large tables"): over 2,000 data cells take 200 by hash; then, if the paper
    # would still label more than 3,000 parser cells, lower every table to a common cap.
    plan = {}
    for t in tables:
        n = t["size"]["data_cells"]
        plan[t["floor_id"]] = n if n <= SAMPLE_THRESHOLD else SAMPLE_SIZE
    total = sum(plan.values())
    common_cap = None
    if total > PAPER_CAP:
        lo, hi = 0, max(plan.values())
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if sum(min(v, mid) for v in plan.values()) <= PAPER_CAP:
                lo = mid
            else:
                hi = mid - 1
        common_cap = lo
        plan = {k: min(v, lo) for k, v in plan.items()}
    for t in tables:
        n = t["size"]["data_cells"]
        k = plan[t["floor_id"]]
        fl = next(x for x in floor if x["floor_id"] == t["floor_id"])
        if k < n:
            fl["sampled_addresses"] = sample_addresses(paper_key, t["table"], t["cells"], k)
            fl["sampling_fraction"] = round(k / n, 6)
        else:
            fl["sampling_fraction"] = 1.0
        for c in t["cells"]:
            grid_rows.append({"floor_id": t["floor_id"], **c})
    summary = {"parser_version": PARSER_VERSION, "paper_key": paper_key, "floor": floor,
               "labelled_parser_cells": sum(plan.values()), "common_cap": common_cap,
               "grid_sha256": hashlib.sha256("\n".join(json.dumps(r, sort_keys=True, ensure_ascii=False) for r in grid_rows).encode()).hexdigest()}
    return summary, grid_rows


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--folder", type=Path, required=True)
    ap.add_argument("--paper-key", required=True, help="lowercase DOI; keys the sample hash")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    summary, rows = run(args.folder, args.paper_key.lower())
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "prepass.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n")
    with (args.out / "grid.jsonl").open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n")
    print(f"{len(summary['floor'])} floor items, {len(rows)} grid cells, {summary['labelled_parser_cells']} to label")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

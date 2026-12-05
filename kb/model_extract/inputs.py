"""Turn one paper's archived source bytes into model requests ("units").

A unit carries exactly the text it sends to the model in `check_texts`, so the value check runs
against the same material the model saw. Grid units also carry the parsed cells so results can
be read from the sheet by address.
"""
from __future__ import annotations

import csv
import datetime as _dt
import html
import io
import re
import shutil
import subprocess
import tempfile
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

PAGES_PER_CALL = 2
PDF_DPI = 100
PROSE_CHARS_PER_CALL = 60000
GRID_FULL_ROWS = 150
GRID_HEAD_ROWS = 60
GRID_TAIL_ROWS = 5
GRID_MAX_COLS = 120
GRID_CELL_CHARS = 80


@dataclass
class Unit:
    kind: str  # "table" or "grid"
    unit_id: str
    file: str
    text: str
    images: list[bytes] = field(default_factory=list)
    # Text the value check may search: page number (or "" for markup) to text.
    check_texts: dict[str, str] = field(default_factory=dict)
    # Grid units: sheet name and cells by A1 address.
    sheet: str = ""
    cells: dict[str, str] = field(default_factory=dict)
    layer: str = ""
    # PDF units: the whole PDF, so a page can be rendered again at another resolution.
    pdf: bytes = field(default=b"", repr=False)


def col_letter(idx: int) -> str:
    s = ""
    idx += 1
    while idx:
        idx, r = divmod(idx - 1, 26)
        s = chr(65 + r) + s
    return s


def col_index(letter: str) -> int:
    n = 0
    for ch in letter.upper():
        if not ("A" <= ch <= "Z"):
            return -1
        n = n * 26 + (ord(ch) - 64)
    return n - 1


def _cell_text(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, float):
        return str(int(v)) if v.is_integer() and abs(v) < 1e15 else repr(v)
    if isinstance(v, (_dt.datetime, _dt.date, _dt.time)):
        return v.isoformat()
    return str(v).strip()


def _grid_units(file: str, sheet: str, rows: list[list[str]], layer: str, base_id: str) -> list[Unit]:
    cells: dict[str, str] = {}
    numeric = 0
    for r_i, row in enumerate(rows):
        for c_i, v in enumerate(row[:GRID_MAX_COLS]):
            if v != "":
                cells[f"{col_letter(c_i)}{r_i + 1}"] = v
                if re.search(r"\d", v):
                    numeric += 1
    if numeric == 0:
        return []

    def render(r_from: int, r_to: int) -> list[str]:
        out = []
        for r_i in range(r_from, r_to):
            parts = [
                f"{col_letter(c_i)}{r_i + 1}={v[:GRID_CELL_CHARS]}"
                for c_i, v in enumerate(rows[r_i][:GRID_MAX_COLS])
                if v != ""
            ]
            if parts:
                out.append(f"{r_i + 1}: " + " | ".join(parts))
        return out

    n = len(rows)
    if n <= GRID_FULL_ROWS:
        lines = render(0, n)
    else:
        lines = render(0, GRID_HEAD_ROWS)
        lines.append(f"... rows {GRID_HEAD_ROWS + 1} to {n - GRID_TAIL_ROWS} not shown")
        lines += render(n - GRID_TAIL_ROWS, n)
    head = f"File: {file}\nSheet: {sheet}\nRows: {n}\n\n"
    return [
        Unit(
            kind="grid",
            unit_id=base_id,
            file=file,
            sheet=sheet,
            text=head + "\n".join(lines),
            cells=cells,
            check_texts={"": "\n".join(cells.values())},
            layer=layer,
        )
    ]


def _xlsx_units(raw: bytes, file: str, layer: str, base_id: str) -> list[Unit]:
    import openpyxl

    wb = openpyxl.load_workbook(io.BytesIO(raw), read_only=True, data_only=True)
    units: list[Unit] = []
    for s_i, ws in enumerate(wb.worksheets):
        rows = [[_cell_text(v) for v in row] for row in ws.iter_rows(values_only=True)]
        while rows and not any(rows[-1]):
            rows.pop()
        units += _grid_units(file, ws.title, rows, layer, f"{base_id}/sheet{s_i}")
    return units


def _delimited_units(raw: bytes, file: str, layer: str, base_id: str) -> list[Unit]:
    text = raw.decode("utf-8", errors="replace")
    delim = "\t" if file.lower().endswith(".tsv") or text.count("\t") > text.count(",") else ","
    rows = [[c.strip() for c in r] for r in csv.reader(io.StringIO(text), delimiter=delim)]
    sheet = Path(file).name
    return _grid_units(file, sheet, rows, layer, base_id)


def _norm_space(s: str) -> str:
    return re.sub(r"\s+", " ", s).strip()


def _strip_tags(s: str) -> str:
    s = re.sub(r"<(script|style|annotation|annotation-xml)[^>]*>.*?</\1>", " ", s, flags=re.S | re.I)
    s = re.sub(r"<br\s*/?>|</(p|div|tr|li|h\d|title|sec|caption)>", "\n", s, flags=re.I)
    s = re.sub(r"</t[dh]>|</(td|th|entry)>", " \t ", s, flags=re.I)
    s = re.sub(r"<[^>]+>", " ", s)
    return html.unescape(s)


def _slim_markup(s: str) -> str:
    s = re.sub(r"<(script|style)[^>]*>.*?</\1>", "", s, flags=re.S | re.I)
    s = re.sub(r"<math[^>]*>.*?</math>", lambda m: " " + _norm_space(_strip_tags(m.group(0))) + " ", s, flags=re.S | re.I)
    s = re.sub(r"<!--.*?-->", "", s, flags=re.S)

    def keep_attrs(m: re.Match[str]) -> str:
        tag, attrs = m.group(1), m.group(2) or ""
        kept = re.findall(r'\s(?:colspan|rowspan|id|label)="[^"]*"', attrs)
        return f"<{tag}{''.join(kept)}>"

    s = re.sub(r"<([a-zA-Z][\w:-]*)(\s[^>]*?)?/?>", keep_attrs, s)
    s = re.sub(r"<(span|a|font|em|i|b|strong|sup|sub|bold|italic|xref|styled-content)>|</(span|a|font|em|i|b|strong|bold|italic|xref|styled-content)>", "", s)
    return re.sub(r"\s+", " ", s)


def _prose_units(text: str, file: str, layer: str, base_id: str) -> list[Unit]:
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text).strip()
    if len(text) < 200:
        return []
    units = []
    for i in range(0, len(text), PROSE_CHARS_PER_CALL):
        chunk = text[i : i + PROSE_CHARS_PER_CALL]
        units.append(
            Unit(
                kind="table",
                unit_id=f"{base_id}/prose{i // PROSE_CHARS_PER_CALL}",
                file=file,
                text=f"File: {file}\nRunning text of the article (tables are sent separately):\n\n{chunk}",
                check_texts={"": chunk},
                layer=layer,
            )
        )
    return units


def _markup_units(raw: bytes, file: str, layer: str, base_id: str) -> list[Unit]:
    doc = raw.decode("utf-8", errors="replace")
    is_jats = "<table-wrap" in doc or "<article" in doc[:5000] and "jats" in doc[:5000].lower()
    if is_jats:
        tbl_re = re.compile(r"<table-wrap[\s>].*?</table-wrap>", re.S)
    else:
        tbl_re = re.compile(r"<figure[^>]*>(?:(?!</figure>).)*?<table[\s>].*?</figure>|<table[\s>].*?</table>", re.S | re.I)
    units: list[Unit] = []
    title_m = re.search(r"<article-title[^>]*>(.*?)</article-title>|<title[^>]*>(.*?)</title>", doc, re.S | re.I)
    title = _norm_space(_strip_tags(next((g for g in (title_m.groups() if title_m else ()) if g), "")))
    for t_i, m in enumerate(tbl_re.finditer(doc)):
        frag = m.group(0)
        if not re.search(r"\d", _strip_tags(frag)):
            continue
        slim = _slim_markup(frag)
        units.append(
            Unit(
                kind="table",
                unit_id=f"{base_id}/table{t_i}",
                file=file,
                text=f"File: {file}\nArticle: {title}\nOne table from the article, as markup:\n\n{slim}",
                check_texts={"": _strip_tags(frag)},
                layer=layer,
            )
        )
    body = tbl_re.sub(" ", doc)
    body = re.sub(r"<ref-list.*?</ref-list>|<back>.*?</back>|<head>.*?</head>|<nav.*?</nav>", " ", body, flags=re.S | re.I)
    body = re.sub(r"<(bibliography|footer)[^>]*>.*?</\1>", " ", body, flags=re.S | re.I)
    units += _prose_units(_strip_tags(body), file, layer, f"{base_id}")
    return units


def _pdf_units(raw: bytes, file: str, layer: str, base_id: str, scratch: Path) -> list[Unit]:
    work = Path(tempfile.mkdtemp(prefix="mx-pdf-", dir=scratch))
    try:
        pdf = work / "in.pdf"
        pdf.write_bytes(raw)
        info = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True, check=True).stdout
        pages = int(re.search(r"Pages:\s+(\d+)", info).group(1))
        units = []
        for start in range(1, pages + 1, PAGES_PER_CALL):
            end = min(pages, start + PAGES_PER_CALL - 1)
            texts: dict[str, str] = {}
            images: list[bytes] = []
            for p in range(start, end + 1):
                texts[str(p)] = subprocess.run(
                    ["pdftotext", "-layout", "-f", str(p), "-l", str(p), str(pdf), "-"],
                    capture_output=True, text=True, check=True,
                ).stdout
                prefix = work / f"p{p}"
                subprocess.run(
                    ["pdftoppm", "-r", str(PDF_DPI), "-jpeg", "-jpegopt", "quality=75", "-f", str(p), "-l", str(p), "-singlefile", str(pdf), str(prefix)],
                    check=True,
                )
                img = prefix.with_suffix(".jpg")
                images.append(img.read_bytes())
                img.unlink()
            body = "\n\n".join(f"=== Page {p} text layer ===\n{t}" for p, t in texts.items())
            units.append(
                Unit(
                    kind="table",
                    unit_id=f"{base_id}/pages{start}-{end}",
                    file=file,
                    text=(
                        f"File: {file}\nPages {start} to {end} of {pages}. One image per page follows in page "
                        f"order, then the text layer of the same pages. Read tables from the images; use the text "
                        f"layer to copy values exactly.\n\n{body}"
                    ),
                    images=images,
                    check_texts=texts,
                    layer=layer,
                    pdf=raw,
                )
            )
        return units
    finally:
        shutil.rmtree(work, ignore_errors=True)


def units_for_bytes(raw: bytes, file: str, layer: str, base_id: str, scratch: Path) -> list[Unit]:
    low = file.lower()
    if raw[:5] == b"%PDF-":
        return _pdf_units(raw, file, layer, base_id, scratch)
    if raw[:2] == b"PK":
        zf = zipfile.ZipFile(io.BytesIO(raw))
        names = zf.namelist()
        if any(n.startswith("xl/") for n in names):
            return _xlsx_units(raw, file, layer, base_id)
        units: list[Unit] = []
        for m_i, name in enumerate(sorted(names)):
            if name.endswith("/"):
                continue
            units += units_for_bytes(zf.read(name), name, layer, f"{base_id}/m{m_i}", scratch)
        return units
    if low.endswith((".tsv", ".csv")):
        return _delimited_units(raw, file, layer, base_id)
    head = raw[:4000].lstrip().lower()
    if low.endswith((".xml", ".html", ".htm")) or head.startswith((b"<?xml", b"<!doctype", b"<html", b"<article")):
        return _markup_units(raw, file, layer, base_id)
    return []

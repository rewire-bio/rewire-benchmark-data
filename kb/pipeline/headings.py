"""Headings a later block of a split table lost, read back from the structured table.

A publisher may mark one printed table as several table elements in one wrapper: Table 1 with a
block of rows in eV and a block in nm, under one heading row ("median | mean"). The extractor reads
each element on its own (tables `tbl1#0`, `tbl1#1`), so a value in a later block carries its own
block's headings and not the ones printed once above the first. The structure stage stores the
wrapper as the one table it is printed as. For each value of a later block, `headed` finds the cell
that prints it there and gives the value the header cells above it that its labels lack.

Only values of a later block (`...#1`, `...#2`) are touched, and only header cells are added.

A second repair, `told_apart`, is for rows printed under the row they vary. A table prints a model
in one row and a variant of it in the next, with only the change in the first column ("GLM-5.1",
then "- hit labels"; "Gemini-3.1-Pro", then "w/o labels"). The extractor gives the variant row its
own text and the group title, so the same variant under five models is five values with the same
labels, and all but one are dropped as copies. Where values of one table share their labels but
are printed in different rows, each gets the first-column text of the row it stands under: the
nearest row above whose first-column text is printed once in that column. A group is left as it
is unless every one of its rows has such a row and no two share it.
"""

from __future__ import annotations

import re
from typing import Any

from kb.pipeline.contracts import ExtractedValue, Extraction
from kb.pipeline.structure.locate import Locator, squash
from kb.pipeline.structure.model import Cell, Document, Table

LATER_BLOCK = re.compile(r"#[1-9]\d*$")


def above(table: Table, cell: Cell) -> list[str]:
    """The header cells printed over the cell's column, top first."""
    over = [
        c
        for c in table.cells
        if c.header and c.row < cell.row and c.col <= cell.col < c.col + c.col_span and squash(c.text)
    ]
    return [c.text for c in sorted(over, key=lambda c: (c.row, c.col))]


def headed(doc: Extraction, document: Document, placed: list[dict[str, Any]]) -> Extraction:
    """The extraction with the lost headings on the values of later blocks. `placed` is the paper's
    files as the extractor laid them out (path and sha256), which names the file a value is in."""
    later = [r for r in doc.records if r.table_ref and LATER_BLOCK.search(r.table_ref)]
    if not later:
        return doc
    locator = Locator(document)
    cells = {(c.address.file, c.address.value): (t, c) for t in document.tables for c in t.cells}
    shas = {f["path"]: f["sha256"] for f in placed}
    changed: dict[str, ExtractedValue] = {}
    for record in later:
        address = record.printed_at
        if address is None and (sha := shas.get(record.file or "")):
            address, _ = locator.cell(sha, record.value, labels=record.labels)
        found = cells.get((address.file, address.value)) if address else None
        if not found:
            continue
        has = {squash(x) for x in record.labels}
        new = [t for t in dict.fromkeys(above(*found)) if squash(t) not in has]
        if not new:
            continue
        extra = record.model_extra or {}
        rows, columns = extra.get("row_labels"), extra.get("column_labels")
        update: dict[str, Any] = {"labels": [*record.labels, *new]}
        if isinstance(rows, list) and isinstance(columns, list) and [*rows, *columns] == record.labels:
            update = {"labels": [*rows, *new, *columns], "column_labels": [*new, *columns]}
        changed[record.pred_id] = record.model_copy(update=update)
    if not changed:
        return doc
    return doc.model_copy(update={"records": [changed.get(r.pred_id, r) for r in doc.records]})


PAGE = re.compile(r"page=(\d+)&")


def page_of(table: Table) -> tuple[str, str, int] | None:
    """The file and page a PDF table is printed on (from its first cell), None for any other table."""
    first = next((c.address for c in table.cells if c.address.kind == "pdf-rect"), None)
    found = PAGE.match(first.value) if first else None
    return (first.file, first.member or "", int(found.group(1))) if first and found else None


def continued(document: Document) -> Document:
    """The document with the header of a table on the tables that carry it on over the next pages.

    A long table is printed over several pages and its header only on the first, so the grids read
    from the later pages hold numbers under no name: 66 rows by 15 columns whose systems are in
    the header a page back. A table is taken as carrying on the one before it when it has no header
    cell, is the first table of its page, and the last table of the page before (in the same file)
    has a header and as many columns, with a name over every column of numbers (a header read
    with gaps is damaged, and carried on it would put a page of values under the wrong names). It
    then gets that header's cells above its own rows, each
    with the address of the place that prints it. Tables from a file's own markup are left alone."""
    pages = [page_of(t) if t.read_by != "markup" else None for t in document.tables]
    tables = list(document.tables)
    changed = False
    for n, table in enumerate(tables):
        here = pages[n]
        if here is None or any(c.header for c in table.cells):
            continue
        before = [k for k in range(n) if pages[k] and pages[k][:2] == here[:2] and pages[k][2] <= here[2]]
        if not before or pages[before[-1]] != (*here[:2], here[2] - 1):
            continue  # another table of its own page stands before it, or none on the page before
        first = tables[before[-1]]
        header = [c for c in first.cells if c.header]
        if not header or first.cols != table.cols or not names_every_column(first):
            continue
        down = max(c.row + c.row_span - 1 for c in header)
        moved = [c.model_copy(update={"row": c.row + down}) for c in table.cells]
        tables[n] = table.model_copy(update={"rows": table.rows + down, "cells": [*header, *moved]})
        changed = True
    return document.model_copy(update={"tables": tables}) if changed else document


# A printed number with what may stand around it (sign, percent, spread, interval, footnote mark)
# and no word: "3.8-0-ge9d8068" is a version, not a number.
NUMBER_CELL = re.compile(r"(?=.*\d)[\s\d.,%+\-\u2212\u2013\u00b1()/\[\]eE\u00d7^*\u2020\u2021\u00a7]+")


def names_every_column(table: Table) -> bool:
    """Whether a header cell with text stands over every column that has a number in a body cell.
    Label columns may go unnamed ("Method" and a blank beside it), value columns may not."""
    named = {col for c in table.cells if c.header and c.text.strip() for col in range(c.col, c.col + c.col_span)}
    valued = {c.col for c in table.cells if not c.header and NUMBER_CELL.fullmatch(c.text)}
    return valued <= named


FIGURE = re.compile(r"^(.*/figure(?:\[\d+\])?)/(?!.*/figure(?:\[\d+\])?/)")


def figure_of(path: str) -> str:
    """The path of the innermost figure element a path lies in, or ""."""
    found = FIGURE.match(path)
    return found.group(1) if found else ""


def figure_captions(document: Document) -> dict[tuple[str, str], str]:
    """{(file, figure path): caption} for the figures of HTML articles, which print a table inside
    a figure with its caption beside it, not inside the table element."""
    out: dict[tuple[str, str], str] = {}
    for passage in document.passages:
        at = passage.address
        if at.kind == "xpath" and re.search(r"/figcaption(?:\[\d+\])?$", at.value):
            out.setdefault((at.file, figure_of(at.value)), passage.text)
    return out


def named_caption(figure: str) -> re.Pattern | None:
    """What a caption of the figure called `figure` ("Extended Data Fig. 5") starts with: its name,
    "Fig." or "Figure" alike, then a mark that ends the name ("Fig. 5 | Codon usage", "Figure 5.
    Codon usage", "Fig. 5: ..."). A sentence about the figure ("Figure 5 shows ...") has no such mark."""
    words = re.findall(r"[a-z]+|\d+", figure.casefold())
    if not words or not any(w.isdigit() for w in words):
        return None
    parts = [r"fig(?:ure|s)?" if w in ("fig", "figure", "figs") else re.escape(w) for w in words]
    return re.compile(r"^\W*" + r"\W*".join(parts) + r"\s*[|.:]", re.IGNORECASE)


def captions_by_name(document: Document, names: set[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """{(file, figure name): caption} for figure names read with a value, from the passage that
    starts with the name: in the value's own file first, then in any file of the paper (a chart of
    the PDF whose caption the article's markup prints)."""
    out = {}
    for file, name in sorted(names):
        starts = named_caption(name)
        found = [p for p in document.passages if starts and starts.match(p.text)]
        found.sort(key=lambda p: p.address.file != file)
        if found:
            out[file, name] = found[0].text
    return out


def extra(record: ExtractedValue, field: str) -> str:
    return (record.model_extra or {}).get(field) or ""


def captioned(doc: Extraction, document: Document) -> Extraction:
    """The extraction with the stored table's caption on each table value that has none. A value
    read from a table's markup carries no caption, and the caption is often the one place that
    names the metric ("... measured by Adjusted Rand Index (ARI)" over columns "0 | 1 | 2"). A table
    of an HTML article takes the caption of the figure it is printed in. A value read from a chart
    takes the passage that starts with its figure's name ("Extended Data Fig. 5 | Codon usage ...")
    as `figure_caption`: it says what the chart shows, which the results gate cannot tell from the
    labels. It is kept apart from `caption` because it names no one value's metric: read as one, a
    chart of standard deviations took the metric its caption names."""
    figures = figure_captions(document)
    captions = {
        (c.address.file, c.address.value): caption
        for t in document.tables
        if (caption := t.caption or figures.get((t.address.file, figure_of(t.address.value)), ""))
        for c in t.cells
    }
    changed: dict[str, ExtractedValue] = {}
    charts = [r for r in doc.records if r.kind == "figure" and not extra(r, "caption") and extra(r, "figure_id")]
    named = captions_by_name(document, {(r.file or "", extra(r, "figure_id")) for r in charts})
    for record in charts:
        if caption := named.get((record.file or "", extra(record, "figure_id"))):
            changed[record.pred_id] = record.model_copy(update={"figure_caption": caption})
    for record in doc.records:
        at = record.printed_at
        caption = captions.get((at.file, at.value)) if at else None
        if caption and record.kind == "table" and not extra(record, "caption"):
            changed[record.pred_id] = record.model_copy(update={"caption": caption})
    if not changed:
        return doc
    return doc.model_copy(update={"records": [changed.get(r.pred_id, r) for r in doc.records]})


def under(table: Table, row: int, first: dict[int, str], once: set[str]) -> int | None:
    """The row a row stands under: the nearest one above whose first-column text the column prints
    once. A row of one cell (a group's title) or a header row ends the search."""
    width = {r: sum(1 for c in table.cells if c.row == r) for r in range(1, row)}
    heads = {c.row for c in table.cells if c.header}
    for above_row in range(row - 1, 0, -1):
        text = first.get(above_row)
        if above_row in heads or width[above_row] < 2 or not text:
            return None
        if text in once:
            return above_row
    return None


def told_apart(doc: Extraction, document: Document) -> Extraction:
    cells = {(c.address.file, c.address.value): (t, c) for t in document.tables for c in t.cells}
    groups: dict[tuple, list[tuple[ExtractedValue, Table, Cell]]] = {}
    printed: dict[tuple[str, int], list[str]] = {}  # the labels the extractor gave the values of each row
    for record in doc.records:
        found = cells.get((record.printed_at.file, record.printed_at.value)) if record.printed_at else None
        if not found:
            continue
        table, cell = found
        printed.setdefault((table.id, cell.row), []).extend(record.labels)
        groups.setdefault((table.id, cell.col, tuple(record.labels)), []).append((record, table, cell))
    changed: dict[str, ExtractedValue] = {}
    for (_, _, labels), group in groups.items():
        table = group[0][1]
        if len({cell.row for _, _, cell in group}) < 2:
            continue
        first = {c.row: squash(c.text) for c in table.cells if c.col == 1}
        texts = list(first.values())
        once = {t for t in texts if t and texts.count(t) == 1}
        rows = {cell.row: under(table, cell.row, first, once) for _, _, cell in group}
        if None in rows.values() or len(set(rows.values())) < len(rows):
            continue
        for record, _, cell in group:
            parent = first[rows[cell.row]]
            written = next((x for x in printed.get((table.id, rows[cell.row]), []) if squash(x) == parent), None)
            name = written or next(c.text for c in table.cells if c.col == 1 and c.row == rows[cell.row])
            own = first.get(cell.row)
            at = next((i for i, x in enumerate(labels) if squash(x) == own), len(labels))
            # `varies` keeps the name for a table reading, which reads the row's own label from the grid
            update: dict[str, Any] = {"labels": [*labels[:at], name, *labels[at:]], "varies": name}
            row_labels = (record.model_extra or {}).get("row_labels")
            if isinstance(row_labels, list) and list(labels[: len(row_labels)]) == row_labels:
                cut = min(at, len(row_labels))
                update["row_labels"] = [*row_labels[:cut], name, *row_labels[cut:]]
            changed[record.pred_id] = record.model_copy(update=update)
    if not changed:
        return doc
    return doc.model_copy(update={"records": [changed.get(r.pred_id, r) for r in doc.records]})

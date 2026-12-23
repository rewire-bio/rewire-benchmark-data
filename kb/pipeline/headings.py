"""Headings a later block of a split table lost, read back from the structured table.

A publisher may mark one printed table as several table elements in one wrapper: Table 1 with a
block of rows in eV and a block in nm, under one heading row ("median | mean"). The extractor reads
each element on its own (tables `tbl1#0`, `tbl1#1`), so a value in a later block carries its own
block's headings and not the ones printed once above the first. The structure stage stores the
wrapper as the one table it is printed as. For each value of a later block, `headed` finds the cell
that prints it there and gives the value the header cells above it that its labels lack.

Only values of a later block (`...#1`, `...#2`) are touched, and only header cells are added.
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

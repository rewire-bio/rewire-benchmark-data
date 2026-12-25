"""A table printed over several pages keeps its header on every page (headings.continued)."""

from __future__ import annotations

from kb.pipeline import headings
from kb.pipeline.structure.model import Address, Cell, Document, Table

SHA = "a" * 64


def cell(row: int, col: int, text: str, page: int, header: bool = False, kind: str = "pdf-rect") -> Cell:
    value = f"page={page}&viewrect={col * 10}.0,{row * 10}.0,8.0,8.0" if kind == "pdf-rect" else f"r{row}c{col}"
    return Cell(
        row=row, col=col, text=text, header=header, address=Address(file=SHA, kind=kind, value=value, exact=text)
    )


def table(
    name: str, page: int, rows: list[list[str]], header_rows: int = 0, by: str = "reader", kind: str = "pdf-rect"
):
    cells = [
        cell(r, c, text, page, r <= header_rows, kind) for r, row in enumerate(rows, 1) for c, text in enumerate(row, 1)
    ]
    return Table(id=name, rows=len(rows), cols=len(rows[0]), cells=cells, address=cells[0].address, read_by=by)


def document(*tables: Table) -> Document:
    return Document(work_id="w", parser={"name": "p", "version": "1"}, files=[], tables=list(tables))


FIRST = table("t1", 3, [["Cell line", "ToolA", "ToolB"], ["HeLa", "0.91", "0.88"]], header_rows=1)
NEXT = table("t2", 4, [["K562", "0.70", "0.75"], ["A549", "0.66", "0.61"]])
THIRD = table("t3", 5, [["HepG2", "0.50", "0.55"]])


def test_a_table_carried_on_to_the_next_pages_gets_the_header_of_the_first():
    out = headings.continued(document(FIRST, NEXT, THIRD))
    assert out.tables[0] == FIRST
    for carried, was in ((out.tables[1], NEXT), (out.tables[2], THIRD)):
        assert carried.rows == was.rows + 1 and carried.id == was.id
        top = [c for c in carried.cells if c.header]
        # the header cells are the first page's own, each with the address of the place that prints it
        assert [(c.row, c.text, c.address) for c in top] == [(1, c.text, c.address) for c in FIRST.cells if c.header]
        assert [(c.row, c.text) for c in carried.cells if not c.header] == [(c.row + 1, c.text) for c in was.cells]
    value = next(c for c in out.tables[1].cells if c.text == "0.75")
    assert headings.above(out.tables[1], value) == ["ToolB"]


def test_only_a_headless_first_table_of_the_next_page_with_the_same_columns_is_carried_on():
    def same(*tables: Table) -> bool:
        made = document(*tables)
        return headings.continued(made) is made

    assert same(FIRST) and same(NEXT, THIRD)  # nothing before it; nothing with a header before it
    assert same(FIRST, table("t2", 5, NEXT_ROWS))  # not the next page
    assert same(FIRST, table("t2", 4, [["K562", "0.70"]]))  # other columns
    assert same(FIRST, table("t2", 4, [["Tissue", "N", "Age"], ["Liver", "3", "50"]], header_rows=1))  # its own header
    assert same(FIRST, table("t2", 4, NEXT_ROWS, by="markup"))  # the file's own markup says what a table is
    assert same(FIRST, table("t2", 4, NEXT_ROWS, kind="csv-cell"))  # not printed on a page
    # a header read with a gap over a value column is damaged: nothing is carried on from it
    assert same(table("t1", 3, [["Cell line", "ToolA", ""], ["HeLa", "0.91", "0.88"]], header_rows=1), NEXT)
    assert not same(table("t1", 3, [["", "ToolA", "ToolB"], ["HeLa", "0.91", "0.88"]], header_rows=1), NEXT)
    # a second label column may go unnamed, and a header of two rows names a column in either
    wide = [["Method", "", "F1"], ["GATK", "SNP", "0.91"]]
    assert not same(table("t1", 3, wide, header_rows=1), table("t2", 4, [["GATK", "indel", "0.70"]]))
    version = [["Tool", "F1", ""], ["GATK", "0.91", "3.8-0-ge9d8068"]]
    assert not same(table("t1", 3, version, header_rows=1), NEXT)  # a version string is no number
    two = [["", "Called", ""], ["Dataset", "", "Recall"], ["HG001", "12", "0.91"]]
    assert not same(table("t1", 3, two, header_rows=2), NEXT)
    other = table("t0", 4, [["x", "1"]])
    assert same(FIRST, other, NEXT)  # another table of its own page stands before it
    # the table before must be the last of its page: here a later table of page 3 comes between
    assert same(FIRST, table("t1b", 3, [["a", "1"]]), NEXT)
    # another file's table on the page before is not its beginning
    far = NEXT.model_copy(
        update={
            "cells": [
                c.model_copy(update={"address": c.address.model_copy(update={"file": "b" * 64})}) for c in NEXT.cells
            ]
        }
    )
    assert same(FIRST, far)


NEXT_ROWS = [["K562", "0.70", "0.75"]]

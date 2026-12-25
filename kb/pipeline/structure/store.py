"""Build, check, save and search a source's normalised store.

    build(work_id, files)        read each archived file once into a Document
    check(document, read)        every address followed back to the bytes; the misses
    save(document, folder, read) refuses a document with a miss, then writes document.json
                                 (the contract) and index.sqlite (the same content, searchable)
    Index(folder / "index.sqlite")  what every later step uses to find and cite content

The store is derived: it can be deleted and rebuilt from the archive. Records cite addresses, which
point into the archive, never rows of this store.
"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
from collections.abc import Callable
from pathlib import Path

from kb.pipeline.structure import pdf
from kb.pipeline.structure import read as readers
from kb.pipeline.structure.model import Address, Document, Parser, SourceFile, Table


def version(by: str = "") -> str:
    """The parser version: 12 hex of the sha256 of this package's code and the name of the PDF table
    reader, so two readers, or two versions of the code, never write to the same folder."""
    digest = hashlib.sha256(by.encode())
    for path in sorted(Path(__file__).parent.glob("*.py")):
        digest.update(path.name.encode() + b"\0" + path.read_bytes())
    return digest.hexdigest()[:12]


Read = Callable[[str], "bytes | None"]


class Unfaithful(Exception):
    """A document with addresses that do not lead back to their text. It may not be stored."""


def build(work_id: str, files: list[tuple[str, str, str, bytes]], tables_of: pdf.Transcribe | None = None,
          by: str = "", tables_only: dict[str, set[str]] | None = None) -> Document:  # fmt: skip
    """`files` are (sha256, role, name, bytes) of one work's archived files. `tables_of` proposes the
    grids of PDF tables and `by` names it (a model id, or "ruling lines"); without it PDFs are listed as unread.
    `tables_only` names, by sha256, the PDFs read for tables alone and which of them (none named: all)."""
    doc = Document(work_id=work_id, parser=Parser(name="kb.pipeline.structure", version=version(by)), files=[])
    for sha, role, name, data in sorted(files, key=lambda f: (f[1], f[0])):
        doc.files.append(SourceFile(sha256=sha, role=role, name=name))
        tables, passages, unread = readers.read_file(
            sha,
            name,
            data,
            None,
            (len(doc.tables) + 1, len(doc.passages) + 1),
            tables_of,
            by,
            (tables_only or {}).get(sha),
        )
        doc.tables += tables
        doc.passages += passages
        doc.unread.update({f"{sha[:12]}:{k}": v for k, v in unread.items()})
    return doc


def addresses(doc: Document) -> list[tuple[str, Address]]:
    out = [(p.id, p.address) for p in doc.passages]
    for t in doc.tables:
        out += [(f"{t.id} r{c.row} c{c.col}", c.address) for c in t.cells]
    return out


def check(doc: Document, read: Read, moved: dict[str, dict[str, str]] | None = None) -> list[str]:
    """Each cell or passage address that does not resolve to its `exact` text in the original, and
    each table address that names no region of its file, with why. `moved` is the member map of the
    packed files the archive withdrew (`works.moved`): a document written while a zip was held
    still checks against the member files."""
    names = {f.sha256: f.name for f in doc.files}
    misses = []
    cache: dict = {}
    for where, address in addresses(doc):
        address, data = readers.fetched(address, read, moved)
        if data is None:
            misses.append(f"{where}: file {address.file[:12]} is not held")
            continue
        try:
            found = readers.resolve(address, data, names.get(address.file, ""), cache)
        except readers.Unresolved as error:
            misses.append(f"{where}: {error}")
            continue
        if found != address.exact:
            misses.append(f"{where}: {address.value} prints {found[:60]!r}, not {address.exact[:60]!r}")
    for table in doc.tables:
        at, data = readers.fetched(table.address, read, moved)
        try:
            if data is not None:  # a file that is not held is already a miss of each of the table's cells
                readers.exists(at, data, names.get(at.file, ""), cache)
        except readers.Unresolved as error:
            misses.append(f"{table.id}: {error}")
    return misses


SCHEMA = """
create table file(sha256 text, role text, name text);
create table tbl(id text primary key, label text, caption text, footnotes text, rows int, cols int, address text,
                 read_by text);
create table cell(tbl text, row int, col int, row_span int, col_span int, header int, text text, address text);
create index cell_at on cell(tbl, row, col);
create index cell_address on cell(address);
create virtual table passage using fts5(id unindexed, section, text, address unindexed);
create virtual table caption using fts5(tbl unindexed, text);
"""


def save(doc: Document, folder: Path, read: Read) -> Path:
    misses = check(doc, read)
    if misses:
        raise Unfaithful(f"{len(misses)} of {len(addresses(doc))} addresses do not resolve: " + "; ".join(misses[:5]))
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "document.json").write_text(doc.model_dump_json(indent=1) + "\n")
    return write_index(doc, folder / "index.sqlite")


def write_index(doc: Document, path: Path) -> Path:
    """The search database of a document that was checked when it was stored."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.unlink(missing_ok=True)
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.executemany("insert into file values(?,?,?)", [(f.sha256, f.role, f.name) for f in doc.files])
    for t in doc.tables:
        row = (t.id, t.label, t.caption, t.footnotes, t.rows, t.cols, t.address.model_dump_json(), t.read_by)
        db.execute("insert into tbl values(?,?,?,?,?,?,?,?)", row)
        db.execute("insert into caption values(?,?)", (t.id, " ".join([t.label, t.caption, t.footnotes])))
        cells = [(t.id, c.row, c.col, c.row_span, c.col_span, int(c.header), c.text, c.address.model_dump_json())
                 for c in t.cells]  # fmt: skip
        db.executemany("insert into cell values(?,?,?,?,?,?,?,?)", cells)
    db.executemany("insert into passage values(?,?,?,?)",
                   [(p.id, p.section, p.text, p.address.model_dump_json()) for p in doc.passages])  # fmt: skip
    db.commit()
    db.close()
    return path


def phrase(query: str) -> str:
    """The query's words as an FTS5 expression: all of them, each taken literally."""
    words = [w.replace('"', "") for w in query.split()]
    return " AND ".join(f'"{w}"' for w in words if w)


class Index:
    """Read-only search over one source's store. Every hit comes with the address to cite."""

    def __init__(self, path: Path):
        self.db = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        self.read: dict[str, list[dict]] = {}

    @classmethod
    def of(cls, doc: Document, folder: Path) -> Index:
        """The index of a stored document, for a stage that was handed the document itself."""
        return cls(write_index(doc, folder / "index.sqlite"))

    def at(self, address: Address) -> tuple[str, int, int] | None:
        """The table, row and column of the cell with this address."""
        sql = "select tbl, row, col from cell where address = ?"
        return self.db.execute(sql, (address.model_dump_json(),)).fetchone()

    def find(self, query: str, k: int = 5) -> list[dict]:
        """Passages holding every word of the query, best first."""
        rows = self.db.execute(
            "select id, section, text, address from passage where passage match ? order by rank limit ?",
            (phrase(query), k),
        ).fetchall()
        return [{"id": i, "section": s, "text": t, "address": Address.model_validate_json(a)} for i, s, t, a in rows]

    def tables(self, query: str = "") -> list[dict]:
        """Every table, or those whose label, caption or footnotes hold every word of the query."""
        sql = "select id, label, caption, footnotes, rows, cols, read_by from tbl"
        if phrase(query):
            sql += " where id in (select tbl from caption where caption match ?)"
        keys = ("id", "label", "caption", "footnotes", "rows", "cols", "read_by")
        return [
            dict(zip(keys, r, strict=True)) for r in self.db.execute(sql, (phrase(query),) if phrase(query) else ())
        ]

    def cells(self, table: str, text: str | None = None) -> list[dict]:
        """A table's cells in reading order, or only those printing `text`."""
        sql = "select row, col, row_span, col_span, header, text, address from cell where tbl = ?"
        rows = self.db.execute(sql + (" and text = ?" if text is not None else "") + " order by row, col",
                               (table, text) if text is not None else (table,)).fetchall()  # fmt: skip
        keys = ("row", "col", "row_span", "col_span", "header", "text")
        return [{**dict(zip(keys, r[:6], strict=True)), "address": Address.model_validate_json(r[6])} for r in rows]

    def address(self, ref: str) -> Address:
        """The address a short reference stands for: `t3` (a table), `t3!r4c2` (the cell at row 4,
        column 2) or `p12` (a passage). These are what agents cite; a record stores the address."""
        found = REF.fullmatch(ref.strip())
        if not found:
            raise KeyError(f"not a reference: {ref} (use t3, t3!r4c2 or p12)")
        if found.group("passage"):
            row = self.db.execute("select address from passage where id = ?", (found.group("passage"),)).fetchone()
        elif found.group("row"):
            at = [
                c
                for c in self.cells(found.group("table"))
                if covers(c, int(found.group("row")), int(found.group("col")))
            ]
            return at[0]["address"] if at else self._none(ref)
        else:
            row = self.db.execute("select address from tbl where id = ?", (found.group("table"),)).fetchone()
        return Address.model_validate_json(row[0]) if row else self._none(ref)

    @staticmethod
    def _none(ref: str) -> Address:
        raise KeyError(f"nothing at {ref}")

    def context(self, table: str, row: int, col: int) -> dict:
        """What a reader of the table sees around one cell: caption, headings above, labels to the left.

        Headings are the header cells over the column; where a file marks none (a spreadsheet), the
        cells above that are not numbers. Labels are the cells to the left in the row that are not
        numbers, after the nearest row above that prints a single label (a section of the table).
        """
        found = self.db.execute("select label, caption, footnotes from tbl where id = ?", (table,)).fetchone()
        if table not in self.read:  # the store is read-only, so a table is read once
            self.read[table] = self.cells(table)
        cells = self.read[table]
        at = [c for c in cells if covers(c, row, col)]
        if not found or not at:
            raise KeyError(f"no cell at row {row}, column {col} of {table}")
        marked = any(c["header"] for c in cells)
        names = [c for c in cells if (c["header"] if marked else not NUMBER.fullmatch(c["text"]))]
        above = [c["text"] for c in names if c["row"] < at[0]["row"] and c["col"] <= col < c["col"] + c["col_span"]]
        left = [c["text"] for c in cells if c["col"] < at[0]["col"] and c["row"] <= row < c["row"] + c["row_span"]]
        alone: dict[int, list[dict]] = {}
        for c in cells:
            alone.setdefault(c["row"], []).append(c)
        # a row that prints one label and nothing else heads the rows under it, up to the next such row
        lone = [r[0] for n, r in sorted(alone.items()) if n < at[0]["row"] and len(r) == 1]
        heads = [c["text"] for c in lone if not c["header"] and not NUMBER.fullmatch(c["text"])]
        section = heads[-1:] if len(alone[at[0]["row"]]) > 1 else []
        # a label printed once for a group of rows: where this row prints nothing in a column to the
        # left, the label is the nearest one above it in that column, down to the last section row
        floor = max((c["row"] for c in lone if not c["header"]), default=0)
        mine = {k for c in alone[at[0]["row"]] for k in range(c["col"], c["col"] + c["col_span"])}
        for k in sorted(set(range(1, at[0]["col"])) - mine if section or left else ()):
            over = [c for c in cells if c["col"] == k and floor < c["row"] < at[0]["row"] and not c["header"]]
            if over and not NUMBER.fullmatch(over[-1]["text"]):
                left.insert(0, over[-1]["text"])
        return {
            "table": found[0], "caption": found[1], "footnotes": found[2], "columns": above,
            "rows": [*section, *(t for t in left if not NUMBER.fullmatch(t))],
            "text": at[0]["text"], "address": at[0]["address"],
        }  # fmt: skip


REF = re.compile(r"(?P<table>t\d+)(?:!r(?P<row>\d+)c(?P<col>\d+))?|(?P<passage>p\d+)")
NUMBER = re.compile(r"[-+\u2212\u00b1(]*[\d.,]+\s*%?(\s*[(\u00b1]\s*[\d.,]+\s*%?\)?)?")


def covers(cell: dict, row: int, col: int) -> bool:
    return cell["row"] <= row < cell["row"] + cell["row_span"] and cell["col"] <= col < cell["col"] + cell["col_span"]


def load(folder: Path) -> Document:
    return Document.model_validate(json.loads((folder / "document.json").read_text()))


def grid_of(table: Table) -> list[list[str]]:
    """The table as rows of text, a spanning cell repeated in every place it covers."""
    rows = [[""] * table.cols for _ in range(table.rows)]
    for c in table.cells:
        for i in range(c.row_span):
            for j in range(c.col_span):
                if c.row + i <= table.rows and c.col + j <= table.cols:
                    rows[c.row + i - 1][c.col + j - 1] = c.text
    return rows

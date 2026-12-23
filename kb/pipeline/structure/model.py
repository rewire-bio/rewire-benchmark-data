"""The contract of the normalised store (layer 2): what a source prints, and where.

A `Document` is one work's files read once into tables and passages. It states what is printed and
decides nothing: there is no field here for a model, a metric or a judgement, and `Closed` refuses
one. Every table, cell and passage carries an `Address` into the archived original, with the
printed text beside it, so a program can go back to the bytes and see the same words.

An address is the file's sha256, the member when the file is an archive, and a selector in the
standard form for that kind of file:

    csv-cell     cell=<row>,<column>, counted from 1 with the header row      RFC 7111
    sheet-cell   '<sheet>'!<A1 cell>                                           spreadsheet A1 notation
    xpath        the path of the element in the XML or HTML                    W3C XPathSelector
    text-line    line=<from>,<to>, gaps between lines counted from 0           RFC 5147
    pdf-rect     page=<n>&viewrect=<left>,<top>,<width>,<height>, in points     RFC 8118

`Address.annotation()` gives the same address as a W3C Web Annotation target, which is the form to
publish.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1"
SHA256 = r"^[0-9a-f]{64}$"
Kind = Literal["csv-cell", "sheet-cell", "xpath", "text-line", "pdf-rect"]
CONFORMS = {
    "csv-cell": "http://tools.ietf.org/rfc/rfc7111",
    "text-line": "http://tools.ietf.org/rfc/rfc5147",
    "pdf-rect": "http://tools.ietf.org/rfc/rfc8118",
}


class Closed(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Address(Closed):
    file: str = Field(pattern=SHA256)  # the archived original
    member: str | None = None  # the path inside it, when it is an archive
    kind: Kind
    value: str
    exact: str  # the text printed there, whitespace collapsed

    def annotation(self) -> dict[str, Any]:
        """The address as a W3C Web Annotation target: a position, refined by the printed text."""
        if self.kind == "xpath":
            selector: dict[str, Any] = {"type": "XPathSelector", "value": self.value}
        else:
            selector = {"type": "FragmentSelector", "value": self.value}
            if self.kind in CONFORMS:
                selector["conformsTo"] = CONFORMS[self.kind]
        if self.exact:
            selector["refinedBy"] = {"type": "TextQuoteSelector", "exact": self.exact}
        source = f"urn:sha256:{self.file}" + (f"!/{self.member}" if self.member else "")
        return {"source": source, "selector": selector}


class SourceFile(Closed):
    sha256: str = Field(pattern=SHA256)
    role: str
    name: str = ""


class Cell(Closed):
    row: int = Field(ge=1)  # counted from 1 in the table as printed
    col: int = Field(ge=1)
    row_span: int = Field(default=1, ge=1)
    col_span: int = Field(default=1, ge=1)
    header: bool = False
    text: str
    address: Address


class Table(Closed):
    id: str
    label: str = ""  # "Table 2", a sheet's name, a file's name
    caption: str = ""
    footnotes: str = ""
    rows: int
    cols: int
    cells: list[Cell]
    address: Address
    read_by: str = "markup"  # what proposed the grid: the file's own markup, or the reader of a PDF


class Passage(Closed):
    """A paragraph of prose, or a line of a text file, under its section heading."""

    id: str
    section: str = ""
    text: str
    address: Address


class Parser(Closed):
    name: str
    version: str


class Document(Closed):
    schema_version: Literal["1"] = SCHEMA_VERSION
    work_id: str
    parser: Parser
    files: list[SourceFile]
    tables: list[Table] = []
    passages: list[Passage] = []
    unread: dict[str, str] = {}  # file or member that gave nothing, and why

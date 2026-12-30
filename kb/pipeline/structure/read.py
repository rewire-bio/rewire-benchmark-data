"""Readers: an archived file's bytes to tables and passages, each with its address.

One reader per kind of file. A reader copies what is printed and where; it never interprets. The
same functions resolve an address back to its text (`resolve`), so reading and checking cannot
drift apart. PDFs are not read here yet.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
from collections.abc import Callable, Iterator
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from kb.pipeline.structure import pdf
from kb.pipeline.structure.model import Address, Cell, Passage, Table

VERSION = "1"
TEXT_SUFFIX = (".md", ".txt", ".rst")
DELIMITED = {".csv": ",", ".tsv": "\t"}
MAX_MEMBER_BYTES = 20_000_000
TITLES = ("title", "label", "h1", "h2", "h3")
FLOATS = ("table-wrap", "fig", "figure")  # a passage inside one stands under its label
SECTIONS = ("sec", "section", "abstract")
A1 = re.compile(r"^'(.*)'!([A-Z]+)(\d+)$")


NO_READER = "a PDF, and no table reader was given"  # its paragraphs are read, its tables are not


class Unresolved(Exception):
    """An address that does not lead anywhere in the bytes it names."""


def clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def kind_of(name: str, data: bytes) -> str:
    """csv, tsv, xlsx, zip, xml, html, text or "" (not read), from the bytes first, then the name."""
    lower = name.lower()
    if data[:4] == b"PK\x03\x04" and zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return "xlsx" if "xl/workbook.xml" in z.namelist() else "zip"
    if data[:5] == b"%PDF-":
        return "pdf"
    for suffix in DELIMITED:
        if lower.endswith(suffix):
            return suffix[1:]
    if lower.endswith(TEXT_SUFFIX):
        return "text"
    head = data[:2000].lstrip().lower()
    if head.startswith(b"<?xml") or head.startswith(b"<!doctype article") or head.startswith(b"<article"):
        return "xml"
    if head.startswith(b"<!doctype html") or b"<html" in head:
        return "html"
    return sniffed(data[:20000])


def sniffed(sample: bytes) -> str:
    """tsv, csv or text for a file with no telling name: the archive names files by their hash.
    Delimited means at least three lines that all hold the same number of tabs, or of commas."""
    try:
        lines = [x for x in sample.decode("utf-8").split("\n")[:-1] if x.strip(" \r")][:20]
    except UnicodeDecodeError:
        return ""
    if "\x00" in sample.decode("utf-8") or not lines:
        return ""
    for mark, kind in (("\t", "tsv"), (",", "csv")):
        if len(lines) >= 3 and lines[0].count(mark) and len({x.count(mark) for x in lines}) == 1:
            return kind
    return "text"


# ------------------------------------------------------------------------------------------ delimited


def rows_of(data: bytes, delimiter: str) -> list[list[str]]:
    text = data.decode("utf-8-sig", "replace").replace("\x00", "")
    try:
        return list(csv.reader(io.StringIO(text, newline=""), delimiter=delimiter))
    except csv.Error:
        return []


def read_delimited(data: bytes, delimiter: str, at: dict[str, Any], name: str, number: int) -> list[Table]:
    rows = rows_of(data, delimiter)
    cells = [
        Cell(row=r, col=c, header=r == 1, text=clean(text),
             address=Address(**at, kind="csv-cell", value=f"cell={r},{c}", exact=clean(text)))
        for r, row in enumerate(rows, 1) for c, text in enumerate(row, 1) if clean(text)
    ]  # fmt: skip
    if not cells:
        return []
    width = max(len(r) for r in rows)
    whole = Address(**at, kind="csv-cell", value=f"cell=1,1-{len(rows)},{width}", exact="")
    label = name.rsplit("/", 1)[-1]
    return [Table(id=f"t{number}", label=label, rows=len(rows), cols=width, cells=cells, address=whole)]


# ---------------------------------------------------------------------------------------- spreadsheet


def column_letters(n: int) -> str:
    out = ""
    while n:
        n, rem = divmod(n - 1, 26)
        out = chr(65 + rem) + out
    return out


def column_number(letters: str) -> int:
    n = 0
    for ch in letters:
        n = n * 26 + ord(ch) - 64
    return n


FIXED = re.compile(r"#*(,?)#*0(?:\.(0+))?(%?)")


def shown(value: Any, number_format: str = "General") -> str:
    """A sheet cell as the sheet prints it. A number with a fixed number of decimals (0.000, #,##0.0,
    0.0%) is printed with them, rounded half up as a spreadsheet does; anything else as stored."""
    fixed = FIXED.fullmatch(number_format or "")
    if value is None or not fixed or isinstance(value, bool) or not isinstance(value, int | float):
        return "" if value is None else clean(str(value))
    comma, decimals, percent = fixed.groups()
    number = Decimal(repr(value)) * (100 if percent else 1)
    rounded = number.quantize(Decimal(1).scaleb(-len(decimals or "")), rounding=ROUND_HALF_UP)
    return f"{rounded:{',' if comma else ''}f}{percent}"


def workbook(data: bytes) -> Any:
    import openpyxl

    return openpyxl.load_workbook(io.BytesIO(data), data_only=True)


def read_sheets(data: bytes, at: dict[str, Any], number: int) -> list[Table]:
    out = []
    for sheet in workbook(data).worksheets:
        spans = {(m.min_row, m.min_col): (m.max_row - m.min_row + 1, m.max_col - m.min_col + 1)
                 for m in sheet.merged_cells.ranges}  # fmt: skip
        cells = []
        for row in sheet.iter_rows():
            for cell in row:
                text = shown(cell.value, cell.number_format)
                if not text:
                    continue
                value = f"'{sheet.title}'!{column_letters(cell.column)}{cell.row}"
                high, wide = spans.get((cell.row, cell.column), (1, 1))
                cells.append(Cell(row=cell.row, col=cell.column, row_span=high, col_span=wide, text=text,
                                  address=Address(**at, kind="sheet-cell", value=value, exact=text)))  # fmt: skip
        if cells:
            whole = Address(**at, kind="sheet-cell", value=f"'{sheet.title}'!A1", exact="")
            out.append(Table(id=f"t{number + len(out)}", label=sheet.title, rows=sheet.max_row, cols=sheet.max_column,
                             cells=cells, address=whole))  # fmt: skip
    return out


# --------------------------------------------------------------------------------------------- markup


def tree_of(data: bytes, html: bool) -> Any:
    from lxml import etree
    from lxml import html as lxml_html

    if html:
        return lxml_html.fromstring(data).getroottree()
    parser = etree.XMLParser(resolve_entities=False, no_network=True, recover=True, huge_tree=False)
    root = etree.fromstring(data, parser)
    if root is None:
        raise ValueError("no root element")
    return root.getroottree()


def tag(el: Any) -> str:
    return el.tag.split("}")[-1] if isinstance(el.tag, str) else ""


# A formula in markup holds what is printed and, beside it, the source it was typeset from
# (<annotation encoding="application/x-tex">\pm</annotation>): read with it, "±" is "±\pm".
SOURCE_OF_FORMULA = ("annotation", "annotation-xml")


# Journal XML gives one formula in several forms side by side (<alternatives> holding the text
# form, MathML, TeX and a picture): read with all of them, "-0.016" is "-0.016-0.016".
SEVERAL_FORMS = "alternatives"
READ_FIRST = ("textual-form", "math")
NOT_PRINTED = ("tex-math", "inline-graphic", "graphic")


def one_form(el: Any) -> Any:
    """The one form of a formula to read where the markup gives several: its text form, else its
    MathML, else the first that is neither TeX nor a picture."""
    forms = [c for c in el if isinstance(c.tag, str)]
    for name in READ_FIRST:
        for c in forms:
            if tag(c) == name:
                return c
    return next((c for c in forms if tag(c) not in NOT_PRINTED), None)


def printed(el: Any) -> Iterator[str]:
    """The text of an element as printed: every text in it but a formula's source, the further
    forms of a formula given in several, and comments."""
    if not isinstance(el.tag, str) or tag(el) in SOURCE_OF_FORMULA:
        return
    if tag(el) == SEVERAL_FORMS:
        form = one_form(el)
        if form is not None:
            yield from printed(form)
        return
    if el.text:
        yield el.text
    for child in el:
        yield from printed(child)
        if child.tail:
            yield child.tail


def text_of(el: Any) -> str:
    return clean("".join(printed(el))) if el is not None else ""


def child(el: Any, *names: str) -> Any:
    return next((c for c in el if tag(c) in names), None)


def at_path(tree: Any, path: str) -> Any:
    spaces = {k: v for k, v in (tree.getroot().nsmap or {}).items() if k}
    try:
        found = tree.xpath(path, namespaces=spaces)
    except Exception as error:
        raise Unresolved(f"not a path: {path}") from error
    if not isinstance(found, list) or len(found) != 1 or not hasattr(found[0], "itertext"):
        raise Unresolved(f"{path} selects {len(found) if isinstance(found, list) else 'no'} elements")
    return found[0]


def grid(table: Any) -> Iterator[tuple[int, int, int, int, bool, Any]]:
    """(row, column, row span, column span, header?, element) of each cell, spans laid out."""
    taken: set[tuple[int, int]] = set()
    rows = [el for el in table.iter() if tag(el) == "tr"]
    for r, tr in enumerate(rows, 1):
        c = 1
        in_head = any(tag(a) == "thead" for a in tr.iterancestors())
        for el in tr:
            if tag(el) not in ("td", "th"):
                continue
            while (r, c) in taken:
                c += 1
            high, wide = (
                max(1, int(el.get(k) or 1)) if (el.get(k) or "1").isdigit() else 1 for k in ("rowspan", "colspan")
            )
            taken.update((r + i, c + j) for i in range(high) for j in range(wide))
            yield r, c, high, wide, in_head or tag(el) == "th", el
            c += wide


def read_markup(data: bytes, html: bool, at: dict[str, Any], number: int) -> tuple[list[Table], list[Passage]]:
    tree = tree_of(data, html)
    tables: list[Table] = []
    for wrap in tree.iter():
        name = tag(wrap)
        if name not in ("table-wrap", "table") or (
            name == "table" and any(tag(a) == "table-wrap" for a in wrap.iterancestors())
        ):
            continue
        cells = [
            Cell(row=r, col=c, row_span=high, col_span=wide, header=head, text=text_of(el),
                 address=Address(**at, kind="xpath", value=tree.getpath(el), exact=text_of(el)))
            for r, c, high, wide, head, el in grid(wrap) if text_of(el)
        ]  # fmt: skip
        if not cells:
            continue
        caption = text_of(child(wrap, "caption"))
        tables.append(Table(
            id=f"t{number + len(tables)}", label=text_of(child(wrap, "label")) or wrap.get("id") or "", caption=caption,
            footnotes=text_of(child(wrap, "table-wrap-foot", "tfoot")), rows=max(x.row + x.row_span - 1 for x in cells),
            cols=max(x.col + x.col_span - 1 for x in cells), cells=cells,
            address=Address(**at, kind="xpath", value=tree.getpath(wrap), exact=""),
        ))  # fmt: skip
    passages = []
    for p in tree.iter():
        inside = {tag(a) for a in p.iterancestors()}
        # A caption or a footnote is prose too. The cells of a table are not: they are its cells.
        if tag(p) not in ("p", "figcaption") or not text_of(p) or inside & {"table", "ref-list", "p", "figcaption"}:
            continue
        floats = [a for a in p.iterancestors() if tag(a) in FLOATS]
        titled = (child(a, *TITLES) for a in floats or p.iterancestors() if tag(a) in (*FLOATS, *SECTIONS))
        heading = next((text_of(t) for t in titled if t is not None), "")
        address = Address(**at, kind="xpath", value=tree.getpath(p), exact=text_of(p))
        passages.append(Passage(id=f"p{number + len(passages)}", section=heading, text=text_of(p), address=address))
    return tables, passages


# ----------------------------------------------------------------------------------------------- text


def read_text(data: bytes, at: dict[str, Any], name: str, number: int) -> list[Passage]:
    out, heading = [], name.rsplit("/", 1)[-1]
    for n, line in enumerate(data.decode("utf-8-sig", "replace").split("\n")):
        text = clean(line)
        if not text:
            continue
        if text.startswith("#"):
            heading = text.lstrip("# ")
        address = Address(**at, kind="text-line", value=f"line={n},{n + 1}", exact=text)
        out.append(Passage(id=f"p{number + len(out)}", section=heading, text=text, address=address))
    return out


# ------------------------------------------------------------------------------------------- one file


Read = tuple[list[Table], list[Passage], dict[str, str]]
MAX_TABLE_CELLS = 20_000  # a longer table is per-item data; its first rows show what it holds


def capped(tables: list[Table], name: str) -> tuple[list[Table], dict[str, str]]:
    """Each table cut to the rows that fit in MAX_TABLE_CELLS, and what was cut. A sheet of raw
    per-item rows can hold a million cells, and the store is read whole by every later stage."""
    out, cut = [], {}
    for table in tables:
        if len(table.cells) <= MAX_TABLE_CELLS:
            out.append(table)
            continue
        last = sorted(c.row for c in table.cells)[MAX_TABLE_CELLS]  # the first row that does not fit whole
        kept = [c for c in table.cells if c.row < last]
        cut[f"{name} {table.label}"] = (
            f"rows from {last} of {table.rows} not read: the table has {len(table.cells)} cells, over {MAX_TABLE_CELLS}"
        )
        out.append(table.model_copy(update={"cells": kept, "rows": last - 1}))
    return out, cut


TABLE_WRAP = re.compile(rb"<table-wrap[\s>].*?</table-wrap>", re.S)
WRAP_LABEL = re.compile(rb"<label[^>]*>(.*?)</label>", re.S)


def pictured_tables(data: bytes) -> list[str]:
    """The labels of the tables an article's markup holds as pictures: a table-wrap with no row in
    it. Such a table's numbers are nowhere in the markup, only on the PDF's page. A label that is
    the number alone ("2") is given as "Table 2"; a pictured table with no label is "". The extract
    step has the same rule for the files it reads (kb/extractor/run.py)."""
    found = []
    for wrap in TABLE_WRAP.findall(data):
        if b"<tr" not in wrap:
            label = WRAP_LABEL.search(wrap)
            text = re.sub(rb"<[^>]+>", b"", label.group(1)).decode("utf-8", "replace") if label else ""
            name = re.sub(r"\s+", " ", text).strip()
            found.append(f"Table {name}" if re.fullmatch(r"S?\d+\.?", name) else name)
    return found


def read_file(sha: str, name: str, data: bytes, member: str | None = None, start: tuple[int, int] = (1, 1),
              tables_of: pdf.Transcribe | None = None, by: str = "", only: set[str] | None = None) -> Read:  # fmt: skip
    """The tables and passages of one file, and what could not be read with the reason. With `only`,
    a PDF is read for its tables alone, and for the tables so named alone when `only` names any:
    its text is the text of the markup it stands beside."""
    at = {"file": sha, "member": member}
    shown_name = member or name or sha[:12]
    kind = kind_of(member or name, data)
    try:
        if kind in ("csv", "tsv"):
            tables, cut = capped(read_delimited(data, DELIMITED["." + kind], at, shown_name, start[0]), shown_name)
            return tables, [], cut
        if kind == "xlsx":
            tables, cut = capped(read_sheets(data, at, start[0]), shown_name)
            return tables, [], cut
        if kind in ("xml", "html"):
            return (*read_markup(data, kind == "html", at, start[0]), {})
        if kind == "text":
            return [], read_text(data, at, shown_name, start[1]), {}
        if kind == "pdf":
            pages = pdf.pages_of(data)
            passages, lost = ([], {}) if only is not None else pdf.read_prose(pages, at, shown_name, start[1])
            if tables_of is None:
                return [], passages, {**lost, shown_name: NO_READER}
            tables, unread = pdf.read_pdf(data, at, shown_name, start[0], tables_of, pages, only)
            return [t.model_copy(update={"read_by": by}) for t in tables], passages, {**lost, **unread}
        if kind == "zip" and member is None:
            return read_archive(sha, data, start, tables_of, by)
    except Exception as error:
        return [], [], {shown_name: f"unreadable: {type(error).__name__}"}
    why = {"zip": "an archive inside an archive"}
    return [], [], {shown_name: why.get(kind, "no reader for this kind of file")}


def read_archive(sha: str, data: bytes, start: tuple[int, int], tables_of: pdf.Transcribe | None = None,
                 by: str = "") -> tuple[list[Table], list[Passage], dict[str, str]]:  # fmt: skip
    tables: list[Table] = []
    passages: list[Passage] = []
    unread: dict[str, str] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        for info in sorted(z.infolist(), key=lambda i: i.filename):
            if info.is_dir():
                continue
            if info.file_size > MAX_MEMBER_BYTES:
                unread[info.filename] = "larger than the limit for a member"
                continue
            got = read_file(sha, "", z.read(info), info.filename, (start[0] + len(tables), start[1] + len(passages)),
                            tables_of, by)  # fmt: skip
            tables += got[0]
            passages += got[1]
            unread.update(got[2])
    return tables, passages, unread


# -------------------------------------------------------------------------------------------- resolve


def current(address: Address, moved: dict[str, dict[str, str]]) -> Address:
    """The address as it reads today. `moved` is, for each packed file the archive withdrew, the
    sha256 of each member by its path (`index/withdrawn.jsonl`). An address that names such a file
    and a member leads to the member's own file; any other address is returned as it is."""
    file = moved.get(address.file, {}).get(address.member or "")
    return address.model_copy(update={"file": file, "member": None}) if file else address


def fetched(
    address: Address, read: Callable[[str], bytes | None], moved: dict[str, dict[str, str]] | None = None
) -> tuple[Address, bytes | None]:
    """The address as it reads today and the bytes of its file: the one place a reader fetches the
    file an address names, so that an address into a withdrawn zip is followed (rule A31)."""
    address = current(address, moved or {})
    return address, read(address.file)


def member_of(address: Address, data: bytes) -> bytes:
    """The bytes an address points into: the file, or its member when the file is an archive."""
    if address.member is None:
        return data
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return z.read(address.member)
    except Exception as error:
        raise Unresolved(f"no member {address.member}") from error


def opened(address: Address, data: bytes, name: str, cache: dict | None = None) -> tuple[str, Any]:
    """The file or member an address names, parsed once per `cache`: (name, rows, workbook, tree or lines)."""
    key = (address.file, address.member, address.kind)
    if cache is not None and key in cache:
        return cache[key]
    data, name = member_of(address, data), address.member or name
    if address.kind == "csv-cell":
        parsed: Any = rows_of(data, DELIMITED.get("." + kind_of(name, data), ","))
    elif address.kind == "sheet-cell":
        parsed = workbook(data)
    elif address.kind == "pdf-rect":
        parsed = pdf.pages_of(data)
    elif address.kind == "xpath":
        parsed = tree_of(data, kind_of(name, data) == "html")
    else:
        parsed = data.decode("utf-8-sig", "replace").split("\n")
    if cache is not None:
        cache[key] = (name, parsed)
    return name, parsed


RANGE = re.compile(r"cell=(\d+),(\d+)-(\d+),(\d+)")


def exists(address: Address, data: bytes, name: str = "", cache: dict | None = None) -> None:
    """Raise Unresolved unless a table's address names a region of the file. A table's content is
    checked cell by cell; this checks that the region it claims is there."""
    span = RANGE.fullmatch(address.value) if address.kind == "csv-cell" else None
    if span is None:
        resolve(address, data, name, cache)
        return
    _, rows = opened(address, data, name, cache)
    top, left, bottom, right = (int(x) for x in span.groups())
    if not (1 <= top <= bottom <= len(rows) and 1 <= left <= right <= max(map(len, rows))):
        raise Unresolved(f"{address.value} is outside the file")


FORMS = {
    "csv-cell": re.compile(r"cell=(\d+),(\d+)"),
    "sheet-cell": A1,
    "text-line": re.compile(r"line=(\d+),(\d+)"),
}


def resolve(address: Address, data: bytes, name: str = "", cache: dict | None = None) -> str:
    """The text printed at an address, read from the original bytes. Raises Unresolved."""
    found = FORMS[address.kind].fullmatch(address.value) if address.kind in FORMS else None
    if address.kind in FORMS and not found:
        raise Unresolved(f"not a {address.kind} address: {address.value}")
    _, parsed = opened(address, data, name, cache)
    try:
        if address.kind == "csv-cell":
            return clean(parsed[int(found.group(1)) - 1][int(found.group(2)) - 1])
        if address.kind == "sheet-cell":
            sheet = parsed[found.group(1)]
            cell = sheet.cell(row=int(found.group(3)), column=column_number(found.group(2)))
            return shown(cell.value, cell.number_format)
        if address.kind == "xpath":
            return text_of(at_path(parsed, address.value))
        if address.kind == "pdf-rect":
            words = pdf.printed_at(address.value, parsed)
            if words is None:
                raise Unresolved(f"not a page region: {address.value}")
            return words
        lines = parsed[int(found.group(1)) : int(found.group(2))]
        if not lines:
            raise Unresolved(f"no such line: {address.value}")
        return clean(" ".join(lines))
    except (IndexError, KeyError) as error:
        raise Unresolved(f"{address.value} is outside the file") from error

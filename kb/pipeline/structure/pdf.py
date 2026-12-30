"""PDF tables: a reader proposes the grid, the text layer supplies and places every cell.

A PDF prints a table as loose words, so something has to say which words form which cell. That
something (`Transcribe`: an image model shown the page, or pdfplumber's ruling lines) only proposes
rows of cell text. Each proposed cell is then found among the page's own words: the stored text is
the words' text, the address is their rectangle (RFC 8118: `page=<n>&viewrect=<left>,<top>,<width>,
<height>` in points from the top left), and a cell that is not found is counted and left out. So no
character in the store comes from the reader, and rule 1 holds for PDFs as for every other file.
"""

from __future__ import annotations

import io
import re
import unicodedata
from collections.abc import Callable
from statistics import median
from typing import Any

from kb.pipeline.structure.model import Address, Cell, Passage, Table

Word = dict[str, Any]  # text, x0, x1, top, bottom
Box = tuple[float, float, float, float]  # left, top, right, bottom
# (the PDF, page number, the page's lines of words) to [{"label", "header_rows", "rows": [[text]]}], None when it fails
Transcribe = Callable[[bytes, int, list[list[Word]]], "list[dict] | None"]

LINE_SLACK = 3.0
NUMERIC = re.compile(r"^[-+\u2212\u00b1(]*\d[\d.,]*[)%]*$")
CAPTION = re.compile(r"^(Supplementary |Extended Data |Supp\. )?Table\s*S?\d+", re.I)
MIN_ROWS = 3
MAX_RUN = 30
MAX_FOUND = 40
OPENING = "([\u00b1"  # what the second line of a value starts with: its interval or spread
NEAR = 15.0  # points a cell may sit from its row's or column's middle
RECT = re.compile(r"page=(\d+)&viewrect=([\d.]+),([\d.]+),([\d.]+),([\d.]+)")


def squash(text: str) -> str:
    """Text as compared between a reader's cell and the page's words: no spaces, letters and digits in
    their plain form, and no arrows or other drawn symbols, which a text layer often leaves out."""
    plain = unicodedata.normalize("NFKC", text).replace("\u2212", "-")
    return "".join(
        ch for ch in plain if not ch.isspace() and (ch.isascii() or unicodedata.category(ch) not in ("Sm", "So"))
    )


def pages_of(data: bytes) -> list[list[list[Word]]]:
    """Each page as lines of words, top to bottom and left to right."""
    import pdfplumber

    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return [lines_of(page.extract_words(x_tolerance=1.5)) for page in pdf.pages]


def heights(data: bytes) -> list[float]:
    """Each page's height in points (a box measured from the bottom of the page is turned over with it)."""
    import pdfplumber

    with pdfplumber.open(io.BytesIO(data)) as pdf:
        return [float(page.height) for page in pdf.pages]


def lines_of(words: list[Word]) -> list[list[Word]]:
    lines: list[list[Word]] = []
    for word in sorted(words, key=lambda w: (w["top"], w["x0"])):
        if lines and abs(word["top"] - lines[-1][0]["top"]) <= LINE_SLACK:
            lines[-1].append(word)
        else:
            lines.append([word])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def line_text(line: list[Word]) -> str:
    return " ".join(w["text"] for w in line)


def numeric_row(line: list[Word]) -> bool:
    return sum(1 for w in line if NUMERIC.match(w["text"])) >= 2


def has_table(lines: list[list[Word]]) -> bool:
    """A table caption, or at least three lines holding two or more numbers."""
    return any(CAPTION.match(line_text(line)) for line in lines) or sum(map(numeric_row, lines)) >= MIN_ROWS


def crops(lines: list[list[Word]], lead: int = 5, tail: int = 2, gap: int = 6) -> list[tuple[float, float]]:
    """The (top, bottom) of each band of the page that holds a table: its numeric rows, the `lead`
    lines above them (headings, caption) and the `tail` lines below."""
    bands: list[list[int]] = []
    for i, line in enumerate(lines):
        if not numeric_row(line):
            continue
        if bands and i - bands[-1][-1] <= gap:
            bands[-1].append(i)
        else:
            bands.append([i])
    out = []
    for band in bands:
        if len(band) >= MIN_ROWS:
            first, last = lines[max(0, band[0] - lead)], lines[min(len(lines) - 1, band[-1] + tail)]
            out.append((min(w["top"] for w in first) - 2, max(w["bottom"] for w in last) + 2))
    return out


def png(data: bytes, number: int, dpi: int = 150, band: tuple[float, float] | None = None) -> bytes:
    """The page, or one band of it, as a picture."""
    import pdfplumber

    with pdfplumber.open(io.BytesIO(data)) as pdf:
        page = pdf.pages[number - 1]
        if band:
            page = page.crop((0, max(0, band[0]), page.width, min(page.height, band[1])))
        out = io.BytesIO()
        page.to_image(resolution=dpi).original.convert("RGB").save(out, format="PNG")
    return out.getvalue()


def page_pdf(data: bytes, number: int) -> bytes:
    """One page of the PDF as a PDF of its own."""
    import pypdfium2

    source, out = pypdfium2.PdfDocument(data), pypdfium2.PdfDocument.new()
    out.import_pages(source, [number - 1])
    held = io.BytesIO()
    out.save(held)
    return held.getvalue()


def ruled(data: bytes, number: int, lines: list[list[Word]]) -> list[dict] | None:
    """The free reader: the grids pdfplumber finds from ruling lines and word positions."""
    import pdfplumber

    with pdfplumber.open(io.BytesIO(data)) as pdf:
        grids = pdf.pages[number - 1].extract_tables()
    return [{"label": "", "header_rows": 1, "rows": [[c or "" for c in row] for row in grid]} for grid in grids]


# ------------------------------------------------------------------------------------- placing cells


def box_of(words: list[Word]) -> Box:
    return (min(w["x0"] for w in words), min(w["top"] for w in words),
            max(w["x1"] for w in words), max(w["bottom"] for w in words))  # fmt: skip


def inside(lines: list[list[Word]], box: Box) -> list[Word]:
    """The words whose middle lies in a box, in reading order."""

    def within(w: Word) -> bool:
        x, y = (w["x0"] + w["x1"]) / 2, (w["top"] + w["bottom"]) / 2
        return box[0] - 0.5 <= x <= box[2] + 0.5 and box[1] - 0.5 <= y <= box[3] + 0.5

    return [w for line in lines for w in line if within(w)]


def runs(text: str, lines: list[list[Word]]) -> list[Box]:
    """Every place the page prints `text`: words that follow each other along a line, or carry on
    below what was read so far (a wrapped label, a value with its interval under it)."""
    target, found = squash(text), []

    def extend(li: int, wi: int, got: list[Word], sofar: str, apart: bool = False) -> None:
        if sofar == target:
            # a value joined to a bracket under it is one cell only when nothing else is printed
            # between them: the row above's value over this row's bracket spells a text too
            if not apart or len(inside(lines, box_of(got))) == len(got):
                found.append(box_of(got))
            return
        if len(got) >= MAX_RUN or len(found) >= MAX_FOUND:
            return
        steps = [(li, wi + 1)] if wi + 1 < len(lines[li]) else []
        left, right = got[0]["x0"] - 3, max(w["x1"] for w in got) + 3
        if li + 1 < len(lines):
            below = next((k for k, w in enumerate(lines[li + 1]) if left <= w["x0"] <= right), None)
            steps += [(li + 1, below)] if below is not None else []
        before = len(found)
        follow(steps, got, sofar, apart)
        if len(found) > before:
            return
        # A value's interval is printed in brackets centred under it, so it may start left of the
        # value, and the row's own label may sit on a line between the two. Only a bracketed part is
        # looked for this way, and only where the text is not printed the plain way from here: any
        # word under any word would give one cell many places.
        high, under = got[-1]["bottom"] - got[-1]["top"], []
        for down in (1, 2):
            if li + down >= len(lines) or (
                down == 2 and lines[li + 2][0]["top"] - got[-1]["bottom"] > high + LINE_SLACK
            ):
                break
            under += [
                (li + down, k)
                for k, w in enumerate(lines[li + down])
                if w["text"][:1] in OPENING and w["x0"] <= right and w["x1"] >= left and (li + down, k) not in steps
            ]
        follow(under, got, sofar, True)

    def follow(steps: list[tuple[int, int]], got: list[Word], sofar: str, apart: bool) -> None:
        for a, b in steps:
            more = sofar + squash(lines[a][b]["text"])
            if target.startswith(more):
                extend(a, b, [*got, lines[a][b]], more, apart)

    if target:
        for li, line in enumerate(lines):
            for wi, word in enumerate(line):
                first = squash(word["text"])
                if first and target.startswith(first):
                    extend(li, wi, [word], first)
    return list(dict.fromkeys(found))


def merged(rows: list[list[str]], header_rows: int, lines: list[list[Word]]) -> dict[tuple[int, int], tuple[int, int]]:
    """(row, column) of each cell to its (row span, column span). A reader repeats a spanning cell
    in every place it covers: equal neighbours in a header row are one cell, and so are equal labels
    along a row or down a column when the page prints the label fewer times than the reader gave it."""
    spans: dict[tuple[int, int], tuple[int, int]] = {}
    covered: set[tuple[int, int]] = set()
    for r, row in enumerate(rows):
        for c, text in enumerate(row):
            if (r, c) in covered or not squash(text):
                continue
            wide = 1
            while c + wide < len(row) and squash(row[c + wide]) == squash(text):
                wide += 1
            if wide > 1 and r >= header_rows and (NUMERIC.match(squash(text)) or len(runs(text, lines)) >= wide):
                wide = 1
            high = 1
            while r + high < len(rows) and c < len(rows[r + high]) and squash(rows[r + high][c]) == squash(text):
                high += 1
            if high > 1 and (NUMERIC.match(squash(text)) or len(runs(text, lines)) >= high):
                high = 1
            spans[r, c] = (high, wide)
            covered.update((r + i, c + j) for i in range(high) for j in range(wide))
    return spans


def middle(box: Box) -> tuple[float, float]:
    return (box[0] + box[2]) / 2, (box[1] + box[3]) / 2


def place(
    spans: dict[tuple[int, int], tuple[int, int]], rows: list[list[str]], lines: list[list[Word]]
) -> dict[tuple[int, int], Box]:
    """Where each cell is printed. A text printed once is placed there; a text printed several
    times goes to the place nearest its row's and column's middle, as the cells placed so far give them."""
    options = {at: runs(rows[at[0]][at[1]], lines) for at in spans}
    placed: dict[tuple[int, int], Box] = {}
    for at, found in sorted(options.items()):
        if len(found) == 1 and found[0] not in placed.values():  # words belong to one cell only
            placed[at] = found[0]
    row_y = {r: median(middle(b)[1] for (a, _), b in placed.items() if a == r) for r in {a for a, _ in placed}}
    col_x = {c: median(middle(b)[0] for (_, a), b in placed.items() if a == c) for c in {a for _, a in placed}}
    used = set(placed.values())
    for at, found in sorted(options.items()):
        free = [b for b in found if b not in used]
        if at in placed or not free or (at[0] not in row_y and at[1] not in col_x):
            continue

        def off(box: Box, at: tuple[int, int] = at) -> float:
            x, y = middle(box)
            return 3 * abs(y - row_y.get(at[0], y)) + abs(x - col_x.get(at[1], x))

        best = min(free, key=off)
        if abs(middle(best)[1] - row_y.get(at[0], middle(best)[1])) <= NEAR * spans[at][0]:
            placed[at] = best
            used.add(best)
    return placed


def rect(number: int, box: Box) -> str:
    return f"page={number}&viewrect={box[0]:.1f},{box[1]:.1f},{box[2] - box[0]:.1f},{box[3] - box[1]:.1f}"


def printed_at(value: str, pages: list[list[list[Word]]]) -> str | None:
    """The words a `pdf-rect` address holds, or None when it is not such an address on a page."""
    found = RECT.fullmatch(value)
    if not found or not 1 <= int(found.group(1)) <= len(pages):
        return None
    left, top, wide, high = (float(found.group(i)) for i in range(2, 6))
    return line_text(inside(pages[int(found.group(1)) - 1], (left, top, left + wide, top + high)))


GUTTER = 10.0  # points between two words that are not in the same column
LEADING = 0.9  # a line belongs to the block above when it starts within this share of a line's height
MIN_WORDS = 5
INDENT = 6.0  # points a paragraph's first line starts further in


def blocks_of(lines: list[list[Word]]) -> list[list[list[Word]]]:
    """A page's words as blocks of lines: a line is cut where a gutter separates two columns, and a
    piece joins the block right above it that it shares its width with."""
    blocks: list[list[list[Word]]] = []
    for line in lines:
        pieces = [[line[0]]]
        for word in line[1:]:
            if word["x0"] - pieces[-1][-1]["x1"] > GUTTER:
                pieces.append([word])
            else:
                pieces[-1].append(word)
        for piece in pieces:
            left, right, top = piece[0]["x0"], piece[-1]["x1"], min(w["top"] for w in piece)
            high = max(w["bottom"] for w in piece) - top
            for block in reversed(blocks):
                last = block[-1]
                shared = min(right, last[-1]["x1"]) - max(left, last[0]["x0"])
                below = top - max(w["bottom"] for w in last)
                near = -high * 0.5 <= below <= high * LEADING
                if near and shared > 0.5 * min(right - left, last[-1]["x1"] - last[0]["x0"]):
                    # a paragraph ends on a short line, and the next one starts further in
                    widest = max(x[-1]["x1"] for x in block)
                    ended = last[-1]["x1"] < widest - INDENT * 3 or left > last[0]["x0"] + INDENT
                    if ended:
                        blocks.append([piece])
                    else:
                        block.append(piece)
                    break
            else:
                blocks.append([piece])
    return blocks


def read_prose(
    pages: list[list[list[Word]]], at: dict[str, Any], name: str, number: int
) -> tuple[list[Passage], dict[str, str]]:
    """Each block of running text as a passage with its rectangle. A block is kept only when the
    rectangle holds exactly its words, so a passage's address always leads back to its text."""
    passages: list[Passage] = []
    lost = 0
    for n, lines in enumerate(pages, 1):
        for block in blocks_of(lines):
            words = [w for piece in block for w in piece]
            if len(words) < MIN_WORDS or all(numeric_row(piece) for piece in block):
                continue
            text = " ".join(line_text(piece) for piece in block)
            box = (min(w["x0"] for w in words), min(w["top"] for w in words),
                   max(w["x1"] for w in words), max(w["bottom"] for w in words))  # fmt: skip
            address = Address(**at, kind="pdf-rect", value=rect(n, box), exact=text)
            if printed_at(address.value, pages) != text:
                lost += 1
                continue
            passages.append(Passage(id=f"p{number + len(passages)}", section=f"page {n}", text=text, address=address))
    return passages, (
        {f"{name} prose": f"{lost} blocks of text not read: their words are not alone in a rectangle"} if lost else {}
    )


STARTS_NUMBER = re.compile(r"^[-+\u2212\u00b1(<>~\u2264\u2265]*\d")


MOSTLY = 0.8  # of a column's filled cells are numbers: it is a column of values


def stacked(grid: dict[str, Any]) -> list[dict[str, Any]]:
    """A frame can hold two tables, one above the other under one caption, each with its own line
    of headings. Read as one table, the second line of headings is a row of the first, and the
    values under it take the first table's headings. So a body row is the start of a new table when
    it is a line of headings: every cell filled, none a number, the cells after the first unlike
    each other and unlike anything else in their columns, and each of those columns a column of
    numbers, of two rows or more, both above the row and below it. A row of one group name, a row of "n.a." or other
    repeated words, and a row of names in a table of settings or descriptions, where the columns
    hold words with a number here and there, is not one."""
    rows = [[str(c) for c in row] for row in grid.get("rows") or []]
    head = int(grid.get("header_rows") or 0)

    def names(r: int) -> bool:
        cells = [c.strip() for c in rows[r]]
        if len(cells) <= 2:
            return False
        stub_ok = not cells[0] or (bool(re.search(r"[^\W\d_]", cells[0])) and not STARTS_NUMBER.match(cells[0]))
        return stub_ok and all(c and re.search(r"[^\W\d_]", c) and not STARTS_NUMBER.match(c) for c in cells[1:])

    def numeric(column: list[str]) -> bool:
        filled = [c for c in column if c.strip()]
        return bool(filled) and len([c for c in filled if STARTS_NUMBER.match(c.strip())]) >= MOSTLY * len(filled)

    for r in range(len(rows) - 3, head + 1, -1):  # the lowest line of headings first
        rest = [c.strip() for c in rows[r]][1:]
        if not names(r) or len({c.lower() for c in rest}) < len(rest):
            continue
        said = {(i, row[i].strip().lower()) for k, row in enumerate(rows) if k != r for i in range(1, len(row))}
        if any((i, c.lower()) in said for i, c in enumerate(rest, 1)):
            continue
        start = next((k + 1 for k in range(r - 1, head - 1, -1) if names(k)), head)
        parts = (rows[start:r], rows[r + 1 :])
        columns = [[row[i] for row in part if i < len(row)] for part in parts for i in range(1, len(rest) + 1)]
        if all(len(part) >= 2 for part in parts) and all(numeric(column) for column in columns):
            return [*stacked({**grid, "rows": rows[:r]}), {**grid, "header_rows": 1, "rows": rows[r:]}]
    return [grid]


def table_name(text: str) -> str:
    """A table's name as its caption or label starts with it, to tell the same table in two files:
    "Table 1 | Statistics" and "TABLE 1." are both "table1". "" where the text names no table."""
    found = CAPTION.match(text.strip())
    return re.sub(r"[^a-z0-9]", "", found.group(0).lower()) if found else ""


def read_pdf(
    data: bytes,
    at: dict[str, Any],
    name: str,
    number: int,
    transcribe: Transcribe,
    pages: list[list[list[Word]]] | None = None,
    wanted: set[str] | None = None,
) -> tuple[list[Table], dict[str, str]]:
    """The tables of each page that seems to hold one, and what was left out. With `wanted` (table
    names as `table_name` gives them), only those tables: a page is read when a caption on it
    names one, and of its tables the ones so labelled are kept."""
    tables: list[Table] = []
    unread: dict[str, str] = {}
    pages = pages_of(data) if pages is None else pages
    for n, lines in enumerate(pages, 1):
        if not has_table(lines):
            continue
        if wanted and not wanted & {table_name(line_text(line)) for line in lines}:
            continue
        grids = transcribe(data, n, lines)
        if grids is None:
            unread[f"{name} page {n}"] = "the table reader gave no answer"
            continue
        for k, grid in enumerate([part for read in grids for part in stacked(read)], 1):
            if wanted and table_name(str(grid.get("label") or "")) not in wanted:
                continue
            rows = [[str(c) for c in row] for row in grid.get("rows") or []]
            head = int(grid.get("header_rows") or 0)
            spans = merged(rows, head, lines)
            cells = []
            for (r, c), box in sorted(place(spans, rows, lines).items()):
                text = line_text(inside(lines, box))
                address = Address(**at, kind="pdf-rect", value=rect(n, box), exact=text)
                if squash(text) == squash(rows[r][c]) and printed_at(address.value, pages) == text:
                    cells.append(Cell(row=r + 1, col=c + 1, row_span=spans[r, c][0], col_span=spans[r, c][1],
                                      header=r < head, text=text, address=address))  # fmt: skip
            if len(cells) < len(spans):
                unread[f"{name} page {n} table {k}"] = (
                    f"{len(spans) - len(cells)} of {len(spans)} cells not placed in the text layer"
                )
            if not cells:
                continue
            label = squash(str(grid.get("label") or "")).lower()
            said = [(line, line_text(line)) for line in lines]
            titles = [
                line for line, text in said if label and squash(text).lower().startswith(label) and CAPTION.match(text)
            ]
            boxes = [tuple(float(x) for x in RECT.fullmatch(c.address.value).groups()[1:]) for c in cells]
            whole = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                     max(b[0] + b[2] for b in boxes), max(b[1] + b[3] for b in boxes))  # fmt: skip
            tables.append(Table(
                id=f"t{number + len(tables)}", label=CAPTION.match(line_text(titles[0])).group(0) if titles else "",
                caption=line_text(titles[0]) if titles else "", rows=len(rows), cols=max(len(r) for r in rows),
                cells=cells, address=Address(**at, kind="pdf-rect", value=rect(n, whole), exact=""),
            ))  # fmt: skip
    return tables, unread

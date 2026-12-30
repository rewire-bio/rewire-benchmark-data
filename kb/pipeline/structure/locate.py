"""Find where a value is printed: from a file, a place or a sentence to the address in the store.

A step that read a value from a paper says which file it was in and, when it knows, the cell or the
sentence. `Locator` turns that into the store's address, and refuses when the store does not print
the same thing there. It names no system or metric and makes no judgement: labels are used only to
choose between cells that print the same text.

    found, why = Locator(document).cell(sha, "0.91", at="C7", sheet="Table S2")
    found, why = Locator(document).sentence(sha, "88%", "Precision reached 88% on the held-out set.")

`found` is the address, or None with the reason in `why`.
"""

from __future__ import annotations

import re
from collections import defaultdict

from kb.pipeline.structure import pdf, read
from kb.pipeline.structure.model import Address, Cell, Document, Passage, Table

squash = pdf.squash

A1 = re.compile(r"([A-Z]+)(\d+)")
GRID = re.compile(r"r(\d+)c(\d+)")  # a grid position counted from 0, as the extractor's markup grids give it
NUMBER = re.compile(r"[-+]?\d[\d,]*\.?\d*%?")

NO_FILE = "the file is not in the store"
NO_CELL = "no cell at that place"
OTHER = "the cell there prints something else"
NOWHERE = "no cell prints it"
SEVERAL = "printed in several cells and the labels do not choose one"
NO_SENTENCE = "no passage prints the sentence"
SEVERAL_PASSAGES = "several passages print the sentence"

Found = tuple[Address | None, str]


def number(text: str) -> float | None:
    plain = squash(text).replace("\u2212", "-")
    return float(plain.replace(",", "").rstrip("%")) if NUMBER.fullmatch(plain) and plain.strip("-+%,.") else None


def same(value: str, printed: str) -> bool:
    """The value is what the cell at a known place prints. The cell may print more around it (a
    marker, a range), or the same number with more digits than the reader copied."""
    a, b = squash(value), squash(printed)
    if a == b or not a:
        return a == b
    x, y = number(value), number(printed)
    if x is None or y is None:
        return a in b
    # Within half a unit of the value's last digit: the value is a rounding of what is printed.
    decimals = len(a.rstrip("%").partition(".")[2])
    return abs(y - x) <= 0.5 * 10**-decimals * (1 + 1e-9)


class Locator:
    def __init__(self, document: Document):
        self.by_text: dict[tuple[str, str | None, str], list[tuple[Table, Cell]]] = defaultdict(list)
        self.by_place: dict[tuple[str, str | None, int, int], list[tuple[Table, Cell]]] = defaultdict(list)
        self.passages = defaultdict(list)
        self.passages_all: list[tuple[str, Passage]] = []
        self.lines: dict[tuple[str, int, int], list[Cell]] = defaultdict(list)
        self.printed: dict[tuple[str, int, int], str] = {}
        self.files = set()
        for table in document.tables:
            for cell in table.cells:
                file, member = cell.address.file, cell.address.member
                self.files.add(file)
                self.by_text[file, member, squash(cell.text)].append((table, cell))
                self.by_place[file, member, cell.row, cell.col].append((table, cell))
                for i in range(cell.row, cell.row + cell.row_span):
                    self.lines[table.id, 0, i].append(cell)
                for i in range(cell.col, cell.col + cell.col_span):
                    self.lines[table.id, 1, i].append(cell)
        for passage in document.passages:
            self.files.add(passage.address.file)
            squashed = squash(passage.text)
            self.passages[passage.address.file, passage.address.member].append((squashed, passage))
            self.passages_all.append((squashed, passage))

    def line(self, table: Table, axis: int, i: int) -> str:
        key = (table.id, axis, i)
        if key not in self.printed:
            self.printed[key] = squash(" ".join(c.text for c in self.lines[key]))
        return self.printed[key]

    def around(self, table: Table, cell: Cell) -> str:
        """Everything printed in the cell's row and column, with the table's label and caption."""
        return squash(table.label + table.caption) + self.line(table, 0, cell.row) + self.line(table, 1, cell.col)

    def cell(
        self,
        sha: str,
        value: str,
        *,
        member: str | None = None,
        sheet: str | None = None,
        at: str | None = None,
        labels: list[str] | tuple[str, ...] = (),
    ) -> Found:
        if sha not in self.files:
            return None, NO_FILE
        if not at:
            prints = self.by_text.get((sha, member, squash(value)), [])
            if not prints:
                return None, NOWHERE
        else:
            if a1 := A1.fullmatch(at):
                quoted = f"'{sheet}'!" if sheet else ""
                there = [
                    (t, c)
                    for t, c in self.by_place.get((sha, member, int(a1.group(2)), read.column_number(a1.group(1))), [])
                    if c.address.kind == "csv-cell"
                    or (c.address.kind == "sheet-cell" and c.address.value.startswith(quoted))
                ]
            elif grid := GRID.fullmatch(at):
                place = (sha, member, int(grid.group(1)) + 1, int(grid.group(2)) + 1)
                there = [(t, c) for t, c in self.by_place.get(place, []) if c.address.kind == "xpath"]
            else:
                return None, f"not a place this store knows: {at}"
            if not there:
                return None, NO_CELL
            prints = [(t, c) for t, c in there if same(value, c.text)]
            if not prints:
                return None, OTHER
        if len(prints) > 1:
            wanted = [squash(x) for x in labels if squash(x)]
            scores = [sum(w in self.around(t, c) for w in wanted) for t, c in prints]
            prints = [pc for pc, score in zip(prints, scores, strict=True) if score == max(scores)]
        return (prints[0][1].address, "") if len(prints) == 1 else (None, SEVERAL)

    def sentence(self, sha: str, value: str, sentence: str, *, member: str | None = None) -> Found:
        if sha not in self.files:
            return None, NO_FILE
        wanted, printed = squash(sentence), squash(value)
        if not wanted or printed not in wanted:
            return None, "the value is not in the sentence"
        held = self.passages.get((sha, member), [])
        has = [p for text, p in held if wanted in text]
        if not has:  # a text layer cuts a word at a line end, and a reader joins it again
            has = [p for text, p in held if wanted.replace("-", "") in text.replace("-", "")]
        if not has:  # a quote that crosses a block boundary matches consecutive passages
            has = [
                held[i][1]
                for i in range(len(held) - 1)
                if wanted in held[i][0] + held[i + 1][0] and printed in held[i][0] + held[i + 1][0]
            ]
        if len(has) == 1:
            return has[0].address, ""
        return None, SEVERAL_PASSAGES if has else NO_SENTENCE

    def figure(self, figure_id: str | None, caption: str | None) -> Found:
        """Locate a figure by matching its printed id/label or caption in document passages."""
        for raw in (figure_id or "", caption or ""):
            target = squash(raw)
            if len(target) < 4:
                continue
            hits = [p for text, p in self.passages_all if target in text]
            if len(hits) == 1:
                return hits[0].address, ""
        return None, "read from a figure, which the store does not read"

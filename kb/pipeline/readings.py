"""A table reading applied to the values extracted from that table (kb/pipeline/agent/blocks.py).

A value printed in a cell that a block holds takes what the block says of the cell: its subject as
the system, its quantity as the metric, its conditions, and the block's category. The values of a
figure, or of a table the store holds no cells of (a data file of a repository, a PDF table with no
cell addresses), are laid out as a grid by their labels and read the same way, unless a stored
table prints them (`seated`). Values in cells no
block holds, and text values, are left as extracted.
"""

from __future__ import annotations

import re
from typing import Any

from kb.pipeline import legacy
from kb.pipeline.agent import blocks
from kb.pipeline.contracts import ExtractedValue, Extraction, Reading
from kb.pipeline.structure.model import Address, Document

Place = tuple[str, str | None, str]
MARK_CHARS = 2  # a footnote mark is a letter or two


def place(address: Address) -> Place:
    return (address.file, address.member, address.value)


def cells(document: Document) -> dict[Place, tuple[str, int, int]]:
    """Where each stored cell stands: {address: (table id, row, column)}, rows and columns from 0."""
    return {place(c.address): (t.id, c.row - 1, c.col - 1) for t in document.tables for c in t.cells}


def group_of(record: ExtractedValue) -> tuple[str, str] | None:
    """The table or figure a value was read from, as the results gate names it (kb/intake/results.py)."""
    return legacy.file("intake/results.py", "kb_intake_results").group_of(record.model_dump())


def paths(record: ExtractedValue) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """A value's row labels and column labels. An extractor that gives one list of labels puts the
    label nearest the value last: that one is taken as the column's."""
    more = record.model_extra or {}
    rows, columns = more.get("row_labels"), more.get("column_labels")
    if rows is None and columns is None:
        rows, columns = record.labels[:-1], record.labels[-1:]
    return tuple(str(x) for x in rows or []), tuple(str(x) for x in columns or [])


def own_name(record: Any) -> str:
    """The metric name the extractor read for a value, unless it is one of the value's labels."""
    name = (record.metric or "").strip()
    was = record.model_dump()
    labels = [*(was.get("labels") or []), *(was.get("row_labels") or []), *(was.get("column_labels") or [])]
    return "" if blocks.squash(name) in {blocks.squash(str(x)) for x in labels} else name


def named_apart(values: list[ExtractedValue]) -> dict[str, tuple[tuple[str, ...], tuple[str, ...]]]:
    """Each value's row and column labels, with what tells apart values printed under the same
    labels: the metric name the extractor read for each (a bar that prints "r" and "P") becomes one
    more column label, and where values still share a place, their panel one more row label. A grid
    no two values share a place in is left as its labels give it."""
    out = {v.pred_id: paths(v) for v in values}

    def shared() -> bool:
        return len(set(out.values())) < len(values)

    names = {v.pred_id: own_name(v) for v in values}
    if shared() and len({blocks.squash(n) for n in names.values()}) > 1:
        out = {k: (row, (*column, names[k])) for k, (row, column) in out.items()}
    panels = {v.pred_id: str((v.model_extra or {}).get("panel") or "") for v in values}
    if shared() and len(set(panels.values())) > 1:
        out = {k: ((panels[k], *row), column) for k, (row, column) in out.items()}
    return out


def rebuilt(values: list[ExtractedValue]) -> tuple[list[list[str]], dict[str, tuple[int, int]]]:
    """A grid from the values of one figure or table whose cells the store does not hold, and where
    each value stands in it. Rows are the distinct row-label paths and columns the distinct
    column-label paths, in the order the values give them; the labels fill header rows and label
    columns, as a printed table has them."""
    labels = named_apart(values)
    row_paths = list(dict.fromkeys(labels[v.pred_id][0] for v in values))
    column_paths = list(dict.fromkeys(labels[v.pred_id][1] for v in values))
    wide, deep = max(len(p) for p in row_paths), max(len(p) for p in column_paths)
    grid = [[""] * wide + [(p[level] if level < len(p) else "") for p in column_paths] for level in range(deep)]
    grid += [[*p, *[""] * (wide - len(p)), *[""] * len(column_paths)] for p in row_paths]
    at: dict[str, tuple[int, int]] = {}
    for value in values:
        row, column = labels[value.pred_id]
        r, c = deep + row_paths.index(row), wide + column_paths.index(column)
        grid[r][c] = grid[r][c] or value.value  # two values under the same labels share the place
        at[value.pred_id] = (r, c)
    return grid, at


def tokens(text: str) -> list[str]:
    """The numbers and words of a cell, without the marks around them ("0.71 (0.02)", "0.71*")."""
    return [t for t in re.split(r"[\s()\[\]±,;*†‡]+", text.strip()) if t]


def seated(values: list[ExtractedValue], sheets: dict[str, blocks.Sheet]) -> dict[str, tuple[str, int, int]]:
    """Where the values of one table stand in a stored table, when the store holds that table and
    the values only lack its cell addresses (a second file of the same article). The table is the
    stored one that prints most of the values, at least half of them; a value's cell is the one that
    prints it and whose row and column carry most of its labels, when one cell does so alone."""
    if not values:
        return {}
    wanted = {v.value.strip() for v in values}
    best: dict[str, tuple[str, int, int]] = {}
    for sheet in sheets.values():
        printed: dict[str, list[tuple[int, int]]] = {}
        for r, row in enumerate(sheet.rows):
            for c, cell in enumerate(row):
                for token in tokens(cell)[:1]:  # the cell's value comes first, its spread after
                    if token in wanted:
                        printed.setdefault(token, []).append((r, c))
        if not printed:
            continue
        row_words: dict[int, set[str]] = {}
        col_words: dict[int, set[str]] = {}

        def _row(r: int, rows: list[list[str]] = sheet.rows, cache: dict[int, set[str]] = row_words) -> set[str]:
            if r not in cache:
                cache[r] = {blocks.squash(x) for x in rows[r]}
            return cache[r]

        def _col(c: int, rows: list[list[str]] = sheet.rows, cache: dict[int, set[str]] = col_words) -> set[str]:
            if c not in cache:
                cache[c] = {blocks.squash(row[c]) for row in rows if c < len(row)}
            return cache[c]

        found: dict[str, tuple[str, int, int]] = {}
        scored: dict[str, list[tuple[int, int, int]]] = {}
        for value in values:
            hits = printed.get(value.value.strip(), [])
            if not hits:
                scored[value.pred_id] = []
                continue
            labels = {blocks.squash(x) for x in value.labels if x}
            scored[value.pred_id] = sorted((-len(labels & (_row(r) | _col(c))), r, c) for r, c in hits)
        # A cell holds one value. The values surest of their cell choose first, so a number printed
        # in two rows goes to each row's own value and not twice to one row.
        taken: set[tuple[int, int]] = set()
        for pred_id in sorted((k for k, v in scored.items() if v), key=lambda k: scored[k][0][0]):
            free = [x for x in scored[pred_id] if (x[1], x[2]) not in taken]
            if free and (len(free) == 1 or free[0][0] < free[1][0]):
                found[pred_id] = (sheet.id, free[0][1], free[0][2])
                taken.add((free[0][1], free[0][2]))
        if len(found) > len(best):
            best = found
    return best if best and 2 * len(best) >= len(values) else {}


class Placed:
    """Where each extracted value of a paper stands: in a stored table, by its address, or in the
    grid rebuilt from the values of its figure or table. Text values stand nowhere."""

    def __init__(self, extraction: Extraction, document: Document) -> None:
        stored = cells(document)
        tables = {t.id: t for t in document.tables}
        self.at: dict[str, tuple[str, int, int]] = {}
        loose: dict[tuple[str, str], list[ExtractedValue]] = {}
        for record in extraction.records:
            where = stored.get(place(record.printed_at)) if record.printed_at else None
            if where:
                self.at[record.pred_id] = where
            elif (group := group_of(record)) is not None:
                loose.setdefault(group, []).append(record)
        counts: dict[str, int] = {}
        for table, _, _ in self.at.values():
            counts[table] = counts.get(table, 0) + 1
        self.sheets = {table: blocks.Sheet.of(tables[table]) for table in counts}
        every = {t.id: self.sheets.get(t.id) or blocks.Sheet.of(t) for t in document.tables}
        for (file, name), values in loose.items():
            if seats := seated([v for v in values if v.kind == "table"], every):
                # the store holds this table: its values are read with it, not as a second grid
                self.at.update(seats)
                for table, _, _ in seats.values():
                    self.sheets.setdefault(table, every[table])
                    counts[table] = counts.get(table, 0) + 1
                continue
            sheet = f"values:{file}:{name}"
            grid, at = rebuilt(values)
            more = values[0].model_extra or {}
            caption = next((str(c) for k in ("caption", "figure_caption", "context") if (c := more.get(k))), "")
            self.sheets[sheet] = blocks.Sheet(sheet, name or file, caption, "", grid)
            self.at.update({pred_id: (sheet, r, c) for pred_id, (r, c) in at.items()})
            counts[sheet] = len(values)
        self.counts = counts

    def most(self, limit: int) -> list[blocks.Sheet]:
        """The sheets that hold most values, in a fixed order."""
        return [self.sheets[k] for k in sorted(self.counts, key=lambda k: (-self.counts[k], k))[:limit]]


def as_extracted(name: str, labels: list[str]) -> str:
    """A name read from the grid, in the extractor's spelling where one of the value's own labels is
    the same text without a trailing mark: the grid keeps a footnote letter the extractor split off
    ("miRAW" printed with a raised "a")."""
    key = blocks.squash(name)
    for label in labels:
        own = blocks.squash(label)
        if own and (
            key == own or (key.startswith(own) and len(key) - len(own) <= MARK_CHARS and len(own) > MARK_CHARS)
        ):
            return label.strip()
    return name


def told(record: ExtractedValue) -> dict[str, Any] | None:
    """What a table reading said of a value, when one did (`applied`)."""
    return (record.model_extra or {}).get("reading")


def several_names(extraction: Extraction, placed: Placed, told_of: dict[str, Any]) -> set[tuple[str, int]]:
    """The blocks (table, place in the reading) whose cells the reading gave one quantity while the
    extractor read them with two or more metric names. One quantity for a block is right when its
    cells measure one thing; a figure whose bars print "r" and "P", or whose panels plot two scores,
    is one block to a reader of its rebuilt grid, and written under one name its values collide.
    A name that is one of the value's own labels is a heading the extractor copied (a stratum, a
    tool), not a second quantity, and does not count."""
    quantities: dict[tuple[str, int], set[str]] = {}
    names: dict[tuple[str, int], set[str]] = {}
    for record in extraction.records:
        said = told_of.get(record.pred_id)
        if said is None:
            continue
        key = (placed.at[record.pred_id][0], said["block"])
        quantities.setdefault(key, set()).add(blocks.squash(said["quantity"]))
        if name := own_name(record):
            names.setdefault(key, set()).add(blocks.squash(name))
    return {key for key, found in names.items() if len(found) > 1 and len(quantities[key]) == 1}


def applied(extraction: Extraction, reading: Reading, document: Document) -> tuple[Extraction, list[dict[str, Any]]]:
    """The extraction as the readings have it, and the values they say are not results, as fates.

    A value a block calls a result is rewritten so that the stages after it need no rule of their
    own: `system` is the subject, `metric` the quantity's printed name, and its labels are the
    subject, the conditions and the quantity, in that order. What the reading said is kept under
    `reading`, with the labels as extracted."""
    read = {t.table: t for t in reading.tables if t.blocks or t.reports_results is False}
    if not read:
        return extraction, []
    placed = Placed(extraction, document)
    grids = {sheet: placed.sheets[sheet].rows for sheet in read if sheet in placed.sheets}
    kept: list[ExtractedValue] = []
    left_out: list[dict[str, Any]] = []
    told_of = {
        record.pred_id: blocks.facts(read[where[0]], grids[where[0]], where[1], where[2])
        for record in extraction.records
        if (where := placed.at.get(record.pred_id)) and where[0] in read and read[where[0]].reports_results is not False
    }
    own_names = several_names(extraction, placed, told_of)
    for record in extraction.records:
        where = placed.at.get(record.pred_id)
        if where is None or where[0] not in read:
            kept.append(record)
            continue
        table = where[0]
        if read[table].reports_results is False:
            left_out.append({"pred_id": record.pred_id, "fate": "not_a_result", "holds": read[table].what})
            continue
        said = told_of[record.pred_id]
        if said is not None and (table, said["block"]) in own_names and (name := own_name(record)):
            # the block gave all its cells one quantity, and the extractor read several: each value
            # keeps the name it was read with, and the metric step says what that is
            said = {**said, "quantity": name, "concept": None}
        if said is None:
            kept.append(record)
            continue
        if not said["written"]:
            left_out.append({"pred_id": record.pred_id, "fate": "not_a_result", "holds": said["category"]})
            continue
        was = record.model_dump()
        own = [str(x) for x in was.get("labels") or []]
        said = {
            **said,
            "subject": as_extracted(said["subject"], own),
            "conditions": [as_extracted(c, own) for c in said["conditions"]],
            # one spelling of a heading, so the metric step is asked about it once ("Shortfall (%)")
            "quantity": as_extracted(said["quantity"], own),
        }
        if (
            (varies := was.get("varies"))
            and said["subject"]
            and blocks.squash(varies) != blocks.squash(said["subject"])
        ):
            # a row printed under the row it varies (kb/pipeline/headings.py): the subject is the row
            # above, and the row's own label says how it was varied
            said = {**said, "subject": varies, "conditions": [said["subject"], *said["conditions"]]}
        # The reading says which label is the subject and which the quantity; it takes nothing away.
        # A label of the value it did not use still tells the value from its neighbours (a panel, a
        # level of the header the block did not point at), and what the reading left unnamed stays
        # as the extractor had it.
        used = {blocks.squash(x) for x in [said["subject"], said["quantity"], *said["conditions"]] if x}
        spare = [x for x in own if x.strip() and blocks.squash(x) not in used]
        note = {
            **{k: said[k] for k in ("category", "concept", "conditions", "evidence")},
            "labels": was.get("labels"),
            # kept among the value's labels, and no part of what it measures (kb/intake/records.py, heading_of)
            "spare": spare,
        }
        rows = [x for x in [said["subject"], *said["conditions"], *spare] if x]
        columns = [said["quantity"]] if said["quantity"] else []
        kept.append(
            record.model_copy(
                update={
                    "system": said["subject"] or record.system,
                    "metric": said["quantity"] or record.metric,
                    "labels": [*rows, *columns],
                    "row_labels": rows,
                    "column_labels": columns,
                    "reading": note,
                }
            )
        )
    return extraction.model_copy(update={"records": kept}), left_out

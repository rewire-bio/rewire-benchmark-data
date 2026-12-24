"""A table reading applied to the values extracted from that table (kb/pipeline/agent/blocks.py).

A value printed in a cell that a block holds takes what the block says of the cell: its subject as
the system, its quantity as the metric, its conditions, and the block's category. Values in cells no
block holds, and values of figures and text, are left as extracted.
"""

from __future__ import annotations

from typing import Any

from kb.pipeline.agent import blocks
from kb.pipeline.contracts import ExtractedValue, Extraction, Reading
from kb.pipeline.structure import store
from kb.pipeline.structure.model import Address, Document

Place = tuple[str, str | None, str]


def place(address: Address) -> Place:
    return (address.file, address.member, address.value)


def cells(document: Document) -> dict[Place, tuple[str, int, int]]:
    """Where each stored cell stands: {address: (table id, row, column)}, rows and columns from 0."""
    return {place(c.address): (t.id, c.row - 1, c.col - 1) for t in document.tables for c in t.cells}


def tables_with_values(extraction: Extraction, document: Document) -> list[str]:
    """The ids of the stored tables that hold an extracted value, in the document's order."""
    at = cells(document)
    held = {at[place(r.printed_at)][0] for r in extraction.records if r.printed_at and place(r.printed_at) in at}
    return [t.id for t in document.tables if t.id in held]


def told(record: ExtractedValue) -> dict[str, Any] | None:
    """What a table reading said of a value, when one did (`applied`)."""
    return (record.model_extra or {}).get("reading")


def applied(extraction: Extraction, reading: Reading, document: Document) -> tuple[Extraction, list[dict[str, Any]]]:
    """The extraction as the readings have it, and the values they say are not results, as fates.

    A value a block calls a result is rewritten so that the stages after it need no rule of their
    own: `system` is the subject, `metric` the quantity's printed name, and its labels are the
    subject, the conditions and the quantity, in that order. What the reading said is kept under
    `reading`, with the labels as extracted."""
    read = {t.table: t for t in reading.tables if t.blocks or t.reports_results is False}
    if not read:
        return extraction, []
    at = cells(document)
    grids = {t.id: store.grid_of(t) for t in document.tables if t.id in read}
    kept: list[ExtractedValue] = []
    left_out: list[dict[str, Any]] = []
    for record in extraction.records:
        where = at.get(place(record.printed_at)) if record.printed_at else None
        if where is None or where[0] not in read:
            kept.append(record)
            continue
        table, row, col = where
        if read[table].reports_results is False:
            left_out.append({"pred_id": record.pred_id, "fate": "not_a_result", "holds": read[table].what})
            continue
        said = blocks.facts(read[table], grids[table], row, col)
        if said is None:
            kept.append(record)
            continue
        if not said["written"]:
            left_out.append({"pred_id": record.pred_id, "fate": "not_a_result", "holds": said["category"]})
            continue
        was = record.model_dump()
        note = {**{k: said[k] for k in ("category", "concept", "conditions", "evidence")}, "labels": was.get("labels")}
        rows = [x for x in [said["subject"], *said["conditions"]] if x]
        columns = [said["quantity"]] if said["quantity"] else []
        kept.append(
            record.model_copy(
                update={
                    "system": said["subject"] or None,
                    "metric": said["quantity"] or None,
                    "labels": [*rows, *columns],
                    "row_labels": rows,
                    "column_labels": columns,
                    "reading": note,
                }
            )
        )
    return extraction.model_copy(update={"records": kept}), left_out

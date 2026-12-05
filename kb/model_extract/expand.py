"""Expand model answers into one row per result and run the value check.

The value check is the only filter here: a printed value must occur in the text of the page or
table its location names (the same text the model was sent). Results that fail are dropped and
counted, never repaired. Grid results are read from the sheet by address, so their value is the
cell's own text and the check confirms the address holds a number.
"""
from __future__ import annotations

import collections
import re
from typing import Any

from .inputs import Unit, col_index

FIELDS = ("system", "metric", "unit", "direction", "dataset", "split", "conditions")
_NUM_RE = re.compile(r"\d")


def squash(text: str) -> str:
    t = str(text or "")
    t = t.replace("−", "-").replace("–", "-").replace("—", "-").replace(" ", " ")
    return re.sub(r"\s+", "", t)


def _pick(*sources: dict[str, Any] | None, field: str) -> Any:
    for src in sources:
        if src and src.get(field) not in (None, ""):
            return src[field]
    return None


def _clean_list(v: Any) -> list[str]:
    if not isinstance(v, list):
        return []
    return [str(x).strip() for x in v if str(x).strip()]


def expand_table_answer(unit: Unit, answer: dict[str, Any], drops: collections.Counter[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for t_i, tbl in enumerate(answer.get("tables") or []):
        rows = tbl.get("rows") or []
        cols = tbl.get("columns") or []
        page = tbl.get("page")
        for cell in tbl.get("cells") or []:
            if not isinstance(cell, list) or len(cell) != 3:
                drops["malformed_cell"] += 1
                continue
            try:
                r_i, c_i = int(cell[0]), int(cell[1])
            except (TypeError, ValueError):
                drops["malformed_cell"] += 1
                continue
            value = str(cell[2]).strip()
            if not (0 <= r_i < len(rows) and 0 <= c_i < len(cols)):
                drops["index_out_of_range"] += 1
                continue
            row, col = rows[r_i], cols[c_i]
            rec = {f: _pick(row, col, tbl, field=f) for f in FIELDS}
            header = _clean_list(col.get("header"))
            if rec["metric"] is None and header:
                rec["metric"] = header[-1]
            rec.update(
                kind="table",
                value=value,
                file=str(tbl.get("file") or unit.file),
                page=page,
                table_label=str(tbl.get("label") or "").strip(),
                caption=str(tbl.get("caption") or "").strip(),
                row_group=_clean_list(row.get("group")),
                row_label=_clean_list(row.get("label")),
                col_header=header,
                cell=None,
                table_key=f"{unit.unit_id}#t{t_i}",
            )
            out.append(rec)
    for x_i, tr in enumerate(answer.get("text_results") or []):
        rec = {f: tr.get(f) for f in FIELDS}
        rec.update(
            kind="text",
            value=str(tr.get("value") or "").strip(),
            file=str(tr.get("file") or unit.file),
            page=tr.get("page"),
            table_label=str(tr.get("section") or "").strip(),
            caption="",
            row_group=[],
            row_label=[],
            col_header=[],
            cell=None,
            context=str(tr.get("context") or ""),
            table_key=f"{unit.unit_id}#text",
        )
        out.append(rec)
    return out


def expand_grid_answer(unit: Unit, answer: dict[str, Any], drops: collections.Counter[str]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cells = unit.cells
    for b_i, blk in enumerate(answer.get("blocks") or []):
        try:
            first, last = int(blk.get("first_row")), int(blk.get("last_row"))
        except (TypeError, ValueError):
            drops["malformed_block"] += 1
            continue
        skip = {int(x) for x in (blk.get("header_rows") or []) + (blk.get("skip_rows") or []) if str(x).lstrip("-").isdigit()}
        label_cols = [str(c).strip().upper() for c in blk.get("label_columns") or [] if col_index(str(c).strip()) >= 0]
        sys_col = (blk.get("system_column") or "").strip().upper() or None
        met_col = (blk.get("metric_column") or "").strip().upper() or None
        unit_col = (blk.get("unit_column") or "").strip().upper() or None
        for r in range(first, last + 1):
            if r in skip:
                continue
            row_label = [cells.get(f"{lc}{r}", "") for lc in label_cols]
            row_label = [x for x in row_label if x]
            for vc in blk.get("value_columns") or []:
                col = str(vc.get("column") or "").strip().upper()
                if col_index(col) < 0:
                    drops["malformed_column"] += 1
                    continue
                addr = f"{col}{r}"
                value = cells.get(addr, "")
                if not value or not _NUM_RE.search(value):
                    continue
                rec = {f: _pick(vc, blk, field=f) for f in FIELDS}
                if sys_col and cells.get(f"{sys_col}{r}"):
                    rec["system"] = cells[f"{sys_col}{r}"]
                if met_col and cells.get(f"{met_col}{r}"):
                    rec["metric"] = cells[f"{met_col}{r}"]
                if unit_col and cells.get(f"{unit_col}{r}"):
                    rec["unit"] = cells[f"{unit_col}{r}"]
                header = _clean_list(vc.get("header"))
                if rec["metric"] is None and header:
                    rec["metric"] = header[-1]
                if rec["system"] is None and row_label:
                    rec["system"] = row_label[-1]
                rec.update(
                    kind="grid",
                    value=value,
                    file=unit.file,
                    page=None,
                    table_label=str(blk.get("label") or unit.sheet).strip(),
                    caption=str(blk.get("caption") or "").strip(),
                    sheet=unit.sheet,
                    row_group=[],
                    row_label=row_label,
                    col_header=header,
                    cell=addr,
                    table_key=f"{unit.unit_id}#b{b_i}",
                )
                out.append(rec)
    return out


def value_check(unit: Unit, rec: dict[str, Any]) -> str | None:
    """Return a drop reason, or None when the printed value is found where the location says."""
    value = rec["value"]
    if not value or not _NUM_RE.search(value):
        return "no_number_in_value"
    if rec["kind"] == "grid":
        return None if unit.cells.get(rec["cell"]) == value else "value_not_at_cell"
    if "" in unit.check_texts:
        text = unit.check_texts[""]
    else:
        page = rec.get("page")
        if page is None or str(page) not in unit.check_texts:
            return "page_not_in_input"
        text = unit.check_texts[str(page)]
    return None if squash(value) in squash(text) else "value_not_in_named_text"


def expand_and_check(unit: Unit, answer: dict[str, Any]) -> tuple[list[dict[str, Any]], collections.Counter[str], int]:
    drops: collections.Counter[str] = collections.Counter()
    recs = expand_grid_answer(unit, answer, drops) if unit.kind == "grid" else expand_table_answer(unit, answer, drops)
    returned = len(recs) + sum(drops.values())
    kept = []
    for rec in recs:
        reason = value_check(unit, rec)
        if reason:
            drops[reason] += 1
            continue
        rec["unit_id"] = unit.unit_id
        rec["layer"] = unit.layer
        kept.append(rec)
    return kept, drops, returned

"""Read first, then structure.

Step 1 (read) transcribes each table as printed: header rows, body rows, section rows and how
many leading columns hold row labels. Step 2 (structure) receives that transcript with row and
column numbers, the caption and the sentences that cite the table, and returns a flat list of
results that point at transcript cells, with a short reasoning field written first. Row labels,
header paths and sections are then taken from the transcript by code, not from step 2.

Running text gets one flat call. Sheets keep the single-call layout reading: their cells are
already a grid, so there is nothing to transcribe.
"""
from __future__ import annotations

import collections
import re
from typing import Any

from . import prompts
from .expand import FIELDS, value_check

TWO_STEP_VERSION = "two-v2"

READ_SYSTEM_PROMPT = """\
You transcribe tables from scientific papers exactly as printed. Do not interpret them.

For every table in the material:
- label and caption exactly as printed, the file name, and the page number (null for markup).
- header_rows: each header row as a list with one entry per column. A header cell that spans
  several columns is repeated in every column it spans. Use "" for empty header cells.
- body: one entry per body row, top to bottom. "cells" lists the row's cells left to right,
  one entry per column, exactly as printed ("" for empty). A row that is only a section or
  group heading inside the table (for example a row reading "Group A" across the table) has
  "section": true and its heading text as its only cell.
- label_columns: how many leading columns hold row labels rather than values.
- footnotes: the table's footnotes, if any.
Copy every value exactly, including signs, decimals, percent signs and spreads such as
"0.81 (0.02)". Transcribe every table, including long ones; never summarise or skip rows.
If there is no table, return an empty list.
"""

READ_SCHEMA = {
    "type": "object",
    "properties": {
        "tables": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "label": {"type": "string"},
                    "caption": {"type": "string"},
                    "file": {"type": "string"},
                    "page": {"type": ["integer", "null"]},
                    "label_columns": {"type": "integer"},
                    "header_rows": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
                    "body": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "section": {"type": "boolean"},
                                "cells": {"type": "array", "items": {"type": "string"}},
                            },
                            "required": ["cells"],
                        },
                    },
                    "footnotes": {"type": "string"},
                },
                "required": ["label", "caption", "label_columns", "header_rows", "body"],
            },
        },
    },
    "required": ["tables"],
}

STRUCT_SYSTEM_PROMPT = f"""\
You turn one transcribed table from a scientific paper into a list of results.

{prompts.RULES_V2}
You get the table's caption, its transcript with numbered columns (c0, c1, ...) and numbered
body rows (r0, r1, ...), and the sentences of the paper that cite the table. First write a short
"reasoning": what the rows and columns are, where the systems, metrics and conditions are named,
and which cells are not results. Then list every result cell once, with:
- row and col: the numbers of the cell in the transcript, and value: the cell's text as printed.
- system, metric, unit, direction, dataset, split and conditions, as defined above. Take them
  from the row, the column headers, the section rows, the caption or the citing sentences.
"""

STRUCT_SCHEMA = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "row": {"type": "integer"},
                    "col": {"type": "integer"},
                    "value": {"type": "string"},
                    "system": {"type": "string"},
                    "metric": {"type": "string"},
                    "unit": {"type": "string"},
                    "direction": {"type": "string", "enum": ["higher", "lower", "unknown"]},
                    "dataset": {"type": "string"},
                    "split": {"type": "string"},
                    "conditions": {"type": "string"},
                },
                "required": ["row", "col", "value", "system", "metric"],
            },
        },
    },
    "required": ["reasoning", "results"],
}

TEXT_SYSTEM_PROMPT = f"""\
You extract results reported in the running text of a scientific paper (tables are handled
separately; skip numbers that only repeat a table).

{prompts.RULES_V2}
For each result give the sentence or clause it appears in as "context", and the page number
if the text marks pages. Write a short "reasoning" first.
"""

TEXT_SCHEMA = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "results": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "context": {"type": "string"},
                    "value": {"type": "string"},
                    "page": {"type": ["integer", "null"]},
                    "system": {"type": "string"},
                    "metric": {"type": "string"},
                    "unit": {"type": "string"},
                    "direction": {"type": "string", "enum": ["higher", "lower", "unknown"]},
                    "dataset": {"type": "string"},
                    "split": {"type": "string"},
                    "conditions": {"type": "string"},
                },
                "required": ["context", "value", "system", "metric"],
            },
        },
    },
    "required": ["reasoning", "results"],
}

_SENT_RE = re.compile(r"(?<=[.!?])\s+")


def _table_number(label: str) -> str | None:
    m = re.search(r"(?:table|tab\.?)\s*(s?\d+[a-z]?)", label or "", re.I)
    return m.group(1).lower() if m else None


def citing_sentences(label: str, paper_text: str, limit: int = 8) -> list[str]:
    num = _table_number(label)
    if not num or not paper_text:
        return []
    pat = re.compile(rf"\b(?:supplementary\s+|additional\s+)?tables?\s*{re.escape(num)}\b", re.I)
    flat = re.sub(r"\s+", " ", paper_text)
    out = []
    for s in _SENT_RE.split(flat):
        if pat.search(s) and len(s) < 600:
            out.append(s.strip())
            if len(out) >= limit:
                break
    return out


def columns_of(tbl: dict[str, Any]) -> int:
    widths = [len(r) for r in tbl.get("header_rows") or []] + [len(b.get("cells") or []) for b in tbl.get("body") or [] if not b.get("section")]
    return max(widths) if widths else 0


def header_path(tbl: dict[str, Any], col: int) -> list[str]:
    path: list[str] = []
    for hr in tbl.get("header_rows") or []:
        if col < len(hr):
            v = str(hr[col]).strip()
            if v and (not path or path[-1] != v):
                path.append(v)
    return path


STRUCT_CELLS_PER_CALL = 150


def row_chunks(tbl: dict[str, Any]) -> list[list[int]]:
    """Split body rows into runs of about STRUCT_CELLS_PER_CALL value cells; long lists of flat
    results are cut short by the model, so a long table is structured a slice at a time."""
    nlab = int(tbl.get("label_columns") or 0)
    chunks: list[list[int]] = [[]]
    n = 0
    for r, b in enumerate(tbl.get("body") or []):
        cells = 0 if b.get("section") else sum(1 for v in (b.get("cells") or [])[nlab:] if str(v).strip())
        if chunks[-1] and n + cells > STRUCT_CELLS_PER_CALL:
            chunks.append([])
            n = 0
        chunks[-1].append(r)
        n += cells
    return [c for c in chunks if c]


def render_transcript(tbl: dict[str, Any], rows: list[int] | None = None) -> str:
    ncol = columns_of(tbl)
    nlab = int(tbl.get("label_columns") or 0)
    lines = [f"Label: {tbl.get('label', '')}", f"Caption: {tbl.get('caption', '')}"]
    if tbl.get("footnotes"):
        lines.append(f"Footnotes: {tbl['footnotes']}")
    lines.append("Columns:")
    for c in range(ncol):
        kind = "row label" if c < nlab else "value"
        lines.append(f"  c{c} ({kind}): {' > '.join(header_path(tbl, c)) or '(no header)'}")
    body = tbl.get("body") or []
    keep = set(range(len(body)) if rows is None else rows)
    if rows is not None and len(keep) < len(body):
        # Section rows above the slice say which section its first rows sit in.
        last_section = max((r for r in range(min(keep)) if body[r].get("section")), default=None)
        if last_section is not None:
            keep.add(last_section)
        lines.append(f"Body rows (rows r{min(rows)} to r{max(rows)} of r0 to r{len(body) - 1}; list results for these rows only):")
    else:
        lines.append("Body rows:")
    for r, b in enumerate(body):
        if r not in keep:
            continue
        cells = [str(x) for x in b.get("cells") or []]
        if b.get("section"):
            lines.append(f"  r{r} [section] {' '.join(cells)}")
        else:
            lines.append(f"  r{r}: " + " | ".join(f"c{i}={v}" for i, v in enumerate(cells) if v != ""))
    return "\n".join(lines)


def expand_structured(unit, tbl: dict[str, Any], t_i: int, ans: dict[str, Any], drops: collections.Counter[str],
                      rows: list[int] | None = None) -> list[dict[str, Any]]:
    """Turn a step-2 answer into result rows; row labels, headers and section come from the transcript."""
    body = tbl.get("body") or []
    nlab = int(tbl.get("label_columns") or 0)
    section_of: list[str] = []
    cur = ""
    for b in body:
        if b.get("section"):
            cur = " ".join(str(x) for x in b.get("cells") or []).strip()
        section_of.append(cur)
    out = []
    for res in ans.get("results") or []:
        try:
            r, c = int(res.get("row")), int(res.get("col"))
        except (TypeError, ValueError):
            drops["malformed_cell"] += 1
            continue
        if not (0 <= r < len(body)) or body[r].get("section") or (rows is not None and r not in rows):
            drops["index_out_of_range"] += 1
            continue
        cells = [str(x) for x in body[r].get("cells") or []]
        value = str(res.get("value") or "").strip()
        if c >= len(cells) or cells[c].strip() != value:
            drops["value_not_at_transcript_cell"] += 1
            continue
        rec = {f: (res.get(f) or None) for f in FIELDS}
        if rec["system"]:
            # " > " is the separator render_transcript prints between header levels, not source text.
            rec["system"] = re.sub(r"\s+>\s+", " ", str(rec["system"])).strip()
        rec.update(
            kind="table",
            value=value,
            file=str(tbl.get("file") or unit.file),
            page=tbl.get("page"),
            table_label=str(tbl.get("label") or "").strip(),
            caption=str(tbl.get("caption") or "").strip(),
            row_group=[section_of[r]] if section_of[r] else [],
            row_label=[x for x in cells[:nlab] if x.strip()],
            col_header=header_path(tbl, c),
            cell=None,
            table_key=f"{unit.unit_id}#t{t_i}",
        )
        out.append(rec)
    return out


def expand_text(unit, ans: dict[str, Any]) -> list[dict[str, Any]]:
    out = []
    for res in ans.get("results") or []:
        rec = {f: (res.get(f) or None) for f in FIELDS}
        rec.update(kind="text", value=str(res.get("value") or "").strip(), file=unit.file, page=res.get("page"),
                   table_label="", caption="", row_group=[], row_label=[], col_header=[], cell=None,
                   context=str(res.get("context") or ""), table_key=f"{unit.unit_id}#text")
        out.append(rec)
    return out


def check_records(unit, recs: list[dict[str, Any]], drops: collections.Counter[str]) -> list[dict[str, Any]]:
    kept = []
    for rec in recs:
        reason = value_check(unit, rec)
        if reason:
            drops[reason] += 1
            continue
        rec["unit_id"] = unit.unit_id
        rec["layer"] = unit.layer
        kept.append(rec)
    return kept

"""Adapters from each arm's own output to scorer predictions (SCORER.md section 1).

An adapter renames and unpacks. It never drops a record, never edits a value and never reads the
gold. It may read the paper's parser pre-pass, which is built from the input files only, to resolve
a printed table label to the table's locator.

- `harness_candidates`: the sealed-folder harness arms (Agent SDK, ADK, open-model harnesses),
  from their candidates.jsonl rows (fields: file, page, sheet, cell, table, row_label,
  column_header, context, value, system, metric, metric_key, unit, dataset, split).
- `store_results`: the main rules pipeline, from store-style result records whose labels look like
  "row 1 (AWS, ...)" or "block 'X'".
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

ADAPTER_VERSION = "gold-adapters-1"


def _label_key(s: str | None) -> str:
    s = re.sub(r"\s+", " ", str(s or "")).strip().lower()
    m = re.match(r"(supplementary |supplemental |extended data )?(table|tab\.?)\s*(s?\d+[a-z]?)", s)
    return f"{(m.group(1) or '').strip()} table {m.group(3)}".strip() if m else s


def table_index(prepass: dict) -> dict:
    """Printed table label (normalised) and sheet names to the gold item key, per file."""
    idx = {}
    for f in prepass["floor"]:
        if f["kind"] == "markup_table" and f.get("label"):
            idx[(f["file"], _label_key(f["label"]))] = f["table_locator"]
        if f["kind"] == "sheet":
            idx[(f["file"], "sheet:" + str(f.get("sheet")))] = f["table_locator"]
    return idx


def _table_ref(file: str, sheet, table, idx: dict) -> str | None:
    if sheet is not None or (file or "").lower().endswith((".csv", ".tsv", ".xlsx", ".xls")):
        hit = idx.get((file, "sheet:" + str(sheet)))
        if hit:
            return hit
    if table:
        hit = idx.get((file, _label_key(table)))
        if hit:
            return hit
        return f"{file}#{_label_key(table)}"
    return None


def harness_candidates(rows: list[dict], prepass: dict) -> list[dict]:
    idx = table_index(prepass)
    out = []
    for i, r in enumerate(rows):
        file = str(r.get("file") or "").replace("paper/", "", 1)
        ref = _table_ref(file, r.get("sheet"), r.get("table"), idx)
        kind = "table" if ref or r.get("cell") else ("text" if r.get("context") else "unknown")
        if re.match(r"\s*(fig|figure)", str(r.get("table") or ""), re.I):
            kind = "figure"
        cell = str(r.get("cell") or "").replace("$", "") or None
        out.append({"pred_id": f"r{i:05d}", "kind": kind, "file": file or None, "table_ref": ref if kind == "table" else None,
                    "address": cell, "value": r.get("value"), "labels": list(r.get("row_label") or []) + list(r.get("column_header") or []),
                    "context": r.get("context"), "figure_id": r.get("table") if kind == "figure" else None, "panel": None,
                    "metric": r.get("metric"), "system": r.get("system"), "unit": r.get("unit"), "metric_concept": r.get("metric_key")})
    return out


STORE_ROW = re.compile(r"row\s+\d+\s*\((.*?)(?:,\s*\.\.\.)?\)\s*$", re.I)
STORE_BLOCK = re.compile(r"block\s+'([^']*)'", re.I)


def unpack_store_label(s: str) -> list[str]:
    """'row 1 (AWS, BERT)' gives ['AWS', 'BERT']; "block 'X'" gives ['X']; anything else is kept."""
    s = str(s or "").strip()
    parts = []
    for m in STORE_BLOCK.finditer(s):
        parts.append(m.group(1))
    m = STORE_ROW.search(STORE_BLOCK.sub("", s).strip(" ,;"))
    if m:
        parts += [x.strip() for x in m.group(1).split(",") if x.strip() and x.strip() != "..."]
    elif not parts:
        parts = [s] if s else []
    return parts


def store_results(rows: list[dict], prepass: dict) -> list[dict]:
    """Main pipeline candidates (stages.py shape: value, row_label, column_header, locator, position, metric, system)."""
    idx = table_index(prepass)
    out = []
    for i, r in enumerate(rows):
        loc = str(r.get("locator") or r.get("source_locator") or "")
        file = r.get("file")
        sheet = r.get("sheet")
        table = None
        m = re.search(r"((?:Supplementary |Extended Data )?Table\s+S?\d+[A-Za-z]?)", loc)
        if m:
            table = m.group(1)
        ref = _table_ref(file or "", sheet, table, idx) if (file or table or sheet) else None
        rl = r.get("row_label")
        ch = r.get("column_header")
        labels = []
        for x in ([rl] if isinstance(rl, str) else list(rl or [])):
            labels += unpack_store_label(x)
        for x in ([ch] if isinstance(ch, str) else list(ch or [])):
            labels += unpack_store_label(x)
        out.append({"pred_id": f"s{i:05d}", "kind": "table" if ref else ("text" if r.get("context") else "unknown"),
                    "file": file, "table_ref": ref, "address": (r.get("position") or {}).get("cell") if isinstance(r.get("position"), dict) else None,
                    "value": r.get("printed_value") or r.get("value"), "labels": labels, "context": r.get("context"),
                    "figure_id": None, "panel": None, "metric": r.get("metric"), "system": r.get("system"),
                    "unit": r.get("unit"), "metric_concept": r.get("metric")})
    return out


def adapter_sha256() -> str:
    return hashlib.sha256(Path(__file__).read_bytes()).hexdigest()


def write(preds: list[dict], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(p, ensure_ascii=False) + "\n" for p in preds))

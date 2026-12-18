"""Parquet tables of the store, written at release time. Derived, never the source of truth.

The release id and the provenance lock both hash the raw JSONL lines, so the store stays JSONL in
git (ADR 0004). These tables are for analysis and download: typed columns for what is compared and
queried, and the raw line in `line`, so a reader can check any row against the release receipts.

  records.parquet      every record: id, kind, name, status, source_ids, line
  evaluations.parquet  system, assessment and data links, origin and the comparison fields
  results.parquet      evaluation link, metric, qualifier, direction, unit, printed value, the
                       decimal string and its float, locator, status

Values stay as the store has them: `numeric_value` is the exact decimal string; `numeric_float` is
its float for sorting and plotting, and is null where the string is null.
"""

from __future__ import annotations

from pathlib import Path

from kb.format.check import COMPARISON_FIELDS
from kb.format.store import read_jsonl, store_files


def _link(record: dict, relation: str) -> str | None:
    targets = [link["target_id"] for link in record.get("links") or [] if link.get("relation") == relation]
    return targets[0] if len(targets) == 1 else None


def _text(value: object) -> str | None:
    """A field as text: strings as they are, anything else as None (kept whole in `line`)."""
    return value if isinstance(value, str) else None


def rows(root: Path) -> dict[str, list[dict]]:
    tables: dict[str, list[dict]] = {"records": [], "evaluations": [], "results": []}
    for path in store_files(root):
        for line, record in read_jsonl(path):
            attrs = record.get("attributes") or {}
            tables["records"].append(
                {
                    "id": record["id"],
                    "kind": record["kind"],
                    "name": record.get("name"),
                    "status": record.get("status"),
                    "source_ids": list(record.get("source_ids") or []),
                    "line": line,
                }
            )
            if record["kind"] == "evaluation":
                comparison = attrs.get("comparison") if isinstance(attrs.get("comparison"), dict) else {}
                tables["evaluations"].append(
                    {
                        "id": record["id"],
                        "status": record.get("status"),
                        "system_id": _link(record, "system"),
                        "assessment_id": _link(record, "assessment"),
                        "data_id": _link(record, "data"),
                        "origin": _text(attrs.get("origin")),
                        **{f"comparison_{f}": _text(comparison.get(f)) for f in (*COMPARISON_FIELDS, "subset")},
                        "line": line,
                    }
                )
            elif record["kind"] == "result":
                numeric = attrs.get("numeric_value")
                tables["results"].append(
                    {
                        "id": record["id"],
                        "status": record.get("status"),
                        "evaluation_id": _link(record, "evaluation"),
                        "metric": _text(attrs.get("metric")),
                        "metric_qualifier": _text(attrs.get("metric_qualifier")),
                        "metric_direction": _text(attrs.get("metric_direction")),
                        "unit": _text(attrs.get("unit")),
                        "printed_value": _text(attrs.get("printed_value")),
                        "numeric_value": _text(numeric),
                        "numeric_float": float(numeric) if isinstance(numeric, str) else None,
                        "source_locator": _text(attrs.get("source_locator")),
                        "line": line,
                    }
                )
    return tables


def write_parquet(root: Path, out: Path) -> dict[str, int]:
    """Write the three tables under `out`, zstd-compressed, sorted by id. Returns row counts."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    out.mkdir(parents=True, exist_ok=True)
    written: dict[str, int] = {}
    for name, table_rows in rows(root).items():
        table_rows.sort(key=lambda row: row["id"])
        table = pa.Table.from_pylist(table_rows) if table_rows else pa.table({"id": pa.array([], pa.string())})
        pq.write_table(table, out / f"{name}.parquet", compression="zstd")
        written[name] = len(table_rows)
    return written

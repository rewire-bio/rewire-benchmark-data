"""Compare two serving SQLite files table by table and row by row on content.

Usage:
  python3 kb/tools/compare_serving.py <old.sqlite> <new.sqlite> [--max-diffs 3] [--ignore-meta-key KEY]

Ignores SQLite page layout, internal row order, gzip framing headers, and
insignificant JSON whitespace. Preserves and checks JSON key order, types
(boolean vs number), and number formatting. Prints per-table counts of equal,
differing, and missing rows, shows the first differences, and exits non-zero
on any schema or row difference.
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sqlite3
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class RawNum:
    """Distinguishes JSON number formatting (for example 0.00001 vs 1e-05) and ints vs bools."""

    text: str


class JsonObject(list):
    """Represents a JSON object with preserved key order, distinct from a JSON array."""


@dataclass(frozen=True)
class TableSchema:
    name: str
    sql: str
    columns: tuple[tuple[int, str, str, int, Any, int], ...]
    pk_cols: tuple[str, ...]
    indexes: dict[str, str]


def _norm_sql(sql: str | None) -> str:
    return re.sub(r"\s+", " ", (sql or "").strip())


def read_schema(db: sqlite3.Connection) -> dict[str, TableSchema]:
    tables: dict[str, TableSchema] = {}
    rows = db.execute(
        "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%' ORDER BY name"
    ).fetchall()
    for name, sql in rows:
        cols = tuple(db.execute(f"PRAGMA table_info([{name}])").fetchall())
        pk_cols = tuple(c[1] for c in sorted((c for c in cols if c[5] > 0), key=lambda c: c[5]))
        if not pk_cols:
            pk_cols = tuple(c[1] for c in cols)
        idx_rows = db.execute(
            "SELECT name, sql FROM sqlite_master "
            "WHERE type = 'index' AND tbl_name = ? AND name NOT LIKE 'sqlite_autoindex_%' ORDER BY name",
            (name,),
        ).fetchall()
        indexes = {iname: _norm_sql(isql) for iname, isql in idx_rows}
        tables[name] = TableSchema(name=name, sql=_norm_sql(sql), columns=cols, pk_cols=pk_cols, indexes=indexes)
    return tables


def compare_schemas(old_schema: dict[str, TableSchema], new_schema: dict[str, TableSchema]) -> list[str]:
    problems: list[str] = []
    old_names = set(old_schema)
    new_names = set(new_schema)
    for name in sorted(old_names - new_names):
        problems.append(f"table {name}: missing in new")
    for name in sorted(new_names - old_names):
        problems.append(f"table {name}: missing in old")
    for name in sorted(old_names & new_names):
        a, b = old_schema[name], new_schema[name]
        if a.columns != b.columns:
            problems.append(f"table {name}: columns differ ({a.columns} vs {b.columns})")
        elif a.sql != b.sql:
            problems.append(f"table {name}: DDL differs ({a.sql} vs {b.sql})")
        if a.indexes != b.indexes:
            problems.append(f"table {name}: indexes differ ({a.indexes} vs {b.indexes})")
    return problems


def _sqlite_sort_key(row_key: tuple[Any, ...]) -> tuple[tuple[int, Any], ...]:
    """Match SQLite default BINARY storage-class ordering: NULL < INTEGER/REAL < TEXT < BLOB."""
    out = []
    for v in row_key:
        if v is None:
            out.append((0, 0))
        elif isinstance(v, (int, float)):
            out.append((1, v))
        elif isinstance(v, str):
            out.append((2, v))
        else:
            out.append((3, v))
    return tuple(out)


def _parse_json_strict(text: str) -> Any:
    return json.loads(
        text,
        object_pairs_hook=JsonObject,
        parse_float=RawNum,
        parse_int=RawNum,
    )


def _preview(val: Any, limit: int = 120) -> str:
    if isinstance(val, RawNum):
        return val.text
    s = repr(val)
    return s if len(s) <= limit else s[: limit - 3] + "..."


def _diff_json(a: Any, b: Any, path: str = "$") -> str | None:
    """Return the first structural, type, key-order, or number-format difference between two parsed JSON values."""
    if type(a) is not type(b):
        return f"{path}: type {type(a).__name__} ({_preview(a)}) != {type(b).__name__} ({_preview(b)})"
    if isinstance(a, JsonObject):
        keys_a = [k for k, _ in a]
        keys_b = [k for k, _ in b]
        if keys_a != keys_b:
            set_a, set_b = set(keys_a), set(keys_b)
            if set_a != set_b:
                only_a = sorted(set_a - set_b)[:3]
                only_b = sorted(set_b - set_a)[:3]
                return f"{path}: keys differ (only old={only_a}, only new={only_b})"
            return f"{path}: key order differs ({keys_a[:5]} vs {keys_b[:5]})"
        for (ka, va), (_, vb) in zip(a, b):
            diff = _diff_json(va, vb, f"{path}.{ka}")
            if diff:
                return diff
        return None
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: list length {len(a)} != {len(b)}"
        for i, (va, vb) in enumerate(zip(a, b)):
            diff = _diff_json(va, vb, f"{path}[{i}]")
            if diff:
                return diff
        return None
    if isinstance(a, RawNum):
        if a.text != b.text:
            return f"{path}: number {a.text} != {b.text}"
        return None
    if a != b:
        return f"{path}: {_preview(a)} != {_preview(b)}"
    return None


def _compare_json_texts(old_text: str, new_text: str) -> str | None:
    if old_text == new_text:
        return None
    try:
        old_val = _parse_json_strict(old_text)
        new_val = _parse_json_strict(new_text)
    except json.JSONDecodeError as exc:
        return f"invalid JSON ({exc})"
    return _diff_json(old_val, new_val)


def _compare_cell(table: str, col_name: str, row_key: tuple[Any, ...], old_val: Any, new_val: Any) -> str | None:
    if isinstance(old_val, bytes) and isinstance(new_val, bytes):
        try:
            old_raw = gzip.decompress(old_val)
        except Exception as exc:
            return f"column {col_name}: invalid old gzip ({exc})"
        try:
            new_raw = gzip.decompress(new_val)
        except Exception as exc:
            return f"column {col_name}: invalid new gzip ({exc})"
        if old_raw == new_raw:
            return None
        try:
            old_text = old_raw.decode("utf-8")
            new_text = new_raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            return f"column {col_name}: non-UTF-8 payload ({exc})"
        diff = _compare_json_texts(old_text, new_text)
        return f"column {col_name}: {diff}" if diff else None

    if table == "meta" and col_name == "value" and row_key in (("release_json",), ("counts_json",)):
        if old_val == new_val:
            return None
        if isinstance(old_val, str) and isinstance(new_val, str):
            diff = _compare_json_texts(old_val, new_val)
            return f"column {col_name}: {diff}" if diff else None

    if type(old_val) is not type(new_val) or old_val != new_val:
        return f"column {col_name}: {_preview(old_val)} != {_preview(new_val)}"
    return None


@dataclass
class TableReport:
    name: str
    equal: int = 0
    differing: int = 0
    missing_old: int = 0
    missing_new: int = 0
    ignored: int = 0
    examples: list[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.examples is None:
            self.examples = []

    @property
    def ok(self) -> bool:
        return self.differing == 0 and self.missing_old == 0 and self.missing_new == 0


def compare_table(
    old_db: sqlite3.Connection,
    new_db: sqlite3.Connection,
    schema: TableSchema,
    max_diffs: int = 3,
    ignore_meta_keys: frozenset[str] = frozenset(),
) -> TableReport:
    report = TableReport(name=schema.name)
    col_names = [c[1] for c in schema.columns]
    col_idx = {name: i for i, name in enumerate(col_names)}
    pk_indices = [col_idx[name] for name in schema.pk_cols]
    order_clause = ", ".join(f"[{name}]" for name in schema.pk_cols)
    select_sql = f"SELECT {', '.join(f'[{c}]' for c in col_names)} FROM [{schema.name}] ORDER BY {order_clause}"

    old_cur = old_db.execute(select_sql)
    new_cur = new_db.execute(select_sql)
    old_row = old_cur.fetchone()
    new_row = new_cur.fetchone()

    def key_of(row: tuple[Any, ...]) -> tuple[Any, ...]:
        return tuple(row[i] for i in pk_indices)

    def fmt_key(k: tuple[Any, ...]) -> str:
        return repr(k[0]) if len(k) == 1 else repr(k)

    def add_example(msg: str) -> None:
        if len(report.examples) < max_diffs:
            report.examples.append(msg)

    while old_row is not None or new_row is not None:
        if new_row is None:
            report.missing_new += 1
            add_example(f"missing in new: key={fmt_key(key_of(old_row))}")
            old_row = old_cur.fetchone()
            continue
        if old_row is None:
            report.missing_old += 1
            add_example(f"missing in old: key={fmt_key(key_of(new_row))}")
            new_row = new_cur.fetchone()
            continue

        ko = key_of(old_row)
        kn = key_of(new_row)
        sko = _sqlite_sort_key(ko)
        skn = _sqlite_sort_key(kn)

        if sko < skn:
            report.missing_new += 1
            add_example(f"missing in new: key={fmt_key(ko)}")
            old_row = old_cur.fetchone()
        elif skn < sko:
            report.missing_old += 1
            add_example(f"missing in old: key={fmt_key(kn)}")
            new_row = new_cur.fetchone()
        else:
            if schema.name == "meta" and ko[0] in ignore_meta_keys:
                report.ignored += 1
            else:
                diff_msg = None
                for i, col_name in enumerate(col_names):
                    diff_msg = _compare_cell(schema.name, col_name, ko, old_row[i], new_row[i])
                    if diff_msg is not None:
                        break
                if diff_msg is None:
                    report.equal += 1
                else:
                    report.differing += 1
                    add_example(f"diff key={fmt_key(ko)}: {diff_msg}")
            old_row = old_cur.fetchone()
            new_row = new_cur.fetchone()

    return report


def compare_files(
    old_path: Path,
    new_path: Path,
    max_diffs: int = 3,
    ignore_meta_keys: frozenset[str] = frozenset(),
) -> tuple[list[str], list[TableReport]]:
    old_db = sqlite3.connect(f"file:{old_path.resolve()}?mode=ro", uri=True)
    new_db = sqlite3.connect(f"file:{new_path.resolve()}?mode=ro", uri=True)
    try:
        old_schema = read_schema(old_db)
        new_schema = read_schema(new_db)
        schema_problems = compare_schemas(old_schema, new_schema)
        reports: list[TableReport] = []
        for name in sorted(set(old_schema) & set(new_schema)):
            if old_schema[name].columns != new_schema[name].columns:
                continue
            reports.append(compare_table(old_db, new_db, old_schema[name], max_diffs=max_diffs, ignore_meta_keys=ignore_meta_keys))
        return schema_problems, reports
    finally:
        old_db.close()
        new_db.close()


def format_report(schema_problems: list[str], reports: list[TableReport], ignore_meta_keys: frozenset[str] = frozenset()) -> str:
    lines: list[str] = []
    if schema_problems:
        lines.append("Schema differences:")
        for p in schema_problems:
            lines.append(f"  {p}")
    for r in reports:
        suffix = f", ignored={r.ignored} ({','.join(sorted(ignore_meta_keys))})" if r.ignored else ""
        lines.append(
            f"{r.name}: equal={r.equal}, differing={r.differing}, missing_old={r.missing_old}, missing_new={r.missing_new}{suffix}"
        )
        for ex in r.examples:
            lines.append(f"  {ex}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("old", type=Path)
    parser.add_argument("new", type=Path)
    parser.add_argument("--max-diffs", type=int, default=3)
    parser.add_argument("--ignore-meta-key", action="append", default=[])
    args = parser.parse_args(argv)
    ignore_meta_keys = frozenset(args.ignore_meta_key)
    schema_problems, reports = compare_files(
        args.old, args.new, max_diffs=args.max_diffs, ignore_meta_keys=ignore_meta_keys
    )
    print(format_report(schema_problems, reports, ignore_meta_keys=ignore_meta_keys))
    ok = not schema_problems and all(r.ok for r in reports)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())

"""Small table files beside each stage output, and questions asked of many papers' files at once.

Tim, 25 December 2026: "a small index file in each papers folder and then querying multiple".
Specification, section 8.1.2:

    derived/<folder>/<version>/<paper>.json              the envelope: the stored output, and the truth
    derived/<folder>/<version>/<paper>.<table>.parquet   its payload as a table (zstd)
    derived/<folder>/<version>/_tables.jsonl             one line per table file: file, table, rows, sha256,
                                                         row hash, and the envelope with its sha256
    derived/corpus/current/<version>/<input hash>/       current.parquet: for each work and stage, the
                                                         version to read (kb/pipeline/corpus_pass.py layout)

`build` is the one builder (rule P16). It makes a table only from the envelope beside it, with the
functions and columns the export uses (`export.ROWS`, `export.TABLES`), so a table holds named
fields, no text longer than a short quote and no eval (rule P17). A column the export fills from
all papers at once (a mention's `key`, a paper's `stored_as`) is empty here: it is not in the
envelope, and belongs to a whole-corpus table. The source store and the vectors
have no rows there, so nothing of a paper's text is written by this module. Rows are sorted and
their hash is recorded, so building twice gives the same rows (rule P18); `check` rebuilds and
compares. An envelope whose tables are listed with its hash is left alone, so a new paper costs
its own files.

`Tables` answers questions over every paper's files with DuckDB, which reads the files in place.
It reads, for each work and stage, the version `current` names, and only a table file that
`_tables.jsonl` lists with the hash of that envelope. It never builds.
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kb.pipeline import export
from kb.pipeline.serve import MAX_PAGE, PAGE, Derived, NotServed, read_text
from kb.pipeline.stage import fingerprint
from kb.pipeline.store import VERSION_FILE

LISTED = "_tables.jsonl"
CURRENT = "current"
CURRENT_FILE = "current.parquet"
MERGED = "tables"  # the whole-corpus pass that holds one file for each table
CURRENT_COLUMNS = ("work_id", "stage", "version", "file", "sha256")
EVERY = ("work_id", "stage", "version", "head")  # on every row: the envelope it came from
MAX_ROWS = 2000  # the most rows one query returns
Rows = list[dict[str, Any]]


def _duckdb() -> Any:
    import duckdb

    return duckdb


def _sql_quote(value: str | Path) -> str:
    return "'" + str(value).replace("'", "''") + "'"


def version() -> str:
    return fingerprint([Path(__file__), Path(export.__file__)])


def columns(table: str) -> tuple[str, ...]:
    return (*EVERY, *export.TABLES[table])


def write_parquet(path: Path, names: tuple[str, ...], rows: Rows) -> None:
    """Every column is text. The rows go through a file of lines, which DuckDB reads many times
    faster than rows handed over one at a time."""
    db = _duckdb().connect()
    lines = path.with_name(path.name + ".rows")
    try:
        lines.write_text("".join(json.dumps({c: r[c] for c in names}) + "\n" for r in rows) or "{}\n")
        typed = "{" + ", ".join(f"{_sql_quote(c)}: 'varchar'" for c in names) + "}"
        read = f"select * from read_json({_sql_quote(lines)}, format='newline_delimited', columns={typed})"
        db.execute(
            f"copy ({read}{'' if rows else ' limit 0'}) to {_sql_quote(path)} (format parquet, compression zstd)"
        )
    finally:
        db.close()
        lines.unlink(missing_ok=True)


def rows_of(stage: str, envelope: dict[str, Any], head: str) -> dict[str, Rows]:
    """An envelope's payload as the rows of each table, sorted. One that did not end ok has none."""
    found: dict[str, Rows] = {}
    if envelope.get("status") != "ok":
        return found
    every = {"work_id": envelope["work_id"], "stage": stage, "version": envelope["version"], "head": head}
    for table, row in export.ROWS[stage](envelope.get("payload") or {}):
        cells = {f: export.cell(row.get(f)) for f in export.TABLES[table]}
        found.setdefault(table, []).append({**every, **{f: None if v is None else str(v) for f, v in cells.items()}})
    for rows in found.values():
        rows.sort(key=lambda r: json.dumps(r, sort_keys=True))
    return found


def row_hash(rows: Rows) -> str:
    return hashlib.sha256("\n".join(json.dumps(r, sort_keys=True) for r in rows).encode()).hexdigest()


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def listed(folder: Path) -> dict[str, list[dict[str, Any]]]:
    """A version folder's `_tables.jsonl`: envelope file name -> the lines of its tables."""
    by: dict[str, list[dict[str, Any]]] = {}
    for line in (folder / LISTED).read_text().splitlines() if (folder / LISTED).is_file() else []:
        row = json.loads(line)
        by.setdefault(row["envelope"], []).append(row)
    return by


def head_of(folder: Path) -> str:
    """The commit that made a version folder's outputs, which every row of its tables carries."""
    return json.loads(read_text(folder / VERSION_FILE) or "{}").get("git_commit") or ""


def build_folder(folder: Path, stage: str, again: bool = False) -> tuple[int, int, dict[str, int]]:
    """Build the tables of every envelope in a version folder that has none listed with its hash.
    Returns how many envelopes were written and left, and the rows written by table. A folder
    gzipped to save room has no envelope file to build from."""
    head = head_of(folder)
    known = {} if again else listed(folder)
    lines: list[dict[str, Any]] = []
    written, left, counts = 0, 0, {}
    for path in sorted(p for p in folder.glob("*.json") if not p.name.startswith("_")):
        text = path.read_bytes()
        digest = hashlib.sha256(text).hexdigest()
        mine = known.get(path.name, [])
        whole = all(r["envelope_sha256"] == digest and (not r["file"] or (folder / r["file"]).is_file()) for r in mine)
        if mine and whole:
            lines += mine
            left += 1
            continue
        envelope = json.loads(text)
        if "work_id" not in envelope or "created_at" not in envelope:
            continue  # another kind of file is not an output
        for old in folder.glob(f"{path.stem}.*.parquet"):
            old.unlink()
        tables = rows_of(stage, envelope, head)
        for table, rows in sorted(tables.items()):
            file = folder / f"{path.stem}.{table}.parquet"
            write_parquet(file, columns(table), rows)
            counts[table] = counts.get(table, 0) + len(rows)
            lines.append({
                "file": file.name, "table": table, "rows": len(rows), "sha256": sha256(file),
                "row_hash": row_hash(rows), "envelope": path.name, "envelope_sha256": digest,
            })  # fmt: skip
        if not tables:  # an output with no rows is still listed, so that it is not built again
            lines.append({"file": "", "table": "", "rows": 0, "sha256": "", "row_hash": row_hash([]),
                          "envelope": path.name, "envelope_sha256": digest})  # fmt: skip
        written += 1
    if written or (folder / LISTED).is_file():
        tmp = folder / (LISTED + ".tmp")
        tmp.write_text("".join(json.dumps(line, sort_keys=True) + "\n" for line in lines))
        tmp.replace(folder / LISTED)
    return written, left, counts


def current_rows(derived: Derived) -> Rows:
    """For each work and stage, the stored output to read: the newest that ended ok (for the rows
    stage, of each schema), with its file under the root and the file's sha256."""
    found: Rows = []
    for stage, works in derived.listing().items():
        folder = derived.stages[stage].folder
        for work_id in sorted(works):
            for env in derived.outputs(work_id, stage):
                tried = (
                    derived.store.path(folder, env.version, work_id),
                    derived.store.legacy_path(folder, env.version, work_id),
                )
                path = next((p for p in tried if p.is_file()), None)
                if path is not None:  # a gzipped folder has no file to build from
                    found.append({
                        "work_id": work_id, "stage": stage, "version": env.version,
                        "file": str(path.relative_to(derived.root)), "sha256": sha256(path),
                    })  # fmt: skip
    return sorted(found, key=lambda r: (r["stage"], r["work_id"], r["version"]))


def write_current(root: Path, rows: Rows) -> Path:
    """Write the whole-corpus pass `current` for these rows unless it is there, and point at it
    (section 6.3, rule C5: whole, under the hash of its inputs, never changed in place)."""
    inputs = [{k: r[k] for k in ("stage", "version", "work_id", "sha256")} for r in rows]
    hashed = hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:16]
    base = Path(root) / "derived" / "corpus" / CURRENT
    out = base / version() / hashed
    if not (out / "manifest.json").is_file():
        out.mkdir(parents=True, exist_ok=True)
        write_parquet(out / CURRENT_FILE, CURRENT_COLUMNS, rows)
        file = out / CURRENT_FILE
        manifest = {
            "pass": CURRENT,
            "version": version(),
            "input_hash": hashed,
            "inputs": inputs,
            "files": {CURRENT_FILE: {"sha256": sha256(file), "bytes": file.stat().st_size}},
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        (out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")  # last: without it, not finished
    tmp = base / "current.tmp"
    tmp.write_text(json.dumps({"version": version(), "input_hash": hashed}) + "\n")
    tmp.replace(base / "current.json")
    return out


def named_files(root: Path, at: dict[str, str], db: Any) -> dict[str, list[str]]:
    """For each table, the per-paper files to read: those of the envelopes `current` names, and of
    them only a file listed with the hash of that envelope (rule P16)."""
    out = Path(root) / "derived" / "corpus" / CURRENT / at["version"] / at["input_hash"] / CURRENT_FILE
    files: dict[str, list[str]] = {}
    lists: dict[Path, dict[str, list[dict[str, Any]]]] = {}
    for file, digest in db.execute(f"select file, sha256 from read_parquet({_sql_quote(out)})").fetchall():
        path = Path(root) / file
        if path.parent not in lists:
            lists[path.parent] = listed(path.parent)
        for line in lists[path.parent].get(path.name, []):
            if line["table"] and line["envelope_sha256"] == digest and (path.parent / line["file"]).is_file():
                files.setdefault(line["table"], []).append(str(path.parent / line["file"]))
    return {table: sorted(paths) for table, paths in sorted(files.items())}


def pointer(root: Path, name: str) -> dict[str, str] | None:
    """What a whole-corpus pass's `current.json` points at, or None when the pass has no output."""
    file = Path(root) / "derived" / "corpus" / name / "current.json"
    return json.loads(file.read_text()) if file.is_file() else None


def merged_files(root: Path, at: dict[str, str]) -> dict[str, str] | None:
    """One file for each table, when the pass `tables` was made from exactly what `current` names
    now and every file it lists is there. Otherwise None, and the per-paper files are read."""
    made = pointer(root, MERGED)
    if not made or made["input_hash"] != at["input_hash"]:
        return None
    out = Path(root) / "derived" / "corpus" / MERGED / made["version"] / made["input_hash"]
    manifest = json.loads(read_text(out / "manifest.json") or "{}")
    files = {name.removesuffix(".parquet"): str(out / name) for name in manifest.get("files", {})}
    return files if files and all(Path(f).is_file() for f in files.values()) else None


def write_merged(root: Path) -> Path:
    """Write the whole-corpus pass `tables`: for each table one file with the rows of every paper's
    file that `current` names, sorted, so that a reader far from the files opens one file and not
    hundreds. Made whole under the hash of what `current` names, and never changed in place (C5)."""
    at = pointer(root, CURRENT)
    assert at is not None, "write `current` first"
    base = Path(root) / "derived" / "corpus" / MERGED
    out = base / version() / at["input_hash"]
    if not (out / "manifest.json").is_file():
        out.mkdir(parents=True, exist_ok=True)
        db = _duckdb().connect()
        files: dict[str, dict[str, Any]] = {}
        for table, paths in named_files(root, at, db).items():
            file = out / f"{table}.parquet"
            quoted = ", ".join(_sql_quote(p) for p in paths)
            db.execute(
                f"copy (select * from read_parquet([{quoted}]) order by all) to {_sql_quote(file)} "
                "(format parquet, compression zstd)"
            )
            rows = db.execute(f"select count(*) from read_parquet({_sql_quote(file)})").fetchone()[0]
            files[file.name] = {"sha256": sha256(file), "bytes": file.stat().st_size, "rows": rows, "from": len(paths)}
        db.close()
        manifest = {
            "pass": MERGED,
            "version": version(),
            "input_hash": at["input_hash"],
            "inputs": [{"pass": CURRENT, **at}],
            "files": files,
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        (out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")  # last: without it, not finished
    tmp = base / "current.tmp"
    tmp.write_text(json.dumps({"version": version(), "input_hash": at["input_hash"]}) + "\n")
    tmp.replace(base / "current.json")
    return out


def folders(derived: Derived) -> list[tuple[str, Path]]:
    """The version folders of the stages whose payload has tables."""
    return [(stage, folder) for stage, folder in derived._folders() if stage in export.ROWS]


def build(root: Path, again: bool = False) -> dict[str, Any]:
    """Build the tables beside every envelope under `root` that lacks them, then say which version
    of each work and stage is current. `again` builds every table anew."""
    written, left, counts = 0, 0, {}
    for stage, folder in folders(Derived(root, text=False)):
        w, kept, made = build_folder(folder, stage, again)
        written, left = written + w, left + kept
        for table, n in made.items():
            counts[table] = counts.get(table, 0) + n
    rows = current_rows(Derived(root, text=False))
    out = write_current(Path(root), rows)
    merged = write_merged(Path(root))
    return {
        "envelopes_written": written,
        "envelopes_unchanged": left,
        "rows": dict(sorted(counts.items())),
        "current": str(out.relative_to(root)),
        "current_outputs": len(rows),
        "merged": str(merged.relative_to(root)),
    }


def check(root: Path, sample: int = 0) -> dict[str, Any]:
    """Rule P18: make the rows again from each listed envelope (every one, or the first `sample` of
    each folder) and compare with the hash `_tables.jsonl` records and with the file's own hash."""
    checked, wrong = 0, []
    for stage, folder in folders(Derived(root, text=False)):
        head = head_of(folder)
        for name, lines in sorted(listed(folder).items())[: sample or None]:
            checked += 1
            path = folder / name
            if not path.is_file() or sha256(path) != lines[0]["envelope_sha256"]:
                wrong.append(f"{path.relative_to(root)}: the envelope is not the one its tables were built from")
                continue
            made = rows_of(stage, json.loads(path.read_text()), head)
            said = {line["table"]: line for line in lines if line["table"]}
            if set(made) != set(said):
                wrong.append(f"{path.relative_to(root)}: tables {sorted(said)} listed, {sorted(made)} made")
            for table in sorted(set(made) & set(said)):
                file = folder / said[table]["file"]
                if row_hash(made[table]) != said[table]["row_hash"]:
                    wrong.append(f"{file.relative_to(root)}: its rows are not the envelope's")
                elif not file.is_file() or sha256(file) != said[table]["sha256"]:
                    wrong.append(f"{file.relative_to(root)}: the file is not the one listed")
    wrong += check_merged(Path(root))
    if not wrong:
        wrong += check_api_parity(Path(root))
    return {"checked": checked, "wrong": wrong}


def check_api_parity(root: Path) -> list[str]:
    """Rule P18: API row counts over the table files match the current envelopes' row counts."""
    at = pointer(root, CURRENT)
    if at is None:
        return []
    reader = Tables(root)
    overview = {t["table"]: t for t in reader.overview()["tables"]}
    expected: dict[str, int] = {}
    for entry in current_rows(Derived(root, text=False)):
        path = root / entry["file"]
        made = rows_of(entry["stage"], json.loads(path.read_text()), "")
        for table, rows in made.items():
            expected[table] = expected.get(table, 0) + len(rows)
    wrong = []
    for table in sorted(set(overview) | set(expected)):
        got, want = overview.get(table, {}).get("rows", 0), expected.get(table, 0)
        if got != want:
            wrong.append(f"api parity {table}: tables report {got} rows, envelopes have {want}")
    return wrong


def check_merged(root: Path) -> list[str]:
    """The one file of each table holds the rows of the per-paper files, no more and no fewer."""
    at = pointer(root, CURRENT)
    merged = merged_files(root, at) if at else None
    if not at or merged is None:
        return []
    wrong = []
    db = _duckdb().connect()
    named = named_files(root, at, db)
    if set(named) != set(merged):
        wrong.append(f"merged tables {sorted(merged)}, per-paper tables {sorted(named)}")
    for table in sorted(set(named) & set(merged)):
        quoted = ", ".join(_sql_quote(p) for p in named[table])
        both = f"read_parquet({_sql_quote(merged[table])})", f"read_parquet([{quoted}])"
        try:
            differ = db.execute(
                f"select count(*) from ((select * from {both[0]} except all select * from {both[1]}) "
                f"union all (select * from {both[1]} except all select * from {both[0]}))"
            ).fetchone()[0]
        except _duckdb().Error:  # files of another table listed under this name
            differ = "all"
        if differ:
            wrong.append(f"{Path(merged[table]).relative_to(root)}: {differ} rows differ from the papers' files")
    db.close()
    return wrong


class Tables:
    """Read-only questions over every paper's table files at once."""

    def __init__(self, root: Path):
        self.root = Path(root)
        self._lock = threading.RLock()
        self._open: tuple[Any, Any, dict[str, int]] | None = None

    def _db(self) -> tuple[Any, dict[str, int]]:
        """A connection with one view for each table, able to read under `derived/` and nothing else:
        over the one file of each table when the pass `tables` was made from what `current` names,
        otherwise over the papers' own files. Opened again when a build has moved a pointer."""
        at = pointer(self.root, CURRENT)
        if at is None:
            raise NotServed("no tables are built under this root yet: run `pipeline tables --root <root>`")
        merged = merged_files(self.root, at)
        seen = (at, merged is not None)
        with self._lock:
            if self._open is None or self._open[0] != seen:
                if self._open is not None:
                    self._open[1].close()
                db = _duckdb().connect()
                files = {t: [f] for t, f in merged.items()} if merged else named_files(self.root, at, db)
                for table, paths in files.items():
                    quoted = ", ".join(_sql_quote(p) for p in paths)
                    db.execute(f'create view "{table}" as select * from read_parquet([{quoted}])')
                db.execute(f"set allowed_directories=[{_sql_quote(self.root / 'derived')}]")
                db.execute("set enable_external_access=false")
                db.execute("set lock_configuration=true")
                self._open = (seen, db, {table: len(paths) for table, paths in files.items()})
            return self._open[1], self._open[2]

    def overview(self) -> dict[str, Any]:
        db, files = self._db()
        return {
            "tables": [
                {
                    "table": name,
                    "files": files[name],
                    "rows": db.execute(f'select count(*) from "{name}"').fetchone()[0],
                    "papers": db.execute(f'select count(distinct work_id) from "{name}"').fetchone()[0],
                    "columns": list(columns(name)),
                }
                for name in files
            ]
        }

    def query(self, sql: str, limit: int = PAGE) -> dict[str, Any]:
        """One SELECT over the tables. Anything else is refused, and so is any file but the tables'."""
        db, files = self._db()
        duckdb = _duckdb()
        names = ", ".join(files)
        try:
            statements = duckdb.extract_statements(sql)
            if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
                raise NotServed(f"give one SELECT statement; the tables are {names}")
            limit = min(max(1, limit), MAX_ROWS)
            found = db.execute(f"select * from ({sql.strip().rstrip(';')}) limit {limit + 1}")
            names_of = [c[0] for c in found.description]
            rows = found.fetchall()
        except duckdb.Error as error:
            raise NotServed(f"{str(error).splitlines()[0]} The tables are {names}.") from error
        return {
            "columns": names_of,
            "rows": [dict(zip(names_of, row, strict=True)) for row in rows[:limit]],
            "more": len(rows) > limit,
        }

    def rows(self, table: str, work_id: str = "", text: str = "", limit: int = PAGE, offset: int = 0) -> dict[str, Any]:
        """Rows of one table across papers: `work_id` keeps one paper, `text` rows where some field holds it."""
        db, files = self._db()
        if table not in files:
            raise NotServed(f"no table named {table!r}; the tables are {', '.join(files)}")
        names = columns(table)
        where, given = ["true"], []
        if work_id:
            where.append("lower(work_id) = lower(?)")
            given.append(work_id)
        if text.strip():
            where.append(f"contains(lower(concat_ws(' ', {', '.join(f'"{c}"' for c in names)})), ?)")
            given.append(text.strip().lower())
        clause = " and ".join(where)
        limit, offset = min(max(1, limit), MAX_PAGE), max(0, offset)
        total = db.execute(f'select count(*) from "{table}" where {clause}', given).fetchone()[0]
        order = ", ".join(f'"{c}"' for c in names)
        found = db.execute(
            f'select * from "{table}" where {clause} order by {order} limit {limit} offset {offset}', given
        ).fetchall()
        return {
            "total": total,
            "offset": offset,
            "limit": limit,
            "rows": [dict(zip(names, row, strict=True)) for row in found],
        }

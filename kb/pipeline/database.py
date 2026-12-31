"""The stored rows of every paper as one SQLite database, and as the rows files a scorer reads.

A derived view: it is written from the `rows` stage's stored outputs and can be written again at
any time. Nothing is decided here except which printed names are the same thing: within one kind
of entity, names that are equal once case, spaces and punctuation are dropped share an entity,
named by its most printed spelling.

    paper(work_id)
    <schema table>(row_id, work_id, source_table, <field>..., <name field>_entity...)
    entity(entity_id, kind, name, papers, rows)
    entity_name(entity_id, printed, rows)
    source(row_id, field, value, given, quoted_in, file, member, kind, selector, exact, origin, records)

`source` has one line per cell a field was read from, or one line with no file for a value the
reader gave as text. A value read from a figure or another grid the store holds no cells of has
its `origin` and the ids of the extraction `records` it came from, space-separated.
"""

from __future__ import annotations

import json
import re
import sqlite3
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any

from kb.pipeline.agent.blocks import squash
from kb.pipeline.contracts import Envelope, Rows
from kb.pipeline.schema import Schema
from kb.pipeline.store import slug


def stored_rows(root: Path, schema_sha256: str) -> list[Rows]:
    """Each work's newest stored rows made with this schema file that ended ok, by work id."""
    newest: dict[str, Envelope] = {}
    for path in sorted((Path(root) / "derived" / "rows").glob("*/*.json")):
        if path.name.startswith("_"):
            continue
        env = Envelope.model_validate_json(path.read_text())
        if (
            env.status == "ok"
            and env.payload.get("schema_sha256") == schema_sha256
            and (env.work_id not in newest or env.created_at > newest[env.work_id].created_at)
        ):
            newest[env.work_id] = env
    return [Rows.model_validate(env.payload) for _, env in sorted(newest.items())]


def kind_of(schema: Schema, table: str, field: str) -> str | None:
    """The kind of entity a field names; None for a field that is not a name."""
    spec = schema.tables[table].fields[field]
    return (spec.entity or field) if spec.type == "name" else None


def entities(
    schema: Schema, papers: list[Rows], same: Iterable[dict[str, Any]] = ()
) -> dict[tuple[str, str], dict[str, Any]]:
    """{(kind, squashed name): {"id", "name", "printed": Counter, "papers": set}} over every paper.
    `same` holds groups of names said to denote one thing, {"kind", "names"}: each group is one
    entity under its first name."""
    same = list(same)
    first = {(g["kind"], squash(n)): (squash(g["names"][0]), g["names"][0]) for g in same for n in g["names"]}
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for paper in papers:
        for row in paper.rows:
            for field, value in row.fields.items():
                kind = kind_of(schema, row.table, field)
                key = squash(value.value)
                if kind and key:
                    key, called = first.get((kind, key), (key, None))
                    entry = found.setdefault((kind, key), {"printed": Counter(), "papers": set()})
                    if called is not None:
                        entry["called"] = called
                    entry["printed"][value.value] += 1
                    entry["papers"].add(paper.work_id)
    for n, (_, entry) in enumerate(sorted(found.items()), 1):
        entry["id"] = n
        # the most printed spelling; of equals, the first in order
        entry["name"] = entry.pop("called", None) or min(
            entry["printed"], key=lambda name: (-entry["printed"][name], name)
        )
    return found


PLACES = 3  # tables a name is shown in
BESIDE = 6  # names listed with it, of each kind, in one table


def seen(schema: Schema, papers: list[Rows]) -> dict[tuple[str, str], list[str]]:
    """{(kind, squashed name): where the name is printed}, a line for each of its first tables: the
    paper, what the table holds as its reader put it, the names of other kinds in the name's own
    rows and the other names of its kind in the table."""
    out: dict[tuple[str, str], list[str]] = {}
    for paper in papers:
        what = {fit.table: fit.what for fit in paper.fits}
        tables: dict[str, list[dict[str, str]]] = {}
        for row in paper.rows:
            held = {kind_of(schema, row.table, f): v.value for f, v in row.fields.items() if squash(v.value)}
            tables.setdefault(row.source_table, []).append({k: v for k, v in held.items() if k})
        for table, rows in sorted(tables.items()):
            for kind in sorted({k for row in rows for k in row}):
                for name in dict.fromkeys(row[kind] for row in rows if kind in row):
                    mine = [row for row in rows if row.get(kind) == name]
                    parts = [f"in {paper.work_id}, table {table}" + (f" ({what[table]})" if what.get(table) else "")]
                    for other in sorted({k for row in mine for k in row} - {kind}):
                        listed = list(dict.fromkeys(row[other] for row in mine if other in row))
                        parts.append(f"its rows have {other} {', '.join(listed[:BESIDE])}")
                    rest = list(dict.fromkeys(row[kind] for row in rows if row.get(kind, name) != name))
                    parts += [f"other {kind} names in the table: {', '.join(rest[:BESIDE])}"] if rest else []
                    lines = out.setdefault((kind, squash(name)), [])
                    lines += ["; ".join(parts)] if len(lines) < PLACES else []
    return out


def names(schema: Schema, papers: list[Rows]) -> dict[str, list[dict[str, Any]]]:
    """{kind: [{"name", "papers", "rows", "seen"}]}, the most printed first: what a naming session is shown."""
    out: dict[str, list[dict[str, Any]]] = {}
    places = seen(schema, papers)
    for (kind, key), entry in entities(schema, papers).items():
        rows = sum(entry["printed"].values())
        out.setdefault(kind, []).append(
            {"name": entry["name"], "papers": len(entry["papers"]), "rows": rows, "seen": places.get((kind, key), [])}
        )
    for listed in out.values():
        listed.sort(key=lambda n: (-n["rows"], n["name"]))
    return out


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


MINUS = str.maketrans({"\u2212": "-", "\u2013": "-", "\u2012": "-", "\u00d7": "x", "\u2009": "", "\u00a0": " "})
ONE = r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?(?:[eE][-+]?\d+)?"
POWER = r"(?:\s*x\s*10\s*\^\s*([-+]?\d+)|\s*x\s*10(-\d+))?"
# what may follow a number: nothing, a space, a bracket, a percent sign or a unit
END = r"(?!\s*x\s*10)(?=$|[\s%(\[;]|[^\W\d])"
PRINTED = re.compile(rf"^\s*[<>~\u2248\u2264\u2265]?\s*({ONE}){POWER}(?:\s*(?:\u00b1|\+/-)\s*({ONE}){POWER})?{END}")


def number_of(printed: str) -> tuple[float | None, float | None]:
    """The number a printed value starts with, and the spread after a plus-minus sign when there is
    one: "17.10 \u00b1 0.50 (17.7)" is (17.1, 0.5), "1.2 \u00d7 10\u22123" is (0.0012, None). (None, None)
    when the value does not start with one number that can be read without guessing: a range
    ("10-20"), a decimal comma ("0,95") and a power of ten printed with no sign ("2 x 105", where the
    raised digits are lost) are left as printed."""
    found = PRINTED.match(printed.translate(MINUS))
    if not found:
        return None, None
    value, caret, raised, spread, spread_caret, spread_raised = found.groups()

    def scaled(digits: str, power: str | None) -> float:
        return float(digits.replace(",", "")) * (10.0 ** int(power) if power else 1.0)

    return scaled(value, caret or raised), scaled(spread, spread_caret or spread_raised) if spread else None


def write(schema: Schema, papers: list[Rows], out: Path, same: Iterable[dict[str, Any]] = ()) -> dict[str, int]:
    """Write the database to `out`, replacing a file already there. Returns what it holds. `same`
    is the groups of names that denote one thing (`entities`)."""
    out = Path(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.unlink(missing_ok=True)
    same = list(same)
    found = entities(schema, papers, same)
    first = {(g["kind"], squash(n)): squash(g["names"][0]) for g in same for n in g["names"]}
    db = sqlite3.connect(out)
    db.execute("create table paper (work_id text primary key)")
    db.execute(
        "create table entity (entity_id integer primary key, kind text, name text, papers integer, rows integer)"
    )
    db.execute("create table entity_name (entity_id integer, printed text, rows integer)")
    db.execute(
        "create table source (row_id integer, field text, value text, given integer, quoted_in text, "
        "file text, member text, kind text, selector text, exact text, origin text, records text)"
    )
    columns: dict[str, list[tuple[str, str | None]]] = {}
    numbers: dict[str, list[str]] = {}
    for name, table in schema.tables.items():
        columns[name] = [(field, kind_of(schema, name, field)) for field in table.fields]
        made = ["row_id integer primary key", "work_id text", "source_table text"]
        made += [f"{quoted(field)} text" for field, _ in columns[name]]
        made += [f"{quoted(field + '_entity')} integer" for field, kind in columns[name] if kind]
        numbers[name] = [field for field, spec in table.fields.items() if spec.type == "number"]
        made += [f"{quoted(field + part)} real" for field in numbers[name] for part in ("_number", "_spread")]
        db.execute(f"create table {quoted(name)} ({', '.join(made)})")
    for (kind, _), entry in sorted(found.items()):
        total = sum(entry["printed"].values())
        db.execute(
            "insert into entity values (?, ?, ?, ?, ?)", (entry["id"], kind, entry["name"], len(entry["papers"]), total)
        )
        db.executemany(
            "insert into entity_name values (?, ?, ?)",
            [(entry["id"], p, n) for p, n in sorted(entry["printed"].items())],
        )
    row_id = 0
    for paper in papers:
        db.execute("insert into paper values (?)", (paper.work_id,))
        for row in paper.rows:
            row_id += 1
            values: list[Any] = [row_id, paper.work_id, row.source_table]
            values += [row.fields[f].value if f in row.fields else None for f, _ in columns[row.table]]
            values += [
                found[(kind, first.get((kind, squash(row.fields[f].value)), squash(row.fields[f].value)))]["id"]
                if f in row.fields and squash(row.fields[f].value)
                else None
                for f, kind in columns[row.table]
                if kind
            ]
            for field in numbers[row.table]:
                values += number_of(row.fields[field].value) if field in row.fields else (None, None)
            db.execute(f"insert into {quoted(row.table)} values ({', '.join('?' * len(values))})", values)
            for field, value in row.fields.items():
                lines = [(a.file, a.member, a.kind, a.value, a.exact) for a in value.printed_at] or [(None,) * 5]
                db.executemany(
                    "insert into source values (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    [
                        (
                            row_id,
                            field,
                            value.value,
                            int(value.given),
                            value.quoted_in,
                            *line,
                            value.origin,
                            " ".join(value.records) or None,
                        )
                        for line in lines
                    ],
                )
    db.execute("create index entity_name_entity on entity_name (entity_id)")
    db.execute("create index source_row on source (row_id)")
    db.execute("create index source_file on source (file)")
    for name, cols in columns.items():
        db.execute(f"create index {quoted(name + '_work')} on {quoted(name)} (work_id)")
        for field, kind in cols:
            if kind:
                idx = quoted(f"{name}_{field}_ent")
                db.execute(f"create index {idx} on {quoted(name)} ({quoted(field + '_entity')})")
    db.commit()
    db.close()
    return {"papers": len(papers), "rows": row_id, "entities": len(found)}


def export(papers: list[Rows], folder: Path) -> int:
    """One JSONL file per paper, one line per row: {"table", "fields": {field: value as printed},
    "source": {field: "<file sha256>#<selector>" of the first cell the value was read from}}."""
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    for paper in papers:
        lines = [
            {
                "table": row.table,
                "fields": {f: v.value for f, v in row.fields.items()},
                "source": {
                    f: f"{v.printed_at[0].file}#{v.printed_at[0].value}" for f, v in row.fields.items() if v.printed_at
                },
            }
            for row in paper.rows
        ]
        (folder / f"{slug(paper.work_id)}.jsonl").write_text(
            "".join(json.dumps(line, ensure_ascii=False) + "\n" for line in lines)
        )
    return len(papers)

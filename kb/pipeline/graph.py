"""The knowledge graph of a run as tables: work, entity, a statement table for each schema table, evidence, mapping.

    work                a paper: its id, title and files
    entity              a thing the papers name: an id made from its kind and name, and its preferred name
    statement_<table>   a row of that schema table: one fact, with a column for each field as printed,
                        `<field>_entity` for a field that names a thing, `<field>_number` for a number
    evidence            where one field of one statement is printed: the address in the archived file
    mapping             a decision that a printed name is an entity: subject, predicate, object, method, reason

A statement is a row with its fields, not a triple, so the conditions of a value stay with it. Ids
do not depend on the order of the papers or on the run. A statement's id is a hash of its work,
its schema table and the addresses its values were read from, so the same fact keeps its id when
the paper is read again. An entity's id is its kind and its name without case, spaces and
punctuation. A name joined to another is not an entity of its own: statements that print it point
at the entity, and a mapping row gives the name's id as its subject and the entity as its object.

`build` makes the rows, `write` the files (Parquet, one for each table, every column text), `loose`
lists ids that point at no row, and `check` reads each address from the archived bytes and says
whether the text there is what the evidence holds.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from kb.pipeline.agent.blocks import squash
from kb.pipeline.contracts import Rows
from kb.pipeline.database import entities, kind_of, number_of
from kb.pipeline.schema import Schema

STATEMENT = "statement_"
ADDRESS = ("file", "member", "kind", "selector", "exact")
FIXED: dict[str, tuple[str, ...]] = {
    "work": ("work_id", "title", "kind", "files", "statements"),
    "entity": ("entity_id", "kind", "name", "works", "statements"),
    "evidence": ("statement_id", "schema_table", "field", "value", "read_from", *ADDRESS, "quoted_in"),
    "mapping": ("subject", "predicate", "object", "method", "reason"),
}
SAME = "same_as"
Tables = dict[str, list[dict[str, Any]]]


def columns(schema: Schema) -> dict[str, tuple[str, ...]]:
    """The columns of every table of the graph of a schema."""
    out = dict(FIXED)
    for name, table in schema.tables.items():
        made = ["statement_id", "work_id", "source_table"]
        for field, spec in table.fields.items():
            made.append(field)
            made += [f"{field}_entity"] if kind_of(schema, name, field) else []
            made += [f"{field}_number"] if spec.type == "number" else []
        out[STATEMENT + name] = tuple(made)
    return out


def entity_id(kind: str, name: str) -> str:
    return f"{kind}/{squash(name)}"


def statement_id(work_id: str, table: str, fields: dict[str, Any]) -> str:
    """A hash of the work, the schema table and where each value was read from; a value with no
    address counts as its text."""
    parts = [work_id, table]
    for field, value in sorted(fields.items()):
        at = [[a.file, a.member or "", a.kind, a.value] for a in value.printed_at]
        parts.append(json.dumps([field, at or value.value], ensure_ascii=False))
    return "st:" + hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:24]


def build(schema: Schema, papers: list[Rows], works: Iterable[dict[str, Any]] = (),
          same: Iterable[dict[str, Any]] = ()) -> Tables:  # fmt: skip
    """The tables of a run. `works` holds the manifests ({"work_id", "title", "kind", "files"}),
    `same` the groups of names said to be one thing ({"kind", "names", "why"})."""
    same = list(same)
    found = entities(schema, papers, same)
    head = {(g["kind"], squash(n)): g["names"][0] for g in same for n in g["names"]}
    known = {w["work_id"]: w for w in works}
    out: Tables = {name: [] for name in columns(schema)}
    used: dict[str, int] = {}
    held: dict[str, set[str]] = {}
    for paper in sorted(papers, key=lambda p: p.work_id):
        for row in paper.rows:
            made = statement_id(paper.work_id, row.table, row.fields)
            used[made] = used.get(made, 0) + 1
            made += f"#{used[made]}" if used[made] > 1 else ""  # two rows read from the same cells
            line = {"statement_id": made, "work_id": paper.work_id, "source_table": row.source_table}
            for field, value in sorted(row.fields.items()):
                line[field] = value.value
                kind = kind_of(schema, row.table, field)
                if kind:
                    named = squash(value.value) and entity_id(kind, head.get((kind, squash(value.value)), value.value))
                    line[f"{field}_entity"] = named
                    held.setdefault(named, set()).add(made)
                if schema.tables[row.table].fields[field].type == "number":
                    number = number_of(value.value)[0]
                    line[f"{field}_number"] = "" if number is None else repr(number)
                said = {"statement_id": made, "schema_table": row.table, "field": field, "value": value.value,
                        "read_from": value.origin or ("reader" if value.given else "table"),
                        "quoted_in": value.quoted_in or ""}  # fmt: skip
                places = [(a.file, a.member or "", a.kind, a.value, a.exact) for a in value.printed_at] or [("",) * 5]
                out["evidence"] += [{**said, **dict(zip(ADDRESS, place, strict=True))} for place in places]
            out[STATEMENT + row.table].append(line)
        files = known.get(paper.work_id, {}).get("files") or []
        out["work"].append({"work_id": paper.work_id, "title": known.get(paper.work_id, {}).get("title", ""),
                            "kind": known.get(paper.work_id, {}).get("kind", ""), "files": str(len(files)),
                            "statements": str(len(paper.rows))})  # fmt: skip
    for (kind, _), entry in sorted(found.items()):
        made = entity_id(kind, entry["name"])
        stated = str(len(held.get(made, ())))
        out["entity"].append({"entity_id": made, "kind": kind, "name": entry["name"],
                              "works": str(len(entry["papers"])), "statements": stated})  # fmt: skip
    things = {e["entity_id"] for e in out["entity"]}
    for group in same:
        target = entity_id(group["kind"], group["names"][0])
        if target not in things:
            continue
        for name in group["names"][1:]:
            out["mapping"].append({"subject": entity_id(group["kind"], name), "predicate": SAME,
                                   "object": target,
                                   "method": "joining session", "reason": group.get("why", "")})  # fmt: skip
    return out


def loose(tables: Tables) -> list[str]:
    """Every id of the graph that points at no row: a statement's work or entity, the statement of a
    line of evidence, the entity a mapping gives a name to. Empty for a graph that holds together."""
    works = {w["work_id"] for w in tables["work"]}
    things = {e["entity_id"] for e in tables["entity"]}
    statements: set[str] = set()
    out: list[str] = []
    for name, rows in tables.items():
        for row in rows if name.startswith(STATEMENT) else []:
            statements.add(row["statement_id"])
            if row["work_id"] not in works:
                out.append(f"{name} {row['statement_id']}: work {row['work_id']}")
            for column, value in row.items():
                if column.endswith("_entity") and value and value not in things:
                    out.append(f"{name} {row['statement_id']}: {column} {value}")
    out += [
        f"evidence: statement {e['statement_id']}" for e in tables["evidence"] if e["statement_id"] not in statements
    ]
    out += [f"mapping {m['subject']}: object {m['object']}" for m in tables["mapping"] if m["object"] not in things]
    return out


def write(tables: Tables, folder: Path, schema: Schema | None = None) -> dict[str, int]:
    """One Parquet file for each table under `folder`, every column text. Returns the rows of each."""
    from kb.pipeline.tables import write_parquet

    known = columns(schema) if schema is not None else FIXED
    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in tables.items():
        names = known.get(name) or tuple(dict.fromkeys(c for row in rows for c in row)) or ("statement_id",)
        write_parquet(folder / f"{name}.parquet", names, [{c: row.get(c, "") for c in names} for row in rows])
    return {name: len(rows) for name, rows in tables.items()}


def check(tables: Tables, original: Callable[[str], bytes | None]) -> dict[str, Any]:
    """Read every address of the evidence from the archived bytes (`original` gives a file's bytes by
    its sha256, or None). Returns how many addresses there are, how many print what the evidence
    holds, the first that do not as (statement, field, reason), and the lines with no address by how
    they were read. One file is held at a time."""
    from kb.pipeline.structure import read
    from kb.pipeline.structure.model import Address

    asked = right = 0
    wrong: list[tuple[str, str, str]] = []
    without: dict[str, int] = {}
    now, held, cache = "", None, {}
    for line in sorted(tables["evidence"], key=lambda e: (e["file"], e["statement_id"], e["field"])):
        if not line["file"]:
            without[line["read_from"]] = without.get(line["read_from"], 0) + 1
            continue
        asked += 1
        if line["file"] != now:
            now, held, cache = line["file"], original(line["file"]), {}
        try:
            address = Address(file=line["file"], member=line["member"] or None, kind=line["kind"],
                              value=line["selector"], exact=line["exact"])  # fmt: skip
            printed = None if held is None else read.resolve(address, held, cache=cache)
        except Exception as error:  # an address that cannot be read is a wrong address, whatever the reader raised
            reason = f"{type(error).__name__}: {error}"
        else:
            reason = "the file is not held" if printed is None else f"prints {printed!r}, not {line['exact']!r}"
            if printed is not None and " ".join(printed.split()) == " ".join(line["exact"].split()):
                right += 1
                continue
        wrong.append((line["statement_id"], line["field"], reason))
    return {"addresses": asked, "resolve": right, "wrong": wrong[:20], "without_address": sum(without.values()),
            "without_address_by_read": dict(sorted(without.items()))}  # fmt: skip

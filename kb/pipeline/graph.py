"""The knowledge graph of a run as five tables: work, entity, statement, evidence, mapping.

    work        a paper: its id, title and files
    entity      a thing the papers name: an id made from its kind and name, and its preferred name
    statement   a row of a schema table: one fact, with every field as printed and, for a name, the entity
    evidence    where one field of one statement is printed: the address in the archived file
    mapping     a decision that two names are one thing: subject, predicate, object, method, reason

A statement is a row with its fields, not a triple, so the conditions of a value stay with it. Ids
do not depend on the order of the papers or on the run. A statement's id is a hash of its work,
its schema table and the addresses its values were read from, so the same fact keeps its id when
the paper is read again. An entity's id is its kind and its name without case, spaces and
punctuation; a name that is joined to another keeps its own id, and a mapping row says which entity
it is. `build` makes the rows, `write` the files (Parquet, one for each table), and `check` reads
each address from the archived bytes and says whether the text there is what the evidence holds.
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

TABLES: dict[str, tuple[str, ...]] = {
    "work": ("work_id", "title", "kind", "files", "statements"),
    "entity": ("entity_id", "kind", "name", "authority_id", "status", "works", "statements"),
    "statement": ("statement_id", "schema_table", "work_id", "source_table", "status", "fields"),
    "evidence": ("statement_id", "field", "value", "number", "entity_id", "read_from", "file", "member", "kind",
                 "selector", "exact", "quoted_in"),
    "mapping": ("subject", "predicate", "object", "confidence", "method", "reason"),
}  # fmt: skip
SAME = "same_as"
READ = "machine read"
Tables = dict[str, list[dict[str, Any]]]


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
    """The five tables of a run. `works` holds the manifests ({"work_id", "title", "kind", "files"}),
    `same` the groups of names said to be one thing ({"kind", "names", "why"})."""
    same = list(same)
    found = entities(schema, papers, same)
    head = {(g["kind"], squash(n)): g["names"][0] for g in same for n in g["names"]}
    known = {w["work_id"]: w for w in works}
    out: Tables = {name: [] for name in TABLES}
    used: dict[str, int] = {}
    held: dict[str, set[str]] = {}
    for paper in sorted(papers, key=lambda p: p.work_id):
        for row in paper.rows:
            made = statement_id(paper.work_id, row.table, row.fields)
            used[made] = used.get(made, 0) + 1
            made += f"#{used[made]}" if used[made] > 1 else ""  # two rows read from the same cells
            fields = {f: v.value for f, v in row.fields.items()}
            out["statement"].append({"statement_id": made, "schema_table": row.table, "work_id": paper.work_id,
                                     "source_table": row.source_table, "status": READ,
                                     "fields": json.dumps(fields, ensure_ascii=False, sort_keys=True)})  # fmt: skip
            for field, value in sorted(row.fields.items()):
                kind = kind_of(schema, row.table, field)
                named = entity_id(kind, head.get((kind, squash(value.value)), value.value)) if kind else ""
                named = named if kind and squash(value.value) else ""
                if named:
                    held.setdefault(named, set()).add(made)
                number = number_of(value.value)[0] if schema.tables[row.table].fields[field].type == "number" else None
                line = {"statement_id": made, "field": field, "value": value.value,
                        "number": "" if number is None else repr(number), "entity_id": named,
                        "read_from": value.origin or ("reader" if value.given else "table"),
                        "quoted_in": value.quoted_in or ""}  # fmt: skip
                places = [(a.file, a.member or "", a.kind, a.value, a.exact) for a in value.printed_at] or [("",) * 5]
                for place in places:
                    out["evidence"].append({**line, **dict(zip(TABLES["evidence"][6:11], place, strict=True))})
        files = known.get(paper.work_id, {}).get("files") or []
        out["work"].append({"work_id": paper.work_id, "title": known.get(paper.work_id, {}).get("title", ""),
                            "kind": known.get(paper.work_id, {}).get("kind", ""), "files": str(len(files)),
                            "statements": str(len(paper.rows))})  # fmt: skip
    for (kind, _), entry in sorted(found.items()):
        made = entity_id(kind, entry["name"])
        out["entity"].append({"entity_id": made, "kind": kind, "name": entry["name"], "authority_id": "",
                              "status": "new", "works": str(len(entry["papers"])),
                              "statements": str(len(held.get(made, ())))})  # fmt: skip
    for group in same:
        for name in group["names"][1:]:
            out["mapping"].append({"subject": entity_id(group["kind"], name), "predicate": SAME,
                                   "object": entity_id(group["kind"], group["names"][0]), "confidence": "",
                                   "method": "joining session", "reason": group.get("why", "")})  # fmt: skip
    return out


def write(tables: Tables, folder: Path) -> dict[str, int]:
    """One Parquet file for each table under `folder`, every column text. Returns the rows of each."""
    from kb.pipeline.tables import write_parquet

    folder.mkdir(parents=True, exist_ok=True)
    for name, columns in TABLES.items():
        write_parquet(folder / f"{name}.parquet", columns, tables[name])
    return {name: len(tables[name]) for name in TABLES}


def check(tables: Tables, original: Callable[[str], bytes | None]) -> dict[str, Any]:
    """Read every address of the evidence from the archived bytes (`original` gives a file's bytes by
    its sha256, or None). Returns how many addresses there are, how many print what the evidence
    holds, and the first that do not as (statement, field, reason)."""
    from kb.pipeline.structure import read
    from kb.pipeline.structure.model import Address

    cache: dict = {}
    data: dict[str, bytes | None] = {}
    asked = right = 0
    wrong: list[tuple[str, str, str]] = []
    for line in tables["evidence"]:
        if not line["file"]:
            continue
        asked += 1
        if line["file"] not in data:
            data[line["file"]] = original(line["file"])
        held = data[line["file"]]
        try:
            address = Address(file=line["file"], member=line["member"] or None, kind=line["kind"],
                              value=line["selector"], exact=line["exact"])  # fmt: skip
            printed = None if held is None else read.resolve(address, held, cache=cache)
        except (read.Unresolved, ValueError) as error:
            reason = f"{type(error).__name__}: {error}"
        else:
            reason = "the file is not held" if printed is None else f"prints {printed!r}, not {line['exact']!r}"
            if printed is not None and " ".join(printed.split()) == " ".join(line["exact"].split()):
                right += 1
                continue
        wrong.append((line["statement_id"], line["field"], reason))
    return {
        "addresses": asked,
        "resolve": right,
        "wrong": wrong[:20],
        "without_address": len(tables["evidence"]) - asked,
    }

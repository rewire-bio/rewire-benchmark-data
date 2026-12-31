"""`pipeline export`: the extracted data of a root as one SQLite file that can be published.

`pipeline serve` answers from a root on the machine that holds it. This writes what may be served
to anyone into one file, for a place that holds no root: the site's public MCP endpoint reads it as
a release asset, beside the pinned release and apart from it (specification, rule P14).

    uv run pipeline export --root .pipeline --out extracted.sqlite --index index/

What goes in is a list of named fields per stage (`TABLES`), never a copied envelope:

    paper      each paper with a stored output: id, title, kind
    output     which stage outputs each paper has: stage, version, status, when
    value      each extracted value: as printed, its labels, and the address of the place that prints it
    link       the record the linker chose for each value: system, benchmark, dataset
    fate       what the records stage did with each value
    record     each record the records stage wrote, as stored, with its status
    mention    each name a paper prints, with how often and as what
    reading    each table reading: whether it reports results, and its blocks
    member     each system of a paper's cast
    data       each benchmark, dataset or part a paper reports results on
    comparison the rebuilt records against the store
    made_by    the receipt: for each stage version exported, the commit, settings (which name the
               models used) and output contract it was made with
    row        each row a schema file's tables were filled with (a run given --schema), fields as printed
    same_name  each printed name that a run of `pipeline curate` said denotes the same thing as another
               (`<root>/derived/same-names/<schema>.json`): schema, kind, the name the group goes by, the
               name as printed, and why; only names an exported row of that schema prints
    name       a search table over the names in the tables above
    corpus_name   each tagged name counted over every exported paper: its key, the spelling printed
                  most, kind, papers, mentions, and whether a record holds a spelling of it
    corpus_holds  the spellings the store's records hold, by key
    corpus_short  each short form papers define with one long form, and the key it is counted under
    archive_work  each work the bucket index lists, with or without stored output: kind, title, year,
                  the roles of its files, licences, flags, links to code and the ids merged into it
    archive_file  each file of those works as the index lists it: sha256, name, archive path, role,
                  media type, bytes, origin, licence. The file itself is never in this export

The three corpus tables are what `pipeline serve` answers corpus_names from (kb/pipeline/corpus_db.py),
built here over the exported papers only. A `mention` row's `key` joins it to them.

What stays out: the source store and with it the text of archived files, each stage's `eval` (scored
against answer keys), run reports, traces and model answers, and papers the bucket index does not
list (withdrawn, or not archived at all, such as an outside benchmark's). No text is
longer than `QUOTE` characters, so no field can carry a page of a paper. Every row carries its work
id, stage, stage version and the code head. The file is written whole and then put in place, so a
new export replaces the old one.
"""

from __future__ import annotations

import json
import os
import sqlite3
from collections import Counter
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

from kb.pipeline import corpus, corpus_db
from kb.pipeline.contracts import Mentions
from kb.pipeline.mentions import Names
from kb.pipeline.serve import NAMES, Derived, read_text
from kb.pipeline.stages import mentions as mentions_stage
from kb.pipeline.store import VERSION_FILE

SCHEMA_VERSION = 1
QUOTE = 300  # the longest text kept; a longer one is cut and ends with the mark
CUT = " [...]"
EVERY = ("work_id", "stage", "version", "head")
SAME = "same-names"  # the folder under derived/ that holds each schema's groups of names for one thing

Row = dict[str, Any]


def clip(value: Any) -> Any:
    """A value with every text in it no longer than a short quote."""
    if isinstance(value, str):
        return value if len(value) <= QUOTE else value[: QUOTE - len(CUT)] + CUT
    if isinstance(value, list):
        return [clip(v) for v in value]
    if isinstance(value, dict):
        return {clip(k): clip(v) for k, v in value.items()}
    return value


def cell(value: Any) -> Any:
    """What SQLite stores for a field: text and numbers as they are, lists and objects as JSON."""
    value = clip(value)
    if isinstance(value, bool):
        return int(value)
    return json.dumps(value, sort_keys=True, ensure_ascii=False) if isinstance(value, list | dict) else value


def pick(item: dict, fields: tuple[str, ...]) -> Row:
    return {f: item.get(f) for f in fields}


# ------------------------------------------------------------------- the rows each stage's output gives


def _archive(payload: dict) -> Iterator[tuple[str, Row]]:
    work = payload.get("work") or {}
    yield "paper", {"title": work.get("title", ""), "kind": work.get("kind", ""), "stored_as": None}


def _extract(payload: dict) -> Iterator[tuple[str, Row]]:
    for r in payload.get("records", []):
        printed = r.get("printed_at") or {}
        yield (
            "value",
            {
                **pick(r, ("pred_id", "value", "kind", "table_ref", "labels", "unit")),
                "system_printed": r.get("system"),
                "metric_printed": r.get("metric"),
                "dataset_printed": r.get("dataset"),
                "address": pick(printed, ("file", "member", "kind", "value", "exact")) if printed else None,
            },
        )


def _mentions(payload: dict) -> Iterator[tuple[str, Row]]:
    seen: Counter[tuple] = Counter()
    records: dict[tuple, set[str]] = {}
    for m in payload.get("mentions", []):
        if m.get("role") != "references":
            key = (m.get("text", ""), m.get("kind", ""), m.get("by", ""), m.get("long", ""))
            seen[key] += 1
            records.setdefault(key, set()).update(m.get("records") or [])
    for (text, kind, by, long), times in sorted(seen.items()):
        key = (text, kind, by, long)
        yield "mention", {"text": text, "kind": kind, "by": by, "long": long, "times": times,
                          "records": sorted(records[key])}  # fmt: skip


def _read(payload: dict) -> Iterator[tuple[str, Row]]:
    block = ("first_row", "last_row", "first_col", "last_col", "category", "subject", "quantity", "concepts",
             "conditions", "evidence", "note")  # fmt: skip
    for t in payload.get("tables", []):
        yield "reading", {**pick(t, ("table", "reports_results", "what")),
                          "blocks": [pick(b, block) for b in t.get("blocks", [])]}  # fmt: skip


def _cast(payload: dict) -> Iterator[tuple[str, Row]]:
    for m in payload.get("members", []):
        yield "member", pick(m, ("name", "printed", "own", "what", "citation", "variant_of", "evidence"))
    for d in payload.get("data", []):
        named = ("name", "printed", "kind", "part_of", "split", "own", "what", "citation", "evidence")
        yield "data", {**pick(d, named), "printed_version": d.get("version", "")}


def _link(payload: dict) -> Iterator[tuple[str, Row]]:
    for d in payload.get("decisions", []):
        yield "link", pick(d, ("pred_id", "system", "benchmark", "dataset", "named", "quote", "why"))


def _records(payload: dict) -> Iterator[tuple[str, Row]]:
    for r in payload.get("records", []):
        yield "record", {**pick(r, ("id", "kind", "name", "status", "source_ids", "links", "attributes"))}
    for f in payload.get("fates", []):
        if f.get("pred_id"):
            yield "fate", pick(f, ("pred_id", "fate", "result", "evaluation", "system", "of", "metric_label"))


def _compare(payload: dict) -> Iterator[tuple[str, Row]]:
    yield "comparison", pick(payload, ("pinned", "comparison_ready", "results", "lacking"))


def _rows(payload: dict) -> Iterator[tuple[str, Row]]:
    for n, row in enumerate(payload.get("rows", [])):
        fields = row.get("fields", {})
        yield (
            "row",
            {
                "schema": payload.get("schema_name"),
                "table": row.get("table"),
                "row": n,
                "source_table": row.get("source_table"),
                "fields": {f: v.get("value") for f, v in fields.items()},
                "addresses": {
                    f: [pick(a, ("file", "member", "kind", "value")) for a in v.get("printed_at", [])]
                    for f, v in fields.items()
                    if v.get("printed_at")
                },
                "not_from_a_cell": {f: v["origin"] for f, v in fields.items() if v.get("origin")},
                "given_as_text": {f: v.get("quoted_in") for f, v in fields.items() if v.get("given")},
            },
        )


ROWS: dict[str, Callable[[dict], Iterator[tuple[str, Row]]]] = {
    "rows": _rows,
    "archive": _archive,
    "extract": _extract,
    "mentions": _mentions,
    "read": _read,
    "cast": _cast,
    "link": _link,
    "records": _records,
    "compare": _compare,
}

# Every table and its fields, after the four every row carries. Nothing else is written.
TABLES: dict[str, tuple[str, ...]] = {
    "paper": ("title", "kind", "stored_as"),
    "output": ("status", "created_at"),
    "value": ("pred_id", "value", "kind", "table_ref", "labels", "unit", "system_printed", "metric_printed",
              "dataset_printed", "address"),
    "mention": ("text", "kind", "by", "long", "times", "records", "key"),
    "reading": ("table", "reports_results", "what", "blocks"),
    "member": ("name", "printed", "own", "what", "citation", "variant_of", "evidence"),
    "data": ("name", "printed", "kind", "part_of", "split", "own", "what", "citation", "evidence", "printed_version"),
    "link": ("pred_id", "system", "benchmark", "dataset", "named", "quote", "why"),
    "record": ("id", "kind", "name", "status", "source_ids", "links", "attributes"),
    "fate": ("pred_id", "fate", "result", "evaluation", "system", "of", "metric_label"),
    "comparison": ("pinned", "comparison_ready", "results", "lacking"),
    "row": ("schema", "table", "row", "source_table", "fields", "addresses", "not_from_a_cell", "given_as_text"),
}  # fmt: skip

# The tables counted over every exported paper, as kb/pipeline/corpus_db.py names their fields: the
# export's table, the table it is copied from. Each row also carries the code head.
CORPUS: dict[str, tuple[str, tuple[str, ...]]] = {
    "corpus_name": ("name", ("key", "name", "kind", "papers", "mentions", "proper", "held")),
    "corpus_holds": ("holds", ("key", "record", "kind", "name")),
    "corpus_short": ("short", ("short", "key")),
}


# The bucket index as exported: the export's table, the index file, and the fields taken from each line.
ARCHIVE: dict[str, tuple[str, tuple[str, ...]]] = {
    "archive_work": (
        "works.jsonl",
        ("work_id", "kind", "title", "year", "roles", "licences", "flags", "code_repositories", "also_known_as"),
    ),
    "archive_file": (
        "files.jsonl",
        ("work_id", "sha256", "name", "path", "role", "media_type", "bytes", "origin", "licence"),
    ),
}


def same_names(root: Path, printed: dict[str, set[str]]) -> Iterator[tuple[str, str, str, str, str]]:
    """Each name of a stored group that an exported row of its schema prints, under the group's
    first such name: schema, kind, that name, the name, why. A group with one such name says nothing."""
    for file in sorted((root / "derived" / SAME).glob("*.json")):
        held = printed.get(file.stem, set())
        for group in json.loads(file.read_text()):
            names = [n for n in group["names"] if n in held]
            for name in names if len(names) > 1 else []:
                yield file.stem, group["kind"], names[0], name, group.get("why", "")


def corpus_same_rows(root: Path) -> Iterator[tuple[str, str, str, str]]:
    """Rows of `corpus_same`: (key, kind, entity, why) from prebuilt `same` and `groups` passes.
    Pairwise `same` edges are closed transitively per family via union-find so every member of an
    equivalence class points to one deterministic canonical representative."""
    from kb.pipeline import corpus_pass

    seen: set[tuple[str, str]] = set()
    same_dir = corpus_pass.current(root, corpus_pass.SAME)
    if same_dir is not None and (same_dir / corpus_pass.SAME_FILE).is_file():
        conn = sqlite3.connect(":memory:")
        conn.deserialize(corpus_pass.read(same_dir, corpus_pass.SAME_FILE))
        parent: dict[tuple[str, str], tuple[str, str]] = {}
        display: dict[tuple[str, str], str] = {}
        degree: dict[tuple[str, str], int] = {}
        reason: dict[tuple[str, str], str] = {}

        def find(node: tuple[str, str]) -> tuple[str, str]:
            while parent.get(node, node) != node:
                parent[node] = parent.get(parent[node], parent[node])
                node = parent[node]
            return node

        rows = conn.execute(
            "select a, b, b_name, family, cosine, spelling, noun from pair where same = 1 order by a, b"
        ).fetchall()
        conn.close()
        for a, b, b_name, family, cosine, spelling, noun in rows:
            why = f"noun_rule; cos={cosine}; fuzz={spelling}" if noun else f"cos={cosine}; fuzz={spelling}"
            na, nb = (a, family), (b, family)
            parent.setdefault(na, na)
            parent.setdefault(nb, nb)
            degree[na] = degree.get(na, 0) + 1
            degree[nb] = degree.get(nb, 0) + 1
            display.setdefault(nb, b_name)
            reason.setdefault(na, why)
            ra, rb = find(na), find(nb)
            if ra != rb:
                parent[ra] = rb
        components: dict[tuple[str, str], list[tuple[str, str]]] = {}
        for node in parent:
            components.setdefault(find(node), []).append(node)
        for members in sorted(components.values()):
            members.sort()
            canon_node = min(
                (m for m in members if m in display),
                key=lambda m: (-degree.get(m, 0), display[m], m[0]),
            )
            canon_name = display[canon_node]
            for key, family in members:
                if (key, family) == canon_node:
                    continue
                if (key, family) not in seen:
                    seen.add((key, family))
                    yield key, family, canon_name, reason.get((key, family), "")
    groups_dir = corpus_pass.current(root, corpus_pass.GROUPS)
    if groups_dir is not None and (groups_dir / corpus_pass.GROUPS_FILE).is_file():
        conn = sqlite3.connect(":memory:")
        conn.deserialize(corpus_pass.read(groups_dir, corpus_pass.GROUPS_FILE))
        for key, kind, grp, noun in conn.execute(
            "select key, kind, grp, noun from member where noun != '' and key != grp order by key"
        ):
            if (key, kind) not in seen:
                seen.add((key, kind))
                yield key, kind, grp, f"noun={noun}"
        conn.close()


def listed(index: Path) -> set[str]:
    """The works the bucket index lists. A withdrawn or merged-away work has no line in it."""
    with (index / "works.jsonl").open() as fh:
        return {json.loads(line)["work_id"] for line in fh if line.strip()}


def merged(index: Path) -> dict[str, str]:
    """Each work id that was merged away and the id of the work that stays (section 4.9, rule A36)."""
    file = index / "merged.jsonl"
    rows = [json.loads(line) for line in file.read_text().splitlines() if line.strip()] if file.is_file() else []
    return {row["work_id"]: row["into"] for row in rows}


def export(
    root: Path,
    out: Path,
    head: str,
    index: Path | None = None,
    created_at: str = "",
    record_names: Callable[[], Names] = mentions_stage.record_names,
) -> dict[str, Any]:
    """Write the extracted data under `root` to `out`. Returns what was written, by table.
    `record_names` gives the spellings the store's records hold, for the corpus counts."""
    derived = Derived(root, text=False)
    assert set(ROWS) == set(derived.stages), "a stage's output has no rows here: add it to ROWS and TABLES"
    keep = listed(index) if index else None
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".tmp")
    tmp.unlink(missing_ok=True)
    db = sqlite3.connect(tmp)
    db.execute("create table meta(key text primary key, value text)")
    for table, fields in TABLES.items():
        columns = ", ".join(f'"{f}"' for f in (*EVERY, *fields))
        db.execute(f'create table "{table}"({columns})')
        db.execute(f'create index "{table}_work" on "{table}"(work_id)')
    for table, (_, fields) in CORPUS.items():
        db.execute(f'create table "{table}"({", ".join(f'"{f}"' for f in (*fields, "head"))})')
    for table, (_, fields) in ARCHIVE.items():
        db.execute(f'create table "{table}"({", ".join(f'"{f}"' for f in (*fields, "head"))})')
        db.execute(f'create index "{table}_work" on "{table}"(work_id)')
    db.execute("create table same_name(schema, kind, entity, printed, why, head)")
    db.execute("create table corpus_same(key, kind, entity, why, head)")
    db.execute("create table made_by(stage, version, head, git_commit, created_at, contract, settings)")
    db.execute("create virtual table name using fts5(text, kind unindexed, stage unindexed, work_id unindexed)")
    counts: Counter[str] = Counter()
    versions: set[tuple[str, str]] = set()
    in_rows: dict[str, set[str]] = {}  # schema -> every field value an exported row of it prints

    def put(table: str, work_id: str, stage: str, version: str, row: Row) -> None:
        fields = TABLES[table]
        values = [work_id, stage, version, head, *(cell(row.get(f)) for f in fields)]
        db.execute(f'insert into "{table}" values({", ".join("?" * len(values))})', values)
        counts[table] += 1

    listing = derived.listing()
    stored = sorted({w for works in listing.values() for w in works})
    # A root can hold a paper under an id that has since been merged into another work: it is
    # exported under the id that stays. Where the root holds outputs under both ids, each stage is
    # taken from the staying id when it has one, and from the merged id otherwise.
    stays = merged(index) if index else {}
    works: dict[str, list[str]] = {}  # the id a paper is exported under -> the ids the root stores it under
    for work in stored:
        name = work if keep is None or work in keep else stays.get(work)
        if name and (keep is None or name in keep):
            works.setdefault(name, []).append(work)
    left_out = len(stored) - sum(len(found) for found in works.values())

    def outputs(name: str, stage: str) -> tuple[str, list[Any]]:
        """The stored id a stage is taken from and its outputs: one, or for `rows` one of each schema."""
        for work in sorted(works[name], key=lambda w: w != name):
            found = derived.outputs(work, stage) or [e for e in [derived.envelope(work, stage)] if e]
            if found:
                return work, found
        return name, []

    # the names counted over the exported papers, and the key each spelling is counted under
    printed = [(name, env) for name in sorted(works) for env in outputs(name, "mentions")[1]]
    mentions = [(w, Mentions.model_validate(env.payload)) for w, env in printed if env.status == "ok"]
    key = corpus.joined(mentions)[0]
    counted = corpus_db.build(mentions, record_names())
    for table, (source, fields) in CORPUS.items():
        for row in counted.execute(f'select {", ".join(fields)} from "{source}" order by 1, 2').fetchall():
            db.execute(f'insert into "{table}" values({", ".join("?" * (len(row) + 1))})', [*map(clip, row), head])
            counts[table] += 1
    counted.close()
    for work_id in sorted(works):
        for stage in derived.stages:
            work, found = outputs(work_id, stage)
            for env in found:
                put("output", work_id, stage, env.version, {"status": env.status, "created_at": env.created_at})
                versions.add((stage, env.version))
                if env.status != "ok":
                    continue
                for table, row in ROWS[stage](env.payload):
                    if table == "mention":
                        row["key"] = key(row["text"])
                    if table == "paper" and work != work_id:
                        row["stored_as"] = work
                    if table == "row":
                        in_rows.setdefault(row["schema"], set()).update(row["fields"].values())
                    put(table, work_id, stage, env.version, row)
                names = {(kind, " ".join(text.split())) for kind, text in NAMES.get(stage, lambda p: ())(env.payload)}
                db.executemany(
                    "insert into name values(?,?,?,?)",
                    [(clip(text), kind, stage, work_id) for kind, text in sorted(names) if text],
                )
    # what the archive holds, from the index: every work it lists, read by the pipeline or not
    for table, (file, fields) in ARCHIVE.items():
        lines = (index / file).read_text().splitlines() if index and (index / file).is_file() else []
        for row in sorted(
            (json.loads(line) for line in lines if line.strip()), key=lambda r: json.dumps(r, sort_keys=True)
        ):
            db.execute(
                f'insert into "{table}" values({", ".join("?" * (len(fields) + 1))})',
                [*(cell(row.get(f)) for f in fields), head],
            )
            counts[table] += 1
    for found in same_names(root, in_rows):
        db.execute("insert into same_name values(?,?,?,?,?,?)", [*map(clip, found), head])
        counts["same_name"] += 1
    for found in corpus_same_rows(root):
        db.execute("insert into corpus_same values(?,?,?,?,?)", [*map(clip, found), head])
        counts["corpus_same"] += 1
    for stage, version in sorted(versions):
        # what made this version, as the run that first wrote it described it (store.Store.describe)
        made = json.loads(read_text(derived.store.folder(derived.stages[stage].folder, version) / VERSION_FILE) or "{}")
        row = [made.get("git_commit"), made.get("created_at"), made.get("contract"), made.get("settings") or {}]
        db.execute("insert into made_by values(?,?,?,?,?,?,?)", [stage, version, head, *(cell(v) for v in row)])
        counts["made_by"] += 1
    meta = {
        "schema_version": SCHEMA_VERSION,
        "head": head,
        "created_at": created_at,
        "quote_limit": QUOTE,
        "what": "Pipeline output, as extracted from each paper. Separate from the released records.",
    }
    db.executemany("insert into meta values(?,?)", [(k, str(v)) for k, v in meta.items()])
    for table in (*TABLES, *ARCHIVE):
        db.execute(f'create index if not exists "{table}_work_lower" on "{table}"(lower(work_id))')
    db.execute("create index if not exists same_name_lookup on same_name(schema, printed, kind)")
    db.commit()
    db.execute("vacuum")
    db.close()
    os.replace(tmp, out)
    return {"out": str(out), "head": head, "rows": dict(sorted(counts.items())), "papers_not_in_the_index": left_out}

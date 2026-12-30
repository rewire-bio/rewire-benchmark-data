"""The names of the whole archive as one database that can be asked questions.

`build` reads every paper's mentions into SQLite:

    seen    one row for each mention outside reference lists: the key its name is counted under,
            who found it (record, tagger, abbreviation), the paper, the place, the text and kind
    name    one row for each key: the spelling printed most, its kind, papers and mentions, and
            whether a record holds a spelling of it
    holds   the spellings the store's records hold, by key
    short   each short form that papers define with one long form, and the key it is counted under

`names`, `name` and `together` answer the questions a curator asks before proposing a record: which
names are frequent and unheld, how one name is spelled and where, what else is spelled nearly the
same, and what it is printed beside. Spellings join as in kb/pipeline/corpus.py.
"""

from __future__ import annotations

import re
import sqlite3
from collections.abc import Iterable
from typing import Any

from kb.pipeline import corpus
from kb.pipeline.contracts import Mentions
from kb.pipeline.mentions import Names, squash

SCHEMA = """
create table seen(key text, by text, work text, place text, role text, text text, kind text, long text);
create table name(key text primary key, name text, kind text, papers int, mentions int, proper int, held int);
create table holds(key text, record text, kind text, name text);
create table short(short text, key text);
create index seen_key on seen(key);
create index seen_place on seen(work, place);
create index holds_key on holds(key);
"""
NEAR_MIN = 4  # a shorter key is inside too many others to be worth listing as near
LOWERCASE_TOOLS = frozenset(
    {
        "kallisto",
        "salmon",
        "samtools",
        "bwa",
        "bcftools",
        "minimap2",
        "bowtie",
        "hisat",
        "star",
        "tophat",
        "picard",
        "bedtools",
        "deeptools",
        "cutadapt",
        "fastp",
        "trimmomatic",
    }
)


def build(papers: Iterable[tuple[str, Mentions]], names: Names) -> sqlite3.Connection:
    papers = list(papers)
    key, _, parent = corpus.joined(papers)
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.executescript(SCHEMA)
    rows = []
    for work, out in papers:
        for m in out.mentions:
            if m.role == "references":
                continue
            k = key(m.text)
            if k:
                rows.append((k, m.by, work, m.place, m.role, m.text, m.kind or "", m.long or ""))
    db.executemany("insert into seen values(?,?,?,?,?,?,?,?)", rows)
    db.executemany(
        "insert into holds values(?,?,?,?)",
        [(k, record, kind, name) for k, held in names.items() for (record, kind), name in held.items()],
    )
    # a short form joined to a long form is held when either spelling is
    joined_to: dict[str, list[str]] = {}
    for short in parent:
        joined_to.setdefault(key(short), []).append(short)
    db.executemany("insert into short values(?,?)", [(s, k) for k, shorts in joined_to.items() for s in shorts])
    held = set(names)
    for (k,) in db.execute("select distinct key from seen where by = 'tagger'").fetchall():
        spelled = db.execute(
            "select text, count(*) from seen where key = ? and by = 'tagger' group by text order by 2 desc, 1", (k,)
        ).fetchall()
        kind = db.execute(
            "select kind from seen where key = ? and by = 'tagger' group by kind order by count(*) desc, 1", (k,)
        ).fetchone()[0]
        n_papers, n = db.execute(
            "select count(distinct work), count(*) from seen where key = ? and by = 'tagger'", (k,)
        ).fetchone()
        name = spelled[0][0]
        db.execute(
            "insert into name values(?,?,?,?,?,?,?)",
            (
                k,
                name,
                kind,
                n_papers,
                n,
                bool(re.search(r"[A-Z0-9]", name)) or k in LOWERCASE_TOOLS or (kind == "system" and n_papers >= 2),
                any(s in held for s in [k, *joined_to.get(k, [])]),
            ),
        )
    db.commit()
    return db


def names(
    db: sqlite3.Connection, text: str = "", kind: str = "", record: str = "", min_papers: int = 2, limit: int = 50,
    offset: int = 0, proper: bool = False,
) -> dict[str, Any]:  # fmt: skip
    """Tagged names, most papers first. `text` keeps names whose spelling holds it; `record` is
    "with" or "without" a record that holds the name; `proper` keeps names printed with a capital
    or a digit, which leaves out common words such as "training set"."""
    where, args = ["papers >= ?"], [min_papers]
    if text:
        where.append("key like ?")
        args.append(f"%{squash(text)}%")
    if kind:
        where.append("kind = ?")
        args.append(kind)
    if record in ("with", "without"):
        where.append("held = ?")
        args.append(record == "with")
    if proper:
        where.append("proper = 1")
    clause = " and ".join(where)
    total = db.execute(f"select count(*) from name where {clause}", args).fetchone()[0]
    found = db.execute(
        f"select key, name, kind, papers, mentions, proper, held from name where {clause} "
        "order by papers desc, mentions desc, key limit ? offset ?",
        [*args, limit, offset],
    ).fetchall()
    cols = ("key", "name", "kind", "papers", "mentions", "proper", "held_by_a_record")
    rows = [dict(zip(cols, r, strict=True)) for r in found]
    for r in rows:
        r["proper"], r["held_by_a_record"] = bool(r["proper"]), bool(r["held_by_a_record"])
    return {"names": rows, "total": total, "limit": limit, "offset": offset}


def find(db: sqlite3.Connection, name: str) -> str | None:
    """The key a name is counted under: as spelled, or as a text some paper prints."""
    k = squash(corpus._bare(name))
    if db.execute("select 1 from seen where key = ? limit 1", (k,)).fetchone():
        return k
    row = db.execute("select key from seen where text = ? collate nocase limit 1", (name.strip(),)).fetchone()
    return row[0] if row else None


def name(db: sqlite3.Connection, given: str, most: int = 12) -> dict[str, Any] | None:
    """One name: its spellings and long forms, kinds, papers, places, the records that hold it and
    the names and records spelled nearly the same."""
    k = find(db, given)
    if k is None:
        return None
    spellings = db.execute(
        "select text, by, count(*), count(distinct work) from seen where key = ? group by text, by order by 4 desc, 1",
        (k,),
    ).fetchall()
    kinds = db.execute(
        "select kind, count(*) from seen where key = ? and by = 'tagger' group by kind order by 2 desc", (k,)
    ).fetchall()
    works = [w for (w,) in db.execute("select distinct work from seen where key = ? order by work", (k,))]
    places = db.execute(
        "select work, place, role, text from seen where key = ? group by work order by work limit ?", (k, most)
    ).fetchall()
    long_forms = db.execute(
        "select long, count(distinct work) from seen where by = 'abbreviation' and long != '' and "
        "(key = ? or text = ? collate nocase) group by long order by 2 desc limit ?",
        (k, given.strip(), most),
    ).fetchall()
    # a record may hold only the short form of a name the papers also write out
    held = db.execute(
        "select distinct record, kind, name from holds "
        "where key = ?1 or key in (select short from short where key = ?1) order by record",
        (k,),
    ).fetchall()
    near_names, near_records = [], []
    if len(k) >= NEAR_MIN:
        near_names = db.execute(
            "select key, name, kind, papers, held from name where key != ?1 and length(key) >= ?2 and "
            "(instr(key, ?1) or instr(?1, key)) order by papers desc, key limit ?3",
            (k, NEAR_MIN, most),
        ).fetchall()
        near_records = db.execute(
            "select record, kind, name from holds where key != ?1 and length(key) >= ?2 and "
            "(instr(key, ?1) or instr(?1, key)) order by length(key), record limit ?3",
            (k, NEAR_MIN, most),
        ).fetchall()
    return {
        "key": k,
        "spellings": [{"text": t, "by": by, "mentions": n, "papers": p} for t, by, n, p in spellings[: most * 2]],
        "kinds": dict(kinds),
        "long_forms": [{"long": text, "papers": p} for text, p in long_forms],
        "papers": len(works),
        "work_ids": works[:25],
        "places": [{"work_id": w, "place": p, "role": r, "text": t} for w, p, r, t in places],
        "records": [{"record": r, "kind": kd, "name": n} for r, kd, n in held],
        "near_names": [
            {"key": nk, "name": n, "kind": kd, "papers": p, "held_by_a_record": bool(h)}
            for nk, n, kd, p, h in near_names
        ],
        "near_records": [{"record": r, "kind": kd, "name": n} for r, kd, n in near_records],
    }


# A caller's word for a kind, as the names are counted: a results schema says "method".
KINDS = {"method": "system", "model": "system", "system": "system", "dataset": "dataset", "benchmark": "benchmark",
         "task": "task", "metric": "metric"}  # fmt: skip


VARIANTS = 3  # second spellings of the name itself that same_as lists


def same_as(db: sqlite3.Connection, given: str, kind: str = "", limit: int = 20) -> dict[str, Any]:
    """The other printed names that are the same thing as this one, each with what says so: a
    record that holds both, a short form papers define, a second spelling, or the same name written
    with a noun after it. A name no paper prints, like a kind nobody counts, has none: the list is
    empty, never an error."""
    from kb.pipeline import name_groups  # here: name_groups reads this module's tables

    k = find(db, given)
    out: dict[str, dict[str, Any]] = {}
    if k is None:
        return {"name": given, "same": []}
    wanted = KINDS.get(kind.strip().lower(), "")

    def papers(key: str) -> int:
        row = db.execute("select papers from name where key = ?", (key,)).fetchone()
        return row[0] if row else 0

    def offer(name: str, record: str, score: float, evidence: str, n: int) -> None:
        at = squash(name) + "|" + name
        if name.strip() and name.strip() != given.strip() and (at not in out or out[at]["score"] < score):
            out[at] = {"name": name, "record": record, "score": score, "evidence": evidence, "papers": n}

    held = db.execute(
        "select distinct record, kind from holds where key = ?1 or key in (select short from short where key = ?1) "
        "order by record",
        (k,),
    ).fetchall()
    for record, its_kind in held:
        if wanted and its_kind != wanted:
            continue
        for other, name in db.execute("select key, name from holds where record = ? order by name", (record,)):
            offer(name, record, 1.0, f"the {its_kind} record {record} holds both names", papers(other))
    shorts = {s for (s,) in db.execute("select short from short where key = ?", (k,))}
    spelled = db.execute(
        "select text, count(distinct work) from seen where key = ? and by != 'record' group by text order by 2 desc, 1",
        (k,),
    ).fetchall()
    asked, variants = squash(corpus._bare(given)), 0
    for text, n in spelled:
        its = squash(corpus._bare(text))
        if its == asked or (its not in shorts and asked not in shorts):
            # a few second spellings show how it is written; the rest say nothing new
            if text.strip() != given.strip() and variants < VARIANTS:
                variants += 1
                offer(text, "", 1.0, "the same spelling but for case, spacing and punctuation", n)
        elif its in shorts:
            offer(text, "", 0.95, f"{n} paper(s) print it as the short form of this name", n)
        else:
            offer(text, "", 0.95, "papers define the name asked about as its short form", n)
    for long, n in db.execute(
        "select long, count(distinct work) from seen where by = 'abbreviation' and long != '' and key = ? "
        "group by long order by 2 desc, 1 limit ?",
        (k, limit),
    ):
        # one paper's reading of a bracket is weak evidence; two papers agreeing is not
        offer(long, "", 0.95 if n >= 2 else 0.6, f"{n} paper(s) define the short form with this long form", n)
    # the same name written with a noun after it, in either direction
    own = db.execute("select name from name where key = ?", (k,)).fetchone()
    rest, noun, part = name_groups.head(own[0]) if own else ("", "", False)
    if (
        noun
        and not part
        and (row := db.execute("select name, papers from name where key = ?", (squash(rest),)).fetchone())
    ):
        offer(row[0], "", 0.9, f'this name is that one written with "{noun}" after it', row[1])
    longer = (
        "select name, papers from name where key != ?1 and substr(key, 1, length(?1)) = ?1 order by papers desc, key"
    )
    for name, n in db.execute(longer, (k,)):
        rest, noun, part = name_groups.head(name)
        if noun and not part and squash(rest) == k:
            offer(name, "", 0.9, f'the same name written with "{noun}" after it', n)
    same = sorted(out.values(), key=lambda e: (-e["score"], -e["papers"], e["name"]))
    return {"name": given, "same": same[: max(1, limit)]}


def together(db: sqlite3.Connection, given: str, kind: str = "", limit: int = 25) -> dict[str, Any] | None:
    """The names printed in the same passage, caption or table as this one, by how many papers
    print the two together."""
    k = find(db, given)
    if k is None:
        return None
    found = db.execute(
        "select b.key, count(distinct b.work), count(*) from seen a join seen b "
        "on a.work = b.work and a.place = b.place and b.key != a.key "
        "where a.key = ? and b.by != 'abbreviation' group by b.key order by 2 desc, 3 desc, 1",
        (k,),
    ).fetchall()
    rows = []
    for other, n_papers, n in found:
        counted = db.execute("select name, kind, held from name where key = ?", (other,)).fetchone()
        stored = db.execute("select name, kind from holds where key = ? order by record limit 1", (other,)).fetchone()
        if counted is None and stored is None:
            continue
        label, its_kind = (counted[0], counted[1]) if counted else stored
        if kind and its_kind != kind:
            continue
        rows.append({"key": other, "name": label, "kind": its_kind, "papers_together": n_papers, "places_together": n,
                     "held_by_a_record": bool(stored) or bool(counted and counted[2])})  # fmt: skip
        if len(rows) >= limit:
            break
    return {"key": k, "together": rows}

"""Entity linking across papers, first step: which counted names are one thing, and which record it is.

Papers write a thing's name with a noun after it: "ClinVar database", "ESM-2 model", "pLDDT
scores". `head` drops such nouns. Names with one head are a group, and a group is linked to the
records that hold a spelling of its head. The noun says what kind of thing the writer meant, so
"Nucleotide Transformer benchmark" is not linked to the model of that name; a noun that names a
part or a product ("ClinVar variants", "ESM-2 embeddings") makes the name `of` the group, not a
member of it.

No model is asked. What the rule cannot decide (two records for one head, names spelled nearly
alike) is left for a judgement stored as its own input (specification, rule C5).
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from typing import Any

from kb.pipeline.mentions import squash

# The nouns a name is written with, by the kinds of record each can mean.
NOUNS: dict[str, tuple[str, ...]] = {
    "dataset benchmark": ("dataset", "datasets", "data set", "data sets", "database", "databases", "corpus"),
    "benchmark dataset": ("benchmark", "benchmarks", "leaderboard", "suite"),
    "system": (
        "model", "models", "method", "methods", "algorithm", "tool", "software", "package", "pipeline",
        "framework", "architecture", "server",
    ),
    "metric": ("score", "scores", "metric", "metrics"),
}  # fmt: skip
SAME: dict[str, frozenset[str]] = {noun: frozenset(kinds.split()) for kinds, nouns in NOUNS.items() for noun in nouns}
# Nouns for a part or a product of the thing named.
OF = (
    "data", "variants", "variant", "predictions", "prediction", "embeddings", "embedding", "sequences",
    "structures", "test set", "training set", "validation set", "annotations", "labels", "entries", "family",
    "families", "subset",
)  # fmt: skip
NOUN = re.compile(r"\s+(" + "|".join(sorted(map(re.escape, [*SAME, *OF]), key=len, reverse=True)) + r")$", re.I)
SCHEMA = """
create table member(grp text, key text primary key, name text, kind text, papers int, noun text);
create table link(key text, record text, kind text, name text, how text);
create table part(key text primary key, name text, grp text, noun text, papers int);
create index member_grp on member(grp);
create index link_key on link(key);
"""


def head(name: str) -> tuple[str, str, bool]:
    """(the name without the noun written after it, that noun, whether the noun names a part).
    Only the last noun is dropped, and only from a name that is proper without it: "training
    data" and "language models" are left whole."""
    found = NOUN.search(name)
    if not found:
        return name, "", False
    rest, noun = name[: found.start()].strip(), found.group(1).lower()
    if not rest or not re.search(r"[A-Z0-9]", rest):
        return name, "", False
    return rest, noun, noun in OF


def build(names: sqlite3.Connection) -> sqlite3.Connection:
    """The groups of a names database (kb/pipeline/corpus_db.py), as a database of three tables:
    member (each counted name, its group and the noun it was written with), link (a name and a
    record that is the same thing: by its own spelling, or by its group's head when the noun
    allows the record's kind) and part (a name that is a part or product of a group)."""
    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.executescript(SCHEMA)
    counted = names.execute("select key, name, kind, papers from name order by key").fetchall()
    keys = {k for k, _, _, _ in counted}
    held = defaultdict(list)
    for key, record, kind, name in names.execute("select key, record, kind, name from holds order by record, name"):
        held[key].append((record, kind, name))
    # a record may hold only the short form of a name the papers also write out
    for short, key in names.execute("select short, key from short order by short"):
        held[key] += [link for link in held.get(short, []) if link not in held[key]]
    for key, name, kind, papers in counted:
        rest, noun, part = head(name)
        grp = squash(rest)
        # a name a record holds as it is spelled is not cut ("Genomic Benchmarks"), and a head
        # nobody writes alone is not a name
        if not noun or key in held or not (grp in keys or grp in held):
            grp, noun = key, ""
        if noun and part:
            db.execute("insert into part values(?,?,?,?,?)", (key, name, grp, noun, papers))
            grp, noun = key, ""  # a part is a thing of its own
        db.execute("insert into member values(?,?,?,?,?,?)", (grp, key, name, kind, papers, noun))
        for record, its_kind, its_name in held.get(key, []):
            db.execute("insert into link values(?,?,?,?,?)", (key, record, its_kind, its_name, "spelling"))
        for record, its_kind, its_name in held.get(grp, []) if noun else []:
            if its_kind in SAME[noun]:
                db.execute("insert into link values(?,?,?,?,?)", (key, record, its_kind, its_name, "noun"))
    db.commit()
    return db


def summary(db: sqlite3.Connection, least: int = 2) -> dict[str, Any]:
    """How much the groups join, over the names printed in at least `least` papers."""

    def one(sql: str, *given: Any) -> int:
        return db.execute(sql, given).fetchone()[0]

    return {
        "names": one("select count(*) from member"),
        "groups_of_two_or_more": one("select count(*) from (select grp from member group by grp having count(*) > 1)"),
        "parts": one("select count(*) from part"),
        f"names_in_{least}_or_more_papers": one("select count(*) from member where papers >= ?", least),
        "of_those_with_a_record_by_spelling": one(
            "select count(*) from member where papers >= ? and key in (select key from link where how = 'spelling')",
            least,
        ),
        "of_those_with_a_record_by_spelling_or_noun": one(
            "select count(*) from member where papers >= ? and key in (select key from link)", least
        ),
        "names_with_two_or_more_records": one(
            "select count(*) from (select key from link group by key having count(distinct record) > 1)"
        ),
    }

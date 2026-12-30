"""Entity linking across papers, second step: pairs of printed names that may be one thing.

For each proper name the names pass counted, its nearest names of the same family by meaning (an
embedding model) are candidates, and so are the names of its group (kb/pipeline/name_groups.py).
Each pair is stored with its evidence: the cosine of the two names' vectors, the edit similarity
of their spellings (RapidFuzz), whether the noun rule joined them, and whether the numbers written
in them agree. `same` is the pass's own judgement from that evidence; a reader that knows better
(an agent with the papers open) has the evidence to overrule it.

Numbers decide against: "ICML'17" and "ICML'20", "GENCODE v24" and "GENCODE v46" are near in
meaning and spelling and are different things.
"""

from __future__ import annotations

import re
import sqlite3
from collections import defaultdict
from collections.abc import Callable
from typing import Any

# Kinds a tagger gives one thing in different papers are one family.
FAMILY = {"dataset": "data", "benchmark": "data", "task": "data", "system": "system", "metric": "metric"}
NEAR = 5  # nearest names kept as candidates for each name
LEAST = 0.88  # a pair less alike in meaning than this is not a candidate
SAME_MEANING = 0.95  # alike enough in meaning to be the same thing
SAME_SPELLING = 0.93, 90.0  # or this alike in meaning with this edit similarity
ROWS = 2000  # names compared at a time
SCHEMA = """
create table pair(a text, b text, a_name text, b_name text, family text, cosine real, spelling real,
  noun int, numbers int, same int, primary key (a, b));
create index pair_b on pair(b);
"""
Embedder = Callable[[list[str]], Any]


def numbers(name: str) -> tuple[str, ...]:
    """The numbers written in a name, in order: a version, a year, a size (commas stripped, lowercase)."""
    cleaned = re.sub(r"(?<=\d),(?=\d)", "", name)
    return tuple(n.lower() for n in re.findall(r"\d+(?:\.\d+)*[a-zA-Z]?\b", cleaned))


def judged(cosine: float, spelling: float, noun: bool, same_numbers: bool) -> bool:
    if not same_numbers:
        return False
    return noun or cosine >= SAME_MEANING or (cosine >= SAME_SPELLING[0] and spelling >= SAME_SPELLING[1])


def build(names: sqlite3.Connection, groups: sqlite3.Connection, embed: Embedder) -> sqlite3.Connection:
    """The candidate pairs of a names database and its groups database, each with its evidence."""
    import numpy as np
    from rapidfuzz import fuzz

    db = sqlite3.connect(":memory:", check_same_thread=False)
    db.executescript(SCHEMA)
    group_of = dict(groups.execute("select key, grp from member where noun != ''"))
    families: dict[str, list[tuple[str, str]]] = defaultdict(list)
    for key, name, kind in names.execute("select key, name, kind from name where proper order by key"):
        families[FAMILY.get(kind, kind)].append((key, name))
    found: dict[tuple[str, str], tuple[str, float]] = {}
    spelled: dict[str, str] = {}
    for family, rows in sorted(families.items()):
        spelled.update(rows)
        vectors = np.asarray(embed([name for _, name in rows]), dtype="float32")
        vectors /= np.maximum(np.linalg.norm(vectors, axis=1, keepdims=True), 1e-9)
        for start in range(0, len(rows), ROWS):
            alike = vectors[start : start + ROWS] @ vectors.T
            for i, row in enumerate(alike):
                row[start + i] = -1.0
                top = np.argpartition(-row, min(NEAR, len(row) - 1))[:NEAR]
                for j in top:
                    if row[j] >= LEAST:
                        a, b = sorted((rows[start + i][0], rows[int(j)][0]))
                        found[(a, b)] = (family, float(row[j]))
        # the noun rule's pairs are candidates whatever their vectors say
        at = {key: n for n, (key, _) in enumerate(rows)}
        for key, grp in group_of.items():
            if key in at and grp in at and tuple(sorted((key, grp))) not in found:
                a, b = sorted((key, grp))
                found[(a, b)] = (family, float(vectors[at[a]] @ vectors[at[b]]))
    for (a, b), (family, cosine) in sorted(found.items()):
        noun = group_of.get(a) == b or group_of.get(b) == a or (a in group_of and group_of.get(a) == group_of.get(b))
        agree = numbers(spelled[a]) == numbers(spelled[b])
        spelling = float(fuzz.ratio(a, b))
        db.execute(
            "insert into pair values(?,?,?,?,?,?,?,?,?,?)",
            (a, b, spelled[a], spelled[b], family, round(cosine, 4), round(spelling, 1), int(noun), int(agree),
             int(judged(cosine, spelling, noun, agree))),
        )  # fmt: skip
    db.commit()
    return db


def same_as(db: sqlite3.Connection, key: str, every: bool = False) -> list[dict[str, Any]]:
    """The names paired with one name, the most alike first: those judged the same, or every candidate."""
    rows = db.execute(
        "select case when a = ?1 then b else a end, case when a = ?1 then b_name else a_name end, "
        "cosine, spelling, noun, numbers, same from pair where (a = ?1 or b = ?1) and (same or ?2) "
        "order by same desc, cosine desc",
        (key, int(every)),
    ).fetchall()
    cols = ("key", "name", "cosine", "spelling", "noun_rule", "numbers_agree", "same")
    return [
        dict(zip(cols, (k, n, c, s, bool(noun), bool(num), bool(same)), strict=True))
        for k, n, c, s, noun, num, same in rows
    ]


def summary(db: sqlite3.Connection) -> dict[str, Any]:
    def one(sql: str) -> int:
        return db.execute(sql).fetchone()[0] or 0

    return {
        "pairs": one("select count(*) from pair"),
        "same": one("select count(*) from pair where same"),
        "same_by_family": dict(
            db.execute("select family, count(*) from pair where same group by family order by family")
        ),
        "kept_apart_by_numbers": one("select count(*) from pair where not numbers"),
        "names_with_a_same_name": one(
            "select count(*) from (select a from pair where same union select b from pair where same)"
        ),
    }

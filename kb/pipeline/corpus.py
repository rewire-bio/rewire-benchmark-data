"""The names the whole archive prints: the mentions of every paper counted, and the frequent unknowns judged.

The mentions stage says where one paper prints names. This counts them over all papers:

    count(papers, names)        records by how many papers print them, tagged names that no record
                                holds, and a summary
    candidates(counted, top)    the most frequent names with no record, each with a printed sentence
                                and the record names nearest in spelling
    curate(items, runner)       an agent's verdict on each candidate: entity, generic or other

A tagged name is joined to its other spellings by squashed spelling and by the abbreviations the
papers define, where a short form has one long form in the whole corpus. Reference lists are left
out. The verdicts are proposals for review: nothing here writes a record.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from typing import Any

from kb.pipeline.agent.harness import Runner, Task
from kb.pipeline.contracts import Mentions
from kb.pipeline.mentions import Names, squash

BATCH = 75  # candidates judged in one session
CONTEXT = (160, 120)  # characters of the passage kept before and after a name as its printed sentence
VERDICTS = ("entity", "generic", "other")
KINDS = ("system", "dataset", "benchmark", "metric", "task")

SYSTEM = """You curate names found across a corpus of computational biology papers for a knowledge graph of
benchmark results. The graph holds systems (models, methods, software that produce predictions or are compared),
datasets, benchmarks, metrics and tasks. For each name decide, from the sentence that prints it:
verdict: "entity" (a specific named thing of one of those kinds), "generic" (a class of things or a common term,
such as "CNNs" or "datasets"), or "other" (a journal, venue, optimiser, cell line, assay, company, variable, or a
tagging error).
kind: system, dataset, benchmark, metric or task, for an entity; else null.
canonical: the name as the field writes it.
same_as_record: the id in angle brackets of a nearest record that is the same thing, else null. A version or a
variant is not the same thing.
same_as: the id of an earlier item in this list that names the same thing, else null.
Judge only from what is given. Answer for every item, once, by calling submit."""

SUBMIT = {
    "type": "object",
    "properties": {
        "verdicts": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "integer"},
                    "verdict": {"enum": list(VERDICTS)},
                    "kind": {"type": ["string", "null"]},
                    "canonical": {"type": "string"},
                    "same_as_record": {"type": ["string", "null"]},
                    "same_as": {"type": ["integer", "null"]},
                },
                "required": ["id", "verdict", "canonical"],
            },
        }
    },
    "required": ["verdicts"],
}


def _bare(text: str) -> str:
    """A tagged span without a trailing bracket or a leading article."""
    return re.sub(r"^(the|a|an|our)\s+", "", re.sub(r"\s*\([^)]*\)\s*$", "", text), flags=re.I)


def joined(papers: list[tuple[str, Mentions]]) -> tuple[Callable[[str], str], dict[str, set[str]], dict[str, str]]:
    """How spellings join over the corpus: `key(text)` gives the key one name is counted under, with
    each short form's long forms and the short forms that have exactly one."""
    long_of: dict[str, set[str]] = defaultdict(set)
    for _, out in papers:
        for m in out.mentions:
            if m.by == "abbreviation":
                long_of[squash(m.text)].add(squash(m.long))
    # a short form with two long forms in the corpus joins nothing
    parent = {short: next(iter(longs)) for short, longs in long_of.items() if len(longs) == 1}

    def key(text: str) -> str:
        k, seen = squash(_bare(text)), set()
        while k in parent and k not in seen:
            seen.add(k)
            k = parent[k]
        return k

    return key, long_of, parent


def count(papers: Iterable[tuple[str, Mentions]], names: Names) -> dict[str, Any]:
    """Count the mentions of (paper, its mentions) pairs. Returns `records` (each record printed,
    most papers first), `names` (each tagged name, with the records that hold a spelling of it) and
    `summary`."""
    papers = list(papers)
    key, long_of, parent = joined(papers)

    known: dict[str, dict[str, Any]] = {}
    found: dict[str, dict[str, Any]] = {}
    by: Counter[str] = Counter()
    for paper, out in papers:
        for m in out.mentions:
            by[m.by] += 1
            if m.role == "references":
                continue
            if m.by == "record":
                for record in m.records:
                    e = known.setdefault(record, {"papers": set(), "mentions": 0, "printed": Counter(), "kind": m.kind})
                    e["papers"].add(paper)
                    e["mentions"] += 1
                    e["printed"][m.text] += 1
            elif m.by == "tagger" and key(m.text):
                e = found.setdefault(
                    key(m.text), {"papers": set(), "mentions": 0, "printed": Counter(), "kinds": Counter(), "at": []}
                )
                e["papers"].add(paper)
                e["mentions"] += 1
                e["printed"][m.text] += 1
                e["kinds"][m.kind] += 1
                if len(e["at"]) < 2 and m.role == "body":
                    e["at"].append({"work_id": out.work_id, "place": m.place, "start": m.start, "end": m.end})

    spellings: dict[str, list[str]] = defaultdict(list)  # a key and the short forms joined to it
    for short in parent:
        spellings[key(short)].append(short)
    rows = []
    for k, e in found.items():
        name = e["printed"].most_common(1)[0][0]
        held = sorted({record for s in [k, *spellings[k]] for record, _ in names.get(s, {})})
        rows.append(
            {
                "key": k,
                "name": name,
                "kind": e["kinds"].most_common(1)[0][0],
                "papers": len(e["papers"]),
                "mentions": e["mentions"],
                "printed": [s for s, _ in e["printed"].most_common(5)],
                "records": held,
                "proper": bool(re.search(r"[A-Z0-9]", name)),  # printed as a name: a capital or a digit in it
                "at": e["at"],
            }
        )
    rows.sort(key=lambda r: (-r["papers"], -r["mentions"], r["key"]))
    records = [
        {
            "record": record,
            "name": e["printed"].most_common(1)[0][0],
            "kind": "metric" if record.startswith("metric:") else e["kind"],
            "papers": len(e["papers"]),
            "mentions": e["mentions"],
            "printed": [s for s, _ in e["printed"].most_common(5)],
        }
        for record, e in known.items()
    ]
    records.sort(key=lambda r: (-r["papers"], -r["mentions"], r["record"]))
    several = [r for r in rows if r["papers"] >= 2]
    summary = {
        "papers": len({paper for paper, _ in papers}),
        "mentions": dict(sorted(by.items())),
        "records_nameable": len({record for held in names.values() for record, _ in held}),
        "records_printed": len(records),
        "tagged_names": len(rows),
        "tagged_names_in_2_or_more_papers": len(several),
        "of_those_with_a_record": sum(bool(r["records"]) for r in several),
        "of_those_proper_with_no_record": sum(r["proper"] and not r["records"] for r in several),
        "abbreviations": len(long_of),
        "abbreviations_with_two_meanings": sum(len(longs) > 1 for longs in long_of.values()),
    }
    return {"records": records, "names": rows, "summary": summary}


def nearest(key: str, names: Names, most: int = 4) -> list[str]:
    """Record names that hold this spelling or are held by it, as "name <record id>"."""
    if len(key) < 4:
        return []
    near = {
        f"{name} <{record}>"
        for other, held in names.items()
        if len(other) >= 4 and (key in other or other in key)
        for (record, _), name in held.items()
    }
    return sorted(near)[:most]


def candidates(
    counted: dict[str, Any], names: Names, top: int, passage: Callable[[str, str], str | None], min_papers: int = 2
) -> list[dict[str, Any]]:
    """The `top` most frequent proper names with no record, as the items an agent judges.
    `passage(work_id, place)` gives the text a mention points into, or None when it is not at hand."""
    rows = [r for r in counted["names"] if r["proper"] and not r["records"] and r["papers"] >= min_papers][:top]
    items = []
    for i, r in enumerate(rows):
        printed_in = []
        for at in r["at"]:
            text = passage(at["work_id"], at["place"])
            if text:
                printed_in.append(text[max(0, at["start"] - CONTEXT[0]) : at["end"] + CONTEXT[1]])
                break
        items.append(
            {
                "id": i,
                "name": r["name"],
                "also_printed_as": r["printed"][1:4],
                "tagger_kind": r["kind"],
                "papers": r["papers"],
                "printed_in": printed_in,
                "nearest_records": nearest(r["key"], names),
            }
        )
    return items


def task(items: list[dict[str, Any]]) -> Task:
    """One session that judges a batch of candidates. Its answers are the verdict dicts."""
    from claude_agent_sdk import tool

    answers: list[dict] = []
    asked = {item["id"] for item in items}

    @tool("submit", "Give the verdict for every item.", SUBMIT)
    async def submit(args: dict) -> dict:
        good = [v for v in args.get("verdicts") or [] if v.get("id") in asked and v.get("verdict") in VERDICTS]
        answers[:] = [a for a in answers if a["id"] not in {v["id"] for v in good}] + good
        return {"content": [{"type": "text", "text": f"{len(good)} received"}]}

    return Task(SYSTEM, json.dumps(items, ensure_ascii=False), [submit], answers, answer_tool="submit")


def curate(items: list[dict[str, Any]], runner: Runner, batch: int = BATCH) -> list[dict[str, Any]]:
    """Each candidate with the agent's verdict. A candidate the agent left out has verdict None. A
    verdict's kind is kept only when it is one the graph has, and `same_as_record` only when it is
    one of the records the agent was shown."""
    verdicts: dict[int, dict[str, Any]] = {}
    for i in range(0, len(items), batch):
        for v in runner.run(task(items[i : i + batch]))["answers"]:
            verdicts[v["id"]] = v
    out = []
    for item in items:
        v = verdicts.get(item["id"], {})
        shown = {near.rsplit("<", 1)[-1].rstrip(">") for near in item["nearest_records"]}
        same = v.get("same_as")
        out.append(
            {
                **item,
                "verdict": v.get("verdict"),
                "kind": v.get("kind") if v.get("kind") in KINDS and v.get("verdict") == "entity" else None,
                "canonical": v.get("canonical") or item["name"],
                "same_as_record": v.get("same_as_record") if v.get("same_as_record") in shown else None,
                "same_as": same if isinstance(same, int) and 0 <= same < item["id"] else None,
            }
        )
    return out

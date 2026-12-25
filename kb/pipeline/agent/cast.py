"""The cast of a paper: the systems whose measured results it reports, listed once for the paper.

A table reading says which label of a row is its subject, one table at a time. Whether that label
is a system at all (and not a data set, a setting or a header word) is a fact about the paper, not
about one table: the same few systems are measured throughout. So one list is made per paper and
every value is held against it (`applied`).

Two sessions make the list. One starts from the labels the table readings took as subjects and
keeps, merges or removes them: it holds the plain baselines a table compares with (CNN, SVM), which
a reader of the text leaves out. The other reads the paper with every extracted label as a hint: it
holds the systems that are named only in text and figures. The cast is both lists joined.

The prompt names no field of science: it asks what was evaluated, of any paper that reports
measurements.
"""

from __future__ import annotations

import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from kb.pipeline.agent import elsewhere
from kb.pipeline.agent.blocks import READING, squash
from kb.pipeline.agent.harness import Runner, Task
from kb.pipeline.agent.tools import Transcript, workspace_tools
from kb.pipeline.agent.workspace import Workspace
from kb.pipeline.contracts import Cast, DataSource, Extraction, Member

PROMPT = Path(__file__).with_name("cast.md")
HINTED = (
    "\nLabels printed in the paper's tables and figures are listed below to help you not miss a "
    "system; many of them are not systems.\n"
)
SEEDED = (
    "\nThe list below holds the labels that a reading of the paper's result tables took as the "
    "subject of a row or column: the thing each result was measured on. Start from that list. Every "
    "label on it is a member unless the paper shows it is not a system; a plain or generic name (a "
    "standard classifier or baseline the paper ran) is still a member when the paper reports results "
    "for it. Merge labels that are spellings of one system into one member with the others under "
    "printed. Leave a label out only when it is a dataset, task, metric, setting, group of samples "
    "or heading, and then call not_a_system with the label and a short reason. Add any system with "
    "reported results that the list misses.\n"
)
NUDGE = "You stopped before listing the cast. Call member for each system."
MAX_LABELS = 150
LABEL_CHARS = (2, 80)
PART = 4  # a spelling this long, found inside a label, names its member ("DeepDTA (Öztürk et al., 2018)")

MEMBER_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "printed": {"type": "array", "items": {"type": "string"}},
        "own": {"type": "boolean"},
        "what": {"type": "string"},
        "citation": {"type": "string"},
        "variant_of": {"type": "string"},
        "evidence": {"type": "string"},
    },
    "required": ["name", "own", "what"],
}
REMOVED_SCHEMA = {
    "type": "object",
    "properties": {"label": {"type": "string"}, "reason": {"type": "string"}},
    "required": ["label", "reason"],
}


DATA_PROMPT = Path(__file__).with_name("data.md")
DATA_HINTED = (
    "\nThe list below holds what a reading of the paper's result tables took as the conditions of "
    "a result (the dataset, task, split or setting it was measured under), most used first. Many "
    "are settings or strata and not data; use it to not miss an entry and to collect spellings.\n"
)
DATA_NUDGE = "You stopped before listing the data. Call data for each benchmark, dataset or named part."
DATA_KINDS = ("benchmark", "dataset", "part")
DATA_SCHEMA = {
    "type": "object",
    "properties": {
        "name": {"type": "string"},
        "printed": {"type": "array", "items": {"type": "string"}},
        "kind": {"type": "string", "enum": list(DATA_KINDS)},
        "part_of": {"type": "string"},
        "split": {"type": "boolean"},
        "version": {"type": "string"},
        "own": {"type": "boolean"},
        "what": {"type": "string"},
        "citation": {"type": "string"},
        "evidence": {"type": "string"},
    },
    "required": ["name", "kind", "what"],
}


def listed(labels: list[str]) -> list[str]:
    """Distinct labels of a length a name can have, most used first."""
    counted = Counter(x.strip() for x in labels if LABEL_CHARS[0] <= len(x.strip()) <= LABEL_CHARS[1])
    return [label for label, _ in counted.most_common(MAX_LABELS)]


def hints(extraction: Extraction) -> list[str]:
    """Every label the extractor read with a value."""
    return listed([str(x) for r in extraction.records for x in [*r.labels, r.system or ""]])


def subjects(extraction: Extraction) -> list[str]:
    """The labels the table readings took as subjects (kb/pipeline/readings.py, `applied`)."""
    return listed([r.system or "" for r in extraction.records if (r.model_extra or {}).get("reading")])


def conditions(extraction: Extraction) -> list[str]:
    """What the table readings took as the conditions of a result, most used first."""
    return listed(
        [
            str(c)
            for r in extraction.records
            for c in ((r.model_extra or {}).get("reading") or {}).get("conditions") or []
        ]
    )


def data_task(title: str, hinted: list[str], space: Workspace) -> Task:
    """One session that lists the data a paper reports results on. Its answers are
    {"kind": "data", "data": a DataSource as a dict}, one per name."""
    from claude_agent_sdk import tool

    answers: list[dict] = []
    transcript = Transcript()

    @tool("data", "Add one benchmark, dataset or named part of one.", DATA_SCHEMA)
    async def data(args: dict) -> dict:
        name, kind = str(args.get("name") or "").strip(), str(args.get("kind") or "").strip()
        if not name or kind not in DATA_KINDS:
            refusal = f"Refused: an entry needs a name and a kind out of {', '.join(DATA_KINDS)}."
            transcript.add("data", args, refusal)
            return {"content": [{"type": "text", "text": refusal}]}
        made = DataSource(
            name=name,
            printed=[str(x).strip() for x in args.get("printed") or [] if str(x).strip()],
            kind=kind,
            part_of=str(args.get("part_of") or "").strip(),
            split=bool(args.get("split")) and kind == "part",
            version=str(args.get("version") or "").strip(),
            own=bool(args.get("own")),
            what=str(args.get("what") or ""),
            citation=str(args.get("citation") or ""),
            evidence=str(args.get("evidence") or ""),
        )
        answers[:] = [a for a in answers if a["data"]["name"] != name]
        answers.append({"kind": "data", "data": made.model_dump()})
        transcript.add("data", args, "Recorded.")
        return {"content": [{"type": "text", "text": "Recorded."}]}

    reading = [t for t in workspace_tools(space, [], [], "", [], transcript=transcript) if t.name in READING]
    return Task(
        DATA_PROMPT.read_text() + (DATA_HINTED if hinted else ""),
        "\n".join([f"Paper: {title}", "", *hinted]),
        [*reading, data],
        answers,
        {"workspace": space.key()},
        DATA_NUDGE,
        [],
        transcript,
        answer_tool="data",
        nudge_tools=[t.name for t in reading],
    )


def task(
    title: str, labels: list[str], space: Workspace, seeded: bool, seen: tuple[elsewhere.Seen, str] | None = None
) -> Task:
    """One session that lists the cast. Its answers are {"kind": "member", "member": a Member as a
    dict}, one per name (a second call under a name replaces the first), and for a seeded session
    {"kind": "removed", "label", "reason"}."""
    from claude_agent_sdk import tool

    answers: list[dict] = []
    transcript = Transcript()

    def said(text: str) -> dict:
        return {"content": [{"type": "text", "text": text}]}

    @tool("member", "Add one system to the cast.", MEMBER_SCHEMA)
    async def member(args: dict) -> dict:
        name = str(args.get("name") or "").strip()
        if not name:
            transcript.add("member", args, "Refused: a member needs a name.")
            return said("Refused: a member needs a name.")
        made = Member(
            name=name,
            printed=[str(x).strip() for x in args.get("printed") or [] if str(x).strip()],
            own=bool(args.get("own")),
            what=str(args.get("what") or ""),
            citation=str(args.get("citation") or ""),
            variant_of=str(args.get("variant_of") or ""),
            evidence=str(args.get("evidence") or ""),
        )
        answers[:] = [a for a in answers if not (a["kind"] == "member" and a["member"]["name"] == name)]
        answers.append({"kind": "member", "member": made.model_dump()})
        transcript.add("member", args, "Recorded.")
        return said("Recorded.")

    @tool("not_a_system", "Say that a label of the list is not a system, and why.", REMOVED_SCHEMA)
    async def removed(args: dict) -> dict:
        answers.append({"kind": "removed", "label": str(args.get("label") or ""), "reason": str(args.get("reason"))})
        transcript.add("not_a_system", args, "Recorded.")
        return said("Recorded.")

    reading = [t for t in workspace_tools(space, [], [], "", [], transcript=transcript) if t.name in READING]
    if seen:  # what other papers' readings made of a name (PIPELINE_ELSEWHERE), this paper left out
        reading.append(elsewhere.lookup(*seen, transcript))
    return Task(
        PROMPT.read_text() + (SEEDED if seeded else HINTED) + (elsewhere.PROMPT if seen else ""),
        "\n".join([f"Paper: {title}", "", *labels, *(["", *elsewhere.told(*seen, labels)] if seen else [])]).rstrip(),
        [*reading, member, *([removed] if seeded else [])],
        answers,
        {"workspace": space.key(), **({"elsewhere": seen[0].key()} if seen else {})},
        NUDGE,
        [],
        transcript,
        answer_tool="member",
        nudge_tools=[t.name for t in reading] + (["not_a_system"] if seeded else []),
    )


def joined(lists: list[list[Member]]) -> list[Member]:
    """One cast from several: members that share a spelling are one, under the first one's name."""
    out: list[Member] = []
    at: dict[str, int] = {}
    for member in (m for members in lists for m in members):
        keys = [k for k in (squash(x) for x in [member.name, *member.printed]) if k]
        place = next((at[k] for k in keys if k in at), None)
        if place is None:
            place = len(out)
            out.append(member)
        else:
            known = out[place]
            more = [x for x in [member.name, *member.printed] if squash(x) not in {squash(known.name)}]
            printed = list(dict.fromkeys([*known.printed, *more]))
            out[place] = known.model_copy(
                update={
                    "printed": printed,
                    "what": known.what or member.what,
                    "citation": known.citation or member.citation,
                    "variant_of": known.variant_of or member.variant_of,
                    "evidence": known.evidence or member.evidence,
                }
            )
        for k in keys:
            at.setdefault(k, place)
    return out


def cast_of(
    work_id: str, title: str, extraction: Extraction, space: Workspace, runner: Runner, caster: str, data: bool = False,
    seen: elsewhere.Seen | None = None,
) -> Cast:  # fmt: skip
    """The paper's cast: the session seeded with the readings' subjects (when a table was read) and
    the one that reads the paper with every label as a hint, joined. `extraction` is the extraction
    as the table readings have it. With `data`, one more session lists the data the results were
    measured on. With `seen`, the sessions that list systems may look a name up in other papers' readings."""
    asked: list[tuple[list[str], bool | None]] = [(seed, True) for seed in [subjects(extraction)] if seed]
    asked += [(hints(extraction), False), *([(conditions(extraction), None)] if data else [])]

    def one(ask: tuple[list[str], bool | None]) -> dict[str, Any]:
        if ask[1] is None:
            return runner.run(data_task(title, ask[0], space))
        return runner.run(task(title, ask[0], space, ask[1], (seen, work_id) if seen else None))

    with ThreadPoolExecutor(max_workers=len(asked)) as pool:
        records = list(pool.map(one, asked))
    sources = [DataSource.model_validate(a["data"]) for r in records for a in r["answers"] if a["kind"] == "data"]
    members = [[Member.model_validate(a["member"]) for a in r["answers"] if a["kind"] == "member"] for r in records]
    removed = {a["label"]: a["reason"] for r in records for a in r["answers"] if a["kind"] == "removed"}
    cast = joined(members)
    names = Names(cast)
    return Cast(
        work_id=work_id,
        caster=caster,
        members=cast,
        # a label one session removed and the other listed is a member
        not_systems={label: why for label, why in removed.items() if not names.exact(label)},
        data=sources,
        stops=[str(r["stop"]) for r in records if r.get("stop") not in (None, "", "success")],
    )


# ------------------------------------------------------------------------------------------- applying


class Names:
    """The spellings of a cast, to hold a label against."""

    def __init__(self, members: list[Member]):
        self.by: dict[str, str] = {}
        for member in members:
            for spelled in [member.name, *member.printed]:
                if key := squash(spelled):
                    self.by.setdefault(key, member.name)
        self.parts = sorted((k for k in self.by if len(k) >= PART), key=len, reverse=True)

    def exact(self, label: str) -> str | None:
        """The member a label is a spelling of."""
        return self.by.get(squash(label))

    def held(self, label: str) -> str | None:
        """The member a label names: it is one of the member's spellings, or holds one (the longest)."""
        key = squash(label)
        if key in self.by:
            return self.by[key]
        return next((self.by[part] for part in self.parts if part in key), None)


def applied(extraction: Extraction, cast: Cast) -> Extraction:
    """The extraction with each value held against the cast, noted under `cast`.

    A value a table reading gave a subject that holds no member, while another of its labels (not
    the quantity) names one: that label is the system, and the reading's subject stays among the labels
    ("Cross-validation" read as the subject of a row whose first cell is "ProtT5-BFD"). A value
    none of whose labels holds a member is marked `outside`: nothing is done with it, the mark
    says its system is not one the paper is known to evaluate (a data set, a file name, a tick)."""
    if not cast.members:
        return extraction
    names = Names(cast.members)
    out = []
    for record in extraction.records:
        labels = [str(x) for x in record.labels]
        system = (record.system or "").strip()
        # the value's labels that are a member's name as printed: they name a system and nothing else
        # (not the label given as the quantity, even when it is spelled like a member)
        measured = (record.metric or "").strip()
        printed = [x for x in dict.fromkeys([system, *labels]) if x.strip() not in ("", measured) and names.exact(x)]
        if printed:
            record = record.model_copy(update={"cast": {"held": printed}})
        if names.held(system) or (not system and any(names.held(x) for x in labels)):
            out.append(record)
            continue
        quantity = (record.metric or "").strip()
        other = next((x for x in labels if x.strip() not in (system, quantity) and names.held(x)), None)
        if other and (record.model_extra or {}).get("reading"):
            rest = [x for x in labels if x != other]
            # a label that holds a member's name among other words is written as the member
            # ("saliva reads from three individuals, classified by Kraken" is Kraken)
            named = other.strip() if names.exact(other) else names.held(other)
            update: dict[str, Any] = {"system": named, "labels": [other, *rest]}
            if "row_labels" in (record.model_extra or {}):
                rows = [x for x in record.model_extra["row_labels"] if x != other]
                update["row_labels"] = [other, *rows]
            note = {"member": names.held(other), "was": system, **({"held": printed} if printed else {})}
            out.append(record.model_copy(update={**update, "cast": note}))
        elif any(names.held(x) for x in labels):
            out.append(record)
        else:
            out.append(record.model_copy(update={"cast": {"outside": True}}))
    return extraction.model_copy(update={"records": out})


def words(text: str) -> list[str]:
    """The words and numbers of a text, lower case."""
    return re.findall(r"[a-z0-9]+", text.casefold())


class DataNames:
    """The spellings of the data list, to hold a text against. A text names an entry when it is one
    of its spellings, or when a spelling of at least `PART` characters stands in it as whole words
    ("Davis" in "Davis dataset, fold 2"; "MMLU" not in "MMMLU"). The longest spelling wins."""

    def __init__(self, data: list[DataSource]):
        self.by: dict[str, str] = {}
        spelled: dict[tuple[str, ...], str] = {}
        for entry in data:
            for text in [entry.name, *entry.printed]:
                if key := squash(text):
                    self.by.setdefault(key, entry.name)
                    if len(key) >= PART:
                        spelled.setdefault(tuple(words(text)), entry.name)
        self.parts = sorted(spelled.items(), key=lambda kv: -len("".join(kv[0])))

    def all_held(self, text: str) -> list[str]:
        """Every entry a text names, the whole text's own first, then by the longest spelling."""
        if (key := squash(text)) in self.by:
            return [self.by[key]]
        inside = words(text)
        found = []
        for part, name in self.parts:
            size = len(part)
            if any(tuple(inside[i : i + size]) == part for i in range(len(inside) - size + 1)):
                found.append(name)
        return list(dict.fromkeys(found))

    def held(self, text: str) -> str | None:
        return next(iter(self.all_held(text)), None)


def measured_on(extraction: Extraction, cast: Cast) -> dict[str, list[str]]:
    """The data each value was measured on, by the cast's list: {pred_id: names}. A value is held
    by the nearest thing that states its data, and by that alone: the conditions its table reading
    gave it and its labels (not the one that names its system); failing those the name of its table
    and file; failing those its caption, when the caption names one entry only (a caption that
    names two says nothing of one row). A part comes before the entry it belongs to, which is
    added after it."""
    if not cast.data:
        return {}
    names = DataNames(cast.data)
    parent = {d.name: d.part_of for d in cast.data if d.part_of}

    def whole(held: list[str]) -> list[str]:
        above = [names.held(parent[x]) or parent[x] for x in held if x in parent]
        return list(dict.fromkeys([*held, *above]))

    out: dict[str, list[str]] = {}
    for record in extraction.records:
        more = record.model_extra or {}
        said = (more.get("reading") or {}).get("conditions") or []
        system = (record.system or "").strip()
        stated = [str(x) for x in [*said, *record.labels] if str(x).strip() != system]
        placed = [str(x) for x in (record.table_ref, record.file) if x]
        captions = [str(more[k]) for k in ("caption", "figure_caption", "context") if more.get(k)]
        for texts, alone in ((stated, False), (placed, False), (captions, True)):
            if alone:
                every = list(dict.fromkeys(x for text in texts for x in names.all_held(text)))
                above = {names.held(parent[x]) or parent[x] for x in every if x in parent}
                leaves = [x for x in every if x not in above]
                held = whole(leaves) if len(leaves) == 1 else []
            else:
                held = whole(list(dict.fromkeys(x for text in texts if (x := names.held(text)))))
            if held:
                out[record.pred_id] = held
                break
    return out

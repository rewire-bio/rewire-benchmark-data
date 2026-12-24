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

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from kb.pipeline.agent.blocks import READING, squash
from kb.pipeline.agent.harness import Runner, Task
from kb.pipeline.agent.tools import Transcript, workspace_tools
from kb.pipeline.agent.workspace import Workspace
from kb.pipeline.contracts import Cast, Extraction, Member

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


def task(title: str, labels: list[str], space: Workspace, seeded: bool) -> Task:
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
    return Task(
        PROMPT.read_text() + (SEEDED if seeded else HINTED),
        "\n".join([f"Paper: {title}", "", *labels]),
        [*reading, member, *([removed] if seeded else [])],
        answers,
        {"workspace": space.key()},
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


def cast_of(work_id: str, title: str, extraction: Extraction, space: Workspace, runner: Runner, caster: str) -> Cast:
    """The paper's cast: the session seeded with the readings' subjects (when a table was read) and
    the one that reads the paper with every label as a hint, joined. `extraction` is the extraction
    as the table readings have it."""
    asked = [(seed, True) for seed in [subjects(extraction)] if seed] + [(hints(extraction), False)]

    def one(ask: tuple[list[str], bool]) -> dict[str, Any]:
        return runner.run(task(title, ask[0], space, ask[1]))

    with ThreadPoolExecutor(max_workers=len(asked)) as pool:
        records = list(pool.map(one, asked))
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
            out.append(record.model_copy(update={**update, "cast": {"member": names.held(other), "was": system}}))
        elif any(names.held(x) for x in labels):
            out.append(record)
        else:
            out.append(record.model_copy(update={"cast": {"outside": True}}))
    return extraction.model_copy(update={"records": out})

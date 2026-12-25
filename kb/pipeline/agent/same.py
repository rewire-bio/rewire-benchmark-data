"""Which names of a database denote the same thing, said by one session for a person to check.

The database joins the spellings of a name that differ only in case, spaces and punctuation. This
joins the ones spelling cannot: a formula and its abbreviation, a long form and a short one. The
session is shown every name of each kind of entity with how many papers and rows print it, and the
short forms the papers define. Its groups are proposals: `pipeline curate` writes them to a file a
person can edit, and the database is built from that file.
"""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from kb.pipeline.agent.harness import Runner, Task
from kb.pipeline.agent.tools import Transcript

PROMPT = Path(__file__).with_name("same.md")
NUDGE = "You stopped before answering. Call same for each group of names that denote one thing, then done."
NAMES = 300  # names shown of one kind, the most printed first
SAME_ARGS = {
    "type": "object",
    "properties": {
        "kind": {"type": "string"},
        "names": {"type": "array", "items": {"type": "string"}},
        "why": {"type": "string"},
    },
    "required": ["kind", "names", "why"],
}
DONE_ARGS = {"type": "object", "properties": {}}

Kinds = dict[str, list[dict[str, Any]]]


def shown(kinds: Kinds, defined: list[tuple[str, str]]) -> str:
    """What the session reads: each kind's names, then the short forms the papers define."""
    lines: list[str] = []
    for kind, names in sorted(kinds.items()):
        lines += [f"## Kind: {kind}", ""]
        lines += [f"- {n['name']} ({n['papers']} papers, {n['rows']} rows)" for n in names[:NAMES]]
        lines.append("")
    if defined:
        lines += ["## The papers define", ""]
        lines += [f"- {short}: {long}" for short, long in defined]
    return "\n".join(lines)


def group_of(args: dict, kinds: Kinds, taken: set[tuple[str, str]]) -> dict[str, Any] | str:
    """The group a call gives, or why it is refused."""
    kind, names = str(args.get("kind", "")), args.get("names")
    if kind not in kinds:
        return f"no kind {kind!r}; the kinds are {', '.join(sorted(kinds))}"
    if not isinstance(names, list):
        return "names is a list of the names as listed"
    listed = {n["name"] for n in kinds[kind][:NAMES]}
    names = list(dict.fromkeys(str(n) for n in names))
    unknown = [n for n in names if n not in listed]
    if unknown:
        return f"not listed under {kind}: {', '.join(unknown)}"
    if len(names) < 2:
        return "a group is two or more different names"
    again = [n for n in names if (kind, n) in taken]
    if again:
        return f"already in a group: {', '.join(again)}"
    return {"kind": kind, "names": names, "why": " ".join(str(args.get("why", "")).split())}


def task(kinds: Kinds, defined: list[tuple[str, str]]) -> Task:
    """The session. Its answers are the groups, {"kind", "names", "why"}, and one {"done": True}."""
    from claude_agent_sdk import tool

    answers: list[dict] = []
    transcript = Transcript()
    taken: set[tuple[str, str]] = set()

    @tool("same", "Say that two or more names of one kind denote the same thing.", SAME_ARGS)
    async def same(args: dict) -> dict:
        made = group_of(args, kinds, taken)
        if isinstance(made, str):
            text = f"Refused: {made}"
        else:
            taken.update((made["kind"], n) for n in made["names"])
            answers.append(made)
            text = "Recorded."
        transcript.add("same", args, text)
        return {"content": [{"type": "text", "text": text}]}

    @tool("done", "Say that every kind has been gone through.", DONE_ARGS)
    async def done(args: dict) -> dict:
        answers.append({"done": True})
        transcript.add("done", args, "Recorded.")
        return {"content": [{"type": "text", "text": "Recorded."}]}

    prompt = shown(kinds, defined)
    key = hashlib.sha256(prompt.encode()).hexdigest()
    return Task(PROMPT.read_text(), prompt, [same, done], answers, {"names": key}, NUDGE, [], transcript,
                answer_tool="done", nudge_tools=["same"])  # fmt: skip


def groups(kinds: Kinds, defined: list[tuple[str, str]], runner: Runner) -> list[dict[str, Any]]:
    """The groups of names that denote one thing; none when no kind has two names."""
    if not any(len(names) > 1 for names in kinds.values()):
        return []
    answers: list[Any] = runner.run(task(kinds, defined))["answers"]
    return [a for a in answers if "names" in a]

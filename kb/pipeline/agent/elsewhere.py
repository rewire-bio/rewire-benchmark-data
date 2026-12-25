"""What other papers' runs made of a name: a lookup for the session that lists a paper's cast.

A paper is read alone, so each session decides afresh whether "ESM-2" is a system and whether
"Davis" is a dataset. The stored outputs of the papers already run hold those decisions: each
cast's members and refused labels with reasons, the data it listed, and the store record the link
stage chose for a name. `PIPELINE_ELSEWHERE=<root>` names the root whose outputs are read (what
`pipeline serve` serves); unset, nothing changes. The paper being read is always left out, so a
paper never sees its own earlier run.

What comes back is evidence, not a ruling: a label can be a system in one paper and a data set in
another, and the paper in hand decides.
"""

from __future__ import annotations

import hashlib
import os
from collections import Counter, defaultdict
from collections.abc import Iterable
from functools import cache
from pathlib import Path
from typing import Any

from kb.pipeline.agent.blocks import squash
from kb.pipeline.agent.tools import Transcript

ENV = "PIPELINE_ELSEWHERE"
TOOL = "seen_elsewhere"
SHOWN = 4  # readings shown per name, most papers first
PROMPT = (
    "\n\nOther papers have been read before this one. seen_elsewhere(name) says what their readings made of a "
    "name: listed as a system, refused as one and why, listed as data, or linked to a record of the store. "
    "Look up a name you are unsure of. It is evidence, not a ruling: the same word can be a system in one "
    "paper and a data set in another, and this paper's own words decide."
)

# (work id, stage, payload) of the stored outputs read
Outputs = Iterable[tuple[str, str, dict[str, Any]]]


def root(environ: dict[str, str] | None = None) -> Path | None:
    value = ((os.environ if environ is None else environ).get(ENV) or "").strip()
    return Path(value) if value else None


def setting(environ: dict[str, str] | None = None) -> dict[str, Any]:
    """What a stage that offers the lookup carries in its version."""
    return {"elsewhere": True} if root(environ) else {}


class Seen:
    """Every name the stored outputs hold a decision on, by paper."""

    def __init__(self, outputs: Outputs):
        # squashed name -> (paper, what it was taken for, the name as printed, a note)
        self.by_name: dict[str, set[tuple[str, str, str, str]]] = defaultdict(set)
        for work, stage, payload in outputs:
            for kind, name, note in read(stage, payload):
                if squash(name):
                    self.by_name[squash(name)].add((work, kind, " ".join(name.split()), " ".join(note.split())[:160]))

    def key(self) -> str:
        """Changes when the decisions held change, so a session asked with other evidence is another session."""
        lines = sorted(f"{name}\t{entry}" for name, entries in self.by_name.items() for entry in entries)
        return hashlib.sha256("\n".join(lines).encode()).hexdigest()[:12]

    def look(self, name: str, but: str) -> list[str]:
        """What papers other than `but` made of `name`, one line per reading, most papers first."""
        found = [e for e in self.by_name.get(squash(name), ()) if e[0] != but]
        if not found:
            return [f"No other paper's reading holds {name!r}."]
        papers: dict[str, set[str]] = defaultdict(set)
        notes: dict[str, Counter[str]] = defaultdict(Counter)
        for work, kind, _, note in found:
            papers[kind].add(work)
            notes[kind][note] += bool(note)
        lines = []
        for kind in sorted(papers, key=lambda k: (-len(papers[k]), k))[:SHOWN]:
            said = [note for note, n in notes[kind].most_common(2) if n]
            n = len(papers[kind])
            lines.append(f"{kind} in {n} other paper{'s' if n > 1 else ''}" + (": " + "; ".join(said) if said else ""))
        return lines


def read(stage: str, payload: dict[str, Any]) -> Iterable[tuple[str, str, str]]:
    """(what the name was taken for, the name, a note) for each decision one stored output holds."""
    if stage == "cast":
        for member in payload.get("members") or []:
            for name in [member.get("name") or "", *(member.get("printed") or [])]:
                yield "listed as a system", name, member.get("what") or ""
        for label, why in (payload.get("not_systems") or {}).items():
            yield "refused as a system", label, why or ""
        for data in payload.get("data") or []:
            for name in [data.get("name") or "", *(data.get("printed") or [])]:
                yield f"listed as data ({data.get('kind') or 'dataset'})", name, data.get("what") or ""
    if stage == "link":
        for decision in payload.get("decisions") or []:
            if decision.get("system"):
                for label in decision.get("labels") or []:
                    if squash(label) == squash(decision.get("named") or label):
                        yield "linked to a system record of the store", label, str(decision["system"])


@cache
def stored(path: Path) -> Seen:  # pragma: no cover - reads a real root of stored outputs
    from kb.pipeline.serve import Derived

    derived = Derived(path, text=False)
    listing = derived.listing()
    return Seen(
        (work, stage, env.payload)
        for stage in ("cast", "link")
        for work in sorted(listing.get(stage, {}))
        for env in derived.outputs(work, stage)
    )


def lookup(seen: Seen, but: str, transcript: Transcript) -> Any:
    """The session tool over `seen`, for the paper `but`."""
    from claude_agent_sdk import tool

    @tool(
        TOOL,
        "What other papers' readings made of a name: a system, not a system and why, data, a record.",
        {"name": str},
    )
    async def seen_elsewhere(args: dict) -> dict:
        text = "\n".join(seen.look(str(args.get("name") or ""), but))
        transcript.add(TOOL, args, text)
        return {"content": [{"type": "text", "text": text}]}

    return seen_elsewhere

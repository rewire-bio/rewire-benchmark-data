"""What other papers' runs made of a name: a lookup for the session that lists a paper's cast.

A paper is read alone, so each session decides afresh whether "ESM-2" is a system and whether
"Davis" is a dataset. The stored outputs of the papers already run hold those decisions: each
cast's members and refused labels with reasons, the data it listed, and the store record the link
stage chose for a name. `PIPELINE_ELSEWHERE=<root>` names the root whose outputs are read; unset,
nothing changes. They are read through the one read API (kb/pipeline/api.py `operations`), the same
operations `pipeline serve` gives as tools: `search` for the name, `output` for the reason a label
was refused. The paper being read is always left out, so a paper never sees its own earlier run.

What comes back is evidence, not a ruling: a label can be a system in one paper and a data set in
another, and the paper in hand decides.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Callable
from functools import cache
from pathlib import Path
from typing import Any

from kb.pipeline.agent.blocks import squash
from kb.pipeline.agent.tools import Transcript

ENV = "PIPELINE_ELSEWHERE"
TOOL = "seen_elsewhere"
SHOWN = 4  # readings shown per name, most papers first
FOUND = 50  # names asked of one search
TOLD = 40  # labels whose readings elsewhere are handed over with the labels
HEADING = (
    "What other papers' readings made of some of these labels (evidence, not a ruling: this paper's own words "
    "decide, and another paper's reading can be wrong):"
)
PROMPT = (
    "\n\nOther papers have been read before this one. seen_elsewhere(name) says what their readings made of a "
    "name: listed as a system, refused as one and why, listed as data, or written as a record. "
    "Look up a name you are unsure of. It is evidence, not a ruling: the same word can be a system in one "
    "paper and a data set in another, and this paper's own words decide."
)
# What a name's kind in a stage's output (kb/pipeline/serve.py NAMES) says the paper took it for.
STAGES = ("cast", "link", "records")
REFUSED = "not a system"
TAKEN = {
    ("cast", "system"): "listed as a system",
    ("cast", REFUSED): "refused as a system",
    ("link", "named system"): "named as a system where results were linked",
}

Operations = dict[str, Callable[..., dict[str, Any]]]


def root(environ: dict[str, str] | None = None) -> Path | None:
    value = ((os.environ if environ is None else environ).get(ENV) or "").strip()
    return Path(value) if value else None


def setting(environ: dict[str, str] | None = None) -> dict[str, Any]:
    """What a stage that offers the lookup carries in its version."""
    return {"elsewhere": True} if root(environ) else {}


def taken(stage: str, kind: str) -> str:
    if stage == "cast":
        return TAKEN.get((stage, kind)) or f"listed as data ({kind})"
    return TAKEN.get((stage, kind)) or (f"written as a {kind} record" if stage == "records" else "")


class Seen:
    """What the stored outputs of a root hold on a name, asked of the read API."""

    def __init__(self, operations: Operations):
        self.operations = operations

    def key(self) -> str:
        """Changes when the outputs read change, so a session asked with other evidence is another session."""
        stages = [s for s in self.operations["overview"]()["stages"] if s["stage"] in STAGES]
        return hashlib.sha256(json.dumps(stages, sort_keys=True).encode()).hexdigest()[:12]

    def why(self, work: str, name: str) -> str:
        """The reason one paper's cast gave for refusing a label."""
        refused = self.operations["output"](work, "cast", "/not_systems").get("value") or {}
        return next(
            (" ".join(str(why).split())[:160] for label, why in refused.items() if squash(label) == squash(name)), ""
        )

    def look(self, name: str, but: str) -> list[str]:
        """What papers other than `but` made of `name`, one line per reading, most papers first."""
        papers: dict[str, set[str]] = {}
        for stage in STAGES if squash(name) else ():
            for entry in self.operations["search"](name, stage, FOUND)["names"]:
                what = taken(stage, entry["kind"])
                if what and squash(entry["name"]) == squash(name):
                    papers.setdefault(what, set()).update(w for w in entry["work_ids"] if w != but)
        lines = []
        for what in sorted((w for w in papers if papers[w]), key=lambda w: (-len(papers[w]), w))[:SHOWN]:
            n = len(papers[what])
            why = self.why(min(papers[what]), name) if what == TAKEN["cast", REFUSED] else ""
            lines.append(f"{what} in {n} other paper{'s' if n > 1 else ''}" + (f": {why}" if why else ""))
        return lines or [f"No other paper's reading holds {name!r}."]


def told(seen: Seen, but: str, labels: list[str]) -> list[str]:
    """What other papers made of the labels a session is given, as lines to hand over with them: the
    sessions seldom ask for themselves (0 calls in 16 sessions when the tool was only offered). Only
    the labels another paper's reading holds, at most `TOLD` of them, in the order given."""
    lines = []
    for label in labels:
        found = seen.look(label, but)
        if not found[0].startswith("No other paper"):
            lines.append(f"- {label}: " + "; ".join(found))
        if len(lines) == TOLD:
            break
    return [HEADING, *lines] if lines else []


@cache
def stored(path: Path) -> Seen:  # pragma: no cover - opens a real root of stored outputs
    from kb.pipeline import api
    from kb.pipeline.serve import Derived

    return Seen(api.operations(Derived(path, text=False), api.Archive(None)))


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

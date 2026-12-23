"""The agent's tools over a paper workspace (agent/workspace.py).

    contents        what the workspace holds: sections, tables, data files, repositories
    find            ranked search over everything, or one kind; each hit is a locator and a snippet
    open            the content at a locator (a table as a numbered grid, code with line numbers)
    rows            the rows of a table or data file that contain some text, with the header row
    look            asks an image model about one PDF page (only when the run has one)
    find_concepts   vocabulary concepts by name
    record          answers, each with the locator and the exact quote that settles it

`record` keeps an answer only if the workspace's evidence check passes: the quote is printed at the
locator and the run opened that locator. "none" answers need no quote. Every call and its output
goes to a Transcript, so a failing run can be read afterwards.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from kb.pipeline.agent.paper import Vision
from kb.pipeline.agent.workspace import Workspace, render_grid

SNIPPET = 160
OUTPUT_KEPT = 2_000
RESULT_CHARS = 6_000  # one tool result, about 2k tokens: a small local model's context fills fast
CUT = "[cut at {n} characters: open with a later start, or use rows or find, to read less at once]"
FULL = (
    "The context is nearly full: no more reading in this session. Call record now with every label you "
    "can settle from what you have opened (none where no concept fits); labels you leave out stay unanswered."
)


PAGE_TABLES = (
    "This paper has no tables as grids: its tables are only in the PDF page text. "
    "Call find with kind page and the table's words, then open the page:N it gives."
)
NONE_FIRST = "search the vocabulary with find_concepts for this label before answering none"


TOKEN_SCALE = 1.3  # tokens() runs 10-40% under Ollama's tokenizer on PDF page text (r4 check)
CALL_COST = 450  # the model's own reasoning and call arguments per tool call, kept in the context (r4)


def tokens(text: str) -> int:
    """About how many model tokens `text` takes: one per mark and one per four letters of a word, so a
    grid of `|` cells counts for what it costs, not for its few characters."""
    return sum(-(-len(m) // 4) for m in re.findall(r"\w+|[^\w\s]", text))


@dataclass
class Transcript:
    events: list[dict] = field(default_factory=list)

    def add(self, tool: str, args: dict, output: str) -> None:
        self.events.append({"tool": tool, "input": args, "output": output[:OUTPUT_KEPT]})

    def used(self, tool: str) -> bool:
        return any(e["tool"] == tool for e in self.events)


def snippet(text: str, query: str) -> str:
    flat = re.sub(r"\s+", " ", text)
    words = [w for w in re.findall(r"\w+", query.lower()) if len(w) > 1]
    at = min((i for w in words if (i := flat.lower().find(w)) >= 0), default=0)
    start = max(0, at - SNIPPET // 3)
    return ("..." if start else "") + flat[start : start + SNIPPET]


def workspace_tools(
    space: Workspace,
    asked: list[str],
    concepts: list[str],
    listing: str,
    answers: list[dict],
    vision: Vision | None = None,
    side: list[float] | None = None,
    transcript: Transcript | None = None,
    budget: int | None = None,
    tweaks: frozenset[str] = frozenset(),
) -> list[Any]:
    """The tools of one agent session. `asked` are the labels the session must answer (numbered from 1).
    `budget` is how many tokens the session may add to the context after its prompt (None: no
    limit): each call costs its result (`tokens` x TOKEN_SCALE) plus CALL_COST for the model's own
    turn. A result that would pass the budget is not given; every tool but record answers FULL
    instead, so the session ends before the model's context overflows. `tweaks` switches on changes
    under trial (metric.TWEAKS)."""
    from claude_agent_sdk import tool

    log = transcript or Transcript()
    paid = side if side is not None else []

    spent = [0]

    def out(name: str, args: dict, lines: list[str]) -> dict:
        text = "\n".join(lines)
        if len(text) > RESULT_CHARS:
            text = text[:RESULT_CHARS] + "\n" + CUT.format(n=RESULT_CHARS)
        if budget is not None:
            cost = CALL_COST + int(tokens(text) * TOKEN_SCALE)
            if name != "record" and spent[0] + cost > budget:
                text, cost = FULL, CALL_COST + tokens(FULL)  # checked before the result is read, so no overshoot
            spent[0] += cost
        log.add(name, args, text)
        return {"content": [{"type": "text", "text": text}]}

    @tool(
        "contents", "What this paper's workspace holds: every section, table, page count, data file and repository.", {}
    )
    async def contents(args: dict) -> dict:
        by_kind: dict[str, list[str]] = {}
        for d in space.docs:
            by_kind.setdefault(d.kind, []).append(d.locator)
        lines = [f"{kind} ({len(locs)}): " + ", ".join(locs[:40]) for kind, locs in sorted(by_kind.items())]
        lines += [
            f"repository: https://github.com/{r.slug} at {r.commit[:10]} ({len(r.tree)} files)" for r in space.repos
        ]
        return out("contents", args, lines or ["The workspace is empty."])

    @tool(
        "find",
        "Search the whole paper workspace (sections, captions, tables, pages, data files, code) with words. "
        "Optional kind: section, caption, table, page, data or code. Returns locators to open.",
        {
            "type": "object",
            "properties": {"query": {"type": "string"}, "kind": {"type": "string"}},
            "required": ["query"],
        },
    )
    async def find(args: dict) -> dict:
        query, kind = str(args.get("query", "")), args.get("kind") or None
        if "page-tables" in tweaks and kind in ("table", "caption") and not any(d.kind == kind for d in space.docs):
            return out("find", args, [PAGE_TABLES])
        hits = space.find(query, kind=kind)
        lines = [f"{d.locator} :: {snippet(d.text, query)}" for d in hits]
        return out("find", args, lines or ["Nothing matches. Try other words, or contents to see what is here."])

    @tool(
        "open",
        "The content at a locator. Tables come as grids with numbered rows and lettered columns; code with line "
        "numbers. Optional start (line, from 0) and lines.",
        {
            "type": "object",
            "properties": {"locator": {"type": "string"}, "start": {"type": "integer"}, "lines": {"type": "integer"}},
            "required": ["locator"],
        },
    )
    async def open_(args: dict) -> dict:
        locator = str(args.get("locator", ""))
        text = space.open(locator, int(args.get("start") or 0), int(args.get("lines") or 200))
        if (
            "page-tables" in tweaks
            and text.startswith("No such locator")
            and not any(d.kind == "table" for d in space.docs)
        ):
            pages = [d.locator for d in space.find(space.bare(locator).split(":", 1)[-1], kind="page", k=3)]
            text = PAGE_TABLES + (" Best pages: " + ", ".join(pages) if pages else "")
        return out("open", args, [text])

    @tool(
        "rows",
        "The rows of a table or data file that contain some text, with the header row. Use it on large data files.",
        {"locator": str, "contains": str},
    )
    async def rows(args: dict) -> dict:
        locator, want = str(args.get("locator", "")), str(args.get("contains", "")).lower()
        doc = space.doc(locator)
        if doc is None or doc.rows is None:
            return out("rows", args, [f"{locator} is not a table or data file."])
        space.opened.add(locator)
        picked = [(n, r) for n, r in enumerate(doc.rows) if n > 0 and any(want in c.lower() for c in r)]
        if not picked:
            return out("rows", args, [f"No row of {locator} contains {args.get('contains', '')}."])
        grid = render_grid([doc.rows[0]] + [r for _, r in picked[:40]]).splitlines()
        # Keep the file's own row numbers, so a row can be cited.
        numbered = grid[:3] + [
            re.sub(r"^\| \d+ \|", f"| {n} |", line) for (n, _), line in zip(picked, grid[3:], strict=False)
        ]
        return out("rows", args, numbered)

    @tool("find_concepts", "Vocabulary concepts whose name or printed names contain the query's words.", {"query": str})
    async def find_concepts(args: dict) -> dict:
        words = re.findall(r"\w+", str(args.get("query", "")).lower())
        hits = [line for line in listing.splitlines() if words and all(w in line.lower() for w in words)]
        return out("find_concepts", args, hits[:15] or ["No concept matches."])

    @tool(
        "look",
        "Ask an image model a question about one PDF page (pages count from 1), for what only the picture shows.",
        {"page": int, "question": str},
    )
    async def look(args: dict) -> dict:
        paper = space.paper
        try:
            number = int(args.get("page"))
        except (TypeError, ValueError):
            number = 0
        if vision is None or paper is None or not 1 <= number <= len(paper.pages):
            return out("look", args, ["No such page."])
        answer, cost = vision.ask(paper.page_png(number), str(args.get("question", "")))
        paid.append(cost)
        space.opened.add(f"page:{number}")
        return out("look", args, [answer])

    schema = {
        "type": "object",
        "required": ["answers"],
        "properties": {
            "answers": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["label", "concept"],
                    "properties": {
                        "label": {"type": "integer"},
                        "concept": {"type": "string"},
                        "locator": {"type": "string"},
                        "quote": {"type": "string"},
                    },
                },
            }
        },
    }

    @tool(
        "record",
        "Record answers: label number, concept number (k12) or none, and for a concept the locator you opened and "
        "the exact words there that settle it. An answer whose quote is not at its locator is refused.",
        schema,
    )
    async def record(args: dict) -> dict:
        kept, refused = 0, []
        for a in args.get("answers") or []:
            label, concept = a.get("label"), str(a.get("concept", "")).strip().lower()
            locator, quote = str(a.get("locator") or ""), str(a.get("quote") or "")
            if not isinstance(label, int) or not 1 <= label <= len(asked):
                refused.append(f"label {label}: no such label")
                continue
            if concept != "none":
                number = concept[1:] if concept.startswith("k") else ""
                if not number.isdigit() or not 1 <= int(number) <= len(concepts):
                    refused.append(f"label {label}: no such concept {concept}")
                    continue
                ok, reason = space.check(locator, quote)
                if not ok and "quote-moves" in tweaks and quote.strip():
                    places = space.where(quote)
                    if places and places[0] in space.opened:
                        locator, ok = places[0], True  # the quote is printed where the run read it
                    elif places:
                        reason = f"the quote is at {places[0]}: open it, then record again"
                if not ok:
                    refused.append(f"label {label}: {reason}")
                    continue
            else:
                if "none-check" in tweaks and not log.used("find_concepts"):
                    refused.append(f"label {label}: {NONE_FIRST}")
                    continue
                locator, quote = "", ""
            answers.append({"label": label, "concept": concept, "locator": locator, "quote": quote})
            kept += 1
        lines = [f"Recorded {kept} answers."]
        if refused:
            lines.append(
                "Refused: " + "; ".join(refused[:20]) + ". Open the place that settles it and quote it exactly."
            )
        return out("record", args, lines)

    made = [contents, find, open_, rows, find_concepts]
    if vision is not None and space.paper is not None and space.paper.pdf is not None:
        made.append(look)
    return [*made, record]

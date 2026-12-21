"""The archival agent as an Agent SDK task: one paper request in, a verified set of files out.

    result = archive(request, runner, web)

The agent sees the request (and the record, when the request is an id) and works through the tools
of workspace.py. It must end with `submit` (accepted only with a verified full text) or `give_up`.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from kb.pipeline.agent.archival import copies
from kb.pipeline.agent.archival.web import Web
from kb.pipeline.agent.archival.workspace import Workspace
from kb.pipeline.agent.harness import Runner, Task

SYSTEM = """You archive one scientific paper: you find the paper, then its full text and its supplementary
files, from open copies only. Code does every download and checks every file: a file is kept only if it
is a real full text (not a landing page or a bot check) and names this paper. You decide where to look.

How to work:
1. If no paper is chosen yet, call find_paper with the title, then choose_paper with the record that is
   the same paper. A preprint and its journal version are the same paper; a correction, a review or a
   different paper with a similar title is not. If none matches, give_up with not_found.
2. choose_paper lists every copy the open services know (c1, c2, ...). Fetch file copies that look like the
   article (fetch c3 article-pdf). Open page copies (open_page c1) and read them: the meta tag
   citation_pdf_url is usually the PDF; fetch it by its URL or its link ref (L5).
3. Prefer the version of record, then an accepted manuscript, then a preprint. Get a PDF; also get the
   JATS XML when one is listed (PMC, Europe PMC, bioRxiv). Some PDF links answer with a "Preparing to
   download" page a script cannot pass (PMC does this); then keep the full-text page itself
   (fetch the page's URL as article-html): a PMC article page holds the whole paper.
4. Supplements: on the article page and the PMC page, fetch every supplementary file of this paper
   (fetch L12 supplement). Do not fetch figures, citations or other papers' files.
5. A page that is a bot check, a login or a paywall cannot be passed: move on to another copy.
6. Finish with submit once you have the full text and the supplements you could reach. If no copy
   gives a full text, give_up with closed (code refuses this while a listed copy is untried). If the
   record is a data or software deposit, not a paper, give_up with not_a_paper.
Rules the tools enforce, so do not waste turns on them:
- Use only URLs the tools have shown you (copy refs, link refs, meta tags). Never build or guess a URL.
- Each URL is fetched or opened once; a second try is refused. A 403, 429, bot check or reCAPTCHA will not
  change: move on.
- find_paper may be called 3 times. Rewording a title does not find new copies of the same paper. For a
  short name or a citation, search with the first author's surname and the year.
- A table, figure, supplement or review of a paper is not the paper.
- When the request is an id, stay on that work. Choosing its preprint adds the preprint's copies; a
  related paper or a dataset's paper is a different work.
- When every copy is tried and nothing passed, give_up with closed at once.
- read_page gives 3 text parts per page. Reading text does not archive anything: fetch files.
- Once a full text is kept, fetch the supplement files a page lists, then submit.
- submit and give_up end the task: every call after them is refused.
Several independent tool calls may go in one turn."""

NUDGE = "You have not finished. Call submit if a full text is kept, otherwise give_up with a verdict and reason."


@dataclass
class Result:
    request: str
    status: str  # archived | closed | not_a_paper | not_found | unfinished
    record: dict[str, Any] | None
    files: list[dict[str, Any]]
    note: str
    actions: int
    calls: list[dict[str, Any]] = field(default_factory=list)
    steps: list[dict[str, Any]] = field(default_factory=list)
    cost_usd: float = 0.0
    turns: int = 0

    def row(self) -> dict[str, Any]:
        return {
            "request": self.request,
            "status": self.status,
            "work_id": (self.record or {}).get("work_id"),
            "record": self.record,
            "files": [{k: v for k, v in f.items() if k != "raw"} for f in self.files],
            "note": self.note,
            "actions": self.actions,
            "turns": self.turns,
            "cost_usd": self.cost_usd,
            "calls": self.calls,
            "steps": self.steps,
        }


def tools(ws: Workspace) -> list[Any]:
    from claude_agent_sdk import tool

    def reply(text: str) -> dict[str, Any]:
        return {"content": [{"type": "text", "text": text}]}

    @tool(
        "find_paper",
        "Search Crossref, OpenAlex, Europe PMC and arXiv for a title; lists records p1, p2, ... For a short name "
        "or a citation, give the first author's surname and the year as well: query then holds only the "
        "distinctive words (a tool or model name).",
        {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "author": {"type": "string", "description": "first author's surname, if known"},
                "year": {"type": "integer", "description": "publication year, if known"},
            },
            "required": ["query"],
        },
    )
    async def find_paper(args: dict[str, Any]) -> dict[str, Any]:
        return reply(
            ws.call(
                "find_paper",
                args,
                lambda: ws.find_paper(
                    str(args.get("query", "")), str(args.get("author") or ""), int(args.get("year") or 0)
                ),
            )
        )

    @tool(
        "choose_paper",
        "Choose the record that is the requested paper (p1, p2, ...); lists its known copies.",
        {"record": str},
    )
    async def choose_paper(args: dict[str, Any]) -> dict[str, Any]:
        return reply(ws.call("choose_paper", args, lambda: ws.choose_paper(str(args.get("record", "")))))

    @tool("list_copies", "The known copies of the chosen paper, what was tried, and what is kept.", {})
    async def list_copies(args: dict[str, Any]) -> dict[str, Any]:
        return reply(ws.call("list_copies", args, lambda: ws.list_copies()))

    @tool(
        "open_page",
        "Open a web page (copy ref c1, link ref L5 or URL): its meta tags, file links and text.",
        {"target": str},
    )
    async def open_page(args: dict[str, Any]) -> dict[str, Any]:
        return reply(ws.call("open_page", args, lambda: ws.open_page(str(args.get("target", "")))))

    @tool(
        "read_page",
        "More of the open page: text part n, or every link from number links_from on.",
        {"part": int, "links_from": int},
    )
    async def read_page(args: dict[str, Any]) -> dict[str, Any]:
        return reply(
            ws.call(
                "read_page", args, lambda: ws.read_page(int(args.get("part") or 0), int(args.get("links_from") or 0))
            )
        )

    @tool(
        "fetch",
        "Download a file (copy ref, link ref or URL) as role article-pdf, article-xml, article-html, "
        "preprint or supplement. Code checks it and keeps it only if it passes.",
        {"target": str, "role": str},
    )
    async def fetch(args: dict[str, Any]) -> dict[str, Any]:
        return reply(ws.call("fetch", args, lambda: ws.fetch(str(args.get("target", "")), str(args.get("role", "")))))

    @tool("submit", "Finish: the kept files are the paper. Refused without a kept full text.", {"note": str})
    async def submit(args: dict[str, Any]) -> dict[str, Any]:
        return reply(ws.call("submit", args, lambda: ws.submit(str(args.get("note", "")))))

    @tool(
        "give_up",
        "Finish without a full text. verdict: closed, not_a_paper or not_found; reason: why.",
        {"verdict": str, "reason": str},
    )
    async def give_up(args: dict[str, Any]) -> dict[str, Any]:
        return reply(
            ws.call("give_up", args, lambda: ws.give_up(str(args.get("verdict", "")), str(args.get("reason", ""))))
        )

    return [find_paper, choose_paper, list_copies, open_page, read_page, fetch, submit, give_up]


def prompt_for(ws: Workspace) -> str:
    lines = [f"Archive this paper: {ws.request}"]
    if ws.rec is None and copies.is_id(ws.request):
        lines.append(
            "The request is an id that no service resolves: it may be cut short or carry junk (a /full or .svg "
            "tail, doubled dashes). Repair it and look it up with find_paper, or give_up with not_found."
        )
    if ws.rec is None and ws.last_search:
        lines.append(
            "Code searched the request and found no record with that exact title. Its searches (one of your "
            "3) found:\n" + ws.last_search + "\nChoose the record that is the requested work (check authors, "
            "year and venue against the request), or search again: the paper's full title, or its distinctive "
            "words with author and year."
        )
    if ws.rec is not None:
        fixed = f" (the id repaired from {ws.rec['repaired_from']})" if ws.rec.get("repaired_from") else ""
        lines.append(
            f"The request is an id, and its record is chosen{fixed}: {ws.rec.get('work_id')}: {ws.rec.get('title')}"
        )
        lines.append(ws.list_copies(count=False))
    return "\n".join(lines)


def archive(
    request: str,
    runner: Runner,
    web: Web,
    max_actions: int = 40,
    system: str = SYSTEM,
    workspace: Workspace | None = None,
    fast: bool = False,
) -> Result:
    """Archive one request. With `fast`, the fixed policy runs first and the model is asked only
    when code alone cannot settle the case; the agent then starts from what code tried."""
    ws = workspace or Workspace(request, web, max_actions=max_actions)
    if fast:
        from kb.pipeline.agent.archival import policy

        decided = policy.attempt(ws, guess=False)
        if decided is not None:
            if decided == "archived":
                ws.submit("code fast path")
            else:
                ws.give_up(decided, "code fast path")
            return finished(ws)
        ws.actions = 0
    if ws.rec is None and (rec := copies.record_for_id(request, web)):
        ws.set_record(rec)
    answers: list[Any] = []  # the harness stores a task only once it holds an answer: _watch fills it
    task = Task(
        system=system,
        prompt=prompt_for(ws),
        tools=tools(ws),
        answers=answers,
        extra={"agent": "archival", "max_actions": max_actions, "fast": fast},
        nudge=NUDGE,
    )
    _watch(ws, answers)
    record = runner.run(task)
    stored = (record.get("answers") or [None])[0] or {}
    if record.get("cached") and stored:
        # A replayed answer: the files are not stored with it, so report what was decided.
        result = Result(
            request,
            stored.get("status", "unfinished"),
            stored.get("record"),
            stored.get("files", []),
            stored.get("note", ""),
            stored.get("actions", 0),
            steps=stored.get("steps", []),
        )
    else:
        result = finished(ws)
    result.calls, result.cost_usd, result.turns = (
        record.get("calls", []),
        record.get("cost_usd", 0.0),
        record.get("turns", 0),
    )
    return result


def finished(ws: Workspace) -> Result:
    """The workspace's outcome as a Result, with the kept files' bytes when it archived."""
    status = (ws.outcome or {}).get("status", "unfinished")
    files = (
        [
            {"role": k.role, "url": k.url, "sha256": k.sha256, "bytes": len(k.raw), "check": k.why, "raw": k.raw}
            for k in ws.kept
        ]
        if status == "archived"
        else []
    )
    return Result(ws.request, status, ws.rec, files, (ws.outcome or {}).get("note", ""), ws.actions, steps=ws.steps)


def _watch(ws: Workspace, answers: list[Any]) -> None:
    """Mirror the workspace's outcome into the task's answers once the agent finishes."""
    for name in ("submit", "give_up"):
        original = getattr(ws, name)

        def wrapped(*args: Any, _original: Any = original, **kw: Any) -> str:
            text = _original(*args, **kw)
            if ws.outcome is not None and not answers:
                answers.append(
                    {
                        **ws.outcome,
                        "record": ws.rec,
                        "actions": ws.actions,
                        "steps": ws.steps,
                        "files": [
                            {"role": k.role, "url": k.url, "sha256": k.sha256, "bytes": len(k.raw)} for k in ws.kept
                        ]
                        if ws.outcome["status"] == "archived"
                        else [],
                    }
                )
            return text

        setattr(ws, name, wrapped)


def dumps(result: Result) -> str:
    return json.dumps(result.row(), ensure_ascii=False)

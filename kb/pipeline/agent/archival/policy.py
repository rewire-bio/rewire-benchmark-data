"""A fixed policy that uses the agent's tools with no model: the baseline every model must beat.

It takes the best title match, fetches every file copy as listed, then opens every page copy and
fetches its `citation_pdf_url`, and takes the supplement links of the pages it opens. It submits
once it has a full text, else gives up. Running it with `--live` also records a tape of the open
copies of every case, so model runs start from the same recorded web.
"""

from __future__ import annotations

from kb.pipeline.agent.archival import pages as page_mod
from kb.pipeline.agent.archival import task as archival_task
from kb.pipeline.agent.archival.copies import cited, is_deposit, is_id, same_title
from kb.pipeline.agent.archival.web import Web
from kb.pipeline.agent.archival.workspace import FULL_TEXT, Workspace


def run(request: str, web: Web, max_actions: int = 40, workspace: Workspace | None = None) -> archival_task.Result:
    ws = workspace or Workspace(request, web, max_actions=max_actions)
    decided = attempt(ws)
    if decided == "archived":
        ws.submit("fixed policy")
    elif decided in ("not_a_paper", "not_found"):
        ws.give_up(decided, "fixed policy")
    else:
        ws.give_up("closed", "fixed policy: no copy passed")
        # Out of actions with copies left: the policy stops there too.
        ws.outcome = ws.outcome or {"status": "closed", "note": "fixed policy: action limit with copies untried"}
    return _result(ws)


def attempt(ws: Workspace, guess: bool = True) -> str | None:
    """Do what code alone can: archived, not_a_paper or not_found when that is plain, else None (the
    workspace then holds what was tried, for the agent to carry on from). With `guess` off, a title
    request whose first search hit does not carry the requested title is left to the agent: a short
    name, a citation, a typo or a cut-off title needs judgement to choose the work."""
    if ws.rec is None:
        found = ws.find_paper(ws.request)
        if "[p1]" not in found:
            return "not_found"
        # An id names its work: only a title request can be vague.
        if not guess and not is_id(ws.request) and not same_title(ws.request, ws.candidates[0].get("title") or ""):
            author, year, words = cited(ws.request)
            if author or year:  # a citation: search by its first author and year too
                found += "\n" + ws.search(words, author, year)
            ws.last_search = found
            return None
        ws.choose_paper("p1")
    rec = ws.rec or {}
    if is_deposit(rec):
        return "not_a_paper"
    for i, c in enumerate(list(ws.copies), 1):
        if c.kind == "file" and c.role != "supplement" and not _have_full(ws):
            ws.fetch(f"c{i}", "preprint" if c.role == "preprint" else c.role)
        elif c.kind == "file" and c.role == "supplement":
            ws.fetch(f"c{i}", "supplement")
    for i, c in enumerate(list(ws.copies), 1):
        if c.kind != "page" or ws.actions >= ws.max_actions:
            continue
        text = ws.open_page(f"c{i}")
        if "is a PDF, not a page" in text and not _have_full(ws):
            ws.fetch(f"c{i}", "article-pdf")  # a page copy that serves the PDF itself
            continue
        page = ws.page
        if page is None or not text.startswith("URL:"):
            continue
        if not _have_full(ws):
            for pdf in page.meta.get("citation_pdf_url", [])[:1]:
                ws.fetch(pdf, "article-pdf")
        if not _have_full(ws):
            # A full-text page (PMC's, a journal's HTML view) is the article when no PDF can be had.
            ws.fetch(page.url, "article-html")
        _supplements(ws, page)
    return "archived" if _have_full(ws) else None


def _have_full(ws: Workspace) -> bool:
    return bool(set(ws.have()) & set(FULL_TEXT))


def _supplements(ws: Workspace, page: page_mod.Page) -> None:
    for link in page.file_links():
        if page_mod.supplement_like(link) and link.href not in ws.tried and ws.actions < ws.max_actions:
            ws.fetch(link.href, "supplement")


def _result(ws: Workspace) -> archival_task.Result:
    result = archival_task.finished(ws)
    for f in result.files:
        f.pop("raw", None)
    return result

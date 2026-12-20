"""A fixed policy that uses the agent's tools with no model: the baseline every model must beat.

It takes the best title match, fetches every file copy as listed, then opens every page copy and
fetches its `citation_pdf_url`, and takes the supplement links of the pages it opens. It submits
once it has a full text, else gives up. Running it with `--live` also records a tape of the open
copies of every case, so model runs start from the same recorded web.
"""

from __future__ import annotations

from kb.pipeline.agent.archival import pages as page_mod
from kb.pipeline.agent.archival import task as archival_task
from kb.pipeline.agent.archival.copies import DEPOSIT_HINT
from kb.pipeline.agent.archival.web import Web
from kb.pipeline.agent.archival.workspace import FULL_TEXT, Workspace


def run(request: str, web: Web, max_actions: int = 40, workspace: Workspace | None = None) -> archival_task.Result:
    ws = workspace or Workspace(request, web, max_actions=max_actions)
    if ws.rec is None:
        found = ws.find_paper(request)
        if "[p1]" not in found:
            ws.give_up("not_found", "no record")
            return _result(ws)
        ws.choose_paper("p1")
    rec = ws.rec or {}
    if DEPOSIT_HINT.search(rec.get("doi") or "") or (rec.get("type") or "") in ("dataset", "software"):
        ws.give_up("not_a_paper", "a data or software deposit")
        return _result(ws)
    for i, c in enumerate(list(ws.copies), 1):
        if c.kind == "file" and c.role != "supplement" and not _have_full(ws):
            ws.fetch(f"c{i}", "preprint" if c.role == "preprint" else c.role)
        elif c.kind == "file" and c.role == "supplement":
            ws.fetch(f"c{i}", "supplement")
    for i, c in enumerate(list(ws.copies), 1):
        if c.kind != "page" or ws.actions >= ws.max_actions:
            continue
        text = ws.open_page(f"c{i}")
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
    if _have_full(ws):
        ws.submit("fixed policy")
    else:
        ws.give_up("closed", "fixed policy: no copy passed")
    return _result(ws)


def _have_full(ws: Workspace) -> bool:
    return bool(set(ws.have()) & set(FULL_TEXT))


def _supplements(ws: Workspace, page: page_mod.Page) -> None:
    for link in page.file_links():
        if page_mod.supplement_like(link) and link.href not in ws.tried and ws.actions < ws.max_actions:
            ws.fetch(link.href, "supplement")


def _result(ws: Workspace) -> archival_task.Result:
    out = ws.outcome or {"status": "unfinished", "note": ""}
    files = (
        [{"role": k.role, "url": k.url, "sha256": k.sha256, "bytes": len(k.raw), "check": k.why} for k in ws.kept]
        if out["status"] == "archived"
        else []
    )
    return archival_task.Result(ws.request, out["status"], ws.rec, files, out.get("note", ""), ws.actions)

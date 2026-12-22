"""The metric agent's workspace built from a paper's normalised store (kb/pipeline/structure).

`Workspace.build` parses the paper's files itself. `space` takes what the structure stage already
read, so the agent sees the same tables and passages as extract and link, PDF tables included when
the run named a table reader, and cites them by the store's own references: `t3` for a table and
`p12-p18` for the passages of one section (one passage a doc cost the agent twice the turns).
The agent's tools, prompt and quote check stay as they are (tools.py), so the
two toolsets can be scored against each other on the gold set (agent-eval, toolset `store`).

Not in a store workspace: the paper's linked code repositories and its PDF pages as text. The page
pictures stay, for the `look` tool, when the article files are given.
"""

from __future__ import annotations

from kb.pipeline.agent.paper import Paper
from kb.pipeline.agent.workspace import Doc, Workspace, render_grid
from kb.pipeline.structure import pdf, store
from kb.pipeline.structure.model import Document

MARKUP = ("article-xml", "article-html")


def document(
    work_id: str, files: list[tuple[str, str, bytes]], reader: pdf.Transcribe | None = None, by: str = ""
) -> Document:
    """The store document of (sha256, role, bytes) files, read as the structure stage reads them: the
    article's PDF is left out when its markup is held."""
    markup = any(role in MARKUP for _, role, _ in files)
    kept = [(sha, role, sha[:12], data) for sha, role, data in files if not (role == "article-pdf" and markup)]
    return store.build(work_id, kept, reader, by)


def space(doc: Document, article: list[tuple[str, bytes]] | None = None) -> Workspace:
    """A workspace whose locators are the store's references. Tables of the article are kind `table`,
    those of other files `data`, and the passages that follow one another under one section heading
    are one `section` doc, named by its first and last passage."""
    roles = {f.sha256: f.role for f in doc.files}
    out = Workspace(paper=Paper.from_files(article) if article else None)
    for t in doc.tables:
        rows = store.grid_of(t)
        head = " ".join(filter(None, [t.label, t.caption]))
        body = "\n".join(filter(None, [head, render_grid(rows), t.footnotes]))
        kind = "table" if roles.get(t.address.file, "").startswith("article-") else "data"
        out.add(Doc(t.id, kind, t.label or t.id, body, rows))
    runs: list[list] = []
    for p in doc.passages:
        if runs and runs[-1][0].section == p.section and runs[-1][0].address.file == p.address.file:
            runs[-1].append(p)
        else:
            runs.append([p])
    for run in runs:
        name = run[0].id if len(run) == 1 else f"{run[0].id}-{run[-1].id}"
        out.add(Doc(name, "section", run[0].section, "\n".join(p.text for p in run)))
    return out

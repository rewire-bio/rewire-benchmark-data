"""The paper workspace: links, tables, data files, a GitHub repository, ranked search and the evidence check."""

from __future__ import annotations

import io
import json

import pytest

from kb.pipeline.agent import workspace as ws
from kb.pipeline.tests.test_agent_paper import make_pdf

JATS = b"""<article><body>
<sec><title>Methods</title><p>We report the enrichment factor (EF) at 1% for each docking method.</p></sec>
<sec><title>Code availability</title><p>Code is at https://github.com/acme/dockbench and data at
https://doi.org/10.5281/zenodo.1234567 and 10.6084/m9.figshare.998877 and doi:10.5061/dryad.abc123.</p></sec>
<table-wrap id="t1"><label>Table 1</label><caption><p>Docking results on DUD-E.</p></caption>
<table><thead><tr><th>Method</th><th>EF1%</th><th>AUROC</th></tr></thead>
<tbody><tr><td>Vina</td><td>12.1</td><td>0.71</td></tr><tr><td>Ours</td><td>25.3</td><td>0.88</td></tr></tbody></table>
<table-wrap-foot><p>EF1%: enrichment factor at 1% of the ranked list.</p></table-wrap-foot></table-wrap>
</body></article>"""


def test_links_found_in_text() -> None:
    found = ws.links(JATS.decode() + " see github.com/acme/dockbench.git and https://zenodo.org/records/7654321 too")
    assert found == {
        "github": ["https://github.com/acme/dockbench"],
        "zenodo": ["1234567", "7654321"],
        "figshare": ["998877"],
        "dryad": ["abc123"],
    }
    assert ws.links("") == {"github": [], "zenodo": [], "figshare": [], "dryad": []}


def test_markup_tables_keep_header_rows_and_footnotes() -> None:
    tables = ws.markup_tables(JATS)
    assert tables == [
        {
            "id": "Table 1",
            "caption": "Docking results on DUD-E.",
            "rows": [["Method", "EF1%", "AUROC"], ["Vina", "12.1", "0.71"], ["Ours", "25.3", "0.88"]],
            "foot": "EF1%: enrichment factor at 1% of the ranked list.",
        }
    ]
    assert ws.markup_tables(b"<broken") == []


def test_grid_rendering_numbers_rows_and_columns() -> None:
    out = ws.render_grid([["Method", "EF1%"], ["Vina", "12.1"], ["Ours", "25|3"]])
    assert out.splitlines() == [
        "| row | A | B |",
        "| --- | --- | --- |",
        "| 0 | Method | EF1% |",
        "| 1 | Vina | 12.1 |",
        "| 2 | Ours | 25/3 |",
    ]
    cut = ws.render_grid([[str(i)] for i in range(10)], max_rows=3)
    assert cut.endswith("(7 more rows)") and ws.render_grid([]) == "(empty table)"
    assert ws.column_name(0) == "A" and ws.column_name(27) == "AB"


def test_data_files_csv_tsv_excel() -> None:
    assert ws.data_grids("scores.csv", b"model,auroc\nvina,0.71\n") == {
        "scores.csv": [["model", "auroc"], ["vina", "0.71"]]
    }
    assert ws.data_grids("s.tsv", b"a\tb\n1\t2\n") == {"s.tsv": [["a", "b"], ["1", "2"]]}
    import openpyxl

    book = openpyxl.Workbook()
    book.active.title = "Results"
    book.active.append(["model", "EF"])
    book.active.append(["ours", 25.3])
    book.create_sheet("Empty")
    buf = io.BytesIO()
    book.save(buf)
    assert ws.data_grids("S1.xlsx", buf.getvalue()) == {"S1.xlsx#Results": [["model", "EF"], ["ours", "25.3"]]}
    assert ws.data_grids("notes.txt", b"hello") == {} and ws.data_grids("bad.xlsx", b"not a zip") == {}
    assert ws.data_grids("long.csv", b"id,sequence\n1," + b"A" * 140_000 + b"\n") == {}


def fake_github(files: dict[str, bytes]):
    """A stand-in for GitHub's API and raw host serving one repository."""
    asked: list[str] = []

    def get(url: str) -> bytes | None:
        asked.append(url)
        if url.endswith("/commits/HEAD"):
            return json.dumps({"sha": "c0ffee"}).encode()
        if "/git/trees/c0ffee" in url:
            tree = [{"path": p, "type": "blob", "size": len(b)} for p, b in files.items()]
            return json.dumps({"tree": [*tree, {"path": "src", "type": "tree"}]}).encode()
        for path, body in files.items():
            if url.endswith(f"/c0ffee/{path}"):
                return body
        return None

    return get, asked


REPO_FILES = {
    "README.md": b"# DockBench\n\n| Method | EF1% |\n|---|---|\n| Ours | 25.3 |\n",
    "results/summary.csv": b"method,ef1,auroc\nours,25.3,0.88\n",
    "src/score.py": b"def enrichment_factor(ranked, frac=0.01):\n    return hits / expected\n",
    "weights.bin": b"\x00\x01",
}


def test_repository_lists_reads_and_greps_lazily() -> None:
    get, asked = fake_github(REPO_FILES)
    repo = ws.Repo.open("https://github.com/acme/dockbench", get)
    assert repo is not None and repo.commit == "c0ffee"
    assert [p for p, _ in repo.tree] == ["README.md", "results/summary.csv", "src/score.py", "weights.bin"]
    assert len(asked) == 2  # nothing read yet
    assert repo.read("src/score.py").startswith("def enrichment_factor")
    assert repo.read("weights.bin") is None and repo.read("missing.py") is None
    hits = repo.grep("enrichment")
    assert hits == ["src/score.py:1: def enrichment_factor(ranked, frac=0.01):"]
    assert ws.Repo.open("not a url", get) is None
    assert ws.Repo.open("https://github.com/acme/gone", lambda url: None) is None


def test_a_repository_that_fails_part_way_is_read_as_far_as_it_goes() -> None:
    get, _ = fake_github(REPO_FILES)
    no_tree = lambda url: None if "/git/trees/" in url else get(url)  # noqa: E731
    assert ws.Repo.open("https://github.com/acme/dockbench", no_tree) is None
    repo = ws.Repo.open("https://github.com/acme/dockbench", get)

    def broken(url: str) -> bytes:
        raise OSError("connection reset")

    repo.get = broken
    assert repo.raw("README.md") is None and repo.read("README.md") is None
    repo = ws.Repo.open("https://github.com/acme/dockbench", get)
    assert repo.grep("ef1(") == [], "a pattern that is not a regular expression is searched as written"
    assert repo.grep("frac=0.01):") == ["src/score.py:1: def enrichment_factor(ranked, frac=0.01):"]
    assert len(repo.grep(".", limit=2)) == 2
    assert ws.markup_tables(b"") == []
    assert repo.raw("absent.md") is None


@pytest.fixture
def workspace() -> ws.Workspace:
    get, _ = fake_github(REPO_FILES)
    pdf = make_pdf([["Introduction."], ["Table 1. Docking results on DUD-E.", "Vina 12.1 0.71"]])
    files = [
        ("article-xml", "paper.xml", JATS),
        ("article-pdf", "paper.pdf", pdf),
        ("supplement", "S1.csv", b"model,ef\nours,25.3\n"),
    ]
    return ws.Workspace.build(files, get=get)


def test_workspace_holds_every_source_with_locators(workspace: ws.Workspace) -> None:
    kinds = sorted({d.kind for d in workspace.docs})
    assert kinds == ["caption", "code", "data", "page", "section", "table"]
    locators = {d.locator for d in workspace.docs}
    assert {"section:Methods", "table:Table 1", "page:2", "data:S1.csv", "code:acme/dockbench/README.md"} <= locators
    assert "data:acme/dockbench/results/summary.csv" in locators  # a repository's table is data too


def test_find_ranks_the_defining_sentence_first(workspace: ws.Workspace) -> None:
    hits = workspace.find("enrichment factor EF")
    assert hits[0].locator in {"section:Methods", "table:Table 1"}
    assert all(h.kind == "code" for h in workspace.find("enrichment factor", kind="code"))
    assert workspace.find("zzzz") == [] and workspace.find("") == []


def test_open_and_table_and_the_evidence_check(workspace: ws.Workspace) -> None:
    assert "| 2 | Ours | 25.3 | 0.88 |" in workspace.open("table:Table 1")
    assert "EF1%: enrichment factor" in workspace.open("table:Table 1")
    assert workspace.open("nowhere").startswith("No such locator")
    long = workspace.open("code:acme/dockbench/src/score.py", start=1, lines=1)
    assert long == "2:     return hits / expected"
    # A quote counts only if it is at the locator and the run opened that locator.
    assert workspace.check("table:Table 1", "Ours | 25.3") == (True, "")
    assert workspace.check("section:Methods", "enrichment factor (EF)") == (False, "section:Methods was never opened")
    workspace.open("section:Methods")
    assert workspace.check("section:Methods", "enrichment  factor (EF)")[0]
    assert workspace.check("section:Methods", "area under the curve") == (False, "the quote is not in section:Methods")
    assert workspace.check("nowhere", "x") == (False, "no such locator: nowhere")


def test_workspace_without_network_or_markup() -> None:
    plain = ws.Workspace.build([("supplement", "notes.txt", b"hi")])
    assert plain.docs == [] and plain.repos == []


def test_an_unreadable_repository_is_noted_not_fatal() -> None:
    def refused(url: str) -> bytes | None:
        raise OSError("403 from GitHub")

    space = ws.Workspace.build([("article-xml", "p.xml", JATS)], get=refused)
    assert space.repos == [] and space.notes == ["https://github.com/acme/dockbench: 403 from GitHub"]
    assert ws.Workspace.build([("article-xml", "p.xml", JATS)], get=lambda url: None).notes[0].endswith("not found")
    get, _ = fake_github(REPO_FILES)

    def flaky(url: str) -> bytes | None:
        if "raw.githubusercontent" in url and url.endswith(".py"):
            raise OSError("reset")
        return get(url)

    space = ws.Workspace.build([("article-xml", "p.xml", JATS)], get=flaky)
    assert space.doc("code:acme/dockbench/src/score.py") is None and space.doc("code:acme/dockbench/README.md")


def test_a_pasted_find_line_still_opens(workspace: ws.Workspace) -> None:
    # Small models copy the whole find line ("locator :: snippet") into open; the locator is what counts.
    assert "Ours" in workspace.open("table:Table 1 :: Docking results on DUD-E. | row | A |")
    assert workspace.check("table:Table 1 :: anything", "Ours | 25.3") == (True, "")
    assert workspace.open("  section:Methods ").startswith("We report")


def test_a_repository_the_works_metadata_records_is_read_though_the_text_does_not_link_it() -> None:
    get, asked = fake_github(REPO_FILES)
    recorded = ("https://github.com/lab/paper-code", "not an address")
    space = ws.Workspace.build([("supplement", "notes.txt", b"hi")], get, recorded)
    assert space.links["github"] == ["https://github.com/lab/paper-code"] and [r.slug for r in space.repos] == [
        "lab/paper-code"
    ]
    assert any(d.locator == "code:lab/paper-code/src/score.py" for d in space.docs)
    assert asked[0] == "https://api.github.com/repos/lab/paper-code/commits/HEAD"
    unread = ws.Workspace.build([("supplement", "notes.txt", b"hi")], None, recorded)
    assert unread.repos == [] and unread.links["github"] == ["https://github.com/lab/paper-code"]


def test_a_repositorys_files_are_fetched_side_by_side_and_once() -> None:
    import threading
    import time

    files = {f"results/run{n}.csv": f"method,ef\nours,{n}\n".encode() for n in range(12)} | REPO_FILES
    get, asked = fake_github(files)
    lock, now, most = threading.Lock(), [0], [0]

    def slow(url: str) -> bytes | None:
        if "raw.githubusercontent" not in url:
            return get(url)
        with lock:
            now[0] += 1
            most[0] = max(most[0], now[0])
        time.sleep(0.02)
        with lock:
            now[0] -= 1
        return get(url)

    space = ws.Workspace.build([("article-xml", "paper.xml", JATS)], get=slow)
    raw = [u for u in asked if "raw.githubusercontent" in u]
    assert 1 < most[0] <= ws.SIDE_BY_SIDE and len(raw) == len(set(raw)) == 15  # every file but weights.bin, once
    assert space.repos[0].raw("results/run3.csv") == b"method,ef\nours,3\n" and len(asked) == 17
    assert space.doc("data:acme/dockbench/results/run3.csv").rows == [["method", "ef"], ["ours", "3"]]

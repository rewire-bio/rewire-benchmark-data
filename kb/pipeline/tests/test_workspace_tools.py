"""The agent's tools over a paper workspace: what each returns, and that record keeps only cited answers."""

from __future__ import annotations

import asyncio
from typing import Any

import pytest

from kb.pipeline.agent import workspace as ws
from kb.pipeline.agent.paper import Vision
from kb.pipeline.agent.tools import Transcript, workspace_tools
from kb.pipeline.tests.test_agent_paper import make_pdf, reply
from kb.pipeline.tests.test_workspace import JATS, REPO_FILES, fake_github


def call(tool: Any, args: dict) -> str:
    return asyncio.run(tool.handler(args))["content"][0].get("text", "")


@pytest.fixture
def space() -> ws.Workspace:
    get, _ = fake_github(REPO_FILES)
    pdf = make_pdf([["Introduction."], ["Table 1. Docking results on DUD-E.", "Vina 12.1 0.71"]])
    files = [
        ("article-xml", "p.xml", JATS),
        ("article-pdf", "p.pdf", pdf),
        ("supplement", "S1.csv", b"model,ef\nours,25.3\nvina,12.1\n"),
    ]
    return ws.Workspace.build(files, get=get)


def tools_by_name(space: ws.Workspace, **kw: Any) -> dict[str, Any]:
    concepts = ["enrichment-factor", "area-under-roc"]
    listing = "k1 | enrichment-factor | EF\nk2 | area-under-roc | AUROC"
    made = workspace_tools(space, ["EF1%", "AUROC"], concepts, listing, kw.pop("answers", []), **kw)
    return {t.name: t for t in made}


def test_find_lists_locators_with_a_snippet(space: ws.Workspace) -> None:
    tools = tools_by_name(space)
    out = call(tools["find"], {"query": "enrichment factor"})
    assert out.splitlines()[0].startswith(("section:Methods", "table:Table 1"))
    assert "code:acme/dockbench/src/score.py" in call(tools["find"], {"query": "enrichment", "kind": "code"})
    assert call(tools["find"], {"query": "qqqq"}).startswith("Nothing matches")
    overview = call(tools["contents"], {})
    assert "table:Table 1" in overview and "data:S1.csv" in overview and "github.com/acme/dockbench" in overview


def test_open_and_rows(space: ws.Workspace) -> None:
    tools = tools_by_name(space)
    assert "| 2 | Ours | 25.3 | 0.88 |" in call(tools["open"], {"locator": "table:Table 1"})
    assert call(tools["open"], {"locator": "code:acme/dockbench/src/score.py", "start": 1, "lines": 1}).startswith("2:")
    rows = call(tools["rows"], {"locator": "data:S1.csv", "contains": "ours"})
    assert rows.splitlines()[-1] == "| 1 | ours | 25.3 |" and "| 0 | model | ef |" in rows
    assert call(tools["rows"], {"locator": "section:Methods", "contains": "x"}).startswith(
        "section:Methods is not a table"
    )
    assert call(tools["rows"], {"locator": "data:S1.csv", "contains": "zzz"}) == "No row of data:S1.csv contains zzz."


def test_record_keeps_only_cited_answers(space: ws.Workspace) -> None:
    answers: list[dict] = []
    tools = tools_by_name(space, answers=answers)
    early = call(
        tools["record"],
        {"answers": [{"label": 1, "concept": "k1", "locator": "table:Table 1", "quote": "EF1%: enrichment factor"}]},
    )
    assert "table:Table 1 was never opened" in early and answers == []
    call(tools["open"], {"locator": "table:Table 1"})
    out = call(
        tools["record"],
        {
            "answers": [
                {"label": 1, "concept": "k1", "locator": "table:Table 1", "quote": "EF1%: enrichment factor"},
                {"label": 2, "concept": "k2", "locator": "table:Table 1", "quote": "area under the ROC curve"},
                {"label": 9, "concept": "k1", "locator": "table:Table 1", "quote": "EF1%"},
                {"label": 2, "concept": "none"},
            ]
        },
    )
    assert out.startswith("Recorded 2 answers.")
    assert "label 2: the quote is not in table:Table 1" in out and "label 9: no such label" in out
    assert answers == [
        {"label": 1, "concept": "k1", "locator": "table:Table 1", "quote": "EF1%: enrichment factor"},
        {"label": 2, "concept": "none", "locator": "", "quote": ""},
    ]
    assert (
        call(tools["record"], {"answers": [{"label": 1, "concept": "k99", "locator": "x", "quote": "y"}]}).count(
            "no such concept"
        )
        == 1
    )


def test_find_concepts_and_look(space: ws.Workspace, tmp_path) -> None:
    side: list[float] = []
    vision = Vision(tmp_path, 1.0, post=lambda p: reply("The column is EF at 1%."))
    tools = tools_by_name(space, vision=vision, side=side)
    assert call(tools["find_concepts"], {"query": "auroc"}) == "k2 | area-under-roc | AUROC"
    assert (
        call(tools["look"], {"page": 2, "question": "What is column B?"}) == "The column is EF at 1%."
        and len(side) == 1
    )
    assert call(tools["look"], {"page": 7, "question": "q"}).startswith("No such page")
    assert call(tools["look"], {"page": "the second", "question": "q"}).startswith("No such page")
    assert "look" not in tools_by_name(ws.Workspace.build([("supplement", "S1.csv", b"a,b\n1,2\n")]), vision=vision)


def test_transcript_keeps_every_call_and_its_output(space: ws.Workspace) -> None:
    transcript = Transcript()
    tools = tools_by_name(space, transcript=transcript)
    call(tools["open"], {"locator": "table:Table 1"})
    call(tools["find"], {"query": "auroc"})
    assert [e["tool"] for e in transcript.events] == ["open", "find"]
    assert transcript.events[0]["input"] == {"locator": "table:Table 1"} and "Ours" in transcript.events[0]["output"]
    assert transcript.used("open") and not transcript.used("look")


def test_a_session_stops_reading_when_its_budget_is_spent(space: ws.Workspace, monkeypatch: pytest.MonkeyPatch) -> None:
    from kb.pipeline.agent import tools as tl

    monkeypatch.setattr(tl, "RESULT_CHARS", 20)
    monkeypatch.setattr(tl, "CALL_COST", 10)
    answers: list[dict] = []
    tools = tools_by_name(space, answers=answers, budget=60)
    first = call(tools["open"], {"locator": "table:Table 1"})
    assert first.endswith(tl.CUT.format(n=20)) and len(first) < 200
    # The next result would pass the budget, so it is not given (checked before, not after).
    assert call(tools["find"], {"query": "enrichment"}) == tl.FULL
    assert call(tools["record"], {"answers": [{"label": 2, "concept": "none"}]}).startswith("Recorded 1 answers.")
    assert answers == [{"label": 2, "concept": "none", "locator": "", "quote": ""}]
    assert tl.tokens("| 1 | ours | 25.3 |") == 9


def test_none_needs_a_vocabulary_search_under_the_none_check(space: ws.Workspace) -> None:
    from kb.pipeline.agent import tools as tl

    answers: list[dict] = []
    tools = tools_by_name(space, answers=answers, tweaks=frozenset({"none-check"}))
    assert tl.NONE_FIRST in call(tools["record"], {"answers": [{"label": 2, "concept": "none"}]}) and not answers
    call(tools["find_concepts"], {"query": "auroc"})
    assert call(tools["record"], {"answers": [{"label": 2, "concept": "none"}]}).startswith("Recorded 1")


def test_a_quote_found_elsewhere_moves_or_points_under_quote_moves(space: ws.Workspace) -> None:
    answers: list[dict] = []
    tools = tools_by_name(space, answers=answers, tweaks=frozenset({"quote-moves"}))
    call(tools["open"], {"locator": "section:Methods"})
    quote = space.doc("section:Methods").text.split(".")[0]
    out = call(tools["record"], {"answers": [{"label": 1, "concept": "k1", "locator": "data:S1.csv", "quote": quote}]})
    assert out.startswith("Recorded 1") and answers[0]["locator"] == "section:Methods"
    space.opened.discard("section:Methods")
    space.opened.add("data:S1.csv")
    out = call(tools["record"], {"answers": [{"label": 1, "concept": "k1", "locator": "data:S1.csv", "quote": quote}]})
    assert "the quote is at section:Methods: open it" in out
    assert space.where("") == [] and space.where("zzzz not here") == []


def test_page_tables_points_a_pdf_only_paper_to_its_pages() -> None:
    from kb.pipeline.agent import tools as tl

    pdf = make_pdf([["Introduction."], ["Table 4. Variant calling F1 on HG008.", "DeepVariant 0.99"]])
    paper = ws.Workspace.build([("article-pdf", "p.pdf", pdf)])
    plain = tools_by_name(paper)
    assert call(plain["find"], {"query": "F1", "kind": "table"}).startswith("Nothing matches")
    tools = tools_by_name(paper, tweaks=frozenset({"page-tables"}))
    assert call(tools["find"], {"query": "F1", "kind": "table"}) == tl.PAGE_TABLES
    opened = call(tools["open"], {"locator": "table:Table 4"})
    assert opened.startswith(tl.PAGE_TABLES) and "page:2" in opened

"""The metric agent's workspace over the normalised store: the store's references as locators."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from kb.pipeline.agent import cli, metric, step, store_space
from kb.pipeline.agent.harness import Runner
from kb.pipeline.contracts import Work
from kb.pipeline.tests.test_agent import Vocab, plain_server, questions, result, scripted

from .test_agent_workspace import Store
from .test_structure import JATS, TSV
from .test_structure_pdf import GRID, PDF

__all__ = ["plain_server"]


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_space_holds_the_stores_tables_and_passages_under_their_references() -> None:
    doc = store_space.document("w", [(sha(JATS), "article-xml", JATS), (sha(TSV), "supplement", TSV)])
    space = store_space.space(doc)
    kinds = {d.locator: d.kind for d in space.docs}
    assert kinds["t1"] == "table" and "data" in kinds.values() and kinds["p1"] == "section"
    joined = [k for k in kinds if "-" in k]
    assert joined and all(space.doc(k).kind == "section" and "\n" in space.doc(k).text for k in joined)
    assert sum(d.text.count("\n") + 1 for d in space.docs if d.kind == "section") == len(doc.passages)
    table = space.doc("t1")
    assert table.text.startswith("Table 1. Precision by mode.") and "HS-F: filtered." in table.text
    assert table.rows[2][:2] == ["1-10", "0.91"] and space.paper is None
    assert space.check("t1", "Precision") == (False, "t1 was never opened")
    assert "| 2 | 1-10 | 0.91 |" in space.open("t1") and space.check("t1", "HS-F: filtered.") == (True, "")
    assert space.find("DRAGEN high-sensitivity")[0].locator.startswith("p")
    assert store_space.space(doc, [("article-xml", JATS)]).paper is not None


def test_document_reads_a_pdf_only_when_no_markup_is_held() -> None:
    reader = lambda data, number, lines: [GRID]  # noqa: E731
    both = store_space.document("w", [(sha(JATS), "article-xml", JATS), (sha(PDF), "article-pdf", PDF)], reader, "r")
    assert [f.role for f in both.files] == ["article-xml"]
    alone = store_space.document("w", [(sha(PDF), "article-pdf", PDF)], reader, "r")
    space = store_space.space(alone)
    assert [t.read_by for t in alone.tables] == ["r"] and space.doc("t1").kind == "table"
    assert "Strelka" in space.open("t1")


def test_step_gives_the_agent_the_store_when_handed_the_document(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(step.TOOLSET, raising=False)
    assert step.toolset() == "workspace"
    monkeypatch.setenv(step.TOOLSET, "store")
    assert step.toolset() == "store"
    monkeypatch.setenv(step.TOOLSET, "files")
    with pytest.raises(ValueError, match=step.TOOLSET):
        step.toolset()
    doc = store_space.document("w", [(sha(JATS), "article-xml", JATS)])
    seen = {}
    monkeypatch.setattr(metric, "decide", lambda headings, *a, spaces=None, **k: (seen.update(spaces) or {}, []))
    monkeypatch.setattr(step.Workspace, "build", classmethod(lambda cls, files: pytest.fail("files are not parsed")))
    files = [{"sha256": sha(JATS), "role": "article-xml", "media_type": "application/xml"}]
    work = Work(work_id="w", kind="paper", files=files)
    name = step.metrics(work, {sha(JATS): JATS}.get, "runner", "V", {"src": "T"}, doc)
    name([{"id": "h1", "paper": "src"}])
    name([{"id": "h2", "paper": "src"}])
    assert seen["src"].doc("t1") is not None and seen["src"].paper is not None


def test_cli_scores_the_store_toolset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    files = [
        {"sha256": sha(PDF), "role": "article-pdf", "media_type": "application/pdf", "source_ids": ["src-1"]},
        {"sha256": sha(TSV), "role": "supplement", "media_type": "text/tab-separated-values", "source_ids": ["src-1"]},
        {"sha256": "e" * 64, "role": "supplement", "media_type": "text/csv", "source_ids": ["src-1"]},
    ]
    objects = tmp_path / "objects"
    objects.mkdir()
    (objects / sha(PDF)).write_bytes(PDF)
    (objects / sha(TSV)).write_bytes(TSV)
    work = Work(work_id="doi:10.1/x", kind="paper", files=files)
    monkeypatch.setattr(cli, "questions", questions)

    class Reader:
        model, spent, counts = "openai/gpt-5.6-luna", 0.01, {"paid": 1}

        def __init__(self, cache: Path, cap: float, model: str):
            assert (cap, model) == (0.5, "openai/gpt-5.6-luna")

        def __call__(self, data, number, lines):
            return [GRID]

    monkeypatch.setattr(cli.table_reader, "Reader", Reader)
    script = [("open", {"locator": "t1"}), ("record", {"answers": []})]
    runner = Runner(tmp_path / "cache", 0.0, "local", "qwen3.6:35b-a3b", query=scripted(script, result(cost=0.0)))
    argv = ["metric", "--objects", str(objects), "--toolset", "store", "--no-baseline", "--cap-usd", "0.5"]
    args = cli.parser().parse_args([*argv, "--table-reader", "openai/gpt-5.6-luna"])
    entry = cli.run_metric(args, Store(), Vocab(), runner, [work])
    assert entry["toolset"] == "store" and "PDF tables read by openai/gpt-5.6-luna: $0.0100" in capsys.readouterr().out
    plain = cli.parser().parse_args(argv)
    spaces, reader = cli.store_spaces(plain, {"p1": [("supplement", sha(TSV))], "p2": [("supplement", "e" * 64)]})
    assert reader is None and list(spaces) == ["p1"] and spaces["p1"].docs[0].kind == "data"
    assert cli.store_spaces(cli.parser().parse_args([*argv[:3], "--toolset", "workspace"]), {}) == ({}, None)

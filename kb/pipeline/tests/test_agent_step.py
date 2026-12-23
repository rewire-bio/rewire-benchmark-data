"""The metric agent as the records stage's metric step."""

from __future__ import annotations

import types
from pathlib import Path

import pytest

from kb.pipeline.agent import harness, metric, step
from kb.pipeline.contracts import Work

SHA = "a" * 64
SHEET = "b" * 64
OTHER = "c" * 64


def work() -> Work:
    files = [
        {"sha256": SHA, "role": "article-pdf", "media_type": "application/pdf"},
        {"sha256": SHEET, "role": "supplement", "media_type": "text/csv"},
        {"sha256": OTHER, "role": "supplement", "media_type": "image/png"},
        {"sha256": "d" * 64, "role": "article-xml", "media_type": "application/xml"},
    ]
    return Work(work_id="doi:10.1/x", kind="paper", files=files)


def test_chosen_reads_provider_and_model(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(step.ENV, raising=False)
    assert step.chosen() is None
    monkeypatch.setenv(step.ENV, "openrouter:deepseek/deepseek-v4.1-flash")
    assert step.chosen() == ("openrouter", "deepseek/deepseek-v4.1-flash")
    for bad in ("deepseek", "cloud:m", "openrouter:"):
        monkeypatch.setenv(step.ENV, bad)
        with pytest.raises(ValueError, match=step.ENV):
            step.chosen()


def test_files_of_keeps_readable_article_and_data_files() -> None:
    stored = {SHA: b"%PDF", SHEET: b"a,b\n1,2\n", OTHER: b"png"}
    files = step.files_of(work(), stored.get)
    assert files == [("article-pdf", SHA[:12] + ".pdf", b"%PDF"), ("supplement", SHEET[:12] + ".csv", b"a,b\n1,2\n")]


def zipped(members: dict[str, bytes]) -> bytes:
    import io
    import zipfile

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buffer.getvalue()


def test_files_of_takes_the_data_files_packed_in_a_zip_supplement(monkeypatch: pytest.MonkeyPatch) -> None:
    pack = zipped(
        {
            "s/data_file_s2.xlsx": b"sheet",
            "s/data_file_s1.csv": b"a,b\n",
            "s/readme.txt": b"no",
            "__MACOSX/s/x.csv": b"no",
            "s/.hidden.csv": b"no",
            "s/big.tsv": b"0123456789",
            "s/": b"",
        }
    )
    monkeypatch.setattr(step, "PACKED_BYTES", 5)
    assert step.packed(pack) == [("data_file_s1.csv", b"a,b\n"), ("data_file_s2.xlsx", b"sheet")]
    monkeypatch.setattr(step, "PACKED_FILES", 1)
    assert step.packed(pack) == [("data_file_s1.csv", b"a,b\n")]
    book = zipped({"xl/workbook.xml": b"<x/>", "[Content_Types].xml": b"<x/>"})
    assert step.packed(book) == [("workbook.xlsx", book)]  # a workbook under a media type that does not say so
    assert step.packed(b"png") == [] and step.packed(b"PK\x03\x04 not a zip") == [] and step.packed(b"") == []
    files = step.files_of(work(), {OTHER: pack}.get)
    assert files == [("supplement", OTHER[:12] + "-data_file_s1.csv", b"a,b\n")]
    # a member the archive files on its own is not given a second time
    import hashlib

    filed = work()
    filed.files[1].sha256 = hashlib.sha256(b"a,b\n").hexdigest()
    again = step.files_of(filed, {OTHER: pack, filed.files[1].sha256: b"a,b\n"}.get)
    assert again == [("supplement", filed.files[1].sha256[:12] + ".csv", b"a,b\n")]


def test_metrics_builds_the_workspace_once_and_asks_strictly(monkeypatch: pytest.MonkeyPatch) -> None:
    built, seen = [], {}
    monkeypatch.setattr(
        step.Workspace,
        "build",
        classmethod(lambda cls, files, get, repos: built.append(files) or seen.update(get=get, repos=repos) or "space"),
    )

    def decide(
        headings, vocab, runner, texts, titles, spaces=None, tweaks=frozenset(), strict=False, workers=1, ceiling=None
    ):
        assert ceiling == step.PAPER_USD
        seen.update(
            vocab=vocab, runner=runner, titles=titles, spaces=spaces, tweaks=tweaks, strict=strict, workers=workers
        )
        return {h["id"]: {"metric": "auroc", "by": "agent", "direction": "higher"} for h in headings}, []

    monkeypatch.setattr(metric, "decide", decide)
    name = step.metrics(work(), {SHEET: b"x,y\n"}.get, "runner", "V", {"src": "Title"}, get="github")
    assert built == []  # nothing is read until the writer asks
    assert name([{"id": "h1", "paper": "src"}])["h1"]["metric"] == "auroc"
    name([{"id": "h2", "paper": "src"}])
    assert len(built) == 1 and built[0] == [("supplement", SHEET[:12] + ".csv", b"x,y\n")]
    assert (seen.pop("get"), seen.pop("repos")) == ("github", ())  # the work records no repository
    assert seen == {
        "vocab": "V",
        "runner": "runner",
        "titles": {"src": "Title"},
        "spaces": {"src": "space"},
        "tweaks": frozenset({"nearest-first"}),
        "strict": True,
        "workers": step.WORKERS,
    }


def test_runner_uses_the_step_settings(tmp_path: Path) -> None:
    r = step.runner("openrouter", "deepseek/deepseek-v4.1-flash", tmp_path, 1.5)
    assert isinstance(r, harness.Runner) and r.cap_usd == 1.5 and r.effort == step.EFFORT
    assert r.max_turns == step.MAX_TURNS and all(p.is_file() for p in step.CODE)


def test_the_step_reads_which_stored_answers_a_run_may_use(tmp_path, monkeypatch):
    assert step.stored_as({}) == [] and step.runner("local", "qwen3.5:9b", tmp_path, 0.0).stored_as == []
    env = {"PIPELINE_AGENT_STORED": "openrouter:deepseek/deepseek-v4.1-flash, local:qwen3.5:9b"}
    assert step.stored_as(env) == [("openrouter", "deepseek/deepseek-v4.1-flash"), ("local", "qwen3.5:9b")]
    monkeypatch.setenv("PIPELINE_AGENT_STORED", "openrouter:deepseek/deepseek-v4.1-flash")
    made = step.runner("local", "qwen3.5:9b", tmp_path, 0.0)
    assert made.stored_as == [("openrouter", "deepseek/deepseek-v4.1-flash")]
    for bad in ("deepseek", "other:model", "openrouter:"):
        with pytest.raises(ValueError, match="PIPELINE_AGENT_STORED"):
            step.stored_as({"PIPELINE_AGENT_STORED": bad})


def test_the_agent_reads_the_papers_repositories_unless_switched_off() -> None:
    assert step.repositories({}) and step.repositories({step.REPOS: "1"})
    assert not step.repositories({step.REPOS: "0"}) and not step.repositories({step.REPOS: " Off "})
    listed = [
        {"url": "https://github.com/other/tool", "relation": "mentioned"},
        {"url": "https://github.com/lab/paper-code", "relation": "own"},
        {"relation": "own"},
        "odd",
    ]
    made = types.SimpleNamespace(code_repositories=listed)
    assert step.recorded(made) == ("https://github.com/lab/paper-code", "https://github.com/other/tool")
    assert step.recorded(types.SimpleNamespace()) == ()


def test_a_workspace_built_from_files_gets_the_tables_a_reader_read_from_a_pdf() -> None:
    from kb.pipeline.agent.workspace import Workspace
    from kb.pipeline.structure.model import Address, Cell, Document, Table

    at = Address(file="a" * 64, kind="pdf-rect", value="2", exact="x")

    def table(name: str, read_by: str) -> Table:
        cells = [
            Cell(row=1, col=1, header=True, text="Method", address=at),
            Cell(row=1, col=2, header=True, text="Hit@1", address=at),
            Cell(row=2, col=1, text="ours", address=at),
            Cell(row=2, col=2, text="0.41", address=at),
        ]
        return Table(id=name, label=f"Table {name}", caption="Retrieval.", footnotes="Higher is better.",
                     rows=2, cols=2, cells=cells, address=at, read_by=read_by)  # fmt: skip

    document = Document(
        work_id="w", parser={"name": "p", "version": "1"}, files=[], tables=[table("t1", "markup"), table("t2", "m")]
    )
    space = Workspace()
    assert step.add_read_tables(space, document) == 1 and step.add_read_tables(space, document) == 0
    (doc,) = space.docs
    assert (doc.locator, doc.kind, doc.title) == ("table:t2", "table", "Table t2")
    assert doc.rows == [["Method", "Hit@1"], ["ours", "0.41"]]
    assert doc.text.startswith("Table t2 Retrieval.") and doc.text.endswith("Higher is better.")

    built: list = []
    monkeypatch = pytest.MonkeyPatch()
    monkeypatch.setattr(step.Workspace, "build", classmethod(lambda cls, files, get, repos: space))
    monkeypatch.setattr(step, "add_read_tables", lambda made, tables: built.append((made, tables)))
    monkeypatch.setattr(metric, "decide", lambda headings, *a, **k: ({}, []))
    step.metrics(work(), {}.get, "runner", "V", {}, read_tables=document)([{"id": "h", "paper": "src"}])
    monkeypatch.undo()
    assert built == [(space, document)]

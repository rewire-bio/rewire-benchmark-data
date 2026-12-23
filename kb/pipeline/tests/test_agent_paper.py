from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest

from kb.pipeline.agent import cli, harness, metric
from kb.pipeline.agent.harness import Runner
from kb.pipeline.agent.paper import Paper, Vision, reading_tools
from kb.pipeline.tests.test_agent import HEADINGS, Vocab, plain_server, result, scripted

__all__ = ["plain_server"]  # the fixture that lets scripted queries reach the task's tools


def make_pdf(pages: list[list[str]]) -> bytes:
    """A small text PDF: one line of Helvetica per string."""
    objs: list[str] = [
        "<< /Type /Catalog /Pages 2 0 R >>",
        "",
        "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    kids = []
    for lines in pages:
        body = "BT /F1 11 Tf 50 750 Td 14 TL " + " ".join(f"({line}) Tj T*" for line in lines) + " ET"
        objs.append(f"<< /Length {len(body)} >>\nstream\n{body}\nendstream")
        objs.append(
            "<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
            f"/Contents {len(objs)} 0 R /Resources << /Font << /F1 3 0 R >> >> >>"
        )
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for n, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{n} 0 obj\n{obj}\nendobj\n".encode()
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += b"".join(f"{o:010d} 00000 n \n".encode() for o in offsets)
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


PDF = make_pdf(
    [
        ["Introduction to the benchmark."],
        ["Table 1. Enrichment factor of each docking method at 1 percent", "EF 12.1"],
        ["Figure 2: Precision and recall curves of the callers", "Table S3. Runtime of every tool in hours"],
    ]
)
JATS = b"""<article><body>
<sec><title>Methods</title><p>We score each method by the enrichment factor (EF).</p><p>More text.</p></sec>
<sec><title>Empty</title></sec>
<table-wrap><label>Table 1</label>
<caption><p>Enrichment factor of each docking method at 1 percent</p></caption></table-wrap>
<fig><caption><p>Figure 2: Precision and recall curves of the callers</p></caption></fig>
<fig><label>Figure 9</label></fig>
</body></article>"""
HTML = b"""<html><body><h2>Results</h2><p>AUROC of each model.</p><div>x</div><p>Second paragraph.</p>
<h2>Discussion</h2><p>Last words.</p>
<figure><figcaption>Table 4. Area under the ROC curve on the held-out set</figcaption></figure></body></html>"""


def test_paper_from_a_pdf() -> None:
    paper = Paper.from_files([("article-pdf", PDF), ("article-pdf", b"second pdf is ignored")])
    assert len(paper.pages) == 3 and paper.pdf == PDF
    assert [(i["id"], i["kind"], i["page"]) for i in paper.items] == [
        ("Table 1", "table", 2),
        ("Figure 2", "figure", 3),
        ("Table S3", "table", 3),
    ]
    assert paper.find_page("ef 12.1") == 2 and paper.find_page("nowhere") is None and paper.find_page(" ") is None
    assert paper.section("Methods") is None
    assert paper.page_png(1).startswith(b"\x89PNG")
    with pytest.raises(ValueError):
        paper.page_png(4)


def test_paper_from_markup_with_pages_from_the_pdf() -> None:
    paper = Paper.from_files([("article-xml", b"<broken"), ("article-xml", JATS), ("article-pdf", PDF)])
    assert paper.sections == [("Methods", "We score each method by the enrichment factor (EF).\nMore text.")]
    assert [(i["id"], i["page"]) for i in paper.items] == [("Table 1", 2), ("Figure 2", 3), ("Table S3", 3)]
    assert paper.section("method")[0] == "Methods" and paper.section("") is None
    html = Paper.from_files([("article-html", HTML), ("supplement", b"zip")])
    assert html.sections == [("Results", "AUROC of each model.\nSecond paragraph."), ("Discussion", "Last words.")]
    assert html.items == [
        {
            "id": "Table 4",
            "kind": "table",
            "caption": "Table 4. Area under the ROC curve on the held-out set",
            "page": None,
        }
    ]
    bare = Paper.from_files([("article-xml", b"<a><table-wrap><caption>Short</caption></table-wrap></a>")])
    assert bare.items[0]["id"] == "Table" and bare.items[0]["kind"] == "table"


def reply(text: str, prompt_tokens: int = 1000, completion_tokens: int = 200) -> dict:
    usage = {"prompt_tokens": prompt_tokens, "completion_tokens": completion_tokens}
    return {"choices": [{"message": {"content": text}}], "usage": usage}


def test_vision_pays_once_then_replays(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        Vision(tmp_path, 1.0, "no/such-model")
    sent: list[dict] = []
    vision = Vision(tmp_path, 1.0, "qwen/qwen3.8-flash", post=lambda p: sent.append(p) or reply("EF at 1%"))
    answer, cost = vision.ask(b"png", "What does the y axis show?")
    assert answer == "EF at 1%" and cost == pytest.approx((1000 * 0.15 + 200 * 0.47) / 1e6)
    assert sent[0]["model"] == "qwen/qwen3.8-flash" and sent[0]["messages"][0]["content"][1]["type"] == "image_url"
    assert vision.ask(b"png", "What does the y axis show?") == ("EF at 1%", 0.0) and len(sent) == 1
    assert vision.counts == {"cached": 1, "paid": 1, "refused": 0} and vision.spent == pytest.approx(cost)
    stored = json.loads(next((tmp_path / "llm").glob("vision-*.json")).read_text())
    assert stored["answer"] == "EF at 1%"


def test_vision_cap_and_errors(tmp_path: Path) -> None:
    capped = Vision(tmp_path, 0.0, post=lambda p: reply("never"))
    assert "spend cap" in capped.ask(b"png", "q")[0] and capped.counts["refused"] == 1

    def fail(payload: dict) -> dict:
        raise OSError("402 needs credit")

    broken = Vision(tmp_path, 1.0, post=fail)
    answer, cost = broken.ask(b"png", "q")
    assert "402 needs credit" in answer and cost == 0.0 and broken.spent == pytest.approx(0.0)
    assert not list((tmp_path / "llm").glob("vision-*.json")) if (tmp_path / "llm").exists() else True


def call(tool: Any, args: dict) -> dict:
    return asyncio.run(tool.handler(args))


def text_of(out: dict) -> str:
    return out["content"][0]["text"]


def test_reading_tools(tmp_path: Path) -> None:
    paper = Paper.from_files([("article-xml", JATS), ("article-pdf", PDF)])
    side: list[float] = []
    vision = Vision(tmp_path, 1.0, post=lambda p: reply("The y axis is recall."))
    listed, section, ask, view = reading_tools(paper, vision, side, images=True)
    assert "Table 1 (table, page 2): Enrichment factor" in text_of(call(listed, {}))
    assert text_of(call(section, {"heading": "methods"})).startswith("Methods\nWe score")
    assert text_of(call(section, {"heading": "zzz"})) == "No section has that heading. Headings:\nMethods"
    assert text_of(call(ask, {"page": 3, "question": "y axis?"})) == "The y axis is recall." and len(side) == 1
    assert text_of(call(ask, {"page": 9, "question": "q"})).startswith("No such page")
    assert text_of(call(ask, {"page": "two", "question": "q"})).startswith("No such page")
    image = call(view, {"page": 1})["content"][0]
    assert image["type"] == "image" and image["mimeType"] == "image/png"
    assert text_of(call(view, {"page": 0})) == "No such page."
    no_vision = reading_tools(paper, None, side)
    assert [t.name for t in no_vision] == ["list_figures_tables", "read_section", "ask_image"]
    assert text_of(call(no_vision[2], {"page": 1, "question": "q"})).startswith("No such page, or no image model")
    empty = reading_tools(Paper(), None, side)
    assert [t.name for t in empty] == ["list_figures_tables", "read_section"]
    assert text_of(call(empty[0], {})) == "No figure or table captions were found."
    assert text_of(call(empty[1], {"heading": "x"})) == "No sections."


def test_the_agent_reads_a_page_and_pays_for_the_image_model(tmp_path: Path) -> None:
    paper = Paper.from_files([("article-pdf", PDF)])
    vision = Vision(tmp_path, 1.0, post=lambda p: reply("Enrichment factor at 1%", 2000, 100))
    reading = metric.Reading(paper, vision)
    task, _, _ = metric.paper_task("First", HEADINGS[:3], Vocab(), "", reading=reading)
    assert "list_figures_tables" in task.system and "view_page" not in task.system
    assert task.extra["reading"] == "google/gemini-3.8-flash:text"
    assert metric.Reading(paper, None, images=True).key() == "no-vision:images"
    script = [
        ("list_figures_tables", {}),
        ("ask_image", {"page": 2, "question": "Which metric is in Table 1?"}),
        ("submit", {"answers": [{"label": 4, "concept": "enrichment-factor"}]}),
    ]
    runner = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=scripted(script, result()))
    decided, records = metric.decide(HEADINGS[:3], Vocab(), runner, {}, {"p1": "First"}, {"p1": reading})
    assert decided["h1"]["metric"] == "enrichment-factor"
    side = (2000 * 0.825 + 100 * 4.125) / 1e6
    assert records[0]["side_cost_usd"] == pytest.approx(side, abs=1e-6)
    assert records[0]["tools"] == {"list_figures_tables": 1, "ask_image": 1, "submit": 1}
    assert runner.spent == pytest.approx(records[0]["cost_usd"]) and records[0]["cost_usd"] > side
    # A run with other tools is another question: it is not answered from the text-only run's cache.
    plain, _, _ = metric.paper_task("First", HEADINGS[:3], Vocab(), "")
    keyed = harness.task_key("openrouter", "deepseek/deepseek-v4-pro", "medium", 30, task)
    assert keyed != harness.task_key("openrouter", "deepseek/deepseek-v4-pro", "medium", 30, plain)


class Store:
    paper_of: dict = {"src-1": "p1"}  # noqa: RUF012
    records: dict = {"p1": {"name": "First"}}  # noqa: RUF012


def test_cli_metric_with_the_paper_toolset(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import hashlib

    from kb.pipeline.tests.test_agent import questions, work

    sha = hashlib.sha256(PDF).hexdigest()
    objects = tmp_path / "objects"
    objects.mkdir()
    (objects / sha).write_bytes(PDF)
    monkeypatch.setattr(cli, "questions", questions)
    pdf_work = work(sha)
    pdf_work.files[0].role = "article-pdf"
    script = [
        ("ask_image", {"page": 2, "question": "metric?"}),
        ("submit", {"answers": [{"label": 4, "concept": "k2"}]}),
    ]
    runner = Runner(tmp_path / "cache", 5.0, "openrouter", "deepseek/deepseek-v4-pro", query=scripted(script, result()))
    monkeypatch.setattr(Vision, "_http_post", lambda self, payload: reply("EF"))
    argv = ["metric", "--objects", str(objects), "--cache", str(tmp_path / "cache"), "--no-baseline"]
    args = cli.parser().parse_args([*argv, "--toolset", "paper", "--vision-cap-usd", "0.5", "--images"])
    entry = cli.run_metric(args, Store(), Vocab(), runner, [pdf_work])
    assert entry["toolset"] == "paper" and entry["images"] and entry["vision_model"] == "google/gemini-3.8-flash"
    assert entry["vision"]["paid"] == 1 and entry["tool_calls"] == {"ask_image": 1, "submit": 1}
    plain = cli.parser().parse_args(argv)
    assert cli.readings(plain, {"p1": [("article-pdf", PDF)]}) == ({}, None)
    no_vision = cli.parser().parse_args([*argv, "--toolset", "paper"])
    found, vision = cli.readings(no_vision, {"p1": [("article-pdf", PDF)], "p2": []})
    assert vision is None and list(found) == ["p1"]


def test_every_renderer_takes_the_one_pdf_lock(monkeypatch) -> None:
    import pypdfium2

    from kb.pipeline import cli, legacy
    from kb.pipeline.agent import paper as paper_mod
    from kb.pipeline.agent import table_reader

    lock = paper_mod.pdfium_lock()
    assert lock is paper_mod.pdfium_lock() is pypdfium2._one_at_a_time
    legacy.module("llm")  # puts kb/experiments on the path, as the extractor does
    from arms import pages

    assert pages.pdfium_lock() is lock
    taken: list[bool] = []

    class Seen:
        def __enter__(self):
            taken.append(True)

        def __exit__(self, *a):
            return False

    monkeypatch.setitem(vars(pypdfium2), "_one_at_a_time", Seen())
    assert Paper.from_files([("article-pdf", PDF)]).page_png(1).startswith(b"\x89PNG") and taken == [True]
    monkeypatch.setattr(table_reader, "RENDER", None)
    cli.main(["stages"])
    assert table_reader.RENDER is paper_mod.pdfium_lock()

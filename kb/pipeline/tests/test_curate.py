"""`pipeline curate`: a list of papers and a schema file in, a database and a report out."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from kb.pipeline import cli, curate
from kb.pipeline import schema as schema_mod
from kb.pipeline.contracts import Envelope, FieldValue, Row, Rows
from kb.pipeline.store import Store
from kb.pipeline.tests.conftest import Fake, make_work
from kb.pipeline.tests.test_rows import SCHEMA

SHA = "a" * 64


def fetched(request: str, folder: Path) -> dict:
    """An archive agent that finds PMC1 and PMC2 (PMC2 twice under one work id), and nothing else."""
    if request == "PMC9":
        raise OSError("no network")
    if request == "PMC7":
        return {"status": "not_found", "work_id": None, "reason": "no full text passed the byte check"}
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "article.xml").write_text("<article/>")
    files = [
        {"key": "article.xml", "role": "article-xml", "sha256": SHA, "bytes": 10},
        {"key": "supplement.zip", "role": "supplement", "sha256": "b" * 64, "bytes": 1},
        {"key": "gone.pdf", "role": "article-pdf", "sha256": "c" * 64, "bytes": 1},
    ]
    if request == "PMC5":
        files = files[1:]
    work = "pmc:PMC2" if request == "10.1/same" else f"pmc:{request}"
    manifest = {"status": "archived", "work_id": work, "title": "A paper", "files": files}
    (folder / "manifest.json").write_text(json.dumps(manifest))
    return manifest


def test_a_list_of_papers_becomes_a_database_and_a_report(tmp_path: Path) -> None:
    schema_file = tmp_path / "scores.json"
    schema_file.write_text(json.dumps(SCHEMA))
    _, sha = schema_mod.load(schema_file)
    papers = tmp_path / "papers.txt"
    papers.write_text("# a topic\nPMC1\n\nPMC2\nPMC1\n10.1/same\nPMC5\nPMC7\nPMC9\n")
    out = tmp_path / "out"
    calls: list[list[str]] = []

    def run(args: list[str]) -> int:
        calls.append(args)
        root = Path(args[args.index("--root") + 1])
        fields = {"value": FieldValue(value="0.9", given=True), "tool": FieldValue(value="Tool A", given=True)}
        row = Row(table="score", source_table="t1", region=0, fields=fields)
        payload = Rows(work_id="pmc:PMC1", schema_name="scores", schema_sha256=sha, rows=[row]).model_dump(mode="json")
        env = Envelope(stage="rows", version="v1", work_id="pmc:PMC1", input_sha256="0" * 64, status="ok",
                       created_at="2026-12-25T00:00:00Z", payload=payload)  # fmt: skip
        Store(root).write("rows", env)
        metrics = {"tables": 2, "tables_with_records": 1, "rows": 1, "rows_without_a_required_field": 0}
        ok = {"status": "ok", "reason": "", "eval": {"metrics": metrics}}
        report = {"papers": [
            {"work_id": "pmc:PMC1", "stages": [{"stage": "structure", **ok}, {"stage": "rows", **ok}]},
            {"work_id": "pmc:PMC2", "stages": [
                {"stage": "structure", "status": "ok", "eval": {"metrics": {"tables": 0}}},
                {"stage": "rows", "status": "error", "reason": "the reader stopped", "eval": None},
            ]},
        ]}  # fmt: skip
        runs = root / "derived" / "runs"
        runs.mkdir(parents=True, exist_ok=True)
        (runs / "20261225T000000Z.json").write_text(json.dumps(report))
        (runs / "20261225T000000Z.events.jsonl").write_text("")
        return 0

    done = curate.curate(papers, schema_file, out, run, archive=fetched)
    assert done == {"database": str(out / "scores.sqlite"), "report": str(out / "report.md"), "papers": 1, "rows": 1,
                    "entities": 1, "collected": 3, "asked": 6}  # fmt: skip
    # only the article files that were fetched are handed on, and a work found twice is listed once
    works = [json.loads(line) for line in (out / "works.jsonl").read_text().splitlines()]
    assert [(w["work_id"], [f["role"] for f in w["files"]]) for w in works] == [
        ("pmc:PMC1", ["article-xml"]), ("pmc:PMC2", ["article-xml"]),
    ]  # fmt: skip
    assert (out / "objects" / SHA).read_text() == "<article/>" and works[0]["files"][0]["media_type"].endswith("xml")
    assert calls[0][:1] == ["run"] and "--schema-only" in calls[0] and str(out / "works.jsonl") in calls[0]
    assert sqlite3.connect(out / "scores.sqlite").execute("select tool, value from score").fetchall() == [
        ("Tool A", "0.9")
    ]
    assert len(list((out / "rows").glob("*.jsonl"))) == 1
    report = (out / "report.md").read_text()
    assert "6 papers asked for, 3 collected, 1 gave rows. The database holds 1 rows and 1 entities." in report
    assert "| pmc:PMC1 | archived | 2 | 1 | 1 | 0 |" in report and "| PMC7 | not_found |  |  |  |  |" in report
    assert "- pmc:PMC2: stage rows error. the reader stopped" in report
    assert "- pmc:PMC2: prints no table in the files collected, so it gave no rows." in report
    assert "- pmc:PMC5: not collected (not_found). no article file among the files fetched" in report
    assert "- PMC9: not collected (error). OSError: no network" in report
    # a second run fetches nothing that was fetched before
    asked: list[str] = []
    curate.curate(papers, schema_file, out, run, archive=lambda r, f: asked.append(r) or fetched(r, f))
    assert asked == ["PMC7", "PMC9"]


def test_nothing_collected_runs_nothing_and_says_so(tmp_path: Path) -> None:
    schema_file = tmp_path / "scores.json"
    schema_file.write_text(json.dumps(SCHEMA))
    papers = tmp_path / "papers.txt"
    papers.write_text("PMC7\n")
    done = curate.curate(papers, schema_file, tmp_path / "out", lambda args: 1 / 0, archive=fetched)
    assert (done["rows"], done["collected"], done["asked"]) == (0, 0, 1)
    assert "What failed" in (tmp_path / "out" / "report.md").read_text()
    assert curate.report([], {}, {}, tmp_path).count("\n") == 6  # nothing asked: no list of failures


def test_papers_are_collected_from_open_sources_without_a_model(tmp_path: Path, monkeypatch) -> None:
    from kb.archive_agent import agent

    seen = []

    def stage(asked) -> int:
        seen.append(asked)
        Path(asked.out).mkdir(parents=True)
        (Path(asked.out) / "manifest.json").write_text(json.dumps({"status": "archived"}))
        return 0

    monkeypatch.setattr(agent, "cmd_stage", stage)
    assert curate.from_open_sources("PMC1", tmp_path / "one") == {"status": "archived"}
    assert (seen[0].paper, seen[0].no_browser, seen[0].upload, seen[0].cap_usd) == ("PMC1", True, False, 0.0)


def test_the_command_and_a_run_of_the_schema_stages_alone(tmp_path: Path, monkeypatch, capsys) -> None:
    def fake(papers, schema, out, run, cap_usd, workers):
        out.mkdir()
        (out / "report.md").write_text("the report")
        return {"rows": int(papers.name == "some.txt")}

    monkeypatch.setattr(curate, "curate", fake)
    monkeypatch.delenv("PIPELINE_ROWS", raising=False)
    args = ["curate", "--schema", "s.json", "--model", "fake:reader"]
    assert cli.main([*args, "--papers", "some.txt", "--out", str(tmp_path / "a")]) == 0
    assert "the report" in capsys.readouterr().out and cli.os.environ["PIPELINE_ROWS"] == "fake:reader"
    assert cli.main([*args, "--papers", "none.txt", "--out", str(tmp_path / "b")]) == 1
    monkeypatch.delenv("PIPELINE_ROWS")

    made: list[Fake] = []

    def stages() -> list[Fake]:
        made[:] = [Fake("archive"), Fake("structure", ("archive",)), Fake("extract", ("structure",))]
        return made

    monkeypatch.setattr(cli, "default", stages)
    monkeypatch.setattr(cli, "RowsStage", lambda path, figures=False: Fake("rows", ("structure",)))
    works = tmp_path / "works.jsonl"
    works.write_text(make_work("doi:10.1/a").model_dump_json() + "\n")
    run = ["run", "--works", str(works), "--all", "--schema", "s.json", "--schema-only", "--root", str(tmp_path / "r")]
    assert cli.main(run) == 0 and [s.calls for s in made] == [1, 1, 0, 1]

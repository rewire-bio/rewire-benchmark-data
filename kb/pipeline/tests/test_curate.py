"""`pipeline curate`: a list of papers and a schema file in, a database and a report out."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from kb.pipeline import cli, curate, database, graph
from kb.pipeline import schema as schema_mod
from kb.pipeline.agent import propose
from kb.pipeline.agent.harness import Runner
from kb.pipeline.contracts import Envelope, FieldValue, Row, Rows
from kb.pipeline.stages import rows as rows_stage
from kb.pipeline.store import Store
from kb.pipeline.structure.model import Address
from kb.pipeline.tests.conftest import Fake, make_work
from kb.pipeline.tests.test_agent import plain_server, result, scripted
from kb.pipeline.tests.test_rows import SCHEMA, table_and_document

__all__ = ["plain_server"]

SHA = "a" * 64


def fetched(request: str, folder: Path) -> dict:
    """An archive agent that finds PMC1 and PMC2 (PMC2 twice under one work id), and nothing else."""
    if request == "PMC9":
        raise OSError("no network")
    folder.mkdir(parents=True, exist_ok=True)
    if request == "PMC7":  # the agent writes a manifest for a paper it does not find, too
        missing = {"status": "not_found", "work_id": None, "reason": "no full text passed the byte check"}
        (folder / "manifest.json").write_text(json.dumps(missing))
        return missing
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


def test_a_list_of_papers_becomes_a_database_and_a_report(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("PIPELINE_ROWS", "fake:reader")
    monkeypatch.delenv("PIPELINE_TABLE_READER", raising=False)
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
    assert "--figures" not in calls[0] and "read from a figure" not in (out / "report.md").read_text()
    assert done == {"database": str(out / "scores.sqlite"), "report": str(out / "report.md"), "papers": 1, "rows": 1,
                    "entities": 1, "collected": 3, "asked": 6, "schema": str(schema_file)}  # fmt: skip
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
    assert (
        "The knowledge graph is in graph/, one Parquet file for each table: 1 works, 1 entities, 1 statements, "
        in report
    )
    assert "ids in the graph point at no row" not in report and (out / "graph" / "statement_score.parquet").is_file()
    rows = database.stored_rows(out / "root", sha)
    monkeypatch.setattr(graph, "loose", lambda tables: ["evidence: statement st:none"])
    bad = {"addresses": 1, "resolve": 0, "without_address": 0}
    monkeypatch.setattr(
        graph, "check", lambda tables, original: {**bad, "wrong": [("st:1", "value", str(original("0")))]}
    )
    told = curate.graphed(out, schema_mod.load(schema_file)[0], rows, [])
    assert "1 ids in the graph point at no row (the first of them):\n\n- evidence: statement st:none\n" in told
    assert "- st:1, value: None\n" in told
    monkeypatch.setattr(graph, "write", lambda tables, folder, schema=None: 1 / 0)
    assert curate.graphed(out, schema_mod.load(schema_file)[0], rows, []) == (
        "\nThe knowledge graph was not written (ZeroDivisionError: division by zero).\n"
    )
    monkeypatch.undo()
    monkeypatch.setenv("PIPELINE_ROWS", "fake:reader")
    monkeypatch.delenv("PIPELINE_TABLE_READER", raising=False)
    assert "| pmc:PMC1 | archived | 2 | 1 | 1 | 0 |" in report and "| PMC7 | not_found |  |  |  |  |" in report
    assert "- pmc:PMC2: stage rows error. the reader stopped" in report
    assert "- pmc:PMC2: prints no table in the files collected, and no record was read from its text" in report

    # a paper read from its text is not listed as giving nothing, and one with tables but no rows says so
    def paper(work_id: str, tables: int, rows: int) -> dict:
        scored = [("structure", {"tables": tables}), ("rows", {"tables_with_records": 0, "rows": rows})]
        stages = [{"stage": s, "status": "ok", "eval": {"metrics": m}} for s, m in scored]
        return {"work_id": work_id, "stages": stages}

    got = [{"work_id": w, "request": w, "status": "archived", "reason": ""} for w in ("pmc:PMC1", "pmc:PMC2")]
    told = curate.report(got, {"papers": [paper("pmc:PMC1", 0, 4), paper("pmc:PMC2", 3, 0)]}, {}, out)
    assert "pmc:PMC1:" not in told and "- pmc:PMC2: has no table that holds a record, and no record" in told
    assert "- pmc:PMC5: not collected (not_found). no article file among the files fetched" in report
    assert "- PMC9: not collected (error). OSError: no network" in report
    # a second run fetches nothing that was fetched before, and asks again for what was not found
    asked: list[str] = []
    seen_readers: list[str | None] = []
    assert "PIPELINE_TABLE_READER" not in curate.os.environ  # no reader that can read a page was named
    monkeypatch.setenv("PIPELINE_ROWS", "subscription:some-model")

    def run_capture(args: list[str]) -> None:
        seen_readers.append(curate.os.environ.get("PIPELINE_TABLE_READER"))
        run(args)

    curate.curate(papers, schema_file, out, run_capture, archive=lambda r, f: asked.append(r) or fetched(r, f))
    assert asked == ["PMC7", "PMC9"]
    assert seen_readers == ["subscription:some-model"]
    assert "PIPELINE_TABLE_READER" not in curate.os.environ  # restored in finally
    monkeypatch.setenv("PIPELINE_TABLE_READER", "subscription:pinned")
    curate.curate(papers, schema_file, out, run_capture, archive=lambda r, f: asked.append(r) or fetched(r, f))
    assert seen_readers[-1] == "subscription:pinned"
    assert curate.os.environ["PIPELINE_TABLE_READER"] == "subscription:pinned"
    assert curate.table_reader_model("openrouter:deepseek/deepseek-v4.1-flash") == "deepseek/deepseek-v4.1-flash"
    assert curate.table_reader_model("anthropic:claude-sonnet-5-5") == "anthropic/claude-sonnet-5.5"
    assert curate.table_reader_model("anthropic:unknown-model") == "anthropic/unknown-model"
    assert curate.table_reader_model("subscription:some-model") == "subscription:some-model"


def test_supplements_the_pipeline_reads_are_handed_on_when_asked(tmp_path: Path) -> None:
    def archive(request: str, folder: Path) -> dict:
        folder.mkdir(parents=True)
        names = ["article.xml", "supplement.xlsx", "supplement.pdf", "supplement-2.CSV", "data.zip", "movie.mp4"]
        files = []
        for n, name in enumerate(names):
            (folder / name).write_text(name)
            role = "article-xml" if n == 0 else "supplement"
            size = curate.SUPPLEMENT_BYTES + 1 if name == "data.zip" else 5
            files.append({"key": name, "role": role, "sha256": f"{n:064d}", "bytes": size})
        manifest = {"status": "archived", "work_id": "pmc:PMC1", "title": "A paper", "files": files}
        (folder / "manifest.json").write_text(json.dumps(manifest))
        return manifest

    def roles(out: Path) -> list[str]:
        return [f["sha256"][-1] for f in json.loads((out / "works.jsonl").read_text())["files"]]

    curate.collect(["PMC1"], tmp_path / "plain", archive)
    assert roles(tmp_path / "plain") == ["0"]
    curate.collect(["PMC1"], tmp_path / "more", archive, supplements=True)
    assert roles(tmp_path / "more") == ["0", "1", "2", "3"]  # not the file over the size cap or the film
    # the files fetched before are looked at again when supplements are asked for later
    curate.collect(["PMC1"], tmp_path / "plain", lambda *a: 1 / 0, supplements=True)
    assert roles(tmp_path / "plain") == ["0", "1", "2", "3"]


def test_a_full_listing_in_a_supplement_is_left_out_of_the_database(tmp_path: Path) -> None:
    def place(file: str) -> Address:
        return Address(file=file, kind="xpath", value="/a", exact="1")

    def rows_of(table: str, file: str, n: int) -> list[Row]:
        value = FieldValue(value="1", printed_at=[place(file)])
        return [Row(table="score", source_table=table, region=0, fields={"value": value}) for _ in range(n)]

    files = [{"sha256": "a" * 64, "role": "article-xml"}, {"sha256": "b" * 64, "role": "supplement"}]
    (tmp_path / "works.jsonl").write_text(json.dumps({"work_id": "pmc:PMC1", "files": files}) + "\n")
    told = Row(table="score", source_table="p1", region=0, fields={"value": FieldValue(value="1", given=True)})
    held = [*rows_of("t1", "a" * 64, 5), *rows_of("t2", "b" * 64, 5), *rows_of("t3", "b" * 64, 2), *[told] * 4]
    paper = Rows(work_id="pmc:PMC1", schema_name="scores", schema_sha256="0" * 64, rows=held)
    small = Rows(work_id="pmc:PMC2", schema_name="scores", schema_sha256="0" * 64, rows=rows_of("t2", "b" * 64, 3))
    kept, left = curate.without_listings([paper, small], tmp_path, 3)
    # the article's table and the text are kept whatever their size; of the supplement, only the small table
    assert [r.source_table for r in kept[0].rows] == ["t1"] * 5 + ["t3"] * 2 + ["p1"] * 4 and kept[1] is small
    assert left == [("pmc:PMC1", "t2", 5)]
    assert curate.without_listings([paper], tmp_path, 0) == ([paper], [])
    # the run says what it left out
    schema_file = tmp_path / "scores.json"
    schema_file.write_text(json.dumps(SCHEMA))
    _, sha = schema_mod.load(schema_file)
    listed = tmp_path / "papers.txt"
    listed.write_text("PMC1\n")

    def archive(request: str, folder: Path) -> dict:
        folder.mkdir(parents=True)
        for name in ("article.xml", "supplement.csv"):
            (folder / name).write_text(name)
        made = [{"key": "article.xml", "role": "article-xml", "sha256": "a" * 64, "bytes": 5},
                {"key": "supplement.csv", "role": "supplement", "sha256": "b" * 64, "bytes": 5}]  # fmt: skip
        return {"status": "archived", "work_id": "pmc:PMC1", "title": "A paper", "files": made}

    def run(args: list[str]) -> int:
        payload = paper.model_copy(update={"schema_sha256": sha}).model_dump(mode="json")
        env = Envelope(stage="rows", version="v1", work_id="pmc:PMC1", input_sha256="0" * 64, status="ok",
                       created_at="2026-12-25T00:00:00Z", payload=payload)  # fmt: skip
        Store(Path(args[args.index("--root") + 1])).write("rows", env)
        return 0

    out = tmp_path / "out"
    done = curate.curate(listed, schema_file, out, run, archive=archive, supplements=True, supplement_rows=3)
    assert done["rows"] == 11
    text = (out / "report.md").read_text()
    assert "1 supplementary tables gave more than 3 rows each" in text and "- pmc:PMC1: table t2, 5 rows" in text


def test_figures_are_read_when_asked_and_the_report_counts_their_rows(tmp_path: Path) -> None:
    schema_file = tmp_path / "scores.json"
    schema_file.write_text(json.dumps(SCHEMA))
    _, sha = schema_mod.load(schema_file)
    listed = tmp_path / "papers.txt"
    listed.write_text("PMC1\n")
    calls: list[list[str]] = []

    def run(args: list[str]) -> int:
        calls.append(args)
        drawn = {"value": FieldValue(value="0.9", origin="figure", records=["figure-values:f1"]),
                 "tool": FieldValue(value="Tool A", given=True)}  # fmt: skip
        printed = {"value": FieldValue(value="0.8", given=True), "tool": FieldValue(value="Tool B", given=True)}
        rows = [Row(table="score", source_table=t, region=0, fields=f) for t, f in (("Fig. 2", drawn), ("t1", printed))]
        payload = Rows(work_id="pmc:PMC1", schema_name="scores", schema_sha256=sha, rows=rows).model_dump(mode="json")
        env = Envelope(stage="rows", version="v1", work_id="pmc:PMC1", input_sha256="0" * 64, status="ok",
                       created_at="2026-12-25T00:00:00Z", payload=payload)  # fmt: skip
        Store(Path(args[args.index("--root") + 1])).write("rows", env)
        return 0

    out = tmp_path / "out"
    assert curate.curate(listed, schema_file, out, run, archive=fetched, figures=True)["rows"] == 2
    assert calls[0][-1] == "--figures"
    assert "1 rows hold a value read from a figure" in (out / "report.md").read_text()
    origin = sqlite3.connect(out / "scores.sqlite").execute("select origin from source where field = 'value'")
    assert sorted(str(o) for (o,) in origin) == ["None", "figure"]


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
    asked: list[bool] = []
    seen_env: list[tuple[str | None, str | None]] = []

    def fake(
        papers, schema, out, run, cap_usd, workers, wanted, supplements, supplement_rows, figures, knowledge, index
    ):
        out.mkdir()
        (out / "report.md").write_text("the report")
        asked.append(supplements or figures or bool(knowledge))
        seen_env.append((cli.os.environ.get("PIPELINE_ROWS"), cli.os.environ.get("LLM_PROVIDER")))
        return {"rows": int(papers.name == "some.txt")}

    monkeypatch.setattr(curate, "curate", fake)
    monkeypatch.delenv("PIPELINE_ROWS", raising=False)
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    args = ["curate", "--schema", "s.json", "--model", "fake:reader"]
    assert cli.main([*args, "--papers", "some.txt", "--out", str(tmp_path / "a")]) == 0
    assert "the report" in capsys.readouterr().out and seen_env[-1] == ("fake:reader", None)
    assert "PIPELINE_ROWS" not in cli.os.environ
    assert cli.main([*args, "--papers", "none.txt", "--out", str(tmp_path / "b"), "--no-supplements"]) == 1
    assert asked == [True, False]
    assert cli.main([*args, "--papers", "some.txt", "--out", str(tmp_path / "c"), "--figures"]) == 0
    assert asked[-1] and seen_env[-1] == ("fake:reader", None)
    assert cli.main(["curate", "--schema", "s.json", "--model", "subscription:s", "--papers", "some.txt",
                     "--out", str(tmp_path / "d"), "--figures"]) == 0  # fmt: skip
    assert seen_env[-1] == ("subscription:s", "subscription") and "LLM_PROVIDER" not in cli.os.environ
    monkeypatch.setenv("PIPELINE_ROWS", "preset:reader")
    monkeypatch.setenv("LLM_PROVIDER", "openrouter")
    assert cli.main([*args, "--papers", "some.txt", "--out", str(tmp_path / "e"), "--figures"]) == 0
    assert seen_env[-1] == ("preset:reader", "openrouter")
    assert cli.os.environ["PIPELINE_ROWS"] == "preset:reader" and cli.os.environ["LLM_PROVIDER"] == "openrouter"

    made: list[Fake] = []

    def stages() -> list[Fake]:
        made[:] = [Fake("archive"), Fake("structure", ("archive",)), Fake("extract", ("structure",))]
        return made

    monkeypatch.setattr(cli, "default", stages)
    monkeypatch.setattr(cli, "RowsStage", lambda path, figures=False, text=False: Fake("rows", ("structure",)))
    works = tmp_path / "works.jsonl"
    works.write_text(make_work("doi:10.1/a").model_dump_json() + "\n")
    run = ["run", "--works", str(works), "--all", "--schema", "s.json", "--schema-only", "--root", str(tmp_path / "r")]
    assert cli.main(run) == 0 and [s.calls for s in made] == [1, 1, 0, 1]


def test_a_schema_is_proposed_from_the_tables_the_papers_print(tmp_path: Path) -> None:
    _, document = table_and_document()
    bare = document.model_copy(update={"tables": []})
    papers = [("No tables", bare), ("A paper", document)]
    shown = propose.shown(papers)
    assert (
        shown.index("Paper 1: A paper") < shown.index("Paper 2: No tables") and "(no table in the files read)" in shown
    )
    assert "Accuracy of callers" in shown and "rows in all)" in shown
    bad = {**SCHEMA, "name": "Not A Name"}
    script = [
        ("schema", {"schema": bad}),
        ("schema", {"schema": "{not json"}),
        ("schema", {"schema": json.dumps(SCHEMA)}),
    ]
    seen: list = []
    runner = Runner(tmp_path, 0.0, "local", "glm-4.7-flash", query=scripted(script, result(cost=0.0), seen))
    made = propose.propose(papers, runner, "scores of tools")
    assert made is not None and made.name == "scores" and list(made.tables) == ["score", "tool"]
    assert [t.name for t in seen[0].mcp_servers["task"]["tools"]] == ["schema"]
    task = propose.task(papers, "scores of tools")
    assert task.prompt.startswith("What the person wants from these papers: scores of tools\n\n## Paper 1")
    assert propose.task(papers).prompt.startswith("## Paper 1") and task.extra != propose.task(papers).extra
    # a session that gives no schema proposes none
    silent = Runner(tmp_path / "s", 0.0, "local", "glm-4.7-flash", query=scripted([], result(cost=0.0)))
    assert propose.propose(papers, silent) is None


def read_as(document) -> Envelope:
    payload = {"document": document.model_dump(mode="json")}
    return Envelope(stage="structure", version="v1", work_id="pmc:PMC1", input_sha256="0" * 64, status="ok",
                    created_at="2026-12-25T00:00:00Z", payload=payload)  # fmt: skip


def test_a_run_given_no_schema_proposes_one_keeps_it_and_fills_it(tmp_path: Path, monkeypatch) -> None:
    _, document = table_and_document()
    papers = tmp_path / "papers.txt"
    papers.write_text("PMC1\nPMC7\n")
    out = tmp_path / "out"
    runs: list[list[str]] = []

    def run(args: list[str]) -> int:
        runs.append(args)
        if "--to" in args:  # the run that reads the papers: store what one of them prints
            Store(Path(args[args.index("--root") + 1])).write("structure", read_as(document))
        return 0

    asked: list = []

    def proposer(shown, wanted, cap_usd):
        asked.append(([title for title, _ in shown], wanted, cap_usd))
        return schema_mod.Schema.model_validate(SCHEMA)

    done = curate.curate(papers, None, out, run, archive=fetched, wanted="scores", propose=proposer, cap_usd=2.0)
    assert (
        done["schema"] == str(out / "schema.json") and json.loads((out / "schema.json").read_text())["name"] == "scores"
    )
    assert asked == [(["A paper"], "scores", 2.0)]
    assert ["--to" in r for r in runs] == [True, False] and str(out / "schema.json") in runs[1]
    assert runs[0][runs[0].index("--cap-usd") + 1] == "0"
    # the file is there now, perhaps edited: a second run fills it and proposes nothing
    curate.curate(papers, None, out, run, archive=fetched, propose=lambda *a: 1 / 0)
    assert len(runs) == 3 and "--to" not in runs[2]
    runs_cap: list[list[str]] = []
    monkeypatch.setenv("PIPELINE_TABLE_READER", "deepseek/deepseek-v4.1-flash")
    curate.curate(
        papers, None, tmp_path / "with_reader", lambda args: runs_cap.append(args) or run(args),
        archive=fetched, wanted="scores", propose=proposer, cap_usd=3.0,
    )  # fmt: skip
    assert runs_cap[0][runs_cap[0].index("--cap-usd") + 1] == "3.0"
    monkeypatch.delenv("PIPELINE_TABLE_READER", raising=False)
    # no table in any paper, or no reader: nothing to propose
    for n, proposer in enumerate([lambda *a: None, None]):
        other = tmp_path / f"none{n}"
        doc = document if proposer else document.model_copy(update={"tables": []})

        def read(args: list[str], doc=doc) -> int:
            Store(Path(args[args.index("--root") + 1])).write("structure", read_as(doc))
            return 0

        try:
            curate.curate(papers, None, other, read, archive=fetched, propose=proposer or (lambda *a: 1 / 0))
            raise AssertionError("a run with no schema went on")
        except SystemExit as stop:
            assert "no schema could be proposed" in str(stop)

    # the reader that proposes is the one that fits tables
    monkeypatch.delenv("PIPELINE_ROWS", raising=False)
    assert curate.by_the_reader([("A paper", document)], "", 0.0) is None
    monkeypatch.setenv("PIPELINE_ROWS", "local:glm-4.7-flash")
    made = Runner(tmp_path / "r", 0.0, "local", "glm-4.7-flash",
                  query=scripted([("schema", {"schema": SCHEMA})], result(cost=0.0)))  # fmt: skip
    from kb.pipeline.agent import step

    monkeypatch.setattr(step, "runner", lambda provider, model, cache, cap: made)
    assert curate.by_the_reader([("A paper", document)], "", 0.0).name == "scores"
    assert rows_stage.chosen() == ("local", "glm-4.7-flash")

"""Names that denote one thing: the session that says so, the database built from it, and the run."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from kb.pipeline import cli, curate, database
from kb.pipeline import schema as schema_mod
from kb.pipeline.agent import same, step
from kb.pipeline.agent.harness import Runner
from kb.pipeline.contracts import Envelope, Rows
from kb.pipeline.store import Store
from kb.pipeline.tests.test_agent import plain_server, result, scripted
from kb.pipeline.tests.test_curate import fetched, read_as
from kb.pipeline.tests.test_rows import SCHEMA, a_row, table_and_document

__all__ = ["plain_server"]

KINDS = {
    "tool": [{"name": "Tool A", "papers": 2, "rows": 5}, {"name": "TA", "papers": 1, "rows": 2},
             {"name": "Tool A v2", "papers": 1, "rows": 1}],
    "dataset": [{"name": "Set F", "papers": 1, "rows": 1}],
}  # fmt: skip
GROUP = {"kind": "tool", "names": ["Tool A", "TA"], "why": "TA is  its short form"}


def papers_of(sha: str) -> list[Rows]:
    one = [a_row("score", value="0.9", tool="Tool A", data="Set F"), a_row("score", value="0.8", tool="Tool A v2")]
    two = [a_row("score", value="0.7", tool="TA"), a_row("tool", name="tool a")]
    return [
        Rows(work_id="doi:10.1/a", schema_sha256=sha, rows=one),
        Rows(work_id="doi:10.1/b", schema_sha256=sha, rows=two),
    ]


def test_a_group_is_names_of_one_kind_as_listed_each_used_once() -> None:
    def made(taken=(), **args):
        return same.group_of({**GROUP, **args}, KINDS, set(taken))

    assert made() == {"kind": "tool", "names": ["Tool A", "TA"], "why": "TA is its short form"}
    assert "no kind 'tools'; the kinds are dataset, tool" in made(kind="tools")
    assert "names is a list" in made(names="Tool A")
    assert "not listed under tool: Set F" in made(names=["Tool A", "Set F"])
    assert "two or more different names" in made(names=["TA", "TA"])
    assert "already in a group: TA" in made(taken=[("tool", "TA")])
    text = same.shown(KINDS, [("TA", "Tool A")])
    assert "## Kind: tool\n\n- Tool A (2 papers, 5 rows)" in text and text.endswith(
        "## The papers define\n\n- TA: Tool A"
    )
    assert "define" not in same.shown(KINDS, [])


def test_the_session_gives_its_groups_and_is_not_asked_when_no_kind_has_two_names(tmp_path: Path) -> None:
    script = [("same", {**GROUP, "names": ["Tool A", "Tool B"]}), ("same", GROUP), ("same", GROUP), ("done", {})]
    seen: list = []
    runner = Runner(tmp_path, 0.0, "local", "glm-4.7-flash", query=scripted(script, result(cost=0.0), seen))
    assert same.groups(KINDS, [], runner) == [{**GROUP, "why": "TA is its short form"}]
    assert [t.name for t in seen[0].mcp_servers["task"]["tools"]] == ["same", "done"]
    never = Runner(tmp_path / "n", 0.0, "local", "glm-4.7-flash", query=lambda *a, **k: 1 / 0)
    assert same.groups({"dataset": KINDS["dataset"]}, [], never) == []


def test_the_database_holds_a_group_as_one_entity_under_its_first_name(tmp_path: Path) -> None:
    schema = schema_mod.Schema.model_validate(SCHEMA)
    papers = papers_of("0" * 64)
    assert database.names(schema, papers)["tool"] == [
        {"name": "Tool A", "papers": 2, "rows": 2}, {"name": "TA", "papers": 1, "rows": 1},
        {"name": "Tool A v2", "papers": 1, "rows": 1},
    ]  # fmt: skip
    out = tmp_path / "db.sqlite"
    assert database.write(schema, papers, out)["entities"] == 4
    renamed = {**GROUP, "names": ["TA", "Tool A"]}
    assert database.write(schema, papers, out, iter([renamed]))["entities"] == 3
    db = sqlite3.connect(out)
    assert db.execute("select name, papers, rows from entity where kind = 'tool' order by rows").fetchall() == [
        ("Tool A v2", 1, 1), ("TA", 2, 3),
    ]  # fmt: skip
    ids = db.execute('select tool, tool_entity from "score" order by row_id').fetchall()
    assert ids[0][1] == ids[2][1] != ids[1][1]
    assert db.execute('select name_entity from "tool"').fetchall() == [(ids[0][1],)]
    spellings = db.execute("select printed from entity_name where entity_id = ? order by 1", (ids[0][1],)).fetchall()
    assert [s[0] for s in spellings] == ["TA", "Tool A", "tool a"]


def test_a_run_asks_once_which_names_are_one_thing_and_keeps_the_answer(tmp_path: Path, monkeypatch, capsys) -> None:
    schema_file = tmp_path / "scores.json"
    schema_file.write_text(json.dumps(SCHEMA))
    _, sha = schema_mod.load(schema_file)
    _, document = table_and_document()
    document.passages[0].text = "We compare Tool A (TA) with the Other Tool (OT)."
    listed = tmp_path / "papers.txt"
    listed.write_text("PMC1\nPMC7\n")
    out = tmp_path / "out"

    def run(args: list[str]) -> int:
        store = Store(Path(args[args.index("--root") + 1]))
        store.write("structure", read_as(document))
        for n, rows in enumerate(papers_of(sha)):
            store.write("rows", Envelope(stage="rows", version="v1", work_id=rows.work_id, input_sha256=str(n),
                                         status="ok", created_at="2026-12-25", payload=rows.model_dump()))  # fmt: skip
        return 0

    asked: list = []

    def said(kinds, defined, cap_usd):
        asked.append((sorted(kinds), defined, cap_usd))
        return [GROUP]

    done = curate.curate(listed, schema_file, out, run, archive=fetched, same=said, cap_usd=2.0)
    assert done["entities"] == 3 and asked == [(["dataset", "tool"], [("TA", "Tool A")], 2.0)]
    assert json.loads((out / "same-names.json").read_text()) == [GROUP]
    stored = out / "root" / "derived" / "same-names"
    assert [json.loads(p.read_text()) for p in stored.glob("*.json")] == [[GROUP]]
    report = (out / "report.md").read_text()
    assert "2 names were joined into 1 entities" in report and "- tool: Tool A = TA. TA is  its short form" in report
    # the file is there now, perhaps edited: a second run uses it and asks nothing
    (out / "same-names.json").write_text("[]")
    again = curate.curate(listed, schema_file, out, run, archive=fetched, same=lambda *a: 1 / 0)
    assert again["entities"] == 4 and "were joined" not in (out / "report.md").read_text()
    # a session that fails costs the joining, not the database, and the next run asks again
    (out / "same-names.json").unlink()

    def stopped(*args):
        raise RuntimeError("usage limit reached")

    failed = curate.curate(listed, schema_file, out, run, archive=fetched, same=stopped)
    assert failed["entities"] == 4 and not (out / "same-names.json").exists()
    assert "were not joined: the session failed (RuntimeError: usage limit reached)" in (out / "report.md").read_text()
    # the database command takes the same file
    (out / "same-names.json").write_text(json.dumps([GROUP]))
    args = ["database", "--root", str(out / "root"), "--schema", str(schema_file), "--out", str(tmp_path / "d.sqlite")]
    assert cli.main([*args, "--same", str(out / "same-names.json")]) == 0
    assert json.loads(capsys.readouterr().out.strip().splitlines()[-1])["entities"] == 3
    assert cli.main(args) == 0 and json.loads(capsys.readouterr().out.strip().splitlines()[-1])["entities"] == 4
    # the reader that says so is the one that fits tables; with none set, nothing is joined
    monkeypatch.delenv("PIPELINE_ROWS", raising=False)
    assert curate.said_by_the_reader(KINDS, [], 0.0) == []
    monkeypatch.setenv("PIPELINE_ROWS", "local:glm-4.7-flash")
    made = Runner(tmp_path / "r", 0.0, "local", "glm-4.7-flash",
                  query=scripted([("same", GROUP), ("done", {})], result(cost=0.0)))  # fmt: skip
    monkeypatch.setattr(step, "runner", lambda provider, model, cache, cap: made)
    assert curate.said_by_the_reader(KINDS, [], 0.0)[0]["names"] == ["Tool A", "TA"]

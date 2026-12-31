"""Names that denote one thing: the session that says so, the database built from it, and the run."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

from kb.pipeline import cli, curate, database
from kb.pipeline import schema as schema_mod
from kb.pipeline.agent import same, step
from kb.pipeline.contracts import Envelope, Fit, Rows
from kb.pipeline.store import Store
from kb.pipeline.tests.test_agent import plain_server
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


class Asked:
    """A runner that answers each session from a table of {name: the listed names that are the same}."""

    def __init__(self, same: dict[str, list[str]]):
        self.same, self.tasks = same, []

    def run(self, task) -> dict:
        self.tasks.append(task)
        name = task.prompt.splitlines()[1].removeprefix("Name: ")
        return {"answers": [{"names": self.same[name], "why": f"as {name}"}] if name in self.same else []}


def test_the_pairs_worth_asking_about_are_listed_by_code_in_a_fixed_order() -> None:
    names = ["Tool A", "TA", "Tool A v2", "Other", "Tool Alpha (Smith et al., 2020)", "Alpha of Smith", "Otter", "12"]
    kinds = {"tool": [{"name": n, "papers": 1, "rows": 1} for n in names], "dataset": KINDS["dataset"]}
    found = same.candidates(kinds, [("OT", "Other")], {"tool": {"Otter": "k1", "12": "k1", "Other": "k2"}})
    assert [(k, n) for k, n, _ in found] == [
        ("tool", "12"), ("tool", "Alpha of Smith"), ("tool", "TA"), ("tool", "Tool A"),
        ("tool", "Tool A v2"),
    ]  # fmt: skip
    beside = {n: b for _, n, b in found}
    assert beside["12"] == ["Otter"]  # the knowledge base counts the two under one name
    assert beside["Alpha of Smith"] == ["Tool Alpha (Smith et al., 2020)"]  # a word few names hold
    assert beside["TA"] == ["Tool A", "Tool A v2", "Tool Alpha (Smith et al., 2020)"]  # the initials of the words
    assert beside["Tool A"] == ["Tool A v2", "Tool Alpha (Smith et al., 2020)"]  # every word of one is in the other
    assert same.candidates({"tool": [*kinds["tool"][3:4], {"name": "OT"}, {"name": "()"}]}, [("OT", "Other")], {}) == [
        ("tool", "OT", ["Other"])  # a paper defines the short form; a name with no letter is beside nothing
    ]
    cited = [
        {"name": n} for n in ["ABC (Smith et al., 2020)", "Long Name (Smith et al., 2020)*", "Zed [7]", "Yon (2020b)"]
    ]
    assert same.candidates({"tool": cited}, [], {}) == [
        ("tool", "ABC (Smith et al., 2020)", ["Long Name (Smith et al., 2020)*"])  # the same citation ends both
    ]
    short = [{"name": n} for n in ["Acc", "Accuracy", "accuracies", "Rec.", "R", "Xyz"]]
    assert [(n, b) for _, n, b in same.candidates({"metric": short}, [], {})] == [
        ("Acc", ["Accuracy", "accuracies"]), ("Accuracy", ["accuracies"]), ("R", ["Rec."]),
    ]  # fmt: skip


def test_a_name_is_put_beside_its_candidates_and_the_answer_names_only_those() -> None:
    import asyncio

    made = same.task("tool", "TA", ["Tool A", "Tool A v2"], ["a paper defines TA as Tool A"])
    assert made.prompt == (
        "Kind: tool\nName: TA\n\nNames it might be the same as:\n- Tool A\n- Tool A v2\n\n"
        "What is known about these names:\n- a paper defines TA as Tool A"
    )
    assert "known" not in same.task("tool", "TA", ["Tool A"], []).prompt
    assert same.task("tool", "TA", ["Tool A"], [], ["TA: in a paper"]).prompt.endswith(
        "- Tool A\n\nWhere the names are printed:\n- TA: in a paper"
    )

    def call(**args) -> str:
        return asyncio.run(made.tools[0].handler(args))["content"][0]["text"]

    assert "not listed: Tool B" in call(names=["Tool A", "Tool B"], why="")
    assert "names is a list" in call(names="Tool A", why="") and made.answers == []
    assert call(names=["Tool A", "Tool A"], why="short  form") == "Recorded."
    assert call(names=[], why="none") == "Recorded." and made.answers == [{"names": [], "why": "none"}]


def test_the_names_said_to_be_the_same_are_closed_into_groups_under_the_most_printed() -> None:
    names = [("Tool A", 5), ("TA", 2), ("Tool A v2", 1), ("Tool A (Smith, 2020)", 1)]
    kinds = {"tool": [{"name": n, "papers": 1, "rows": r} for n, r in names], "dataset": KINDS["dataset"]}
    runner = Asked({"TA": ["Tool A"], "Tool A": ["Tool A (Smith, 2020)"], "Tool A (Smith, 2020)": []})
    found = same.groups(kinds, [("TA", "Tool A")], runner)
    assert found == [{"kind": "tool", "names": ["Tool A", "TA", "Tool A (Smith, 2020)"], "why": "as TA"}]
    asked = {t.prompt.splitlines()[1]: t.prompt for t in runner.tasks}
    assert sorted(asked) == [
        "Name: TA",
        "Name: Tool A",
        "Name: Tool A (Smith, 2020)",
    ]  # "Tool A v2" comes last: none after it
    assert "- a paper defines TA as Tool A" in asked["Name: TA"]
    assert same.groups({"dataset": KINDS["dataset"]}, [], Asked({})) == []


def test_a_knowledge_base_gives_candidates_and_evidence_through_the_read_api() -> None:
    held = {
        "Tool A": {
            "key": "toola",
            "papers": 7,
            "long_forms": [],
            "spellings": [{"text": "Tool A"}, {"text": "tool-a"}],
        },
        "TA": {"key": "toola", "papers": 3, "long_forms": [{"long": "Tool A"}], "spellings": []},
        "Zed": {"key": ""},
    }

    class Base:
        def call(self, operation: str, args: dict) -> dict:
            assert operation == "corpus_name"
            return held[args["name"]]  # a name it does not hold raises, as the operation does

    kinds = {"tool": [{"name": n, "papers": 1, "rows": 1} for n in ["Tool A", "TA", "Zed", "Quux"]]}
    keys, said = same.known_names(kinds, Base())
    assert keys == {"tool": {"Tool A": "toola", "TA": "toola"}}
    assert said == {
        "TA": ["TA: printed in 3 papers there; papers spell it out as Tool A"],
        "Tool A": ["Tool A: printed in 7 papers there; also written tool-a"],
    }
    assert same.known_names(kinds, None) == ({}, {})

    import urllib.error

    class HttpErrBase:
        def __init__(self, code: int):
            self.code = code
            self.calls = 0

        def call(self, operation: str, args: dict) -> dict:
            self.calls += 1
            raise urllib.error.HTTPError("http://x", self.code, "err", {}, None)  # type: ignore[arg-type]

    not_found = HttpErrBase(404)
    assert same.known_names(kinds, not_found) == ({}, {}) and not_found.calls == 4
    server_err = HttpErrBase(500)
    assert same.known_names(kinds, server_err) == ({}, {}) and server_err.calls == 1

    class UrlErrBase:
        calls = 0

        def call(self, operation: str, args: dict) -> dict:
            self.calls += 1
            raise urllib.error.URLError("down")

    down = UrlErrBase()
    assert same.known_names(kinds, down) == ({}, {}) and down.calls == 1
    runner = Asked({"TA": ["Tool A"]})
    assert same.groups(kinds, [], runner, Base())[0]["names"] == ["Tool A", "TA"]
    assert runner.tasks[0].prompt.endswith("- TA: printed in 3 papers there; papers spell it out as Tool A\n"
                                           "- Tool A: printed in 7 papers there; also written tool-a")  # fmt: skip


def test_the_database_holds_a_group_as_one_entity_under_its_first_name(tmp_path: Path) -> None:
    schema = schema_mod.Schema.model_validate(SCHEMA)
    papers = papers_of("0" * 64)
    listed = database.names(schema, papers)["tool"]
    assert listed[0]["seen"] == [
        "in doi:10.1/a, table t1; its rows have dataset Set F; other tool names in the table: Tool A v2",
        "in doi:10.1/b, table t1; other tool names in the table: TA",
    ]
    told = [p.model_copy(update={"fits": [Fit(table="t1", what="Scores of tools")]}) for p in papers] * 3
    seen = database.seen(schema, told)[("tool", "toola")]
    assert len(seen) == database.PLACES and seen[0].startswith("in doi:10.1/a, table t1 (Scores of tools); its rows")
    assert [{k: v for k, v in n.items() if k != "seen"} for n in listed] == [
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
    # given a knowledge base, the step that joins names is handed it
    (out / "same-names.json").unlink()
    handed: list = []
    with_base = curate.curate(listed, schema_file, out, run, archive=fetched, knowledge=str(out / "root"),
                              same=lambda kinds, defined, cap, base: handed.append(base.source) or [GROUP])  # fmt: skip
    assert with_base["entities"] == 3 and handed == [str(out / "root")]
    # the file is there now, perhaps edited: a second run uses it and asks nothing
    (out / "same-names.json").write_text("[]")
    again = curate.curate(listed, schema_file, out, run, archive=fetched, same=lambda *a: 1 / 0)
    assert again["entities"] == 4 and "were joined" not in (out / "report.md").read_text()
    # a legacy same-names.json without a seen sidecar is also kept untouched
    (out / "same-names.seen.json").unlink()
    kept_legacy = curate.curate(listed, schema_file, out, run, archive=fetched, same=lambda *a: 1 / 0)
    assert kept_legacy["entities"] == 4
    # a seen sidecar missing a newly added entity key triggers re-joining
    (out / "same-names.seen.json").write_text("[]")
    rejoined = curate.curate(listed, schema_file, out, run, archive=fetched, same=lambda *a: [GROUP])
    assert rejoined["entities"] == 3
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
    made = Asked({"TA": ["Tool A"]})
    monkeypatch.setattr(step, "runner", lambda provider, model, cache, cap: made)
    assert curate.said_by_the_reader(KINDS, [], 0.0)[0]["names"] == ["Tool A", "TA"]

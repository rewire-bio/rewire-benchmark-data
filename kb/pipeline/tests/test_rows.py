"""A schema file in, rows out: the schema, the session that fits a table to it, the stage and the database."""

from __future__ import annotations

import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from kb.pipeline import cli, database
from kb.pipeline import schema as schema_mod
from kb.pipeline.agent import blocks, fit, store_space
from kb.pipeline.agent.harness import BudgetExceeded, Runner
from kb.pipeline.contracts import Envelope, FieldValue, Fit, Region, Row, Rows
from kb.pipeline.stage import Budget, Stop
from kb.pipeline.stages import default
from kb.pipeline.stages import rows as rows_stage
from kb.pipeline.store import Store
from kb.pipeline.tests.conftest import Fake, make_work
from kb.pipeline.tests.test_agent import plain_server, result, scripted
from kb.pipeline.tests.test_stages import NAMED, stored

__all__ = ["plain_server"]

SCHEMA = {
    "name": "scores",
    "description": "Scores of tools.",
    "tables": {
        "score": {
            "description": "One score of one tool.",
            "fields": {
                "value": {"type": "number", "description": "The score.", "required": True},
                "tool": {"type": "name", "description": "The tool scored.", "required": True},
                "measure": {"type": "name", "description": "What was measured."},
                "data": {"type": "name", "entity": "dataset", "description": "The data it was measured on."},
                "kind": {"type": "category", "values": ["own", "quoted"], "description": "Whose score it is."},
            },
        },
        "tool": {
            "description": "One tool the paper describes.",
            "fields": {
                "name": {"type": "name", "entity": "tool", "description": "Its name.", "required": True},
                "size": {"type": "number", "description": "Its size."},
                "note": {"type": "text", "description": "Anything else."},
            },
        },
    },
}
GRID = [
    ["group", "caller", "F1", "n"],
    ["Set one", "HS", "0.9", "10"],
    ["", "ToolA", "-", "12"],
    ["Set two", "HS", "0.7", ""],
]


@pytest.fixture
def schema_file(tmp_path: Path) -> Path:
    path = tmp_path / "scores.json"
    path.write_text(json.dumps(SCHEMA))
    return path


def loaded() -> schema_mod.Schema:
    return schema_mod.Schema.model_validate(SCHEMA)


def call(**more: Any) -> dict:
    return {
        "schema_table": "score",
        "one_record_per": "cell",
        "first_row": 1,
        "last_row": 3,
        "first_col": "C",
        "last_col": "C",
        "fields": {
            "value": {"from": "cell"},
            "tool": {"from": "row", "columns": ["B"]},
            "measure": {"from": "column", "row": 0},
        },
        "evidence": "grid",
        **more,
    }


def test_a_schema_file_is_checked_and_listed(schema_file: Path) -> None:
    schema, sha = schema_mod.load(schema_file)
    assert sha == hashlib.sha256(schema_file.read_bytes()).hexdigest()
    listing = schema.listing()
    assert "Schema: scores. Scores of tools." in listing and "Table `score`: One score of one tool." in listing
    assert "- value (number, required): The score." in listing and "- kind (one of own, quoted): Whose" in listing

    def broken(change: Any) -> str:
        data = json.loads(json.dumps(SCHEMA))
        change(data)
        with pytest.raises(ValueError) as error:
            schema_mod.Schema.model_validate(data)
        return str(error.value)

    assert "lists its values" in broken(lambda d: d["tables"]["score"]["fields"]["kind"].pop("values"))
    assert "only a name field has an entity" in broken(
        lambda d: d["tables"]["tool"]["fields"]["size"].update(entity="x")
    )
    assert "field names are" in broken(
        lambda d: d["tables"]["tool"]["fields"].update({"Bad Name": {"description": "x"}})
    )
    assert "table names are" in broken(lambda d: d["tables"].update({"Bad": d["tables"]["tool"]}))


def test_a_region_is_refused_with_what_is_wrong() -> None:
    schema = loaded()
    made = fit.region_of(
        call(note="n", fields={**call()["fields"], "data": None, "kind": {"text": "OWN"}}), GRID, [], schema
    )
    assert isinstance(made, Region) and made.unit == "cell" and made.note == "n"
    assert made.fields == {
        "value": [{"from": "cell"}],
        "tool": [{"from": "row", "columns": [1]}],
        "measure": [{"from": "column", "row": 0}],
        "kind": [{"text": "own"}],
    }
    # a value printed in parts is a list; a text the paper does not print is refused
    parts = {"value": {"from": "cell"}, "data": [{"text": "Set"}, {"from": "column", "row": 0}, None]}
    assert fit.region_of(call(fields=parts), GRID, [], schema).fields["data"] == [
        {"text": "Set"},
        {"from": "column", "row": 0},
    ]
    unprinted = fit.region_of(call(fields=parts), GRID, [], schema, lambda text: text != "Set")
    assert 'data: "Set" is not printed in the paper in those words' in unprinted
    by_row = call(one_record_per="row", first_col="A", last_col="D", fields={"tool": {"from": "row", "columns": ["B"]}})
    refused = {
        "schema_table is one of: score, tool": call(schema_table="scores"),
        "one_record_per is one of": call(one_record_per="table"),
        "are not a range of this table (A to D)": call(first_col="E"),
        "Rows 3 to 1 are not a range": call(first_row=3, last_row=1),
        "Every cell of that range is empty": call(first_row=2, last_row=2, first_col="A", last_col="A"),
        "colour: not a field of score": call(fields={"colour": {"text": "red"}}),
        "tool: no such label column": call(
            fields={"value": {"from": "cell"}, "tool": {"from": "row", "columns": ["Q"]}}
        ),
        "tool: a field is": call(fields={"tool": {"from": "caption"}}),
        "is for one_record_per cell. In a row, point at the column": {**by_row, "fields": {"value": {"from": "cell"}}},
        "a field stands in the record's own row": {**by_row, "fields": {"tool": {"from": "column", "row": 0}}},
        "tool is read from inside the region's own data cells": call(
            fields={"value": {"from": "cell"}, "tool": {"from": "row", "columns": ["C"]}}
        ),
        "value, tool are all read from the cell itself, and one cell prints one field": call(
            fields={"value": {"from": "cell"}, "tool": {"from": "cell"}}
        ),
        "kind is one of: own, quoted": call(fields={"value": {"from": "cell"}, "kind": {"text": "theirs"}}),
        "one field is read from the cell itself": call(fields={"tool": {"from": "row", "columns": ["B"]}}),
        "Give where at least one field is printed": {**by_row, "fields": {"tool": None}},
    }
    for words, args in refused.items():
        assert words in fit.region_of(args, GRID, [], schema), words
    assert "overlaps region 1 (rows 1 to 3, columns C to C)" in fit.region_of(call(last_col="D"), GRID, [made], schema)
    # the same rectangle again is a replacement, and another schema table may hold the same cells
    assert isinstance(fit.region_of(call(), GRID, [made], schema), Region)
    other = fit.region_of(
        {**by_row, "schema_table": "tool", "fields": {"name": {"from": "row", "column": "B"}}}, GRID, [made], schema
    )
    assert isinstance(other, Region) and other.unit == "row"
    assert fit.unsourced(other, schema) == [] and fit.unsourced(made.model_copy(update={"fields": {}}), schema) == [
        "value",
        "tool",
    ]


def table_and_document() -> tuple[Any, Any]:
    document = stored((hashlib.sha256(NAMED).hexdigest(), NAMED))["structure"].document
    return document.tables[0], document


def test_a_fit_is_applied_cell_by_cell_row_by_row_and_column_by_column() -> None:
    schema = loaded()
    table, document = table_and_document()  # caller | F1 over HS 0.9, ToolA 0.8, HS 0.7
    where = fit.printed_in(document.tables, document.passages)
    assert where("accuracy  of Callers", table.id) == table.id and where("default settings", table.id) == "p1"
    assert where("nowhere printed", table.id) is None and where(" ", table.id) is None
    cells = Region(
        schema_table="score",
        unit="cell",
        first_row=1,
        last_row=3,
        first_col=1,
        last_col=1,
        fields={
            "value": [{"from": "cell"}],
            "tool": [{"from": "row", "columns": [0]}],
            "measure": [{"from": "column", "row": 0}],
            "data": [{"text": "Accuracy of callers"}, {"from": "column", "row": 0}],
            "kind": [{"text": "made up"}],
        },
    )
    made, dropped = fit.apply(Fit(table=table.id, holds_records=True, regions=[cells]), table, schema, where)
    assert dropped == {} and len(made) == 3
    first = made[0]
    assert (first.table, first.source_table, first.region) == ("score", table.id, 0)
    assert {f: v.value for f, v in first.fields.items()} == {
        "value": "0.9",
        "tool": "HS",
        "measure": "F1",
        "data": "Accuracy of callers, F1",
        "kind": "made up",
    }
    assert first.fields["data"].printed_at[0].exact == "F1"
    assert first.fields["value"].printed_at[0].exact == "0.9" and first.fields["tool"].printed_at[0].exact == "HS"
    assert first.fields["data"].given and first.fields["data"].quoted_in == table.id
    assert first.fields["kind"].quoted_in is None and not first.fields["kind"].printed_at
    by_row = Region(
        schema_table="tool",
        unit="row",
        first_row=0,
        last_row=3,
        first_col=0,
        last_col=1,
        fields={"name": [{"from": "row", "columns": [0]}], "size": [{"from": "row", "columns": [1]}]},
    )
    made, dropped = fit.apply(Fit(table=table.id, regions=[by_row]), table, schema)
    # a number is whatever its cell prints with a digit in it: a region is given without its header row
    assert [(r.fields["name"].value, "size" in r.fields) for r in made] == [
        ("caller", True),
        ("HS", True),
        ("ToolA", True),
        ("HS", True),
    ]
    by_column = Region(
        schema_table="tool",
        unit="column",
        first_row=0,
        last_row=1,
        first_col=0,
        last_col=1,
        fields={
            "name": [{"from": "column", "row": 0}],
            "size": [{"from": "column", "row": 1}],
            "note": [{"text": "x"}],
        },
    )
    made, dropped = fit.apply(Fit(table=table.id, regions=[by_column]), table, schema)
    assert (made[0].fields["name"].value, made[0].fields.get("size")) == ("caller", None)
    assert made[1].fields["size"].value == "0.9" and made[1].fields["note"].given
    # nothing from the grid: not written, and counted; a row may lack a required field
    unnamed = by_row.model_copy(update={"fields": {"size": [{"from": "row", "columns": [1]}]}})
    empty = by_row.model_copy(update={"fields": {"note": [{"text": "x"}]}})
    made, dropped = fit.apply(Fit(table=table.id, regions=[unnamed, empty]), table, schema)
    assert len(made) == 4 and "name" not in made[0].fields and dropped == {"empty": 4}
    assert fit.apply(Fit(table=table.id, holds_records=False, regions=[cells]), table, schema) == ([], {})


def test_a_long_table_and_a_group_label_are_read_to_the_end() -> None:
    schema = loaded()
    assert fit.cells_of(table_and_document()[0])[(1, 1)].text == "0.9"
    xml = (
        b'<article><body><table-wrap id="t1"><label>Table 1</label><table><tbody>'
        + b"".join(
            f"<tr><td>{'G' if n == 0 else ''}</td><td>{'-' if n == 1 else n}</td></tr>".encode() for n in range(450)
        )
        + b"</tbody></table></table-wrap></body></article>"
    )
    table = stored((hashlib.sha256(xml).hexdigest(), xml))["structure"].document.tables[0]
    region = Region(
        schema_table="tool",
        unit="row",
        first_row=0,
        last_row=blocks.LISTED_ROWS - 1,
        first_col=0,
        last_col=1,
        fields={"name": [{"from": "row", "columns": [0]}], "size": [{"from": "row", "columns": [1]}]},
    )
    made, dropped = fit.apply(Fit(table=table.id, regions=[region]), table, schema)
    # a region that ends on the last listed row holds the rows after it; a name stands for the rows under it
    assert len(made) == 450 and made[-1].fields["name"].value == "G" and made[-1].fields["size"].value == "449"
    assert "size" not in made[1].fields and dropped == {}  # a number printed without a digit is empty


def test_a_session_fits_a_table(tmp_path: Path) -> None:
    schema, sha = loaded(), "s" * 64
    table, document = table_and_document()
    sheet = blocks.Sheet.of(table)
    seen: list = []
    cell = {"value": {"from": "cell"}}
    script = [
        ("find", {"query": "callers"}),
        ("table", {"holds_records": True, "what": "scores"}),
        ("records", call(first_col="B", last_col="B", fields={**cell, "tool": {"from": "row", "columns": ["B"]}})),
        ("table", {"holds_records": True, "what": "scores of callers"}),
        ("records", call(first_col="B", last_col="B", fields=cell)),  # a required field not given: asked once
        ("records", call(first_col="B", last_col="B", fields=cell)),  # and taken the second time
        ("records", call(first_col="B", last_col="B", fields={**cell, "tool": {"from": "row", "columns": ["A"]}})),
    ]
    runner = Runner(tmp_path, 0.0, "local", "glm-4.7-flash", query=scripted(script, result(cost=0.0), seen))
    space = store_space.space(document)
    fits = fit.fit_tables("A paper", [sheet], space, runner, schema, sha)
    assert [t.name for t in seen[0].mcp_servers["task"]["tools"]] == [
        "contents",
        "find",
        "open",
        "rows",
        "table",
        "records",
    ]
    assert len(fits) == 1 and fits[0].holds_records is True and fits[0].what == "scores of callers" and fits[0].stop
    assert len(fits[0].regions) == 1 and fits[0].regions[0].fields["tool"] == [{"from": "row", "columns": [0]}]
    made = fit.task("A paper", sheet, space, schema, sha)
    assert "Table: Table 1 (locator" in made.prompt and "| 1 | HS | 0.9 |" in made.prompt
    assert made.system.endswith("- note (text): Anything else.\n") and made.extra["schema"] == sha
    said = [e["output"] for e in runner.run(made)["transcript"] if e["tool"] == "records"]
    assert said[0].startswith("Refused: tool is read from inside")
    assert said[1].startswith("Not recorded yet. Required and not given: tool.")
    assert said[2:] == ["Recorded region 1.", "Replaced region 1."]


class Asked:
    """A runner that answers every table with one fit, and counts what it spent."""

    def __init__(self, answers: list[dict], spent: float = 0.02, fail: bool = False):
        self.answers, self.spent, self.fail, self.purse = answers, spent, fail, None

    def run(self, task: Any) -> dict[str, Any]:
        if self.fail:
            raise BudgetExceeded("cap")
        return {"answers": self.answers, "stop": "success"}


def test_the_stage_fits_every_table_and_its_eval_follows_each_address(ctx, schema_file, monkeypatch) -> None:
    inputs = stored((hashlib.sha256(NAMED).hexdigest(), NAMED))
    table = inputs["structure"].document.tables[0]
    work = make_work()
    stage = rows_stage.RowsStage(schema_file)
    monkeypatch.delenv(rows_stage.ENV, raising=False)
    assert rows_stage.chosen() is None and stage.settings() == {"schema": stage.schema_sha256}
    off = stage.run(work, inputs, ctx)
    assert (off.schema_name, off.reader, off.rows) == ("scores", "", []) and stage.cost(off) == 0.0
    assert stage.evaluate(work, off, inputs, ctx).metrics["tables_fitted"] == 0
    with pytest.raises(ValueError, match="must be <provider>:<model>"):
        rows_stage.chosen({rows_stage.ENV: "sonnet"})

    monkeypatch.setenv(rows_stage.ENV, "local:m")
    version = stage.version()
    assert stage.settings()["reader"] == "local:m" and version != rows_stage.RowsStage(schema_file).version() + "x"
    schema_file.write_text(json.dumps({**SCHEMA, "description": "Other."}))
    assert rows_stage.RowsStage(schema_file).version() != version  # a changed schema file is a new version
    region = fit.region_of(
        call(
            first_col="B",
            last_col="B",
            fields={**call()["fields"], "tool": {"from": "row", "columns": ["A"]}, "data": {"text": "nowhere"}},
        ),
        blocks.Sheet.of(table).rows,
        [],
        stage.schema,
    )
    answers = [
        {"kind": "table", "holds_records": True, "what": "scores"},
        {"kind": "region", "region": region.model_dump()},
    ]
    asked = Asked(answers)
    ctx.budget = Budget(cap_usd=1.0)
    ctx.settings["agent_runner"] = lambda *args: asked
    out = stage.run(work, inputs, ctx)
    assert out.reader == "local:m" and len(out.rows) == 3 and out.cost_usd == 0.02 and ctx.budget.spent_usd == 0.02
    assert stage.cost(out) == 0.02 and stage.cost(off.model_copy()) == 0.0
    scored = stage.evaluate(work, out, inputs, ctx)
    assert scored.status == "measured" and scored.metrics["rows_score"] == 3 and scored.metrics["rows_tool"] == 0
    assert scored.metrics["fields_given_as_text"] == 3 and scored.metrics["given_text_printed_nowhere"] == 3
    assert scored.metrics["addresses_astray"] == 0 and scored.metrics["tables_with_records"] == 1
    assert scored.metrics["rows_without_a_required_field"] == 0
    # an address that does not lead to the cell's text fails the eval
    wrong = out.model_copy(deep=True)
    wrong.rows[0].fields["value"].value = "1.5"
    wrong.dropped = {"empty": 2}
    failed = stage.evaluate(work, wrong, inputs, ctx)
    assert failed.status == "fail" and failed.metrics["addresses_astray"] == 1 and "empty: 2" in failed.notes
    asked.answers = []
    silent = stage.run(work, inputs, ctx)
    assert stage.evaluate(work, silent, inputs, ctx).metrics["sessions_without_a_fit"] == 1
    asked.fail = True
    with pytest.raises(Stop):
        stage.run(work, inputs, ctx)
    # a paper with no table is not asked about
    bare = stored(
        (
            hashlib.sha256(b"<article><body><p>x</p></body></article>").hexdigest(),
            b"<article><body><p>x</p></body></article>",
        )
    )
    assert stage.run(work, bare, ctx).fits == []
    assert "rows" not in [s.name for s in default()]  # a default run is as it was


def a_row(table: str, **fields: str) -> Row:
    return Row(
        table=table, source_table="t1", region=0, fields={f: FieldValue(value=v, given=True) for f, v in fields.items()}
    )


def test_the_database_gives_each_distinct_name_one_entity(tmp_path: Path, schema_file: Path, capsys) -> None:
    schema, sha = schema_mod.load(schema_file)
    table, _ = table_and_document()
    printed = FieldValue(value="0.9", printed_at=[table.cells[3].address])
    one = Rows(
        work_id="doi:10.1/a",
        schema_sha256=sha,
        rows=[
            a_row("score", tool="Tool-A", data="SetOne").model_copy(
                update={"fields": {"value": printed, **a_row("score", tool="Tool-A", data="SetOne").fields}}
            ),
            a_row("tool", name="tool a", note=""),
        ],
    )
    two = Rows(
        work_id="doi:10.1/b", schema_sha256=sha, rows=[a_row("score", value="0.5", tool="Tool-A", data="Set one")]
    )
    store = Store(tmp_path)
    for n, (rows, version, status, when) in enumerate(
        [
            (one, "v1", "ok", "2026-01-01"),
            (one.model_copy(update={"rows": []}), "v0", "ok", "2025-01-01"),  # older: not used
            (two, "v1", "ok", "2026-01-01"),
            (two.model_copy(update={"work_id": "doi:10.1/c"}), "v1", "error", "2026-01-01"),
            (two.model_copy(update={"work_id": "doi:10.1/d", "schema_sha256": "other"}), "v1", "ok", "2026-01-01"),
        ]
    ):
        store.write(
            "rows",
            Envelope(
                stage="rows",
                version=version,
                work_id=rows.work_id,
                input_sha256=str(n),
                status=status,
                created_at=when,
                payload=rows.model_dump(),
            ),
        )
    store.describe("rows", "v1", {})
    papers = database.stored_rows(tmp_path, sha)
    assert [p.work_id for p in papers] == ["doi:10.1/a", "doi:10.1/b"] and len(papers[0].rows) == 2
    out = tmp_path / "out" / "papers.sqlite"
    out.parent.mkdir()
    out.write_text("old")
    assert database.write(schema, papers, out) == {"papers": 2, "rows": 3, "entities": 2}
    db = sqlite3.connect(out)
    entities = db.execute("select kind, name, papers, rows from entity order by kind").fetchall()
    assert entities == [("dataset", "Set one", 2, 2), ("tool", "Tool-A", 2, 3)]  # of equal counts, the first in order
    assert db.execute("select count(*) from entity_name").fetchone() == (4,)
    scores = db.execute(
        'select work_id, value, tool, tool_entity, data_entity, measure from "score" order by row_id'
    ).fetchall()
    assert scores[0][:3] == ("doi:10.1/a", "0.9", "Tool-A") and scores[0][3] == scores[1][3] and scores[0][5] is None
    assert db.execute('select name_entity, note from "tool"').fetchall() == [(scores[0][3], "")]
    sources = db.execute("select field, given, file, exact from source where row_id = 1 order by field").fetchall()
    assert ("value", 0, table.cells[3].address.file, "0.9") in sources and ("tool", 1, None, None) in sources
    db.close()
    assert database.export(papers, tmp_path / "rows") == 2
    lines = [
        json.loads(x)
        for x in (tmp_path / "rows" / "doi_10.1_a-")
        .parent.glob("doi_10.1_a-*.jsonl")
        .__next__()
        .read_text()
        .splitlines()
    ]
    assert lines[0]["table"] == "score" and lines[0]["fields"]["tool"] == "Tool-A"
    assert lines[0]["source"] == {"value": f"{table.cells[3].address.file}#{table.cells[3].address.value}"}
    assert database.stored_rows(tmp_path / "none", sha) == []
    # the command writes both
    code = cli.main(
        [
            "database",
            "--root",
            str(tmp_path),
            "--schema",
            str(schema_file),
            "--out",
            str(out),
            "--rows",
            str(tmp_path / "r2"),
        ]
    )
    assert code == 0 and json.loads(capsys.readouterr().out) == {"papers": 2, "rows": 3, "entities": 2}
    assert len(list((tmp_path / "r2").glob("*.jsonl"))) == 2


def test_a_run_given_a_schema_adds_the_rows_stage(tmp_path: Path, monkeypatch) -> None:
    made: list[Fake] = []

    def stages() -> list[Fake]:
        made[:] = [Fake("archive"), Fake("structure", ("archive",)), Fake("extract", ("structure",))]
        return made

    monkeypatch.setattr(cli, "default", stages)
    monkeypatch.setattr(cli, "RowsStage", lambda path: Fake("rows", ("structure",)))
    works = tmp_path / "works.jsonl"
    works.write_text(make_work("doi:10.1/a").model_dump_json() + "\n")
    args = ["run", "--works", str(works), "--paper", "doi:10.1/a", "--schema", "s.json"]
    assert cli.main([*args, "--root", str(tmp_path / "all")]) == 0
    assert [s.calls for s in made] == [1, 1, 1, 1] and (tmp_path / "all/derived/rows/v1").is_dir()
    # started at the rows stage, a run holds only that stage and the ones it reads
    assert cli.main([*args, "--root", str(tmp_path / "only"), "--from", "rows"]) == 0
    assert [s.calls for s in made] == [1, 1, 0, 1] and (tmp_path / "only/derived/rows/v1").is_dir()
    assert not (tmp_path / "only/derived/extract").exists()

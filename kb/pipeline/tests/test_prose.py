"""Records a paper states in its running text: the session, what it refuses, and the stage that asks for it."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from kb.pipeline import schema as schema_mod
from kb.pipeline.agent import blocks, fit, prose
from kb.pipeline.agent.harness import Runner
from kb.pipeline.contracts import FieldValue, Row
from kb.pipeline.stages import rows as rows_stage
from kb.pipeline.structure.model import Address, Passage
from kb.pipeline.tests.conftest import make_work
from kb.pipeline.tests.test_agent import plain_server, result, scripted
from kb.pipeline.tests.test_rows import NAMED, SCHEMA, Asked, call, loaded
from kb.pipeline.tests.test_stages import stored

__all__ = ["plain_server"]


def passage(n: int, text: str, section: str = "Results") -> Passage:
    place = Address(file="f" * 64, kind="xpath", value=f"/p[{n}]", exact=text)
    return Passage(id=f"p{n}", section=section, text=text, address=place)


TEXT = [
    passage(1, "Tool Q reaches a score of 0.93 on Set F, against 0.81 for the baseline."),
    passage(2, "All tools were run with default settings on the held-out split.", "Methods"),
]


def test_a_record_is_taken_only_as_the_paper_prints_it() -> None:
    schema = loaded()
    texts = {p.id: fit.flat(p.text) for p in TEXT}

    def where(text: str) -> str | None:
        return next((i for i, body in texts.items() if fit.flat(text) in body), None)

    def made(passage: str = "p1", table: str = "score", **fields) -> Row | str:
        return prose.record_of({"schema_table": table, "passage": passage, "fields": fields}, schema, texts, where)

    row = made(value="0.93", tool="Tool Q", data="default  settings", measure="", kind=None)
    assert isinstance(row, Row) and (row.table, row.source_table) == ("score", "p1")
    assert row.fields == {
        "value": FieldValue(value="0.93", given=True, quoted_in="p1"),
        "tool": FieldValue(value="Tool Q", given=True, quoted_in="p1"),
        "data": FieldValue(value="default settings", given=True, quoted_in="p2"),  # a name may be printed elsewhere
    }
    assert "no table 'scores'" in made(table="scores", value="0.93")
    assert "no passage 'p9'" in made(passage="p9", value="0.93")
    assert "at least one field" in made() and "at least one field" in prose.record_of(
        {"schema_table": "score", "passage": "p1", "fields": "0.93"}, schema, texts, where
    )
    assert "no field 'score'" in made(score="0.93")
    assert "every number of a record is in its passage" in made(passage="p2", value="0.93", tool="Tool Q")
    # a number is printed whole: part of a longer number is not it
    assert "every number of a record is in its passage" in made(value="0.9", tool="Tool Q")
    assert "every number of a record is in its passage" in made(value="93", tool="Tool Q")
    assert prose.printed("0.81", "against 0.81.", True) and not prose.printed("0.8", "against 0.81.", True)
    assert prose.printed("25.3", "a PCE of 25.3% (25.39 certified)", True)
    assert "does not print 'Tool Z'" in made(value="0.93", tool="Tool Z")
    assert "is not one of own, quoted" in made(value="0.93", kind="baseline")
    assert "needs at least one of the table's numbers" in made(tool="Tool Q")
    # a table with no number field asks for none
    names = {
        "name": "s",
        "description": "d",
        "tables": {"tool": {"description": "t", "fields": {"name": {"description": "n"}}}},
    }
    plain = schema_mod.Schema.model_validate(names)
    args = {"schema_table": "tool", "passage": "p1", "fields": {"name": "Tool Q"}}
    assert isinstance(prose.record_of(args, plain, texts, where), Row)


def test_the_session_gives_each_record_once_and_asks_again_for_a_required_field(tmp_path: Path) -> None:
    schema = loaded()
    stated = {"value": "0.93", "tool": "Tool Q", "data": "default settings"}
    full = {"schema_table": "score", "passage": "p1", "fields": stated}
    bare = {"schema_table": "score", "passage": "p1", "fields": {"value": "0.81"}}
    script = [
        ("none", {"what": "nothing yet"}),
        ("record", {**full, "passage": "p7"}),  # refused
        ("record", full),
        ("record", full),  # the same record again
        ("record", bare),  # a required field not given: asked once
        ("record", bare),  # and taken the second time
        ("none", {"what": "ignored once a record is held"}),
    ]
    seen: list = []
    runner = Runner(tmp_path, 0.0, "local", "glm-4.7-flash", query=scripted(script, result(cost=0.0), seen))
    rows = prose.rows_of("A paper", TEXT, runner, schema, "0" * 64)
    assert [(r.region, r.fields["value"].value, sorted(r.fields)) for r in rows] == [
        (0, "0.93", ["data", "tool", "value"]),
        (1, "0.81", ["value"]),
    ]
    assert [t.name for t in seen[0].mcp_servers["task"]["tools"]] == ["record", "none"]
    task = prose.task("A paper", TEXT, schema, "0" * 64)
    assert "## Results\n[p1] Tool Q reaches" in task.prompt and "## Methods\n[p2]" in task.prompt
    assert "Table `score`" in task.system
    silent = Runner(tmp_path / "n", 0.0, "local", "glm-4.7-flash", query=scripted([script[0]], result(cost=0.0)))
    assert prose.rows_of("A paper", TEXT, silent, schema, "0" * 64) == []
    # a text too long to show is cut, and says so
    long = [passage(1, "a"), passage(3, "c"), passage(2, "b" * prose.CHARS)]
    cut = prose.shown(long)
    assert cut.endswith("[p3] c\n(the rest of the text is not shown)") and cut.count("## Results") == 1


def test_the_stage_reads_the_text_only_of_a_paper_whose_tables_gave_no_row(ctx, tmp_path, monkeypatch) -> None:
    schema_file = tmp_path / "scores.json"
    schema_file.write_text(json.dumps(SCHEMA))
    inputs = stored((hashlib.sha256(NAMED).hexdigest(), NAMED))
    work = make_work()
    monkeypatch.setenv(rows_stage.ENV, "local:m")
    plain, stage = rows_stage.RowsStage(schema_file), rows_stage.RowsStage(schema_file, text=True)
    assert stage.settings()["text"] is True and "text" not in plain.settings() and stage.version() != plain.version()
    assert set(stage.code_files()) - set(plain.code_files()) == {Path(prose.__file__), prose.PROMPT}
    stated = Row(table="score", source_table="p1", region=0, fields={"value": FieldValue(value="1", given=True)})
    asked: list[str] = []

    def rows_of(title, passages, runner, schema, sha):
        asked.append(title)
        return [stated]

    monkeypatch.setattr(prose, "rows_of", rows_of)
    grid = blocks.Sheet.of(inputs["structure"].document.tables[0]).rows
    cells = {**call()["fields"], "tool": {"from": "row", "columns": ["A"]}}
    region = fit.region_of(call(first_col="B", last_col="B", fields=cells), grid, [], stage.schema)
    fitted = [
        {"kind": "table", "holds_records": True, "what": "scores"},
        {"kind": "region", "region": region.model_dump()},
    ]
    ctx.settings["agent_runner"] = lambda *args: Asked(fitted)
    out = stage.run(work, inputs, ctx)
    assert len(out.rows) == 3 and not asked  # the table gave rows: the text is not read
    assert stage.evaluate(work, out, inputs, ctx).metrics["rows_from_text"] == 0
    ctx.settings["agent_runner"] = lambda *args: Asked([{"kind": "table", "holds_records": False, "what": "other"}])
    out = stage.run(work, inputs, ctx)
    assert out.rows == [stated] and len(asked) == 1 and len(out.fits) == 1
    scored = stage.evaluate(work, out, inputs, ctx)
    assert scored.status == "measured" and scored.metrics["rows_from_text"] == 1
    assert "rows_from_text" not in plain.evaluate(work, out, inputs, ctx).metrics
    # a paper with no table at all is read too, and one with neither tables nor text is not asked about
    xml = b"<article><body><p>Tool Q reaches 0.93.</p></body></article>"
    bare = stored((hashlib.sha256(xml).hexdigest(), xml))
    assert stage.run(work, bare, ctx).rows == [stated] and plain.run(work, bare, ctx).rows == []
    empty = bare["structure"].model_copy(deep=True)
    empty.document.passages = []
    assert stage.run(work, {"structure": empty}, ctx).reader == "local:m" and len(asked) == 2


def test_a_schema_cannot_name_a_field_as_the_database_names_its_own_columns() -> None:
    def fields(*names: str) -> dict:
        table = {"description": "t", "fields": {n: {"description": "d"} for n in names}}
        return {"name": "s", "description": "d", "tables": {"t": table}}

    for names in (("value", "value_number"), ("tool", "tool_entity"), ("row_id",), ("x", "x_spread")):
        with pytest.raises(ValueError, match="the database view uses for its own columns"):
            schema_mod.Schema.model_validate(fields(*names))
    assert schema_mod.Schema.model_validate(fields("number", "spread", "tool_name"))

"""The knowledge graph tables of a run: ids that do not move, evidence that resolves, mappings for joined names."""

from __future__ import annotations

import hashlib
from pathlib import Path

from kb.pipeline import graph
from kb.pipeline import schema as schema_mod
from kb.pipeline.contracts import FieldValue, Row, Rows
from kb.pipeline.structure.model import Address
from kb.pipeline.tests.test_rows import SCHEMA, a_row

CSV = b"tool,score\nTool A,0.9\nTA,0.7\n"
FILE = hashlib.sha256(CSV).hexdigest()


def at(row: int, column: int, exact: str) -> FieldValue:
    return FieldValue(
        value=exact, printed_at=[Address(file=FILE, kind="csv-cell", value=f"cell={row},{column}", exact=exact)]
    )


def run() -> tuple[schema_mod.Schema, list[Rows]]:
    schema = schema_mod.Schema.model_validate(SCHEMA)
    read = Row(
        table="score", source_table="t1", region=0, fields={"value": at(2, 2, "0.9"), "tool": at(2, 1, "Tool A")}
    )
    other = Row(table="score", source_table="t1", region=0, fields={"value": at(3, 2, "0.7"), "tool": at(3, 1, "TA")})
    given = a_row("score", value="0.5", tool="Tool A", data="Set F")
    return schema, [
        Rows(work_id="doi:10.1/b", rows=[other, given, given]),
        Rows(work_id="doi:10.1/a", rows=[read]),
    ]


def test_rule_a_statement_keeps_its_id_whatever_the_order_of_the_papers_and_a_joined_name_is_a_mapping() -> None:
    schema, papers = run()
    same = [{"kind": "tool", "names": ["Tool A", "TA"], "why": "its short form"}]
    works = [{"work_id": "doi:10.1/a", "title": "A paper", "kind": "paper", "files": [{"sha256": FILE}]}]
    made = graph.build(schema, papers, works, same)
    again = graph.build(schema, papers[::-1], works, same)
    names = graph.columns(schema)
    assert made == again and set(made) == set(names) and graph.loose(made) == []
    assert all(set(row) <= set(names[name]) for name, rows in made.items() for row in rows)
    stated = made["statement_score"]
    ids = [s["statement_id"] for s in stated]
    assert len(set(ids)) == 4 and ids[3] == ids[2] + "#2"  # two rows read from the same places are told apart
    assert made["work"] == [
        {"work_id": "doi:10.1/a", "title": "A paper", "kind": "paper", "files": "1", "statements": "1"},
        {"work_id": "doi:10.1/b", "title": "", "kind": "", "files": "0", "statements": "3"},
    ]
    assert made["entity"] == [
        {"entity_id": "dataset/setf", "kind": "dataset", "name": "Set F", "works": "1", "statements": "2"},
        {"entity_id": "tool/toola", "kind": "tool", "name": "Tool A", "works": "2", "statements": "4"},
    ]
    assert made["mapping"] == [{"subject": "tool/ta", "predicate": "same_as", "object": "tool/toola",
                                "method": "joining session", "reason": "its short form"}]  # fmt: skip
    assert stated[0] == {"statement_id": ids[0], "work_id": "doi:10.1/a", "source_table": "t1", "tool": "Tool A",
                         "tool_entity": "tool/toola", "value": "0.9", "value_number": "0.9"}  # fmt: skip
    assert (stated[1]["tool"], stated[1]["tool_entity"]) == ("TA", "tool/toola")  # the printed name is kept
    lines = [e for e in made["evidence"] if e["statement_id"] == ids[0]]
    assert [(e["schema_table"], e["field"], e["value"], e["read_from"], e["selector"]) for e in lines] == [
        ("score", "tool", "Tool A", "table", "cell=2,1"), ("score", "value", "0.9", "table", "cell=2,2"),
    ]  # fmt: skip
    assert {e["read_from"] for e in made["evidence"] if not e["file"]} == {"reader"}
    alone = graph.build(schema, papers)
    assert alone["mapping"] == [] and len(alone["entity"]) == 3
    alone["statement_score"][0].update(work_id="doi:10.1/z", tool_entity="tool/none")
    alone["evidence"][0]["statement_id"] = "st:none"
    alone["mapping"].append({"subject": "tool/x", "object": "tool/gone"})
    assert graph.loose(alone) == [
        f"statement_score {ids[0]}: work doi:10.1/z", f"statement_score {ids[0]}: tool_entity tool/none",
        "evidence: statement st:none", "mapping tool/x: object tool/gone",
    ]  # fmt: skip


def test_rule_every_address_of_the_evidence_is_read_from_the_archived_file(tmp_path: Path) -> None:
    schema, papers = run()
    made = graph.build(schema, papers)
    checked = graph.check(made, {FILE: CSV}.get)
    assert checked == {"addresses": 4, "resolve": 4, "wrong": [], "without_address": 6,
                       "without_address_by_read": {"reader": 6}}  # fmt: skip
    assert graph.check(made, lambda sha256: None)["wrong"][0][2] == "the file is not held"
    changed = graph.check(made, lambda sha256: CSV.replace(b"0.9", b"0.8"))
    assert changed["resolve"] == 3 and [w[1:] for w in changed["wrong"]] == [("value", "prints '0.8', not '0.9'")]
    moved = next(e for e in made["evidence"] if e["selector"] == "cell=2,1")
    moved["selector"] = "cell=9,9"
    assert "Unresolved" in graph.check(made, {FILE: CSV}.get)["wrong"][0][2]
    held = graph.write(made, tmp_path / "graph")
    assert held == {"work": 2, "entity": 3, "evidence": 10, "mapping": 0, "statement_score": 4, "statement_tool": 0}
    assert sorted(p.name for p in (tmp_path / "graph").iterdir()) == sorted(f"{name}.parquet" for name in held)
    empty = graph.write(graph.build(schema, []), tmp_path / "none", schema)
    assert set(empty.values()) == {0} and (tmp_path / "none" / "statement_score.parquet").is_file()
    import duckdb

    path = tmp_path / "none" / "statement_score.parquet"
    cols = tuple(r[0] for r in duckdb.connect().execute(f"DESCRIBE SELECT * FROM '{path}'").fetchall())
    assert cols == graph.columns(schema)["statement_score"]
    unreferenced = [{"kind": "tool", "names": ["Ghost", "G"], "why": "absent"}]
    assert graph.build(schema, papers, (), unreferenced)["mapping"] == []

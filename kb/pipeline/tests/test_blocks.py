"""One reading per table: the session's tools, their checks, and what a reading says of a cell."""

from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from kb.pipeline import readings
from kb.pipeline.agent import blocks, store_space
from kb.pipeline.agent.harness import Runner
from kb.pipeline.contracts import Block, ExtractedValue, Extraction, Reading, TableReading
from kb.pipeline.tests.test_agent import plain_server, result, scripted
from kb.pipeline.tests.test_stages import NAMED, stored

__all__ = ["plain_server"]

CONCEPTS = ["f1", "recall"]
GRID = [
    ["group", "caller", "F1", "n"],
    ["Set one", "HS", "0.9", "10"],
    ["", "ToolA", "0.8", "12"],
    ["Set two", "HS", "0.7", "9"],
]


def call(**more: Any) -> dict:
    return {
        "first_row": 1,
        "last_row": 3,
        "first_col": "C",
        "last_col": "C",
        "category": "result",
        "subject": {"from": "row", "column": "B"},
        "quantity": {"from": "column", "row": 0},
        "evidence": "caption",
        **more,
    }


def test_columns_and_the_grid_as_shown() -> None:
    assert [blocks.column_index(x) for x in ("A", "c", "AA", "", "1", "É", None)] == [0, 2, 26, None, None, None, None]
    assert blocks.shown([]) == "(empty table)"
    short = blocks.shown(GRID)
    assert "| 1 | Set one | HS | 0.9 | 10 |" in short and "more rows" not in short and "rows from" not in short
    long = blocks.shown([["name", "x", "y", "z", "w"], *([f"m{n}", "a|b", "1", "2", "3"] for n in range(450))])
    assert "| 44 | m43 | a/b | 1 | 2 | 3 |" in long and "| 45 | m44 | a/b | 1 | ... |" in long
    assert (
        "(51 more rows, to row 450; a block that ends on row 399 holds the rows after it too)" in long
        and "rows from 45 on show their first 3 cells only" in long
    )
    assert "| 46 | m45 | a |" in blocks.shown([["n", "v"], *([f"m{n}", "a"] for n in range(50))])  # a narrow table


def test_a_reference_is_checked_against_the_grid() -> None:
    assert blocks.reference(None, GRID) is None and blocks.reference(" ", GRID) is None
    assert blocks.reference("Ours", GRID) == {"text": "Ours"} and blocks.reference({"text": " "}, GRID) is None
    assert blocks.reference({"text": "Ours"}, GRID) == {"text": "Ours"}
    assert blocks.reference({"from": "row", "column": "B"}, GRID) == {"from": "row", "columns": [1]}
    assert blocks.reference({"from": "row", "columns": ["A", "B"]}, GRID) == {"from": "row", "columns": [0, 1]}
    assert blocks.reference({"from": "column", "row": 0}, GRID) == {"from": "column", "row": 0}
    assert "no such label column" in blocks.reference({"from": "row", "column": "Z"}, GRID)
    assert "no such label column" in blocks.reference({"from": "row", "columns": []}, GRID)
    assert "no such header row" in blocks.reference({"from": "column", "row": 9}, GRID)
    assert "no such header row" in blocks.reference({"from": "column", "row": True}, GRID)
    assert "a reference is" in blocks.reference({"from": "caption"}, GRID)
    assert "a reference is an object" in blocks.reference(3, GRID)
    place = {"first_row": 1, "last_row": 3, "first_col": 2, "last_col": 2}
    assert not blocks.touches(None, place) and not blocks.touches({"text": "x"}, place)
    assert blocks.touches({"from": "row", "columns": [2]}, place) and blocks.touches(
        {"from": "column", "row": 2}, place
    )
    assert not blocks.touches({"from": "row", "columns": [1]}, place)


def test_a_block_is_refused_with_what_is_wrong() -> None:
    made = blocks.block_of(
        call(quantity_concepts={"F1": "k1", "other": None}, condition=[{"from": "row", "column": "A"}, None], note="n"),
        GRID,
        [],
        CONCEPTS,
    )
    assert isinstance(made, Block) and made.concepts == {"F1": "f1", "other": None}
    assert made.subject == {"from": "row", "columns": [1]} and made.conditions == [{"from": "row", "columns": [0]}]
    assert (made.first_row, made.last_row, made.first_col, made.last_col, made.note) == (1, 3, 2, 2, "n")
    refused = {
        "are not a range of this table (A to D)": call(first_col="E"),
        "Rows 3 to 1 are not a range": call(first_row=3, last_row=1),
        "Rows None to 3": call(first_row=None),
        "Every cell of that range is empty": call(first_row=2, last_row=2, first_col="A", last_col="A"),
        "category is one of": call(category="score"),
        "subject: no such label column": call(subject={"from": "row", "column": "Q"}),
        "condition: no such header row": call(condition=[{"from": "column", "row": 40}]),
        "quantity is read from inside the block": call(quantity={"from": "column", "row": 2}),
        "'nope' is not a concept": call(quantity_concepts={"F1": "nope"}),
    }
    for words, args in refused.items():
        assert words in blocks.block_of(args, GRID, [], CONCEPTS), words
    overlap = blocks.block_of(call(first_row=3, last_col="D"), GRID, [made], CONCEPTS)
    assert "overlaps block 1 (rows 1 to 3, columns C to C)" in overlap
    beside = blocks.block_of(call(first_col="D", last_col="D", category="statistic", subject=None), GRID, [made], [])
    assert isinstance(beside, Block) and beside.subject is None and beside.conditions == []
    assert "not a range of this table (A to A)" in blocks.block_of(call(), [], [], [])


def test_what_a_reading_says_of_a_cell() -> None:
    scores = blocks.block_of(
        call(quantity_concepts={"f1": "f1"}, condition=[{"from": "row", "column": "A"}, {"text": "test split"}]),
        GRID,
        [],
        CONCEPTS,
    )
    counts = blocks.block_of(call(first_col="D", last_col="D", category="statistic", subject=None), GRID, [], [])
    reading = TableReading(table="t", reports_results=True, blocks=[scores, counts])
    # a group's label is printed once and stands for the rows under it
    assert blocks.facts(reading, GRID, 2, 2) == {
        "block": 0,
        "category": "result",
        "written": True,
        "subject": "ToolA",
        "quantity": "F1",
        "concept": "f1",
        "conditions": ["Set one", "test split"],
        "evidence": "caption",
    }
    assert blocks.facts(reading, GRID, 3, 2)["conditions"] == ["Set two", "test split"]
    assert blocks.facts(reading, GRID, 1, 3)["written"] is False and blocks.facts(reading, GRID, 0, 0) is None
    assert blocks.facts(reading.model_copy(update={"reports_results": False}), GRID, 1, 2)["written"] is False
    named = Block(first_row=1, last_row=3, first_col=2, last_col=2, category="result", subject={"text": " Ours "})
    alone = blocks.facts(TableReading(table="t", blocks=[named]), GRID, 1, 2)
    assert alone["subject"] == "Ours" and alone["quantity"] == "" and alone["concept"] is None and alone["written"]
    assert blocks.concept_of(Block(**{**named.model_dump(), "concepts": {"scRMSD": "f1"}}), "scRMSD ( )") == "f1"
    assert blocks.concept_of(named, "F1") is None
    assert blocks.label_at([["a"], []], 1, 0, down=False) == "" and blocks.label_at([["a"], []], 1, 0, down=True) == "a"
    two = blocks.reference({"from": "row", "columns": ["A", "B"]}, GRID)
    assert blocks.named(two, GRID, 2, 2) == "Set one, ToolA"


def test_a_session_reads_a_table_and_its_reading_is_applied(tmp_path: Path) -> None:
    sha = hashlib.sha256(NAMED).hexdigest()
    document = stored((sha, NAMED))["structure"].document
    table = document.tables[0]
    sheet = blocks.Sheet.of(table)
    seen: list = []
    script = [
        ("find", {"query": "callers"}),
        ("table", {"reports_results": True, "what": "accuracy of callers"}),
        ("block", call(first_col="B", last_col="B", subject={"from": "row", "column": "B"})),  # refused
        ("table", {"reports_results": True, "what": "accuracy of variant callers"}),
        (
            "block",
            call(first_col="B", last_col="B", subject={"from": "row", "column": "A"}, quantity_concepts={"F1": "f1"}),
        ),
    ]
    runner = Runner(tmp_path, 0.0, "local", "glm-4.7-flash", query=scripted(script, result(cost=0.0), seen))
    space = store_space.space(document)
    read = blocks.read_tables("A paper", [sheet], space, runner, "k1 | f1 | F1 | higher", CONCEPTS)
    assert [t.name for t in seen[0].mcp_servers["task"]["tools"]] == [
        "contents",
        "find",
        "open",
        "rows",
        "table",
        "block",
    ]
    assert len(read) == 1 and read[0].table == table.id and read[0].what == "accuracy of variant callers"
    assert read[0].reports_results is True and len(read[0].blocks) == 1 and read[0].stop
    made = blocks.task("A paper", sheet, space, "k1 | f1 | F1 | higher", CONCEPTS)
    assert "Table: Table 1 (locator" in made.prompt and "Caption: Accuracy of callers." in made.prompt
    assert "| 1 | HS | 0.9 |" in made.prompt and made.system.endswith("k1 | f1 | F1 | higher")
    # stored with the session: the same reading comes back with no session run
    again = blocks.read_tables("A paper", [sheet], space, runner, "k1 | f1 | F1 | higher", CONCEPTS)
    assert again == read and runner.counts["cached"] == 1

    at = {c.text: c.address for c in table.cells}
    values = [
        {"pred_id": "a", "kind": "table", "value": "0.9", "labels": ["HS", "F1"], "printed_at": at["0.9"]},
        {"pred_id": "b", "kind": "table", "value": "0.8", "labels": ["ToolA", "F1"], "printed_at": at["0.8"]},
        {"pred_id": "h", "kind": "table", "value": "F1", "labels": [], "printed_at": at["F1"]},  # in no block
        {"pred_id": "d", "kind": "text", "value": "0.6", "system": "ToolC", "labels": []},
    ]
    extraction = Extraction(work_id="doi:10.1/x", extractor_version="v", records=values)
    reading = Reading(work_id="doi:10.1/x", reader="local:m", tables=read)
    placed = readings.Placed(extraction, document)
    assert [s.id for s in placed.most(5)] == [table.id] and placed.at["a"] == (table.id, 1, 1) and "d" not in placed.at
    applied, left_out = readings.applied(extraction, reading, document)
    assert left_out == [] and [r.pred_id for r in applied.records] == ["a", "b", "h", "d"]
    first = applied.records[0].model_dump()
    assert (first["system"], first["metric"], first["labels"]) == ("HS", "F1", ["HS", "F1"])
    assert first["row_labels"] == ["HS"] and first["column_labels"] == ["F1"]
    assert first["reading"] == {
        "category": "result",
        "concept": "f1",
        "conditions": [],
        "evidence": "caption",
        "labels": ["HS", "F1"],
        "spare": [],
    }
    # a label the reading did not use stays among the value's labels, and is noted as no part of the heading
    filed = extraction.model_copy(
        update={"records": [extraction.records[0].model_copy(update={"labels": ["HS", "run_7.csv", "F1"]})]}
    )
    kept = readings.applied(filed, reading, document)[0].records[0]
    assert kept.labels == ["HS", "run_7.csv", "F1"] and kept.model_extra["reading"]["spare"] == ["run_7.csv"]
    # the block gives its cells one quantity and the extractor read two names: each value keeps its own
    named_apart = extraction.model_copy(
        update={
            "records": [
                extraction.records[0].model_copy(update={"metric": "r"}),
                extraction.records[1].model_copy(update={"metric": "P"}),
            ]
        }
    )
    apart = readings.applied(named_apart, reading, document)[0].records
    assert [(r.metric, r.model_extra["reading"]["concept"]) for r in apart] == [("r", None), ("P", None)]
    assert [r.labels for r in apart] == [["HS", "F1", "r"], ["ToolA", "F1", "P"]]
    # one name for both, however it is spelled beside the block's: the block's quantity stands
    one_name = named_apart.model_copy(
        update={"records": [r.model_copy(update={"metric": "f-1"}) for r in named_apart.records]}
    )
    assert [r.metric for r in readings.applied(one_name, reading, document)[0].records] == ["F1", "F1"]
    # names that are the values' own headings (a tool, a stratum) are not quantities: the block's stands
    headings = named_apart.model_copy(
        update={"records": [r.model_copy(update={"metric": r.labels[0]}) for r in named_apart.records]}
    )
    assert len({r.metric for r in headings.records}) == 2
    assert [r.metric for r in readings.applied(headings, reading, document)[0].records] == ["F1", "F1"]
    assert readings.told(applied.records[0]) and readings.told(applied.records[2]) is None
    assert readings.told(applied.records[3]) is None
    spaced = extraction.model_copy(
        update={"records": [extraction.records[0].model_copy(update={"labels": ["HS", "F 1"]})]}
    )
    assert readings.applied(spaced, reading, document)[0].records[0].metric == "F 1"  # the extractor's spelling
    # a row printed under the row it varies keeps that row as its subject, and its own label as a condition
    under = extraction.model_copy(update={"records": [extraction.records[1].model_copy(update={"varies": "HS"})]})
    varied = readings.applied(under, reading, document)[0].records[0]
    assert (varied.system, varied.labels) == ("HS", ["HS", "ToolA", "F1"])
    assert varied.model_extra["reading"]["conditions"] == ["ToolA"]
    # values of the same table read from another file, with no cell addresses, are seated in it
    loose = {"kind": "table", "table_ref": "tbl1", "file": "article.xml"}
    twin = Extraction(work_id="w", extractor_version="v", records=[
        {"pred_id": "x", "value": "0.8", "labels": ["ToolA", "F1"], **loose},
        {"pred_id": "y", "value": "0.7", "labels": ["HS"], **loose},
        {"pred_id": "z", "value": "0.55", "labels": ["HS"], **loose},  # printed nowhere in it
    ])  # fmt: skip
    seats = readings.Placed(twin, document)
    assert seats.at == {"x": (table.id, 2, 1), "y": (table.id, 3, 1)} and list(seats.sheets) == [table.id]
    assert readings.applied(twin, reading, document)[0].records[0].system == "ToolA"
    assert readings.tokens(" 0.71* (0.02) ") == ["0.71", "0.02"]
    # two cells print the value and carry its labels alike: it is seated in neither
    both = [["caller", "F1"], ["HS", "0.9"], ["HS", "0.9"], ["ToolA", "0.8"]]
    pair = Extraction(work_id="w", extractor_version="v", records=[
        {"pred_id": "x", "value": "0.9", "labels": ["HS"], **loose},
        {"pred_id": "y", "value": "0.8", "labels": ["ToolA"], **loose},
    ])  # fmt: skip
    assert readings.seated(pair.records, {"s": blocks.Sheet("s", "s", "", "", both)}) == {"y": ("s", 3, 1)}
    assert readings.seated([], {"s": blocks.Sheet("s", "s", "", "", both)}) == {}
    assert readings.seated(pair.records, {"s": blocks.Sheet("s", "s", "", "", [["a", "b"]])}) == {}
    # a number printed in two rows: the value that names its row takes it, and the other row is the other value's
    twice = [["caller", "F1"], ["HS", "0.9"], ["HS (base)", "0.9"]]
    rows = Extraction(work_id="w", extractor_version="v", records=[
        {"pred_id": "x", "value": "0.9", "labels": ["HS*"], **loose},
        {"pred_id": "y", "value": "0.9", "labels": ["HS (base)"], **loose},
    ])  # fmt: skip
    assert readings.seated(rows.records, {"s": blocks.Sheet("s", "s", "", "", twice)}) == {
        "y": ("s", 2, 1),
        "x": ("s", 1, 1),
    }
    # fewer than half of the values are printed in any stored table: the values are their own grid
    twin.records[0].value, twin.records[1].value = "1.5", "2.5"
    assert list(readings.Placed(twin, document).sheets) == ["values:article.xml:tbl1"]
    # a block of numbers that are not results, and a table that reports none
    counts = read[0].blocks[0].model_copy(update={"category": "descriptive"})
    described = Reading(work_id="w", tables=[read[0].model_copy(update={"blocks": [counts]})])
    applied, left_out = readings.applied(extraction, described, document)
    assert [r.pred_id for r in applied.records] == ["h", "d"]
    assert left_out[0] == {"pred_id": "a", "fate": "not_a_result", "holds": "descriptive"}
    none = Reading(work_id="w", tables=[TableReading(table=table.id, reports_results=False, what="cohort sizes")])
    applied, left_out = readings.applied(extraction, none, document)
    assert [r.pred_id for r in applied.records] == ["d"] and left_out[2]["holds"] == "cohort sizes"
    # a session that said nothing changes nothing
    silent = Reading(work_id="w", tables=[TableReading(table=table.id)])
    assert readings.applied(extraction, silent, document) == (extraction, [])
    unnamed = read[0].blocks[0].model_copy(update={"subject": None, "quantity": None})
    bare = Reading(work_id="w", tables=[read[0].model_copy(update={"blocks": [unnamed]})])
    applied, _ = readings.applied(extraction, bare, document)
    # what the reading left unnamed stays as extracted, and the labels it did not use are kept
    assert applied.records[0].system is None and applied.records[0].metric is None
    assert applied.records[0].labels == ["HS", "F1"]
    kept = extraction.records[0].model_copy(
        update={"system": "Ours", "metric": "F1", "labels": ["HS", "F1", "panel b"]}
    )
    applied, _ = readings.applied(extraction.model_copy(update={"records": [kept]}), bare, document)
    assert (applied.records[0].system, applied.records[0].metric) == ("Ours", "F1")
    applied, _ = readings.applied(extraction.model_copy(update={"records": [kept]}), reading, document)
    assert applied.records[0].labels == ["HS", "panel b", "F1"] and applied.records[0].system == "HS"


def test_values_with_no_stored_cells_are_laid_out_as_a_grid_and_read() -> None:
    document = stored((hashlib.sha256(NAMED).hexdigest(), NAMED))["structure"].document
    chart = {"kind": "figure", "figure_id": "Figure 2", "file": "p.pdf", "figure_caption": "Recall by caller."}
    values = [
        {"pred_id": "f1", "value": "0.5", "labels": ["cohort A", "HS"], **chart},
        {"pred_id": "f2", "value": "0.6", "labels": ["cohort A", "ToolA"], **chart},
        {"pred_id": "f3", "value": "0.7", "labels": ["cohort B", "HS"], **chart},
        {"pred_id": "f4", "value": "0.8", "labels": ["cohort B", "HS"], **chart},  # printed under the same labels
        # a data file's rows: two label columns and a header of two levels
        {"pred_id": "g1", "kind": "table", "table_ref": "runs.csv", "file": "runs.csv", "value": "1", "labels": [],
         "row_labels": ["set 1", "HS"], "column_labels": ["test", "F1"]},
        {"pred_id": "g2", "kind": "table", "table_ref": "runs.csv", "file": "runs.csv", "value": "2", "labels": [],
         "row_labels": ["ToolA"], "column_labels": ["n"]},
        {"pred_id": "t", "kind": "text", "value": "3", "labels": []},
    ]  # fmt: skip
    extraction = Extraction(work_id="w", extractor_version="v", records=values)
    placed = readings.Placed(extraction, document)
    figure, data = placed.sheets["values:p.pdf:Figure 2"], placed.sheets["values:runs.csv:runs.csv"]
    assert figure.rows == [["", "HS", "ToolA"], ["cohort A", "0.5", "0.6"], ["cohort B", "0.7", ""]]
    assert figure.caption == "Recall by caller." and figure.label == "Figure 2"
    assert data.rows == [["", "", "test", "n"], ["", "", "F1", ""], ["set 1", "HS", "1", ""], ["ToolA", "", "", "2"]]
    assert placed.at["f4"] == placed.at["f3"] == ("values:p.pdf:Figure 2", 2, 1) and "t" not in placed.at
    assert [s.id for s in placed.most(1)] == ["values:p.pdf:Figure 2"] and len(placed.most(9)) == 2
    # the tool is on the other axis of the chart: the reading says so, and the values follow it
    block = blocks.block_of(
        {"first_row": 1, "last_row": 2, "first_col": "B", "last_col": "C", "category": "result",
         "subject": {"from": "column", "row": 0}, "quantity": {"text": "Recall"},
         "quantity_concepts": {"Recall": "recall"}, "condition": [{"from": "row", "column": "A"}],
         "evidence": "caption"},
        figure.rows, [], CONCEPTS,
    )  # fmt: skip
    reading = Reading(work_id="w", tables=[TableReading(table=figure.id, reports_results=True, blocks=[block])])
    applied, left_out = readings.applied(extraction, reading, document)
    by_id = {r.pred_id: r for r in applied.records}
    assert left_out == [] and (by_id["f2"].system, by_id["f2"].metric) == ("ToolA", "Recall")
    assert by_id["f2"].labels == ["ToolA", "cohort A", "Recall"] and by_id["f4"].system == "HS"
    assert readings.told(by_id["g1"]) is None and by_id["g1"].model_extra["row_labels"] == ["set 1", "HS"]
    # a table longer than the rows a session is shown: its last block runs to the end
    long = [["name", "score"], *([f"m{n}", "1"] for n in range(blocks.LISTED_ROWS + 20))]
    open_ended = Block(
        first_row=1, last_row=blocks.LISTED_ROWS - 1, first_col=1, last_col=1, category="result",
        subject={"from": "row", "columns": [0]},
    )  # fmt: skip
    told = blocks.facts(TableReading(table="t", blocks=[open_ended]), long, blocks.LISTED_ROWS + 10, 1)
    assert told["subject"] == f"m{blocks.LISTED_ROWS + 9}"
    assert blocks.facts(TableReading(table="t", blocks=[open_ended]), long[:50], 49, 1)["subject"] == "m48"
    closed = open_ended.model_copy(update={"last_row": 5})
    assert blocks.facts(TableReading(table="t", blocks=[closed]), long, 6, 1) is None


def test_values_under_the_same_labels_are_laid_out_by_their_metric_name_and_panel() -> None:
    def value(pred_id: str, number: str, labels: list[str], **more: str) -> ExtractedValue:
        return ExtractedValue(pred_id=pred_id, kind="figure", value=number, labels=labels, **more)

    # a bar chart that prints a correlation and its P value over each bar
    bars = [
        value("a", "0.4", ["cohort A", "HS"], metric="r"),
        value("b", "0.01", ["cohort A", "HS"], metric="P"),
        value("c", "0.5", ["cohort A", "ToolA"], metric="r"),
    ]
    grid, at = readings.rebuilt(bars)
    assert grid == [["", "HS", "HS", "ToolA"], ["", "r", "P", "r"], ["cohort A", "0.4", "0.01", "0.5"]]
    assert at == {"a": (2, 1), "b": (2, 2), "c": (2, 3)}
    # the same bars in two panels, one name: the panel is one more row label
    panels = [value("a", "0.4", ["A", "HS"], panel="a"), value("b", "0.6", ["A", "HS"], panel="b")]
    assert readings.rebuilt(panels)[0] == [["", "", "HS"], ["a", "A", "0.4"], ["b", "A", "0.6"]]
    # a name that is the value's own label, or one name for all, tells nothing apart
    same = [value("a", "1", ["A", "HS"], metric="HS"), value("b", "2", ["A", "HS"], metric="HS")]
    assert readings.rebuilt(same) == ([["", "HS"], ["A", "1"]], {"a": (1, 1), "b": (1, 1)})
    # and a grid no two values share a place in is left as its labels give it
    assert readings.rebuilt(bars[::2])[0] == [["", "HS", "ToolA"], ["cohort A", "0.4", "0.5"]]


def test_a_name_read_from_the_grid_takes_the_extractors_spelling() -> None:
    assert readings.as_extracted("miRAWRawa", ["miRAWRaw", "F1"]) == "miRAWRaw"
    assert readings.as_extracted("Net (ours)", [" Net (ours) "]) == "Net (ours)"
    assert readings.as_extracted("ESM-2 650M", ["ESM-2", ""]) == "ESM-2 650M"  # more than a mark longer
    assert readings.as_extracted("Aab", ["A"]) == "Aab" and readings.as_extracted("", ["A"]) == ""

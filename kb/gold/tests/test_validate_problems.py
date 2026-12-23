"""Every refusal of the annotation check, the group proposals and the file loader."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "annotate"))
import validate  # noqa: E402

V = "1.2"
SEM = {
    "is_result": True,
    "metric_printed": "AUC",
    "metric_concept": "auroc",
    "unit": None,
    "system_printed": {"from": "row_label", "index": 0},
    "dataset_printed": {"from": "column_header", "index": 5},
}


def sheet_cell(fid, a1, value, role="data"):
    return {
        "floor_id": fid,
        "locator": {"kind": "spreadsheet", "file": "s.xlsx", "sheet": "S1", "cell": a1},
        "value": value,
        "marker": None,
        "role": role,
        "row_labels": ["M1"],
        "column_headers": ["AUC"],
    }


def markup_cell(fid, row, col, value, role="data"):
    return {
        "floor_id": fid,
        "locator": {"kind": "markup_table", "file": "a.xml", "table_id": "t1", "row": row, "col": col},
        "value": value,
        "marker": "*",
        "role": role,
        "row_labels": ["M1 model"],
        "column_headers": ["AUC"],
    }


@pytest.fixture()
def pre(tmp_path):
    floor = [
        {"floor_id": "F001", "kind": "file", "file": "s.xlsx"},
        {"floor_id": "F002", "kind": "sheet", "file": "s.xlsx", "sheet": "S1"},
        {
            "floor_id": "F003",
            "kind": "markup_table",
            "file": "a.xml",
            "label": "Table 1",
            "sampled_addresses": ["r1c1"],
        },
        {"floor_id": "F004", "kind": "pdf_caption", "file": "p.pdf", "label": "Table 2"},
    ]
    cells = [
        sheet_cell("F002", "A1", "Model", "header"),
        sheet_cell("F002", "B2", "0.91"),
        sheet_cell("F002", "B3", "0.80"),
        markup_cell("F003", 1, 1, "0.91"),
        markup_cell("F003", 2, 1, "0.70"),
    ]
    (tmp_path / "prepass.json").write_text(json.dumps({"floor": floor}))
    (tmp_path / "grid.jsonl").write_text("\n".join(json.dumps(c) for c in cells) + "\n\n")
    return validate.Prepass(tmp_path)


def item(iid, fid, kind, status="transcribed", reason=None, **more):
    return {
        "record_type": "inventory_item",
        "protocol_version": V,
        "item_id": iid,
        "floor_id": fid,
        "kind": kind,
        "status": status,
        "not_transcribed_reason": reason,
        **more,
    }


def block(iid, ref, r0, r1, c0, c1, **more):
    return {
        "record_type": "block",
        "protocol_version": V,
        "item_id": iid,
        "block_ref": ref,
        "category": "result",
        "range": {"first_row": r0, "last_row": r1, "first_col": c0, "last_col": c1},
        "semantic": SEM,
        **more,
    }


def cell(iid, locator, **more):
    return {
        "record_type": "cell",
        "protocol_version": V,
        "item_id": iid,
        "locator": locator,
        "category": "result",
        "semantic": SEM,
        "grid_source": "parser",
        **more,
    }


def good_inventory():
    return [
        item("I1", "F001", "file", "container"),
        item("I2", "F002", "sheet"),
        item("I3", "F003", "markup_table", "transcribed-sampled"),
        item("I4", "F004", "pdf_table", "not-transcribed", "caption-reference-only"),
    ]


def problems(records, pre):
    return validate.check(records, pre)["problems"]


def has(found, *needles):
    for needle in needles:
        assert any(needle in p for p in found), (needle, found)


def test_addresses_and_cell_names():
    assert validate.split_a1("AB12") == (12, 28)
    with pytest.raises(ValueError):
        validate.split_a1("12AB")
    assert validate.address({"kind": "pdf_table", "page": 3, "row": 1, "col": 2}) == "p3r1c2"
    assert validate.address({"kind": "figure", "figure_id": "f1", "panel": "a", "bbox_px": [1, 2]}) == "f1|a|[1, 2]"
    assert validate.address({"kind": "text", "block_id": "b", "char_start": 1, "char_end": 4}) == "b@1-4"
    one = {"row_labels": ["a", "b"], "column_headers": ["h"]}
    assert validate.resolve_ref({"from": "row_label", "index": -1}, one) == "b"
    assert validate.resolve_ref({"from": "column_header", "index": 4}, one) is None
    assert validate.resolve_ref("plain", one) == "plain"
    # A locator with fields missing still has an address, so the check can name it in its message.
    assert validate.address({"kind": "spreadsheet"}) == "None!None"
    assert validate.address({"kind": "markup_table"}) == "rNonecNone"


def test_record_types_versions_and_order(pre):
    records = [
        cell("I2", {"kind": "spreadsheet", "file": "s.xlsx", "sheet": "S1", "cell": "B2"}),
        {"record_type": "note"},
        {**item("I1", "F001", "file", "container"), "protocol_version": "1.0"},
    ]
    has(
        problems(records, pre),
        "unknown record_type 'note'",
        "protocol_version must be 1.2",
        "not in the order inventory, block, cell",
    )


def test_inventory_refusals(pre):
    records = [
        item("I1", "F001", "file", "container"),
        item("I1", "F001", "file", "container"),
        item(None, "F001", "file"),
        item("I2", "F002", "chart", "done"),
        item("I3", "F003", "markup_table", "not-transcribed", "no-numeric-content"),
        item("I5", "F999", "sheet", "not-transcribed", "because"),
        item("I6", "F003", "markup_table", "container"),
    ]
    has(
        problems(records, pre),
        "missing or duplicate item_id 'I1'",
        "missing or duplicate item_id None",
        "kind 'chart' is not an item kind",
        "status 'done'",
        "no-numeric-content is not allowed for tables",
        "I5: not-transcribed needs a reason",
        "floor_id F999 is not in the parser floor",
        "floor item F004 (pdf_caption Table 2) has no inventory record",
        "floor item F003 maps to 2 inventory records",
    )


def test_block_refusals(pre):
    inventory = good_inventory()
    records = inventory + [
        block("I9", "b0", 1, 2, "A", "B"),
        block("I1", "b1", 1, 2, "A", "B"),
        block("I3", "b2", 1, 2, 1, 1),
        block("I2", "b3", "x", 2, "A", "B"),
        block("I2", "b4", 3, 2, "A", "B"),
        block("I2", "b5", 7, 9, "A", "B"),
        block("I2", "b6", 2, 3, "B", "B", category="colour", uncertainty=["guess"]),
        block("I2", "b7", 2, 2, "B", "B", category="rank", semantic={"is_result": True}),
    ]
    found = problems(records, pre)
    has(
        found,
        "block b0: unknown item I9",
        "block b1: blocks are allowed only on parser grids",
        "block b2: blocks are not allowed on sampled or non-transcribed items",
        "block b3: bad range",
        "block b4: first greater than last",
        "block b5: range holds no parser data cell",
        "block b6: category 'colour'",
        "block b6: unknown flag guess",
        "block b7: semantic.metric_printed missing",
        "block b7: is_result does not match category rank",
        "block b7: overlaps another block at S1!B2",
    )


def test_cell_refusals(pre):
    b2 = {"kind": "spreadsheet", "file": "s.xlsx", "sheet": "S1", "cell": "B2"}
    figure = {
        "kind": "figure",
        "file": "p.pdf",
        "figure_id": "f1",
        "panel": "a",
        "page": 1,
        "bbox_px": [0, 0, 1, 1],
        "image_width": 10,
        "image_height": 10,
    }
    records = good_inventory() + [
        cell("I9", b2),
        cell("I2", {"kind": "drawing"}),
        cell("I2", {"kind": "spreadsheet", "file": "s.xlsx"}),
        cell("I2", {**b2, "cell": "Z9"}),
        cell("I2", {**b2, "cell": "A1"}),
        cell("I2", b2),
        cell("I2", b2),
        cell("I4", figure, grid_source="annotator"),
        cell("I4", figure, grid_source="annotator", raw={"printed_value": "0.5"}),
        cell("I3", {"kind": "markup_table", "file": "a.xml", "table_id": "t1", "row": 2, "col": 1}),
    ]
    result = validate.check(records, pre)
    has(
        result["problems"],
        "cell I9:S1!B2: unknown item",
        "cell I2:?: locator kind 'drawing'",
        "locator missing ['sheet', 'cell']",
        "no parser cell at this locator",
        "parser role is header",
        "duplicate locator and sub_index",
        "raw.printed_value missing",
        "I2: 1 parser data cells have no record, e.g. ['S1!B3']",
        "I3: 1 parser data cells have no record",
        "I3: 1 records outside the sample list",
    )
    assert result["counts"]["by_locator_kind"] == {"spreadsheet": 2, "figure": 1, "markup_table": 1}


def test_a_sampled_table_must_say_so_and_a_cell_replaces_its_block(pre):
    inventory = good_inventory()
    inventory[2] = item("I3", "F003", "markup_table")
    b2 = {"kind": "spreadsheet", "file": "s.xlsx", "sheet": "S1", "cell": "B2"}
    records = inventory + [
        block("I2", "b1", 2, 3, "B", "B"),
        cell("I2", b2, category="rank", semantic={**SEM, "is_result": False}),
        cell("I3", {"kind": "markup_table", "file": "a.xml", "table_id": "t1", "row": 1, "col": 1}),
    ]
    result = validate.check(records, pre)
    assert result["problems"] == ["I3: the parser sampled this table; status must be transcribed-sampled"]
    by_cell = {c["locator"].get("cell"): c for c in result["expanded"]}
    assert by_cell["B2"]["category"] == "rank" and "_from_block" not in by_cell["B3"]
    assert by_cell["B3"]["semantic"]["system_printed"] == "M1" and by_cell["B3"]["semantic"]["dataset_printed"] is None


def test_equal_values_in_different_items_with_a_shared_label_are_proposed_as_one_group(pre):
    b2 = cell("I2", {"kind": "spreadsheet", "file": "s.xlsx", "sheet": "S1", "cell": "B2"})
    b3 = cell("I2", {"kind": "spreadsheet", "file": "s.xlsx", "sheet": "S1", "cell": "B3"})
    t1 = cell("I3", {"kind": "markup_table", "file": "a.xml", "table_id": "t1", "row": 1, "col": 1})
    text = {
        "record_type": "cell",
        "item_id": "I5",
        "grid_source": "annotator",
        "category": "result",
        "semantic": {},
        "locator": {"kind": "text"},
        "raw": {"printed_value": "0.91", "context": "the m1 model reached", "footnote_marker": None},
    }
    other = {**text, "item_id": "I6", "raw": {"printed_value": "0.91", "context": "unrelated words"}}
    empty = {**text, "item_id": "I7", "category": "empty-or-na"}
    words = {**text, "item_id": "I8", "raw": {"printed_value": "n/a"}}
    lost = cell("I2", {"kind": "spreadsheet", "file": "s.xlsx", "sheet": "S1", "cell": "Q1"})
    groups = validate.propose_groups([b2, b3, t1, text, other, empty, words, lost], pre)
    assert [sorted(m["item_id"] for m in g) for g in groups] == [["I2", "I3", "I5"]]
    assert validate.value_of(t1, pre) == ("0.91", "*")
    assert validate.value_of(lost, pre) == (None, None)
    assert validate.value_of(text, pre) == ("0.91", None)


def test_load_keeps_a_broken_line_as_a_problem(tmp_path, pre):
    path = tmp_path / "annotations.jsonl"
    path.write_text(json.dumps(item("I1", "F001", "file", "container")) + "\n\n{broken\n")
    records = validate.load(path)
    assert len(records) == 2
    has(problems(records, pre), "unknown record_type 'unparseable line 3")

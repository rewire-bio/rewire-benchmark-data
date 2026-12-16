import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audit_sources as a  # noqa: E402


def word(text, x0, top, width=20, height=8):
    return {"text": text, "x0": x0, "x1": x0 + width, "top": top, "bottom": top + height}


WORDS = [word("Model", 10, 100), word("AUROC", 100, 100), word("DNABERT-2", 10, 120), word("0.91", 100, 120)]


def pdf_cell(value, box, row="DNABERT-2", col="AUROC ↑"):
    return {"printed_value": value, "marker": None, "locator": {"bbox_pt": box},
            "row_labels": ["Block", row], "column_headers": [col]}


def test_squash_and_letters():
    assert a.squash("0.5 × 10^{−4}") == "0.5×10-4"
    assert a.letters("Succ. ↑") == "succ"


def test_parser_cell_against_grid():
    loc = {"file": "t.xlsx", "sheet": "S", "cell": "B2", "kind": "spreadsheet"}
    cell = {"locator": loc, "printed_value": "0.91", "row_labels": ["m"], "column_headers": ["auc"]}
    grid = {a.locator_key(loc): {"value": "0.91", "display": "0.91", "row_labels": ["m"], "column_headers": ["auc"]}}
    assert a.check_parser_cell(cell, grid)["confirmed"]
    assert a.check_parser_cell(dict(cell, printed_value="0.19"), grid)["reason"] == "value differs from grid"
    assert a.check_parser_cell(dict(cell, row_labels=["x"]), grid)["reason"] == "labels differ from grid"
    assert a.check_parser_cell(cell, {})["reason"] == "locator not in grid"


def test_pdf_cell_top_origin():
    r = a.check_pdf_cell(pdf_cell("0.91", [100, 120, 120, 128]), WORDS, 800)
    assert r["confirmed"] and r["box"] == "exact"


def test_pdf_cell_bottom_origin():
    r = a.check_pdf_cell(pdf_cell("0.91", [100, 800 - 128, 120, 800 - 120]), WORDS, 800)
    assert r["confirmed"] and r["box"] == "exact"


def test_pdf_cell_wrong_value_and_labels():
    assert a.check_pdf_cell(pdf_cell("0.19", [100, 120, 120, 128]), WORDS, 800)["reason"] == "box text differs"
    assert a.check_pdf_cell(pdf_cell("0.91", [100, 120, 120, 128], row="HyenaDNA"), WORDS, 800)["reason"] == "row label not on the line"
    assert a.check_pdf_cell(pdf_cell("0.91", [100, 120, 120, 128], col="F1"), WORDS, 800)["reason"] == "column header not above"


def test_pdf_cell_part_of_box():
    words = WORDS[:3] + [word("0.91/0.05", 100, 120, width=40)]
    r = a.check_pdf_cell(pdf_cell("0.91", [100, 120, 140, 128]), words, 800)
    assert r["confirmed"] and r["box"] == "part of box text"


def test_text_cell():
    doc = a.squash("We found an AUROC of 0.91 on the test set. Other text.")
    cell = {"printed_value": "0.91", "context": "We found an AUROC of 0.91 on the test set."}
    assert a.check_text_cell(cell, doc) == {"confirmed": True, "reason": None, "sentence_in_file": True}
    assert a.check_text_cell(dict(cell, context="An AUROC of 0.91 was found."), doc)["sentence_in_file"] is False
    assert a.check_text_cell(dict(cell, context="No number here."), doc)["reason"] == "value not in context sentence"
    assert a.check_text_cell({"printed_value": "0.77", "context": "It was 0.77."}, doc)["reason"] == "value not in file text"


def test_summarise():
    report = {"p1": [{"kind": "text", "confirmed": True}, {"kind": "figure", "confirmed": None},
                     {"kind": "text", "confirmed": False}]}
    assert a.summarise(report) == {"all": {"confirmed": 1, "not checkable": 1, "unconfirmed": 1},
                                   "figure": {"not checkable": 1}, "text": {"confirmed": 1, "unconfirmed": 1}}

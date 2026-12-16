import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "gold"), str(HERE.parent / "benchmark")]
import pdf_vs_xml  # noqa: E402


def cell(value, rows, cols, role="data", kind="markup_table", table="t1"):
    return {"value": value, "role": role, "row_labels": rows, "column_headers": cols,
            "locator": {"kind": kind, "table_id": table}}


def pred(value, row, cols):
    return {"value": value, "labels": [row, cols], "metric": None, "system": row, "context": None}


def test_candidates_need_both_files_on_the_mirror():
    f = lambda role, copies: {"role": role, "copies": copies, "sha256": role, "media_type": "x", "source_ids": ["s-" + role]}
    works = [
        {"work_id": "doi:10.1/a", "kind": "paper", "files": [f("article-pdf", ["r2", "github-release"]), f("article-xml", ["r2", "github-release"])]},
        {"work_id": "doi:10.1/b", "kind": "paper", "files": [f("article-pdf", ["r2"]), f("article-xml", ["r2", "github-release"])]},
        {"work_id": "doi:10.1/c", "kind": "paper", "files": [f("article-xml", ["r2", "github-release"])]},
    ]
    got = pdf_vs_xml.candidates(works)
    assert [c["doi"] for c in got] == ["10.1/a"] and sorted(x["path"][-3:] for x in got[0]["files"]) == ["pdf", "xml"]
    assert got[0]["source_ids"] == ["s-article-pdf", "s-article-xml"]
    assert [c["doi"] for c in pdf_vs_xml.candidates(works, any_copy=True)] == ["10.1/a", "10.1/b"]


def test_truth_is_numeric_data_cells_of_markup_tables():
    rows = [cell("0.91", ["A"], ["AUROC"]), cell("ModelA", [], [], role="stub"), cell("text", ["A"], ["Note"]),
            cell("0.5", ["A"], ["x"], kind="spreadsheet")]
    assert [c["value"] for c in pdf_vs_xml.truth_cells(rows)] == ["0.91"]


def test_compare_needs_value_and_labels_and_uses_a_pred_once():
    truth = [cell("0.91", ["ModelA"], ["AUROC"]), cell("0.91", ["ModelB"], ["AUROC"]), cell("0.40", ["ModelC"], ["AUPRC"], table="t2")]
    preds = [pred("0.91", "ModelA", "AUROC"), pred("0.40", "Other", "thing")]
    got = pdf_vs_xml.compare(truth, preds, 0.8)
    assert (got["cells"], got["value_in_pdf_reader"], got["value_and_labels"]) == (3, 2, 1)
    assert got["tables"] == {"t1": {"hit": 1, "cells": 2}, "t2": {"hit": 0, "cells": 1}}

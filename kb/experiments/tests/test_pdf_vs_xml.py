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


def work(work_id, copies=("r2", "github-release")):
    f = lambda role: {"role": role, "copies": list(copies), "sha256": f"{work_id}-{role}", "media_type": "x", "source_ids": ["s-" + role]}
    return {"work_id": work_id, "kind": "paper", "files": [f("article-pdf"), f("article-xml")]}


def test_main_lists_the_sources_to_pull(tmp_path, capsys):
    import json

    works = tmp_path / "works.jsonl"
    works.write_text(json.dumps(work("doi:10.1/a")) + "\n\n" + json.dumps(work("doi:10.1/b", copies=["r2"])) + "\n")
    listed = tmp_path / "sources.txt"
    assert pdf_vs_xml.main(["--out", str(tmp_path / "out"), "--works", str(works), "--list-sources", str(listed)]) == 0
    assert listed.read_text() == "s-article-pdf\ns-article-xml\n"
    assert capsys.readouterr().out == "1 papers\n"
    assert pdf_vs_xml.main(["--out", str(tmp_path / "out"), "--works", str(works), "--any-copy", "--list-sources", str(listed)]) == 0
    assert capsys.readouterr().out == "2 papers\n"


def test_main_scores_each_paper_whose_files_are_in_the_cache(tmp_path, monkeypatch, capsys):
    import json

    import grid

    works = tmp_path / "works.jsonl"
    works.write_text("\n".join(json.dumps(work(w)) for w in ("doi:10.1/a", "doi:10.1/gone", "doi:10.1/no-tables")) + "\n")
    built = []
    monkeypatch.setattr(pdf_vs_xml.sources, "release_object", lambda sha: None if "gone" in sha else b"x")
    monkeypatch.setattr(pdf_vs_xml.sources, "build_folder", lambda folder, paper, read: built.append(folder.name))
    rows = [cell("0.91", ["Model A"], ["AUROC"]), cell("0.50", ["Model B"], ["AUROC"]), cell("n/a", ["Model C"], ["AUROC"])]
    monkeypatch.setattr(grid, "run", lambda folder, doi: ({}, [] if "no-tables" in doi else rows))
    monkeypatch.setattr(pdf_vs_xml.pdf_rules, "extract", lambda folder, prepass, config: [pred("0.91", "Model A", "AUROC")])
    assert pdf_vs_xml.main(["--out", str(tmp_path / "out"), "--works", str(works)]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert built == ["doi_10.1_a", "doi_10.1_no-tables"]
    assert summary["papers"] == 1
    assert summary["papers_with_a_file_not_in_the_cache"] == ["doi:10.1/gone"]
    assert (summary["cells"], summary["value_in_pdf_reader"], summary["value_and_labels"]) == (2, 1, 1)
    assert summary["micro_recall"] == 0.5 and summary["macro_recall"] == 0.5
    assert summary["per_paper"]["doi:10.1/a"]["tables"] == {"t1": {"hit": 1, "cells": 2}}

"""The source audit run over a paper folder, with a stand-in for the PDF reader."""

import gzip
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import audit_sources as a  # noqa: E402
from test_audit_sources import WORDS  # noqa: E402

SHEET = {"file": "t.xlsx", "sheet": "S", "cell": "B2", "kind": "spreadsheet"}
GRID_CELL = {"locator": SHEET, "value": "0.91", "display": "0.91", "row_labels": ["m"], "column_headers": ["auc"]}


@pytest.fixture()
def pdf(monkeypatch):
    """Two pages: a table whose words are WORDS, and a page with a sentence."""
    opened = []

    class Page:
        def __init__(self, words, text):
            self.words, self.text, self.height = words, text, 800

        def extract_words(self, x_tolerance):
            return self.words

        def extract_text(self):
            return self.text

    class Pdf:
        def __init__(self, path):
            if not Path(path).exists():
                raise FileNotFoundError(path)
            opened.append(Path(path).name)
            self.pages = [
                Page(WORDS, "Model AUROC DNABERT-2 0.91"),
                Page([], None),
                Page([], "The score rose to 0.75 overall."),
            ]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    module = types.ModuleType("pdfplumber")
    module.open = Pdf
    monkeypatch.setitem(sys.modules, "pdfplumber", module)
    return opened


def gold_cell(cid, kind, value, locator, **more):
    return {
        "cell_id": cid,
        "kind": kind,
        "status": "agreed",
        "category": "result",
        "printed_value": value,
        "marker": None,
        "locator": locator,
        "row_labels": [],
        "column_headers": [],
        **more,
    }


def paper(tmp_path) -> tuple[list[dict], Path]:
    folder = tmp_path / "folders" / "paper-a"
    folder.mkdir(parents=True)
    (folder / "main.pdf").write_bytes(b"%PDF")
    (folder / "page.html").write_text("<html><body><p>Accuracy was 0.80 here.</p></body></html>")
    (folder / "article.xml").write_text("<article><p>Recall of 0.66 was seen.</p></article>")
    gold = [
        gold_cell("s1", "spreadsheet", "0.91", SHEET, row_labels=["m"], column_headers=["auc"]),
        gold_cell(
            "p1",
            "pdf_table",
            "0.91",
            {"file": "main.pdf", "page": 1, "bbox_pt": [95, 115, 125, 130]},
            row_labels=["Block", "DNABERT-2"],
            column_headers=["AUROC"],
        ),
        gold_cell("t1", "text", "0.75", {"file": "main.pdf"}, context="The score rose to 0.75 overall."),
        gold_cell("t2", "text", "0.80", {"file": "page.html"}, context="Accuracy was 0.80 here."),
        gold_cell("t3", "text", "0.66", {"file": "article.xml"}, context="Recall of 0.66 was seen."),
        gold_cell("t4", "text", "0.5", {"file": "absent.xml"}, context="A value of 0.5."),
        gold_cell("f1", "figure", "0.91", {"file": "main.pdf", "page": 1}),
        gold_cell("f2", "figure", "0.33", {"file": "main.pdf", "page": 2}),
        gold_cell("f3", "figure", "0.33", {"file": "plot.png"}),
        gold_cell("x1", "equation", "2", {"file": "main.pdf"}),
    ]
    return gold, folder


def test_each_kind_of_cell_is_checked_against_its_source(tmp_path, pdf):
    gold, folder = paper(tmp_path)
    rows = {r["cell_id"]: r for r in a.audit_paper(gold, {a.locator_key(SHEET): GRID_CELL}, a.Sources(folder))}
    assert [rows[c]["confirmed"] for c in ("s1", "p1", "t1", "t2", "t3", "f1")] == [True] * 6
    assert rows["t4"]["confirmed"] is False and rows["t4"]["reason"].startswith("source unreadable")
    assert (rows["f2"]["confirmed"], rows["f2"]["reason"]) == (None, "image only")
    assert rows["f3"]["reason"] == "image only"
    assert rows["x1"]["reason"] == "unknown kind equation"
    # One reader per PDF for pages, one more for the whole document's text.
    assert pdf == ["main.pdf", "main.pdf"]


def test_the_grid_is_read_plain_or_gzipped(tmp_path):
    line = json.dumps(GRID_CELL) + "\n"
    plain, zipped = tmp_path / "plain", tmp_path / "zipped"
    plain.mkdir()
    zipped.mkdir()
    (plain / "grid.jsonl").write_text(line)
    with gzip.open(zipped / "grid.jsonl.gz", "wt") as fh:
        fh.write(line)
    assert a.load_grid(plain) == a.load_grid(zipped) == {a.locator_key(SHEET): GRID_CELL}


def test_the_command_writes_a_summary_and_lists_what_it_could_not_confirm(tmp_path, pdf, capsys):
    gold, _ = paper(tmp_path)
    for name, cells in (("paper-a", gold), ("paper-b", [gold[2]])):
        (tmp_path / "gold" / name).mkdir(parents=True)
        (tmp_path / "gold" / name / "gold.jsonl").write_text("\n".join(json.dumps(c) for c in cells) + "\n\n")
    (tmp_path / "gold" / "notes").mkdir()
    (tmp_path / "prepass" / "paper-a").mkdir(parents=True)
    (tmp_path / "prepass" / "paper-a" / "grid.jsonl").write_text(json.dumps(GRID_CELL) + "\n")
    out = tmp_path / "report.json"
    code = a.main(
        [
            "--gold",
            str(tmp_path / "gold"),
            "--folders",
            str(tmp_path / "folders"),
            "--prepass",
            str(tmp_path / "prepass"),
            "--out",
            str(out),
        ]
    )
    assert code == 0
    report = json.loads(out.read_text())
    assert report["summary"]["all"] == {"confirmed": 6, "unconfirmed": 2, "not checkable": 3}
    assert [r["cell_id"] for r in report["unconfirmed"]["paper-a"]] == ["t4"]
    assert [r["cell_id"] for r in report["unconfirmed"]["paper-b"]] == ["t1"]
    captured = capsys.readouterr()
    assert json.loads(captured.out) == report["summary"]
    assert "paper-a 10" in captured.err

"""Grid parser on synthetic files only. No source bytes from any paper."""
import hashlib
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import grid  # noqa: E402

JATS = """<?xml version="1.0"?>
<article><body><sec><p>Text.</p>
<table-wrap id="t1"><label>Table 1</label><caption><p>Accuracy (%).</p></caption>
<table><thead>
<tr><th rowspan="2">Model</th><th colspan="2">Test sets</th></tr>
<tr><th>Set-1</th><th>Set-2</th></tr></thead>
<tbody>
<tr><td colspan="3">Group A</td></tr>
<tr><td>Base</td><td>71.2</td><td>68.0<xref ref-type="table-fn" rid="fn1">a</xref></td></tr>
<tr><td>Model P</td><td>74.5 &#177; 0.3</td><td>3.1&#215;10<sup>&#8722;4</sup></td></tr>
<tr><td>Model Q</td><td>75.9<sup>*</sup></td><td>n/a</td></tr>
</tbody></table></table-wrap>
<supplementary-material id="s1"><label>Supplementary Table S1</label><media xmlns:xlink="http://www.w3.org/1999/xlink" xlink:href="s1.xlsx"/></supplementary-material>
</sec></body></article>
"""

HTML = """<html><body><table id="tab2"><caption>Table 2</caption>
<tr><th>Method</th><th>F1</th></tr>
<tr><td>X</td><td>0.81</td></tr><tr><td>Y</td><td>0.79&dagger;</td></tr></table></body></html>"""


def make_xlsx(path: Path, big: bool = False):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "S1"
    ws["A1"], ws["B1"] = "Model", "Scores"
    ws.merge_cells("B1:C1")
    ws["A2"], ws["B2"], ws["C2"] = "", "AUC", "Recall"
    ws["A3"], ws["B3"], ws["C3"] = "M1", 0.91234, 0.5
    ws["B3"].number_format = "0.00"
    ws["C3"].number_format = "0.0%"
    ws["A4"], ws["B4"], ws["C4"] = "M2", 1234.5, 0.000123
    ws["B4"].number_format = "#,##0.0"
    ws["C4"].number_format = "0.00E+00"
    hidden = wb.create_sheet("hidden")
    hidden.sheet_state = "hidden"
    hidden["A1"] = "note"
    if big:
        b = wb.create_sheet("big")
        b.append(["id"] + [f"c{i}" for i in range(30)])
        for r in range(100):
            b.append([f"r{r}"] + [r * 0.5 + i for i in range(30)])
    wb.save(path)


@pytest.fixture()
def folder(tmp_path):
    d = tmp_path / "p0"
    d.mkdir()
    (d / "article.xml").write_text(JATS)
    (d / "page.html").write_text(HTML)
    make_xlsx(d / "s1.xlsx")
    (d / "t.tsv").write_text("name\tvalue\nA\t1,234\nB\t-0.5\n")
    files = [{"path": n, "sha256": hashlib.sha256((d / n).read_bytes()).hexdigest()} for n in
             ("article.xml", "page.html", "s1.xlsx", "t.tsv")]
    (d / "manifest.json").write_text(json.dumps({"files": files}))
    return d


def by_loc(rows):
    out = {}
    for r in rows:
        loc = r["locator"]
        key = (loc["file"], loc.get("sheet") or loc.get("table_id"), loc.get("cell") or (loc.get("row"), loc.get("col")))
        out[key] = r
    return out


def test_display_formats():
    assert grid.display(0.91234, "0.00") == "0.91"
    assert grid.display(0.5, "0.0%") == "50.0%"
    assert grid.display(1234.5, "#,##0.0") == "1,234.5"
    assert grid.display(0.000123, "0.00E+00") == "1.23E-04"
    assert grid.display(3.0, "General") == "3"
    assert grid.display(0.1 + 0.2, "General") == "0.3"
    assert grid.display(1.5, "0.0#") == "1.5"
    assert grid.display(1.25, "0.0#") == "1.25"


def test_jats(folder):
    summary, rows = grid.run(folder, "10.0000/test")
    cells = by_loc(rows)
    base_set2 = cells[("article.xml", "t1", (3, 2))]
    assert base_set2["value"] == "68.0" and base_set2["marker"] == "a"
    assert base_set2["role"] == "data"
    assert base_set2["row_labels"] == ["Group A", "Base"]
    assert base_set2["column_headers"] == ["Test sets", "Set-2"]
    exp = cells[("article.xml", "t1", (4, 2))]
    assert exp["value"] == "3.1×10^{−4}" and exp["marker"] is None
    star = cells[("article.xml", "t1", (5, 1))]
    assert star["value"] == "75.9" and star["marker"] == "*"
    assert cells[("article.xml", "t1", (2, 0))]["role"] == "stub"
    assert cells[("article.xml", "t1", (0, 0))]["role"] == "header"
    kinds = [f["kind"] for f in summary["floor"]]
    assert "supplementary_entry" in kinds and kinds.count("markup_table") == 2


def test_html(folder):
    _, rows = grid.run(folder, "10.0000/test")
    cells = by_loc(rows)
    y = cells[("page.html", "tab2", (2, 1))]
    assert y["value"] == "0.79" and y["marker"] == "†" and y["row_labels"] == ["Y"] and y["column_headers"] == ["F1"]


def test_xlsx(folder):
    summary, rows = grid.run(folder, "10.0000/test")
    cells = by_loc(rows)
    b3 = cells[("s1.xlsx", "S1", "B3")]
    assert b3["display"] == "0.91" and b3["stored"] == "0.91234" and b3["number_format"] == "0.00"
    assert b3["role"] == "data" and b3["row_labels"] == ["M1"] and b3["column_headers"] == ["Scores", "AUC"]
    c3 = cells[("s1.xlsx", "S1", "C3")]
    assert c3["column_headers"] == ["Scores", "Recall"] and c3["display"] == "50.0%"
    sheets = [f for f in summary["floor"] if f["kind"] == "sheet" and f["file"] == "s1.xlsx"]
    assert {s["sheet"]: s["hidden"] for s in sheets} == {"S1": False, "hidden": True}


def test_tsv(folder):
    _, rows = grid.run(folder, "10.0000/test")
    cells = by_loc(rows)
    assert cells[("t.tsv", None, "B2")]["value"] == "1,234"
    assert cells[("t.tsv", None, "B2")]["role"] == "data"


def test_sampling_and_determinism(tmp_path):
    d = tmp_path / "p1"
    d.mkdir()
    make_xlsx(d / "s.xlsx", big=True)
    (d / "manifest.json").write_text(json.dumps({"files": [{"path": "s.xlsx", "sha256": "x"}]}))
    s1, r1 = grid.run(d, "10.0000/big")
    s2, r2 = grid.run(d, "10.0000/big")
    assert s1 == s2 and r1 == r2
    big = next(f for f in s1["floor"] if f.get("sheet") == "big")
    assert big["size"]["data_cells"] == 3000
    assert len(big["sampled_addresses"]) == 200 and big["sampling_fraction"] == round(200 / 3000, 6)
    s3, _ = grid.run(d, "10.0000/other")
    big3 = next(f for f in s3["floor"] if f.get("sheet") == "big")
    assert big3["sampled_addresses"] != big["sampled_addresses"]


SIDE_BY_SIDE = """<?xml version="1.0"?>
<article><body><table-wrap id="s1"><label>Table 1</label><table><thead>
<tr><th>Exons</th><th>Precision A (%)</th><th>Precision B (%)</th><th>Length (kb)</th><th>Precision A (%)</th><th>Precision B (%)</th></tr></thead>
<tbody>
<tr><td>1</td><td>8</td><td>100</td><td>0.5&#8211;1</td><td>100</td><td>100</td></tr>
<tr><td>2&#8211;5</td><td>10</td><td>81</td><td>1&#8211;10</td><td>30</td><td>89</td></tr>
<tr><td>&gt;5</td><td>1</td><td>68</td><td>&gt;10</td><td>2</td><td>74</td></tr>
</tbody></table></table-wrap></body></article>
"""


def test_side_by_side_table_labels_each_half_from_its_own_label_column(tmp_path):
    (tmp_path / "article.xml").write_text(SIDE_BY_SIDE)
    sha = hashlib.sha256((tmp_path / "article.xml").read_bytes()).hexdigest()
    (tmp_path / "manifest.json").write_text(json.dumps({"files": [{"path": "article.xml", "sha256": sha}]}))
    _, rows = grid.run(tmp_path, "10.0000/side")
    cells = by_loc(rows)
    assert cells[("article.xml", "s1", (1, 1))]["row_labels"] == ["1"]
    assert cells[("article.xml", "s1", (1, 3))]["role"] == "stub"
    assert cells[("article.xml", "s1", (1, 4))]["row_labels"] == ["0.5–1"]
    assert cells[("article.xml", "s1", (3, 5))]["row_labels"] == [">10"]
    assert cells[("article.xml", "s1", (3, 5))]["column_headers"] == ["Precision B (%)"]


def test_delimited_tables_skips_malformed_csv(tmp_path):
    p = tmp_path / "bad.csv"
    p.write_bytes(b"a\n" + b"x" * 200_000)
    _, cells, _ = next(grid.delimited_tables(p, "bad.csv", ","))
    assert cells == []

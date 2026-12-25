"""The grid parser on the formats and corner cases test_grid.py leaves out."""

import datetime as dt
import hashlib
import json
import sys
import types
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import grid  # noqa: E402
from test_grid import JATS, make_xlsx  # noqa: E402


def write_manifest(folder: Path, names: list[str], extra: list[dict] | None = None) -> None:
    files = [{"path": n, "sha256": hashlib.sha256((folder / n).read_bytes()).hexdigest()} for n in names]
    (folder / "manifest.json").write_text(json.dumps({"files": files + (extra or [])}))


def test_display_of_values_that_are_not_plain_numbers():
    assert grid.display(None, "0.0") == ""
    assert grid.display("text", "0.0") == "text"
    assert grid.display(True, None) == "TRUE"
    assert grid.display(dt.date(2026, 12, 1), "yyyy-mm-dd") == "2026-12-01"
    assert grid.display(1.5e20, "General") == "1.5E+20"
    assert grid.display(1e-7, None) == "1E-07"
    assert grid.display(0.5, "0.0##") == "0.5"
    assert grid.display(0.25, "0.0##") == "0.25"
    assert grid.display(3, "0.##") == "3"
    assert grid.display(2.5, "mm:ss") == "2.5"
    assert grid._general(False) == "FALSE"


def test_stored_text_keeps_the_stored_value():
    assert grid.stored_text(None) is None
    assert grid.stored_text(False) == "FALSE"
    assert grid.stored_text(2.0) == "2"
    assert grid.stored_text(1e20) == "1e+20"
    assert grid.stored_text(0.1) == "0.1"
    assert grid.stored_text(dt.time(1, 2)) == "01:02:00"
    assert grid.stored_text(7) == "7"


def test_markers_and_numbers():
    assert grid.split_marker_text("*0.5†") == ("0.5", "*,†")
    assert grid.split_marker_text("*") == ("*", None)
    assert not grid.is_numeric(None)
    assert not grid.is_numeric("  ")
    assert grid.is_numeric("12.5%")
    assert grid.col_letter(28) == "AB"


@pytest.mark.parametrize(
    "name, head, kind",
    [
        ("a.pdf", b"%PDF-1.7", "pdf"),
        ("a.xlsx", b"PK\x03\x04", "xlsx"),
        ("a.docx", b"PK\x03\x04", "docx"),
        ("a.xls", b"\xd0\xcf\x11\xe0", "xls"),
        ("a.xml", b"<x/>", "jats"),
        ("a.dat", b"<article>", "jats"),
        ("a.htm", b"<p>", "html"),
        ("a.dat", b"<!DOCTYPE html><article>", "html"),
        ("a.tab", b"a\tb", "tsv"),
        ("a.csv", b"a,b", "csv"),
        ("a.txt", b"a", "txt"),
        ("a.zip", b"PK\x03\x04", "other"),
    ],
)
def test_sniff_goes_by_content_then_name(tmp_path, name, head, kind):
    (tmp_path / name).write_bytes(head)
    assert grid.sniff(tmp_path / name) == kind


class Cell:
    def __init__(self, ctype, value, xf_index=0):
        self.ctype, self.value, self.xf_index = ctype, value, xf_index


def fake_xlrd(rows, merged=()):
    """A stand-in for xlrd holding one sheet, enough for xls_tables."""
    module = types.ModuleType("xlrd")
    module.XL_CELL_EMPTY, module.XL_CELL_TEXT, module.XL_CELL_NUMBER, module.XL_CELL_DATE = 0, 1, 2, 3
    module.XL_CELL_BOOLEAN, module.XL_CELL_ERROR, module.XL_CELL_BLANK = 4, 5, 6
    module.error_text_from_code = {7: "#DIV/0!"}

    def as_datetime(value, datemode):
        if value < 0:
            raise ValueError("before the epoch")
        return dt.datetime(2026, 12, 1) + dt.timedelta(days=value)

    module.xldate = types.SimpleNamespace(xldate_as_datetime=as_datetime)
    sheet = types.SimpleNamespace(
        name="Old",
        nrows=len(rows),
        ncols=len(rows[0]),
        merged_cells=list(merged),
        visibility=1,
        cell=lambda r, c: rows[r][c],
    )
    book = types.SimpleNamespace(
        sheets=lambda: [sheet],
        datemode=0,
        xf_list=[types.SimpleNamespace(format_key=0)],
        format_map={0: types.SimpleNamespace(format_str="0.0")},
    )
    module.open_workbook = lambda path, formatting_info: book
    return module


def test_old_excel_sheets_are_read_cell_by_cell(tmp_path, monkeypatch):
    rows = [
        [Cell(1, "Model"), Cell(1, "Score*"), Cell(0, "")],
        [Cell(1, "M1"), Cell(2, 0.912), Cell(6, "")],
        [Cell(1, "  "), Cell(3, 1.0), Cell(3, -5.0)],
        [Cell(4, 1), Cell(5, 7), Cell(5, 99, xf_index=None)],
    ]
    monkeypatch.setitem(sys.modules, "xlrd", fake_xlrd(rows, merged=[(0, 1, 1, 3)]))
    ((table, cells, size),) = list(grid.xls_tables(tmp_path / "old.xls", "old.xls"))
    assert table["hidden"] is True and table["table_locator"] == "old.xls!Old"
    by_cell = {c["locator"]["cell"]: c for c in cells}
    assert (by_cell["B1"]["value"], by_cell["B1"]["marker"]) == ("Score", "*")
    assert by_cell["B2"]["display"] == "0.9"
    assert by_cell["B3"]["display"] == "2026-12-02T00:00:00"
    assert by_cell["C3"]["display"] == "-5.0"
    assert by_cell["A4"]["display"] == "TRUE"
    assert (by_cell["B4"]["display"], by_cell["C4"]["display"]) == ("#DIV/0!", "#ERR")
    assert "A3" not in by_cell and "C1" not in by_cell
    assert size["valued_cells"] == len(cells)


def fake_pdfplumber(pages):
    module = types.ModuleType("pdfplumber")

    class Pdf:
        def __init__(self):
            self.pages = [types.SimpleNamespace(extract_text=lambda text=text: text) for text in pages]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    module.open = lambda path: Pdf()
    return module


def test_a_folder_with_every_kind_of_file(tmp_path, monkeypatch):
    monkeypatch.setitem(
        sys.modules, "pdfplumber", fake_pdfplumber(["Intro\nTable 1. Accuracy\nSupplementary Table S2 shows", None])
    )
    monkeypatch.setitem(
        sys.modules, "xlrd", fake_xlrd([[Cell(1, "Model"), Cell(1, "AUC")], [Cell(1, "M1"), Cell(2, 0.9)]])
    )
    (tmp_path / "paper.pdf").write_bytes(b"%PDF-1.7")
    (tmp_path / "old.xls").write_bytes(b"\xd0\xcf\x11\xe0")
    (tmp_path / "broken.xlsx").write_bytes(b"PK not a workbook")
    (tmp_path / "notes.txt").write_text("nothing tabular")
    (tmp_path / "scores.csv").write_text("name,value\nA,0.5\nB, \n")
    (tmp_path / "inner.tsv").write_text("name\tvalue\nB\t0.25\n")
    write_manifest(
        tmp_path,
        ["paper.pdf", "old.xls", "broken.xlsx", "notes.txt", "scores.csv"],
        [{"path": "bundle.zip", "unpacked_from_zip": True, "members": ["inner.tsv"]}],
    )
    summary, rows = grid.run(tmp_path, "10.0000/all")
    floor = {(item["kind"], item.get("file")): item for item in summary["floor"]}
    assert floor[("file", "paper.pdf")]["pages"] == 2
    captions = [item["label"] for item in summary["floor"] if item["kind"] == "pdf_caption"]
    assert captions == ["Table 1", "Supplementary Table S2"]
    assert "parse_error" in floor[("file", "broken.xlsx")]
    assert floor[("file", "notes.txt")]["format"] == "txt"
    assert floor[("file", "inner.tsv")]["sha256"] == hashlib.sha256((tmp_path / "inner.tsv").read_bytes()).hexdigest()
    assert {row["locator"]["file"] for row in rows} == {"old.xls", "scores.csv", "inner.tsv"}
    assert summary["common_cap"] is None


def test_a_paper_over_the_cap_lowers_every_table_to_one_cap(tmp_path, monkeypatch):
    make_xlsx(tmp_path / "s1.xlsx", big=True)
    (tmp_path / "t.tsv").write_text("name\tvalue\n" + "".join(f"r{i}\t{i}.5\n" for i in range(40)))
    write_manifest(tmp_path, ["s1.xlsx", "t.tsv"])
    monkeypatch.setattr(grid, "PAPER_CAP", 60)
    summary, _ = grid.run(tmp_path, "10.0000/cap")
    assert summary["common_cap"] is not None
    assert summary["labelled_parser_cells"] <= 60
    sampled = [item for item in summary["floor"] if "sampled_addresses" in item]
    assert sampled and all(len(item["sampled_addresses"]) <= summary["common_cap"] for item in sampled)
    assert {item["sampling_fraction"] < 1 for item in sampled} == {True}


MARKUP = """<?xml version="1.0"?>
<article><body>
<table-wrap id="empty"><label>Table 9</label><graphic/></table-wrap>
<table-wrap><label>Table 2</label>
<table><tbody><tr><td>H<sub>2</sub>O<br/>line</td><td><sup>a</sup></td><td>5<xref>b</xref><sup>c</sup> </td>
<td><table><tr><td>inner</td></tr></table></td></tr></tbody>
<tfoot><tr><td>Total</td><td>1</td><td>2</td><td>3</td></tr></tfoot></table>
<table><tr><!-- note --><td><b>Sec<i>on</i>d</b></td><td>0.5</td></tr></table>
</table-wrap>
<supplementary-material><label>Data S1</label></supplementary-material>
</body></article>
"""


def test_markup_with_nested_tables_sub_and_superscripts(tmp_path):
    (tmp_path / "article.xml").write_text(MARKUP)
    write_manifest(tmp_path, ["article.xml"])
    summary, rows = grid.run(tmp_path, "10.0000/markup")
    tables = {item["table_id"]: item for item in summary["floor"] if item["kind"] == "markup_table"}
    assert tables["empty"]["has_grid"] is False
    assert [tables[f"table-wrap[1]#{n}"]["size"]["rows"] for n in range(3)] == [2, 1, 1]
    entry = next(item for item in summary["floor"] if item["kind"] == "supplementary_entry")
    assert (entry["entry_id"], entry["href"], entry["label"]) == ("supplementary-material[0]", None, "Data S1")
    values = {(r["locator"]["table_id"], r["locator"]["row"], r["locator"]["col"]): r for r in rows}
    assert values[("table-wrap[1]#0", 0, 0)]["value"] == "H_{2}O line"
    assert values[("table-wrap[1]#0", 0, 1)]["value"] == "^{a}"
    marked = values[("table-wrap[1]#0", 0, 2)]
    assert (marked["value"], marked["marker"]) == ("5", "b,c")
    # The nested table's row is not a row of the outer table; it is read as a table of its own.
    assert values[("table-wrap[1]#0", 1, 0)]["value"] == "Total"
    assert values[("table-wrap[1]#1", 0, 0)]["value"] == "inner"
    assert values[("table-wrap[1]#2", 0, 0)]["value"] == "Second"


def test_the_command_writes_the_prepass_and_the_grid(tmp_path, monkeypatch, capsys):
    (tmp_path / "article.xml").write_text(JATS)
    write_manifest(tmp_path, ["article.xml"])
    out = tmp_path / "out"
    monkeypatch.setattr(
        sys, "argv", ["grid.py", "--folder", str(tmp_path), "--paper-key", "10.0000/CLI", "--out", str(out)]
    )
    assert grid.main() == 0
    prepass = json.loads((out / "prepass.json").read_text())
    assert prepass["paper_key"] == "10.0000/cli"
    assert len((out / "grid.jsonl").read_text().splitlines()) > 0
    assert "floor items" in capsys.readouterr().out


def test_a_formula_in_a_markup_cell_is_read_without_its_source():
    from lxml import etree

    cell = etree.fromstring(
        "<td>0.52<math><semantics><mo>±</mo><annotation encoding='application/x-tex'>\\pm</annotation>"
        "</semantics></math>0.03</td>"
    )
    assert grid._cell_text(cell)[0] == "0.52±0.03"


def test_a_formula_given_in_several_forms_in_a_cell_is_read_once():
    from lxml import etree

    alt = '<inline-formula id="IEq20"><alternatives><textual-form><italic>-0.016</italic></textual-form><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"><mml:mrow><mml:mo>-</mml:mo><mml:mn>0.016</mml:mn></mml:mrow></mml:math></alternatives></inline-formula>'
    tex = '<inline-formula><alternatives><tex-math>$-0.062$</tex-math><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"><mml:mo>-</mml:mo><mml:mn>0.062</mml:mn></mml:math><inline-graphic/></alternatives></inline-formula>'
    only = '<inline-formula><alternatives><tex-math>x</tex-math><inline-graphic/></alternatives></inline-formula>'
    assert grid._cell_text(etree.fromstring(f"<td>{alt}</td>"))[0] == "-0.016"
    assert grid._cell_text(etree.fromstring(f"<td>{tex}</td>"))[0] == "-0.062"
    assert grid._cell_text(etree.fromstring(f"<td>n{only}</td>"))[0] == "n"


def test_a_sheet_is_read_up_to_the_row_at_which_it_is_full(tmp_path, monkeypatch):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Long"
    ws.append(["Item", "Score"])
    for n in range(1, 10):
        ws.append([f"item {n}", n / 10])
    wb.create_sheet("Short").append(["Model", "AUROC"])
    wb.save(tmp_path / "s.xlsx")
    (tmp_path / "t.csv").write_text("Item,Score\n" + "".join(f"i{n},0.{n}\n" for n in range(1, 10)))
    (tmp_path / "manifest.json").write_text(json.dumps({"files": [{"path": "s.xlsx", "sha256": "x"}, {"path": "t.csv", "sha256": "y"}]}))

    whole, rows = grid.run(tmp_path, "10.0000/long")
    assert len(rows) == 42 and not any("rows_from_not_read" in f for f in whole["floor"])

    summary, rows = grid.run(tmp_path, "10.0000/long", most=5)
    floor = {f.get("table_locator"): f for f in summary["floor"]}
    # Six cells fill three rows; the fourth row is the first not read, in the sheet and in the file.
    assert floor["s.xlsx!Long"]["rows_from_not_read"] == 4 and floor["s.xlsx!Long"]["size"]["valued_cells"] == 6
    assert floor["t.csv"]["rows_from_not_read"] == 4 and "rows_from_not_read" not in floor["s.xlsx!Short"]
    assert sorted(r["locator"]["cell"] for r in rows if r["locator"]["file"] == "t.csv") == ["A1", "A2", "A3", "B1", "B2", "B3"]

    old = [[Cell(1, "Item"), Cell(1, "Score")], *[[Cell(1, f"i{n}"), Cell(2, 0.5)] for n in range(9)]]
    monkeypatch.setitem(sys.modules, "xlrd", fake_xlrd(old))
    ((table, cells, _),) = list(grid.xls_tables(tmp_path / "old.xls", "old.xls", most=5))
    assert table["rows_from_not_read"] == 4 and len(cells) == 6


def test_a_sheet_of_tables_under_one_another_gives_each_its_own_header(tmp_path):
    import openpyxl

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Figure 4"
    for line in (["Method", "0-20% VAF", "20-40% VAF", None], ["VarNet", 0.5, 0.6, None], ["DeepSom", 0.4, 0.7, None], [],
                 ["Fig 4b", None, None, None], ["Method", "Purity 50%", "Purity 90%", "Full set"], ["VarNet", 0.3, 0.8, 0.77],
                 ["DeepSom", "NA", "NA", "NA"], ["Mutect", 0.2, 0.9, 0.58], [], ["Values are AUPRC", None, None, None], [],
                 ["Total", 3, 5, 2]):  # fmt: skip
        ws.append(line)
    wb.save(tmp_path / "s.xlsx")
    (tmp_path / "manifest.json").write_text(json.dumps({"files": [{"path": "s.xlsx", "sha256": "x"}]}))
    _, rows = grid.run(tmp_path, "10.0000/blocks")
    at = {r["locator"]["cell"]: r for r in rows}
    # The first table is as it was; the second has its own header rows, and its cells say so.
    assert at["B2"]["column_headers"] == ["0-20% VAF"] and "block" not in at["B2"] and at["B1"]["role"] == "header"
    assert at["B7"]["column_headers"] == ["Purity 50%"] and at["D9"]["column_headers"] == ["Full set"]
    # A header row of one cell is the block's title and names its values as a row label.
    assert at["B7"]["row_labels"] == ["Fig 4b", "VarNet"] and at["B2"]["row_labels"] == ["VarNet"]
    assert at["B6"]["role"] == "header" and at["A5"]["role"] == "header" and {at[c]["block"] for c in ("A5", "B6", "D7", "D9")} == {2}
    # A row of words between rows of numbers with no empty row before it, and a note after an
    # empty row with no numbers under it, start nothing.
    assert at["B8"]["role"] == "data" and at["B8"]["column_headers"] == ["Purity 50%"] and at["A11"].get("block") == 2
    assert at["A11"]["role"] != "header" and at["B13"]["column_headers"] == ["Purity 50%"]

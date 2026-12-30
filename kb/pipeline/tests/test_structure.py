"""The normalised store: readers, addresses that lead back to the bytes, and the saved index."""

import ast
import hashlib
import io
import json
import zipfile
from pathlib import Path

import openpyxl
import pytest
from pydantic import ValidationError

from kb.pipeline.structure import __main__ as cli
from kb.pipeline.structure import model, read, store
from kb.pipeline.structure.model import Address, Document

JATS = b"""<?xml version="1.0"?>
<article xmlns:mml="http://www.w3.org/1998/Math/MathML"><front><abstract><p>We test callers.</p></abstract></front>
<body><sec><title>Methods</title>
<p>We ran DRAGEN in high-sensitivity mode, hereafter  DRAGEN HS.</p>
<table-wrap id="T1"><label>Table 1.</label><caption><p>Precision by mode.</p></caption>
<table><thead><tr><th rowspan="2">Length</th><th colspan="2">Precision</th></tr>
<tr><th>HS</th><th>HS-F</th></tr></thead>
<tbody><tr><td>1-10</td><td>0.91</td><td><mml:math><mml:mn>0.95</mml:mn></mml:math></td></tr>
<tr><td>&gt;10</td><td></td><td colspan="x">0.97</td></tr></tbody></table>
<table-wrap-foot><p>HS-F: filtered.</p></table-wrap-foot></table-wrap>
<table-wrap id="T2"><table><tr><td> </td></tr></table></table-wrap>
</sec></body></article>"""
HTML = (
    b"<!DOCTYPE html><html><body><section><h2>Results</h2><p>GLM got 3.</p></section>"
    b"<table><tr><!-- c --><th>m</th><td>3</td></tr></table></body></html>"
)
TSV = b"caller\tF1\nUnion\t0.9\n\t\n"
README = b"# Scope\n\nUnion required one caller.\n"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def xlsx() -> bytes:
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "S1 stats"
    sheet["A1"], sheet["B2"], sheet["AB3"] = "Table S1. Callers", 0.5, "x"
    sheet.merge_cells("A1:C1")
    book.create_sheet("empty")
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def zipped(members: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.mkdir("d")
        for name, data in members.items():
            z.writestr(name, data)
    return out.getvalue()


def one(name: str, data: bytes, role: str = "supplement") -> tuple[Document, dict[str, bytes]]:
    return store.build("doi:10.1/x", [(sha(data), role, name, data)]), {sha(data): data}


def test_markup_tables_keep_spans_headers_caption_and_paths():
    doc, held = one("a.xml", JATS, "article-xml")
    (table,) = doc.tables
    assert (table.label, table.caption, table.footnotes) == ("Table 1.", "Precision by mode.", "HS-F: filtered.")
    assert (table.rows, table.cols) == (4, 3)
    by_place = {(c.row, c.col): c for c in table.cells}
    assert (by_place[1, 1].row_span, by_place[1, 2].col_span, by_place[1, 1].header) == (2, 2, True)
    assert by_place[2, 3].text == "HS-F" and by_place[3, 3].text == "0.95" and not by_place[3, 2].header
    assert (4, 2) not in by_place and by_place[4, 3].col_span == 1  # an empty cell is not stored; a bad span is 1
    assert store.grid_of(table)[0] == ["Length", "Precision", "Precision"] and store.grid_of(table)[1][0] == "Length"
    assert [p.section for p in doc.passages] == ["", "Methods", "Table 1.", "Table 1."]
    assert [p.text for p in doc.passages[2:]] == ["Precision by mode.", "HS-F: filtered."]  # caption and footnote
    assert doc.passages[1].text == "We ran DRAGEN in high-sensitivity mode, hereafter DRAGEN HS."
    assert store.check(doc, held.get) == []


def test_html_delimited_text_and_spreadsheet_addresses_resolve():
    for name, data in [("p.html", HTML), ("t.tsv", TSV), ("README.md", README), ("s.xlsx", xlsx())]:
        doc, held = one(name, data)
        assert doc.tables or doc.passages
        assert store.check(doc, held.get) == [], name
    doc, _ = one("t.tsv", TSV)
    cell = doc.tables[0].cells[2]
    assert (cell.address.value, cell.text, doc.tables[0].rows, doc.tables[0].label) == ("cell=2,1", "Union", 3, "t.tsv")
    doc, _ = one("s.xlsx", xlsx())
    assert [t.label for t in doc.tables] == ["S1 stats"]
    assert [(c.address.value, c.text, c.col_span) for c in doc.tables[0].cells] == [
        ("'S1 stats'!A1", "Table S1. Callers", 3), ("'S1 stats'!B2", "0.5", 1), ("'S1 stats'!AB3", "x", 1)]  # fmt: skip
    doc, _ = one("README.md", README)
    assert [(p.section, p.address.value) for p in doc.passages] == [("Scope", "line=0,1"), ("Scope", "line=2,3")]


def test_archive_members_are_read_and_addressed_through_the_archive(monkeypatch):
    inner = zipped({"x.txt": b"deep"})
    data = zipped({"d/t.csv": b"a,b\n1,2\n", "d/README.md": README, "d/fig.png": b"\x89PNG", "d/in.zip": inner,
                   "d/bad.xlsx": b"PK\x03\x04broken", "d/big.txt": b"x" * 5000})  # fmt: skip
    monkeypatch.setattr(read, "MAX_MEMBER_BYTES", 1000)
    doc, held = one("deposit", data)
    assert [t.address.member for t in doc.tables] == ["d/t.csv"] and len(doc.passages) == 2
    assert doc.tables[0].id == "t1" and doc.passages[0].id == "p1"
    reasons = {k.split(":", 1)[1]: v for k, v in doc.unread.items()}
    assert reasons == {
        "d/fig.png": "no reader for this kind of file",
        "d/in.zip": "an archive inside an archive",
        "d/bad.xlsx": "no reader for this kind of file",
        "d/big.txt": "larger than the limit for a member",
    }
    assert store.check(doc, held.get) == []


def test_unreadable_file_is_reported_not_raised():
    doc, _ = one("a.xml", b"<?xml version='1.0'?>")
    assert list(doc.unread.values()) == ["unreadable: ValueError"] and not doc.tables
    assert read.kind_of("x", b"<article>") == "xml" and read.kind_of("x.bin", b"\x00") == ""


def test_check_names_every_address_that_does_not_lead_back():
    doc, held = one("t.tsv", TSV)
    assert store.check(doc, lambda s: None) == [f"t1 r{r} c{c}: file {doc.files[0].sha256[:12]} is not held"
                                                 for r, c in ((1, 1), (1, 2), (2, 1), (2, 2))]  # fmt: skip
    changed = {doc.files[0].sha256: TSV.replace(b"Union", b"Majority")}
    assert store.check(doc, changed.get) == ["t1 r2 c1: cell=2,1 prints 'Majority', not 'Union'"]
    doc.tables[0].cells[0].address.value = "cell=9,9"
    doc.tables[0].cells[1].address.value = "row=1"
    assert store.check(doc, held.get) == ["t1 r1 c1: cell=9,9 is outside the file",
                                          "t1 r1 c2: not a csv-cell address: row=1"]  # fmt: skip


def test_check_follows_table_addresses_and_the_version_names_the_reader():
    doc, held = one("t.tsv", TSV)
    assert doc.tables[0].address.value == "cell=1,1-3,2"
    doc.tables[0].address.value = "cell=1,1-9,2"
    assert store.check(doc, held.get) == ["t1: cell=1,1-9,2 is outside the file"]
    doc, held = one("a.xml", JATS, "article-xml")
    doc.tables[0].address.value = "/article/gone"
    assert store.check(doc, held.get) == ["t1: /article/gone selects 0 elements"]
    assert doc.parser.version == store.version() != store.version("some reader") and len(store.version()) == 12


def at(kind: str, value: str, data: bytes, member: str | None = None) -> Address:
    return Address(file=sha(data), member=member, kind=kind, value=value, exact="")


@pytest.mark.parametrize(
    ("kind", "value", "data", "name", "why"),
    [
        ("xpath", "/article/nowhere", JATS, "a.xml", "selects 0 elements"),
        ("xpath", "//p", JATS, "a.xml", "selects 4 elements"),
        ("xpath", "][", JATS, "a.xml", "not a path"),
        ("xpath", "count(//p)", JATS, "a.xml", "selects no elements"),
        ("text-line", "line=7,8", README, "r.md", "no such line"),
        ("sheet-cell", "'none'!A1", xlsx(), "s.xlsx", "outside the file"),
        ("sheet-cell", "A1", xlsx(), "s.xlsx", "not a sheet-cell address"),
    ],
)
def test_resolve_refuses(kind, value, data, name, why):
    with pytest.raises(read.Unresolved, match=why):
        read.resolve(at(kind, value, data), data, name)


def test_resolve_refuses_a_missing_member():
    data = zipped({"a.txt": b"x"})
    with pytest.raises(read.Unresolved, match="no member b"):
        read.resolve(at("text-line", "line=0,1", data, "b.txt"), data)
    assert read.resolve(at("text-line", "line=0,1", data, "a.txt"), data) == "x"


def test_address_as_a_web_annotation_target():
    cell = Address(file="a" * 64, member="d/t.csv", kind="csv-cell", value="cell=2,1", exact="Union")
    assert cell.annotation() == {
        "source": "urn:sha256:" + "a" * 64 + "!/d/t.csv",
        "selector": {"type": "FragmentSelector", "value": "cell=2,1", "conformsTo": "http://tools.ietf.org/rfc/rfc7111",
                     "refinedBy": {"type": "TextQuoteSelector", "exact": "Union"}},
    }  # fmt: skip
    path = Address(file="a" * 64, kind="xpath", value="/a/b", exact="")
    assert path.annotation() == {
        "source": "urn:sha256:" + "a" * 64,
        "selector": {"type": "XPathSelector", "value": "/a/b"},
    }
    sheet = Address(file="a" * 64, kind="sheet-cell", value="'S'!A1", exact="")
    assert sheet.annotation()["selector"] == {"type": "FragmentSelector", "value": "'S'!A1"}


def test_the_contract_has_no_room_for_judgements():
    doc, _ = one("t.tsv", TSV)
    with pytest.raises(ValidationError):
        Document.model_validate({**doc.model_dump(), "systems": ["GLM"]})
    with pytest.raises(ValidationError):
        Address(file="short", kind="csv-cell", value="cell=1,1", exact="")


def test_save_refuses_an_unfaithful_document_and_writes_a_searchable_one(tmp_path):
    data = zipped({"d/t.tsv": TSV, "d/README.md": README})
    doc, held = one("deposit", data)
    with pytest.raises(store.Unfaithful, match="6 of 6 addresses do not resolve"):
        store.save(doc, tmp_path / "x", lambda s: None)
    assert not (tmp_path / "x").exists()
    path = store.save(doc, tmp_path / "w", held.get)
    store.save(doc, tmp_path / "w", held.get)  # a rebuild replaces the index
    assert store.load(tmp_path / "w") == doc
    index = store.Index(path)
    (hit,) = index.find('union "one caller')
    assert hit["text"] == "Union required one caller." and hit["address"].value == "line=2,3"
    assert read.resolve(hit["address"], data) == hit["text"]
    assert index.find("absent") == [] and len(index.tables()) == 1
    assert [t["label"] for t in index.tables("t.tsv")] == ["t.tsv"] and index.tables("nothing") == []
    assert read.rows_of(b"a\n" + b"x" * 200_000, ",") == []
    assert [c["text"] for c in index.cells("t1")] == ["caller", "F1", "Union", "0.9"]
    (cell,) = index.cells("t1", "Union")
    assert (cell["row"], cell["col"], cell["header"], cell["address"].member) == (2, 1, 0, "d/t.tsv")
    with pytest.raises(Exception, match="readonly"):
        index.db.execute("delete from cell")


def test_context_gives_the_caption_headings_and_row_labels_of_a_cell(tmp_path):
    doc, held = one("a.xml", JATS, "article-xml")
    index = store.Index(store.save(doc, tmp_path, held.get))
    seen = index.context("t1", 3, 3)
    assert (seen["table"], seen["caption"], seen["footnotes"]) == ("Table 1.", "Precision by mode.", "HS-F: filtered.")
    assert (seen["columns"], seen["rows"], seen["text"]) == (["Precision", "HS-F"], ["1-10"], "0.95")
    assert read.resolve(seen["address"], JATS, "a.xml") == "0.95"
    assert index.context("t1", 2, 1)["text"] == "Length"  # a place a spanning cell covers
    for table, row in (("t1", 9), ("t9", 1)):
        with pytest.raises(KeyError):
            index.context(table, row, 1)
    doc, held = one("s.xlsx", xlsx())  # no marked headers: the words above and to the left
    seen = store.Index(store.save(doc, tmp_path / "s", held.get)).context("t1", 2, 2)
    assert (seen["columns"], seen["rows"], seen["text"]) == (["Table S1. Callers"], [], "0.5")


def test_context_adds_the_section_a_row_stands_under(tmp_path):
    data = b"m\ta\tb\nGroup A\t\t\nx\t1 (0.2)\t2\nGroup B\t\t\ny\t3\t4\n9\t\t\nz\t5\t6\n"
    doc, held = one("g.tsv", data)
    index = store.Index(store.save(doc, tmp_path, held.get))
    assert index.context("t1", 3, 3)["rows"] == ["Group A", "x"]  # "1 (0.2)" is a number, not a label
    assert index.context("t1", 5, 2)["rows"] == ["Group B", "y"]
    assert index.context("t1", 7, 2)["rows"] == ["Group B", "z"]  # a lone number is no section
    assert index.context("t1", 4, 1)["rows"] == []  # a section row is not under a section


def test_context_carries_a_group_label_down_its_rows(tmp_path):
    doc, held = one("g.tsv", b"g\tm\tv\nA\tx\t1\n\ty\t2\nB\tz\t3\n\t\t4\n")
    index = store.Index(store.save(doc, tmp_path, held.get))
    assert index.context("t1", 3, 3)["rows"] == ["A", "y"]
    assert index.context("t1", 4, 3)["rows"] == ["B", "z"]
    assert index.context("t1", 5, 3)["rows"] == []  # a row with no label of its own takes none
    again = store.Index.of(doc, tmp_path / "again")  # a stage handed the stored document needs no files
    cell = next(c for c in doc.tables[0].cells if c.text == "2")
    assert again.at(cell.address) == ("t1", 3, 3) and again.context(*again.at(cell.address))["rows"] == ["A", "y"]
    assert again.at(cell.address.model_copy(update={"value": "cell=9,9"})) is None


def test_a_table_of_per_item_rows_is_cut_and_the_cut_is_reported(monkeypatch):
    monkeypatch.setattr(read, "MAX_TABLE_CELLS", 5)
    doc, held = one("raw.tsv", b"id\tscore\n" + b"".join(b"%d\t0.%d\n" % (i, i) for i in range(1, 6)))
    table = doc.tables[0]
    assert (table.rows, len(table.cells), table.cells[-1].text) == (2, 4, "0.1")  # whole rows only
    assert list(doc.unread.values()) == ["rows from 3 of 6 not read: the table has 12 cells, over 5"]
    assert store.check(doc, held.get) == []


def test_an_empty_delimited_file_has_no_table():
    doc, _ = one("e.csv", b"\n")
    assert doc.tables == [] and doc.unread == {}


def test_command_line_builds_checks_and_refuses(tmp_path, capsys, monkeypatch):
    source = tmp_path / "t.tsv"
    source.write_bytes(TSV)
    out = str(tmp_path / "store")
    assert cli.main(["build", "doi:10.1/x", out, str(source)]) == 0
    assert capsys.readouterr().out == "1 tables, 4 cells, 0 passages, 0 unread\n"
    assert cli.main(["check", out, str(source)]) == 0
    source.write_bytes(TSV.replace(b"Union", b"Majority"))
    assert cli.main(["check", out, str(source)]) == 1
    assert "is not held" in capsys.readouterr().out
    monkeypatch.setattr(store, "check", lambda doc, read: ["t1 r1 c1: moved"])
    assert cli.main(["build", "doi:10.1/x", out, str(source)]) == 1
    assert "refused: 1 of 4 addresses" in capsys.readouterr().out
    assert cli.main(["nothing"]) == 2


# ---------------------------------------------------------------------------------- the rules, enforced

HERE = Path(store.__file__).parent


def test_rule_the_contract_changes_only_with_its_schema_and_version():
    """README rule 5. To change the contract: bump SCHEMA_VERSION, then rewrite document.schema.json."""
    stored = json.loads((HERE / "document.schema.json").read_text())
    assert stored == Document.model_json_schema(), "the contract changed: see kb/pipeline/structure/README.md, rule 5"
    assert stored["properties"]["schema_version"]["const"] == model.SCHEMA_VERSION


def test_rule_the_store_depends_on_no_later_stage_and_calls_no_model():
    """README rule 2: layer 2 reads bytes and nothing else."""
    allowed = {"kb.pipeline.structure", "kb.pipeline.structure.model"}
    for path in HERE.glob("*.py"):
        for node in ast.walk(ast.parse(path.read_text())):
            names = [node.module or ""] if isinstance(node, ast.ImportFrom) else []
            names += [a.name for a in node.names] if isinstance(node, ast.Import) else []
            for name in names:
                assert not name.startswith("kb") or name in allowed, f"{path.name} imports {name}"
                assert name.split(".")[0] not in ("anthropic", "openai", "httpx", "requests"), f"{path.name}: {name}"


def test_rule_every_kind_of_address_has_a_resolver_and_a_standard():
    """README rule 3: an address kind that cannot be resolved cannot be added."""
    kinds = set(model.Kind.__args__)
    assert kinds == {"csv-cell", "sheet-cell", "xpath", "text-line", "pdf-rect"}
    readme = (HERE / "README.md").read_text()
    assert all(f"`{kind}`" in readme for kind in kinds)


def test_a_file_with_no_telling_name_is_sniffed_from_its_bytes():
    assert read.kind_of("abc123", TSV) == "tsv" and read.kind_of("abc123", b"a,b\n1,2\n3,4\n") == "csv"
    assert read.kind_of("abc123", README) == "text" and read.kind_of("abc123", b"one, two\nthree\n") == "text"
    assert read.kind_of("abc123", b"\xff\xfe\x00") == "" and read.kind_of("abc123", b"a\x00b\n") == ""
    assert read.kind_of("abc123", b"\n\n") == ""


def test_a_formula_is_read_as_printed_without_its_source():
    math = (
        '<math alttext="\\pm"><semantics><mo>±</mo>'
        '<annotation encoding="application/x-tex">\\pm</annotation>'
        '<annotation-xml encoding="MathML-Content"><csymbol>plus-or-minus</csymbol></annotation-xml>'
        "</semantics></math>"
    )
    page = (
        '<html><head><meta charset="utf-8"></head><body>'
        f"<p>The score was 0.52 {math} 0.03 on the <!-- tooltip description -->test set, well above the baseline.</p>"
        f"<table><tr><th>Model</th><th>AUC</th></tr><tr><td>A</td><td>0.52{math}0.03</td></tr></table>"
        "</body></html>"
    )
    doc, held = one("p.html", page.encode())
    assert [c.text for c in doc.tables[0].cells][-1] == "0.52±0.03"
    assert any("0.52 ± 0.03 on the test set" in p.text for p in doc.passages)
    assert store.check(doc, held.get) == []


def test_a_formula_given_in_several_forms_is_read_once():
    alt = '<inline-formula id="IEq20"><alternatives><textual-form><italic>-0.016</italic></textual-form><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"><mml:mrow><mml:mo>-</mml:mo><mml:mn>0.016</mml:mn></mml:mrow></mml:math></alternatives></inline-formula>'
    tex = '<inline-formula><alternatives><tex-math>$-0.062$</tex-math><mml:math xmlns:mml="http://www.w3.org/1998/Math/MathML"><mml:mo>-</mml:mo><mml:mn>0.062</mml:mn></mml:math><inline-graphic/></alternatives></inline-formula>'
    only = "<inline-formula><alternatives><tex-math>x</tex-math><inline-graphic/></alternatives></inline-formula>"
    article = (
        "<article><body><sec><title>Results</title>"
        f"<p>The slope was {alt} a year in the first cohort and {tex} in the second{only}, both small.</p>"
        '<table-wrap id="T2"><label>Table 2</label><table><thead><tr><th>Group</th><th>Slope</th></tr></thead>'
        f"<tbody><tr><td>A</td><td>{alt}</td></tr><tr><td>B</td><td>{tex}</td></tr></tbody></table></table-wrap>"
        "</sec></body></article>"
    )
    doc, held = one("a.xml", article.encode())
    assert [c.text for c in doc.tables[0].cells][-3:] == ["-0.016", "B", "-0.062"]
    assert any("was -0.016 a year in the first cohort and -0.062 in the second, both" in p.text for p in doc.passages)
    assert store.check(doc, held.get) == []

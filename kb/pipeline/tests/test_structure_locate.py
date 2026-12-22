"""From a file and a place, or a sentence, to the store's address: found only where it is printed."""

from __future__ import annotations

import io

import openpyxl
import pytest

from kb.pipeline.contracts import ExtractedValue, Extraction
from kb.pipeline.stages import extract
from kb.pipeline.structure import locate, read, store

from .test_structure import JATS, TSV, sha, zipped

TWO = (
    b"<article><body><p>Both tables print 0.91.</p>"
    b"<table-wrap><label>Table 1</label><table><tr><th>Model</th><th>AUROC</th></tr>"
    b"<tr><td>GLM</td><td>0.91*</td></tr></table></table-wrap>"
    b"<table-wrap><label>Table 2</label><table><tr><th>Model</th><th>F1</th></tr>"
    b"<tr><td>CNN</td><td>0.91*</td></tr></table></table-wrap>"
    b"<p>Both tables print 0.91.</p></body></article>"
)


def book() -> bytes:
    made = openpyxl.Workbook()
    sheet = made.active
    sheet.title = "S1"
    values = [("caller", "F1", "share", "n"), ("Union", 0.625, 0.4567, 12345.6), ("GATK", 0.9, True, "0.9")]
    for r, row in enumerate(values, 1):
        for c, value in enumerate(row, 1):
            sheet.cell(row=r, column=c, value=value)
    sheet["B2"].number_format, sheet["C2"].number_format, sheet["D2"].number_format = "0.00", "0.0%", "#,##0"
    made.create_sheet("S2")["B2"] = 0.625
    out = io.BytesIO()
    made.save(out)
    return out.getvalue()


def locator(*files: bytes) -> locate.Locator:
    return locate.Locator(store.build("w", [(sha(d), "supplement", f"f{i}", d) for i, d in enumerate(files)]))


def test_a_sheet_number_is_stored_as_the_sheet_prints_it():
    data = book()
    doc = store.build("w", [(sha(data), "supplement", "s.xlsx", data)])
    printed = {c.address.value: c.text for t in doc.tables for c in t.cells}
    assert (printed["'S1'!B2"], printed["'S1'!C2"], printed["'S1'!D2"]) == ("0.63", "45.7%", "12,346")
    assert (printed["'S1'!B3"], printed["'S1'!C3"], printed["'S2'!B2"]) == ("0.9", "True", "0.625")
    assert store.check(doc, {sha(data): data}.get) == []  # the resolver prints them the same way
    assert read.shown(None, "0.00") == "" and read.shown(2, "0.0") == "2.0" and read.shown(1.5, None) == "1.5"


def test_a_cell_is_found_at_the_place_the_reader_names():
    sheet, tsv, jats = book(), TSV, JATS
    found = locator(sheet, tsv, jats)
    at, why = found.cell(sha(sheet), "0.63", sheet="S1", at="B2")
    assert (at.kind, at.value, at.exact, why) == ("sheet-cell", "'S1'!B2", "0.63", "")
    assert found.cell(sha(sheet), "0.62", sheet="S1", at="B2") == (None, locate.OTHER)  # the sheet shows 0.63
    assert found.cell(sha(sheet), "0.6", sheet="S1", at="B2")[0] == at  # fewer digits copied
    assert found.cell(sha(sheet), "0.625", sheet="S2", at="B2")[0].value == "'S2'!B2"
    assert found.cell(sha(tsv), "0.9", at="B2")[0].value == "cell=2,2"
    assert found.cell(sha(jats), "0.91", at="r2c1")[0].exact == "0.91"  # the reader counts from 0
    assert found.cell(sha(jats), ">10", at="r3c0")[0].kind == "xpath"


@pytest.mark.parametrize(
    ("value", "at", "why"),
    [
        ("0.70", "B2", locate.OTHER),
        ("Union", "B2", locate.OTHER),
        ("0.63", "Z9", locate.NO_CELL),
        ("0.63", "r9c9", locate.NO_CELL),
        ("0.63", "page 2", "not a place this store knows: page 2"),
        ("", "B2", locate.OTHER),
    ],
)
def test_a_place_that_prints_something_else_is_refused(value, at, why):
    sheet = book()
    assert locator(sheet).cell(sha(sheet), value, sheet="S1", at=at) == (None, why)


def test_without_a_place_the_text_must_be_printed_once_or_the_labels_must_choose():
    found = locator(TWO, TSV)
    assert found.cell(sha(TSV), "0.9")[0].value == "cell=2,2"
    assert found.cell(sha(TSV), "0.90") == (None, locate.NOWHERE)  # no place, so no rounding
    assert found.cell(sha(TWO), "0.91*") == (None, locate.SEVERAL)
    assert found.cell(sha(TWO), "0.91*", labels=["Model", ""]) == (None, locate.SEVERAL)
    cnn, _ = found.cell(sha(TWO), "0.91*", labels=["CNN", "F1"])
    glm, _ = found.cell(sha(TWO), "0.91*", labels=["Table 1"])
    assert "table-wrap[2]" in cnn.value and "table-wrap[1]" in glm.value
    assert found.cell("0" * 64, "0.9") == (None, locate.NO_FILE)


def test_a_sentence_is_found_in_the_one_passage_that_prints_it():
    found = locator(JATS, TWO)
    at, why = found.sentence(sha(JATS), "DRAGEN", "We ran  DRAGEN in high-sensitivity mode")
    assert at.kind == "xpath" and "DRAGEN HS" in at.exact and why == ""
    assert found.sentence(sha(JATS), "0.5", "We ran DRAGEN") == (None, "the value is not in the sentence")
    assert found.sentence(sha(JATS), "x", "") == (None, "the value is not in the sentence")
    assert found.sentence(sha(JATS), "GATK", "We ran GATK.") == (None, locate.NO_SENTENCE)
    assert found.sentence(sha(TWO), "0.91", "Both tables print 0.91.") == (None, locate.SEVERAL_PASSAGES)
    assert found.sentence("0" * 64, "x", "x") == (None, locate.NO_FILE)


def test_extract_addresses_each_value_and_counts_the_rest_by_reason():
    sheet, deposit = book(), zipped({"d/t.tsv": TSV})
    document = store.build(
        "w", [(sha(d), "supplement", n, d) for n, d in (("a.xml", JATS), ("s.xlsx", sheet), ("z.zip", deposit))]
    )
    placed = [
        {"sha256": sha(JATS), "path": "article-xml-0.xml"},
        {"sha256": sha(sheet), "path": "supplement-1.xlsx"},
        {"sha256": sha(deposit), "path": "supplement-2/"},
        {"sha256": "9" * 64, "path": "repo/results.csv", "origin": "https://github.com/lab/tool"},
    ]
    values = [
        ("table", "0.91", "article-xml-0.xml", "article-xml-0.xml#T1", "r2c1", None),
        ("table", "0.63", "supplement-1.xlsx", "supplement-1.xlsx!S1", "B2", None),
        ("table", "0.9", "supplement-2/d/t.tsv", "supplement-2/d/t.tsv", "B2", None),
        ("text", "DRAGEN", "article-xml-0.xml", None, None, "We ran DRAGEN in high-sensitivity mode"),
        ("text", "DRAGEN", "article-xml-0.xml", None, None, None),
        ("figure", "0.5", "article-xml-0.xml", None, None, None),
        ("table", "1", "repo/results.csv", None, "A1", None),
        ("table", "1", "elsewhere.csv", None, "A1", None),
        ("table", "1", None, None, None, None),
    ]
    records = [
        ExtractedValue(pred_id=f"v{i}", kind=k, value=v, file=f, table_ref=ref, address=at, context=said)
        for i, (k, v, f, ref, at, said) in enumerate(values)
    ]
    out = extract.addressed(Extraction(work_id="w", extractor_version="v", records=records), document, placed)
    got = [r.printed_at for r in out.records]
    assert [a.value if a else None for a in got[:3]] == [
        "/article/body/sec/table-wrap[1]/table/tbody/tr[1]/td[2]",
        "'S1'!B2",
        "cell=2,2",
    ]
    assert got[2].member == "d/t.tsv" and got[3].kind == "xpath" and got[4:] == [None] * 5
    assert out.not_addressed == {
        "read from a code repository, which is not archived": 1,
        "read from a figure, which the store does not read": 1,
        "the value is not in the sentence": 1,
        "the value names no file of the paper": 2,
    }
    assert extract.shape(out)["with_address"] == round(4 / 9, 4)
    assert [r.address for r in out.records[:2]] == ["r2c1", "B2"]  # the reader's own cell name is kept

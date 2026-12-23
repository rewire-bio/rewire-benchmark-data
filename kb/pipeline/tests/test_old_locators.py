"""Old prose locators resolved through the source store (kb/pipeline/old_locators.py)."""

from __future__ import annotations

import hashlib
import json
import pickle
from pathlib import Path

import pytest

from kb.pipeline import old_locators as old
from kb.pipeline.contracts import Work
from kb.pipeline.structure import read, store
from kb.pipeline.structure.locate import Locator

PDF = b"%PDF-1.7 its pages are never parsed here"
CSV = b"model,AUROC,AUPRC\nAlpha,0.91,0.50\nBeta,0.80,0.50\n"
XML = b"""<article><body><sec><p>Text.</p><table-wrap><label>Table 2</label><caption><p>Scores on ClinVar</p></caption>
<table><tr><th>Model</th><th>MCC</th></tr><tr><td>Alpha</td><td>0.42</td></tr><tr><td>Beta</td><td>0.91</td></tr></table>
</table-wrap></sec></body></article>"""


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@pytest.fixture
def locator() -> Locator:
    files = [(sha(CSV), "supplement", "s.csv", CSV), (sha(XML), "article-xml", "a.xml", XML)]
    return Locator(store.build("w", files))


@pytest.mark.parametrize(
    ("value", "text", "how"),
    [
        ("0.91", "Supplement cell B2", "named cell"),
        ("0.92", "Supplement cell B2", old.ELSEWHERE),
        ("0.42", "Table 2, somewhere", "words agree"),
        ("0.91", "row 'Beta', column 'MCC'", "words agree"),
        ("0.50", "row 'Beta', column 'AUPRC'", "words agree"),
        ("0.50", "the AUPRC column", old.SEVERAL),
        ("0.42", "page 4", old.VALUE_ONLY),
        ("7", "Table 2", old.NOWHERE),
    ],
)
def test_a_value_is_placed_only_when_the_words_agree(locator: Locator, value: str, text: str, how: str) -> None:
    address, found = old.place(value, text, [sha(CSV), sha(XML)], locator)
    assert found == how and (address is not None) == (how in old.CONFIRMED)
    if address:
        assert address.exact == value
    assert old.place(value, text, ["0" * 64], locator) == (None, old.NOT_READ)


def test_hints_read_sheets_cells_tables_and_labels() -> None:
    got = old.hints("Additional file 1, sheet 'TableS6' cell E10, row 'Pancreas (8k)'")
    assert got["sheet"] == "TableS6" and got["cell"] == "E10" and got["labels"] == ["Pancreas(8k)"]
    assert old.hints("a.xlsx / Sheet1!B7")["sheet"] == "Sheet1" and old.hints("a.xlsx / Sheet1!B7")["cell"] == "B7"
    assert old.hints("Sheet1!A6:E6")["cell"] is None and old.hints("Supplementary Table S3")["tables"] == {"s3"}


def test_the_report_counts_every_result_and_changes_none(tmp_path: Path, monkeypatch, capsys) -> None:
    def result(n: int, source: str, value: str, text: str, **more) -> dict:
        attributes = {"printed_value": value, "source_locator": text, **more}
        return {"id": f"r{n}", "kind": "result", "source_ids": [source], "attributes": attributes}

    rows = [
        result(1, "s1", "0.91", "cell B2"),
        result(2, "s1", "0.42", "Table 2"),  # printed in the article, which another record holds
        result(3, "s1", "0.80", "page 9"),
        result(4, "gone", "1", "Table 1"),
        result(5, "s3", "1", "Table 1"),
        result(6, "s1", "0.91", "cell B2", locator={"address": {"file": "x"}}),  # has one already
        result(7, "s4", "0.5", "Table 3"),  # printed in a PDF, which is not parsed
    ]
    folder = tmp_path / "results"
    folder.mkdir()
    (folder / "0.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(old, "RESULTS", folder)
    monkeypatch.setattr(old, "results", lambda read=old.results: read(folder))

    def file(data: bytes, role: str, media: str, sources: list[str]) -> dict:
        return {"sha256": sha(data), "role": role, "media_type": media, "bytes": len(data), "source_ids": sources,
                "path": f"archive/{role}"}  # fmt: skip

    works = [
        {"work_id": "a", "kind": "paper", "files": [file(CSV, "supplement", "text/csv", ["s1"]),
                                                    file(XML, "article-xml", "application/xml", ["s2"])]},
        {"work_id": "b", "kind": "paper", "files": [file(b"not held", "supplement", "text/csv", ["s3"])]},
        {"work_id": "c", "kind": "paper", "files": [file(PDF, "article-pdf", "application/octet-stream", ["s4"])]},
    ]  # fmt: skip
    monkeypatch.setattr(old.works_of, "from_repository", lambda: [])
    monkeypatch.setattr(old.works_of, "from_index", lambda index, known: [Work.model_validate(w) for w in works])
    objects = tmp_path / "objects"
    objects.mkdir()
    for data in (CSV, XML, PDF):
        (objects / sha(data)).write_bytes(data)
    keys, out = tmp_path / "keys.tsv", tmp_path / "out"
    assert old.main(["plan", "--index", str(tmp_path), "--keys", str(keys)]) == 0
    assert f"{sha(CSV)}\tarchive/supplement\n" in keys.read_text() and len(keys.read_text().splitlines()) == 4
    run = ["run", "--index", str(tmp_path), "--objects", str(objects), "--out", str(out)]
    assert old.main(run) == 0
    got = json.loads((out / "report.json").read_text())
    assert got["results"] == 6 and got["confirmed"] == 2 and got["confirmed_share"] == 0.3333
    assert got["outcome"] == {
        "named cell": 1, "words agree": 1, old.VALUE_ONLY: 1, old.NOT_READ: 1, old.IN_PDF: 1,
        "the source has no file in the archive": 1,
    }  # fmt: skip
    placed = [json.loads(x) for x in (out / "addresses.jsonl").read_text().splitlines()]
    assert {r["id"] for r in placed} == {"r1", "r2"}
    # The reader and its jobs are sent to worker processes, so both must survive a copy.
    todo = old.jobs([Work.model_validate(w) for w in works], old.results())
    reader, sent = pickle.loads(pickle.dumps((old.Reader(objects), todo)))
    assert [r["id"] for job in sent for r in reader(job) if r["address"]] == ["r1", "r2"]
    # A slow work is named in the log.
    monkeypatch.setattr(old, "SLOW", 0.0)
    reader(sent[0])
    assert "a: 0 s, 2 files, 3 results" in capsys.readouterr().err
    monkeypatch.setattr(old, "SLOW", 30.0)
    # An address that does not lead back to its text is not proposed.
    monkeypatch.setattr(read, "resolve", lambda *a: "something else")
    assert old.main(run) == 0
    assert json.loads((out / "report.json").read_text())["confirmed"] == 0
    # A work that cannot be read is counted, and the rest are still reported.
    (objects / sha(CSV)).write_bytes(b"other bytes")
    assert old.main(run) == 0
    assert json.loads((out / "report.json").read_text())["outcome"]["the work could not be read: ValueError"] == 3
    assert old.report([], 0)["confirmed_share"] is None
    capsys.readouterr()


def test_a_result_read_under_two_works_is_counted_once() -> None:
    found = {"id": "r1", "work_id": "b", "how": "named cell", "address": {"file": "x", "kind": "csv-cell"}}
    rows = [{"id": "r1", "work_id": "a", "how": old.NOWHERE, "address": None}, found, {**found, "work_id": "c"}]
    assert old.once(rows) == [found]
    assert old.report(old.once(rows), 2)["outcome"]["the source has no file in the archive"] == 1


def test_a_value_no_cell_prints_says_where_else_it_may_be(monkeypatch) -> None:
    def job(*datas: bytes):
        files = [
            {
                "sha256": sha(d),
                "role": "supplement",
                "media_type": "text/csv",
                "bytes": len(d),
                "source_ids": ["s"],
                "path": "p",
            }
            for d in datas
        ]
        work = Work.model_validate({"work_id": "w", "kind": "paper", "files": files})
        return work, work.files, {"s": [{"id": "r", "value": "0.123", "text": "Table 9"}]}

    held = {sha(d): d for d in (CSV, PDF)}
    assert old.one(job(CSV), held.get)[0]["how"] == old.NOWHERE
    assert old.one(job(CSV, PDF), held.get)[0]["how"] == old.WITH_PDF
    monkeypatch.setattr(old.read, "MAX_TABLE_CELLS", 4)
    assert old.one(job(CSV), held.get)[0]["how"] == old.CUT

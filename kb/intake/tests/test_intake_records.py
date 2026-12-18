import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import records  # noqa: E402


def test_numeric_reads_the_whole_printed_value():
    cases = {
        "92.5%": ("92.5", True), "1,234": ("1234", False), "3 272 910": ("3272910", False),
        "\u22120.5": ("-0.5", False), ".93": ("0.93", False), "0.85*": ("0.85", False),
        "64.33 (0.72)": ("64.33", False), "0.91 \u00b1 0.02": ("0.91", False),
        "0.66 (0.64\u20130.68)": ("0.66", False), "1.2 [0.9, 1.5]": ("1.2", False),
        "1.2 \u00d7 10\u22125": ("0.000012", False),
    }
    for printed, want in cases.items():
        assert records.numeric(printed) == want, printed
    for printed in ("85\u2013233 (147.0)", "23.550.077", ">10", "12/40", "1,2", "-", "NA"):
        assert records.numeric(printed) == (None, False), printed


def test_metric_from_labels_then_caption_and_system_skips_metric_names():
    vocab = records.Vocab()
    pred = {"kind": "table", "metric": None, "labels": ["DNABERT-2", "G-Split"], "system": "DNABERT-2"}
    assert vocab.metric(pred) == (None, "", "")
    assert vocab.metric(pred, "Macro-F1 scores for viral taxonomy. Means (standard deviations) are reported.") == ("macro-f1", "caption", "")
    assert vocab.metric(pred, "Precision and recall for each model.") == (None, "", "")
    assert vocab.metric({**pred, "labels": ["DNABERT-2", "AUROC"]}) == ("auroc", "label", "AUROC")
    rows = {"kind": "table", "metric": None, "labels": ["Sensitivity", "ExomeDepth"], "system": None}
    assert records.system_label(rows, vocab) == "ExomeDepth"


def test_captions_from_xml(tmp_path):
    (tmp_path / "a.xml").write_text(
        '<article><table-wrap id="tbl2"><label>Table 2</label><caption><p>AUPRC on the test split.</p></caption>'
        '<table><tr><td>1</td></tr></table></table-wrap></article>')
    caps = records.Captions(tmp_path)
    assert "AUPRC" in caps({"kind": "table", "file": "a.xml", "table_ref": "a.xml#tbl2", "context": None})
    assert "AUPRC" in caps({"kind": "table", "file": "a.xml", "table_ref": None, "context": "Table 2"})
    assert caps({"kind": "text", "file": "a.xml"}) == ""


class Catalogue:
    pass


def test_build_writes_linked_records_and_requests():
    def matcher(query, catalogue):
        return {"system": "model-known"} if "Known" in query["labels"] else {}

    doc = {"work_id": "doi:10.1/x", "extractor_version": "abc", "records": [
        {"pred_id": "p1", "kind": "table", "file": "a.pdf", "table_ref": None, "address": None, "value": "0.91",
         "labels": ["Known", "AUROC"], "context": "Table 1", "figure_id": None, "panel": None,
         "metric": None, "system": "Known"},
        {"pred_id": "p2", "kind": "table", "file": "a.pdf", "table_ref": None, "address": None, "value": "0.80",
         "labels": ["NewNet", "AUROC"], "context": "Table 1", "figure_id": None, "panel": None,
         "metric": None, "system": "NewNet"},
        {"pred_id": "p3", "kind": "table", "file": "a.pdf", "table_ref": None, "address": None, "value": "12",
         "labels": ["NewNet", "Extra Count"], "context": "Table 1", "figure_id": None, "panel": None,
         "metric": "Extra Count", "system": "NewNet"},
    ]}
    out = records.build(doc, "src-x", "", Catalogue(), matcher, records.Vocab())
    by_kind = {}
    for rec in out["records"]:
        by_kind.setdefault(rec["kind"], []).append(rec)
    assert len(by_kind["result"]) == 2
    assert all(r["attributes"]["metric"] == "auroc" for r in by_kind["result"])
    assert {r["attributes"]["extraction_id"] for r in by_kind["result"]} == {"p1", "p2"}
    assert all("metric_qualifier" not in r["attributes"] for r in by_kind["result"])
    assert by_kind["result"][0]["attributes"]["locator"]["table"] == "Table 1"
    again = records.build(doc, "src-x", "", Catalogue(), matcher, records.Vocab())
    assert [r["id"] for r in again["records"]] == [r["id"] for r in out["records"]]
    for ev in by_kind["evaluation"]:
        assert sorted(link["relation"] for link in ev["links"]) == ["assessment", "data", "system"]
        assert len(ev["attributes"]["comparison"]) == 9 and ev["attributes"]["comparison"]["split"] is None
    known = [c for c in by_kind["configuration"] if c["name"] == "Known"][0]
    assert known["links"] == [{"relation": "configuration_of", "target_id": "model-known"}]
    assert [r["name"] for r in out["entity_requests"]] == ["NewNet"]
    assert out["metric_requests"] == [{"printed": "Extra Count", "values": 1}]
    assert out["counts"]["written"] == 2 and out["counts"]["no_metric"] == 1
    assert all(r["status"] == "needs_review" and r["source_ids"] == ["src-x"] for r in out["records"])
    json.dumps(out)


def pred(pid, value, labels, **more):
    base = {"pred_id": pid, "kind": "table", "file": "a.pdf", "table_ref": None, "address": None, "value": value,
            "labels": labels, "context": "Table 1", "figure_id": None, "panel": None, "metric": None,
            "system": labels[0] if labels else None}
    return {**base, **more}


def test_captions_from_pdf_and_unreadable_files(tmp_path, monkeypatch):
    import types

    class Page:
        def extract_text(self, x_tolerance=3):
            return "Some text\nTable 3: Macro-F1 for every model.\nMeans are reported.\nTable 4. Recall"

    class Pdf:
        pages = [Page()]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    def fake_open(path):
        if path.name == "bad.pdf":
            raise ValueError("not a pdf")
        return Pdf()

    monkeypatch.setitem(sys.modules, "pdfplumber", types.SimpleNamespace(open=fake_open))
    for name in ("a.pdf", "bad.pdf", "notes.txt"):
        (tmp_path / name).write_text("x")
    caps = records.Captions(tmp_path)
    assert caps(pred("p", "1", ["m"], context="Table 3")).startswith("Macro-F1 for every model. Means")
    assert caps(pred("p", "1", ["m"], context="Table 9")) == ""
    assert caps(pred("p", "1", ["m"], file="bad.pdf")) == ""
    assert caps(pred("p", "1", ["m"], file="notes.txt")) == ""
    assert caps(pred("p", "1", ["m"], file="missing.pdf")) == ""


def test_locators_groups_and_dropped_values():
    figure = pred("f", "0.5", ["Net", "AUROC"], kind="figure", figure_id="Figure 2", panel="b", context=None)
    text = pred("t", "0.7", ["Net", "AUROC"], kind="text", context="Net reaches an AUROC of 0.7.")
    cell = pred("c", "0.6", ["Net", "AUROC"], table_ref="a.xml#tbl1", address="r1c2", file="a.xml")
    assert records.where(figure) == "file a.pdf; figure Figure 2 panel b; labels Net / AUROC"
    assert records.where(text).endswith('sentence "Net reaches an AUROC of 0.7."')
    split = {**cell, "row_labels": ["Net"], "column_labels": ["Test", "AUROC"]}
    assert records.where(split) == "file a.xml; table a.xml#tbl1; cell r1c2; row Net; column Test / AUROC"
    assert records.locate(split) == {"file": "a.xml", "table": "a.xml#tbl1", "cell": "r1c2", "row_labels": ["Net"],
                                     "column_labels": ["Test", "AUROC"]}
    assert records.locate(pred("q", "1", ["Net"]))["table"] == "Table 1"
    assert records.origin_of(cell, "") == "unreported" and records.origin_of(text, "") == "author_reported"
    assert records.origin_of(cell, "AUROC on the test split.") == "author_reported"
    assert records.origin_of(cell, "Baseline numbers are taken from the original papers.") == "paper_compilation"
    assert records.group_of(text) == "a.pdf#text" and records.group_of(figure) == "a.pdf#Figure 2"
    vocab = records.Vocab()
    assert vocab.heading("  ") is None
    assert records.system_label({"labels": ["AUROC"], "system": None}, vocab) == ""
    doc = {"work_id": "doi:10.1/y", "extractor_version": "abc", "records": [
        figure, text, cell, pred("d1", "0.9", ["Net", "AUROC"]), pred("d2", "0.8", ["Net", "AUROC"]),
        pred("n", "n/a", ["Net", "AUROC"]), pred("s", "0.4", ["AUROC"], system=None),
        pred("x", "5", ["Net", "Odd"]), pred("cap", "0.3", ["Other", "G-Split"]),
    ]}
    out = records.build(doc, "src-y", "", Catalogue(), lambda q, c: {"dataset": "data-1", "benchmark": "bench-1"},
                        records.Vocab(), lambda p: "Macro-F1 scores." if p["pred_id"] == "cap" else "")
    counts = out["counts"]
    assert counts["duplicate"] == 1 and counts["not_numeric"] == 1 and counts["no_system_label"] == 1
    assert counts["no_metric"] == 1 and counts["metric_from_caption"] == 1 and counts["written"] == 5
    assert counts["dataset_linked"] == 5 and counts["benchmark_linked"] == 5 and counts["system_linked"] == 0
    assert out["metric_requests"] == []
    assert not [r for r in out["records"] if r["kind"] == "dataset_subset"]
    ids = {r["id"] for r in out["records"]}
    for rec in out["records"]:
        for link in rec["links"]:
            assert link["target_id"] in ids | {"data-1", "bench-1"}


def test_command_line(tmp_path, monkeypatch, capsys):
    doc = {"work_id": "doi:10.1/z", "extractor_version": "abc", "records": [pred("p1", "0.91", ["Net", "AUROC"])]}
    (tmp_path / "doc.json").write_text(json.dumps(doc))
    monkeypatch.setattr(records, "catalogue_and_matcher", lambda name="ranked": (Catalogue(), lambda q, c: {}))
    assert records.main(["--extraction", str(tmp_path / "doc.json"), "--source-id", "src-z",
                         "--folder", str(tmp_path), "--out", str(tmp_path / "out")]) == 0
    assert json.loads(capsys.readouterr().out)["written"] == 1
    assert len((tmp_path / "out/batch.jsonl").read_text().splitlines()) == 5
    assert json.loads((tmp_path / "out/entity-requests.json").read_text())[0]["name"] == "Net"
    assert json.loads((tmp_path / "out/receipt.json").read_text())["extractor_version"] == "abc"


def test_catalogue_and_matcher_reads_the_store():
    catalogue, matcher = records.catalogue_and_matcher()
    assert catalogue.store.records and callable(matcher)

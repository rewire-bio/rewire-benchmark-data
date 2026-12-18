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
    assert vocab.metric(pred) == (None, "")
    assert vocab.metric(pred, "Macro-F1 scores for viral taxonomy. Means (standard deviations) are reported.") == ("macro-f1", "caption")
    assert vocab.metric(pred, "Precision and recall for each model.") == (None, "")
    assert vocab.metric({**pred, "labels": ["DNABERT-2", "AUROC"]}) == ("auroc", "label")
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
    for ev in by_kind["evaluation"]:
        assert sorted(link["relation"] for link in ev["links"]) == ["assessment", "data", "system"]
    known = [c for c in by_kind["configuration"] if c["name"] == "Known"][0]
    assert known["links"] == [{"relation": "configuration_of", "target_id": "model-known"}]
    assert [r["name"] for r in out["entity_requests"]] == ["NewNet"]
    assert out["metric_requests"] == [{"printed": "Extra Count", "values": 1}]
    assert out["counts"]["written"] == 2 and out["counts"]["no_metric"] == 1
    assert all(r["status"] == "needs_review" and r["source_ids"] == ["src-x"] for r in out["records"])
    json.dumps(out)

import json
from collections import Counter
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
        "\u2212 0.002 \u00b1 0.016": ("-0.002", False), "- .5": ("-0.5", False),
        # the counts a value was worked out from, or a named spread, in the bracket after it
        "12.5% (1/8)": ("12.5", True), "98.0% [540/551]": ("98.0", True),
        "0.9904 (95% CI, 0.9715\u20131.0000)": ("0.9904", False), "0.3 (95% CrI: 0.1 to 0.5)": ("0.3", False),
        "0.81 (SD 0.02)": ("0.81", False), "5 (n = 8)": ("5", False),
        # a footnote letter after the percent sign
        "16%b (13%\u201320%)": ("16", True),
        "0.302 (\u00b1 0.003)": ("0.302", False),
        # a count printed with its total
        "12/40": ("12", False), "0/5": ("0", False), "5 / 5": ("5", False),
    }
    for printed, want in cases.items():
        assert records.numeric(printed) == want, printed
    for printed in ("85\u2013233 (147.0)", "23.550.077", ">10", "5/3", "0.71/0.65", "3/4/5", "1,2", "-", "NA", "- ", "0.5 - 0.3",
                    "0.5 (p < 0.05)", "3 (2 mm)", "12 (weeks)", "5k", "16b (13)", "0.9661\u20130.9716"):
        assert records.numeric(printed) == (None, False), printed


def test_metric_from_labels_then_caption_and_system_skips_metric_names():
    vocab = records.Vocab()
    pred = {"kind": "table", "metric": None, "labels": ["DNABERT-2", "G-Split"], "system": "DNABERT-2"}
    assert vocab.metric(pred) == (None, "", "")
    assert vocab.metric(pred, "Macro-F1 scores for viral taxonomy. Means (standard deviations) are reported.") == ("macro-f1", "caption", "")
    assert vocab.metric(pred, "Precision and recall for each model.") == (None, "", "")
    assert vocab.metric({**pred, "labels": ["DNABERT-2", "AUROC"]}) == ("auroc", "label", "AUROC")
    # a label the paper's list of systems holds as a system names no metric; a reading's subject may
    named = {**pred, "labels": ["AUROC", "set A"], "column_labels": ["AUROC"], "system": "auroc "}
    assert vocab.metric(named)[0] == "auroc" and vocab.metric({**named, "reading": {"concept": ""}})[0] == "auroc"
    assert vocab.metric({**named, "cast": {"held": ["AUROC"]}}, "Scores.") == (None, "", "")
    assert vocab.metric({**named, "cast": {"member": "AUROC"}})[0] == "auroc"
    assert vocab.metric({**named, "cast": {"outside": True}})[0] == "auroc"
    rows = {"kind": "table", "metric": None, "labels": ["Sensitivity", "ExomeDepth"], "system": None}
    assert records.system_label(rows, vocab) == "ExomeDepth"


def test_captions_from_xml(tmp_path):
    (tmp_path / "a.xml").write_text(
        '<article><table-wrap id="tbl2"><label>Table 2</label><caption><p>AUPRC on the test split.</p></caption>'
        '<table><tr><td>1</td></tr></table></table-wrap></article>')
    caps = records.Captions(tmp_path)
    assert "AUPRC" in caps({"kind": "table", "file": "a.xml", "table_ref": "a.xml#tbl2", "context": None})
    assert "AUPRC" in caps({"kind": "table", "file": "a.xml", "table_ref": None, "context": "Table 2"})
    assert "AUPRC" in caps({"kind": "table", "file": "a.xml", "table_ref": "a.xml#tbl2#0", "context": None})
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
         "labels": ["NewNet", "Vendi score"], "context": "Table 1", "figure_id": None, "panel": None,
         "metric": "Vendi score", "system": "NewNet"},
    ]}
    out = records.build(doc, "src-x", "", Catalogue(), matcher, records.Vocab())
    by_kind = {}
    for rec in out["records"]:
        by_kind.setdefault(rec["kind"], []).append(rec)
    other = [r for r in by_kind["result"] if r["attributes"]["metric"] == records.SOURCE_DEFINED]
    by_kind["result"] = [r for r in by_kind["result"] if r not in other]
    assert len(by_kind["result"]) == 2 and len(other) == 1
    assert all(r["attributes"]["metric"] == "auroc" for r in by_kind["result"])
    assert {r["attributes"]["extraction_id"] for r in by_kind["result"]} == {"p1", "p2"}
    assert all("metric_qualifier" not in r["attributes"] for r in by_kind["result"])
    assert other[0]["attributes"]["metric_qualifier"] == "metric as printed: Vendi score"
    assert by_kind["result"][0]["attributes"]["locator"]["table"] == "Table 1"
    again = records.build(doc, "src-x", "", Catalogue(), matcher, records.Vocab())
    assert [r["id"] for r in again["records"]] == [r["id"] for r in out["records"]]
    # An address goes into the locator as given and changes nothing else, ids included.
    printed = {"file": "a" * 64, "member": None, "kind": "pdf-rect", "value": "page=3&viewrect=1,2,3,4", "exact": "0.91"}
    placed = records.build({**doc, "records": [{**doc["records"][0], "printed_at": printed}, *doc["records"][1:]]},
                           "src-x", "", Catalogue(), matcher, records.Vocab())["records"]
    held = [r["attributes"]["locator"].pop("address") for r in placed if "address" in r["attributes"].get("locator", {})]
    assert held == [printed] and placed == out["records"]
    for ev in by_kind["evaluation"]:
        assert sorted(link["relation"] for link in ev["links"]) == ["assessment", "data", "system"]
        assert len(ev["attributes"]["comparison"]) == 9 and ev["attributes"]["comparison"]["split"] is None
    known = [c for c in by_kind["configuration"] if c["name"] == "Known"][0]
    assert known["links"] == [{"relation": "configuration_of", "target_id": "model-known"}]
    assert [r["name"] for r in out["entity_requests"]] == ["NewNet"]
    assert out["metric_requests"] == [{"printed": "Vendi score", "values": 1}]
    assert out["counts"]["written"] == 3 and out["counts"]["source_defined"] == 1 and out["counts"]["no_metric"] == 0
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
    assert records.origin_of({**cell, "file": "supp/Table S1.XLSX"}, "") == "author_reported"
    assert records.origin_of({**cell, "kind": "figure"}, "") == "author_reported"
    # a PDF table inside a deposited archive is the authors' data; a supplementary PDF on its own is judged as the article is
    assert records.origin_of({**cell, "file": "supplement-0/extended_data/ExtendedData1.pdf"}, "") == "author_reported"
    assert records.origin_of({**cell, "file": "supplement-0.pdf"}, "") == "unreported"
    assert records.origin_of({**cell, "file": "s1.csv", "labels": ["values taken from the original papers"]}, "") == "paper_compilation"
    assert [records.printed_direction(x) for x in ("KS ↓", "Match ↑", "AUROC", "↑↓")] == ["lower", "higher", None, None]
    assert records.origin_of(cell, "Baseline numbers are taken from the original papers.") == "paper_compilation"
    assert records.group_of(text) == "a.pdf#text" and records.group_of(figure) == "a.pdf#Figure 2"
    vocab = records.Vocab()
    assert vocab.heading("  ") is None
    assert records.system_label({"labels": ["AUROC"], "system": None}, vocab) == ""
    # the subject a table reading named stands, though it reads as a metric's short name
    read = {"labels": ["SP", "Protenix predicted complexes", "AUROC"], "system": "SP", "reading": {"subject": "row"}}
    assert records.system_label(read, vocab) == "SP"
    assert records.system_label({**read, "reading": None}, vocab) == "Protenix predicted complexes"
    assert records.system_label({**read, "system": "0.5"}, vocab) != "0.5"  # a number is no subject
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
    # every value has a row saying what became of it, and why
    fates = Counter(f["fate"] for f in out["fates"])
    assert len(out["fates"]) == counts["values"] and fates["written"] == 5
    assert (fates["duplicate"], fates["not_numeric"], fates["no_system_label"], fates["no_metric"]) == (1, 1, 1, 1)
    kept = next(f for f in out["fates"] if f["fate"] == "written")
    assert out_ids(out) >= {kept["result"], kept["evaluation"]} and kept["label"] and kept["label_from"]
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


def test_metric_lookup_reads_bracketed_names_counts_and_the_longest_caption_label():
    vocab = records.Vocab()
    assert vocab.named("Matthews correlation coefficient (MCC)")[0] == "matthews-correlation-coefficient"
    assert vocab.named("Missing Count") == ("count", True) and vocab.named("n called") == ("count", True)
    assert vocab.named("K562 (19,321 SNPs)") == (None, False)
    assert vocab.in_caption("Pearson correlation coefficient for deep learning models across four cell lines") == "pearson-correlation"
    assert vocab.in_caption("Recall for viral taxonomy and host classification.") == "recall"
    assert vocab.in_caption("Precision and recall for each model.") is None


def test_table_cells_with_the_same_labels_are_kept_and_told_apart_by_cell():
    rows = [pred("p1", "0.93", ["Net", "AUROC"], address="r1c2"), pred("p2", "0.84", ["Net", "AUROC"], address="r4c2"),
            {**pred("p3", "0.84", ["Net", "AUROC"]), "address": None}]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    results = [r for r in out["records"] if r["kind"] == "result"]
    assert out["counts"]["written"] == 2 and out["counts"]["same_labels"] == 1 and out["counts"]["duplicate"] == 1
    assert [f["of"] for f in out["fates"] if f["fate"] == "duplicate"] == ["same evaluation, metric and qualifier"]
    assert [r["attributes"].get("metric_qualifier") for r in results] == [None, "cell r4c2"]


def test_figure_values_with_the_same_labels_are_told_apart_by_panel():
    rows = [{**pred("p1", "4.0", ["Net", "AUROC"]), "panel": "A"}, {**pred("p2", "37.8", ["Net", "AUROC"]), "panel": "B"},
            {**pred("p3", "37.8", ["Net", "AUROC"]), "panel": "B"}, {**pred("p4", "12.5", ["Net", "AUROC"]), "panel": "B"}]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    results = [r for r in out["records"] if r["kind"] == "result"]
    told = {r["attributes"]["printed_value"]: r["attributes"].get("metric_qualifier") for r in results}
    assert told == {"4.0": None, "37.8": "panel B"}
    assert out["counts"]["same_labels_other_panel"] == 3 and out["counts"]["duplicate"] == 2
    # one value read twice is a duplicate; another value under the same labels and panel is not, and the fate says so
    assert out["counts"]["duplicate_other_value"] == 1
    assert [f.get("other_value") for f in out["fates"] if f["fate"] == "duplicate"] == [None, "37.8"]
    # the second reading of a value names the result that stands for it; another value names none
    stands = next(r["id"] for r in results if r["attributes"]["printed_value"] == "37.8")
    assert [f.get("result") for f in out["fates"] if f["fate"] == "duplicate"] == [stands, None]


def test_two_values_at_one_place_under_other_labels_are_written_once():
    cell = {"row_labels": ["Net"], "column_labels": ["AUROC"], "address": "r1c2"}
    rows = [pred("p1", "0.93", ["Net", "AUROC", "test"], **cell), pred("p2", "0.93", ["Net", "AUROC", "held out"], **cell)]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    assert out["counts"]["written"] == 1 and out["counts"]["duplicate"] == 1
    assert [f["result"] for f in out["fates"] if f["fate"] == "duplicate"] == [f["result"] for f in out["fates"] if f["fate"] == "written"]


def test_spread_columns_become_the_uncertainty_of_the_value_to_their_left():
    def at(pid, address, value, col):
        return {**pred(pid, value, ["Net", col], address=address), "table_ref": "a.xml#t1", "column_labels": [col], "row_labels": ["Net"]}
    rows = [at("p1", "r1c1", "0.91", "AUROC"), at("p2", "r1c2", "0.02", "SD"), at("p3", "B2", "0.80", "F1"),
            at("p4", "C2", "0.75", "F1_CI_low"), at("p5", "D2", "0.85", "F1_CI_high"), at("p6", "r3c1", "0.5", "SD"),
            at("p7", "r4c1", "0.7", "AUROC"), at("p8", "r4c2", "0.6", "ci_95_lower")]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    by = {r["attributes"]["extraction_id"]: r["attributes"] for r in out["records"] if r["kind"] == "result"}
    assert set(by) == {"p1", "p3", "p7"} and out["counts"]["spread"] == 5 and out["counts"]["with_uncertainty"] == 2
    assert sum(f["fate"] == "spread" for f in out["fates"]) == 5
    assert by["p1"]["uncertainty"] == {"type": "standard_deviation", "value": "0.02", "source_column": "SD"}
    assert by["p3"]["uncertainty"] == {"type": "confidence_interval", "lower": "0.75", "upper": "0.85",
                                       "source_column": "F1_CI_low; F1_CI_high"}
    assert "uncertainty" not in by["p7"] and by["p7"]["missing_metadata"]["uncertainty"] == {"reason": "unextracted"}
    assert set(out["uncertainty_of"]) == {"p2", "p4", "p5"}
    assert records.cell_of("AB12") == (12, 28) and records.cell_of("r3c2") == (3, 2) and records.cell_of("p3r1c1") is None


def test_heading_that_abbreviates_a_metric_of_the_caption():
    vocab = records.Vocab()
    caption = "Results across length buckets. Exact match accuracy, success rate, edit distance and JSD are reported."
    assert vocab.by_caption("CDS-Short Edit ↓", caption) == "levenshtein-distance"
    assert vocab.by_caption("Succ. ↑", caption) == vocab.heading("success rate")
    assert vocab.by_caption("K562", caption) is None
    p = {**pred("p1", "1.5", ["Net", "CDS-Short Edit ↓"]), "column_labels": ["CDS-Short Edit ↓"]}
    assert vocab.metric(p, caption) == ("levenshtein-distance", "caption", "CDS-Short Edit ↓")
    assert vocab.named("AUROC (↑)")[0] == "auroc"


def test_measure_the_vocabulary_lacks_is_kept_as_source_defined_with_its_printed_name():
    rows = [{**pred("p1", "7.5", ["Net", "Vendi"], address="r1c1"), "column_labels": ["Vendi"]},
            {**pred("p2", "3.1", ["Net", "EP-B"], address="r1c2"), "column_labels": ["EP-B"]},
            {**pred("p3", "9", ["Net", "2019"], address="r1c3"), "column_labels": ["2019"]}]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    by = {r["attributes"]["extraction_id"]: r["attributes"] for r in out["records"] if r["kind"] == "result"}
    assert set(by) == {"p1", "p2"} and out["counts"]["source_defined"] == 2 and out["counts"]["no_metric"] == 1
    assert by["p1"]["metric"] == records.SOURCE_DEFINED and by["p1"]["metric_direction"] == "unknown"
    assert by["p1"]["metric_qualifier"].startswith("metric as printed: Vendi")
    assert by["p1"]["metric_qualifier"] != by["p2"]["metric_qualifier"]
    assert {m["printed"] for m in out["metric_requests"]} == {"Vendi", "EP-B"}
    assert records.SOURCE_DEFINED in records.Vocab().directions


def test_a_table_with_its_models_in_the_columns_takes_the_system_from_the_column():
    def cell(pred_id, value, row, column, **more):
        base = pred(pred_id, value, [row, column], address=pred_id)
        return {**base, "row_labels": [row], "column_labels": [column], "system": row, **more}

    rows = [cell("p1", "80.6", "Spanish", "Model-X"), cell("p2", "70.1", "Spanish", "Other-Y"),
            cell("p3", "0.5", "Net", "AUROC"), cell("p4", "3", "Spanish", "Model-X", kind="text"),
            # a metric heading that holds a known system's name, in another table: the row is the system
            cell("p5", "0.4", "Net", "BLAST rho", context="Table 2"), cell("p6", "0.3", "Net2", "BLAST rho", context="Table 2"),
            cell("p7", "60.2", "Spanish", "Model-X tiny"),  # beside a whole-name column, a variant's column
            cell("p8", "50.2", "Spanish", "2"), cell("p9", "40.2", "Spanish", "AUROC")]  # a number, a metric heading
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}

    def decide(items, predictions, catalogue):
        return {"p1": {"system": "model-x", "system_label": "Model-X", "by": "record", "whole": True},
                "p2": {"system": None, "system_label": "Other-Y", "by": "position"},
                "p3": {"system": None, "system_label": "Net", "by": "position"},
                "p4": {"system": "model-x", "system_label": "Model-X", "by": "record", "whole": True},
                "p5": {"system": "blast", "system_label": "BLAST rho", "by": "record", "whole": False},
                "p6": {"system": None, "system_label": "BLAST rho", "by": "position"},
                "p7": {"system": "model-x", "system_label": "Model-X tiny", "by": "record"},
                "p8": {"system": None, "system_label": "2", "by": "position"},
                "p9": {"system": None, "system_label": "AUROC", "by": "position"}}
    matcher = lambda q, c: {"system": "model-x"} if "Model-X" in q["labels"] else {}  # noqa: E731
    out = records.build(doc, "src-x", "T", Catalogue(), matcher, records.Vocab(), decide=decide)
    fates = {f["pred_id"]: f for f in out["fates"]}
    assert (fates["p1"]["label"], fates["p2"]["label"], fates["p3"]["label"]) == ("Model-X", "Other-Y", "Net")
    assert fates["p1"]["system"] == "model-x" and fates["p1"]["metric_label"] == "Spanish"  # the row says what is measured
    assert fates["p4"]["label"] == "Spanish"  # a sentence's system is a reading, kept
    assert (fates["p5"]["label"], fates["p6"]["label"]) == ("Net", "Net2")
    assert fates["p7"]["label"] == "Model-X tiny"
    assert fates["p8"].get("label") != "2" and fates["p9"]["label"] == "Spanish"
    assert records.column_system(rows[2], {"system_label": "Net"}) == ""
    # a table none of whose columns has a record: the column the link stage read as the system's name
    tasks = [cell("t1", "0.61", "SMP", "GNN", context="Table 9"), cell("t2", "0.55", "SMP", "3DCNN †", context="Table 9"),
             cell("t3", "0.50", "SMP", "AUROC", context="Table 9")]
    read = lambda q, c: {"system": None, "system_name": {"GNN": "GNN", "3DCNN †": "3D CNN", "AUROC": "SMP"}[q["labels"][1]]}  # noqa: E731
    made = records.build({**doc, "records": tasks}, "src-x", "T", Catalogue(), read, records.Vocab())
    assert [f["label"] for f in made["fates"]] == ["GNN", "3DCNN", "SMP"] and made["fates"][0]["metric_label"] == "SMP"
    assert records.read_column(tasks[0], {"system": "known"}, "GNN") == "" and records.read_column(tasks[0], {}, "") == ""
    assert records.read_column({**tasks[0], "system": "Other"}, {}, "GNN") == ""
    assert records.read_column({**tasks[0], "column_labels": ["GNN", "low"]}, {}, "gnn") == "GNN"
    key, vote = {records.table_key(rows[1])}, {"system_label": "Other-Y", "by": "position"}
    assert records.voted(rows[1], vote, "", key) and records.voted(rows[1], vote, "other y", key)
    assert not records.voted(rows[1], vote, "SpliceAI2", key) and not records.voted(rows[1], vote, "", set())
    assert not records.voted({**rows[1], "kind": "figure"}, vote, "", key)
    assert not records.voted({**rows[1], "column_labels": ["n"]}, {"system_label": "n", "by": "position"}, "", key)
    assert not records.voted({**rows[1], "column_labels": ["Other-Y", "o3"]}, vote, "", key)


def test_one_name_for_a_system_the_paper_spells_several_ways():
    labels = ["Cell BLAST", "Cell_BLAST", "Cell-BLAST", "3rd: mOTU", "mOTU", "BART;", "BART; Canning et al. (2022)",
              "+ X", "- X"]
    rows = [{**pred(f"p{n}", f"0.{n + 1}", [label, "AUROC"], address=f"r{n}c1"), "column_labels": ["AUROC"]}
            for n, label in enumerate(labels)]
    rows.append({**pred("g1", "0.95", ["Known", "light", "AUROC"]), "row_labels": ["Known", "light"],
                 "column_labels": ["AUROC"], "system": "light"})
    rows.append({**pred("g2", "0.96", ["Knownish", "heavy", "AUROC"]), "row_labels": ["Knownish", "heavy"],
                 "column_labels": ["AUROC"], "system": "heavy"})
    # "light" stands under two groups, so it is a part of each; a label under one group only is a name of its own
    rows.append({**pred("g4", "0.91", ["Other", "light", "AUROC"]), "row_labels": ["Other", "light"],
                 "column_labels": ["AUROC"], "system": "light"})
    rows.append({**pred("g5", "0.92", ["Known", "Named", "AUROC"]), "row_labels": ["Known", "Named"],
                 "column_labels": ["AUROC"], "system": "Named"})
    # a known harness after the model's own label, in another table: the model stays the system
    rows.append({**pred("g3", "0.97", ["1 Model", "Known", "AUROC"], context="Table 2"), "row_labels": ["1 Model", "Known"],
                 "column_labels": ["AUROC"], "system": "1 Model"})

    def decide(items, predictions, catalogue):
        return {"p0": {"system": "m", "system_label": "Cell BLAST", "by": "record", "whole": True},
                "p5": {"system": "b", "system_label": "BART;", "by": "record", "whole": True},
                "g1": {"system": "k", "system_label": "Known", "by": "record", "whole": True},
                "g2": {"system": "k", "system_label": "Knownish", "by": "record"},
                "g3": {"system": "k", "system_label": "Known", "by": "record", "whole": True},
                "g5": {"system": "k", "system_label": "Known", "by": "record", "whole": True}}
    matcher = lambda q, c: {"system": {"Cell BLAST": "m", "BART;": "b", "Known": "k", "Knownish": "k"}.get(q["labels"][0])
                         or ("k" if "1 Model" in q["labels"] else None)}  # noqa: E731
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    out = records.build(doc, "src-x", "T", Catalogue(), matcher, records.Vocab(), decide=decide)
    names = sorted(r["name"] for r in out["records"] if r["kind"] == "configuration")
    # "BART" and "Cell BLAST" twice: under the record the link found, and for the values it did not link
    assert names == ["+ X", "- X", "1 Model", "BART", "BART", "Cell BLAST", "Cell BLAST", "Known", "Named", "heavy", "light", "mOTU"]
    fates = {f["pred_id"]: f for f in out["fates"]}
    assert fates["p5"]["system"] == "b"  # the link found the record under the label as printed
    assert fates["g1"]["system"] == "k" and fates["g2"]["system"] is None  # a row group only as a whole name
    assert fates["g3"]["label"] == "1 Model" and fates["g5"]["label"] == "Named" and fates["g4"]["label"] == "light"
    column = {**pred("c1", "0.5", ["Known", "MT-Bench", "Model-X"]), "row_labels": ["Known", "MT-Bench"],
              "column_labels": ["Model-X"], "system": "MT-Bench"}
    group = {"system": "k", "system_label": "Known", "by": "record", "whole": True}
    shared = {(records.table_key(column), "MT-Bench")}
    assert records.column_system(column, group, shared=shared) == "Known" and records.column_system(column, group) == ""
    assert records.column_system(column, group, {records.table_key(column)}, shared) == ""  # a category over a table of column systems
    assert records.bare_name("ESM-2 (650M)") == "ESM-2 (650M)" and records.spelling("A  b_c") == "abc"
    assert [records.bare_name(x) for x in ("SPIN †", "(a) RaptorX", "Wang's model*", "(a)")] == ["SPIN", "RaptorX", "Wang's model", "(a)"]


def test_values_from_vendored_code_and_run_output_are_not_written():
    files = ["repository-0/env/SE3Transformer/README.md", "repository-0/implementation/outputs/stage8/table.csv",
             "repository-0/results/table.csv", "supplement-1/outputs/table.csv", "repository-0/outputs"]
    rows = [{**pred(f"p{n}", f"0.{n + 1}", [f"Net{n}", "AUROC"]), "file": file} for n, file in enumerate(files)]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    assert [f["fate"] for f in out["fates"]] == ["beside_the_paper", "beside_the_paper", "written", "written", "written"]
    assert out["counts"]["beside_the_paper"] == 2 and not records.beside_the_paper(None)


def test_system_label_comes_from_the_link_decision_unless_it_names_the_metric():
    rows = [{**pred("p1", "0.9", ["test set", "Net", "AUROC"], address="r1c1"), "column_labels": ["AUROC"], "system": None},
            {**pred("p2", "0.8", ["val set", "Other", "AUROC"], address="r2c1"), "column_labels": ["AUROC"], "system": None},
            {**pred("p3", "0.7", ["dev set", "Third", "AUROC"], address="r3c1"), "column_labels": ["AUROC"], "system": None},
            {**pred("p4", "0.6", ["test set", "Read", "AUROC"], address="r4c1"), "column_labels": ["AUROC"], "system": "Read"}]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    seen = {}

    def decide(items, predictions, catalogue):
        seen.update(items={i["id"]: i for i in items}, predictions=predictions)
        return {"p1": {"system": None, "system_label": "Net", "by": "position"},
                "p2": {"system": None, "system_label": "AUROC", "by": "position"},
                "p3": {"system": None, "system_label": None, "by": None},
                "p4": {"system": "model-x", "system_label": "test set", "by": "record"}}
    out = records.build(doc, "src-x", "T", Catalogue(), lambda q, c: {}, records.Vocab(), decide=decide)
    names = sorted(r["name"] for r in out["records"] if r["kind"] == "configuration")
    # a label given by table position is taken only for the innermost column label (not "Net" in a row place)
    assert names == ["Read", "dev set", "test set", "val set"] and out["counts"]["system_label_from_link"] == 0
    assert out["counts"]["link_through_other_label"] == 1  # p4: not the label the extractor read
    assert seen["items"]["p1"] == {"id": "p1", "labels": ["test set", "Net", "AUROC"], "paper": "src-x", "paper_title": "T",
                                   "locator": seen["items"]["p1"]["locator"]} and set(seen["predictions"]) == {"p1", "p2", "p3", "p4"}


def test_value_the_paper_prints_again_is_written_once_from_the_repository_file():
    def at(pid, file, value, address):
        return {**pred(pid, value, ["Net", "AUROC"], address=address), "file": file, "table_ref": f"{file}#t", "system": "Net",
                "column_labels": ["AUROC"], "row_labels": ["Net"]}
    origin = "https://raw.githubusercontent.com/lab/tool/abc/results/scores.csv"
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1",
           "files": [{"sha256": "a", "path": "article-xml-0.xml"}, {"sha256": "b", "path": "repository-0/results/scores.csv", "origin": origin}],
           "records": [at("p1", "article-xml-0.xml", "0.91", "r1c1"), at("p2", "article-xml-0.xml", "91.3%", "r2c1"),
                       at("p3", "article-xml-0.xml", "0.85", "r3c1"), at("p4", "repository-0/results/scores.csv", "0.9127", "B2")]}
    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    by = {r["attributes"]["extraction_id"]: r["attributes"] for r in out["records"] if r["kind"] == "result"}
    assert set(by) == {"p3", "p4"} and out["counts"]["also_in_repository"] == 2
    assert sum(f["fate"] == "also_in_repository" for f in out["fates"]) == 2
    assert by["p4"]["locator"]["origin"] == origin and "origin" not in by["p3"]["locator"]
    assert records.rounds_to(records.Decimal("0.9127"), "0.91") and not records.rounds_to(records.Decimal("0.9127"), "0.92")
    assert not records.rounds_to(records.Decimal("4.6"), "5") and records.rounds_to(records.Decimal("5"), "5")
    assert not records.rounds_to(records.Decimal("0.913"), "91.3") and records.rounds_to(records.Decimal("0.913"), "91.3", True)
    again = {**doc, "files": [doc["files"][0], {**doc["files"][1], "origin": origin.replace("/abc/", "/def/")}]}
    moved = records.build(again, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    assert sorted(r["id"] for r in moved["records"]) == sorted(r["id"] for r in out["records"])


def test_cells_with_the_same_labels_keep_the_printed_metric_name_first():
    rows = [{**pred("p1", "7.5", ["Net", "Vendi"], address="r1c1"), "column_labels": ["Vendi"]},
            {**pred("p2", "8.5", ["Net", "Vendi"], address="r2c1"), "column_labels": ["Vendi"]}]
    out = records.build({"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}, "src-x", "", Catalogue(),
                        lambda q, c: {}, records.Vocab())
    qualifiers = sorted(r["attributes"]["metric_qualifier"] for r in out["records"] if r["kind"] == "result")
    assert qualifiers == ["metric as printed: Vendi", "metric as printed: Vendi; cell r2c1"]


def test_an_evaluation_already_in_the_store_is_linked_to_and_not_written_again():
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": [pred("p1", "0.9", ["Net", "AUROC"], address="r1c1")]}
    first = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    made = next(r["id"] for r in first["records"] if r["kind"] == "evaluation")
    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab(), reuse={made: "old-eval"})
    assert not [r for r in out["records"] if r["kind"] == "evaluation"] and out["counts"]["evaluation_reused"] == 1
    result = next(r for r in out["records"] if r["kind"] == "result")
    assert result["links"] == [{"relation": "evaluation", "target_id": "old-eval"}] and first["counts"]["evaluation_reused"] == 0


def test_a_printed_arrow_gives_a_source_defined_measure_its_direction():
    rows = [{**pred("p1", "7.5", ["Net", "Vendi ↓"], address="r1c1"), "column_labels": ["Vendi ↓"]}]
    out = records.build({"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}, "src-x", "", Catalogue(),
                        lambda q, c: {}, records.Vocab())
    assert [r["attributes"]["metric_direction"] for r in out["records"] if r["kind"] == "result"] == ["lower"]


def test_link_decision_names_the_system_when_the_extractor_read_a_split_or_an_aggregate():
    words = ["split 1", "mean", "Fold_3", "Meaner"]
    rows = [{**pred(f"p{i}", "0.9", ["RhoMax", word, "AUROC"], address=f"r{i}c1"), "column_labels": ["AUROC"], "system": word}
            for i, word in enumerate(words)]

    def decide(items, predictions, catalogue):
        return {f"p{i}": {"system": "model-rhomax", "system_label": "RhoMax", "by": "record"} for i in range(4)}

    out = records.build({"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}, "src-x", "", Catalogue(),
                        lambda q, c: {"system": "model-rhomax"}, records.Vocab(), decide=decide)
    names = sorted(r["name"] for r in out["records"] if r["kind"] == "configuration")
    assert names == ["Meaner", "RhoMax"] and out["counts"]["link_through_other_label"] == 1


def test_a_label_judged_a_system_gets_a_record_with_its_configuration_under_it():
    rows = [pred("p1", "0.9", ["NewNet", "AUROC"], address="r1c1"), pred("p2", "0.8", ["Breast", "AUROC"], address="r2c1")]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    seen = {}

    def judge(candidates, title):
        seen["candidates"], seen["title"] = candidates, title
        return {"NewNet": "model"}

    out = records.build(doc, "src-x", "A paper", Catalogue(), lambda q, c: {}, records.Vocab(), systems=judge)
    by = {r["name"]: r for r in out["records"] if r["kind"] in ("model", "configuration")}
    made = next(r for r in out["records"] if r["kind"] == "model")
    assert made["name"] == "NewNet" and made["status"] == "needs_review" and made["source_ids"] == ["src-x"]
    config = next(r for r in out["records"] if r["kind"] == "configuration" and r["name"] == "NewNet")
    assert config["links"] == [{"relation": "configuration_of", "target_id": made["id"]}] and by["Breast"]["links"] == []
    assert out["counts"]["system_created"] == 1 and [r["name"] for r in out["entity_requests"]] == ["Breast"]
    assert set(out["entity_requests"][0]) == {"name", "kind", "work_id", "where"}
    assert seen["title"] == "A paper" and seen["candidates"][0]["beside"] == ["AUROC"]
    plain = records.build(doc, "src-x", "A paper", Catalogue(), lambda q, c: {}, records.Vocab())
    assert not [r for r in plain["records"] if r["kind"] == "model"] and len(plain["entity_requests"]) == 2


def test_a_label_the_link_stage_puts_under_two_systems_is_two_configurations():
    rows = [pred("p1", "0.5", ["Random", "AUROC"], address="r1c1", context="Table 1"),
            pred("p2", "0.6", ["Random", "AUROC"], address="r1c1", context="Table 2"),
            pred("p3", "0.7", ["Random", "AUROC"], address="r1c1", context="Table 3")]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    judge = lambda candidates, title: {c["name"]: "method" for c in candidates}  # noqa: E731

    for linked in (("p1", "p3"), ("p2", "p3"), ("p1",)):  # linked value first, unlinked first, one linked
        match = lambda q, c, linked=linked: {"system": "m-random"} if q["id"] in linked else {}  # noqa: E731
        out = records.build(doc, "src-x", "A paper", Catalogue(), match, records.Vocab(), systems=judge)
        configs = [r for r in out["records"] if r["kind"] == "configuration"]
        made = next(r for r in out["records"] if r["kind"] == "method")
        assert sorted(r["links"][0]["target_id"] for r in configs) == sorted(["m-random", made["id"]])
        assert all(r["name"] == "Random" for r in configs) and out["counts"]["system_created"] == 1
        under = {r["id"]: r["links"][0]["target_id"] for r in configs}
        results = {r["attributes"]["extraction_id"]: r for r in out["records"] if r["kind"] == "result"}
        system_of = {r["id"]: next(x["target_id"] for x in r["links"] if x["relation"] == "system")
                     for r in out["records"] if r["kind"] == "evaluation"}
        for pid, result in results.items():
            config = next(system_of[x["target_id"]] for x in result["links"] if x["target_id"] in system_of)
            assert (under[config] == "m-random") == (pid in linked)
        assert out["counts"]["label_under_two_systems"] == (1 if linked == ("p1", "p3") else 2)  # values moved


def test_labels_not_judged_systems_go_under_the_system_the_link_stage_read_for_them():
    rows = [pred("p1", "0.9", ["100M", "AUROC"], address="r1c1"), pred("p2", "0.8", ["4B", "AUROC"], address="r2c1"),
            pred("p3", "0.7", ["Other", "AUROC"], address="r3c1"), pred("p4", "0.6", ["BLASSO", "AUROC"], address="r4c1"),
            pred("p5", "0.5", ["Odd", "AUROC"], address="r5c1")]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    named = {"p1": {"system_name": "GenomeOcean"}, "p2": {"system_name": " GenomeOcean "},
             "p4": {"system_name": "Bayesian LASSO"}, "p5": {"system_name": "Nothing"},
             "p3": {"system_name": "Other", "system_quote": "Other, our model, was trained on"}}
    asked, read = [], {}

    def judge(candidates, title):
        asked.append(sorted(c["name"] for c in candidates))
        read.update({c["name"]: c.get("read") for c in candidates if c.get("read")})
        return {"GenomeOcean": "model", "BLASSO": "method", **({"Other": "model"} if read else {})}

    out = records.build(doc, "src-x", "A paper", Catalogue(), lambda q, c: named.get(q["id"], {}), records.Vocab(), systems=judge)
    # the labels are judged first, as they always were; only then the names read for the labels left
    assert asked == [["100M", "4B", "BLASSO", "Odd", "Other"], ["GenomeOcean", "Nothing", "Other"]]
    # a label the judge refused on its own is asked again with the paper's words the linker read it from
    assert read == {"Other": "Other, our model, was trained on"}
    made = {r["name"]: r["id"] for r in out["records"] if r["kind"] in ("model", "method")}
    assert sorted(made) == ["BLASSO", "GenomeOcean", "Other"] and out["counts"]["system_created"] == 3
    configs = {r["name"]: [x["target_id"] for x in r["links"]] for r in out["records"] if r["kind"] == "configuration"}
    assert configs == {"100M": [made["GenomeOcean"]], "4B": [made["GenomeOcean"]], "BLASSO": [made["BLASSO"]],
                       "Odd": [], "Other": [made["Other"]]}
    assert [r["name"] for r in out["entity_requests"]] == ["Odd"]
    assert set(out["entity_requests"][0]) == {"name", "kind", "work_id", "where"}


def test_an_unlinked_label_read_under_two_systems_is_a_configuration_of_each():
    rows = [pred("p1", "3.65", ["w/o labels", "AUROC"], address="r1c1"), pred("p2", "2.72", ["w/o labels", "AUROC"], address="r2c1"),
            pred("p3", "2.70", ["w/o labels", "AUROC"], address="r3c1"), pred("p4", "4.0", ["Kimi", "AUROC"], address="r4c1"),
            pred("p5", "2.5", ["w/o labels", "AUROC"], address="r5c1")]  # no name read: the label's first configuration
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    named = {"p1": {"system_name": "GLM"}, "p2": {"system_name": "Kimi"}, "p3": {"system_name": "kimi"}}
    asked = []

    def judge(candidates, title):
        asked.append([(c["name"], c["beside"]) for c in candidates])
        return {c["name"]: "model" for c in candidates if c["name"] in ("GLM", "Kimi")}

    rows.append(pred("p6", "1.5", ["w/o text", "AUROC"], address="r6c1"))
    rows.append(pred("p7", "1.4", ["w/o text", "AUROC"], address="r7c1"))
    named |= {"p6": {"system_name": "Nothing"}, "p7": {"system_name": "Nil"}}
    out = records.build(doc, "src-x", "A paper", Catalogue(), lambda q, c: named.get(q["id"], {}), records.Vocab(), systems=judge)
    made = {r["id"]: r["name"] for r in out["records"] if r["kind"] == "model"}
    # the judge is asked about each label once, as it was before the label was read under two names
    assert asked[0] == [("w/o labels", ["AUROC"]), ("Kimi", ["AUROC"]), ("w/o text", ["AUROC"])]
    assert sorted(c[0] for c in asked[1]) == ["GLM", "Kimi", "Nil", "Nothing"]
    assert [r["name"] for r in out["entity_requests"]] == ["w/o text"]  # refused under both names: one request
    made = {**made, None: None}
    configs = {r["id"]: (r["name"], made[(r["links"] or [{"target_id": None}])[0]["target_id"]])
               for r in out["records"] if r["kind"] == "configuration"}
    assert sorted(configs.values(), key=str) == [
        ("Kimi", "Kimi"), ("w/o labels", "GLM"), ("w/o labels", "Kimi"), ("w/o text", None), ("w/o text", None)]
    system_of = {r["id"]: next(x["target_id"] for x in r["links"] if x["relation"] == "system")
                 for r in out["records"] if r["kind"] == "evaluation"}
    under = {r["attributes"]["extraction_id"]: configs[next(system_of[x["target_id"]] for x in r["links"] if x["target_id"] in system_of)][1]
             for r in out["records"] if r["kind"] == "result"}
    assert under == {"p1": "GLM", "p2": "Kimi", "p3": "Kimi", "p4": "Kimi", "p5": "GLM", "p6": None, "p7": None}
    assert out["counts"]["label_under_two_systems"] == 2


def test_a_metric_read_from_the_caption_is_left_to_the_metric_step_when_it_names_another():
    class Captioned(records.Vocab):
        def metric(self, pred, caption=""):
            return ("precision", "caption", "") if "identified" in pred["labels"][-1] else super().metric(pred, caption)

    rows = [pred("p1", "13", ["Arriba", "fusions identified"], address="r1c1"),
            pred("p2", "14", ["STAR", "fusions identified again"], address="r2c1"),
            pred("p3", "0.9", ["Arriba", "AUROC"], address="r1c2")]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    asked = []

    def metrics(headings):
        asked.extend(h["labels"] for h in headings)
        return {h["id"]: {"metric": "true-positive-count", "direction": "higher", "by": "model"}
                for h in headings if h["labels"][-1] == "fusions identified"}

    out = records.build(doc, "src-x", "A paper", Catalogue(), lambda q, c: {}, Captioned(), metrics=metrics)
    got = {r["attributes"]["extraction_id"]: r["attributes"]["metric"] for r in out["records"] if r["kind"] == "result"}
    # the step's answer wins; where it gives none the caption's metric stands; a heading's own metric is not asked
    assert got == {"p1": "true-positive-count", "p2": "precision", "p3": "auroc"}
    assert sorted(x[-1] for x in asked) == ["fusions identified", "fusions identified again"]
    assert records.unsettled("", None) and records.unsettled("count", "heading") and not records.unsettled("auroc", "heading")
    # a heading of one letter settles nothing: "r" is Pearson's in one paper and Spearman's in the next
    assert records.unsettled("pearson", "label", "r") and records.unsettled("pearson", "label", "(R)")
    assert not records.unsettled("pearson", "label", "Pearson r") and not records.one_letter("")


def test_the_label_that_states_the_system_the_link_stage_read_is_written_not_the_first():
    # a sheet with the data set in its first column and the method in its second
    rows = [pred("p1", "0.4", ["Set A", "kmer", "AUROC"], system=None),
            pred("p2", "0.5", ["Set A", "motif", "AUROC"], system=None, address="r2c1"),
            pred("p3", "0.6", ["Set B", "kmer", "AUROC"], system=None, address="r3c1"),
            pred("p4", "0.7", ["Set B", "AUROC"], system=None, address="r4c1")]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    read = {"p1": "kmer", "p2": "Motif", "p3": "k-mer counts", "p4": "AUROC"}
    out = records.build(doc, "src-x", "A paper", Catalogue(), lambda q, c: {"system_name": read[q["id"]]},
                        records.Vocab(), systems=lambda candidates, title: {c["name"]: "method" for c in candidates})
    names = {r["id"]: r["name"] for r in out["records"] if r["kind"] == "configuration"}
    system_of = {r["id"]: next(x["target_id"] for x in r["links"] if x["relation"] == "system")
                 for r in out["records"] if r["kind"] == "evaluation"}
    got = {r["attributes"]["extraction_id"]: names[next(system_of[x["target_id"]] for x in r["links"] if x["target_id"] in system_of)]
           for r in out["records"] if r["kind"] == "result"}
    # a name no label states, and one that is the metric heading, leave the first label
    assert got == {"p1": "kmer", "p2": "motif", "p3": "Set B", "p4": "Set B"}
    assert out["counts"]["system_label_from_reading"] == 2
    assert records.read_label({"labels": ["a  B"]}, "A b") == "a  B" and records.read_label({"labels": ["a"]}, "") == ""
    assert records.read_label({"labels": ["Glide_SP"]}, "Glide SP") == "Glide_SP"


def test_a_value_with_no_system_label_takes_the_system_the_link_stage_read():
    rows = [pred("p1", "0.4", ["AUROC"], system=None), pred("p2", "0.5", ["AUROC"], system=None, address="r2c1")]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    out = records.build(doc, "src-x", "A paper", Catalogue(), lambda q, c: {"system_name": "RhoMax"} if q["id"] == "p1" else {},
                        records.Vocab(), systems=lambda candidates, title: {c["name"]: "model" for c in candidates})
    assert out["counts"]["system_label_from_name"] == 1 and out["counts"]["no_system_label"] == 1
    assert [r["name"] for r in out["records"] if r["kind"] in ("model", "configuration")] == ["RhoMax", "RhoMax"]
    assert [r["attributes"]["extraction_id"] for r in out["records"] if r["kind"] == "result"] == ["p1"]


def test_metric_link_names_a_heading_the_rules_cannot():
    rows = [{**pred("p1", "7.5", ["Net", "EP-B"], address="r1c1"), "column_labels": ["EP-B"], "row_labels": ["Net"], "system": "Net"},
            {**pred("p2", "8.5", ["Net", "Odd"], address="r1c2"), "column_labels": ["Odd"], "row_labels": ["Net"], "system": "Net"},
            {**pred("p3", "0.9", ["Net", "AUROC"], address="r1c3"), "column_labels": ["AUROC"], "row_labels": ["Net"], "system": "Net"},
            {**pred("p4", "0.2", ["Net"], address="r1c4"), "column_labels": [], "row_labels": ["Net"], "system": "Net", "metric": "Bias"}]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    seen = []

    def metrics(headings):
        seen.extend(headings)
        by = {tuple(h["labels"]): h["id"] for h in headings}
        return {by[("EP-B",)]: {"metric": "recall", "direction": "lower", "by": "model"},
                by[("Odd",)]: {"metric": None, "direction": None, "by": None},
                by[("Bias",)]: {"metric": "not-a-concept", "direction": "higher", "by": "model"}}

    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab(), metrics=metrics)
    by = {r["attributes"]["extraction_id"]: r["attributes"] for r in out["records"] if r["kind"] == "result"}
    assert by["p1"]["metric"] == "recall" and by["p1"]["metric_direction"] == "lower" and "EP-B" in by["p1"]["metric_qualifier"]
    assert by["p2"]["metric"] == records.SOURCE_DEFINED and by["p4"]["metric"] == records.SOURCE_DEFINED
    assert by["p3"]["metric"] == "auroc" and out["counts"]["metric_from_link"] == 1
    assert sorted(tuple(h["labels"]) for h in seen) == [("Bias",), ("EP-B",), ("Odd",)] and seen[0]["paper"] == "src-x"
    assert all(h["context"] == [] for h in seen)

    plain = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    assert plain["counts"]["metric_from_link"] == 0


def test_the_metric_step_is_asked_about_a_heading_the_rules_name_only_a_share_or_a_number():
    caption = "Metrics evaluate enrichment and the fraction of hits found."
    rows = [{**pred("p1", "41.0", ["Net", "Frac. hits (%)"], address="r1c1"), "column_labels": ["Frac. hits (%)"], "row_labels": ["Net"], "system": "Net", "caption": caption},
            {**pred("p2", "12.0", ["Net", "Frac. kept (%)"], address="r1c2"), "column_labels": ["Frac. kept (%)"], "row_labels": ["Net"], "system": "Net", "caption": caption},
            {**pred("p3", "0.9", ["Net", "AUROC"], address="r1c3"), "column_labels": ["AUROC"], "row_labels": ["Net"], "system": "Net", "caption": caption}]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    assert records.Vocab().metric(rows[0], caption)[:2] == ("proportion", "caption")  # what the rules alone say
    seen = []

    def metrics(headings):
        seen.extend(tuple(h["labels"]) for h in headings)
        by = {tuple(h["labels"]): h["id"] for h in headings}
        return {by[("Frac. hits (%)",)]: {"metric": "recall", "direction": "higher", "by": "agent"},
                by[("Frac. kept (%)",)]: {"metric": "proportion", "direction": None, "by": "agent"}}

    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab(), metrics=metrics)
    by = {r["attributes"]["extraction_id"]: r["attributes"] for r in out["records"] if r["kind"] == "result"}
    assert by["p1"]["metric"] == "recall" and by["p1"]["metric_direction"] == "higher"
    assert by["p2"]["metric"] == "proportion" and by["p3"]["metric"] == "auroc"
    assert sorted(seen) == [("Frac. hits (%)",), ("Frac. kept (%)",)] and out["counts"]["metric_from_link"] == 1
    plain = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    assert sorted(r["attributes"]["metric"] for r in plain["records"] if r["kind"] == "result") == ["auroc", "proportion", "proportion"]


def test_heading_context_is_the_caption_and_sentences_holding_the_label():
    long = "We report EF, the enrichment factor, " + "x" * 400
    rows = [{**pred("p1", "7.5", ["Net", "EF"], address="r1c1"), "column_labels": ["EF"], "row_labels": ["Net"], "system": "Net",
             "caption": "Table 2: Screening"},
            {**pred("t1", "3.1", ["Net"]), "kind": "text", "context": long, "metric": "AUROC"},
            {**pred("t3", "3.3", ["Net"]), "kind": "text", "context": "The enrichment factor (EF) is 3.3.", "metric": "AUROC"},
            {**pred("t2", "3.2", ["Net"]), "kind": "text", "context": "The chef made beef.", "metric": "AUROC"}]
    seen = []
    records.build({"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}, "src-x", "", Catalogue(),
                  lambda q, c: {}, records.Vocab(), metrics=lambda headings: seen.extend(headings) or {})
    assert [h["context"] for h in seen if h["labels"] == ["EF"]] == [["The enrichment factor (EF) is 3.3.", long[:300]]]
    assert records.defining_text({"labels": [], "caption": ""}, [long]) == []


def test_a_number_or_range_is_never_the_system_and_the_metric_heading_may_hold_it():
    vocab = records.Vocab()
    cell = {"system": None, "row_labels": ["0.5–1"], "column_labels": ["CNV length", "Precision HS (%)"],
            "labels": ["0.5–1", "CNV length", "Precision HS (%)"]}
    assert records.system_label(cell, vocab) == "HS"
    assert records.system_label({**cell, "column_labels": ["CNV length", "Precision (%)"]}, vocab) == "CNV length"
    assert records.system_label({**cell, "row_labels": ["DRAGEN", ">10"]}, vocab) == "DRAGEN"
    assert records.system_label({"labels": ["2–5", "ModelA"]}, vocab) == "ModelA"
    assert records.system_label({"labels": ["100M", "AUROC"]}, vocab) == "100M"
    assert [bool(records.NOT_A_NAME.match(x)) for x in ("1", ">10", "2–5", "0.5 to 1", "95%", "100M", "v2", "3 layers", "001")] == [
        True, True, True, True, True, False, False, False, False]
    rows = [{"row_labels": ["001"], "labels": ["001"]}, {"row_labels": ["100"], "labels": ["100"]}, {"row_labels": ["7"]}]
    assert records.codes(rows) == {"001", "100"}
    assert records.system_label({"row_labels": ["100"], "column_labels": ["TP"]}, vocab, records.codes(rows)) == "100"
    assert records.mention({**cell, "pred_id": "p", "kind": "table", "file": "a.xml"}, "src", "", vocab)["labels"] == [
        "0.5–1", "CNV length", "Precision HS (%)", "HS"]
    assert all(records.NOT_A_NAME.match(x) for x in ("(0.1, 1]", "[0, 0.03]", "/scratch/run/fold_5_metrics.csv", "out/all/metrics.csv"))
    assert not any(records.NOT_A_NAME.match(x) for x in ("TF", "U-Net/ResNet", "GPT-4 (0613)", "A/B"))
    # a split of the data or a summary statistic is never the system (acs.jcim.4c00467: "split 4", "mean")
    assert all(records.NOT_A_NAME.match(x) for x in ("split 4", "Fold 2", "seed #3", "mean", "Median",
                                                     "mean and standard deviation", "mean ± SD"))
    assert not any(records.NOT_A_NAME.match(x) for x in ("SplitNet", "Mean Teacher", "RunDiffusion 2", "BLASSO"))
    assert records.system_label({"labels": ["split 4", "mean", "BLASSO"]}) == "BLASSO"
    assert all(records.NOT_A_NAME.match(x) for x in ("median (eV)", "mean and standard deviation (nm)", "all", "Overall",
                                                     "0.045 ± 0.06", "12.5% +/- 1.2%"))
    assert not any(records.NOT_A_NAME.match(x) for x in ("AllenNLP", "Total-Seg", "RhoMax (ours)"))
    assert [records.CITATION.sub("", x) for x in ("BPMF [41]", "MAML (w/ BPMF embs.) [12, 41]", "Net [3-5]", "[41]", "A[x]")] == [
        "BPMF", "MAML (w/ BPMF embs.)", "Net", "", "A[x]"]
    assert records.system_label({"row_labels": ["[0, 0.03]", "TF", "test_acc"], "column_labels": ["mean"]}, vocab) == "TF"


def test_a_link_whose_label_came_from_table_position_is_kept_under_the_written_label():
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": [
        {**pred("p1", "0.9", ["Large", "v2", "AUROC"], address="r1c1"), "column_labels": ["AUROC"], "system": "v2"}]}

    def build(by):
        return records.build(doc, "src-x", "", Catalogue(), lambda q, c: {"system": "model-x"}, records.Vocab(),
                             decide=lambda items, predictions, catalogue: {
                                 "p1": {"system": "model-x", "system_label": "Large", "by": by}})

    out = build("position")
    config = [r for r in out["records"] if r["kind"] == "configuration"]
    assert [(c["name"], [link["target_id"] for link in c["links"]]) for c in config] == [("v2", ["model-x"])]
    assert out["counts"]["link_through_other_label"] == 0
    assert build("record")["counts"]["link_through_other_label"] == 1


def test_a_citation_mark_is_not_part_of_the_system():
    rows = [{**pred("p1", "21.0", ["BPMF [41]", "AUC"], address="r1c1"), "column_labels": ["AUC"]},
            {**pred("p2", "9.0", ["[41]", "AUC"], address="r2c1", system=None), "column_labels": ["AUC"]}]
    out = records.build({"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}, "src-x", "", Catalogue(),
                        lambda q, c: {}, records.Vocab())
    assert {r["name"] for r in out["records"] if r["kind"] == "configuration"} == {"BPMF"}



def test_a_printed_arrow_gives_a_metric_without_a_direction_its_direction():
    rows = [{**pred("p1", "10.6", ["Net", "SF (%)(↓)"], address="r1c1"), "column_labels": ["SF (%)(↓)"], "row_labels": ["Net"], "system": "Net"},
            {**pred("p2", "7.3", ["Net", "Shortfall (%)"], address="r1c2"), "column_labels": ["Shortfall (%)"], "row_labels": ["Net"], "system": "Net"}]

    def metrics(headings):
        return {h["id"]: {"metric": "proportion", "direction": None, "by": "model"} for h in headings}

    out = records.build({"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}, "src-x", "", Catalogue(),
                        lambda q, c: {}, records.Vocab(), metrics=metrics)
    by = {r["attributes"]["extraction_id"]: r["attributes"] for r in out["records"] if r["kind"] == "result"}
    assert by["p1"]["metric"] == "proportion" and by["p1"]["metric_direction"] == "lower"
    assert by["p2"]["metric_direction"] not in ("higher", "lower")
    assert records.directed("higher", {"column_labels": ["x ↓"]}) == "higher"
    assert records.directed("unknown", {"column_labels": ["Shortfall (%)"], "printed_direction": "lower"}) == "lower"
    assert records.directed("unknown", {"column_labels": ["x"], "printed_direction": "odd"}) == "unknown"


def out_ids(out: dict) -> set[str]:
    return {r["id"] for r in out["records"]}


def test_a_value_from_a_table_read_as_a_whole_takes_the_reading():
    read = lambda concept, metric: {"reading": {"category": "result", "concept": concept, "conditions": []}, "metric": metric,  # noqa: E731
                                     "system": "Net"}
    rows = [{**pred("p1", "0.93", ["Net", "AUROC"]), **read("recall", "AUROC"), "address": "r1c2"},
            {**pred("p2", "0.84", ["Net", "Frobnication"]), **read(None, "Frobnication"), "address": "r1c3"},
            {**pred("p3", "0.5", ["Net", "AUROC"]), "reading": {"category": "result", "concept": None}, "address": "r1c4"},
            {**pred("p4", "12", ["Net", "Frac. hits"]), **read("proportion", "Frac. hits"), "address": "r1c5"}]
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": rows}
    asked = []
    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab(),
                        metrics=lambda headings: asked.extend(headings) or {})
    fates = {f["pred_id"]: f for f in out["fates"]}
    # the reading's concept is written, whatever the label's own rule says
    assert (fates["p1"]["metric"], fates["p1"]["metric_from"], fates["p1"]["metric_label"]) == ("recall", "reading", "AUROC")
    assert fates["p1"]["label_from"] == "reading of the table"
    # a quantity the reading gave no concept goes to the rules and the metric step under its printed name
    assert (fates["p2"]["metric"], fates["p2"]["metric_label"]) == (records.SOURCE_DEFINED, "Frobnication")
    assert [h["labels"] for h in asked] == [["Frobnication"], ["Frac. hits"]] and out["counts"]["source_defined"] == 1
    # another label that is the whole name of a record the link found outweighs the reading's subject
    named = {**pred("p5", "0.7", ["Held-out set", "CNN", "AUROC"]), **read("recall", "AUROC"), "system": "Held-out set",
             "address": "r2c2"}
    decide = lambda mentions, matches, catalogue: {"p5": {"system": "model-cnn", "system_label": "CNN", "by": "record", "whole": True}}  # noqa: E731
    over = records.build({**doc, "records": [named]}, "src-x", "", Catalogue(), lambda q, c: {"system": "model-cnn"},
                         records.Vocab(), decide=decide)
    assert over["counts"]["reading_subject_overruled"] == 1
    assert (over["fates"][0]["label"], over["fates"][0]["label_from"], over["fates"][0]["metric"]) == ("CNN", "link", "recall")
    # a generic concept is the metric step's to better; when it names nothing, the reading's stands
    assert not records.told(rows[3])
    assert (fates["p4"]["metric"], fates["p4"]["metric_from"]) == ("proportion", "reading")
    # a reading that named no quantity leaves the value to the rules
    assert fates["p3"]["metric_from"] != "reading" and not records.told(rows[2]) and not records.told(rows[1])


def test_the_metric_heading_leaves_out_the_labels_a_table_reading_did_not_use():
    pred = {"system": "HS", "row_labels": ["HS", "fold 2", "run_7.csv"], "column_labels": ["F1"],
            "reading": {"spare": ["run_7.csv"]}}
    assert records.heading_of(pred, "", "p")["labels"] == ["fold 2", "F1"]
    assert records.heading_of({**pred, "reading": {}}, "", "p")["labels"] == ["fold 2", "run_7.csv", "F1"]
    assert records.heading_of({**pred, "reading": None}, "", "p")["labels"] == ["fold 2", "run_7.csv", "F1"]
    # the reading named no quantity: an unused label is all that can name it
    unnamed = {"system": "3DCNN", "row_labels": ["3DCNN", "PSR", "mean R S"], "column_labels": [],
               "reading": {"spare": ["mean R S"]}}
    assert records.heading_of(unnamed, "", "p")["labels"] == ["PSR", "mean R S"]


def test_an_evaluation_links_to_the_data_the_papers_own_list_names():
    doc = {"work_id": "doi:10.1/x", "extractor_version": "v1", "records": [
        pred("p1", "0.9", ["Net", "AUROC"], address="r1c1"), pred("p2", "0.8", ["Net", "AUROC"], address="r2c1", context="Table 2"),
        pred("p3", "0.7", ["Net", "AUROC"], address="r3c1", context="Table 3")]}
    on = {"p1": {"data": "intake-subset-1", "benchmark": "intake-benchmark-1", "subset": "test fold", "within": ["ds-whole"]},
          "p2": {"data": None, "benchmark": "intake-benchmark-1", "subset": None}}
    plain = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab())
    out = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab(), data=lambda p: on.get(p["pred_id"]))
    evals = {r["attributes"]["source_locator"]: r for r in out["records"] if r["kind"] == "evaluation"}
    first, second, third = (evals[k] for k in sorted(evals))
    assert {"relation": "data", "target_id": "intake-subset-1"} in first["links"]
    assert first["attributes"]["comparison"]["subset"] == "test fold" and len(first["attributes"]["comparison"]) == 10
    split = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab(),
                          data=lambda p: {"data": "intake-subset-1", "split": "fold 2", "version": "v3"} if p["pred_id"] == "p1" else None)
    comparison = next(r for r in split["records"] if r["kind"] == "evaluation" and r["attributes"]["source_locator"] == first["attributes"]["source_locator"])["attributes"]["comparison"]
    assert comparison["split"] == "fold 2" and comparison["dataset_version"] == "v3" and "subset" not in comparison
    # a value the list names only a benchmark for, or nothing, keeps the subset made for its protocol
    subsets = [r for r in out["records"] if r["kind"] == "dataset_subset"]
    assert len(subsets) == 2 and "subset" not in second["attributes"]["comparison"]
    assert all(r["attributes"]["missing_metadata"]["source_dataset"] == {"reason": "unreported"} for r in subsets)
    assert third in [r for r in plain["records"] if r["kind"] == "evaluation"]
    protocols = {r["id"]: r["links"] for r in out["records"] if r["kind"] == "protocol"}
    assert sorted(len(v) for v in protocols.values()) == [0, 1, 1]
    assert out["counts"]["dataset_from_the_papers_list"] == 1 and plain["counts"]["dataset_from_the_papers_list"] == 0
    # the list outranks a dataset the link stage's free matcher found; a disagreement is counted
    found = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {"dataset": "ds-known", "benchmark": "bm-known"},
                          records.Vocab(), data=lambda p: on.get(p["pred_id"]))
    assert {x["target_id"] for r in found["records"] if r["kind"] == "evaluation" for x in r["links"] if x["relation"] == "data"} == {"intake-subset-1", "ds-known"}
    assert found["counts"]["dataset_list_disagrees"] == 1 and found["counts"]["dataset_from_the_papers_list"] == 1
    assert all(x["target_id"] == "bm-known" for r in found["records"] if r["kind"] == "protocol" for x in r["links"])
    # a part of the dataset the link stage found is no disagreement
    part = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {"dataset": "ds-whole"}, records.Vocab(),
                         data=lambda p: on.get(p["pred_id"]))
    assert part["counts"]["dataset_from_the_papers_list"] == 1 and part["counts"]["dataset_list_disagrees"] == 0
    before = next(r["id"] for r in plain["records"] if r["kind"] == "evaluation" and r["attributes"]["source_locator"] == first["attributes"]["source_locator"])
    kept = records.build(doc, "src-x", "", Catalogue(), lambda q, c: {}, records.Vocab(), reuse={before: "old-eval"},
                         data=lambda p: on.get(p["pred_id"]))
    assert kept["counts"]["evaluation_reused"] == 1 and kept["counts"]["dataset_from_the_papers_list"] == 0
    assert "source_dataset" not in next(r for r in plain["records"] if r["kind"] == "dataset_subset")["attributes"]["missing_metadata"]

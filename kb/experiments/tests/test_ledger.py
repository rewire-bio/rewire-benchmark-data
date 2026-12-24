import json
import sys
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import ledger  # noqa: E402
from arms import grid_cells, pdf_rules  # noqa: E402


def gold_cell(cid, value, row, col, category="result", kind="markup_table"):
    return {"cell_id": cid, "item": "a.xml#t1", "kind": kind, "address": f"r{cid}c1",
            "locator": {"kind": kind, "file": "a.xml", "table_id": "t1", "row": int(cid), "col": 1},
            "printed_value": value, "marker": None, "category": category,
            "semantic": {"metric_printed": col, "system_printed": row, "unit": "unreported", "metric_concept": None},
            "group_id": None, "unresolved": False, "status": "majority", "row_labels": [row],
            "column_headers": [col], "stored": None, "caption": "Table 1"}


def pred(pid, value, row, col):
    return {"pred_id": pid, "kind": "table", "file": "a.xml", "table_ref": "a.xml#t1", "address": None,
            "value": value, "labels": [row, col], "context": None, "figure_id": None, "panel": None,
            "metric": None, "system": None, "unit": None, "metric_concept": None}


def make_paper(root: Path, name: str, cells: list[dict]):
    d = root / name
    d.mkdir(parents=True)
    (d / "gold.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cells))
    (d / "items.json").write_text(json.dumps({"a.xml#t1": {"kind": "markup_table", "status": "transcribed"}}))


GOLD = [gold_cell("1", "0.91", "DNABERT", "AUROC"), gold_cell("2", "0.80", "HyenaDNA", "AUROC"),
        gold_cell("3", "512", "DNABERT", "Hidden size", category="parameter-or-setting")]


def test_paper_scores_counts_primary_only():
    items = ledger.gold_score.load_items(Path("/nonexistent/items.json")) if False else {
        "a.xml#t1": ledger.gold_score.Item("a.xml#t1", "markup_table", "transcribed", None, 1.0, [])}
    s = ledger.paper_scores(GOLD, items, [pred("a", "0.91", "DNABERT", "AUROC"), pred("b", "0.5", "x", "y")], 0.8)
    assert s["recall_primary"] == 0.5
    assert s["precision_primary"] == 0.5
    assert s["f1_primary"] == 0.5
    assert s["recall_by_kind"] == {"markup_table": {"hit": 1, "units": 2}}


def test_fingerprint_changes_with_code_config_and_prompt(tmp_path):
    arm, prompt = tmp_path / "arm.py", tmp_path / "p.md"
    arm.write_text("x = 1\n")
    prompt.write_text("read the table\n")
    base = ledger.fingerprint(arm, {"a": 1}, [prompt])
    assert ledger.fingerprint(arm, {"a": 1}, [prompt]) == base
    assert ledger.fingerprint(arm, {"a": 2}, [prompt])["arm_sha256"] != base["arm_sha256"]
    prompt.write_text("read the table carefully\n")
    assert ledger.fingerprint(arm, {"a": 1}, [prompt])["arm_sha256"] != base["arm_sha256"]
    part = tmp_path / "part.py"
    part.write_text("y = 1\n")
    with_part = ledger.fingerprint(arm, {"a": 1}, [prompt], (part,))
    part.write_text("y = 2\n")
    assert ledger.fingerprint(arm, {"a": 1}, [prompt], (part,))["code_sha256"] != with_part["code_sha256"]
    arm.write_text("x = 2\n")
    assert ledger.fingerprint(arm, {"a": 1}, [])["code_sha256"] != base["code_sha256"]


def test_folder_hash_ignores_manifest_and_sees_content(tmp_path):
    (tmp_path / "a.txt").write_text("one")
    h = ledger.folder_hash(tmp_path)
    (tmp_path / "manifest.json").write_text("{}")
    assert ledger.folder_hash(tmp_path) == h
    (tmp_path / "a.txt").write_text("two")
    assert ledger.folder_hash(tmp_path) != h


def entry(eid, scores):
    return {"id": eid, "repeats": [{p: {"f1_primary": v} for p, v in rep.items()} for rep in scores]}


def test_compare_is_paired_over_repeat_means():
    papers = [f"p{i}" for i in range(8)]
    a = entry("a", [{p: 0.8 for p in papers}, {p: 0.9 for p in papers}])
    b = entry("b", [{p: 0.5 for p in papers}])
    c = ledger.compare(a, b)
    assert c["diff"] == pytest.approx(0.35) and c["separated"] and c["papers"] == 8
    assert not ledger.compare(b, b)["separated"]


def test_append_refuses_to_rewrite(tmp_path):
    path = tmp_path / "ledger.jsonl"
    ledger.append_entry({"id": "x-1", "v": 1}, path)
    with pytest.raises(SystemExit):
        ledger.append_entry({"id": "x-1", "v": 2}, path)
    assert ledger.read_ledger(path) == [{"id": "x-1", "v": 1}]


def test_run_scores_caches_and_summarises(tmp_path, monkeypatch):
    gold = tmp_path / "gold"
    make_paper(gold, "p1", GOLD)
    make_paper(gold, "p0", [])
    (gold / "manifest.json").write_text("{}")
    folders, prepass = tmp_path / "folders", tmp_path / "prepass"
    for d in (folders / "p1", prepass / "p1"):
        d.mkdir(parents=True)
    (folders / "p1" / "a.xml").write_text("<x/>")
    grid = [{"role": "data", "value": "0.91", "marker": None, "row_labels": ["DNABERT"], "column_headers": ["AUROC"],
             "locator": {"kind": "markup_table", "file": "a.xml", "table_id": "t1", "row": 1, "col": 1}},
            {"role": "header", "value": "AUROC", "marker": None, "row_labels": [], "column_headers": [],
             "locator": {"kind": "markup_table", "file": "a.xml", "table_id": "t1", "row": 0, "col": 1}}]
    (prepass / "p1" / "grid.jsonl").write_text("".join(json.dumps(c) + "\n" for c in grid))
    (prepass / "p1" / "prepass.json").write_text(json.dumps({"floor": []}))
    cache = tmp_path / "cache"
    e = ledger.run("grid_cells", {}, folders, prepass, gold, cache, 2, "test", today="2026-12-16")
    assert e["papers"] == 1 and e["cache_hits"] == 0 and len(e["repeats"]) == 2
    assert e["summary"]["recall_primary_macro"] == 0.5 and e["summary"]["precision_primary_macro"] == 1.0
    assert e["id"].startswith("grid-cells-") and e["models"] == []
    again = ledger.run("grid_cells", {}, folders, prepass, gold, cache, 2, "test", today="2026-12-16")
    assert again["cache_hits"] == 2 and again["repeats"] == e["repeats"] and again["id"] == e["id"]
    assert "grid-cells-" in ledger.show([e])


def test_grid_cells_emits_only_the_prepass_sample(tmp_path):
    cells = [{"role": "data", "value": str(i), "marker": None, "row_labels": [], "column_headers": [],
              "locator": {"kind": "spreadsheet", "file": "s.xlsx", "sheet": "S", "cell": f"B{i}"}} for i in (2, 3, 4)]
    (tmp_path / "grid.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cells))
    (tmp_path / "prepass.json").write_text(json.dumps({"floor": [
        {"table_locator": "s.xlsx!S", "sampled_addresses": ["S!B3"]}]}))
    out = grid_cells.extract(tmp_path, tmp_path, {})
    assert [(p["table_ref"], p["address"], p["value"]) for p in out] == [("s.xlsx!S", "B3", "3")]


def test_grid_cells_reads_a_sheet_title_as_caption_and_a_later_name_column_as_labels(tmp_path):
    title = "Table S1. Performance of the callers."

    def at(cell, value, header, rows=("Set1",)):
        return {"role": "data", "value": value, "marker": None, "row_labels": list(rows), "column_headers": [title, header],
                "locator": {"kind": "spreadsheet", "file": "s.xlsx", "sheet": "S", "cell": cell}}
    cells = [at("B4", "3537", "True Count"), at("C4", "MuSE", "Caller"), at("D4", "0.97", "Recall"),
             at("C5", "VarDict", "Caller"), at("D5", "0.95", "Recall"), at("AA5", "0.5", "F1"), at("D6", "0.90", "Recall")]
    plain = {"role": "data", "value": "1", "marker": None, "row_labels": ["a"], "column_headers": ["Only"],
             "locator": {"kind": "markup_table", "file": "a.xml", "table_id": "t1", "row": 2, "col": 1}}
    odd = {**plain, "locator": {"kind": "spreadsheet", "file": "o.xlsx", "sheet": "S", "cell": "?"}}
    (tmp_path / "grid.jsonl").write_text("".join(json.dumps(c) + "\n" for c in [*cells, plain, {**plain, "value": "2"}, odd]))
    (tmp_path / "prepass.json").write_text(json.dumps({"floor": []}))
    out = {p["address"]: p for p in grid_cells.extract(tmp_path, tmp_path, {})}
    assert out["D4"]["row_labels"] == ["Set1", "MuSE"] and out["D4"]["system"] == "MuSE"
    assert out["D4"]["column_labels"] == ["Recall"] and out["D4"]["caption"] == title and out["D4"]["context"] == title
    assert out["D4"]["labels"] == ["Set1", "MuSE", "Recall"]
    assert out["AA5"]["system"] == "VarDict" and out["B4"]["system"] is None and out["C4"]["system"] is None
    assert out["D6"]["row_labels"] == ["Set1"] and out["D6"]["system"] is None
    assert out["r2c1"]["column_labels"] == ["Only"] and "caption" not in out["r2c1"] and out["?"]["row_labels"] == ["a"]


def test_grid_cells_labels_a_value_column_from_the_name_columns_after_it(tmp_path):
    def at(cell, value, header):
        return {"role": "data", "value": value, "marker": None, "row_labels": [], "column_headers": [header],
                "locator": {"kind": "spreadsheet", "file": "f.csv", "sheet": "S", "cell": cell}}
    cells = [at("A2", "0", ""), at("B2", "0.81", "f1-score"), at("C2", "xgboost", "model"), at("D2", "run0", "run"),
             at("A3", "1", ""), at("B3", "0.79", "f1-score"), at("C3", "scTab", "model"), at("D3", "run1", "run")]
    (tmp_path / "grid.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cells))
    (tmp_path / "prepass.json").write_text(json.dumps({"floor": []}))
    out = {p["address"]: p for p in grid_cells.extract(tmp_path, tmp_path, {})}
    assert out["B2"]["row_labels"] == ["xgboost", "run0"] and out["B2"]["system"] == "xgboost"
    assert out["B3"]["labels"] == ["scTab", "run1", "f1-score"] and out["A3"]["system"] == "scTab"
    # a flag column is not a name, and with no column headed as the system nothing is taken
    flagged = [*cells, at("E2", "True", "kept"), at("E3", "False", "kept")]
    (tmp_path / "grid.jsonl").write_text("".join(json.dumps(c) + "\n" for c in flagged))
    assert {p["address"]: p for p in grid_cells.extract(tmp_path, tmp_path, {})}["B2"]["row_labels"] == ["xgboost", "run0"]
    plain = [at("A2", "57.9", "Neutral mass"), at("B2", "M+H", "adduct"), at("A3", "58.1", "Neutral mass"), at("B3", "M+Na", "adduct")]
    (tmp_path / "grid.jsonl").write_text("".join(json.dumps(c) + "\n" for c in plain))
    assert {p["address"]: p for p in grid_cells.extract(tmp_path, tmp_path, {})}["A2"]["row_labels"] == []


def w(text, x0, top):
    return {"text": text, "x0": x0, "x1": x0 + 6 * len(text), "top": top, "bottom": top + 8}


def test_pdf_rules_reads_rows_and_headers():
    words = [w("Table", 10, 50), w("1:", 45, 50), w("Results", 60, 50),
             w("Model", 10, 80), w("AUROC", 100, 80), w("F1", 160, 80),
             w("DNABERT-2", 10, 100), w("0.91", 100, 100), w("0.85", 160, 100),
             w("HyenaDNA", 10, 120), w("0.80(0.02)", 100, 120), w("71.5%", 160, 120)]
    cells = pdf_rules.page_cells(words, pdf_rules.DEFAULTS)
    got = {(c["row"], c["value"]): c["columns"] for c in cells}
    assert set(got) == {("DNABERT-2", "0.91"), ("DNABERT-2", "0.85"), ("HyenaDNA", "0.80(0.02)"), ("HyenaDNA", "71.5%")}
    assert "AUROC" in got[("DNABERT-2", "0.91")] and "F1" not in got[("DNABERT-2", "0.91")].split()
    assert "F1" in got[("HyenaDNA", "71.5%")]


def test_pdf_rules_captioned_pages_only():
    words = [w("Model", 10, 80), w("0.91", 100, 80)]
    assert pdf_rules.page_cells(words, {**pdf_rules.DEFAULTS, "pages": "captioned"}) == []
    assert len(pdf_rules.page_cells(words, pdf_rules.DEFAULTS)) == 1


def test_parse_config():
    assert ledger.parse_config(["x_tolerance=0.7", "pages=all", "n=3"]) == {"x_tolerance": 0.7, "pages": "all", "n": 3}


def test_stored_arm_skips_papers_without_predictions(tmp_path):
    gold = tmp_path / "gold"
    make_paper(gold, "p1", GOLD)
    make_paper(gold, "p2", GOLD)
    (gold / "manifest.json").write_text("{}")
    for d in ("folders/p1", "folders/p2", "preds"):
        (tmp_path / d).mkdir(parents=True)
    (tmp_path / "preds" / "p2.jsonl").write_text(json.dumps(pred("a", "0.80", "HyenaDNA", "AUROC")) + "\n")
    cfg = {"dir": str(tmp_path / "preds"), "label": "old-run", "models": ["model-x-1"]}
    e = ledger.run("stored", cfg, tmp_path / "folders", tmp_path / "prepass", gold, tmp_path / "cache", 1, "")
    assert list(e["repeats"][0]) == ["p2"] and e["papers"] == 1 and list(e["sources_sha256"]) == ["p2"]
    assert e["id"].startswith("old-run-") and e["models"] == ["model-x-1"]


def test_sources_builds_folder_and_unpacks_zip(tmp_path):
    import io
    import zipfile

    import sources
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("data/s1.csv", "a,b\n1,2\n")
        zf.writestr("../escape.txt", "no")
    objects = {"aa": b"<article/>", "bb": buf.getvalue()}
    paper = {"doi": "10.1/x", "files": [{"sha256": "aa", "path": "a.xml", "role": "main article"},
                                         {"sha256": "bb", "path": "supp/", "unpacked_from_zip": True}]}
    sources.build_folder(tmp_path / "p1", paper, objects.get)
    assert (tmp_path / "p1" / "a.xml").read_bytes() == b"<article/>"
    assert (tmp_path / "p1" / "supp" / "data" / "s1.csv").exists()
    assert not (tmp_path / "escape.txt").exists() and not (tmp_path / "p1" / "escape.txt").exists()
    manifest = json.loads((tmp_path / "p1" / "manifest.json").read_text())
    assert manifest["doi"] == "10.1/x" and manifest["files"][1]["members"] == ["supp/data/s1.csv"]
    with pytest.raises(SystemExit):
        sources.build_folder(tmp_path / "p2", {"doi": "d", "files": [{"sha256": "zz", "path": "z"}]}, objects.get)


def test_pdf_article_text_is_read_with_a_tight_word_tolerance(tmp_path, monkeypatch):
    import sys
    import types

    from arms import text_results
    asked = []

    class Page:
        def extract_text(self, x_tolerance=3):
            asked.append(x_tolerance)
            return "A lightweight baseline" if x_tolerance < 3 else "Alightweightbaseline"

    class Pdf:
        pages = [Page(), Page()]

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setitem(sys.modules, "pdfplumber", types.SimpleNamespace(open=lambda path: Pdf()))
    assert text_results.article_text(tmp_path / "a.pdf") == "A lightweight baseline\n\nA lightweight baseline"
    assert asked == [text_results.X_TOLERANCE] * 2


def ledger_entry(entry_id, score):
    paper = {"f1_primary": score, "recall_primary": score, "precision_primary": score}
    return {"id": entry_id, "date": "2026-12-01", "models": [], "repeats": [{"p1": paper, "p2": paper}], "cost_usd": 0.5,
            "summary": {"f1_primary_macro": score, "recall_primary_macro": score, "precision_primary_macro": None,
                        "recall_by_kind": {"text": {"micro": score}}}}


def test_main_runs_an_arm_and_appends_unless_it_is_a_dry_run(tmp_path, monkeypatch, capsys):
    calls, appended = [], []
    made = {"id": "arm-abc", "summary": {"f1_primary_macro": 0.5}}
    monkeypatch.setattr(ledger, "run", lambda *a, **kw: calls.append((a, kw)) or made)
    monkeypatch.setattr(ledger, "append_entry", appended.append)
    argv = ["run", "--arm", "grid_cells", "--folders", str(tmp_path / "f"), "--prepass", str(tmp_path / "p"),
            "--config", "n=3", "label=x", "--repeats", "2", "--note", "why", "--cap-usd", "1.5"]
    assert ledger.main(argv) == 0
    args, kwargs = calls[0]
    assert args[0] == "grid_cells" and args[1] == {"n": 3, "label": "x"}
    assert args[2:4] == (tmp_path / "f", tmp_path / "p") and args[6:] == (2, "why")
    assert kwargs == {"cap_usd": 1.5}
    assert appended == [made]
    assert json.loads(capsys.readouterr().out) == {"id": "arm-abc", "f1_primary_macro": 0.5}
    assert ledger.main([*argv, "--dry-run"]) == 0
    assert appended == [made]


def test_main_compares_two_entries_and_shows_the_ledger(monkeypatch, capsys):
    monkeypatch.setattr(ledger, "read_ledger", lambda: [ledger_entry("a", 0.8), ledger_entry("b", 0.6)])
    assert ledger.main(["compare", "a", "b"]) == 0
    compared = json.loads(capsys.readouterr().out)
    assert compared["papers"] == 2 and abs(compared["diff"] - 0.2) < 1e-9
    assert ledger.main(["show"]) == 0
    table = capsys.readouterr().out.splitlines()
    assert table[0].startswith("| Entry | Date | Models | Runs | F1 |")
    assert table[2] == "| `a` | 2026-12-01 | none | 1 | 0.800 | 0.800 |  |  |  |  | 0.800 |  | $0.50 |"


def test_compare_needs_a_shared_paper():
    other = ledger_entry("b", 0.6)
    other["repeats"] = [{"p9": other["repeats"][0]["p1"]}]
    with pytest.raises(SystemExit, match="no shared papers"):
        ledger.compare(ledger_entry("a", 0.8), other)


def test_pdf_rules_joins_a_block_label_and_a_header_spanning_several_columns():
    words = [w("Table", 10, 50), w("2:", 45, 50), w("Results", 60, 50),
             w("Zero-shot", 130, 70), w("Fine-tuned", 330, 70),
             w("Model", 10, 85), w("AUROC", 100, 85), w("F1", 200, 85), w("AUROC", 300, 85), w("F1", 400, 85),
             w("Human", 10, 100), w("genome", 46, 100),
             w("DNABERT-2", 10, 115), w("0.91", 100, 115), w("0.85", 200, 115), w("0.95", 300, 115), w("0.90", 400, 115)]
    cfg = {**pdf_rules.DEFAULTS, "table_headers": True, "spanning_headers": True, "header_lines": 3}
    got = {c["value"]: c["columns"].split() for c in pdf_rules.page_cells(words, cfg)}
    assert got["0.91"][:2] == ["Human", "genome"] and "AUROC" in got["0.91"]
    assert "Zero-shot" in got["0.91"] and "Fine-tuned" not in got["0.91"]
    assert "Fine-tuned" in got["0.90"] and "F1" in got["0.90"]
    line = pdf_rules.lines_of([w("Only", 10, 10)], cfg["line_slack"])[0]
    assert pdf_rules.spanning_header(line, w("0.5", 300, 20), cfg) == []


def test_pdf_rules_without_table_headers_takes_the_nearest_lines_above():
    words = [w("Table", 10, 50), w("1:", 45, 50), w("Results", 60, 50),
             w("Model", 10, 80), w("AUROC", 100, 80),
             w("DNABERT-2", 10, 100), w("0.91", 100, 100),
             w("HyenaDNA", 10, 120), w("0.80", 100, 120)]
    cfg = {**pdf_rules.DEFAULTS, "table_headers": False, "header_lines": 1}
    got = {c["row"]: c["columns"] for c in pdf_rules.page_cells(words, cfg)}
    assert got == {"DNABERT-2": "AUROC", "HyenaDNA": "AUROC"}


def test_pdf_rules_extract_reads_every_pdf_under_the_folder(tmp_path, monkeypatch):
    import pdfplumber

    class Page:
        def extract_words(self, x_tolerance):
            return [w("DNABERT-2", 10, 100), w("0.91", 100, 100)]

    class Pdf:
        pages = [Page(), Page()]

        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    (tmp_path / "supp").mkdir()
    (tmp_path / "supp" / "s1.pdf").write_bytes(b"%PDF")
    (tmp_path / "notes.txt").write_text("not a pdf")
    monkeypatch.setattr(pdfplumber, "open", lambda path: Pdf())
    preds = pdf_rules.extract(tmp_path, tmp_path, {})
    assert [p["pred_id"] for p in preds] == ["p0000000", "p0000001"]
    assert preds[0]["file"] == "supp/s1.pdf" and preds[0]["value"] == "0.91"
    assert preds[0]["row_labels"] == ["DNABERT-2"] and preds[0]["system"] == "DNABERT-2" and preds[0]["column_labels"] == []


def test_grid_cells_leaves_other_locators_and_a_table_with_one_heading_alone():
    assert grid_cells.address_of({"kind": "pdf_table"}) is None and grid_cells.table_key({"kind": "pdf_table"}) is None
    same = [{"row_labels": ["a"], "column_labels": ["Title", "AUROC"]}, {"row_labels": ["b"], "column_labels": ["Title", "AUROC"]}]
    grid_cells.title_apart(same)
    assert all(c["column_labels"] == ["Title", "AUROC"] and "caption" not in c for c in same)


def test_pdf_rules_joins_words_into_phrases_and_reads_a_running_header_over_every_column():
    words = [w("Top", 10, 10), w("1", 30, 10), w("accuracy", 200, 10)]
    line = pdf_rules.lines_of(words, pdf_rules.DEFAULTS["line_slack"])[0]
    got = pdf_rules.phrases(line, {**pdf_rules.DEFAULTS, "block_gap": 12})
    assert [p["words"] for p in got] == [["Top", "1"], ["accuracy"]] and got[0]["cx"] == (10 + 36) / 2
    table = [w("Held", 10, 60), w("out", 36, 60), w("set", 56, 60),
             w("Model", 10, 80), w("AUROC", 200, 80),
             w("DNABERT-2", 10, 100), w("0.91", 200, 100)]
    cfg = {**pdf_rules.DEFAULTS, "table_headers": False, "header_lines": 2}
    assert [c["columns"] for c in pdf_rules.page_cells(table, cfg)] == ["AUROC Held out set"]

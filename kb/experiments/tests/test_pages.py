import base64
import json
import io
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "gold")]
import llm  # noqa: E402
from arms import figure_values, pages, pdf_rules, pdf_table_pages  # noqa: E402


def w(text, x0, top):
    return {"text": text, "x0": x0, "x1": x0 + 6 * len(text), "top": top, "bottom": top + 8}


def lines(*rows):
    words = [w(t, 50 + 80 * i, 100 + 12 * r) for r, row in enumerate(rows) for i, t in enumerate(row)]
    return words, pdf_rules.lines_of(words, 3)


class FakeSession:
    def __init__(self, data):
        self.data, self.asked = data, []

    def ask(self, model, system, content, schema, repeat, effort="high", max_tokens=64000):
        self.asked.append(content)
        return {"data": self.data}


def make_pdf(folder: Path, name: str, rows: list[str]) -> None:
    from PIL import Image, ImageDraw
    img = Image.new("RGB", (600, 400), "white")
    draw = ImageDraw.Draw(img)
    for i, row in enumerate(rows):
        draw.text((20, 20 + 20 * i), row, fill="black")
    folder.mkdir(parents=True, exist_ok=True)
    img.save(folder / name, "PDF")


def test_has_table_by_caption_or_numeric_rows():
    _, captioned = lines(["Table", "1", "Scores"], ["text", "only"])
    _, numeric = lines(["A", "0.1", "0.2"], ["B", "0.3", "0.4"], ["C", "0.5", "0.6"])
    _, prose = lines(["In", "2020", "we", "found"], ["more", "words", "here"])
    assert pages.has_table(captioned, 3) and pages.has_table(numeric, 3) and not pages.has_table(prose, 3)


def test_has_figure_by_caption_or_figure_file():
    _, captioned = lines(["Figure", "2", "Results"])
    _, bare = lines(["0.5", "0.7"])
    assert pages.has_figure(captioned, Path("paper.pdf"), 12)
    assert pages.has_figure(bare, Path("Figure3.pdf"), 1)
    assert not pages.has_figure(bare, Path("Figure3.pdf"), 2) and not pages.has_figure(bare, Path("paper.pdf"), 1)


def test_table_cells_pairs_columns_and_keeps_numbers():
    tables = [{"caption": "Table 1", "columns": [{"group": "Test", "header": "AUROC"}, {"group": "", "header": "Notes"}],
               "rows": [{"group": "Zero-shot", "label": "ModelA", "cells": ["0.91", "best"]},
                        {"group": "", "label": "ModelB", "cells": ["", "x"]}]}]
    cfg = {**pdf_table_pages.DEFAULTS}
    assert pdf_table_pages.table_cells(tables, cfg) == [
        {"value": "0.91", "row": ["Zero-shot", "ModelA"], "system": "ModelA", "columns": ["Test", "AUROC"], "caption": "Table 1"}]
    assert len(pdf_table_pages.table_cells(tables, {**cfg, "numeric_only": False})) == 3


def test_table_grounding_drops_values_the_page_does_not_hold():
    words = [w(t, 10 * i, 10) for i, t in enumerate(["0.91", "−0.20"] + ["pad"] * 30)]
    cells = [{"value": "0.91"}, {"value": "-0.20"}, {"value": "0.77"}]
    cfg = {**pdf_table_pages.DEFAULTS}
    assert [c["value"] for c in pdf_table_pages.grounded(cells, words, cfg)] == ["0.91", "-0.20"]
    assert len(pdf_table_pages.grounded(cells, words[:5], cfg)) == 3  # no text layer to check against
    assert len(pdf_table_pages.grounded(cells, words, {**cfg, "ground": False})) == 3
    # a value and its interval printed on separate lines, other columns' words between them
    apart = [w(t, 10 * i, 10) for i, t in enumerate(["0.9487", "0.9904", "(0.8887\u20131.0000)"] + ["pad"] * 30)]
    two = [{"value": "0.9487 (0.8887\u20131.0000)"}, {"value": "0.9487 (0.7000\u20131.0000)"}]
    assert pdf_table_pages.grounded(two, apart, cfg) == two[:1]


def test_figure_grounding_applies_only_to_panels_drawn_as_text():
    values = [{"panel": "a", "value": v} for v in ("0.1", "0.2", "0.3", "0.4", "0.9")]
    vector = [w(t, 20 * i, 0) for i, t in enumerate(("0.1", "0.2", "0.3", "0.4"))]
    cfg = figure_values.DEFAULTS
    assert [v["value"] for v in figure_values.grounded(values, vector, cfg)] == ["0.1", "0.2", "0.3", "0.4"]
    assert len(figure_values.grounded(values, [], cfg)) == 5
    assert figure_values.grounded([], vector, cfg) == []
    # a second panel that is an image keeps every value, though some of its numbers are in the text too
    image = [{"panel": "b", "value": v} for v in ("0.1", "0.2", "0.71", "0.72", "0.73")]
    kept = figure_values.grounded([*values, *image], vector, cfg)
    assert [v["value"] for v in kept if v["panel"] == "b"] == ["0.1", "0.2", "0.71", "0.72", "0.73"]
    assert [v["value"] for v in kept if v["panel"] == "a"] == ["0.1", "0.2", "0.3", "0.4"]


def test_image_tokens_read_the_png_size(tmp_path):
    from PIL import Image
    buf = io.BytesIO()
    Image.new("RGB", (1700, 2200), "white").save(buf, format="PNG")
    block = pages.image_block(buf.getvalue())
    assert base64.b64decode(block["source"]["data"]) == buf.getvalue()
    assert llm.image_tokens(block) == 1700 * 2200 // 750
    assert llm.rough_tokens([block, {"type": "text", "text": "x" * 250}], "") == 1700 * 2200 // 750 + 100


def test_figure_arm_sends_figure_files_and_emits_values(tmp_path):
    make_pdf(tmp_path, "Figure2.pdf", ["heatmap"])
    make_pdf(tmp_path, "notes.pdf", ["nothing"])
    session = FakeSession({"figures": [{"figure": "Figure 2", "values": [
        {"panel": "a", "value": "0.83", "row": "ModelA", "column": "Task1", "metric": "AUROC"},
        {"panel": "", "value": " ", "row": "", "column": "", "metric": ""}]}]})
    preds = figure_values.extract(tmp_path, tmp_path, {}, session, 0)
    assert len(session.asked) == 1 and session.asked[0][0]["type"] == "image"
    assert [(p["kind"], p["figure_id"], p["panel"], p["value"], p["labels"], p["metric"]) for p in preds] == [
        ("figure", "Figure 2", "a", "0.83", ["ModelA", "Task1"], "AUROC")]


def test_figure_page_cut_off_at_the_length_limit_is_asked_again_as_grids(tmp_path):
    make_pdf(tmp_path, "Figure6.pdf", ["heatmap"])
    grids = {"grids": [
        {"figure": "Figure 6", "panel": "a", "metric": "F1 gap", "columns": ["M1", "M2"],
         "rows": [{"label": "DNA", "cells": ["-15", ""]}, {"label": "RNA", "cells": ["3", "24", "9"]}]},
        {"figure": "Figure 6", "panel": "b", "metric": "", "columns": [], "rows": [{"label": "All", "cells": ["7"]}]}]}

    class CutOff:
        asked = []

        def ask(self, model, system, content, schema, repeat, effort="high", max_tokens=64000):
            self.asked.append((schema, max_tokens))
            if schema is figure_values.SCHEMA:
                return {"data": None, "stop_reason": "max_tokens"}
            return {"data": grids, "stop_reason": "end_turn"}

    session = CutOff()
    preds = figure_values.extract(tmp_path, tmp_path, {}, session, 0)
    assert [a[0] is figure_values.GRIDS for a in session.asked] == [False, True]
    assert session.asked[1][1] == figure_values.GRID_TOKENS
    assert [(p["figure_id"], p["panel"], p["value"], p["labels"], p["metric"]) for p in preds] == [
        ("Figure 6", "a", "-15", ["DNA", "M1"], "F1 gap"), ("Figure 6", "a", "3", ["RNA", "M1"], "F1 gap"),
        ("Figure 6", "a", "24", ["RNA", "M2"], "F1 gap"), ("Figure 6", "a", "9", ["RNA"], "F1 gap"),
        ("Figure 6", "b", "7", ["All"], None)]
    assert (figure_values.HERE / figure_values.PROMPTS[0]).is_file()


def test_table_arm_falls_back_to_rules_when_the_call_fails(tmp_path, monkeypatch):
    make_pdf(tmp_path, "paper.pdf", ["blank"])
    words, page_lines = lines(["Model", "AUROC", "AUPRC"], ["A", "0.1", "0.2"], ["B", "0.3", "0.4"], ["C", "0.5", "0.6"])
    monkeypatch.setattr(pages, "walk", lambda folder, xt, ls, skip=(): [(folder / "paper.pdf", "paper.pdf", 1, 1, None, words, page_lines)])
    monkeypatch.setattr(pages, "png", lambda page, dpi: b"png")
    answered = FakeSession({"tables": [{"caption": "Table 1", "columns": [{"group": "", "header": "AUROC"}],
                                        "rows": [{"group": "Base", "label": "A", "cells": ["0.1"]}]}]})
    preds = pdf_table_pages.extract(tmp_path, tmp_path, {"min_text_words": 5}, answered, 0)
    assert [(p["value"], p["labels"], p["context"]) for p in preds] == [("0.1", ["Base", "A", "AUROC"], "Table 1")]
    assert preds[0]["row_labels"] == ["Base", "A"] and preds[0]["column_labels"] == ["AUROC"] and preds[0]["system"] == "A"
    assert "Text layer" in answered.asked[0][1]["text"]
    failed = FakeSession(None)
    assert len(pdf_table_pages.extract(tmp_path, tmp_path, {}, failed, 0)) == 6
    assert pdf_table_pages.extract(tmp_path, tmp_path, {"other_pages": "none", "text_layer": False}, failed, 0) == []
    assert len(failed.asked[-1]) == 1


def test_store_results_turns_records_into_predictions(tmp_path):
    from arms import store_results
    (tmp_path / "gold/p1").mkdir(parents=True)
    (tmp_path / "gold/p1/metadata.json").write_text('{"source_id": "s1"}')
    (tmp_path / "results").mkdir()
    rec = lambda rid, sids, locator: {"id": rid, "name": f"name {rid}", "source_ids": sids,
                                      "attributes": {"printed_value": "0.91", "metric": "auroc", "source_locator": locator}}
    rows = [rec("b", ["s1", "s2"], "Table 2, row 'A', column 'AUROC'"), rec("a", ["s1"], "Figure 3b, bar label"), rec("c", ["s9"], "x")]
    (tmp_path / "results/0.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    cfg = {"gold": str(tmp_path / "gold"), "results": str(tmp_path / "results")}
    preds = store_results.extract(tmp_path / "folders/p1", tmp_path, cfg)
    assert [(p["pred_id"], p["kind"], p["figure_id"], p["panel"], p["value"]) for p in preds] == [
        ("a", "figure", "Figure 3", "b", "0.91"), ("b", "table", None, None, "0.91")]
    assert preds[1]["labels"] == ["Table 2, row 'A', column 'AUROC'", "name b"] and preds[1]["metric"] == "auroc"
    assert store_results.extract(tmp_path / "folders/p2", tmp_path, cfg) is None
    (tmp_path / "gold/p3").mkdir()
    (tmp_path / "gold/p3/metadata.json").write_text('{"source_id": "none"}')
    assert store_results.extract(tmp_path / "folders/p3", tmp_path, cfg) is None


def test_pipeline_runs_every_step_and_names_its_predictions(tmp_path, monkeypatch):
    from arms import pipeline
    for step in pipeline.STEPS:
        monkeypatch.setattr(step, "extract", lambda folder, prepass, config, session, repeat, name=step.NAME: [
            {"pred_id": "p1", "value": name, **({"caption": "Sheet title"} if name == "column-roles" else {})}])
    preds = pipeline.extract(tmp_path, tmp_path, {}, None, 0)
    assert [p["caption"] for p in preds] == ["Sheet title", None, None, None]
    assert [p["pred_id"] for p in preds] == ["column-roles:p1", "pdf-table-pages:p1", "figure-values:p1", "text-results:p1"]
    assert len(pipeline.PROMPTS) == 5 and all((pipeline.HERE / p).is_file() for p in pipeline.PROMPTS)


def test_table_cells_keeps_a_value_printed_with_spaces_around_its_spread():
    tables = [{"caption": "Table 2", "columns": [{"group": "", "header": "Throughput"}, {"group": "", "header": "Note"}],
               "rows": [{"group": "", "label": "100M", "cells": ["613,371 ± 22,439", "see text"]}]}]
    cells = pdf_table_pages.table_cells(tables, {**pdf_table_pages.DEFAULTS})
    assert [c["value"] for c in cells] == ["613,371 ± 22,439"]


def test_a_pdf_kept_for_figures_is_not_walked_for_tables(tmp_path):
    import json
    (tmp_path / "manifest.json").write_text(json.dumps({"files": [
        {"path": "a.pdf", "role": pages.FIGURES_ONLY}, {"path": "b.pdf", "role": "main article"}]}))
    assert pages.figures_only(tmp_path) == {"a.pdf"}
    assert pages.figures_only(tmp_path / "none") == set()
    (tmp_path / "a.pdf").write_bytes(b"not a pdf")
    assert list(pages.walk(tmp_path, 1.5, 3, {"a.pdf"})) == []


def test_figure_caption_with_a_stray_colon_still_selects_the_page():
    assert pages.has_figure([{"text": "Figure: 4: The method outperforms"}], Path("paper.pdf"), 12)
    assert not pages.has_figure([{"text": "Figures are in the supplement"}], Path("paper.pdf"), 12)


def test_a_second_label_column_of_a_pdf_table_joins_the_row_labels():
    cols = [{"group": "", "header": h} for h in ("Precision", "Throughput", "Note", "ARI")]
    tables = [{"caption": "Table 3", "columns": cols, "rows": [
        {"group": "", "label": "100M", "cells": ["BF16", "613,371", "see text", "0.36"]},
        {"group": "", "label": "100M", "cells": ["FP8 (E4M3)", "460,733", "", "0.35"]},
        {"group": "", "label": "500M", "cells": ["BF16", "210,000", "", "0.33"]}]}]
    cells = pdf_table_pages.table_cells(tables, {**pdf_table_pages.DEFAULTS})
    assert [(c["value"], c["row"], c["system"]) for c in cells[:3]] == [
        ("613,371", ["100M", "BF16"], "100M"), ("0.36", ["100M", "BF16"], "100M"), ("460,733", ["100M", "FP8 (E4M3)"], "100M")]
    assert pdf_table_pages.label_columns(tables[0]) == {0}


def test_a_figure_value_carries_the_title_printed_over_its_panel(tmp_path):
    make_pdf(tmp_path, "Figure4.pdf", ["matrices"])
    session = FakeSession({"figures": [{"figure": "Figure 4", "panels": [
        {"panel": "A", "title": "A. WGBS (WG Methylation)"}, {"panel": "B", "title": "B. WGS (SCNA)"},
        {"panel": "C", "title": ""}, {"panel": "D", "title": "Accuracy"}], "values": [
        {"panel": "A", "value": "3", "row": "Ovary", "column": "Other", "metric": "count"},
        {"panel": "B", "value": "3", "row": "Ovary", "column": "Other", "metric": "count"},
        {"panel": "C", "value": "5", "row": "Lung", "column": "", "metric": ""},
        {"panel": "D", "value": "0.9", "row": "ModelA", "column": "", "metric": "Accuracy"}]}]})
    preds = figure_values.extract(tmp_path, tmp_path, {}, session, 0)
    # the same row and column in two panels are told apart by the title over each
    assert [(p["panel"], p["labels"], p["row_labels"], p["panel_title"]) for p in preds] == [
        ("A", ["A. WGBS (WG Methylation)", "Ovary", "Other"], ["A. WGBS (WG Methylation)", "Ovary"], "A. WGBS (WG Methylation)"),
        ("B", ["B. WGS (SCNA)", "Ovary", "Other"], ["B. WGS (SCNA)", "Ovary"], "B. WGS (SCNA)"),
        ("C", ["Lung"], ["Lung"], None),
        # a title that only repeats the metric is no label
        ("D", ["ModelA"], ["ModelA"], "Accuracy")]
    grids = [{"figure": "Figure 4", "panel": "B", "title": "B. WGS (SCNA)", "metric": "", "columns": ["Other"],
              "rows": [{"label": "Ovary", "cells": ["3"]}]},
             {"figure": "Figure 4", "panel": "C", "metric": "", "columns": [], "rows": []}]
    assert figure_values.from_grids(grids) == [{"figure": "Figure 4", "panels": [
        {"panel": "B", "title": "B. WGS (SCNA)"}, {"panel": "C", "title": ""}], "values": [
        {"panel": "B", "value": "3", "row": "Ovary", "column": "Other", "metric": ""}]}]
    for prompt in (figure_values.PROMPT, figure_values.PROMPTS[0]):
        assert "`title`" in (figure_values.HERE / prompt).read_text()


def test_a_column_of_values_with_intervals_is_not_a_label_column():
    cols = [{"group": "Training set", "header": h} for h in ("% (95% CI)", "TP/total, n")]
    tables = [{"caption": "Table 3", "columns": cols, "rows": [
        {"group": "", "label": "WGBS", "cells": ["39% (36%\u201343%)", "328/833"]},
        {"group": "", "label": "SNV", "cells": ["16%b (13%\u201320%)", "159/833"]},
        {"group": "", "label": "GBM", "cells": ["0.8460 (0.7322\u20130.9602)", "75/464"]}]}]
    assert pdf_table_pages.label_columns(tables[0]) == set()
    cells = pdf_table_pages.table_cells(tables, {**pdf_table_pages.DEFAULTS})
    assert [(c["value"], c["row"]) for c in cells[:2]] == [("39% (36%\u201343%)", ["WGBS"]), ("328/833", ["WGBS"])]
    for text, number in (("39%(36%\u201343%)", True), ("16%b(13%\u201320%)", True), ("0.302(\u00b10.003)", True), ("BF16", False), ("FP8(E4M3)", False),
                         ("(0.88\u20131.00)", False), ("1\u20133", False)):
        assert bool(pdf_rules.NUMERIC.match(text)) is number, text


def test_a_pdf_read_for_pictured_tables_gives_those_tables_alone(tmp_path, monkeypatch):
    import json
    assert pages.table_name("Extended Data Table 1 | Statistics") == pages.table_name("EXTENDED DATA TABLE 1.") == "extendeddatatable1"
    assert pages.table_name("Table 2") == "table2" and pages.table_name("Scores by model") == ""
    (tmp_path / "manifest.json").write_text(json.dumps({"files": [
        {"path": "a.pdf", "role": pages.FIGURES_AND_TABLES, "tables": ["Table 2"]},
        {"path": "b.pdf", "role": pages.FIGURES_AND_TABLES}, {"path": "c.pdf", "role": "main article"}]}))  # fmt: skip
    assert pages.only_tables(tmp_path) == {"a.pdf": {"table2"}} and pages.only_tables(tmp_path / "none") == {}

    def page(*rows):
        words, found = lines(*rows)
        return None, words, found

    leaves = [("a.pdf", page(["Table", "1", "Scores"], ["A", "0.11", "0.12"])),
              ("a.pdf", page(["Table", "2", "Recall"], ["A", "0.21", "0.22"], ["Table", "3", "Speed"], ["A", "0.31", "0.32"])),
              ("b.pdf", page(["Table", "1", "Scores"], ["A", "0.11", "0.12"]))]  # fmt: skip
    monkeypatch.setattr(pages, "walk", lambda folder, x, slack, skip: [
        (tmp_path / rel, rel, n, 3, *p) for n, (rel, p) in enumerate(leaves, 1)])  # fmt: skip
    monkeypatch.setattr(pages, "page_image", lambda path, number, page, dpi: {"type": "image", "page": number})
    table = lambda caption, value: {"caption": caption, "columns": [{"group": "", "header": "AUROC"}],  # noqa: E731
                                    "rows": [{"group": "", "label": "A", "cells": [value]}]}  # fmt: skip
    session = FakeSession({"tables": [table("Table 2. Recall", "0.21"), table("Table 3. Speed", "0.31"), table("", "0.22")]})
    preds = pdf_table_pages.extract(tmp_path, tmp_path, {"ground": False}, session, 0)
    # page 1 of a.pdf holds only a table the markup has with its rows: never sent; b.pdf names no table, so all are read
    assert [c[0]["page"] for c in session.asked] == [2, 3]
    assert [(p["file"], p["value"]) for p in preds] == [("a.pdf", "0.21"), ("a.pdf", "0.22"), ("b.pdf", "0.21"), ("b.pdf", "0.31"), ("b.pdf", "0.22")]

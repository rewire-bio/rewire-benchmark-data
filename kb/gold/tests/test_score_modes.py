"""Scorer paths test_score.py leaves out: text and figure values, markers, sampling, the command."""

import gzip
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import score  # noqa: E402
from score import Item  # noqa: E402
from test_score import TAU, cell, items, pred  # noqa: E402


def text_cell(cid, value, context, **kw):
    return cell(cid, value, [], [], item="body", kind="text", context=context, **kw)


def figure_cell(cid, value, figure, panel=None, **kw):
    return cell(cid, value, ["Model A"], ["AUC"], item="fig", kind="figure", figure_id=figure, panel=panel, **kw)


def test_small_helpers():
    assert score.norm(None) == []
    assert score.label_sim(set(), set()) == (1.0, 1.0)
    assert score.label_sim(set(), {"x"}) == (1.0, 0.0)
    assert score.fig_key(None) is None
    assert score.fig_key("Graphical abstract") == "graphical abstract"
    assert score.fig_key("Extended Data Fig. 3") == "figure e3"
    assert not score.stored_equal("", "0.5")
    assert not score.stored_equal("0.5", None)
    assert not score.stored_equal("abc", "abd")
    assert score.value_slots({"value": "n/a"}, score.gold_cell(cell("a", "0.5", ["X"], ["AUC"]))) == []


def test_a_value_printed_with_the_gold_marker_still_matches():
    gold = [cell("a", "0.91", ["BERT"], ["AUC"], marker="*")]
    r = score.score_paper(gold, items(), [pred("p1", "0.91*", ["BERT", "AUC"])], TAU)
    assert (r["matched"], r["false_positives"]) == (1, 0)
    assert score.pred_value({"value": "0.91*"}, "*") == "0.91"
    assert score.pred_value({"value": "*"}, "*") == score.pred_value({"value": "*"}, None)


def test_text_values_match_on_shared_context_words():
    gold = [text_cell("a", "0.91", "the model reached an accuracy of 0.91 on the test set")]
    close = {"pred_id": "p1", "kind": "text", "value": "0.91", "context": "model reached accuracy of 0.91 on test set"}
    far = {"pred_id": "p2", "kind": "text", "value": "0.91", "context": "unrelated words entirely"}
    bare = {"pred_id": "p3", "kind": "text", "value": "0.91"}
    r = score.score_paper(gold, {}, [far, bare, close], TAU)
    assert (r["matched"], r["false_positives"]) == (1, 2)
    assert r["match_kinds"] == {"text": 1}


def test_figure_values_need_the_same_figure_and_panel():
    gold = [figure_cell("a", "0.8", "Figure 2", "B"), figure_cell("u", "0.7", "Fig. 2", "B", unresolved=True)]
    wrong_figure = {
        "pred_id": "p1",
        "kind": "figure",
        "value": "0.8",
        "figure_id": "Fig 3",
        "labels": ["Model A", "AUC"],
    }
    wrong_panel = {
        "pred_id": "p2",
        "kind": "figure",
        "value": "0.8",
        "figure_id": "Fig 2",
        "panel": "a",
        "labels": ["Model A"],
    }
    right = {
        "pred_id": "p3",
        "kind": "figure",
        "value": "0.8",
        "figure_id": "fig. 2",
        "panel": "b",
        "labels": ["other"],
    }
    unresolved = {"pred_id": "p4", "kind": "figure", "value": "0.7", "figure_id": "Figure 2", "labels": []}
    r = score.score_paper(gold, {}, [wrong_figure, wrong_panel, right, unresolved], TAU)
    assert (r["matched"], r["false_positives"]) == (1, 2)
    assert r["excluded"] == {"unresolved": 1}
    assert r["match_kinds"] == {"figure": 1}


def test_a_stored_spreadsheet_value_is_found_as_a_string_or_as_the_same_float():
    gold = [
        cell("a", "0.92", ["X"], ["AUC"], kind="spreadsheet", stored="0.915748188714835"),
        cell("b", "low", ["Y"], ["AUC"], kind="spreadsheet", stored="about 0.1", cat="qualitative-result"),
    ]
    preds = [pred("p1", "0.91574818871483499", ["X", "AUC"]), pred("p2", "about 0.1", ["Y", "AUC"])]
    r = score.score_paper(gold, items(), preds, TAU)
    assert (r["matched"], r["stored_matches"], r["false_positives"]) == (2, 2, 0)


def test_a_very_large_table_is_assigned_on_the_candidate_pairs_only():
    n = 720
    gold = [cell(f"c{i}", f"{i}.5", [f"row{i}"], ["AUC"]) for i in range(n)]
    preds = [pred(f"p{i}", f"{i}.5", [f"row{i}", "AUC"]) for i in range(n)] + [pred("extra", "9999.5", ["none"])]
    r = score.score_paper(gold, items(), preds, TAU)
    assert (r["matched"], r["false_positives"]) == (n, 1)


def test_values_outside_a_sample_are_excluded_by_point_or_stored_value():
    grid = [
        {"address": "B3", "value": "0.5", "row_labels": ["X"], "column_headers": ["AUC"]},
        {"address": "B4", "value": "0.70", "row_labels": ["Y"], "column_headers": ["AUC"], "stored": "0.7049"},
        {"address": "B5", "value": "high", "row_labels": ["Z"], "column_headers": ["AUC"], "stored": "high"},
    ]
    its = {"t1": Item("t1", "spreadsheet", "transcribed-sampled", {"B3"}, 0.5, grid)}
    gold = [cell("a", "0.5", ["X"], ["AUC"], kind="spreadsheet", address="B3")]
    preds = [
        pred("p1", "0.7049", ["Y", "AUC"]),
        pred("p2", "0.70490", ["Y", "AUC"]),
        pred("p3", "n/a", ["Y", "AUC"]),
        pred("p4", "0.7049", ["W", "F1"]),
        pred("p5", "0.5", ["X", "AUC"]),
    ]
    r = score.score_paper(gold, its, preds, TAU)
    assert r["excluded"] == {"out_of_sample": 2}
    assert (r["matched"], r["false_positives"]) == (1, 2)
    assert score._oos_index(its["t1"]) is score._oos_index(its["t1"])


def test_unit_and_concept_fields_are_compared():
    sem = {"unit": "%", "metric_concept": "accuracy", "metric_printed": "Accuracy", "system_printed": "X"}
    gold = [
        cell("a", "71.2", ["X"], ["Accuracy"], semantic=sem),
        cell("b", "68.0", ["Y"], ["Accuracy"], semantic={"unit": None}),
    ]
    preds = [
        pred("p1", "71.2", ["X", "Accuracy"], unit="%", metric_concept="accuracy", metric="Accuracy", system="X"),
        pred("p2", "68.0", ["Y", "Accuracy"], unit="unreported"),
    ]
    r = score.score_paper(gold, items(), preds, TAU)
    fields = r["field"]
    assert fields["unit_ok"] == 2 and fields["concept_ok"] == 1 and fields["concept_n"] == 1


def test_an_aggregate_of_nothing_has_no_rates():
    empty = score.score_paper([], {}, [], TAU)
    total = score.aggregate({"p": empty})
    assert total["precision_primary"] is None and total["f1_primary_macro"] is None


@pytest.fixture()
def run_dir(tmp_path):
    gold = tmp_path / "gold"
    for name, zipped in (("paper-a", False), ("paper-b", True)):
        folder = gold / name
        folder.mkdir(parents=True)
        (folder / "gold.jsonl").write_text(json.dumps(cell("a", "0.91", ["BERT"], ["AUC"])) + "\n\n")
        meta = {"t1": {"kind": "markup_table", "status": "transcribed", "sampled": ["a"] if zipped else None}}
        if zipped:
            with gzip.open(folder / "items.json.gz", "wt", encoding="utf-8") as fh:
                json.dump(meta, fh)
        else:
            (folder / "items.json").write_text(json.dumps(meta))
    (gold / "README.md").write_text("not a paper")
    preds = tmp_path / "preds"
    preds.mkdir()
    (preds / "paper-a.jsonl").write_text(json.dumps(pred("p1", "0.91", ["BERT", "AUC"])) + "\n")
    return tmp_path


def test_the_command_scores_every_paper_and_two_nearby_thresholds(run_dir, monkeypatch):
    out = run_dir / "report.json"
    monkeypatch.setattr(
        sys, "argv", ["score.py", "--gold", str(run_dir / "gold"), "--preds", str(run_dir / "preds"), "--out", str(out)]
    )
    assert score.main() == 0
    report = json.loads(out.read_text())
    assert report["tau"] == 0.8 and set(report["sensitivity"]) == {"0.7", "0.9"}
    assert report["per_paper"]["paper-a"]["matched"] == 1 and report["per_paper"]["paper-b"]["matched"] == 0
    assert "units" not in report["per_paper"]["paper-a"]
    assert report["aggregate"]["recall_primary"]["macro"] == 0.5


def test_held_back_scores_are_only_reported_in_total_and_small_sets_are_refused(run_dir, monkeypatch):
    out = run_dir / "report.json"
    argv = [
        "score.py",
        "--gold",
        str(run_dir / "gold"),
        "--preds",
        str(run_dir / "preds"),
        "--out",
        str(out),
        "--tau",
        "0.6",
        "--heldback",
    ]
    monkeypatch.setattr(sys, "argv", argv)
    with pytest.raises(SystemExit, match="refused"):
        score.main()
    monkeypatch.setattr(score, "HELDBACK_MIN", 1)
    assert score.main() == 0
    report = json.loads(out.read_text())
    assert "per_paper" not in report and report["tau"] == 0.6
    assert report["heldback_total"]["precision_all"] == 1.0


def test_a_value_equal_to_the_printed_one_is_not_also_a_stored_match():
    gold = [cell("a", "0.5", ["X"], ["AUC"], kind="spreadsheet", stored="0.5")]
    r = score.score_paper(gold, items(), [pred("p1", "0.5", ["X", "AUC"]), pred("p2", "", ["X", "AUC"])], TAU)
    assert (r["matched"], r["stored_matches"], r["false_positives"]) == (1, 0, 1)
    assert score.value_slots({"value": ""}, score.gold_cell(gold[0])) == []


def test_two_predictions_of_one_cell_leave_one_unmatched():
    gold = [cell("a", "0.5", ["X"], ["AUC"]), cell("b", "0.6", ["Y"], ["AUC"])]
    twice = [pred("p1", "0.5", ["X", "AUC"]), pred("p2", "0.5", ["X", "AUC"])]
    r = score.score_paper(gold, items(), twice, TAU)
    assert (r["matched"], r["false_positives"]) == (1, 1)
    n = 720
    large = [cell(f"c{i}", f"{i}.5", [f"row{i}"], ["AUC"]) for i in range(n)] + [cell("twin", "0.5", ["row0"], ["AUC"])]
    preds = [pred(f"p{i}", f"{i}.5", [f"row{i}", "AUC"]) for i in range(n)] + [pred("again", "1.5", ["row1", "AUC"])]
    r = score.score_paper(large, items(), preds, TAU)
    assert (r["matched"], r["false_positives"]) == (n, 1)


def test_an_empty_value_is_never_outside_a_sample_and_exclusions_are_totalled():
    grid = [{"address": "B4", "value": "0.70", "row_labels": ["Y"], "column_headers": ["AUC"]}]
    its = {"t1": Item("t1", "spreadsheet", "transcribed-sampled", {"B3"}, 0.5, grid)}
    assert score.out_of_sample(pred("p0", "", ["Y", "AUC"]), its["t1"], TAU) is False
    gold = [cell("a", "0.5", ["X"], ["AUC"], kind="spreadsheet", address="B3")]
    r = score.score_paper(gold, its, [pred("p1", "0.70", ["Y", "AUC"])], TAU)
    assert score.aggregate({"p": r})["counts"]["excluded_out_of_sample"] == 1


def test_held_back_totals_too_close_in_size_are_refused():
    with pytest.raises(SystemExit, match="differ by 2 papers"):
        score.heldback_guard([("all", 12), ("tables", 10)])
    score.heldback_guard([("all", 12), ("again", 12), ("fewer", 6)])


def test_a_marker_printed_before_the_value_is_dropped():
    from equivalence import canonical

    assert canonical("* 0.91", "*").point == canonical("^{a}0.91", "a").point == "0.91"

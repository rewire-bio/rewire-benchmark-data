"""Scorer rules from SCORER.md on hand-made synthetic cases."""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import score  # noqa: E402
from score import Item  # noqa: E402

TAU = 0.8


def cell(cid, value, rows, cols, item="t1", kind="markup_table", cat="result", **kw):
    return {"cell_id": cid, "item": item, "kind": kind, "address": kw.pop("address", cid), "printed_value": value,
            "row_labels": rows, "column_headers": cols, "category": cat, "semantic": kw.pop("semantic", {}), **kw}


def items(**kw):
    base = {"t1": Item("t1", "markup_table", "transcribed", None, 1.0)}
    base.update(kw)
    return base


def pred(pid, value, labels, table_ref="t1", **kw):
    return {"pred_id": pid, "kind": "table", "table_ref": table_ref, "value": value, "labels": labels, **kw}


def test_repeated_value_pairs_by_labels():
    gold = [cell("a", "0.91", ["BERT"], ["AUC", "Set-1"]), cell("b", "0.91", ["CNN"], ["AUC", "Set-2"])]
    preds = [pred("p1", "0.91", ["CNN", "AUC", "Set-2"]), pred("p2", "0.91", ["BERT", "AUC", "Set-1"])]
    r = score.score_paper(gold, items(), preds, TAU)
    assert r["matched"] == 2 and r["false_positives"] == 0
    assert sorted((m["pred_id"], m["cell_id"]) for m in r["matches"]) == [("p1", "b"), ("p2", "a")]


def test_leading_number_never_matches():
    gold = [cell("a", "6 × 10−3", ["X"], ["p"])]
    r = score.score_paper(gold, items(), [pred("p1", "6", ["X", "p"])], TAU)
    assert r["matched"] == 0 and r["false_positives"] == 1
    r = score.score_paper(gold, items(), [pred("p1", "6e-3", ["X", "p"])], TAU)
    assert r["matched"] == 1


def test_one_to_one():
    gold = [cell("a", "0.5", ["X"], ["AUC"])]
    r = score.score_paper(gold, items(), [pred("p1", "0.5", ["X", "AUC"]), pred("p2", "0.5", ["X", "AUC"])], TAU)
    assert r["matched"] == 1 and r["false_positives"] == 1


def test_split_components_are_matches():
    gold = [cell("a", "0.85 ± 0.02", ["X"], ["AUC"])]
    r = score.score_paper(gold, items(), [pred("p1", "0.85", ["X", "AUC"]), pred("p2", "0.02", ["X", "AUC"])], TAU)
    assert r["matched"] == 2 and r["false_positives"] == 0 and r["component_matches"] == 1
    assert [u["hit"] for u in r["units"]] == [True]


def test_error_only_is_not_a_hit():
    gold = [cell("a", "0.85 ± 0.02", ["X"], ["AUC"])]
    r = score.score_paper(gold, items(), [pred("p2", "0.02", ["X", "AUC"])], TAU)
    assert r["matched"] == 1 and [u["hit"] for u in r["units"]] == [False]


def test_stored_value_match():
    gold = [cell("a", "0.91", ["X"], ["AUC"], kind="spreadsheet", stored="0.91234")]
    r = score.score_paper(gold, items(), [pred("p1", "0.91234", ["X", "AUC"])], TAU)
    assert r["matched"] == 1 and r["stored_matches"] == 1 and r["units"][0]["hit"]


def test_locator_match_ignores_labels():
    gold = [cell("a", "0.5", ["Model X"], ["AUC"], address="B3")]
    r = score.score_paper(gold, items(), [pred("p1", "0.5", ["junk"], address="B3")], TAU)
    assert r["matched"] == 1 and r["match_kinds"] == {"locator": 1}


def test_stage_b_without_table():
    gold = [cell("a", "0.5", ["X"], ["AUC"])]
    r = score.score_paper(gold, items(), [pred("p1", "0.5", ["X", "AUC"], table_ref=None)], TAU)
    assert r["matched"] == 1


def test_groups_count_once_and_accept_any_member():
    gold = [cell("a", "0.9", ["Model X"], ["AUROC"], group_id="g1"),
            cell("b", "0.9", ["X"], ["AUC"], item="txt", kind="text", context="X reached an AUC of 0.9.", group_id="g1")]
    its = items(txt=Item("txt", "text", "transcribed", None, 1.0))
    r = score.score_paper(gold, its, [pred("p1", "0.9", [], table_ref=None, context="X reached an AUC of 0.9")], TAU)
    assert len(r["units"]) == 1 and r["units"][0]["hit"] and r["nonprimary_group_hits"] == 1
    r = score.score_paper(gold, its, [pred("p1", "0.9", ["Model X", "AUROC"]), pred("p2", "0.9", [], table_ref=None, context="X reached an AUC of 0.9")], TAU)
    assert r["matched"] == 2 and r["false_positives"] == 0


def test_unresolved_excluded():
    gold = [cell("a", "0.5", ["X"], ["AUC"], unresolved=True)]
    r = score.score_paper(gold, items(), [pred("p1", "0.5", ["X", "AUC"])], TAU)
    assert r["matched"] == 0 and r["false_positives"] == 0 and r["excluded"] == {"unresolved": 1}
    assert r["units"] == []


def test_out_of_sample_excluded():
    grid = [{"address": "B3", "value": "0.5", "row_labels": ["X"], "column_headers": ["AUC"]},
            {"address": "B4", "value": "0.7", "row_labels": ["Y"], "column_headers": ["AUC"]}]
    its = {"t1": Item("t1", "spreadsheet", "transcribed-sampled", {"B3"}, 0.5, grid)}
    gold = [cell("a", "0.5", ["X"], ["AUC"], kind="spreadsheet", address="B3")]
    r = score.score_paper(gold, its, [pred("p1", "0.7", ["Y", "AUC"]), pred("p2", "0.8", ["Z", "AUC"])], TAU)
    assert r["excluded"] == {"out_of_sample": 1} and r["false_positives"] == 1
    assert r["units"][0]["weight"] == 2.0


def test_primary_precision_counts_nonprimary_in_denominator():
    gold = [cell("a", "0.5", ["X"], ["AUC"]), cell("b", "120", ["X"], ["n"], cat="count-or-descriptive")]
    r = score.score_paper(gold, items(), [pred("p1", "0.5", ["X", "AUC"]), pred("p2", "120", ["X", "n"])], TAU)
    agg = score.aggregate({"p": r})
    assert agg["precision_primary"] == 0.5 and agg["precision_all"] == 1.0
    assert agg["counts"]["matched_nonprimary_count-or-descriptive"] == 1


def test_field_accuracy():
    gold = [cell("a", "0.5", ["Model X"], ["AUROC"], semantic={"unit": "unreported", "metric_printed": "AUROC", "system_printed": "Model X"})]
    r = score.score_paper(gold, items(), [pred("p1", "0.5", ["Model X", "AUROC"], metric="AUROC", system="Model X", unit=None)], TAU)
    assert r["field"]["metric_ok"] == 1 and r["field"]["system_ok"] == 1 and r["field"]["unit_ok"] == 1


def test_heldback_guard():
    score.heldback_guard([("all", 12)])
    with pytest.raises(SystemExit):
        score.heldback_guard([("all", 4)])
    with pytest.raises(SystemExit):
        score.heldback_guard([("all", 12), ("pdf", 9)])


def test_bootstrap_is_deterministic():
    a = {str(i): 0.5 + i * 0.01 for i in range(11)}
    b = {str(i): 0.5 for i in range(11)}
    assert score.bootstrap_diff(a, b) == score.bootstrap_diff(a, b)
    lo, hi = score.bootstrap_diff(a, b)
    assert lo > 0


# Cases from the extraction diagnosis of 7 December (correct results the store scorer missed).

def test_header_path_separator_and_case():
    gold = [cell("a", "0.71", ["Model X"], ["RNA viruses", "Host", "G-Split"])]
    r = score.score_paper(gold, items(), [pred("p1", "0.71", ["Model X", "RNA Viruses | Host | G-Split"])], TAU)
    assert r["matched"] == 1 and r["false_positives"] == 0
    gold = [cell("a", "0.71", ["Model X"], ["RNA Viruses | Host | G-Split"])]
    r = score.score_paper(gold, items(), [pred("p1", "0.71", ["Model X", "RNA viruses / Host / G-Split"])], TAU)
    assert r["matched"] == 1


def test_key_value_row_locator_against_plain_parts():
    gold = [cell("a", "12.5", ["500M", "BF16"], ["Throughput"]), cell("b", "12.5", ["500M", "FP8"], ["Throughput"])]
    r = score.score_paper(gold, items(), [pred("p1", "12.5", ["Model '500M', Precision 'BF16'", "Throughput"])], TAU)
    assert r["matched"] == 1 and r["units"][0]["hit"] and not r["units"][1]["hit"]


def test_stored_float_string_against_shortest_float():
    gold = [cell("a", "0.92", ["X"], ["AUC"], kind="spreadsheet", stored="0.915748188714835")]
    r = score.score_paper(gold, items(), [pred("p1", "0.91574818871483499", ["X", "AUC"])], TAU)
    assert r["matched"] == 1 and r["stored_matches"] == 1
    # Not a general rounding rule: a printed decimal that is only close does not match.
    r = score.score_paper(gold, items(), [pred("p1", "0.9157481887148", ["X", "AUC"])], TAU)
    assert r["matched"] == 0
    gold = [cell("a", "0.915748188714835", ["X"], ["AUC"])]
    r = score.score_paper(gold, items(), [pred("p1", "0.91574818871483499", ["X", "AUC"])], TAU)
    assert r["matched"] == 0


def test_non_numeric_results_match_exactly():
    gold = [cell("a", "Yes", ["Tool A"], ["Detects SVs"]), cell("b", "not detected", ["Sample 1"], ["Variant"])]
    preds = [pred("p1", "Yes", ["Tool A", "Detects SVs"]), pred("p2", "not detected", ["Sample 1", "Variant"])]
    r = score.score_paper(gold, items(), preds, TAU)
    assert r["matched"] == 2
    r = score.score_paper(gold, items(), [pred("p1", "yes", ["Tool A", "Detects SVs"]), pred("p2", "No", ["Tool A", "Detects SVs"])], TAU)
    assert r["matched"] == 0


def test_qualitative_result_is_primary():
    gold = [cell("a", "✓", ["Tool A"], ["Detects V1"], cat="qualitative-result")]
    r = score.score_paper(gold, items(), [pred("p1", "✓", ["Tool A", "Detects V1"])], TAU)
    agg = score.aggregate({"p": r})
    assert agg["precision_primary"] == 1.0 and agg["recall_primary"]["weighted"] == 1.0
    assert agg["recall_qualitative"]["weighted"] == 1.0 and agg["recall_result"]["weighted"] is None


def test_figure_key_keeps_supplementary_figures_apart_and_consistent():
    same = {score.fig_key(x) for x in ("Supplementary Figure S10", "Supplementary Figure 10", "Fig. S10", "Supp. Fig 10")}
    assert same == {"figure s10"}
    assert score.fig_key("Figure 10") == "figure 10" and score.fig_key("Figure: 4") == "figure 4"
    assert score.fig_key("Extended Data Fig. 3") == "figure e3" and score.fig_key("Graphical abstract") == "graphical abstract"
    assert score.fig_key(None) is None


def test_a_figure_value_goes_to_its_figure_before_a_table_printing_the_same_number():
    gold = [cell("a", "30.6", ["Astra"], ["Aggregate %"]),
            cell("f", "30.6", ["Astra"], ["Mean"], item="fig", kind="figure", figure_id="Figure 2")]  # fmt: skip
    its = items(fig=Item("fig", "figure", "transcribed", None, 1.0))
    figure = {"pred_id": "p1", "kind": "figure", "table_ref": None, "value": "30.6", "labels": ["Astra", "Aggregate %"],
              "figure_id": "Fig. 2"}  # fmt: skip
    table = pred("p2", "30.6", ["Astra", "Aggregate %"], table_ref=None)
    r = score.score_paper(gold, its, [figure, table], TAU)
    assert r["matched"] == 2 and r["false_positives"] == 0
    # A figure value whose figure the gold does not hold can still take a table's cell.
    r = score.score_paper(gold, its, [{**figure, "figure_id": "Figure 9"}], TAU)
    assert r["matched"] == 1 and r["matches"][0]["cell_id"] == "a"

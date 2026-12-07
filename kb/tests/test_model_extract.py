"""Tests for the model-first extractor's code steps (no model calls)."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from model_extract.expand import expand_and_check  # noqa: E402
from model_extract.inputs import Unit, _grid_units, col_index, col_letter  # noqa: E402


class AddressTest(unittest.TestCase):
    def test_letters_round_trip(self) -> None:
        for i in (0, 25, 26, 51, 52, 701, 702):
            self.assertEqual(col_index(col_letter(i)), i)


class TableAnswerTest(unittest.TestCase):
    def _unit(self) -> Unit:
        return Unit(kind="table", unit_id="u", file="f.pdf", text="", check_texts={"3": "Model A 0.912 (0.004)  0.71\nModel B 0.88"})

    def test_value_on_named_page_is_kept(self) -> None:
        ans = {"tables": [{"file": "f.pdf", "page": 3, "label": "Table 1", "caption": "", "metric": "AUC",
                           "rows": [{"group": [], "label": ["Model A"], "system": "Model A"}],
                           "columns": [{"header": ["AUC"]}], "cells": [[0, 0, "0.912 (0.004)"]]}], "text_results": []}
        kept, drops, returned = expand_and_check(self._unit(), ans)
        self.assertEqual(len(kept), 1)
        self.assertEqual(kept[0]["system"], "Model A")
        self.assertEqual(returned, 1)

    def test_value_missing_from_page_is_dropped_not_repaired(self) -> None:
        ans = {"tables": [{"file": "f.pdf", "page": 3, "label": "Table 1", "caption": "",
                           "rows": [{"group": [], "label": ["Model B"]}], "columns": [{"header": ["AUC"]}],
                           "cells": [[0, 0, "0.881"], [0, 5, "0.88"]]}], "text_results": []}
        kept, drops, _ = expand_and_check(self._unit(), ans)
        self.assertEqual(kept, [])
        self.assertEqual(drops["value_not_in_named_text"], 1)
        self.assertEqual(drops["index_out_of_range"], 1)

    def test_page_outside_input_is_dropped(self) -> None:
        ans = {"tables": [], "text_results": [{"value": "0.88", "file": "f.pdf", "page": 9, "context": "x", "metric": "AUC", "system": "B"}]}
        kept, drops, _ = expand_and_check(self._unit(), ans)
        self.assertEqual(kept, [])
        self.assertEqual(drops["page_not_in_input"], 1)


class GridAnswerTest(unittest.TestCase):
    def test_layout_is_expanded_from_sheet_cells(self) -> None:
        rows = [["Tool", "AUC", "Note"], ["A", "0.9", "x"], ["B", "0.8", ""], ["mean", "n/a", ""]]
        unit = _grid_units("s.xlsx", "Sheet1", rows, "layer", "g")[0]
        ans = {"blocks": [{"label": "Table S1", "header_rows": [1], "first_row": 2, "last_row": 4,
                           "label_columns": ["A"], "system_column": "A",
                           "value_columns": [{"column": "B", "header": ["AUC"], "metric": "AUC"}]}]}
        kept, drops, _ = expand_and_check(unit, ans)
        self.assertEqual([(k["cell"], k["value"], k["system"]) for k in kept], [("B2", "0.9", "A"), ("B3", "0.8", "B")])


if __name__ == "__main__":
    unittest.main()


class PromotionRefusalTest(unittest.TestCase):
    def _rec(self, **kw) -> dict:
        rec = {"system": "Method A", "metric": "AUROC", "metric_key": None, "unit": None, "unit_key": None, "direction": None,
               "dataset": "Set 1", "split": None, "conditions": None, "kind": "table", "value": "0.91", "file": "a.xml",
               "page": None, "table_label": "Table 1", "caption": "", "row_group": [], "row_label": ["Method A"],
               "col_header": ["AUROC"], "cell": None, "sheet": "", "context": "", "table_key": "a.xml##Table 1",
               "unit_id": "a.xml", "layer": "x", "role": None}
        rec.update(kw)
        return rec

    def _reasons(self, recs: list[dict]) -> tuple[int, list[str]]:
        from model_extract.convert import build_outputs

        out = build_outputs("src", recs)
        kept = sum(len(t["kept_cells"]) for t in out["promote_json"]["tables"])
        return kept, [e["reason"] for t in out["promote_json"]["tables"] for e in t["excluded_cells"]]

    def test_unitless_metric_without_unit_is_promoted(self) -> None:
        self.assertEqual(self._reasons([self._rec()]), (1, []))

    def test_distance_without_a_unit_is_unit_unreported_not_unitless(self) -> None:
        from model_extract.convert import build_outputs

        out = build_outputs("src", [self._rec(metric="RMSD", col_header=["RMSD"], value="2.31")])
        units = [r["attributes"]["unit"] for r in out["records"] if r["kind"] == "result"]
        self.assertEqual(units, ["unit-unreported"])
        out = build_outputs("src", [self._rec(metric="Rank", metric_key="rank", col_header=["Rank"], value="3")])
        self.assertEqual([r["attributes"]["unit"] for r in out["records"] if r["kind"] == "result"], ["unitless"])

    def test_metric_that_needs_a_unit_is_promoted_with_one(self) -> None:
        kept, _ = self._reasons([self._rec(metric="RMSD", col_header=["RMSD (Å)"], value="2.31", unit="Å")])
        self.assertEqual(kept, 1)

    def _unit(self, **kw) -> list:
        from model_extract.convert import build_outputs

        out = build_outputs("src", [self._rec(**kw)])
        return [r["attributes"]["unit"] for r in out["records"] if r["kind"] == "result"]

    def test_units_come_only_from_the_paper(self) -> None:
        self.assertEqual(self._unit(metric="RMSD", col_header=["RMSD"], value="2.31 Å"), ["angstrom"])
        self.assertEqual(self._unit(metric="RMSD", col_header=["RMSD (Å)"], value="2.31"), ["angstrom"])
        self.assertEqual(self._unit(metric="Runtime", col_header=["Runtime"], value="3.2"), ["unit-unreported"])
        self.assertEqual(self._unit(metric="Runtime", col_header=["Runtime (h)"], value="3.2"), ["hour"])
        self.assertEqual(self._unit(metric="MAE", metric_key="mean-absolute-error", col_header=["MAE"], value="0.12"), ["unit-unreported"])
        self.assertEqual(self._unit(metric="Spearman", metric_key="spearman-correlation", col_header=["Spearman"], value="0.41"), ["unitless"])

    def test_change_row_is_refused(self) -> None:
        kept, reasons = self._reasons([self._rec(metric="ACC change", metric_key="accuracy", value="+1.2", row_label=["Change"])])
        self.assertEqual((kept, reasons), (0, ["difference_without_difference_metric"]))

    def test_delta_column_is_refused(self) -> None:
        kept, reasons = self._reasons([self._rec(metric="AUROC", col_header=["ΔAUROC"], value="0.02")])
        self.assertEqual((kept, reasons), (0, ["difference_without_difference_metric"]))

    def test_measure_computed_on_differences_is_kept(self) -> None:
        kept, _ = self._reasons([self._rec(metric="Cell-type difference pearsonr", metric_key="pearson-correlation", col_header=["Cell-type difference pearsonr"])])
        self.assertEqual(kept, 1)

    def test_text_value_repeating_a_table_value_is_not_promoted_twice(self) -> None:
        table = self._rec()
        text = self._rec(kind="text", table_label="", table_key="a.xml##", row_label=[], col_header=[], context="Method A reached 0.91")
        legend = self._rec(table_label="Figure 2", table_key="a.xml##Figure 2", row_label=[], col_header=[])
        kept, reasons = self._reasons([table, text, legend])
        self.assertEqual(kept, 1)
        self.assertEqual(reasons, ["duplicate_result", "duplicate_result"])

    def test_equal_figure_values_under_different_blocks_are_kept(self) -> None:
        a = self._rec(table_label="Figure 2c", table_key="f.pdf##Figure 2c", row_group=["10% training data"], value="1.00")
        b = self._rec(table_label="Figure 2c", table_key="f.pdf##Figure 2c", row_group=["100% training data"], value="1.00")
        self.assertEqual(self._reasons([a, b]), (2, []))

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import client, pdf_tables  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[2]


def _bbox_page(words: list[tuple[str, float, float, float, float]]) -> list[dict]:
    """Build pdftotext -bbox word box dicts from (text, x0, y0, x1, y1) tuples."""
    return [
        {
            "text": t,
            "squash": pdf_tables._squash(t),
            "x0": x0,
            "y0": y0,
            "x1": x1,
            "y1": y1,
            "xc": (x0 + x1) / 2.0,
            "yc": (y0 + y1) / 2.0,
        }
        for t, x0, y0, x1, y1 in words
    ]

PAGE = """Table 2. Accuracy on the held-out set
Model          Acc     F1
Alpha          0.91    87.3
Beta           0.85    80.1
Gamma          0.80    79.0
"""


def fake_model(tables):
    calls = []

    def live(model, system, prompt, schema):
        calls.append(prompt)
        return {"output": {"tables": tables}, "usage": {"estimated_usd": 0.01}}

    live.calls = calls
    return live


def table(rows):
    return {"label": "Table 2", "caption": "Accuracy on the held-out set", "continued": False, "header_rows": [["Model", "Acc", "F1"]], "rows": rows}


class AgentPdfTables(unittest.TestCase):
    def test_rows_with_numbers_not_on_the_page_are_dropped(self):
        live = fake_model([table([["Alpha", "0.91", "87.3"], ["Beta", "0.95", "80.1"], ["Gamma", "79.0", "0.80"]])])
        with tempfile.TemporaryDirectory() as td:
            doc = pdf_tables.build_derived(b"", "a" * 64, root=Path(td), pages=[PAGE], live=live)
        self.assertEqual(doc["stats"]["rows_returned"], 3)
        # Beta has an invented value; Gamma has its cells in the wrong order.
        self.assertEqual(doc["stats"]["rows_confirmed"], 1)
        self.assertIn("<td>0.91</td>", doc["jats"])
        self.assertNotIn("0.95", doc["jats"])
        self.assertNotIn("Gamma", doc["jats"])

    def test_row_label_must_be_on_the_page(self):
        live = fake_model([table([["Delta", "0.91", "87.3"]])])
        with tempfile.TemporaryDirectory() as td:
            doc = pdf_tables.build_derived(b"", "a" * 64, root=Path(td), pages=[PAGE], live=live)
        self.assertEqual(doc["stats"]["tables_kept"], 0)

    def test_second_run_replays_the_stored_answer(self):
        live = fake_model([table([["Alpha", "0.91", "87.3"]])])
        with tempfile.TemporaryDirectory() as td:
            first = pdf_tables.build_derived(b"", "a" * 64, root=Path(td), pages=[PAGE], live=live)
            again = pdf_tables.build_derived(b"", "a" * 64, root=Path(td), pages=[PAGE], live=fake_model([]))
        self.assertEqual(len(live.calls), 1)
        self.assertEqual(first["jats"], again["jats"])

    def test_no_stored_answer_and_no_live_calls_means_no_tables(self):
        with tempfile.TemporaryDirectory() as td:
            self.assertIsNone(client.call(task="t", prompt_version="1", system="s", prompt="p", schema={}, root=Path(td)))
            self.assertIsNone(pdf_tables.read_derived("b" * 64, root=Path(td)))

    def test_markup_reader_reads_the_stored_tables(self):
        import extract as kb_extract

        live = fake_model([table([["Alpha", "0.91", "87.3"], ["Beta", "0.85", "80.1"]])])
        with tempfile.TemporaryDirectory() as td:
            doc = pdf_tables.build_derived(b"", "a" * 64, root=Path(td), pages=[PAGE], live=live)
        out = kb_extract.extract_markup_candidates(
            raw_bytes=doc["jats"].encode("utf-8"), copy_kind="jats_xml", source_id="s", obj_sha="a" * 64, root=client.REPO_ROOT
        )
        self.assertEqual(out["tables"], 1)
        self.assertEqual(sorted(c["printed_value"] for c in out["candidates"]), ["0.85", "0.91", "80.1", "87.3"])

    def test_bbox_reorders_single_column_headers_by_x_and_blanks_unmatched(self):
        # Model reading order swapped Acc, F1, AUC compared to their true horizontal columns.
        pwords = _bbox_page(
            [
                ("Model", 50, 20, 80, 30),
                ("Acc", 120, 20, 140, 30),
                ("F1", 180, 19, 196, 29),
                ("AUC", 240, 21, 260, 31),
                ("Alpha", 50, 40, 80, 50),
                ("0.91", 120, 40, 140, 50),
                ("0.88", 180, 40, 200, 50),
                ("0.94", 240, 40, 260, 50),
                ("Beta", 50, 55, 76, 65),
                ("0.85", 120, 55, 140, 65),
                ("0.82", 180, 55, 200, 65),
                ("0.89", 240, 55, 260, 65),
            ]
        )
        tbl = {
            "label": "Table 1",
            "caption": "Scores",
            "continued": False,
            "header_rows": [["Model", "F1", "AUC", "Acc"]],
            "rows": [
                ["Alpha", "0.91", "0.88", "0.94"],
                ["Beta", "0.85", "0.82", "0.89"],
            ],
        }
        res = pdf_tables.confirm_table(tbl, "", pwords)
        self.assertEqual(res["header_rows"], [["Model", "Acc", "F1", "AUC"]])

        # A header with no data column beneath it (Ghost at x=320) is left blank.
        pwords_ghost = _bbox_page(
            [
                ("Model", 50, 20, 80, 30),
                ("Acc", 120, 20, 140, 30),
                ("Ghost", 320, 20, 350, 30),
                ("Alpha", 50, 40, 80, 50),
                ("0.91", 120, 40, 140, 50),
            ]
        )
        tbl_ghost = {
            "label": "Table 1",
            "caption": "Scores",
            "continued": False,
            "header_rows": [["Model", "Acc", "Ghost"]],
            "rows": [["Alpha", "0.91", ""]],
        }
        res_ghost = pdf_tables.confirm_table(tbl_ghost, "", pwords_ghost)
        self.assertEqual(res_ghost["header_rows"], [["Model", "Acc", ""]])

    def test_bbox_spanning_group_header_verification(self):
        data_words = [
            ("Tool", 50, 30, 75, 40),
            ("LeafA", 120, 30, 145, 40),
            ("LeafB", 180, 30, 205, 40),
            ("ModelX", 50, 50, 80, 60),
            ("0.91", 120, 50, 140, 60),
            ("0.92", 180, 50, 200, 60),
        ]
        tbl = {
            "label": "Table 2",
            "caption": "Grouped scores",
            "continued": False,
            "header_rows": [["Tool", "GroupA", "GroupA"], ["", "LeafA", "LeafB"]],
            "rows": [["ModelX", "0.91", "0.92"]],
        }
        # Centered group header inside [120, 205] confirms both group and leaf levels.
        ok_words = _bbox_page([("GroupA", 145, 14, 185, 24), *data_words])
        res_ok = pdf_tables.confirm_table(tbl, "", ok_words)
        self.assertEqual(res_ok["header_rows"], [["Tool", "GroupA", "GroupA"], ["", "LeafA", "LeafB"]])

        # Group header sitting outside union x-range [120, 205] blanks all levels of cols 1 and 2.
        bad_words = _bbox_page([("GroupA", 250, 14, 290, 24), *data_words])
        res_bad = pdf_tables.confirm_table(tbl, "", bad_words)
        self.assertEqual(res_bad["header_rows"], [["Tool", "", ""], ["", "", ""]])

    def test_bbox_stacked_table_header_cannot_confirm_below(self):
        pwords = _bbox_page(
            [
                ("Tool", 50, 20, 75, 30),
                ("ColFromTop", 120, 20, 175, 30),
                ("OtherCol", 210, 20, 250, 30),
                ("Alpha", 50, 40, 80, 50),
                ("0.71", 120, 40, 140, 50),
                ("0.72", 210, 40, 230, 50),
                # Lower table has its own header without ColFromTop.
                ("Model", 50, 90, 80, 100),
                ("Acc", 120, 90, 140, 100),
                ("Beta", 50, 110, 76, 120),
                ("0.91", 120, 110, 140, 120),
                ("0.93", 210, 110, 230, 120),
            ]
        )
        lower_tbl = {
            "label": "Table 2",
            "caption": "Lower results",
            "continued": False,
            "header_rows": [["Model", "Acc", "ColFromTop"]],
            "rows": [["Beta", "0.91", "0.93"]],
        }
        res = pdf_tables.confirm_table(lower_tbl, "", pwords)
        self.assertEqual(res["header_rows"], [["Model", "Acc", ""]])

    def test_bbox_row_label_relocation_and_drop_never_blanks(self):
        # Row 0 label DGX is printed on row 1's line (empty col 0); move DGX there and leave row 0 blank.
        pwords_move = _bbox_page(
            [
                ("Platform", 40, 10, 85, 20),
                ("VM", 110, 10, 130, 20),
                ("Score", 170, 10, 200, 20),
                ("GCP", 40, 30, 62, 40),
                ("N2", 110, 30, 125, 40),
                ("10.1", 170, 30, 190, 40),
                ("GPU8", 110, 45, 138, 55),
                ("20.2", 170, 45, 195, 55),
                ("DGX", 40, 60, 62, 70),
                ("GPU2", 110, 60, 138, 70),
                ("30.3", 170, 60, 195, 70),
            ]
        )
        tbl_move = {
            "label": "Table 1",
            "caption": "Runs",
            "continued": False,
            "header_rows": [["Platform", "VM", "Score"]],
            "rows": [
                ["GCP", "N2", "10.1"],
                ["DGX", "GPU8", "20.2"],
                ["", "GPU2", "30.3"],
            ],
        }
        res_move = pdf_tables.confirm_table(tbl_move, "", pwords_move)
        self.assertEqual(
            res_move["rows"],
            [
                ["GCP", "N2", "10.1"],
                ["", "GPU8", "20.2"],
                ["DGX", "GPU2", "30.3"],
            ],
        )

        # When a row label appears nowhere in the PDF rows' col 0, drop that row rather than blanking its label.
        tbl_drop = {
            "label": "Table 1",
            "caption": "Runs",
            "continued": False,
            "header_rows": [["Platform", "VM", "Score"]],
            "rows": [
                ["GCP", "N2", "10.1"],
                ["InventedPlatform", "GPU8", "20.2"],
            ],
        }
        res_drop = pdf_tables.confirm_table(tbl_drop, "", pwords_move)
        self.assertEqual(res_drop["rows"], [["GCP", "N2", "10.1"]])

    def test_sahraeian_and_oconnell_derived_columns_match_expected(self):
        sah_path = REPO_ROOT / "kb/agent/cache/pdf-tables-derived/10a109d80f6f49446ea84bd9f7f6b31c20d634516c8666376ac8a8f51f3236d0.v1.claude-haiku-5-5.json"
        oco_path = REPO_ROOT / "kb/agent/cache/pdf-tables-derived/cf42653ca645ac8cc0c2db6e29b404e0261b2ecc61482499ecb4aa5687507425.v1.claude-haiku-5-5.json"
        if sah_path.is_file():
            sah_doc = json.loads(sah_path.read_text(encoding="utf-8"))
            self.assertEqual(sah_doc.get("confirm_version"), pdf_tables.CONFIRM_VERSION)
            sah_tables = pdf_tables._tables_from_jats(sah_doc["jats"])
            self.assertEqual(len(sah_tables), 13)
            expected_neu = ["DREAM3", "SEQC-WGS-Spike", "SEQC-WGS-GT-50", "SEQC-WGS-GT50-SpikeWGS10"] * 2
            for ti in (1, 2, 3, 4):
                h_leaf = sah_tables[ti]["header_rows"][1]
                self.assertEqual(h_leaf[11:19], expected_neu)
            # Table S3 swaps SomaticSniper before MuSE in the printed PDF.
            self.assertEqual(sah_tables[3]["header_rows"][1][2:5], ["VarDict", "SomaticSniper", "MuSE"])
            # Table S7 blanks fake 3-level NeuSomatic spans while keeping cols 2..10 aligned.
            self.assertEqual(sah_tables[9]["header_rows"][0][2:5], ["VarDict", "SomaticSniper", "MuSE"])
            self.assertEqual(sah_tables[9]["header_rows"][0][11:], [""] * 12)
            self.assertEqual(sah_tables[11]["header_rows"][0][1:7], ["NeuSomatic-S"] * 3 + ["NeuSomatic"] * 3)
            self.assertEqual(sah_tables[12]["header_rows"][0], ["Tool", "CPU time (hours)", "Maximum Memory (GB)"])
        if oco_path.is_file():
            oco_doc = json.loads(oco_path.read_text(encoding="utf-8"))
            self.assertEqual(oco_doc.get("confirm_version"), pdf_tables.CONFIRM_VERSION)
            oco_tbl = pdf_tables._tables_from_jats(oco_doc["jats"])[0]
            self.assertEqual(len(oco_tbl["rows"]), 66)
            self.assertEqual(oco_tbl["rows"][51][0], "")
            self.assertEqual(oco_tbl["rows"][52][0], "DGX")


if __name__ == "__main__":
    unittest.main()

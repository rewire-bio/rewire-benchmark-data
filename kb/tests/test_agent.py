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

    def test_sahraeian_and_oconnell_derived_columns_match_expected(self):
        sah_sha = "10a109d80f6f49446ea84bd9f7f6b31c20d634516c8666376ac8a8f51f3236d0"
        oco_sha = "cf42653ca645ac8cc0c2db6e29b404e0261b2ecc61482499ecb4aa5687507425"
        sah_path = REPO_ROOT / f"kb/agent/cache/pdf-tables-derived/{sah_sha}.v1.claude-haiku-5-5.json"
        oco_path = REPO_ROOT / f"kb/agent/cache/pdf-tables-derived/{oco_sha}.v1.claude-haiku-5-5.json"
        self.assertTrue(sah_path.is_file(), f"Missing committed derived file: {sah_path}")
        self.assertTrue(oco_path.is_file(), f"Missing committed derived file: {oco_path}")

        sah_doc = pdf_tables.read_derived(sah_sha, root=REPO_ROOT)
        oco_doc = pdf_tables.read_derived(oco_sha, root=REPO_ROOT)
        self.assertIsNotNone(sah_doc)
        self.assertIsNotNone(oco_doc)
        assert sah_doc is not None and oco_doc is not None
        self.assertEqual(sah_doc.get("confirm_version"), pdf_tables.CONFIRM_VERSION)
        self.assertEqual(oco_doc.get("confirm_version"), pdf_tables.CONFIRM_VERSION)
        pdf_tables._require_open_access_for_write(sah_sha, REPO_ROOT, sah_path)
        pdf_tables._require_open_access_for_write(oco_sha, REPO_ROOT, oco_path)

        sah_tables = pdf_tables._tables_from_jats(sah_doc["jats"])
        # Table S8 has a line in its row band that is neither a row nor a section line, so it is refused.
        self.assertEqual([t["label"] for t in sah_tables], [f"Table S{n}" for n in (1, 2, 3, 4, 5, 6, 7, 9, 10)])
        by_label = {t["label"]: t for t in sah_tables}
        # Section rows are the lines the PDF prints inside each table, stored as one spanning cell.
        sections = {t["label"]: [r[0] for r in t["rows"] if len(r) == 1] for t in sah_tables}
        both = ["SNVs", "INDELs"]
        self.assertEqual(
            sections,
            {
                "Table S1": [], "Table S2": both, "Table S3": both, "Table S4": both, "Table S5": ["SNVs"],
                "Table S6": ["SNVs"], "Table S7": both, "Table S9": both, "Table S10": [],
            },
        )
        for t in sah_tables:
            if sections[t["label"]]:
                self.assertEqual(len(t["rows"][0]), 1, t["label"])
        expected_neu = ["DREAM3", "SEQC-WGS-Spike", "SEQC-WGS-GT-50", "SEQC-WGS-GT50-SpikeWGS10"] * 2
        for label in ("Table S2", "Table S3"):
            self.assertEqual(by_label[label]["header_rows"][1][11:19], expected_neu)
            self.assertNotIn("SNVs", by_label[label]["caption"])
            self.assertNotIn("INDELs", by_label[label]["caption"])
        # Table S3 swaps SomaticSniper before MuSE in the printed PDF.
        self.assertEqual(by_label["Table S3"]["header_rows"][1][2:5], ["VarDict", "SomaticSniper", "MuSE"])
        # Table S4, S5, S6 blank bare DREAM3/WES-TCGA where NeuSomatic-S/NeuSomatic sits unaccounted above them.
        self.assertEqual(by_label["Table S4"]["header_rows"][0][11], "")
        self.assertEqual(by_label["Table S5"]["header_rows"][0][11], "")
        self.assertEqual(by_label["Table S6"]["header_rows"][0][11:13], ["", ""])
        # Table S7 keeps cols 2..10 and blanks unplaced 11..22.
        self.assertEqual(by_label["Table S7"]["header_rows"][0][2:5], ["VarDict", "SomaticSniper", "MuSE"])
        self.assertEqual(by_label["Table S7"]["header_rows"][0][11:], [""] * 12)
        self.assertEqual(by_label["Table S9"]["header_rows"][0][1:7], ["NeuSomatic-S"] * 3 + ["NeuSomatic"] * 3)
        self.assertEqual(by_label["Table S10"]["header_rows"][0], ["Tool", "CPU time (hours)", "Maximum Memory (GB)"])

        # The O'Connell table prints row labels the reader cannot confirm both ways, so nothing is kept.
        self.assertEqual(pdf_tables._tables_from_jats(oco_doc["jats"]), [])

        # When cached archive bytes exist, deterministic reconfirm matches committed JATS and stats.
        for sha, doc in ((sah_sha, sah_doc), (oco_sha, oco_doc)):
            raw_pdf = pdf_tables._read_cached_pdf(sha, REPO_ROOT)
            if raw_pdf is not None:
                rechecked = pdf_tables.reconfirm_derived(raw_pdf, doc)
                self.assertEqual(rechecked["jats"], doc["jats"])
                self.assertEqual(rechecked["stats"], doc["stats"])

    def test_every_committed_derived_file_is_current_and_from_an_open_source(self):
        derived_dir = REPO_ROOT / pdf_tables.DERIVED_DIR
        files = sorted(derived_dir.glob("*.json"))
        self.assertTrue(files, f"No committed derived files under {derived_dir}")
        for path in files:
            with self.subTest(file=path.name):
                doc = json.loads(path.read_text(encoding="utf-8"))
                sha = path.name.split(".", 1)[0]
                self.assertTrue(pdf_tables._is_valid_derived_doc(doc, sha))
                self.assertEqual(path, pdf_tables.derived_path(sha, doc["model"], REPO_ROOT))
                row = pdf_tables._find_archive_object_row(sha, REPO_ROOT)
                self.assertIsNotNone(row, "source PDF is not in the archive manifest")
                self.assertTrue(pdf_tables._is_open_access_archive_row(row))

    def test_numeric_matching_rejects_truncation_sign_drop_and_percent_rescaling(self):
        pwords = _bbox_page([
            ("Table", 50, 10, 80, 20), ("1.", 82, 10, 92, 20), ("Results", 95, 10, 130, 20),
            ("Alpha", 50, 40, 80, 50), ("0.91", 120, 40, 140, 50), ("-0.50", 170, 40, 195, 50), ("94.1%", 220, 40, 250, 50),
            ("Beta", 50, 55, 80, 65), ("0.91", 120, 55, 140, 65), ("−", 168, 55, 173, 65), ("0.50", 174, 55, 195, 65), ("94.1%", 220, 55, 250, 65),
        ])
        bad_trunc = {"label": "Table 1", "caption": "Results", "continued": False, "header_rows": [["M", "A", "B", "C"]], "rows": [["Alpha", "91", "-0.50", "94.1%"]]}
        bad_sign = {"label": "Table 1", "caption": "Results", "continued": False, "header_rows": [["M", "A", "B", "C"]], "rows": [["Alpha", "0.91", "0.50", "94.1%"]]}
        bad_split_sign = {"label": "Table 1", "caption": "Results", "continued": False, "header_rows": [["M", "A", "B", "C"]], "rows": [["Beta", "0.91", "0.50", "94.1%"]]}
        bad_pct = {"label": "Table 1", "caption": "Results", "continued": False, "header_rows": [["M", "A", "B", "C"]], "rows": [["Alpha", "0.91", "-0.50", "94.1"]]}
        good_tbl = {"label": "Table 1", "caption": "Results", "continued": False, "header_rows": [["M", "A", "B", "C"]], "rows": [["Alpha", "0.91", "-0.50", "94.1%"]]}
        for bad in (bad_trunc, bad_sign, bad_split_sign, bad_pct):
            self.assertEqual(pdf_tables.confirm_table(bad, "Table 1. Results", pwords)["rows"], [])
        self.assertEqual(len(pdf_tables.confirm_table(good_tbl, "Table 1. Results", pwords)["rows"]), 1)
        # Fallback text-only line confirmation enforces the same token boundaries.
        self.assertFalse(pdf_tables.row_confirmed(["Alpha", "91", "-0.50"], ["Alpha 0.91 -0.50"]))
        self.assertFalse(pdf_tables.row_confirmed(["Alpha", "0.91", "0.50"], ["Alpha 0.91 -0.50"]))
        self.assertFalse(pdf_tables.row_confirmed(["Alpha", "0.91", "94.1"], ["Alpha 0.91 94.1%"]))
        self.assertTrue(pdf_tables.row_confirmed(["Alpha", "0.91", "-0.50", "94.1%"], ["Alpha (0.91) -0.50 94.1%"]))

    def test_col_x_outlier_and_col_scoped_non_numeric_verification(self):
        pwords = _bbox_page([
            ("M", 50, 20, 65, 30), ("A", 120, 20, 130, 30), ("B", 180, 20, 190, 30), ("C", 240, 20, 250, 30),
            ("R1", 50, 40, 65, 50), ("0.81", 120, 40, 140, 50), ("0.71", 180, 40, 200, 50), ("0.61", 240, 40, 260, 50),
            ("R2", 50, 55, 65, 65), ("0.82", 120, 55, 140, 65), ("0.72", 180, 55, 200, 65), ("0.62", 240, 55, 260, 65),
            ("R3", 50, 70, 65, 80), ("0.83", 120, 70, 140, 80), ("0.73", 180, 70, 200, 80), ("0.63", 240, 70, 260, 80),
            # Shifted outlier: A has 0.99 printed inside col B's x-range; R5 has "-" only under col C, not col B.
            ("R4", 50, 85, 65, 95), ("0.99", 180, 85, 200, 95), ("0.69", 240, 85, 260, 95),
            ("R5", 50, 100, 65, 110), ("0.85", 120, 100, 140, 110), ("0.65", 240, 100, 260, 110), ("-", 250, 100, 255, 110),
        ])
        tbl = {
            "label": "",
            "caption": "",
            "continued": False,
            "header_rows": [["M", "A", "B", "C"]],
            "rows": [
                ["R1", "0.81", "0.71", "0.61"],
                ["R2", "0.82", "0.72", "0.62"],
                ["R3", "0.83", "0.73", "0.63"],
                ["R4", "0.99", "0.69", ""],
                ["R5", "0.85", "-", "0.65"],
            ],
        }
        res = pdf_tables.confirm_table(tbl, "", pwords)
        self.assertEqual([r[0] for r in res["rows"]], ["R1", "R2", "R3"])

    def test_stub_digits_single_letters_and_ymax_stop_before_omitted_row(self):
        pwords = _bbox_page([
            ("Method", 50, 40, 80, 50), ("1", 83, 40, 89, 50), ("0.81", 120, 40, 140, 50),
            # Omitted printed row sits 10pt below Method 1: Method 2 must NOT confirm Method 1 or leak into its band.
            ("Method", 50, 50, 80, 60), ("2", 83, 50, 89, 60), ("0.82", 120, 50, 140, 60),
            ("Model", 50, 70, 75, 80), ("A", 78, 70, 86, 80), ("0.90", 120, 70, 140, 80),
        ])
        tbl_wrong = {
            "label": "",
            "caption": "",
            "continued": False,
            "header_rows": [["M", "S"]],
            "rows": [
                ["Method 2", "0.81"],
                ["Model B", "0.90"],
            ],
        }
        self.assertEqual(pdf_tables.confirm_table(tbl_wrong, "", pwords)["rows"], [])
        # Even when Method 1 IS requested on row 0 and Method 2 row is omitted, Method 2 label does not confirm inside Method 1 band.
        tbl_leak = {
            "label": "",
            "caption": "",
            "continued": False,
            "header_rows": [["M", "S"]],
            "rows": [
                ["Method 2", "0.81"],
                ["Model A", "0.90"],
            ],
        }
        res_leak = pdf_tables.confirm_table(tbl_leak, "", pwords)
        self.assertEqual(res_leak["rows"], [["Model A", "0.90"]])

    def test_unaccounted_spanning_group_above_leaf_blanks_bare_leaf(self):
        pwords = _bbox_page([
            ("NeuSomatic-S", 120, 15, 195, 25),
            ("NeuSomatic", 240, 15, 310, 25),
            ("DREAM3", 120, 30, 150, 40), ("SEQC", 180, 30, 205, 40),
            ("DREAM3", 240, 30, 270, 40), ("SEQC", 300, 30, 325, 40),
            ("VarDict", 65, 30, 95, 40),
            ("Sample", 20, 30, 50, 40),
            ("R1", 20, 50, 35, 60), ("0.71", 65, 50, 90, 60),
            ("0.81", 120, 50, 145, 60), ("0.82", 180, 50, 205, 60),
            ("0.91", 240, 50, 265, 60), ("0.92", 300, 50, 325, 60),
        ])
        tbl = {
            "label": "",
            "caption": "",
            "continued": False,
            "header_rows": [["Sample", "VarDict", "DREAM3", "", "", ""]],
            "rows": [["R1", "0.71", "0.81", "0.82", "0.91", "0.92"]],
        }
        res = pdf_tables.confirm_table(tbl, "", pwords)
        self.assertEqual(res["header_rows"], [["Sample", "VarDict", "", "", "", ""]])

    def test_caption_and_label_verified_against_page_text_and_sections_confirmed(self):
        pwords = _bbox_page([
            ("Table", 20, 10, 45, 20), ("S2", 48, 10, 60, 20), ("-", 63, 10, 68, 20), ("F1", 71, 10, 85, 20), ("on", 88, 10, 100, 20), ("WGS", 103, 10, 125, 20),
            ("Sample", 20, 25, 50, 35), ("DRAGEN", 120, 25, 160, 35),
            ("SNVs", 100, 40, 125, 50),
            ("S1", 20, 55, 35, 65), ("91.2", 120, 55, 145, 65),
            ("INDELs", 95, 70, 130, 80),
            ("S1", 20, 85, 35, 95), ("81.5", 120, 85, 145, 95),
        ])
        page_txt = "Table S2 - F1 on WGS\nSample DRAGEN\nSNVs\nS1 91.2\nINDELs\nS1 81.5\n"
        tbl = {
            "label": "Table S2",
            "caption": "F1 on WGS (SNVs)",
            "continued": False,
            "header_rows": [["Sample", "DRAGEN"]],
            "rows": [
                ["SNVs", ""],
                ["S1", "91.2"],
                ["INDELs", ""],
                ["S1", "81.5"],
            ],
        }
        res = pdf_tables.confirm_table(tbl, page_txt, pwords)
        self.assertEqual(res["label"], "Table S2")
        self.assertEqual(res["caption"], "F1 on WGS")
        # Section rows come from the page lines and are stored as one spanning cell.
        sectioned = [["SNVs"], ["S1", "91.2"], ["INDELs"], ["S1", "81.5"]]
        self.assertEqual(res["rows"], sectioned)
        self.assertEqual(res["rows_confirmed"], 2)
        # The same result when the model returns no section rows at all.
        no_model_sections = {**tbl, "rows": [["S1", "91.2"], ["S1", "81.5"]]}
        self.assertEqual(pdf_tables.confirm_table(no_model_sections, page_txt, pwords)["rows"], sectioned)
        # A section the model wrote that the page does not print is not kept.
        invented = {**tbl, "rows": [["Germline", ""], ["S1", "91.2"], ["S1", "81.5"]]}
        self.assertEqual(pdf_tables.confirm_table(invented, page_txt, pwords)["rows"], sectioned)
        jats = pdf_tables.to_jats([res])
        self.assertIn('<tr><td colspan="2">SNVs</td></tr>', jats)
        self.assertEqual(pdf_tables._tables_from_jats(jats)[0]["rows"], sectioned)

        bad_tbl = {**tbl, "label": "Table S99", "caption": "Completely fabricated benchmark results"}
        res_bad = pdf_tables.confirm_table(bad_tbl, page_txt, pwords)
        self.assertEqual(res_bad["label"], "")
        self.assertEqual(res_bad["caption"], "")

    def test_table_is_refused_when_a_line_in_its_row_band_cannot_be_classified(self):
        head = [("Table", 20, 10, 45, 20), ("3", 48, 10, 53, 20), ("Accuracy", 60, 10, 100, 20), ("Sample", 20, 25, 50, 35), ("ToolA", 120, 25, 150, 35)]

        def confirm(body, rows):
            tbl = {"label": "Table 3", "caption": "Accuracy", "continued": False, "header_rows": [["Sample", "ToolA"]], "rows": rows}
            return pdf_tables.confirm_table(tbl, "", _bbox_page([*head, *body]))

        k562 = [("K562", 20, 55, 40, 65), ("0.91", 120, 55, 140, 65)]
        hepg2 = [("HepG2", 20, 85, 45, 95), ("0.82", 120, 85, 140, 95)]
        rows = [["K562", "0.91"], ["HepG2", "0.82"]]
        # Section lines that reach past the label column are read; the table label and caption are confirmed beside it.
        ok = confirm([("Training", 90, 40, 130, 50), *k562, ("Held-out", 90, 70, 130, 80), *hepg2], rows)
        self.assertEqual(ok["rows"], [["Training"], ["K562", "0.91"], ["Held-out"], ["HepG2", "0.82"]])
        self.assertEqual((ok["label"], ok["caption"]), ("Table 3", "Accuracy"))
        # A digit-free line inside the label column may be a section or the tail of a label: refused.
        self.assertEqual(confirm([*k562, ("hepatocyte", 20, 70, 70, 80), *hepg2], rows)["rows"], [])
        # A section line with a digit in it is not read as a section, and is not skipped either.
        self.assertEqual(confirm([("0-shot", 90, 40, 130, 50), *k562, ("5-shot", 90, 70, 130, 80), *hepg2], rows)["rows"], [])
        # A line outside the table's width, such as text from the page's other column.
        self.assertEqual(confirm([*k562, ("Results", 300, 70, 340, 80), *hepg2], rows)["rows"], [])
        # The wrapped tail of a label the model copied in full belongs to its row.
        wrapped = confirm([("K562", 20, 55, 40, 65), ("0.91", 120, 55, 140, 65), ("line", 20, 67, 40, 77), *hepg2], [["K562 line", "0.91"], ["HepG2", "0.82"]])
        self.assertEqual(wrapped["rows"], [["K562 line", "0.91"], ["HepG2", "0.82"]])

    def test_row_labels_are_checked_both_ways_and_numbers_are_single_words(self):
        page = _bbox_page([
            ("Model", 20, 25, 50, 35), ("N", 120, 25, 130, 35), ("Acc", 180, 25, 200, 35),
            ("DNABERT-2", 20, 40, 70, 50), ("7", 120, 40, 126, 50), ("0.81", 180, 40, 200, 50),
            ("ResNet", 20, 55, 50, 65), ("101", 53, 55, 70, 65), ("8", 120, 55, 126, 65), ("0.82", 180, 55, 200, 65),
            ("9", 120, 70, 126, 80), ("0.83", 180, 70, 200, 80),
            ("Beta", 20, 85, 45, 95), ("5", 120, 85, 126, 95), ("0.91", 180, 85, 200, 95),
        ])

        def kept(rows):
            tbl = {"label": "", "caption": "", "continued": False, "header_rows": [["Model", "N", "Acc"]], "rows": rows}
            return pdf_tables.confirm_table(tbl, "", page)["rows"]

        true_rows = [["DNABERT-2", "7", "0.81"], ["ResNet 101", "8", "0.82"], ["", "9", "0.83"], ["Beta", "5", "0.91"]]
        self.assertEqual(kept(true_rows), true_rows)
        # A shortened label, a label on a row that prints none, and a blank label on a labelled row drop the row.
        self.assertEqual(kept([["DNABERT", "7", "0.81"], *true_rows[1:]]), true_rows[1:])
        self.assertEqual(kept([true_rows[0], ["ResNet", "8", "0.82"], *true_rows[2:]]), [true_rows[0], *true_rows[2:]])
        self.assertEqual(kept([*true_rows[:2], ["ResNet 101", "9", "0.83"], true_rows[3]]), [*true_rows[:2], true_rows[3]])
        self.assertEqual(kept([*true_rows[:3], ["", "5", "0.91"]]), true_rows[:3])
        # Two neighbouring printed words are never one number.
        self.assertEqual(kept([*true_rows[:3], ["Beta", "50.91", ""]]), true_rows[:3])

    def test_label_and_caption_of_another_table_on_the_page_do_not_confirm(self):
        page = _bbox_page([
            ("Table", 20, 10, 45, 20), ("2.", 48, 10, 58, 20), ("Recall", 62, 10, 95, 20),
            ("Model", 20, 25, 50, 35), ("SetA", 120, 25, 145, 35),
            ("Alpha", 20, 40, 45, 50), ("0.91", 120, 40, 140, 50),
            ("Table", 20, 70, 45, 80), ("3.", 48, 70, 58, 80), ("Precision", 62, 70, 110, 80),
            ("Model", 20, 85, 50, 95), ("SetA", 120, 85, 145, 95),
            ("Alpha", 20, 100, 45, 110), ("0.71", 120, 100, 140, 110),
        ])
        swapped = {"label": "Table 3", "caption": "Precision", "continued": False, "header_rows": [["Model", "SetA"]], "rows": [["Alpha", "0.91"]]}
        res = pdf_tables.confirm_table(swapped, "", page)
        self.assertEqual((res["label"], res["caption"], res["rows"]), ("", "", [["Alpha", "0.91"]]))
        right = {**swapped, "label": "Table 2", "caption": "Recall"}
        res = pdf_tables.confirm_table(right, "", page)
        self.assertEqual((res["label"], res["caption"]), ("Table 2", "Recall"))

    def test_the_continued_flag_alone_does_not_join_tables_across_pages(self):
        first = {"label": "Table 3", "caption": "Recall", "continued": False, "header_rows": [["Model", "SetA"]], "rows": [["Alpha", "0.9"]], "page": 2}
        other = {"label": "Table 4", "caption": "Runtime", "continued": True, "header_rows": [["Tool", "Hours"]], "rows": [["BWA", "12"]], "page": 3}
        self.assertEqual(len(pdf_tables.merge_continued([dict(first), dict(other)])), 2)
        same_header = {**other, "label": "", "caption": "", "header_rows": [["Model", "SetA"]]}
        joined = pdf_tables.merge_continued([dict(first), same_header])
        self.assertEqual(len(joined), 1)
        self.assertEqual(joined[0]["rows"], [["Alpha", "0.9"], ["BWA", "12"]])

    def test_sections_read_as_separate_tables_on_one_page_are_joined(self):
        base = {"label": "Table 3", "caption": "Accuracy", "continued": False, "header_rows": [["Sample", "ToolA"]], "page": 2}
        first = {**base, "rows": [["Training cohort"], ["K562", "0.91"]]}
        second = {**base, "rows": [["Held-out cohort"], ["K562", "0.82"]]}
        merged = pdf_tables.merge_continued([first, second])
        self.assertEqual(len(merged), 1)
        self.assertEqual(merged[0]["rows"], [["Training cohort"], ["K562", "0.91"], ["Held-out cohort"], ["K562", "0.82"]])
        # Without a section line on each, two same-label tables on a page stay apart.
        unsectioned = pdf_tables.merge_continued([{**base, "rows": [["K562", "0.91"]]}, {**base, "rows": [["K562", "0.82"]]}])
        self.assertEqual(len(unsectioned), 2)
        other_header = pdf_tables.merge_continued([first, {**second, "header_rows": [["Sample", "ToolB"]]}])
        self.assertEqual(len(other_header), 2)

    def test_read_derived_version_hash_model_checks_and_build_derived_archive_tier_guard(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            derived_dir = root / pdf_tables.DERIVED_DIR
            derived_dir.mkdir(parents=True)
            sha = "a" * 64
            valid = {
                "pdf_sha256": sha,
                "model": "custom-reader-model",
                "prompt_version": pdf_tables.PROMPT_VERSION,
                "confirm_version": pdf_tables.CONFIRM_VERSION,
                "jats": "<article><body></body></article>",
                "content_sha256": pdf_tables._content_sha256("<article><body></body></article>"),
            }
            p = derived_dir / f"{sha}.v{pdf_tables.PROMPT_VERSION}.custom-reader-model.json"
            p.write_text(json.dumps(valid), encoding="utf-8")
            got = pdf_tables.read_derived(sha, root=root)
            self.assertIsNotNone(got)
            self.assertEqual(got["model"], "custom-reader-model")  # type: ignore[index]

            edited = "<article><body><table-wrap/></body></article>"
            for bad_field, bad_val in (("confirm_version", "2"), ("prompt_version", "999"), ("pdf_sha256", "b" * 64), ("jats", edited)):
                p.write_text(json.dumps({**valid, bad_field: bad_val}), encoding="utf-8")
                self.assertIsNone(pdf_tables.read_derived(sha, root=root), bad_field)

            # The write guard accepts one archive tier. Widening the list has to change this test.
            self.assertEqual(pdf_tables.DERIVED_WRITE_TIERS, frozenset({"t0-public"}))
            # Archive-tier refusal check for non-open or unarchived PDFs.
            objs_dir = root / "data" / "archive" / "objects"
            objs_dir.mkdir(parents=True)
            for idx_b, (tier, vis, lic) in enumerate([
                ("t2-verbatim-nd", "public", "CC-BY-ND-4.0"),
                ("t3-verbatim-nd-nc", "public", "CC-BY-NC-ND-4.0"),
                ("t4-private", "restricted", "All rights reserved"),
                ("t0-public", "public", "All rights reserved"),
                ("t1-public-nc", "public", "CC BY-NC 4.0"),
                ("t0-public", "public", "CC-BY-NC-4.0"),
                ("t0-public", "public", ""),
            ]):
                b_sha = f"{idx_b}" * 64
                (objs_dir / f"{idx_b}.jsonl").write_text(
                    json.dumps({"sha256": b_sha, "archive_tier": tier, "visibility": vis, "observed_licence": lic}) + "\n",
                    encoding="utf-8",
                )
                with self.assertRaises(PermissionError):
                    pdf_tables.build_derived(b"", b_sha, root=root, pages=[])
            with self.assertRaises(PermissionError):
                pdf_tables.build_derived(b"", "9" * 64, root=root, pages=[])
            (objs_dir / "ok.jsonl").write_text(
                json.dumps({"sha256": "c" * 64, "archive_tier": "t0-public", "visibility": "public", "observed_licence": "CC-BY-4.0"}) + "\n",
                encoding="utf-8",
            )
            self.assertIsNotNone(pdf_tables.build_derived(b"", "c" * 64, root=root, pages=[]))


if __name__ == "__main__":
    unittest.main()

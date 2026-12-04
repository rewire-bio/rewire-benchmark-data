import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agent import client, pdf_tables  # noqa: E402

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


if __name__ == "__main__":
    unittest.main()

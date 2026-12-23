"""Value check and receipt hashing in scripts/omics/batch.py, on small synthetic batches."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("batch", ROOT / "scripts/omics/batch.py")
batch = importlib.util.module_from_spec(spec)
spec.loader.exec_module(batch)

XML = """<article><body><table-wrap><label>Table 3</label><table>
<tr><th>Metric</th><th>Method A</th><th>Method B</th></tr>
<tr><td>R<sup>2</sup></td><td>0.79 [0.75, 0.82]</td><td>0.56 [0.51, 0.60]</td></tr>
<tr><td>MUE</td><td>N/A</td><td>0.91</td></tr>
</table></table-wrap></body></article>"""

TEXT = """Table 12: Comparison.
          method   Pearson R   Kendall tau
          Boltz-2     0.66        0.48
          GAT         0.40        0.28
"""


def result(rid, source, printed, locator):
    return {"id": rid, "kind": "result", "source_ids": [source],
            "attributes": {"printed_value": printed, "source_locator": locator}}


class BatchToolTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.xml = self.dir / "a.xml"
        self.xml.write_text(XML)
        self.txt = self.dir / "b.txt"
        self.txt.write_text(TEXT)
        self.folder = self.dir / "batch"
        self.folder.mkdir()

    def write(self, records):
        (self.folder / "batch.jsonl").write_text("".join(json.dumps(r) + "\n" for r in records))

    def statuses(self, records):
        self.write(records)
        batch.check_values(self.folder, {"x": self.xml, "t": self.txt})
        lines = (self.folder / "value-check.tsv").read_text().splitlines()[1:]
        return {line.split("\t")[0]: line.split("\t")[1] for line in lines}

    def test_xml_checks_row_and_column(self):
        got = self.statuses([
            result("ok", "x", "0.56 [0.51, 0.60]", 'Table 3, row "R2", column "Method B"'),
            result("na", "x", "N/A", 'Table 3, row "MUE", column "Method A"'),
            result("swapped", "x", "0.79 [0.75, 0.82]", 'Table 3, row "R2", column "Method B"'),
            result("wrong", "x", "0.57", 'Table 3, row "R2", column "Method B"'),
            result("norow", "x", "0.1", 'Table 3, row "RMSE", column "Method B"'),
            result("notable", "x", "0.1", 'Table 9, row "R2", column "Method B"'),
        ])
        self.assertEqual(got, {"ok": "in_cell", "na": "in_cell", "swapped": "wrong_column",
                               "wrong": "not_in_row", "norow": "row_not_found", "notable": "table_not_found"})

    def test_text_checks_row(self):
        got = self.statuses([
            result("ok", "t", "0.66", 'Table 12, row "Boltz-2", column "Pearson R"'),
            result("wrong", "t", "0.67", 'Table 12, row "Boltz-2", column "Pearson R"'),
            result("prefix", "t", "0.40", 'Table 12, row "Boltz", column "Pearson R"'),
            result("free", "t", "0.66", "Section 3, paragraph 2"),
            result("nosrc", "z", "0.66", 'Table 12, row "Boltz-2"'),
        ])
        self.assertEqual(got, {"ok": "in_cell", "wrong": "not_in_row", "prefix": "row_not_found",
                               "free": "locator_not_parsed", "nosrc": "no_artifact_given"})

    def test_text_layouts_and_overclaims(self):
        # Two-column page with the caption below the rows, a table with a repeated row label,
        # and a row whose value was copied from its neighbouring column.
        self.txt.write_text("""Prose on the left.      Linear   6.2 (1.7)   6.4 (0.9)
more prose               GAT      0.40        0.40
more prose               Table 2: Results.
Table 5: Blocks.
  4    Linear   6.1 (1.1)   6.4 (0.9)
  20   Linear   6.0 (1.0)   6.4 (0.9)
""")
        got = self.statuses([
            result("twocol", "t", "6.2 (1.7)", 'Table 2, row "Linear", column "A"'),
            result("quoted", "t", "6.4 (0.9)", "Appendix Table 2, row 'Linear', column 'B'"),
            result("gat-a", "t", "0.40", 'Table 2, row "GAT", column "A"'),
            result("gat-b", "t", "0.40", 'Table 2, row "GAT", column "B"'),
            result("block-4", "t", "6.4 (0.9)", 'Table 5, block 4, row "Linear", column "B"'),
            result("block-20", "t", "6.4 (0.9)", 'Table 5, block 20, row "Linear", column "B"'),
            result("copy-a", "t", "6.1 (1.1)", 'Table 5, block 4, row "Linear", column "A"'),
            result("copy-b", "t", "6.1 (1.1)", 'Table 5, block 20, row "Linear", column "A"'),
        ])
        self.assertEqual(got, {"twocol": "in_row", "quoted": "in_row", "gat-a": "in_row", "gat-b": "in_row",
                               "block-4": "in_row", "block-20": "in_row",
                               "copy-a": "overclaimed_in_row", "copy-b": "overclaimed_in_row"})

    def test_text_tables_check_the_column(self):
        # A value copied from the neighbouring column is caught; a header with a group label
        # names its sub-columns; a table whose header does not line up falls back to the row.
        self.txt.write_text("""Table 4: Affinity.
                       Pearson R           Kendall tau
          method       test    val         test    val
          Boltz-2      0.66    0.61        0.48    0.44
          GAT          0.40    0.38        0.28    0.27

Table 6: Unaligned.
  method Pearson R Kendall tau
          Boltz-2      0.66        0.48
          GAT          0.40        0.28
""")
        got = self.statuses([
            result("cell", "t", "0.61", 'Table 4, row "Boltz-2", column "Pearson R", sub-column "val"'),
            result("swap", "t", "0.48", 'Table 4, row "Boltz-2", column "Pearson R", sub-column "test"'),
            result("sub", "t", "0.27", 'Table 4, row "GAT", column "Kendall tau", sub-column "val"'),
            result("fallback", "t", "0.48", 'Table 6, row "Boltz-2", column "Pearson R"'),
        ])
        self.assertEqual(got, {"cell": "in_cell", "swap": "wrong_column", "sub": "in_cell", "fallback": "in_row"})

    def test_table_command_prints_columns(self):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            batch.print_table(self.txt, "Table 12")
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0].split("\t")[2:], ["pearson r", "kendall tau"])
        self.assertIn("boltz-2\t0.66\t0.48", lines[1])

    def test_hash_checks_artifacts_and_keeps_receipt_fields(self):
        digest = hashlib.sha256(self.xml.read_bytes()).hexdigest()
        self.write([{"id": "x", "kind": "source", "attributes": {"artifact_sha256": digest}}])
        (self.folder / "review.json").write_text(json.dumps({"method": "kept", "files": {"stale": "0"}}))
        (self.folder / "notes.md").write_text("notes\n")
        receipt, missing = batch.hash_batch(self.folder, {"x": self.xml})
        self.assertEqual(receipt["method"], "kept")
        self.assertEqual(set(receipt["files"]), {"batch.jsonl", "notes.md"})
        self.assertEqual(receipt["source_artifacts"], {"x": digest})
        self.assertIn("reviewer", missing)
        with self.assertRaises(SystemExit):
            batch.hash_batch(self.folder, {"x": self.txt})

    def run_main(self, *argv):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = batch.main([str(a) for a in argv])
        return code, out.getvalue()

    def test_commands_and_their_refusals(self):
        digest = hashlib.sha256(self.xml.read_bytes()).hexdigest()
        self.write([{"id": "x", "kind": "source", "attributes": {"artifact_sha256": digest}},
                    {"id": "note", "kind": "claim"},
                    result("r1", "x", "0.79 [0.75, 0.82]", 'Table 3, row "R2", column "Method A"'),
                    result("r2", "x", None, 'Table 3, row "MUE", column "Method B"'),
                    {**result("r3", "x", "1.35", "Table 3"), "attributes": {"printed_value": "1.35", "derivation": "sum"}}])
        code, printed = self.run_main("check-values", self.folder, f"x={self.xml}")
        counts = json.loads(printed.splitlines()[0])
        self.assertEqual((code, counts), (1, {"in_cell": 1, "skipped_derived": 1, "skipped_no_printed_value": 1}))
        self.assertIn("wrote", printed)
        code, printed = self.run_main("hash", self.folder, f"x={self.xml}")
        self.assertEqual(code, 0)
        self.assertIn("source artifacts", printed.splitlines()[0])
        self.assertIn("review.json still needs: method, reviewer, reviewed_at, scope", printed)
        self.assertEqual(json.loads((self.folder / "review.json").read_text())["schema_version"], "1.0")
        with self.assertRaisesRegex(SystemExit, "no source record with artifact_sha256"):
            self.run_main("hash", self.folder, f"other={self.xml}")
        with self.assertRaisesRegex(SystemExit, "expected <source-id>=<artifact>"):
            self.run_main("hash", self.folder, "no-equals-sign")
        with self.assertRaises(SystemExit):
            self.run_main("unknown", self.folder)

    def test_table_command_on_xml_and_on_labels_it_cannot_find(self):
        code, printed = self.run_main("table", self.xml, "Table 3")
        self.assertEqual(code, 0)
        self.assertEqual(len(printed.splitlines()), 3)
        self.assertIn("0.56 [0.51, 0.60]", printed)
        with self.assertRaisesRegex(SystemExit, "Table 9 not found"):
            self.run_main("table", self.xml, "Table 9")
        with self.assertRaisesRegex(SystemExit, "expected a label like"):
            self.run_main("table", self.xml, "Figure 2")
        with self.assertRaisesRegex(SystemExit, "check values by row only"):
            self.run_main("table", self.txt, "Table 77")
        short = self.dir / "short.txt"
        short.write_text("Table 5: One row.\n          method   Score\n          A        0.5\n")
        with self.assertRaisesRegex(SystemExit, "Table 5: (fewer than two body rows|no table body)"):
            self.run_main("table", short, "Table 5")


BODY = "   A     1.0     2.0     3.0\n   B     3.0     4.0     5.0\n"


def header(*placed):
    """A header line with each text at its character position."""
    line = [" "] * 60
    for start, text in placed:
        line[start : start + len(text)] = text
    return "".join(line).rstrip() + "\n"


class TextTableLayouts(unittest.TestCase):
    """How a table is cut out of a text layer and how its header lines name the columns. The body
    rows above put their three values at characters 9, 17 and 25."""

    def parse(self, text, table="Table 1"):
        parsed, why = batch.parse_text_table(text.splitlines(), table)
        return why if parsed is None else parsed

    def names(self, *header_lines, body=BODY):
        return self.parse("Table 1: Caption.\n" + "".join(header_lines) + body)["names"]

    def test_a_table_that_cannot_be_cut_out_says_why(self):
        prose = "This is a line of ordinary prose words that ends the table here.\n"
        self.assertEqual(self.parse("Table 1: One.\n   A     1.0     2.0\n" + prose), "fewer than two body rows")
        twice = "Table 1: First copy.\n" + BODY + "\n" + prose + "\nTable 1: Second copy.\n" + BODY
        self.assertEqual(self.parse(twice), "more than one table body next to captions for this label")
        clash = "Table 1: Clash.\n   A     1.0         2.0\n   B     3.0  3.5    4.0\n   C     10000000000000  4.0\n"
        self.assertEqual(self.parse(clash), "two cells of line 2 fall in one column")
        self.assertEqual(self.parse("No caption here.\n" + BODY), "no table body found next to the caption")

    def test_a_blank_line_inside_the_body_is_kept_as_an_empty_row_and_not_printed(self):
        import contextlib, io

        text = "Table 1: Gap.\n" + header((9, "al"), (17, "be"), (25, "ga")) + "   A     1.0     2.0     3.0\n\n   B     3.0     4.0     5.0\n"
        self.assertEqual([(len(label), cells) for _, label, cells in self.parse(text)["rows"]][1], (0, {}))
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "layer.txt"
            path.write_text(text)
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                batch.print_table(path, "Table 1")
        self.assertEqual(out.getvalue().splitlines(), ["line\trow\tal\tbe\tga", "3\ta\t1.0\t2.0\t3.0", "5\tb\t3.0\t4.0\t5.0"])

    def test_a_header_names_only_the_columns_it_sits_over(self):
        self.assertEqual(self.names(), [None, None, None], "no header line")
        self.assertEqual(self.names("\n", "\n"), [None, None, None], "blank lines between caption and rows")
        self.assertEqual(self.names(header((9, "al"), (25, "ga"))), [["al"], None, ["ga"]])
        self.assertEqual(self.names(header((9, "al"), (32, "zz"))), [["al"], None, ["zz"]], "four characters off still names it")
        self.assertEqual(self.names(header((9, "al"), (36, "zz"))), [None, None, None], "a chunk over no column unsettles the header")
        self.assertEqual(self.names(header((9, "al"), (17, "be"), (25, "ga")), "\n"), [["al"], ["be"], ["ga"]], "one blank line under the header")
        shifted = "   A        1.0     2.0     3.0\n   B        3.0     4.0     5.0\n"
        between = self.names(header((6, "al"), (17, "be"), (25, "x")), body=shifted)
        self.assertEqual(between, [None, None, None], "a chunk between two columns names neither")

    def test_group_labels_and_unit_marks_join_the_names_below_or_beside_them(self):
        groups = self.names(header((9, "g1"), (25, "g2")), header((9, "al"), (25, "ga")))
        self.assertEqual(groups, [["g1", "al"], None, ["g2", "ga"]])
        wide = "   A     1.0         2.0         3.0\n   B     3.0         4.0         5.0\n"
        marked = self.names(header((9, "alpha (%) beta (%)"), (33, "ga")), body=wide)
        self.assertEqual(marked, [["alpha (%)"], ["beta (%)"], ["ga"]])


if __name__ == "__main__":
    unittest.main()

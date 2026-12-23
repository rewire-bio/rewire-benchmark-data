"""scripts/merge-benchmark-literature-batches.py on a dataset of a few rows."""

import contextlib
import importlib.util
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

SCRIPT = Path(__file__).resolve().parents[1] / "merge-benchmark-literature-batches.py"
spec = importlib.util.spec_from_file_location("merge_literature_batches", SCRIPT)
merge = importlib.util.module_from_spec(spec)
spec.loader.exec_module(merge)

HEADER = "id,paper_id,domain_id,source_url,value"


def paper(pid: str, **extra) -> dict:
    return {"id": pid, "primary_domain": "dna", "source_url": f"https://example.org/{pid}", **extra}


def row(rid: str, pid: str, value: str = "0.9", domain: str = "dna", url: str | None = None) -> str:
    return f"{rid},{pid},{domain},{url or f'https://example.org/{pid}'},{value}"


class Merge(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "batches").mkdir()
        paths = {
            "ROOT": self.root,
            "PAPERS": self.root / "papers.json",
            "RESULTS": self.root / "results.csv",
            "BATCHES": self.root / "batches",
        }
        for name, value in paths.items():
            patch = mock.patch.object(merge, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.main([paper("p1", doi="10.1/A")], [row("r1", "p1")])
        self.batch(1, [paper("p2")], [row("r2", "p2"), row("r3", "p2", "0.5")])

    def main(self, papers: list, rows: list) -> None:
        merge.PAPERS.write_text(json.dumps(papers))
        merge.RESULTS.write_text("\n".join([HEADER, *rows]) + "\n")

    def batch(self, n: int, papers: list, rows: list, header: str = HEADER) -> None:
        (merge.BATCHES / f"batch-{n}-papers.json").write_text(json.dumps(papers))
        (merge.BATCHES / f"batch-{n}-results.csv").write_text("\n".join([header, *rows]) + "\n")

    def run_merge(self) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            merge.main()
        return out.getvalue()

    def refused(self, message: str) -> None:
        before = (merge.PAPERS.read_text(), merge.RESULTS.read_text())
        with self.assertRaisesRegex(ValueError, message):
            self.run_merge()
        self.assertEqual((merge.PAPERS.read_text(), merge.RESULTS.read_text()), before)

    def test_batches_are_added_once_however_often_it_runs(self):
        self.assertEqual(self.run_merge(), "Merged 1 batches: 2 papers, 3 rows\n")
        first = (merge.PAPERS.read_text(), merge.RESULTS.read_text())
        self.assertEqual([p["id"] for p in json.loads(first[0])], ["p1", "p2"])
        self.assertEqual(first[1].splitlines(), [HEADER, row("r1", "p1"), row("r2", "p2"), row("r3", "p2", "0.5")])
        self.assertEqual(self.run_merge(), "Merged 1 batches: 2 papers, 3 rows\n")
        self.assertEqual((merge.PAPERS.read_text(), merge.RESULTS.read_text()), first)
        self.assertEqual(sorted(p.name for p in self.root.iterdir()), ["batches", "papers.json", "results.csv"])

    def test_a_changed_value_under_an_existing_id_is_refused(self):
        self.batch(2, [paper("p1", doi="10.1/A")], [row("r1", "p1", "0.1")])
        self.refused("Conflicting id r1")

    def test_a_main_dataset_with_a_repeated_id_is_refused(self):
        self.main([paper("p1")], [row("r1", "p1"), row("r1", "p1")])
        self.refused("duplicate IDs")

    def test_an_empty_or_ragged_csv_is_refused(self):
        merge.RESULTS.write_text(HEADER + "\n")
        self.refused("Empty result CSV")
        merge.RESULTS.write_text(HEADER + "\n" + row("r1", "p1") + ",extra\n")
        self.refused("Wrong column count")

    def test_there_must_be_batches_each_with_its_csv(self):
        for path in merge.BATCHES.iterdir():
            path.unlink()
        self.refused("No literature batches found")
        (merge.BATCHES / "batch-1-papers.json").write_text("[]")
        self.refused("Missing CSV")

    def test_a_batch_must_match_the_main_columns(self):
        self.batch(1, [paper("p2")], [row("r2", "p2") + ",x"], header=HEADER + ",note")
        self.refused("Schema mismatch")

    def test_a_batch_must_not_repeat_a_paper(self):
        self.batch(1, [paper("p2"), paper("p2")], [row("r2", "p2")])
        self.refused("Duplicate paper ID")

    def test_each_row_must_agree_with_its_paper(self):
        cases = [row("r2", "p9"), row("r2", "p2", domain="rna"), row("r2", "p2", url="https://example.org/other")]
        for bad in cases:
            with self.subTest(bad):
                self.batch(1, [paper("p2")], [bad])
                self.refused("Paper/source mismatch for r2")

    def test_each_paper_must_have_a_row(self):
        self.batch(1, [paper("p2"), paper("p3")], [row("r2", "p2")])
        self.refused("Paper without a result")

    def test_two_papers_must_not_share_a_doi_or_a_source(self):
        self.batch(1, [paper("p2", doi="10.1/a ")], [row("r2", "p2")])
        self.refused("Duplicate DOI 10.1/a: p1 and p2")
        same_source = {**paper("p2"), "source_url": "https://example.org/p1/"}
        self.batch(1, [same_source], [row("r2", "p2", url="https://example.org/p1/")])
        self.refused("Duplicate primary source https://example.org/p1: p1 and p2")


if __name__ == "__main__":
    unittest.main()

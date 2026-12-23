"""The metric heading rules of kb/extract.py on a small hand-made label index."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import extract  # noqa: E402

INDEX = {
    "auroc": ["auroc"],
    "runtime": ["runtime"],
    "accuracy": ["accuracy"],
    "f1": ["f1", "macro-f1"],
    "mcc": ["mcc"],
    "hit rate": ["top-1", "hit-1"],
}
resolve = extract.resolve_metric_heading


class Headings(unittest.TestCase):
    def test_a_label_is_looked_up_once_normalised(self):
        self.assertEqual(extract.lookup_metric_key(INDEX, " AUROC*: "), ("auroc", 1))
        self.assertEqual(
            extract.lookup_metric_key(INDEX, "F1"), ("f1", 1), "the concept whose ID is the label wins a collision"
        )
        self.assertEqual(extract.lookup_metric_key(INDEX, "Hit rate"), (None, 2))
        self.assertEqual(resolve(INDEX, "Hit rate"), (None, 2, None))
        self.assertEqual(extract.lookup_metric_key(INDEX, " .,: "), (None, 0))
        self.assertEqual(extract.lookup_metric_key(INDEX, "unknown"), (None, 0))

    def test_ambiguous_headings_need_context(self):
        self.assertEqual(resolve(INDEX, "ASW"), (None, 2, None))
        self.assertEqual(resolve(INDEX, "PCR"), (None, 0, None))
        self.assertEqual(resolve(INDEX, "PCR", {"scib-asw-batch"}), ("scib-pcr-batch", 1, None))
        self.assertEqual(resolve(INDEX, "PCR", {"auroc"}), (None, 0, None))

    def test_a_dataset_prefix_is_split_off_and_returned(self):
        self.assertEqual(resolve(INDEX, "TCGA_AUROC"), ("auroc", 1, "TCGA"))
        self.assertEqual(
            resolve(INDEX, "rank_AUROC"), (None, 0, None), "a word that changes the metric is not a dataset"
        )
        self.assertEqual(resolve(INDEX, "TCGA_unknown"), (None, 0, None))
        self.assertEqual(resolve(INDEX, "TCGA_12"), (None, 0, None))

    def test_a_unit_bracket_is_dropped_only_where_the_rest_is_a_metric(self):
        self.assertEqual(resolve(INDEX, "Accuracy (%)"), ("accuracy", 1, None))
        self.assertEqual(resolve(INDEX, "Runtime (s)"), ("runtime", 1, None))
        self.assertEqual(resolve(INDEX, "Accuracy (s)"), (None, 0, None), "under another metric (s) is a subset mark")
        self.assertEqual(resolve(INDEX, "Accuracy (%), patient level"), ("accuracy", 1, None))

    def test_an_abbreviation_with_its_meaning_spelled_out_is_resolved(self):
        self.assertEqual(resolve(INDEX, "MCC (the Matthews correlation coefficient value)"), ("mcc", 1, None))
        self.assertEqual(
            resolve(INDEX, "MCC (macro over all four classes)"), (None, 0, None), "a variant word changes the metric"
        )
        self.assertEqual(resolve(INDEX, "XYZ (a score nobody has defined)"), (None, 0, None))


class Vocabulary(unittest.TestCase):
    def test_labels_and_directions_are_read_from_the_scheme_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            vocab = Path(tmp) / "data" / "vocab"
            vocab.mkdir(parents=True)
            (vocab / "metric.ttl").write_text(
                'skos:prefLabel "outside a concept" .\n\n'
                ':auroc a skos:Concept ;\n  skos:prefLabel "AUROC"@en ;\n  skos:altLabel "AUC", "ROC \\"area\\"", "" ;\n'
                "  rb:defaultDirection <https://benchmarks.rewire.it/vocab/direction/higher> .\n\n"
                ':rmse a skos:Concept ;\n  skos:prefLabel "RMSE" ;\n  skos:altLabel "RMSE" ;\n  rb:defaultDirection rb:unknown .\n'
            )
            labels = extract.load_scheme_labels("metric", Path(tmp))
            self.assertEqual(labels, {"auroc": ["auroc"], "auc": ["auroc"], "roc area": ["auroc"], "rmse": ["rmse"]})
            self.assertEqual(extract.load_metric_directions(Path(tmp)), {"auroc": "higher"})
            self.assertGreater(
                len(extract.load_scheme_labels("unit", Path(tmp))),
                3,
                "a scheme the folder lacks is read from the repository",
            )
            with mock.patch.object(extract, "REPO_ROOT", Path(tmp)):
                self.assertEqual(extract.load_scheme_labels("unit", Path(tmp)), {})
                (vocab / "metric.ttl").unlink()
                self.assertEqual(extract.load_metric_directions(Path(tmp)), {})


if __name__ == "__main__":
    unittest.main()

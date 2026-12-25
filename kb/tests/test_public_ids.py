"""Unit tests for the shared public_ids rule in kb/queries.py."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

KB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KB_DIR))

from queries import public_ids  # noqa: E402


def _promoted_batch(result_status: str = "needs_review"):
    rows = [
        ("src-1", "source", "Paper", "source_checked"),
        ("prot-1", "protocol", "Table 1 protocol", "needs_review"),
        ("sub-1", "dataset_subset", "Table 1 subset", "needs_review"),
        ("cfg-1", "configuration", "Model A", "needs_review"),
        ("eval-1", "evaluation", "Model A on Table 1", "needs_review"),
        ("res-1", "result", "Model A AUROC", result_status),
    ]
    sources = [
        ("prot-1", "src-1"),
        ("sub-1", "src-1"),
        ("cfg-1", "src-1"),
        ("eval-1", "src-1"),
        ("res-1", "src-1"),
    ]
    links = [
        ("sub-1", "used_in", "prot-1"),
        ("eval-1", "system", "cfg-1"),
        ("eval-1", "assessment", "prot-1"),
        ("eval-1", "data", "sub-1"),
        ("res-1", "evaluation", "eval-1"),
    ]
    return rows, sources, links


class PublicIdsTests(unittest.TestCase):
    def test_a_dataset_the_pipeline_wrote_is_public_only_with_a_public_evaluation_or_part(self) -> None:
        """Rule R11: a needs_review dataset or benchmark with an `intake-` id is gated like a subset."""
        rows, sources, links = _promoted_batch("source_checked")
        rows += [
            ("intake-dataset-a", "dataset", "Davis", "needs_review"),  # the whole of the evaluated part
            ("intake-benchmark-b", "benchmark", "BindingBench", "needs_review"),  # the whole of that
            ("intake-dataset-c", "dataset", "KIBA", "needs_review"),  # nothing rests on it
            ("intake-subset-d", "dataset_subset", "KIBA fold 1", "needs_review"),  # a part no evaluation uses
            ("dataset-e", "dataset", "ClinVar", "needs_review"),  # written by hand: not gated
            ("intake-benchmark-f", "benchmark", "NewBench", "needs_review"),  # the evaluated part is data used in it
            ("intake-benchmark-g", "benchmark", "OtherBench", "needs_review"),  # only an unused part is
        ]
        links += [
            ("sub-1", "part_of", "intake-dataset-a"),
            ("prot-1", "part_of", "intake-benchmark-b"),
            ("intake-subset-d", "part_of", "intake-dataset-c"),
            ("sub-1", "used_in", "intake-benchmark-f"),
            ("intake-subset-d", "used_in", "intake-benchmark-g"),
        ]
        kept = {"src-1", "prot-1", "sub-1", "cfg-1", "eval-1", "res-1"}
        self.assertEqual(
            public_ids(rows, sources, links), kept | {"intake-dataset-a", "intake-benchmark-b", "dataset-e", "intake-benchmark-f"}
        )
        # an evaluation's own data link supports it as well
        direct = [link if link != ("eval-1", "data", "sub-1") else ("eval-1", "data", "intake-dataset-c") for link in links]
        self.assertIn("intake-dataset-c", public_ids(rows, sources, direct))
        # and when the result is not checked, the chain goes with the evaluation
        rows[5] = ("res-1", "result", "Model A AUROC", "needs_review")
        self.assertEqual(public_ids(rows, sources, links), {"src-1", "dataset-e"})

    def test_a_result_the_pipeline_wrote_is_public_with_what_it_rests_on(self) -> None:
        """Rule R14: the graph and the API hold a needs_review result, and so the needs_review
        evaluation, configuration, protocol and data it rests on. A disputed one stays out."""
        rows, sources, links = _promoted_batch("needs_review")
        everything = {"src-1", "prot-1", "sub-1", "cfg-1", "eval-1", "res-1"}
        self.assertEqual(public_ids(rows, sources, links, unchecked=True), everything)
        rows, sources, links = _promoted_batch("disputed")
        self.assertEqual(public_ids(rows, sources, links, unchecked=True), {"src-1"})
        rows, sources, links = _promoted_batch("source_checked")
        self.assertEqual(public_ids(rows, sources, links, unchecked=True), everything)

    def test_a_batch_of_unchecked_records_changes_nothing_a_board_or_a_judgement_reads(self) -> None:
        """Rule R15: boards, use-case claims, reviewed judgements and discrepancy checks read the
        checked set, which a batch of needs_review records does not change."""
        rows, sources, links = _promoted_batch("source_checked")
        before = public_ids(rows, sources, links)
        more_rows = [
            ("cfg-9", "configuration", "Model B", "needs_review"),
            ("eval-9", "evaluation", "Model B on Table 1", "needs_review"),
            ("res-9", "result", "Model B AUROC", "needs_review"),
            ("intake-dataset-9", "dataset", "NewData", "needs_review"),
        ]
        more_links = [
            ("eval-9", "system", "cfg-9"),
            ("eval-9", "assessment", "prot-1"),
            ("eval-9", "data", "intake-dataset-9"),
            ("res-9", "evaluation", "eval-9"),
        ]
        more_sources = [(r, "src-1") for r, *_ in more_rows]
        after = (rows + more_rows, sources + more_sources, links + more_links)
        self.assertEqual(public_ids(*after), before)
        self.assertEqual(public_ids(*after, unchecked=True), before | {r for r, *_ in more_rows})

    def test_promoted_shaped_batch_is_not_public_until_result_is_checked(self) -> None:
        rows, sources, links = _promoted_batch("needs_review")
        self.assertEqual(public_ids(rows, sources, links), {"src-1"})

        rows_checked, sources, links = _promoted_batch("source_checked")
        self.assertEqual(
            public_ids(rows_checked, sources, links),
            {"src-1", "prot-1", "sub-1", "cfg-1", "eval-1", "res-1"},
        )

    def test_disputed_and_mixed_results_and_other_kinds(self) -> None:
        # A disputed result does not make a needs_review evaluation (or its linked
        # needs_review protocol/subset/configuration) public.
        rows, sources, links = _promoted_batch("disputed")
        self.assertEqual(public_ids(rows, sources, links), {"src-1"})

        # Adding a second source_checked result on the same evaluation makes the
        # evaluation and its linked needs_review records public, leaving the
        # unreviewed result out.
        rows, sources, links = _promoted_batch("needs_review")
        rows.append(("res-2", "result", "Model A AUPRC", "source_checked"))
        sources.append(("res-2", "src-1"))
        links.append(("res-2", "evaluation", "eval-1"))
        self.assertEqual(
            public_ids(rows, sources, links),
            {"src-1", "prot-1", "sub-1", "cfg-1", "eval-1", "res-2"},
        )

        # A needs_review evaluation with a source_checked result whose source is disputed
        # loses its result, so the evaluation and its needs_review targets also drop.
        rows, sources, links = _promoted_batch("source_checked")
        rows.append(("src-bad", "source", "Bad source", "disputed"))
        sources = [("res-1", "src-bad") if rid == "res-1" else (rid, sid) for rid, sid in sources]
        self.assertEqual(public_ids(rows, sources, links), {"src-1"})

    def test_other_kinds_with_needs_review_keep_prior_behaviour(self) -> None:
        rows = [
            ("src-1", "source", "Paper", "source_checked"),
            ("mod-1", "model", "Model X", "needs_review"),
            ("ds-1", "dataset", "Dataset X", "needs_review"),
            ("base-1", "baseline", "Baseline X", "needs_review"),
            ("clm-1", "claim", "Claim X", "needs_review"),
            ("uc-1", "use_case", "Use case X", "needs_review"),
        ]
        sources = [(r, "src-1") for r, *_ in rows if r != "src-1"]
        links = [
            ("base-1", "implemented_by", "mod-1"),
            ("clm-1", "subject", "mod-1"),
        ]
        self.assertEqual(
            public_ids(rows, sources, links),
            {"src-1", "mod-1", "ds-1", "base-1", "clm-1", "uc-1"},
        )


if __name__ == "__main__":
    unittest.main()

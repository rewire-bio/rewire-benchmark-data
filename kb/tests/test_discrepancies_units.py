"""Small rules of kb/discrepancies.py that the real store does not exercise: how values and IRIs
are written, comparisons with nothing to compare, the gap rule's choice of anchor, and the check
that hand-labelled findings stay visible."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import discrepancies as d  # noqa: E402


def comparison(study: str, protocol: str | None, value_a: str, value_b: str) -> d.Comparison:
    return d.Comparison(
        study, protocol, "auroc", "A", "B", Decimal(value_a), Decimal(value_b), True, ("ra",), ("rb",), True
    )


class Kinds:
    kind = {"task": "task", "p1": "protocol", "suite": "benchmark"}


class FakeIndex:
    g = Kinds()
    baselines: set = set()
    order = ["suite", "task"]

    def anchors(self, protocol):
        return set() if protocol is None else {protocol, *self.order}

    def unlinked(self, protocol):
        return protocol == "p-unlinked"


class WritingValues(unittest.TestCase):
    def test_an_iri_is_decoded_and_encoded_like_the_exporter(self):
        self.assertEqual(d.decode_uri("a%41%2Fb%C3%A9%E2%82%AC"), "aA%2Fbé€")
        self.assertEqual(d.iri("x%41 é"), "xA%20%C3%A9")
        for broken in ("%zz", "%FF", "%C3", "%C3%zz"):
            with self.assertRaises(ValueError, msg=broken):
                d.decode_uri(broken)
            self.assertEqual(d.iri(broken), broken.replace("%", "%25"))
        self.assertEqual(d.iri("%C3%28"), "%25C3%2528", "bytes that are not UTF-8 are kept as text")

    def test_numbers_are_written_as_javascript_writes_them(self):
        written = {
            True: "true",
            False: "false",
            2.0: "2",
            0.5: "0.5",
            1e21: "1e+21",
            1.5e-7: "1.5e-7",
            1.5e-5: "0.000015",
            7: "7",
        }
        for value, text in written.items():
            self.assertEqual(d.js_string(value), text)
        decimals = {"abc": None, "1e-3": "0.001", "12e2": "1200", "-0.50": "-0.50", "007.5": "7.5", "5": "5"}
        for text, canonical in decimals.items():
            self.assertEqual(d.canonical_decimal(text), canonical)

    def test_dates_keep_their_day_and_times_read_back_in_one_form(self):
        self.assertEqual(d.exported("2026-12-23", "datetime"), ["2026-12-23"])
        self.assertEqual(d.exported("2026-12-23T10:00:00+00:00", "datetime"), ["2026-12-23T10:00:00+00:00"])
        self.assertEqual(d.exported(["some time in May", None, {"a": 1}], "datetime"), ["some time in May"])

    def test_conditions_given_as_text_are_compared_as_written(self):
        self.assertEqual(d.condition_key("5-fold"), "5-fold")
        self.assertEqual(d.condition_key(None), "")
        self.assertEqual(d.condition_key(["a", 1]), '["a",1]')


class NothingToCompare(unittest.TestCase):
    def test_a_gap_to_a_reference_of_zero_is_unknown(self):
        self.assertIsNone(comparison("s1", "p1", "0", "0.5").relative_gap("A"))
        self.assertAlmostEqual(comparison("s1", "p1", "0.5", "0.6").relative_gap("A"), 0.2)

    def test_no_system_or_protocol_has_no_identity_anchors_or_size(self):
        index = d.Index.__new__(d.Index)
        self.assertIsNone(index.identity(None))
        self.assertEqual(index.anchors(None), set())
        self.assertIsNone(index.size(None))


class GapRule(unittest.TestCase):
    RULES = {"gap_outlier": {"min_studies": 3, "margin": 0.10}}

    def test_a_finding_on_several_anchors_keeps_the_most_specific(self):
        found = [
            comparison("s1", "p1", "0.50", "0.50"),
            comparison("s2", "p1", "0.50", "0.51"),
            comparison("s3", "p1", "0.50", "0.90"),
        ]
        [finding] = d.gap_outliers(found, FakeIndex(), self.RULES)
        self.assertEqual((finding.outlier, finding.anchor), ("s3", "p1"))
        self.assertLess(d.anchor_rank(FakeIndex(), "task"), d.anchor_rank(FakeIndex(), "suite"))

    def test_studies_whose_reference_is_zero_do_not_count_towards_the_minimum(self):
        found = [
            comparison("s1", "p1", "0", "0.50"),
            comparison("s2", "p1", "0.50", "0.51"),
            comparison("s3", "p1", "0.50", "0.90"),
        ]
        self.assertEqual(d.gap_outliers(found, FakeIndex(), self.RULES), [])

    def test_the_scope_of_a_finding_is_read_from_its_protocols(self):
        def finding(mine: str | None, theirs: str | None) -> d.Finding:
            return d.Finding(
                "gap-outlier", "A", "B", "s1", [comparison("s1", mine, "1", "2")], [comparison("s2", theirs, "1", "2")]
            )

        self.assertEqual(d.scope(finding("p1", "p1"), FakeIndex()), ("same-protocol", []))
        self.assertEqual(d.scope(finding("p1", "p2"), FakeIndex()), ("same-task", []))
        apart = FakeIndex()
        apart.order = []
        self.assertEqual(d.scope(finding("p1", "p2"), apart), ("different-task", []))
        self.assertEqual(d.scope(finding("p1", "p-unlinked"), apart), ("unknown", ["p-unlinked"]))
        self.assertEqual(d.scope(finding("p1", None), apart), ("unknown", []))


class LabelledFindings(unittest.TestCase):
    def test_a_labelled_error_must_keep_a_public_finding(self):
        report = [
            {"id": "new-1", "previous_ids": ["old-1"], "resolved": False, "listing": "review"},
            {"id": "kept", "resolved": False, "listing": "public"},
            {"id": "settled", "resolved": True, "listing": "review"},
        ]
        labelled = {
            "findings": [
                {"name": "Moved", "label": "real-error", "ids": ["old-1"]},
                {"name": "Lost", "label": "lead", "ids": ["gone"]},
                {"name": "Fine", "label": "real-error", "ids": ["kept", "settled"]},
                {"name": "Noise", "label": "false-positive", "ids": ["gone"]},
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "labelled-findings.json"
            self.assertEqual(d.labelled_problems(report, path), [])
            path.write_text(json.dumps(labelled))
            problems = d.labelled_problems(report, path)
        self.assertEqual(len(problems), 2)
        self.assertIn("Moved (real-error) is new-1 on the review listing, not public", problems[0])
        self.assertIn("Lost (lead) no longer has a finding", problems[1])


if __name__ == "__main__":
    unittest.main()


def graph(facts: dict, kinds: dict | None = None) -> d.Graph:
    """A graph holding exactly these facts: facts[predicate][subject] is the list of objects."""
    g = d.Graph.__new__(d.Graph)
    g.facts = facts
    g.kind = kinds or {}
    g.public_ids = set()
    return g


OK = sorted(d.CHECKED)[0]


def review_claims(claims: dict[str, dict]) -> dict:
    facts: dict = {"field": {}, "status": {}}
    for claim, values in claims.items():
        facts["field"][claim] = [d.REVIEW_FIELD]
        facts["status"][claim] = [OK]
        for key, value in values.items():
            facts.setdefault(key, {})[claim] = value if isinstance(value, list) else [value]
    return facts


class ReviewClaims(unittest.TestCase):
    def test_claims_that_contradict_each_other_are_reported(self):
        g = graph(review_claims({
            "c0": {"value": "open"},
            "c1": {"discrepancy_id": "T1", "value": "open", "revision": 1, "date": "2026-02-01", "previous_ids": ["old"]},
            "c2": {"discrepancy_id": "T2", "value": "open", "revision": 1, "previous_ids": ["old"]},
            "c3": {"discrepancy_id": "T1", "value": "open", "revision": 1, "date": "2026-02-02"},
            "c4": {"discrepancy_id": "T1", "value": "open", "revision": 2, "date": "2026-01-01"},
            "c5": {"discrepancy_id": "X", "value": "open", "revision": 1, "previous_ids": ["Y"]},
            "c6": {"discrepancy_id": "Y", "value": "open", "revision": 2, "previous_ids": ["X"]},
        }))  # fmt: skip

        class OnlyGraph:
            pass

        index = OnlyGraph()
        index.g = g
        found = d.reviews(index)
        self.assertEqual([c["claim"] for c in found.actions["T1"]], ["c1", "c3", "c4"])
        self.assertEqual(found.previous["T1"], ["old"])
        problems = "\n".join(found.problems)
        self.assertIn("c2: previous ID old is mapped to both T1 and T2", problems)
        self.assertIn("previous_ids form a cycle through", problems)
        self.assertIn("T1: more than one accepted review claim has revision 1", problems)
        self.assertIn("T1: revision 2 is dated 2026-01-01, before revision 1 (2026-02-02)", problems)

    def test_an_open_claim_for_a_finding_that_is_not_derived_is_a_problem(self):
        g = graph(review_claims({"c1": {"discrepancy_id": "discrepancy-gone", "value": "open", "revision": 1}}))
        derived = d.derive(g, {}, d.load_rules())
        self.assertEqual(derived.report, [])
        self.assertEqual(len(derived.problems), 1)
        self.assertIn(
            "review claim(s) c1 name discrepancy-gone, which is not derived and is not settled", derived.problems[0]
        )

    def test_claims_about_other_records_name_no_system(self):
        g = graph(
            {"subject": {"c1": ["a-source", "an-evaluation"]}}, {"a-source": "source", "an-evaluation": "evaluation"}
        )
        index = d.Index(g, {})
        self.assertEqual(d.claimed_systems(index, [{"claim": "c1"}]), [])


class LeftOut(unittest.TestCase):
    def test_disputed_results_and_results_without_a_number_are_not_compared(self):
        facts = {
            "evidence_concerns": {"src": [[5, {"applies_to": ["elsewhere"]}]]},
            "status": {"r-disputed": [d.DISPUTED]},
            "evaluation": {"r-text": ["e1"], "r-disputed": ["e1"]},
            "numeric_value": {"r-text": ["not a number"], "r-disputed": ["0.5"]},
            "source": {"r-text": ["src"], "r-disputed": ["src"]},
            "metric_direction": {"r-text": [d.HIGHER], "r-disputed": [d.HIGHER]},
            "system": {"e1": ["m1"]},
        }
        g = graph(
            facts, {"r-text": "result", "r-disputed": "result", "e1": "evaluation", "m1": "model", "src": "source"}
        )
        index = d.Index(g, {})
        self.assertEqual(index.excluded, {"r-disputed": "disputed"})
        self.assertEqual(d.comparisons(index), [])


DB = Path(__file__).resolve().parents[1] / "build" / "kb.sqlite"


@unittest.skipUnless(DB.exists(), "needs kb/build/kb.sqlite")
class Command(unittest.TestCase):
    def test_the_command_prints_each_problem_and_fails(self):
        import contextlib
        import io
        from unittest import mock

        found = d.Derived([], {"disputed": 0, "concern": 0}, [], ["a claim names nothing"])
        err = io.StringIO()
        with tempfile.TemporaryDirectory() as tmp:
            argv = ["discrepancies.py", "--db", str(DB), "--release", "test", "--out", f"{tmp}/out/discrepancies.json"]
            with mock.patch.object(sys, "argv", argv), mock.patch.object(d, "derive", return_value=found):
                with (
                    contextlib.redirect_stdout(io.StringIO()),
                    contextlib.redirect_stderr(err),
                    self.assertRaises(SystemExit) as stop,
                ):
                    d.main()
            written = json.loads(Path(tmp, "out", "discrepancies.json").read_text())
        self.assertEqual(stop.exception.code, 1)
        self.assertEqual((written["release_id"], written["discrepancies"]), ("test", []))
        self.assertIn("  problem: a claim names nothing", err.getvalue())

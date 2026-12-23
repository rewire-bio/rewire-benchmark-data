"""Branches of kb/queries.py the real store does not reach, on a graph of a few hand-made records:
records without a name, unchecked results, values that are not numbers, a use case nothing serves.
The record tools' refusals and odd inputs run on the real store (skipped without it)."""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from collections import defaultdict
from decimal import Decimal
from pathlib import Path
from unittest import mock

KB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KB_DIR))
import queries  # noqa: E402
from queries import DIRECT, HIGHER, ID, KB, PARENT, PERCENT, Records  # noqa: E402

DB = KB_DIR / "build" / "kb.sqlite"
REPORT = KB_DIR / "build" / "discrepancies.json"
OK = queries.CHECKED[0]


def n(name: str) -> str:
    return ID + name


def graph(
    facts: list[tuple],
    kinds: dict,
    names: dict,
    checked: set,
    served: dict,
    baselines: dict | None = None,
    report: list | None = None,
) -> KB:
    """A KB holding exactly these facts, built the way KB.__init__ builds its indexes."""
    kb = KB.__new__(KB)
    out: dict = defaultdict(lambda: defaultdict(set))
    for s, p, o in facts:
        out[p][n(s)].add(n(o) if p in LINKED else o)
    kb.out = {p: {s: sorted(o, key=str) for s, o in by.items()} for p, by in out.items()}
    kb.inv = {}
    for p in ("subject", "evaluation", "system", "assessment", *PARENT):
        inverse = defaultdict(list)
        for s, objects in kb.out.get(p, {}).items():
            for o in objects:
                inverse[o].append(s)
        kb.inv[p] = {o: sorted(subjects) for o, subjects in inverse.items()}
    kb.kind = {n(k): v for k, v in kinds.items()}
    kb.label = {n(k): v for k, v in names.items()}
    kb.status = {n(k): OK for k in checked}
    kb.within = kb._within()
    kb._release(None)
    kb.served = defaultdict(set, {n(j): {n(e) for e in es} for j, es in served.items()})
    for judgement, evaluations in kb.served.items():
        for evaluation in evaluations:
            kb.served_of[evaluation].add(judgement)
    kb.baselines = defaultdict(set, {n(u): {n(c) for c in cs} for u, cs in (baselines or {}).items()})
    kb.report = report or []
    kb.findings = defaultdict(set)
    return kb


LINKED = {"subject", "evaluation", "system", "assessment", "source", "assessed_by", "companion_of", *PARENT}


def small_graph() -> KB:
    facts = [
        ("j1", "subject", "uc"),
        ("j1", "relevance", DIRECT),
        ("j1", "judgement", True),
        ("j3", "subject", "uc-odd"),
        ("j3", "relevance", DIRECT),
        ("j3", "judgement", True),
        ("j2", "subject", "uc-empty"),
        ("j2", "relevance", DIRECT),
        ("j2", "judgement", True),
        ("uc", "assessed_by", "protocol"),
        ("uc", "assessed_by", "protocol-unnamed"),
        ("c1", "configuration_of", "model"),
        ("c3", "configuration_of", "model"),
        ("claim", "subject", "r1"),
        ("claim", "field", "numeric_value"),
        ("claim", "value", "0.9"),
        ("claim-unnamed", "subject", "r1"),
        ("claim-unnamed", "field", "unit"),
        ("r1", "source", "paper"),
        ("r1", "source", "paper-unnamed"),
        ("r1", "source_locator", "Table 1"),
        ("recipe-unnamed", "run_recipes", "[]"),
    ]
    values = {
        "1": Decimal("0.9"),
        "2": Decimal("0.8"),
        "3": Decimal("0.7"),
        "4": "n/a",
        "5": "about half",
        "6": Decimal("0.6"),
    }
    for i, value in values.items():
        facts += [
            (f"e{i}", "system", f"c{i}"),
            (f"e{i}", "assessment", "protocol"),
            (f"r{i}", "evaluation", f"e{i}"),
            (f"r{i}", "metric", "auroc"),
            (f"r{i}", "numeric_value", value),
            (f"r{i}", "metric_direction", HIGHER),
        ]
    facts += [
        ("r4", "unit", PERCENT),
        ("r-unchecked", "evaluation", "e1"),
        ("r-unchecked", "metric", "auroc"),
        ("r-unchecked", "numeric_value", Decimal("0.1")),
        ("e-unchecked", "system", "c1"),
        ("e-unchecked", "assessment", "protocol"),
        ("r-nothing", "evaluation", "e-nothing"),
    ]
    kinds = {
        "uc": "use_case",
        "uc-empty": "use_case",
        "uc-odd": "use_case",
        "model": "model",
        "paper": "source",
        "paper-unnamed": "source",
        **{f"c{i}": "configuration" for i in values},
        **{f"e{i}": "evaluation" for i in values},
        **{f"r{i}": "result" for i in values},
        "e-nothing": "evaluation",
    }
    names = {
        "uc": "Use case",
        "uc-empty": "Nothing served",
        "uc-odd": "Odd values",
        "c6": "Six",
        "protocol": "Protocol",
        "model": "Model",
        "paper": "Paper",
        "c1": "One",
        "c2": "Two",
        "c4": "Four",
        "c5": "Five",
        "r1": "Result one",
        "claim": "A claim",
    }
    checked = {
        *(f"r{i}" for i in values),
        *(f"e{i}" for i in values),
        "paper",
        "claim",
        "claim-unnamed",
        "paper-unnamed",
    }
    return graph(
        facts,
        kinds,
        names,
        checked,
        {"j1": ["e1", "e2", "e3"], "j3": ["e4", "e5", "e6"], "j2": ["e-nothing"]},
        {"uc": ["c1"]},
    )


class HandMadeGraph(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.kb = small_graph()

    def test_a_ranking_leaves_out_unnamed_systems_and_values_that_are_not_numbers(self):
        rows = self.kb.run("rank_for_use_case", use_case="uc")
        self.assertEqual(
            [(r["rank"], r["name"], r["value"]) for r in rows], [(1, "One", Decimal("0.9")), (2, "Two", Decimal("0.8"))]
        )
        self.assertEqual(
            {(r["tool"], r["relevance"], r["direction"], r["reviewStatus"]) for r in rows}
            - {(n("model"), DIRECT, HIGHER, "source_checked")},
            {(n("c2"), DIRECT, HIGHER, "source_checked")},
        )
        self.assertEqual(
            self.kb.run("rank_for_use_case", use_case="uc-empty"), [], "no checked result, so no metric to rank on"
        )
        self.assertEqual(self.kb.run("contested_results_for_use_case", use_case="uc-empty"), [])
        self.assertEqual(
            self.kb.run("rank_for_use_case", use_case="uc-odd"),
            [],
            "a value that is not a number leaves every rank unknown",
        )

    def test_gaps_count_only_checked_results_and_named_protocols(self):
        rows = self.kb.run("gaps", use_case="uc")
        self.assertEqual({r["protocol"] for r in rows if r["level"] == "protocol"} - {n("protocol")}, set())
        by_level = {r["level"]: r for r in rows if r["gap"] == "no_independent_result"}
        self.assertEqual(
            {(r["evaluations"], r["studies"]) for r in by_level.values()},
            {(3, 2)},
            "the unchecked result is not counted; one result cites two sources",
        )

    def test_results_of_a_model_skip_unnamed_configurations_and_unchecked_records(self):
        rows = self.kb.run("results_for_model", model="model")
        self.assertEqual([(r["name"], r["result"], r["value"]) for r in rows], [("One", n("r1"), Decimal("0.9"))])
        self.assertEqual(self.kb.run("recipe_for", subject="recipe-unnamed"), [])

    def test_provenance_lists_named_sources_reviews_and_claims_of_a_result_only(self):
        self.assertEqual(self.kb.run("provenance", result="model"), [])
        rows = self.kb.run("provenance", result="r1")
        self.assertEqual(
            [(r["step"], r["record"]) for r in rows],
            [("source", n("paper")), ("review", n("r1")), ("claim", n("claim"))],
        )
        self.assertEqual((rows[2]["field"], rows[2]["value"], rows[2]["locator"]), ("numeric_value", "0.9", None))

    def test_identifiers_values_and_dates_are_written_one_way(self):
        self.assertEqual(queries.expand(" <http://example.org/x> "), "http://example.org/x")
        self.assertEqual(queries.canonical_json({"b": [True, None, 1.5], "a": "é"}), '{"a":"é","b":[true,null,1.5]}')
        self.assertEqual(queries.xsd_datetime("yesterday"), "yesterday")
        self.assertEqual(queries.xsd_datetime("2026-12-23T10:00:00.500+00:00"), "2026-12-23T10:00:00.5Z")


@unittest.skipUnless(DB.exists() and REPORT.exists(), "needs kb/build/kb.sqlite and discrepancies.json")
class RecordToolEdges(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = Records(str(DB), discrepancies=str(REPORT))
        cls.findings = json.loads(REPORT.read_text())["discrepancies"]

    def test_names_are_compacted_and_expanded(self):
        self.assertEqual(self.records.compact("http://example.org/has space"), "<http://example.org/has space>")
        self.assertEqual(self.records.full("skos:prefLabel"), "http://www.w3.org/2004/02/skos/core#prefLabel")

    def test_labels_include_the_findings_with_or_without_the_search_index(self):
        fresh = Records(str(DB), discrepancies=str(REPORT))
        labelled = {n(f["id"]): f["label"] for f in self.findings if f.get("label")}
        self.assertTrue(labelled)
        self.assertEqual({k: fresh.public_labels()[k] for k in labelled}, labelled)
        hits = self.records.search("ESM-2", types="model, rb:Model", limit=3)
        self.assertEqual(hits["types"], ["rb:Model", "rb:Model"])
        self.assertTrue(all(h["kind"] == "model" for h in hits["results"]))
        self.assertIs(self.records.public_labels(), self.records.index.labels)
        with self.assertRaisesRegex(ValueError, "at least one letter or digit"):
            self.records.search(" ?! ")

    def test_describe_answers_for_findings_unknown_ids_and_bad_directions(self):
        finding = self.findings[0]
        described = self.records.describe_resource(finding["id"])
        self.assertEqual((described["kind"], described["discrepancy"]["id"]), ("discrepancy", finding["id"]))
        self.assertIs(self.records.describe_resource("no-such-record")["found"], False)
        with self.assertRaisesRegex(ValueError, "direction must be"):
            self.records.describe_resource(finding["id"], direction="sideways")
        system = next(s for f in self.findings for s in f.get("systems") or [])
        roles = self.records.describe_resource(system, direction="out")["discrepancies"]
        self.assertIn("system", {r["role"] for r in roles})

    def test_no_drafts_have_no_duplicates_and_a_checkout_without_git_has_no_commit(self):
        self.assertEqual(self.records.duplicates("[]"), [])
        with mock.patch("subprocess.run", side_effect=OSError("no git")):
            info = self.records.dataset_info()
        self.assertIsNone(info["commit"])

    def test_the_command_warns_when_the_release_file_is_for_another_database(self):
        with tempfile.TemporaryDirectory() as tmp:
            release = Path(tmp) / "use-cases.json"
            release.write_text(
                json.dumps({"mappings": [{"id": "not-here", "lifecycle": "active", "relevance": "direct"}]})
            )
            out, err = io.StringIO(), io.StringIO()
            argv = [
                "queries.py",
                "open_discrepancies",
                "--db",
                str(DB),
                "--discrepancies",
                str(REPORT),
                "--use-cases",
                str(release),
            ]
            with mock.patch.object(sys, "argv", argv), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                queries.main()
        self.assertIn(f"warning: 1 entries of {release} name records this database does not hold", err.getvalue())


if __name__ == "__main__":
    unittest.main()

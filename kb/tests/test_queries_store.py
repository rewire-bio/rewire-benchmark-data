"""The named queries and record tools of kb/queries.py, run on the real store.

Needs kb/build/kb.sqlite and kb/build/discrepancies.json (scripts/ops/python-coverage.sh builds both;
the test is skipped without them). The release file the queries read is made here from the store:
every use case judgement serves the evaluations of the protocol it names. Each query must return
its declared columns, in its declared order, with rows that agree with the store.
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
from decimal import Decimal
from pathlib import Path
from unittest import mock

KB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KB_DIR))
import queries  # noqa: E402
from queries import ID, KB, QUERIES, Records  # noqa: E402

DB = KB_DIR / "build" / "kb.sqlite"
REPORT = KB_DIR / "build" / "discrepancies.json"


def release_file(kb: KB, folder: Path) -> Path:
    """A use-cases.json that serves, for each judgement, the evaluations of the protocol it names."""
    mappings, use_cases = [], {}
    methods = sorted(n[len(ID) :] for n, kind in kb.kind.items() if kind == "method")[:2]
    for judgement in sorted(kb.out["judgement"]):
        protocol = ID + str(kb.first(judgement, "value"))
        evaluations = [e[len(ID) :] for e in kb.subjects("assessment", protocol) if kb.kind.get(e) == "evaluation"]
        mappings.append(
            {"id": judgement[len(ID) :], "lifecycle": "active", "relevance": "direct", "evaluation_ids": evaluations}
        )
        for use_case in kb.objects(judgement, "subject"):
            use_cases[use_case] = {"id": use_case[len(ID) :], "baseline": {"method_ids": methods}}
    mappings += [
        {"id": "retired", "lifecycle": "retired", "relevance": "direct", "evaluation_ids": []},
        {"id": "not-a-judgement", "lifecycle": "active", "relevance": "proxy", "evaluation_ids": []},
        {**mappings[0], "evaluation_ids": ["not-an-evaluation"]},
    ]
    extra = [
        {"id": "not-a-use-case", "baseline": {"method_ids": methods}},
        {"id": next(iter(use_cases.values()))["id"], "baseline": {"method_ids": ["not-a-method"]}},
    ]
    path = folder / "use-cases.json"
    path.write_text(
        json.dumps({"release_id": "test", "mappings": mappings, "use_cases": [*use_cases.values(), *extra]})
    )
    return path


@unittest.skipUnless(DB.exists() and REPORT.exists(), "needs kb/build/kb.sqlite and discrepancies.json")
class NamedQueries(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        bare = KB(str(DB), discrepancies=str(REPORT))
        cls.release = release_file(bare, Path(cls.tmp.name))
        cls.bare = bare
        cls.kb = KB(str(DB), use_cases=str(cls.release), discrepancies=str(REPORT))

    def check(self, name: str, rows: list[dict]) -> list[dict]:
        columns = QUERIES[name]["columns"]
        for row in rows:
            self.assertEqual(set(columns) - set(row), set(), f"{name} misses a declared column")
        return rows

    def use_cases(self) -> list[str]:
        return sorted({u for j in self.kb.served for u in self.kb.objects(j, "subject")})

    def test_the_release_file_is_read_and_entries_for_unknown_records_are_counted(self):
        self.assertEqual(self.kb.release_id, "test")
        self.assertEqual(self.kb.skipped, 4)
        self.assertGreater(len(self.kb.served), 100)
        self.assertTrue(all(self.kb.baselines.values()))
        self.assertEqual(self.bare.served, {})
        self.assertIsNone(self.bare.release_id)

    def test_open_discrepancies_are_unsettled_and_most_severe_first(self):
        rows = self.check("open_discrepancies", self.kb.run("open_discrepancies"))
        settled = {f["id"] for f in self.kb.report if f["review_state"] in queries.SETTLED}
        self.assertTrue(rows)
        self.assertFalse({r["discrepancy"][len(ID) :] for r in rows} & settled)
        ranks = [queries.severity_rank(r["severity"]) for r in rows]
        self.assertEqual(ranks, sorted(ranks))
        severe = self.kb.run("open_discrepancies", severity=rows[0]["severity"])
        self.assertEqual({r["severity"] for r in severe}, {rows[0]["severity"]})
        self.assertLessEqual(len(severe), len(rows))

    def test_a_discrepancy_is_found_from_each_system_it_compares_and_has_a_history(self):
        found = histories = 0
        for finding in self.kb.report[:60]:
            for system in (finding.get("systems") or [])[:1]:
                rows = self.check("discrepancies_for_system", self.kb.run("discrepancies_for_system", system=system))
                found += any(r["discrepancy"] == ID + finding["id"] for r in rows)
            history = self.check("discrepancy_history", self.kb.run("discrepancy_history", discrepancy=finding["id"]))
            revisions = [r["revision"] for r in history]
            self.assertEqual(revisions, sorted(revisions))
            histories += bool(history)
        self.assertGreater(found, 0)
        self.assertGreater(histories, 0)

    def test_every_use_case_ranks_gaps_and_contested_results(self):
        ranked = contested = 0
        for use_case in self.use_cases():
            rows = self.check("rank_for_use_case", self.kb.run("rank_for_use_case", use_case=use_case))
            ranks = [r["rank"] for r in rows]
            self.assertEqual(ranks, sorted(ranks))
            ranked += bool(rows)
            for row in rows:
                self.assertEqual(self.kb.kind[row["result"]], "result")
            found = self.check(
                "contested_results_for_use_case", self.kb.run("contested_results_for_use_case", use_case=use_case)
            )
            contested += bool(found)
        self.assertGreater(ranked, 5)
        self.assertGreater(contested, 0)
        self.assertEqual(self.bare.run("rank_for_use_case", use_case=self.use_cases()[0]), [])

    def test_gaps_are_reported_per_use_case_and_per_protocol(self):
        rows = self.check("gaps", self.kb.run("gaps"))
        self.assertEqual({r["level"] for r in rows}, {"use_case", "protocol"})
        levels = [r["level"] for r in rows]
        self.assertEqual(levels, sorted(levels, reverse=True), "use case rows come before protocol rows")
        for level in ("use_case", "protocol"):
            keys = [(r["useCase"], r["protocol"] or "", r["gap"]) for r in rows if r["level"] == level]
            self.assertEqual(keys, sorted(keys))
        one = rows[0]["useCase"]
        only = self.kb.run("gaps", use_case=one, level="use_case")
        self.assertTrue(only)
        self.assertEqual({(r["useCase"], r["level"]) for r in only}, {(one, "use_case")})
        tiers = {r["depthTier"] for r in rows if r["depthTier"] is not None}
        for tier in sorted(tiers)[:1]:
            self.assertEqual({r["depthTier"] for r in self.kb.run("gaps", tier=str(tier))}, {tier})
        self.assertGreater(len(self.bare.run("gaps")), 0)

    def test_results_recipes_and_provenance_of_served_models(self):
        models = recipes = steps = 0
        for use_case in self.use_cases()[:12]:
            for row in self.kb.run("rank_for_use_case", use_case=use_case)[:2]:
                results = self.check("results_for_model", self.kb.run("results_for_model", model=row["configuration"]))
                self.assertIn(row["result"], {r["result"] for r in results})
                models += 1
                provenance = self.check("provenance", self.kb.run("provenance", result=row["result"]))
                self.assertTrue(provenance)
                self.assertIn("source", {r["step"] for r in provenance})
                self.assertTrue(all(r["record"] in self.kb.kind for r in provenance))
                steps += len(provenance)
                recipes += len(self.check("recipe_for", self.kb.run("recipe_for", subject=row["protocol"])))
        self.assertGreater(models, 5)
        self.assertGreater(steps, models)
        with_recipes = sorted(self.kb.out.get("run_recipes", {}))[:20]
        self.assertTrue(with_recipes)
        for subject in with_recipes:
            recipes += len(self.check("recipe_for", self.kb.run("recipe_for", subject=subject)))
        self.assertGreater(recipes, 0)

    def test_a_query_refuses_unknown_and_missing_parameters(self):
        with self.assertRaisesRegex(ValueError, "unknown parameter"):
            self.kb.run("gaps", colour="red")
        with self.assertRaisesRegex(ValueError, "required for provenance: result"):
            self.kb.run("provenance")


@unittest.skipUnless(DB.exists() and REPORT.exists(), "needs kb/build/kb.sqlite and discrepancies.json")
class RecordTools(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.records = Records(str(DB), discrepancies=str(REPORT))

    def test_dataset_info_counts_the_public_records(self):
        info = self.records.dataset_info()
        self.assertIsInstance(info, dict)
        self.assertGreater(len(json.dumps(info)), 100)

    def test_a_record_found_by_search_can_be_described_in_each_direction(self):
        hits = self.records.search("ESM-2", types=["model"], limit=5)
        self.assertTrue(hits["results"])
        iri = hits["results"][0]["iri"]
        both = self.records.describe_resource(iri)
        self.assertGreater(len(json.dumps(both)), 50)
        for direction in ("out", "in"):
            self.assertIsInstance(self.records.describe_resource(iri, direction=direction, limit=3), dict)
        paged = self.records.search("ESM-2", limit=2, offset=1)
        self.assertLessEqual(len(paged["results"]), 2)
        self.assertEqual(self.records.compact(self.records.full(iri)), self.records.compact(iri))


class SmallPieces(unittest.TestCase):
    def test_identifiers_expand_and_values_serialise(self):
        self.assertEqual(queries.expand("id:model-x"), ID + "model-x")
        self.assertEqual(queries.expand(ID + "model-x"), ID + "model-x")
        self.assertEqual(queries.plain(Decimal("0.5")), 0.5)
        self.assertEqual(queries.plain(Decimal("0.10000000000000000001")), "0.10000000000000000001")
        self.assertEqual(queries.plain("text"), "text")
        self.assertEqual(queries.concat([]), None)
        self.assertLess(queries.severity_rank("high"), queries.severity_rank("low"))

    def test_the_default_release_file_is_the_one_the_manifest_names(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp):
            self.assertIsNone(queries.default_use_cases())
            release = Path("public/omics/releases/r1")
            release.mkdir(parents=True)
            Path("public/omics/manifest.json").write_text(json.dumps({"release_id": "r1"}))
            self.assertIsNone(queries.default_use_cases())
            (release / "use-cases.json").write_text("{}")
            self.assertEqual(queries.default_use_cases(), str(release / "use-cases.json"))


@unittest.skipUnless(DB.exists() and REPORT.exists(), "needs kb/build/kb.sqlite and discrepancies.json")
class CommandLine(unittest.TestCase):
    def run_main(self, *argv: str) -> tuple[str, str]:
        out, err = io.StringIO(), io.StringIO()
        with (
            mock.patch.object(sys, "argv", ["queries.py", *argv]),
            contextlib.redirect_stdout(out),
            contextlib.redirect_stderr(err),
        ):
            queries.main()
        return out.getvalue(), err.getvalue()

    def test_the_queries_and_tools_are_listed(self):
        out, _ = self.run_main("--list")
        for name in [*QUERIES, *queries.TOOLS]:
            self.assertIn(f"{name}: ", out)
        self.assertIn("result (iri, required)", out)

    def test_a_query_prints_json_or_a_table(self):
        common = ("--db", str(DB), "--discrepancies", str(REPORT))
        severity = json.loads(REPORT.read_text())["discrepancies"][0]["severity"]
        out, err = self.run_main("open_discrepancies", *common, "--param", f"severity={severity}")
        rows = json.loads(out)
        self.assertEqual(list(rows[0]), QUERIES["open_discrepancies"]["columns"])
        self.assertIn("warning: no use-cases.json given or found", err)
        self.assertIn(f"{len(rows)} rows; loaded in", err)
        table, _ = self.run_main("open_discrepancies", *common, "--format", "table")
        lines = table.splitlines()
        self.assertEqual(lines[0].split(), QUERIES["open_discrepancies"]["columns"])
        self.assertIn("id:discrepancy-", lines[1])

    def test_a_tool_prints_its_answer_and_bad_names_are_refused(self):
        out, err = self.run_main("search", "--db", str(DB), "--param", "text=ESM-2", "--param", "limit=1")
        self.assertEqual(len(json.loads(out)["results"]), 1)
        self.assertIn("search in ", err)
        for argv in (["no_such_query"], ["search", "--param", "colour=red"]):
            with self.assertRaises(SystemExit):
                self.run_main(*argv)


if __name__ == "__main__":
    unittest.main()

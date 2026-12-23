"""Unit tests for comparison grouping by aggregation and scoring conditions in kb/discrepancies.py
and scripts/kg/contradictions.py (the two derivations must stay identical)."""
from __future__ import annotations

import ast
import json
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "kb"))

import discrepancies  # noqa: E402


class ConditionsAndAggregation(unittest.TestCase):
    def test_parity_between_kb_and_kg_ignored_condition_keys(self):
        tree = ast.parse((ROOT / "scripts" / "kg" / "contradictions.py").read_text("utf-8"))
        kg_keys = None
        for node in tree.body:
            if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "IGNORED_CONDITION_KEYS" for t in node.targets):
                if isinstance(node.value, ast.Call) and node.value.args:
                    kg_keys = frozenset(ast.literal_eval(node.value.args[0]))
        self.assertEqual(discrepancies.IGNORED_CONDITION_KEYS, kg_keys)

    def test_condition_key_normalization(self):
        self.assertEqual(discrepancies.condition_key(None), "")
        self.assertEqual(discrepancies.condition_key({}), "")
        self.assertEqual(discrepancies.condition_key({"participant_id": "425s", "submission": "T1201TS425_1", "tp": 10}), "")
        a = discrepancies.condition_key({"participant_id": "425s", "threshold": "0.5", "round": "CASP16"})
        b = discrepancies.condition_key({"round": "CASP16", "threshold": "0.5", "submission_id": "sub-9", "clashes": 2})
        self.assertEqual(a, b)
        self.assertEqual(a, '{"round":"CASP16","threshold":"0.5"}')
        self.assertEqual(discrepancies.condition_key("held-out chromosomes"), "held-out chromosomes")

    def test_distinct_conditions_and_aggregation_stay_in_separate_groups(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, description TEXT, status TEXT, facets TEXT, attribute_order TEXT, extra TEXT, top_extra TEXT);
            CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra TEXT);
            CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);
            CREATE TABLE source_study (source_id TEXT, study_id TEXT);
        """)
        for table, cols in discrepancies.COLUMNS.items():
            col_names = ["id TEXT PRIMARY KEY"]
            if table == "system":
                col_names += ["parent_id TEXT", "root_id TEXT"]
            elif table == "evaluation":
                col_names += ["origin TEXT", "adaptation TEXT", "system_id TEXT", "assessment_id TEXT"]
            elif table == "source":
                col_names += ["doi TEXT", "url TEXT", "retrieved_at TEXT"]
            elif table == "observation":
                col_names += ["metric TEXT", "direction TEXT", "unit TEXT", "value REAL", "value_text TEXT", "printed_value TEXT",
                              "metric_qualifier TEXT", "aggregation TEXT", "scoring_conditions TEXT", "source_locator TEXT", "evaluation_id TEXT", "study_id TEXT"]
            seen = {c.split()[0] for c in col_names}
            for _, col, sql_t in cols:
                if col not in seen:
                    seen.add(col)
                    col_names.append(f"{col} {sql_t}")
            db.execute(f"CREATE TABLE {table} ({', '.join(col_names)})")

        for rec in [
            ("src-1", "source", "S1", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("m1", "model", "Model 1", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("m2", "model", "Model 2", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("p1", "protocol", "Protocol 1", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("d1", "dataset", "Dataset 1", "d", "source_checked", "{}", "[]", "{}", "{}"),
        ]:
            db.execute("INSERT INTO record VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rec)
        db.execute("INSERT INTO source (id, doi, url, retrieved_at) VALUES ('src-1', '10.1/s1', 'https://example.org/s1', '2026-01-01')")
        db.execute("INSERT INTO source_study VALUES ('src-1', 'doi:10.1/s1')")

        rows = [
            ("e1", "m1", "0.9", "median", {"threshold": 0.5, "participant_id": "a"}),
            ("e2", "m2", "0.7", "median", {"threshold": 0.5, "participant_id": "b"}),
            ("e3", "m1", "0.4", "mean", {"threshold": 0.5, "participant_id": "c"}),
            ("e4", "m2", "0.8", "mean", {"threshold": 0.5, "participant_id": "d"}),
            ("e5", "m1", "0.6", "median", {"threshold": 0.9, "submission": "x"}),
            ("e6", "m2", "0.5", "median", {"threshold": 0.9, "submission": "y"}),
        ]
        for i, (eid, mid, val, agg, cond) in enumerate(rows):
            rid = f"r-{i}"
            db.execute("INSERT INTO record VALUES (?, 'evaluation', ?, 'd', 'source_checked', '{}', '[]', '{}', '{}')", (eid, eid))
            db.execute("INSERT INTO record VALUES (?, 'result', ?, 'd', 'source_checked', '{}', '[]', '{}', '{}')", (rid, rid))
            db.execute("INSERT INTO evaluation (id, origin, system_id, assessment_id) VALUES (?, 'author_reported', ?, 'p1')", (eid, mid))
            db.execute("INSERT INTO link VALUES (?, 0, 'system', ?, NULL)", (eid, mid))
            db.execute("INSERT INTO link VALUES (?, 1, 'assessment', 'p1', NULL)", (eid,))
            db.execute("INSERT INTO link VALUES (?, 2, 'data', 'd1', NULL)", (eid,))
            db.execute("INSERT INTO link VALUES (?, 0, 'evaluation', ?, NULL)", (rid, eid))
            db.execute("INSERT INTO record_source VALUES (?, 0, 'src-1')", (rid,))
            db.execute(
                "INSERT INTO observation (id, metric, direction, unit, value, value_text, aggregation, scoring_conditions, evaluation_id) "
                "VALUES (?, 'auroc', 'higher', 'unitless', ?, ?, ?, ?, ?)",
                (rid, float(val), val, agg, "\x00" + json.dumps(cond), eid),
            )

        g = discrepancies.Graph(db)
        ix = discrepancies.Index(g, {"https://benchmarks.rewire.it/vocab/metric/auroc": discrepancies.HIGHER})
        items = discrepancies.comparisons(ix)
        self.assertEqual(len(items), 3)
        # The same results under the source-defined measure concept are never compared, though each
        # stores a direction.
        self.assertEqual(len(discrepancies.comparisons(discrepancies.Index(discrepancies.Graph(db), {}))), 3)
        db.execute("UPDATE observation SET metric = 'source-defined-measure'")
        self.assertEqual(discrepancies.comparisons(discrepancies.Index(discrepancies.Graph(db), {})), [])
        self.assertEqual(
            {(c.aggregation, c.conditions, float(c.value_a), float(c.value_b)) for c in items},
            {
                ("median", '{"threshold":0.5}', 0.9, 0.7),
                ("mean", '{"threshold":0.5}', 0.4, 0.8),
                ("median", '{"threshold":0.9}', 0.6, 0.5),
            },
        )


class PerTestConfigurationAndSizeParser(unittest.TestCase):
    def _fixture_db(self) -> sqlite3.Connection:
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, description TEXT, status TEXT, facets TEXT, attribute_order TEXT, extra TEXT, top_extra TEXT);
            CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra TEXT);
            CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);
            CREATE TABLE source_study (source_id TEXT, study_id TEXT);
        """)
        for table, cols in discrepancies.COLUMNS.items():
            col_names = ["id TEXT PRIMARY KEY"]
            if table == "system":
                col_names += ["parent_id TEXT", "root_id TEXT"]
            elif table == "evaluation":
                col_names += ["origin TEXT", "adaptation TEXT", "system_id TEXT", "assessment_id TEXT"]
            elif table == "source":
                col_names += ["doi TEXT", "url TEXT", "retrieved_at TEXT"]
            elif table == "observation":
                col_names += ["metric TEXT", "direction TEXT", "unit TEXT", "value REAL", "value_text TEXT", "printed_value TEXT",
                              "metric_qualifier TEXT", "aggregation TEXT", "scoring_conditions TEXT", "source_locator TEXT", "evaluation_id TEXT", "study_id TEXT"]
            seen = {c.split()[0] for c in col_names}
            for _, col, sql_t in cols:
                if col not in seen:
                    seen.add(col)
                    col_names.append(f"{col} {sql_t}")
            db.execute(f"CREATE TABLE {table} ({', '.join(col_names)})")
        return db

    def test_two_configurations_on_two_tasks_in_one_study(self):
        db = self._fixture_db()
        for rec in [
            ("src-1", "source", "S1", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("m-a", "model", "Model A", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("m-b", "model", "Model B", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("cfg-short", "configuration", "Model B short", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("cfg-long", "configuration", "Model B long", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("p-short", "protocol", "Short protocol", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("p-long", "protocol", "Long protocol", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("d-short", "dataset", "Short dataset", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("d-long", "dataset", "Long dataset", "d", "source_checked", "{}", "[]", "{}", "{}"),
        ]:
            db.execute("INSERT INTO record VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rec)
        for sid in ("cfg-short", "cfg-long"):
            db.execute("INSERT INTO system (id) VALUES (?)", (sid,))
            db.execute("INSERT INTO link VALUES (?, 0, 'configuration_of', 'm-b', NULL)", (sid,))
        db.execute("INSERT INTO source (id, doi, url, retrieved_at) VALUES ('src-1', '10.1/s1', 'https://example.org/s1', '2026-01-01')")
        db.execute("INSERT INTO source_study VALUES ('src-1', 'doi:10.1/s1')")

        # Two short-task rows for cfg-short vs m-a, and four long-task rows (two qualifiers) for cfg-long vs m-a.
        rows = [
            ("e1", "m-a", "p-short", "d-short", "s1", "0.70"),
            ("e2", "cfg-short", "p-short", "d-short", "s1", "0.80"),
            ("e3", "m-a", "p-long", "d-long", "s1", "0.90"),
            ("e4", "cfg-long", "p-long", "d-long", "s1", "0.60"),
            ("e5", "cfg-long", "p-long", "d-long", "s2", "0.65"),
            ("e6", "m-a", "p-long", "d-long", "s2", "0.85"),
        ]
        for i, (eid, sys_id, pid, did, qualifier, val) in enumerate(rows):
            rid = f"r-{i}"
            db.execute("INSERT INTO record VALUES (?, 'evaluation', ?, 'd', 'source_checked', '{}', '[]', '{}', '{}')", (eid, eid))
            db.execute("INSERT INTO record VALUES (?, 'result', ?, 'd', 'source_checked', '{}', '[]', '{}', '{}')", (rid, rid))
            db.execute("INSERT INTO evaluation (id, origin, system_id, assessment_id) VALUES (?, 'author_reported', ?, ?)", (eid, sys_id, pid))
            db.execute("INSERT INTO link VALUES (?, 0, 'system', ?, NULL)", (eid, sys_id))
            db.execute("INSERT INTO link VALUES (?, 1, 'assessment', ?, NULL)", (eid, pid))
            db.execute("INSERT INTO link VALUES (?, 2, 'data', ?, NULL)", (eid, did))
            db.execute("INSERT INTO link VALUES (?, 0, 'evaluation', ?, NULL)", (rid, eid))
            db.execute("INSERT INTO record_source VALUES (?, 0, 'src-1')", (rid,))
            db.execute(
                "INSERT INTO observation (id, metric, direction, unit, value, value_text, metric_qualifier, evaluation_id) "
                "VALUES (?, 'auroc', 'higher', 'unitless', ?, ?, ?, ?)",
                (rid, float(val), val, qualifier, eid),
            )

        g = discrepancies.Graph(db)
        ix = discrepancies.Index(g, {"https://benchmarks.rewire.it/vocab/metric/auroc": discrepancies.HIGHER})
        items = sorted(discrepancies.comparisons(ix), key=lambda c: (c.protocol, c.qualifier))
        self.assertEqual(len(items), 3)
        by_protocol = {discrepancies.local(c.protocol): discrepancies.local(c.config_b) for c in items}
        self.assertEqual(by_protocol, {"p-long": "cfg-long", "p-short": "cfg-short"})

    def test_context_length_does_not_win_tie_break_or_parse_as_size(self):
        db = self._fixture_db()
        for rec in [
            ("src-1", "source", "S1", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("m-a", "model", "Model A", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("m-b", "model", "Model B", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("cfg-a-plain", "configuration", "HyenaDNA (eQTL discrimination)", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("cfg-z-context", "configuration", "HyenaDNA-450K, long sequence (eQTL discrimination)", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("cfg-param", "configuration", "HyenaDNA-436K", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("cfg-caduceus", "configuration", "Caduceus-Ph-131K", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("cfg-cells", "configuration", "scGPT 33 million blood cells", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("cfg-species", "configuration", "phyloP-241m.plus.score", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("cfg-token", "configuration", "Arm1 f=0.15 k_sigma=0 [submission 0k3l3k]", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("p1", "protocol", "Protocol 1", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("d1", "dataset", "Dataset 1", "d", "source_checked", "{}", "[]", "{}", "{}"),
        ]:
            db.execute("INSERT INTO record VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rec)
        for sid in ("cfg-a-plain", "cfg-z-context"):
            db.execute("INSERT INTO system (id) VALUES (?)", (sid,))
            db.execute("INSERT INTO link VALUES (?, 0, 'configuration_of', 'm-b', NULL)", (sid,))
        for sid in ("cfg-param", "cfg-caduceus", "cfg-cells", "cfg-species", "cfg-token"):
            db.execute("INSERT INTO system (id) VALUES (?)", (sid,))
        db.execute("INSERT INTO source (id, doi, url, retrieved_at) VALUES ('src-1', '10.1/s1', 'https://example.org/s1', '2026-01-01')")
        db.execute("INSERT INTO source_study VALUES ('src-1', 'doi:10.1/s1')")

        for i, (eid, sys_id, val) in enumerate([
            ("e1", "m-a", "0.70"),
            ("e2", "cfg-a-plain", "0.80"),
            ("e3", "cfg-z-context", "0.60"),
        ]):
            rid = f"r-{i}"
            db.execute("INSERT INTO record VALUES (?, 'evaluation', ?, 'd', 'source_checked', '{}', '[]', '{}', '{}')", (eid, eid))
            db.execute("INSERT INTO record VALUES (?, 'result', ?, 'd', 'source_checked', '{}', '[]', '{}', '{}')", (rid, rid))
            db.execute("INSERT INTO evaluation (id, origin, system_id, assessment_id) VALUES (?, 'author_reported', ?, 'p1')", (eid, sys_id))
            db.execute("INSERT INTO link VALUES (?, 0, 'system', ?, NULL)", (eid, sys_id))
            db.execute("INSERT INTO link VALUES (?, 1, 'assessment', 'p1', NULL)", (eid,))
            db.execute("INSERT INTO link VALUES (?, 2, 'data', 'd1', NULL)", (eid,))
            db.execute("INSERT INTO link VALUES (?, 0, 'evaluation', ?, NULL)", (rid, eid))
            db.execute("INSERT INTO record_source VALUES (?, 0, 'src-1')", (rid,))
            db.execute(
                "INSERT INTO observation (id, metric, direction, unit, value, value_text, evaluation_id) "
                "VALUES (?, 'auroc', 'higher', 'unitless', ?, ?, ?)",
                (rid, float(val), val, eid),
            )

        g = discrepancies.Graph(db)
        ix = discrepancies.Index(g, {"https://benchmarks.rewire.it/vocab/metric/auroc": discrepancies.HIGHER})
        self.assertEqual(ix.size(discrepancies.ID + "cfg-param"), 436000.0)
        for non_param in ("cfg-z-context", "cfg-caduceus", "cfg-cells", "cfg-species", "cfg-token"):
            self.assertIsNone(ix.size(discrepancies.ID + non_param))
        # Without a size the two configurations stay tied candidates. They disagree against m-a
        # (0.80 and 0.60 against 0.70), so the comparison is left out rather than decided by the
        # context length.
        self.assertEqual(discrepancies.comparisons(ix), [])
        self.assertEqual(sum(ix.undecided.values()), 1)

    def _run_tie_break(self, configs: list[tuple[str, str]], rows: list[tuple[str, str, str, str, str]], direction: str = "higher") -> list:
        db = self._fixture_db()
        records = [
            ("src-1", "source", "S1", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("m-a", "model", "Model A", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("m-b", "model", "Model B", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("p1", "protocol", "Protocol 1", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("p2", "protocol", "Protocol 2", "d", "source_checked", "{}", "[]", "{}", "{}"),
            ("d1", "dataset", "Dataset 1", "d", "source_checked", "{}", "[]", "{}", "{}"),
        ]
        for cid, label in configs:
            records.append((cid, "configuration", label, "d", "source_checked", "{}", "[]", "{}", "{}"))
        for rec in records:
            db.execute("INSERT INTO record VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", rec)
        for cid, _ in configs:
            db.execute("INSERT INTO system (id) VALUES (?)", (cid,))
            db.execute("INSERT INTO link VALUES (?, 0, 'configuration_of', 'm-b', NULL)", (cid,))
        db.execute("INSERT INTO source (id, doi, url, retrieved_at) VALUES ('src-1', '10.1/s1', 'https://example.org/s1', '2026-01-01')")
        db.execute("INSERT INTO source_study VALUES ('src-1', 'doi:10.1/s1')")

        for i, (eid, sys_id, pid, qualifier, val) in enumerate(rows):
            rid = f"r-{i}"
            db.execute("INSERT INTO record VALUES (?, 'evaluation', ?, 'd', 'source_checked', '{}', '[]', '{}', '{}')", (eid, eid))
            db.execute("INSERT INTO record VALUES (?, 'result', ?, 'd', 'source_checked', '{}', '[]', '{}', '{}')", (rid, rid))
            db.execute("INSERT INTO evaluation (id, origin, system_id, assessment_id) VALUES (?, 'author_reported', ?, ?)", (eid, sys_id, pid))
            db.execute("INSERT INTO link VALUES (?, 0, 'system', ?, NULL)", (eid, sys_id))
            db.execute("INSERT INTO link VALUES (?, 1, 'assessment', ?, NULL)", (eid, pid))
            db.execute("INSERT INTO link VALUES (?, 2, 'data', 'd1', NULL)", (eid,))
            db.execute("INSERT INTO link VALUES (?, 0, 'evaluation', ?, NULL)", (rid, eid))
            db.execute("INSERT INTO record_source VALUES (?, 0, 'src-1')", (rid,))
            db.execute(
                "INSERT INTO observation (id, metric, direction, unit, value, value_text, metric_qualifier, evaluation_id) "
                "VALUES (?, 'auroc', ?, 'unitless', ?, ?, ?, ?)",
                (rid, direction, float(val), val, qualifier, eid),
            )

        g = discrepancies.Graph(db)
        default_dir = discrepancies.HIGHER if direction == "higher" else discrepancies.LOWER
        ix = discrepancies.Index(g, {"https://benchmarks.rewire.it/vocab/metric/auroc": default_dir})
        return sorted(discrepancies.comparisons(ix), key=lambda c: (c.protocol, c.qualifier))

    def test_tie_break_study_wide_count_beats_size_and_iri(self):
        # Two versions of a tool tie at 1 result on p1, but cadd-1-7 also appears on p2 (3 results study-wide vs 1).
        items = self._run_tie_break(
            [("cadd-1-6", "CADD 1.6 500M"), ("cadd-1-7", "CADD 1.7")],
            [
                ("e1", "m-a", "p1", "q1", "0.70"),
                ("e2", "cadd-1-6", "p1", "q1", "0.95"),
                ("e3", "cadd-1-7", "p1", "q1", "0.80"),
                ("e4", "m-a", "p2", "q1", "0.70"),
                ("e5", "cadd-1-7", "p2", "q1", "0.82"),
                ("e6", "m-a", "p2", "q2", "0.70"),
                ("e7", "cadd-1-7", "p2", "q2", "0.84"),
            ],
        )
        by_protocol = {discrepancies.local(c.protocol): discrepancies.local(c.config_b) for c in items}
        self.assertEqual(by_protocol, {"p1": "cadd-1-7", "p2": "cadd-1-7"})

    def test_tie_break_size_beats_best_value_and_iri(self):
        items = self._run_tie_break(
            [("cfg-a-small", "Model 50M"), ("cfg-z-large", "Model 650M")],
            [
                ("e1", "m-a", "p1", "q1", "0.70"),
                ("e2", "cfg-a-small", "p1", "q1", "0.95"),
                ("e3", "cfg-z-large", "p1", "q1", "0.80"),
            ],
        )
        [item] = items
        self.assertEqual(discrepancies.local(item.config_b), "cfg-z-large")

    def test_candidates_that_agree_give_one_comparison(self):
        for direction, base, v_a, v_b in (("higher", "0.70", "0.75", "0.90"), ("lower", "0.50", "0.40", "0.15")):
            items = self._run_tie_break(
                [("cfg-a", "Model B variant one"), ("cfg-b", "Model B variant two")],
                [
                    ("e1", "m-a", "p1", "q1", base),
                    ("e2", "cfg-a", "p1", "q1", v_a),
                    ("e3", "cfg-b", "p1", "q1", v_b),
                ],
                direction=direction,
            )
            [item] = items
            self.assertFalse(item.single)
            self.assertEqual(discrepancies.local(item.better(0.01)), "m-b")
            self.assertEqual(discrepancies.local(item.config_b), "cfg-a")
            self.assertEqual(sorted(discrepancies.local(r) for r in item.results_b), ["r-1", "r-2"])

    def test_candidates_that_disagree_leave_the_comparison_out(self):
        items = self._run_tie_break(
            [("cfg-a", "Model B variant one"), ("cfg-b", "Model B variant two")],
            [
                ("e1", "m-a", "p1", "q1", "0.70"),
                ("e2", "cfg-a", "p1", "q1", "0.60"),
                ("e3", "cfg-b", "p1", "q1", "0.90"),
            ],
        )
        self.assertEqual(items, [])

    def test_candidates_that_all_tie_give_a_tie(self):
        [item] = self._run_tie_break(
            [("cfg-a", "Model B variant one"), ("cfg-b", "Model B variant two")],
            [
                ("e1", "m-a", "p1", "q1", "0.700"),
                ("e2", "cfg-a", "p1", "q1", "0.701"),
                ("e3", "cfg-b", "p1", "q1", "0.699"),
            ],
        )
        self.assertIsNone(item.better(0.01))

    def test_single_candidate_is_compared_as_before(self):
        [item] = self._run_tie_break(
            [("cfg-a", "Model B variant one")],
            [("e1", "m-a", "p1", "q1", "0.70"), ("e2", "cfg-a", "p1", "q1", "0.60")],
        )
        self.assertTrue(item.single)
        self.assertEqual((float(item.value_a), float(item.value_b)), (0.70, 0.60))
        self.assertEqual(discrepancies.local(item.better(0.01)), "m-a")


def comparison(study: str, value_a: str, value_b: str, single: bool = True) -> "discrepancies.Comparison":
    from decimal import Decimal
    return discrepancies.Comparison(study, "p1", "auroc", "A", "B", Decimal(value_a), Decimal(value_b), True,
                                    ("ra",), ("rb",), True, single=single)


class VariantDependentComparisons(unittest.TestCase):
    RULES = {"tie_tolerance": 0.01, "verdict": {"min_comparisons": 2, "consistency": 0.75}}

    def test_variant_dependent_comparisons_count_against_a_side(self):
        from collections import Counter
        items = [comparison("s1", "0.5", "0.9") for _ in range(6)]
        self.assertEqual(discrepancies.verdicts(items, self.RULES, Counter({("s1", "A", "B"): 13})), {"s1": None})
        self.assertEqual(discrepancies.verdicts(items, self.RULES, Counter({("s1", "A", "B"): 1})), {"s1": "B"})
        self.assertEqual(discrepancies.verdicts(items, self.RULES), {"s1": "B"})

    def test_gap_rule_skips_comparisons_with_several_candidates(self):
        class Kinds:
            kind: dict = {}

        class FakeIndex:
            g = Kinds()
            baselines: set = set()

            def anchors(self, protocol):
                return [protocol]

        rules = {"gap_outlier": {"min_studies": 3, "margin": 0.10}}
        found = [comparison("s1", "0.50", "0.50"), comparison("s2", "0.50", "0.51"), comparison("s3", "0.50", "0.90")]
        [finding] = discrepancies.gap_outliers(found, FakeIndex(), rules)
        self.assertEqual(finding.outlier, "s3")
        found[2] = comparison("s3", "0.50", "0.90", single=False)
        self.assertEqual(discrepancies.gap_outliers(found, FakeIndex(), rules), [])


class PublicRecordsFiltering(unittest.TestCase):
    def test_graph_uses_public_ids_for_needs_review_batches(self) -> None:
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, description TEXT, status TEXT, facets TEXT, attribute_order TEXT, extra TEXT, top_extra TEXT);
            CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra TEXT);
            CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);
            CREATE TABLE source_study (source_id TEXT, study_id TEXT);
        """)
        for table, cols in discrepancies.COLUMNS.items():
            col_names = ["id TEXT PRIMARY KEY"]
            seen = {"id"}
            for _, col, sql_t in cols:
                if col not in seen:
                    seen.add(col)
                    col_names.append(f"{col} {sql_t}")
            db.execute(f"CREATE TABLE {table} ({', '.join(col_names)})")
        for rid, kind, status in [
            ("src-1", "source", "source_checked"),
            ("prot-1", "protocol", "needs_review"),
            ("sub-1", "dataset_subset", "needs_review"),
            ("cfg-1", "configuration", "needs_review"),
            ("eval-1", "evaluation", "needs_review"),
            ("res-1", "result", "needs_review"),
        ]:
            db.execute("INSERT INTO record VALUES (?, ?, ?, 'd', ?, '{}', '[]', '{}', '{}')", (rid, kind, rid, status))
            if rid != "src-1":
                db.execute("INSERT INTO record_source VALUES (?, 0, 'src-1')", (rid,))
        for fid, pos, rel, tid in [
            ("sub-1", 0, "used_in", "prot-1"),
            ("eval-1", 0, "system", "cfg-1"),
            ("eval-1", 1, "assessment", "prot-1"),
            ("eval-1", 2, "data", "sub-1"),
            ("res-1", 0, "evaluation", "eval-1"),
        ]:
            db.execute("INSERT INTO link VALUES (?, ?, ?, ?, NULL)", (fid, pos, rel, tid))

        g = discrepancies.Graph(db)
        self.assertEqual(g.public_ids, {"src-1"})
        db.execute("UPDATE record SET status = 'source_checked' WHERE id = 'res-1'")
        g_checked = discrepancies.Graph(db)
        self.assertEqual(g_checked.public_ids, {"src-1", "prot-1", "sub-1", "cfg-1", "eval-1", "res-1"})


if __name__ == "__main__":
    unittest.main()

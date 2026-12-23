"""Tests for kb/board.py on small synthetic boards. No database is needed, except by the one test
of the command, which is skipped without kb/build/kb.sqlite:
  python3 -m unittest kb/tests/test_board.py

A board's input is a dict of comparison groups, {(study, test, direction): {model: value}}, and the
models' records, {model: {"name", "kind", "status"}}, as read_groups returns them.
"""
from __future__ import annotations

import contextlib
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import board  # noqa: E402


def model(name, kind="model", status="source_checked"):
    return {"name": name, "kind": kind, "status": status}


def groups_from(table):
    """{(study, test): {model: value}} with higher better, as board input."""
    return {(study, test, "higher"): dict(values) for (study, test), values in table.items()}


def ranked(groups, records):
    rows, left_out, counts = board.rank(groups, records)
    return {r["name"]: r for r in rows}, {x["name"]: x for x in left_out}, counts


class Fit(unittest.TestCase):
    def test_winner_is_stronger_and_finite(self):
        strength = board.fit({"s1": {("a", "b"): (1.0, 0.0)}})
        self.assertGreater(strength["a"], strength["b"])
        # The imagined draws keep one win from giving an infinite strength.
        self.assertLess(strength["a"], 10)

    def test_geometric_mean_is_one(self):
        strength = board.fit({"s1": {("a", "b"): (1.0, 0.0), ("b", "c"): (0.7, 0.3)}, "s2": {("a", "c"): (0.4, 0.6)}})
        product = 1.0
        for value in strength.values():
            product *= value
        self.assertAlmostEqual(product, 1.0, places=6)

    def test_draw_gives_equal_strength(self):
        strength = board.fit({"s1": {("a", "b"): (0.5, 0.5)}})
        self.assertAlmostEqual(strength["a"], strength["b"], places=6)

    def test_leaving_out_a_study_drops_its_verdicts(self):
        per_study = {"s1": {("a", "b"): (1.0, 0.0)}, "s2": {("a", "b"): (0.0, 1.0)}}
        self.assertGreater(board.fit(per_study, leave_out="s2")["a"], 1.0)
        self.assertLess(board.fit(per_study, leave_out="s1")["a"], 1.0)


class Verdicts(unittest.TestCase):
    def test_a_study_counts_once_however_many_groups(self):
        groups = groups_from({**{("s1", f"t{i}"): {"a": 2, "b": 1} for i in range(10)}, ("s2", "t"): {"a": 1, "b": 2}})
        per_study, opponents, by_study = board.verdicts(groups)
        self.assertEqual(per_study["s1"][("a", "b")], (1.0, 0.0))
        self.assertEqual(per_study["s2"][("a", "b")], (0.0, 1.0))
        self.assertEqual(by_study["a"], {"s1": 10, "s2": 1})
        strength = board.fit(per_study)
        self.assertAlmostEqual(strength["a"], strength["b"], places=6)

    def test_lower_is_better_and_ties_split(self):
        groups = {("s1", "t1", "lower"): {"a": 1, "b": 2}, ("s1", "t2", "lower"): {"a": 3, "b": 3}}
        per_study, _, _ = board.verdicts(groups)
        self.assertEqual(per_study["s1"][("a", "b")], (0.75, 0.25))


class Studies(unittest.TestCase):
    def test_study_names_sharing_a_part_are_one_study(self):
        groups = groups_from({("x + y", "t1"): {"a": 1, "b": 2}, ("y + z", "t2"): {"a": 1, "c": 2}, ("w", "t3"): {"b": 1, "c": 2}})
        merged = board.merge_studies(groups)
        self.assertEqual(sorted({study for study, _, _ in merged}), ["w", "x + y + z"])

    def test_same_group_in_merged_study_keeps_best_value(self):
        groups = groups_from({("x + y", "t"): {"a": 1}, ("y", "t"): {"a": 3, "b": 2}})
        merged = board.merge_studies(groups)
        self.assertEqual(merged[("x + y", "t", "higher")], {"a": 3, "b": 2})


class Duplicates(unittest.TestCase):
    def test_same_squashed_name_is_one_row(self):
        records = {"m2": model("ESM-2"), "m1": model("esm 2", kind="configuration"), "x": model("ESM-1b")}
        groups = groups_from({("s1", "t"): {"m2": 1, "m1": 3, "x": 2}})
        merged, record_ids = board.merge_duplicates(groups, records)
        self.assertEqual(merged[("s1", "t", "higher")], {"m2": 3, "x": 2})
        self.assertEqual(record_ids["m2"], ["m1", "m2"])

    def test_configurations_alone_are_not_merged_and_excluded_records_stay_apart(self):
        records = {"c1": model("Lookups", kind="configuration"), "c2": model("lookups", kind="configuration"),
                   "m": model("CADD"), "e": model("CADD", status="excluded")}
        groups = groups_from({("s1", "t"): {"c1": 1, "c2": 2, "m": 3, "e": 4}})
        merged, _ = board.merge_duplicates(groups, records)
        self.assertEqual(set(merged[("s1", "t", "higher")]), {"c1", "c2", "m", "e"})


class Rules(unittest.TestCase):
    def three_studies(self, extra=None):
        table = {("s1", "t"): {"a": 3, "b": 2, "c": 1}, ("s2", "t"): {"a": 3, "b": 2, "c": 1}, ("s3", "t"): {"a": 3, "b": 2, "c": 1}}
        table.update(extra or {})
        return groups_from(table)

    def test_consistent_order_gets_single_positions(self):
        rows, _, counts = ranked(self.three_studies(), {m: model(m) for m in "abc"})
        self.assertEqual([rows[m]["positions"] for m in "abc"], [[1, 1], [2, 2], [3, 3]])
        self.assertEqual(counts["ranked"], 3)
        for m in "abc":
            low, high = rows[m]["interval"]
            self.assertLessEqual(low, rows[m]["strength"])
            self.assertLessEqual(rows[m]["strength"], high)

    def test_order_that_one_study_reverses_shares_positions(self):
        groups = groups_from({("s1", "t"): {"a": 2, "b": 1}, ("s2", "t"): {"a": 2, "b": 1}, ("s3", "t"): {"a": 1, "b": 3}})
        rows, _, _ = ranked(groups, {"a": model("a"), "b": model("b")})
        self.assertEqual(rows["a"]["positions"], [1, 2])
        self.assertEqual(rows["b"]["positions"], [1, 2])

    def test_models_with_the_same_verdicts_share_positions(self):
        # m sorts between the twins by name, so a solver that split them by noise would place m between.
        table = {(f"s{i}", "t"): {"a": 3, "z": 3, "m": 2} for i in range(1, 4)}
        rows, _, _ = ranked(groups_from(table), {k: model(k) for k in "amz"})
        self.assertEqual(rows["a"]["positions"], [1, 2])
        self.assertEqual(rows["z"]["positions"], [1, 2])
        self.assertEqual(rows["m"]["positions"], [3, 3])

    def test_order_resting_on_one_bridging_study_is_not_settled(self):
        # s1 is the only study joining {a, x} to {b, y}. Without it, a (two wins) still sorts above
        # b (one win, one loss), but only through the imagined draws, which must not count.
        table = {("s1", "t"): {"a": 3, "b": 1},
                 ("s2", "t"): {"a": 3, "x": 1}, ("s3", "t"): {"a": 3, "x": 1},
                 ("s4", "t"): {"b": 3, "y": 1}, ("s5", "t"): {"b": 1, "y": 3}}
        rows, _, _ = ranked(groups_from(table), {k: model(k) for k in "abxy"})
        # Without s1, {a, x} and {b, y} were never compared, so a above b is not settled.
        self.assertEqual(rows["a"]["positions"][0], 1)
        self.assertEqual(rows["b"]["positions"][0], 1)
        # a above x is supported by two studies and survives every refit.
        self.assertGreater(rows["x"]["positions"][0], 1)

    def test_one_study_model_is_fitted_but_not_ranked(self):
        rows, left_out, counts = ranked(self.three_studies({("s1", "u"): {"a": 1, "solo": 9}}), {m: model(m) for m in ["a", "b", "c", "solo"]})
        self.assertNotIn("solo", rows)
        self.assertEqual(left_out["solo"]["reason"], board.ONE_STUDY)
        self.assertEqual(left_out["solo"]["study_ids"], ["s1"])
        self.assertEqual(counts["one_study"], 1)
        self.assertEqual(rows["a"]["opponents"], 3)

    def test_records_that_are_not_models_are_not_ranked(self):
        records = {"a": model("a"), "b": model("b", kind="method"), "c": model("c", kind="configuration")}
        rows, left_out, counts = ranked(self.three_studies(), records)
        self.assertEqual(sorted(rows), ["a", "b"])
        self.assertEqual(left_out["c"]["reason"], board.NOT_A_MODEL)
        self.assertEqual(counts["not_a_model"], 1)
        records["c"] = model("c", status="excluded")
        rows, left_out, _ = ranked(self.three_studies(), records)
        self.assertEqual(left_out["c"]["reason"], board.NOT_A_MODEL)

    def test_models_never_compared_with_the_main_group_are_not_ranked(self):
        extra = {("s4", "t"): {"x": 2, "y": 1}, ("s5", "t"): {"x": 2, "y": 1}}
        rows, left_out, counts = ranked(self.three_studies(extra), {m: model(m) for m in "abcxy"})
        self.assertEqual(sorted(rows), ["a", "b", "c"])
        self.assertEqual(left_out["x"]["reason"], board.NOT_CONNECTED)
        self.assertEqual(counts["not_connected"], 2)

    def test_fewer_than_two_rows_gives_an_empty_board(self):
        groups = groups_from({("s1", "t"): {"a": 2, "b": 1}, ("s2", "t"): {"a": 2, "c": 1}})
        rows, left_out, counts = ranked(groups, {m: model(m) for m in "abc"})
        self.assertEqual(rows, {})
        self.assertEqual(left_out["a"]["reason"], board.TOO_FEW)
        self.assertEqual(counts["models"], counts["one_study"] + counts["too_few"])
        self.assertIn("No ranking", board.summary(counts))

    def test_basis_flags_a_row_resting_mostly_on_one_study(self):
        groups = self.three_studies({("s1", f"u{i}"): {"a": 2, "b": 1} for i in range(14)})
        rows, _, _ = ranked(groups, {m: model(m) for m in "abc"})
        self.assertEqual(rows["b"]["basis"], "mostly one study")
        self.assertEqual(rows["c"]["basis"], "several studies")
        self.assertEqual(rows["b"]["studies"], {"s1": 16, "s2": 2, "s3": 2})
        self.assertEqual(rows["b"]["comparisons"], 20)

    def test_counts_add_up(self):
        groups = self.three_studies({("s1", "u"): {"a": 1, "solo": 2}, ("s4", "t"): {"x": 2, "y": 1}, ("s5", "t"): {"x": 2, "y": 1}})
        records = {m: model(m) for m in ["a", "b", "c", "solo", "x", "y"]}
        records["c"]["kind"] = "baseline"
        _, _, counts = ranked(groups, records)
        self.assertEqual(counts["models"], sum(counts[k] for k in ("ranked", "one_study", "not_a_model", "not_connected", "too_few")))
        self.assertEqual(counts["studies"], 5)
        self.assertEqual(counts["groups"], 6)

    def test_non_model_component_does_not_displace_ranked_models(self):
        groups = groups_from({
            ("s1", "t1"): {"m1": 3, "m2": 2},
            ("s2", "t2"): {"m1": 4, "m2": 1},
            ("s3", "casp"): {f"c{i}": float(i) for i in range(10)},
        })
        records = {"m1": model("m1"), "m2": model("m2"), **{f"c{i}": model(f"c{i}", kind="configuration") for i in range(10)}}
        rows, _, counts = ranked(groups, records)
        self.assertEqual(counts["ranked"], 2)
        self.assertEqual(list(rows), ["m1", "m2"])



class Conditions(unittest.TestCase):
    def test_structured_conditions_drop_submission_configuration_and_counts(self):
        a = "\x00" + json.dumps({"round": "CASP16", "target": "T1201", "submission": "T1201TS425_1", "participant_id": "425s"})
        b = "\x00" + json.dumps({"target": "T1201", "round": "CASP16", "submission": "T1201TS388_1", "participant_id": "388s"})
        self.assertEqual(board.condition_key(a), board.condition_key(b))
        c = "\x00" + json.dumps({"tp": "23", "fp": "1", "fn": "365", "threshold": "0.5"})
        d = "\x00" + json.dumps({"tp": "0", "fp": "0", "fn": "2003", "threshold": "0.5"})
        self.assertEqual(board.condition_key(c), board.condition_key(d))

    def test_conditions_that_change_the_test_stay_apart(self):
        a = "\x00" + json.dumps({"threshold": "0.01", "submission": "x"})
        b = "\x00" + json.dumps({"threshold": "0.02", "submission": "y"})
        self.assertNotEqual(board.condition_key(a), board.condition_key(b))
        self.assertNotEqual(board.condition_key("\x00" + json.dumps({"adaptation": "fine-tuned"})),
                            board.condition_key("\x00" + json.dumps({"adaptation": "ridge fitting"})))

    def test_plain_or_malformed_conditions_are_compared_as_written(self):
        self.assertEqual(board.condition_key("held-out chromosomes"), "held-out chromosomes")
        self.assertIsNone(board.condition_key(None))
        self.assertEqual(board.condition_key("\x00not json"), "\x00not json")


def store(judgements, rows, metric="auroc"):
    """A minimal kb.sqlite: one use case linked to tests, a judgement per link, and results."""
    db = sqlite3.connect(":memory:")
    db.executescript("""
        CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, status TEXT);
        CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);
        CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra TEXT);
        CREATE TABLE claim (id TEXT PRIMARY KEY, field TEXT, value TEXT, previous_value TEXT, target_id TEXT, relevance TEXT, rationale TEXT, source_locator TEXT);
        CREATE TABLE observation_v (id TEXT, study_id TEXT, assessment_id TEXT, metric TEXT, unit TEXT, metric_qualifier TEXT,
            aggregation TEXT, scoring_conditions TEXT, evaluation_id TEXT, root_id TEXT, root_name TEXT, direction TEXT,
            value REAL, status TEXT, origin TEXT);
    """)
    for i, (test, relevance, status) in enumerate(judgements):
        db.execute("INSERT OR IGNORE INTO record VALUES (?, 'protocol', 'source_checked')", (test,))
        db.execute("INSERT INTO link VALUES ('uc', ?, 'assessed_by', ?, NULL)", (i, test))
        db.execute("INSERT INTO record VALUES (?, 'claim', ?)", (f"j-{test}", status))
        db.execute("INSERT INTO claim VALUES (?, ?, ?, NULL, NULL, ?, NULL, NULL)", (f"j-{test}", f"links:assessed_by:{test}", test, relevance))
        db.execute("INSERT INTO link VALUES (?, 0, 'subject', 'uc', NULL)", (f"j-{test}",))
    for n, (test, study, root, value, conditions) in enumerate(rows):
        db.execute("INSERT OR IGNORE INTO record VALUES (?, 'model', 'source_checked')", (root,))
        db.execute("INSERT OR IGNORE INTO record VALUES (?, 'evaluation', 'source_checked')", (f"e{n}",))
        db.execute("INSERT OR IGNORE INTO record VALUES (?, 'result', 'source_checked')", (f"r{n}",))
        db.execute("INSERT INTO observation_v VALUES (?, ?, ?, ?, NULL, NULL, NULL, ?, ?, ?, ?, 'higher', ?, 'source_checked', 'author_reported')",
                   (f"r{n}", study, test, metric, conditions, f"e{n}", root, root, value))
    return db


class Grades(unittest.TestCase):
    def groups(self, judgements, rows):
        db = store(judgements, rows)
        self.addCleanup(db.close)
        return board.read_groups(db, "uc")[0]

    rows = [("t1", "s1", "a", 0.9, None), ("t1", "s1", "b", 0.8, None),
            ("t2", "s2", "a", 0.7, None), ("t2", "s2", "b", 0.6, None)]

    def test_outside_scope_and_withdrawn_tests_do_not_feed_the_board(self):
        groups = self.groups([("t1", "proxy", "source_checked"), ("t2", "outside_scope", "source_checked")], self.rows)
        self.assertEqual({key[1][0] for key in groups}, {"t1"})
        groups = self.groups([("t1", "direct", "source_checked"), ("t2", "proxy", "excluded")], self.rows)
        self.assertEqual({key[1][0] for key in groups}, {"t1"})

    def test_source_defined_measures_never_feed_a_board_whatever_their_direction_and_status(self):
        judgements = [("t1", "direct", "source_checked"), ("t2", "direct", "source_checked")]
        db = store(judgements, self.rows, metric="source-defined-measure")
        self.addCleanup(db.close)
        self.assertEqual(board.read_groups(db, "uc")[0], {})
        self.assertEqual(board.read_groups(db, "uc", served_evaluations={"e0", "e1", "e2", "e3"})[0], {})
        self.assertEqual(len(self.groups(judgements, self.rows)), 2)

    def test_submissions_with_the_same_conditions_form_one_group(self):
        rows = [("t1", "s1", root, value, "\x00" + json.dumps({"round": "R61", "submission": f"T_{root}"}))
                for root, value in (("a", 0.9), ("b", 0.8), ("c", 0.7))]
        groups = self.groups([("t1", "proxy", "source_checked")], rows)
        self.assertEqual([len(v) for v in groups.values()], [3])


class Groups(unittest.TestCase):
    def test_board_groups_filter_present_slugs_preserving_order(self):
        use_cases = [
            {"slug": "protein-variant-effect-prediction", "board_group": "protein", "board_group_label": "Proteins",
             "board_group_order": 2, "board_order": 1, "short_label": "Protein variant effects"},
            {"slug": "brca1-brca2-germline-interpretation", "board_group": "variant", "board_group_label": "Variant interpretation",
             "board_group_order": 1, "board_order": 2, "short_label": "BRCA1/BRCA2"},
            {"slug": "missense-pp3-bp4-calibrated-evidence", "board_group": "variant", "board_group_label": "Variant interpretation",
             "board_group_order": 1, "board_order": 1, "short_label": "Missense PP3/BP4"},
        ]
        sample = [
            {"use_case": "brca1-brca2-germline-interpretation"},
            {"use_case": "protein-variant-effect-prediction"},
        ]
        groups = board.board_groups(sample, use_cases)
        self.assertEqual([g["id"] for g in groups], ["variant", "protein"])
        self.assertEqual(groups[0]["label"], "Variant interpretation")
        self.assertEqual(groups[0]["use_cases"], [["brca1-brca2-germline-interpretation", "BRCA1/BRCA2"]])
        self.assertEqual(groups[1]["use_cases"], [["protein-variant-effect-prediction", "Protein variant effects"]])

    def test_board_groups_rejects_missing_attributes(self):
        base = {
            "slug": "uc-a", "board_group": "variant", "board_group_label": "Variant interpretation",
            "board_group_order": 0, "board_order": 0, "short_label": "UC A",
        }
        # Zero is a valid order, not missing.
        groups = board.board_groups([{"use_case": "uc-a"}], [base])
        self.assertEqual(groups[0]["use_cases"], [["uc-a", "UC A"]])
        # Missing on a use case without a board is allowed.
        groups = board.board_groups([{"use_case": "uc-a"}], [base, {"slug": "uc-no-board"}])
        self.assertEqual(len(groups), 1)
        for field in ("board_group", "board_group_label", "board_group_order", "board_order", "short_label"):
            bad = dict(base)
            bad[field] = None
            with self.assertRaisesRegex(ValueError, field):
                board.board_groups([{"use_case": "uc-a"}], [bad])

    def test_board_groups_rejects_conflicting_label_or_order(self):
        first = {
            "slug": "uc-a", "board_group": "variant", "board_group_label": "Variant interpretation",
            "board_group_order": 1, "board_order": 1, "short_label": "UC A",
        }
        bad_label = {
            "slug": "uc-b", "board_group": "variant", "board_group_label": "Variants",
            "board_group_order": 1, "board_order": 2, "short_label": "UC B",
        }
        with self.assertRaisesRegex(ValueError, "conflicting labels"):
            board.board_groups([{"use_case": "uc-a"}, {"use_case": "uc-b"}], [first, bad_label])
        bad_order = {
            "slug": "uc-b", "board_group": "variant", "board_group_label": "Variant interpretation",
            "board_group_order": 2, "board_order": 2, "short_label": "UC B",
        }
        with self.assertRaisesRegex(ValueError, "conflicting orders"):
            board.board_groups([{"use_case": "uc-a"}, {"use_case": "uc-b"}], [first, bad_order])


class ServedUseCases(unittest.TestCase):
    def test_withheld_judgement_results_do_not_reach_the_board(self):
        with tempfile.TemporaryDirectory() as tmp:
            db_path = Path(tmp) / "kb.sqlite"
            uc_path = Path(tmp) / "use-cases.json"
            out_with = Path(tmp) / "boards-served.json"
            out_without = Path(tmp) / "boards-own.json"
            db = sqlite3.connect(db_path)
            db.executescript("""
                CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, status TEXT, extra TEXT);
                CREATE TABLE use_case (id TEXT PRIMARY KEY, slug TEXT);
                CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);
                CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra TEXT);
                CREATE TABLE claim (id TEXT PRIMARY KEY, field TEXT, value TEXT, previous_value TEXT, target_id TEXT, relevance TEXT, rationale TEXT, source_locator TEXT);
                CREATE TABLE source (id TEXT PRIMARY KEY, doi TEXT);
                CREATE TABLE source_study (source_id TEXT PRIMARY KEY, study_id TEXT);
                CREATE TABLE observation_v (id TEXT, study_id TEXT, assessment_id TEXT, metric TEXT, unit TEXT, metric_qualifier TEXT,
                    aggregation TEXT, scoring_conditions TEXT, evaluation_id TEXT, root_id TEXT, root_name TEXT, direction TEXT,
                    value REAL, status TEXT, origin TEXT);
            """)
            extra = json.dumps({
                "board_group": "variant", "board_group_label": "Variant interpretation",
                "board_group_order": 1, "board_order": 1, "short_label": "Test UC",
            })
            db.execute("INSERT INTO record VALUES ('uc', 'use_case', 'Test use case', 'source_checked', ?)", (extra,))
            db.execute("INSERT INTO use_case VALUES ('uc', 'test-uc')")
            for i, (test, relevance, status) in enumerate([("t1", "direct", "source_checked"), ("t2", "proxy", "source_checked")]):
                db.execute("INSERT INTO record VALUES (?, 'protocol', ?, 'source_checked', '{}')", (test, test))
                db.execute("INSERT INTO link VALUES ('uc', ?, 'assessed_by', ?, NULL)", (i, test))
                db.execute("INSERT INTO record VALUES (?, 'claim', ?, ?, '{}')", (f"j-{test}", f"j-{test}", status))
                db.execute("INSERT INTO claim VALUES (?, ?, ?, NULL, NULL, ?, NULL, NULL)", (f"j-{test}", f"links:assessed_by:{test}", test, relevance))
                db.execute("INSERT INTO link VALUES (?, 0, 'subject', 'uc', NULL)", (f"j-{test}",))
            for sid, doi in (("src1", "10.1/s1"), ("src2", "10.1/s2")):
                db.execute("INSERT INTO source VALUES (?, ?)", (sid, doi))
                db.execute("INSERT INTO source_study VALUES (?, ?)", (sid, f"doi:{doi}"))
            for mid in ("a", "b", "c"):
                db.execute("INSERT INTO record VALUES (?, 'model', ?, 'source_checked', '{}')", (mid, mid.upper()))
            # t1 (s1): a vs b; e_excluded is on t1 but omitted from served evaluation_ids (e.g. excluded evaluation).
            # t2 (s2): a, b, c; its judgement is marked source_checked in the store, but withheld in use-cases.json.
            obs = [
                ("r0", "doi:10.1/s1", "t1", "e0", "a", "A", 0.9),
                ("r1", "doi:10.1/s1", "t1", "e1", "b", "B", 0.8),
                ("r2", "doi:10.1/s1", "t1", "e_excluded", "c", "C", 0.7),
                ("r3", "doi:10.1/s2", "t2", "e2", "a", "A", 0.9),
                ("r4", "doi:10.1/s2", "t2", "e3", "b", "B", 0.8),
                ("r5", "doi:10.1/s2", "t2", "e4", "c", "C", 0.7),
            ]
            for oid, study, test, eid, root, name, val in obs:
                db.execute("INSERT OR IGNORE INTO record VALUES (?, 'evaluation', ?, 'source_checked', '{}')", (eid, eid))
                db.execute("INSERT OR IGNORE INTO record VALUES (?, 'result', ?, 'source_checked', '{}')", (oid, oid))
                db.execute("INSERT INTO observation_v VALUES (?, ?, ?, 'auroc', NULL, NULL, NULL, NULL, ?, ?, ?, 'higher', ?, 'source_checked', 'author_reported')",
                           (oid, study, test, eid, root, name, val))
            db.commit()
            db.close()

            uc_path.write_text(json.dumps({
                "schema_version": "1.0",
                "release_id": "2026-12-01-aaaaaaaaaaaa",
                "input_sha256": "0" * 64,
                "use_cases": [{"id": "uc", "slug": "test-uc"}],
                "mappings": [
                    {"id": "j-t1", "use_case_id": "uc", "lifecycle": "active", "relevance": "direct",
                     "protocol_id": "t1", "evaluation_ids": ["e0", "e1"]},
                    {"id": "j-t2", "use_case_id": "uc", "lifecycle": "needs_review", "relevance": "proxy",
                     "protocol_id": "t2", "evaluation_ids": ["e2", "e3", "e4"],
                     "reason": "Withheld: pinned evidence changed since review."},
                ],
            }))

            old_argv = sys.argv
            try:
                sys.argv = ["board.py", "--db", str(db_path), "--use-cases", str(uc_path), "--out", str(out_with)]
                buf_with = io.StringIO()
                with redirect_stdout(buf_with):
                    board.main()

                sys.argv = ["board.py", "--db", str(db_path), "--out", str(out_without)]
                buf_without = io.StringIO()
                with redirect_stdout(buf_without):
                    board.main()
            finally:
                sys.argv = old_argv

            self.assertIn("own judgement rule", buf_without.getvalue())
            self.assertNotIn("own judgement rule", buf_with.getvalue())

            own_board = json.loads(out_without.read_text())["boards"][0]
            self.assertEqual([r["model_id"] for r in own_board["rows"]], ["a", "b", "c"])

            served_data = json.loads(out_with.read_text())
            served_board = served_data["boards"][0]
            self.assertEqual(served_board["rows"], [])
            self.assertEqual(served_board["counts"]["studies"], 1)
            self.assertEqual(served_board["counts"]["models"], 2)
            self.assertEqual({x["model_id"] for x in served_board["not_ranked"]}, {"a", "b"})
            self.assertEqual(served_data["groups"], [{"id": "variant", "label": "Variant interpretation", "use_cases": [["test-uc", "Test UC"]]}])

    def test_needs_review_result_on_served_evaluation_does_not_reach_the_board(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, status TEXT, extra TEXT);
            CREATE TABLE use_case (id TEXT PRIMARY KEY, slug TEXT);
            CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);
            CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra TEXT);
            CREATE TABLE claim (id TEXT PRIMARY KEY, field TEXT, value TEXT, previous_value TEXT, target_id TEXT, relevance TEXT, rationale TEXT, source_locator TEXT);
            CREATE TABLE observation_v (id TEXT, study_id TEXT, assessment_id TEXT, metric TEXT, unit TEXT, metric_qualifier TEXT,
                aggregation TEXT, scoring_conditions TEXT, evaluation_id TEXT, root_id TEXT, root_name TEXT, direction TEXT,
                value REAL, status TEXT, origin TEXT);
        """)
        db.execute("INSERT INTO record VALUES ('t1', 'protocol', 'T1', 'source_checked', '{}')")
        for mid in ("a", "b", "c"):
            db.execute("INSERT INTO record VALUES (?, 'model', ?, 'source_checked', '{}')", (mid, mid.upper()))
        obs = [
            ("r0", "doi:10.1/s1", "t1", "e0", "a", "A", 0.9, "source_checked"),
            ("r1", "doi:10.1/s1", "t1", "e1", "b", "B", 0.8, "reproduced"),
            ("r2", "doi:10.1/s1", "t1", "e2", "c", "C", 0.7, "needs_review"),
        ]
        for oid, study, test, eid, root, name, val, status in obs:
            db.execute("INSERT INTO record VALUES (?, 'evaluation', ?, 'source_checked', '{}')", (eid, eid))
            db.execute("INSERT INTO record VALUES (?, 'result', ?, ?, '{}')", (oid, oid, status))
            db.execute("INSERT INTO observation_v VALUES (?, ?, ?, 'auroc', NULL, NULL, NULL, NULL, ?, ?, ?, 'higher', ?, ?, 'author_reported')",
                       (oid, study, test, eid, root, name, val, status))
        groups, records = board.read_groups(db, "uc", served_evaluations={"e0", "e1", "e2"})
        self.assertEqual(set(records), {"a", "b"})
        self.assertEqual(groups[("doi:10.1/s1", ("t1", "auroc", None, None, None, None, None), "higher")], {"a": 0.9, "b": 0.8})

    def test_served_sql_status_filter_excludes_non_checked_results_when_public(self) -> None:
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, status TEXT, extra TEXT);
            CREATE TABLE use_case (id TEXT PRIMARY KEY, slug TEXT);
            CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);
            CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra TEXT);
            CREATE TABLE claim (id TEXT PRIMARY KEY, field TEXT, value TEXT, previous_value TEXT, target_id TEXT, relevance TEXT, rationale TEXT, source_locator TEXT);
            CREATE TABLE observation_v (id TEXT, study_id TEXT, assessment_id TEXT, metric TEXT, unit TEXT, metric_qualifier TEXT,
                aggregation TEXT, scoring_conditions TEXT, evaluation_id TEXT, root_id TEXT, root_name TEXT, direction TEXT,
                value REAL, status TEXT, origin TEXT);
        """)
        for mid in ("a", "b", "c", "d"):
            db.execute("INSERT INTO record VALUES (?, 'model', ?, 'source_checked', '{}')", (mid, mid.upper()))
        obs = [
            ("r0", "doi:10.1/s1", "t1", "e0", "a", "A", 0.9, "source_checked"),
            ("r1", "doi:10.1/s1", "t1", "e1", "b", "B", 0.8, "reproduced"),
            ("r2", "doi:10.1/s1", "t1", "e2", "c", "C", 0.7, "needs_review"),
            ("r3", "doi:10.1/s1", "t1", "e3", "d", "D", 0.6, "superseded"),
        ]
        for oid, study, test, eid, root, name, val, status in obs:
            db.execute("INSERT INTO observation_v VALUES (?, ?, ?, 'auroc', NULL, NULL, NULL, NULL, ?, ?, ?, 'higher', ?, ?, 'author_reported')",
                       (oid, study, test, eid, root, name, val, status))
        # Pass every ID as public so only SERVED_QUERY's SQL status filter removes r2 and r3.
        all_ids = {"t1", "a", "b", "c", "d", "e0", "e1", "e2", "r0", "r1", "r2", "r3", "e3"}
        groups, records = board.read_groups(db, "uc", served_evaluations={"e0", "e1", "e2", "e3"}, public=all_ids)
        self.assertEqual(set(records), {"a", "b"})
        self.assertEqual(groups[("doi:10.1/s1", ("t1", "auroc", None, None, None, None, None), "higher")], {"a": 0.9, "b": 0.8})

    def test_read_use_cases_keeps_excluded_only_when_requested(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, status TEXT, extra TEXT);
            CREATE TABLE use_case (id TEXT PRIMARY KEY, slug TEXT);
            CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);
            CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra TEXT);
        """)
        db.execute("INSERT INTO record VALUES ('uc1', 'use_case', 'Active UC', 'source_checked', '{}')")
        db.execute("INSERT INTO use_case VALUES ('uc1', 'active-uc')")
        db.execute("INSERT INTO record VALUES ('uc2', 'use_case', 'Excluded UC', 'excluded', '{}')")
        db.execute("INSERT INTO use_case VALUES ('uc2', 'excluded-uc')")
        self.assertEqual([u["slug"] for u in board.read_use_cases(db)], ["active-uc"])
        self.assertEqual([u["slug"] for u in board.read_use_cases(db, include_excluded=True)], ["active-uc", "excluded-uc"])

    def test_board_filters_needs_review_batches_with_public_ids(self) -> None:
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, status TEXT, extra TEXT);
            CREATE TABLE use_case (id TEXT PRIMARY KEY, slug TEXT);
            CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);
            CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra TEXT);
            CREATE TABLE claim (id TEXT PRIMARY KEY, field TEXT, value TEXT, previous_value TEXT, target_id TEXT, relevance TEXT, rationale TEXT, source_locator TEXT);
            CREATE TABLE observation_v (id TEXT, study_id TEXT, assessment_id TEXT, metric TEXT, unit TEXT, metric_qualifier TEXT,
                aggregation TEXT, scoring_conditions TEXT, evaluation_id TEXT, root_id TEXT, root_name TEXT, direction TEXT,
                value REAL, status TEXT, origin TEXT);
        """)
        for rid, kind, status in [
            ("src-1", "source", "source_checked"),
            ("uc", "use_case", "source_checked"),
            ("prot-1", "protocol", "needs_review"),
            ("cfg-a", "configuration", "needs_review"),
            ("cfg-b", "configuration", "needs_review"),
            ("eval-a", "evaluation", "needs_review"),
            ("eval-b", "evaluation", "needs_review"),
            ("res-a", "result", "needs_review"),
            ("res-b", "result", "needs_review"),
            ("j-prot-1", "claim", "source_checked"),
        ]:
            db.execute("INSERT INTO record VALUES (?, ?, ?, ?, '{}')", (rid, kind, rid, status))
            if rid != "src-1":
                db.execute("INSERT INTO record_source VALUES (?, 0, 'src-1')", (rid,))
        db.execute("INSERT INTO use_case VALUES ('uc', 'test-uc')")
        db.execute("INSERT INTO link VALUES ('uc', 0, 'assessed_by', 'prot-1', NULL)")
        db.execute("INSERT INTO claim VALUES ('j-prot-1', 'links:assessed_by:prot-1', 'prot-1', NULL, NULL, 'direct', NULL, NULL)")
        db.execute("INSERT INTO link VALUES ('j-prot-1', 0, 'subject', 'uc', NULL)")
        for fid, sid, rid in (("eval-a", "cfg-a", "res-a"), ("eval-b", "cfg-b", "res-b")):
            db.execute("INSERT INTO link VALUES (?, 0, 'system', ?, NULL)", (fid, sid))
            db.execute("INSERT INTO link VALUES (?, 1, 'assessment', 'prot-1', NULL)", (fid,))
            db.execute("INSERT INTO link VALUES (?, 0, 'evaluation', ?, NULL)", (rid, fid))
            db.execute(
                "INSERT INTO observation_v VALUES (?, 'doi:10.1/s1', 'prot-1', 'auroc', NULL, NULL, NULL, NULL, ?, ?, ?, 'higher', 0.8, 'needs_review', 'author_reported')",
                (rid, fid, sid, sid),
            )
        groups, records = board.read_groups(db, "uc")
        self.assertEqual((groups, records), ({}, {}))
        served_groups, served_records = board.read_groups(db, "uc", served_evaluations={"eval-a", "eval-b"})
        self.assertEqual((served_groups, served_records), ({}, {}))

    def test_db_public_ids_raises_naming_missing_table(self) -> None:
        schemas = {
            "record": "CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, status TEXT);",
            "record_source": "CREATE TABLE record_source (record_id TEXT, position INTEGER, source_id TEXT);",
            "link": "CREATE TABLE link (from_id TEXT, position INTEGER, relation TEXT, to_id TEXT, extra TEXT);",
        }
        for missing in ("record", "record_source", "link"):
            db = sqlite3.connect(":memory:")
            self.addCleanup(db.close)
            for name, ddl in schemas.items():
                if name != missing:
                    db.execute(ddl)
            with self.assertRaisesRegex(ValueError, missing):
                board.db_public_ids(db)


class Edges(unittest.TestCase):
    def test_nothing_to_compare_gives_nothing(self):
        self.assertEqual(board.condition_key("\x00[1, 2]"), "\x00[1, 2]")
        self.assertEqual(board.read_groups(None, "uc", served_evaluations=set(), public=set()), ({}, {}))
        self.assertEqual(board.fit({}), {})

    def test_a_group_takes_its_label_and_order_from_whichever_use_case_states_them(self):
        full = {"board_group": "g", "board_group_label": "Group", "board_group_order": 2, "board_order": 1, "short_label": "A"}
        use_cases = [{"slug": "no-board", "board_group": "g"}, {"slug": "a", **full}, {"slug": "b", **full, "board_order": 0, "short_label": "B"}]
        groups = board.board_groups([{"use_case": "a"}, {"use_case": "b"}], use_cases)
        self.assertEqual(groups, [{"id": "g", "label": "Group", "use_cases": [["b", "B"], ["a", "A"]]}])
        for change, message in (({"board_group_label": "Other"}, "conflicting labels"), ({"board_group_order": 3}, "conflicting orders")):
            with self.assertRaisesRegex(ValueError, message):
                board.board_groups([{"use_case": "a"}], [*use_cases, {"slug": "c", **full, **change}])

    def test_use_cases_that_are_not_public_are_left_out(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.executescript("""
            CREATE TABLE record (id TEXT PRIMARY KEY, kind TEXT, name TEXT, status TEXT, extra TEXT);
            CREATE TABLE use_case (id TEXT PRIMARY KEY, slug TEXT);
            INSERT INTO record VALUES ('u1', 'use_case', 'Shown', 'source_checked', '{"short_label": "S"}'), ('u2', 'use_case', 'Hidden', 'needs_review', NULL);
            INSERT INTO use_case VALUES ('u1', 'shown'), ('u2', 'hidden');
        """)
        self.assertEqual([(u["slug"], u["short_label"]) for u in board.read_use_cases(db, public={"u1"})], [("shown", "S")])
        self.assertEqual([u["slug"] for u in board.read_use_cases(db, include_excluded=True)], ["hidden", "shown"])


class Command(unittest.TestCase):
    DB = os.path.join(os.path.dirname(__file__), "..", "build", "kb.sqlite")

    def run_main(self, *argv):
        out = io.StringIO()
        with mock.patch.object(sys, "argv", ["board.py", *argv]), contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            board.main()
        return out.getvalue()

    def test_arguments_that_disagree_are_refused(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest, use_cases = os.path.join(tmp, "manifest.json"), os.path.join(tmp, "use-cases.json")
            with open(manifest, "w") as handle:
                json.dump({"release_id": "r1", "released_at": "2026-12-23T00:00:00Z"}, handle)
            with open(use_cases, "w") as handle:
                json.dump({"release_id": "r2", "mappings": []}, handle)
            for argv in (["--use-case", "x", "--manifest", manifest], ["--manifest", manifest, "--use-cases", use_cases]):
                with self.assertRaises(SystemExit):
                    self.run_main(*argv)

    @unittest.skipUnless(os.path.exists(DB), "needs kb/build/kb.sqlite")
    def test_one_use_case_is_printed_row_by_row(self):
        db = sqlite3.connect(self.DB)
        self.addCleanup(db.close)
        most_tests = "SELECT u.slug FROM use_case u JOIN link l ON l.from_id = u.id AND l.relation = 'assessed_by' GROUP BY u.slug ORDER BY count(*) DESC"
        with tempfile.TemporaryDirectory() as tmp:
            out = os.path.join(tmp, "boards.json")
            for (slug,) in db.execute(most_tests).fetchmany(5):
                printed = self.run_main("--db", self.DB, "--out", out, "--use-case", slug)
                with open(out) as handle:
                    written = json.load(handle)["boards"]
                if written[0]["rows"]:
                    break
        self.assertEqual([b["use_case"] for b in written], [slug])
        rows = written[0]["rows"]
        lines = printed.splitlines()
        self.assertEqual(len(lines), 2 + len(rows))
        self.assertIn(rows[0]["name"][:40], lines[2])


if __name__ == "__main__":
    unittest.main()

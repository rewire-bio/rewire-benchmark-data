"""The less travelled paths of kb/serving.py: empty inputs, refusals and optional release files."""

from __future__ import annotations

import contextlib
import io
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import serving  # noqa: E402
from test_serving import _build_temp_kb, _mini_store, _read_gz_json, _write_release_fixtures  # noqa: E402

RELEASE = "2026-12-02-abc123def456"


def record(rid: str, kind: str, **fields) -> dict:
    return {
        "id": rid,
        "kind": kind,
        "name": rid,
        "description": f"{rid}.",
        "status": "source_checked",
        "facets": {"areas": ["genomics"]},
        "source_ids": ["src-main"],
        "links": [],
        "attributes": {},
        **fields,
    }


class SmallHelpers(unittest.TestCase):
    def test_values_outside_the_plain_json_types(self):
        self.assertEqual(serving.js_dumps((1, 2)), "[1,2]")
        self.assertEqual(serving._canonical_json_sort({"b": None, "a": [1]}), '{"a":[1],"b":null}')
        self.assertEqual(serving._use_case_hash([{"b": 1, "a": 2}]), serving._use_case_hash([{"a": 2, "b": 1}]))
        self.assertEqual(serving._b64url("a?"), "YT8")

    def test_a_missing_source_has_no_concerns(self):
        self.assertEqual(serving._concern_entries(None), [])
        self.assertFalse(serving.source_wide_concern(None))

    def test_discrepancy_text_lists(self):
        self.assertEqual(serving._disc_texts(["a", 1]), ["a", "1"])
        self.assertEqual(serving._disc_texts("a"), ["a"])
        self.assertEqual(serving._disc_texts(None), [])

    def test_a_mechanistic_protocol_gets_the_mechanistic_baseline_rule(self):
        rule = serving._candidate_rule({"name": "PEtab fit", "description": "Mechanistic model benchmark."})
        self.assertNotEqual(rule, serving._candidate_rule({"name": "Zero-shot", "description": "x"}))
        self.assertEqual(len(rule), 2)

    def test_discrepancy_actions_come_from_the_list_or_from_the_review_claim(self):
        base = {"id": "d", "severity": "low", "state": "explained"}
        listed = {
            **base,
            "actions": [{"revision": 2, "action": "b"}, {"revision": 1, "action": "a", "date": "2026-12-01"}],
        }
        claimed = {**base, "id": "e", "review_claim": "clm-1", "resolution": {"rationale": "Checked."}}
        items = {
            d["id"]: d
            for d in serving.normalise_discrepancies(
                {"release_id": RELEASE, "discrepancies": [listed, claimed, {**base, "id": "f"}]}
            )["discrepancies"]
        }
        self.assertEqual(items["f"]["actions"], [])
        self.assertEqual([a["action"] for a in items["d"]["actions"]], ["a", "b"])
        self.assertEqual(items["d"]["actions"][0]["state"], "explained")
        self.assertEqual([(a["claim_id"], a["rationale"]) for a in items["e"]["actions"]], [("clm-1", "Checked.")])


class EngineOnUnknownRecords(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        records = _mini_store()
        cls.engine = serving.CatalogueEngine(records, {r["id"]: r for r in records}, RELEASE)

    def test_nothing_is_linked_to_nothing(self):
        self.assertEqual(self.engine.linked(None, "system"), [])
        self.assertEqual(self.engine.sources_for(None), [])
        self.assertEqual(self.engine.comparisons("absent"), [])

    def test_an_unknown_record_is_its_own_only_relative(self):
        self.assertEqual(self.engine.ancestors("absent"), {"absent"})
        self.assertEqual(self.engine.identity_members("absent"), {"absent"})
        configuration = self.engine.by_id["cfg-alpha"]
        self.assertFalse(self.engine.verified_association(configuration, {"relation": "family", "target_id": "absent"}))

    def test_evidence_naming_a_record_that_is_not_a_source_is_refused(self):
        records = [
            *_mini_store(),
            record(
                "res-2",
                "result",
                source_ids=["mod-alpha"],
                links=[{"relation": "evaluation", "target_id": "eval-1"}],
                attributes={"printed_value": "0.5"},
            ),
        ]
        engine = serving.CatalogueEngine(records, {r["id"]: r for r in records}, RELEASE)
        with self.assertRaisesRegex(ValueError, "Unresolved evidence source: mod-alpha"):
            serving.build_evidence_and_summary(engine)


class ReleaseInputs(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def test_a_catalogue_stands_in_for_a_missing_manifest(self):
        catalogue = {
            "release_id": RELEASE,
            "schema_version": "1.0",
            "released_at": "2026-12-02T00:00:00Z",
            "coverage": {"models": 1},
        }
        (self.dir / "catalogue.json").write_text(json.dumps(catalogue))
        inputs = serving._read_release_inputs(self.dir)
        self.assertEqual(inputs["release_id"], RELEASE)
        self.assertEqual(len(inputs["catalogue_sha256"]), 64)
        self.assertIsNone(inputs["use_cases"])
        self.assertIsNone(inputs["readiness"])
        self.assertEqual(inputs["audit"]["index"], [])

    def test_a_folder_with_neither_is_refused(self):
        with self.assertRaisesRegex(FileNotFoundError, "lacks manifest.json and catalogue.json"):
            serving._read_release_inputs(self.dir)


class WholeBuildVariants(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.dir = Path(folder.name)

    def build(self, records: list[dict], change_release=None) -> Path:
        (self.dir / "kb.sqlite").unlink(missing_ok=True)
        _build_temp_kb(records, self.dir / "kb.sqlite")
        release, discrepancies = _write_release_fixtures(self.dir, RELEASE)
        if change_release:
            use_cases = json.loads((release / "use-cases.json").read_text())
            change_release(release, use_cases)
            (release / "use-cases.json").write_text(json.dumps(use_cases))
        out = self.dir / "serving.sqlite"
        with contextlib.redirect_stdout(io.StringIO()):
            serving.build_serving_sqlite(self.dir / "kb.sqlite", release, discrepancies, out)
        return out

    def all(self, out: Path, sql: str, *args) -> list[tuple]:
        with contextlib.closing(sqlite3.connect(out)) as db:
            return db.execute(sql, args).fetchall()

    def one(self, out: Path, sql: str, *args):
        return self.all(out, sql, *args)[0]

    def test_audit_checks_are_stored_per_record_and_a_rebuild_replaces_the_file(self):
        def add_audit(release: Path, use_cases: dict) -> None:
            (release / "audit-index.json").write_text(
                json.dumps([{"record_id": "res-1", "chunk_ids": ["000001", "000009"]}])
            )
            (release / "audit-checks-000001.json").write_text(
                json.dumps([{"record_id": "res-1", "check": "value"}, {"record_id": "eval-1", "check": "other"}])
            )

        records = _mini_store()
        next(r for r in records if r["id"] == "mod-alpha")["attributes"]["depth_tier"] = 1.0
        out = self.build(records, add_audit)
        (checks,) = self.one(out, "SELECT * FROM audit_checks WHERE record_id = ?", "res-1")[1:]
        self.assertEqual(_read_gz_json(checks), [{"record_id": "res-1", "check": "value"}])
        columns = [row[1] for row in self.all(out, "PRAGMA table_info(records)")]
        tier = self.one(out, "SELECT * FROM records WHERE id = ?", "mod-alpha")[columns.index("depth_tier")]
        self.assertEqual((tier, type(tier)), (1, int))
        first = out.read_bytes()
        self.assertEqual(self.build(records, add_audit).read_bytes(), first)

    def test_a_retired_mapping_is_listed_without_evaluations_or_backlinks(self):
        def change(release: Path, use_cases: dict) -> None:
            mapping = use_cases["mappings"][0]
            use_cases["mappings"].append({**mapping, "id": "map-2", "lifecycle": "retired"})
            mapping["task_id"] = "task-vep"
            use_cases["use_cases"][0]["citations"] *= 2

        records = [*_mini_store(), record("task-vep", "task")]
        configuration = next(r for r in records if r["id"] == "cfg-alpha")
        configuration["links"].append({"relation": "family", "target_id": "mod-alpha"})
        out = self.build(records, change)
        rows = {(kind, key): _read_gz_json(blob) for kind, key, blob in self.all(out, "SELECT * FROM use_case_entries")}
        mappings = {m["id"]: m for m in rows[("mappings", "uc-vep")]}
        self.assertEqual(mappings["map-2"]["evaluations"], [])
        self.assertEqual(len(mappings["map-1"]["evaluations"]), 1)
        self.assertEqual(mappings["map-1"]["task"], {"$r": "task-vep"})
        self.assertEqual(len(rows[("sources", "uc-vep")]), 1)
        self.assertNotIn(("results", "map-2|eval-1"), rows)

    def test_a_results_page_stops_at_its_size_limit_and_refuses_an_oversized_row(self):
        def results(note_bytes: int) -> list[dict]:
            records = _mini_store()
            first = next(r for r in records if r["id"] == "res-1")
            first["attributes"]["note"] = "n" * note_bytes
            return [*records, {**first, "id": "res-2"}]

        out = self.build(results(40_000))
        rows = {(kind, key): _read_gz_json(blob) for kind, key, blob in self.all(out, "SELECT * FROM use_case_entries")}
        (evaluation,) = rows[("mappings", "uc-vep")][0]["evaluations"]
        self.assertEqual((len(evaluation["results"]), evaluation["results_total"]), (1, 2))
        self.assertTrue(evaluation["results_next_cursor"])
        with self.assertRaisesRegex(ValueError, "exceeds 60000"):
            self.build(results(61_000))

    def test_the_database_the_site_is_built_from_holds_no_unchecked_result(self):
        """Rule R15: a needs_review result, public in the record file and the graph, is not in the
        serving database, so no page, board or count of the site changes when one is added."""
        records = _mini_store()
        first = next(r for r in records if r["id"] == "res-1")
        self.build(records)
        before, _ = serving.load_public_records(self.dir / "kb.sqlite")
        self.build([*records, {**first, "id": "res-unchecked", "status": "needs_review"}])
        after, _ = serving.load_public_records(self.dir / "kb.sqlite")
        self.assertEqual([r["id"] for r in after], [r["id"] for r in before])

    def test_extra_top_level_fields_recipes_and_looped_parents_survive_a_build(self):
        records = [*_mini_store(), record("task-vep", "task", links=[{"relation": "part_of", "target_id": "prot-vep"}])]
        by_id = {r["id"]: r for r in records}
        by_id["mod-alpha"]["curation_note"] = "Kept as written."
        by_id["mod-alpha"]["attributes"]["run_recipes"] = ["see the guide", {"summary": "Run the scorer."}]
        by_id["prot-vep"]["links"].append({"relation": "part_of", "target_id": "task-vep"})
        out = self.build(records)
        loaded, _ = serving.load_public_records(self.dir / "kb.sqlite")
        self.assertEqual({r["id"]: r for r in loaded}["mod-alpha"]["curation_note"], "Kept as written.")
        fields = [row[0] for row in self.all(out, "SELECT * FROM evidence WHERE record_id = 'mod-alpha'")]
        self.assertEqual(len(fields), 1)
        audit = _read_gz_json(self.one(out, "SELECT value FROM blobs WHERE key = 'baseline_audit'")[0])
        self.assertEqual({row["suite_ids"][0] for row in audit["protocols"]}, {"bench-suite"})

    def test_readiness_without_research_files_names_the_sources_a_record_links_to(self):
        records = [
            *_mini_store(),
            record(
                "ds-linked",
                "dataset",
                source_ids=[],
                links=[
                    {"relation": "described_by", "target_id": "src-guide"},
                    {"relation": "part_of", "target_id": "ds-clinvar"},
                ],
            ),
        ]
        rows = serving._fallback_readiness(records, {r["id"]: r for r in records}, RELEASE)
        by_record = {row["record_id"]: row for row in rows}
        self.assertEqual(by_record["ds-linked"]["evidence_source_ids"], ["src-guide", "src-main"])
        self.assertFalse(any(cap["ready"] for cap in by_record["ds-linked"]["capabilities"].values()))


if __name__ == "__main__":
    unittest.main()

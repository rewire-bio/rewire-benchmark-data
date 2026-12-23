"""Unit tests for kb/serving.py."""
from __future__ import annotations

import contextlib
import gzip
import hashlib
import io
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

KB_DIR = Path(__file__).resolve().parents[1]
TOOLS_DIR = KB_DIR / "tools"
sys.path.insert(0, str(KB_DIR))
sys.path.insert(0, str(TOOLS_DIR))

import compare_serving  # noqa: E402
import migrate  # noqa: E402
import serving  # noqa: E402


def _read_gz_json(raw: bytes):
    return json.loads(gzip.decompress(raw).decode("utf-8"))


def _build_temp_kb(records: list[dict], path: Path) -> None:
    db = sqlite3.connect(path)
    try:
        with mock.patch.object(migrate, "read_records", return_value=records):
            migrate.load(db)
        migrate.derive(db)
        db.commit()
    finally:
        db.close()


def _mini_store():
    records = [
        {
            "id": "src-main",
            "kind": "source",
            "name": "Main paper",
            "description": "Primary benchmark paper.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": [],
            "links": [],
            "attributes": {"title": "Main paper", "url": "https://example.org/main", "source_type": "preprint"},
        },
        {
            "id": "src-guide",
            "kind": "source",
            "name": "Run guide repo",
            "description": "Repository README.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": [],
            "links": [],
            "attributes": {"title": "Run guide repo", "url": "https://example.org/guide", "source_type": "code_repository"},
        },
        {
            "id": "mod-alpha",
            "kind": "model",
            "name": "AlphaModel",
            "description": "Test foundation model.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [],
            "attributes": {
                "depth_tier": 1,
                "run_guide": {
                    "steps": [{"title": "Install", "source_ids": ["src-guide"]}],
                },
            },
        },
        {
            "id": "cfg-alpha",
            "kind": "configuration",
            "name": "AlphaModel base",
            "description": "Evaluated configuration.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [{"relation": "configuration_of", "target_id": "mod-alpha"}],
            "attributes": {"depth_tier": 1},
        },
        {
            "id": "bench-suite",
            "kind": "benchmark",
            "name": "Genomics Suite",
            "description": "Benchmark suite.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [],
            "attributes": {"depth_tier": 1},
        },
        {
            "id": "prot-vep",
            "kind": "protocol",
            "name": "VEP AUROC",
            "description": "Variant effect protocol.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [{"relation": "part_of", "target_id": "bench-suite"}],
            "attributes": {"depth_tier": 1},
        },
        {
            "id": "ds-clinvar",
            "kind": "dataset",
            "name": "ClinVar set",
            "description": "Evaluation dataset.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [],
            "attributes": {},
        },
        {
            "id": "eval-1",
            "kind": "evaluation",
            "name": "AlphaModel on VEP",
            "description": "Evaluation run.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [
                {"relation": "system", "target_id": "cfg-alpha"},
                {"relation": "assessment", "target_id": "prot-vep"},
                {"relation": "data", "target_id": "ds-clinvar"},
            ],
            "attributes": {"origin": "third_party"},
        },
        {
            "id": "res-1",
            "kind": "result",
            "name": "AlphaModel VEP score",
            "description": "Reported AUROC.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [{"relation": "evaluation", "target_id": "eval-1"}],
            "attributes": {
                "metric": "AUROC",
                "metric_direction": "higher",
                "unit": "score",
                "printed_value": "0.91",
                "source_locator": "Table 1",
                "review": {
                    "method": "automated_source_review",
                    "reviewed_at": "2026-12-01T00:00:00Z",
                    "note": "Checked against Table 1.",
                },
            },
        },
        {
            "id": "uc-vep",
            "kind": "use_case",
            "name": "Variant pathogenicity",
            "description": "Classify coding variants.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [{"relation": "assessed_by", "target_id": "prot-vep"}],
            "attributes": {},
        },
        {
            "id": "clm-cfg-link",
            "kind": "claim",
            "name": "Config link claim",
            "description": "Link claim.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [{"relation": "subject", "target_id": "cfg-alpha"}],
            "attributes": {
                "field": "links:configuration_of:mod-alpha",
                "value": "mod-alpha",
                "source_locator": "Methods",
            },
        },
        {
            "id": "clm-prot-link",
            "kind": "claim",
            "name": "Protocol link claim",
            "description": "Link claim.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [{"relation": "subject", "target_id": "prot-vep"}],
            "attributes": {
                "field": "links:part_of:bench-suite",
                "value": "bench-suite",
                "source_locator": "Methods",
            },
        },
        {
            "id": "clm-res-val",
            "kind": "claim",
            "name": "Result score claim",
            "description": "Result claim.",
            "status": "source_checked",
            "facets": {"areas": ["genomics"]},
            "source_ids": ["src-main"],
            "links": [{"relation": "subject", "target_id": "res-1"}],
            "attributes": {
                "field": "attributes.printed_value",
                "value": "0.91",
                "source_locator": "Table 1",
                "review": {
                    "method": "human_domain_review",
                    "reviewed_at": "2026-12-02T00:00:00Z",
                    "note": "Verified from table.",
                },
            },
        },
    ]
    return records


def _write_release_fixtures(root: Path, release_id: str) -> tuple[Path, Path]:
    rel_dir = root / "release"
    rel_dir.mkdir(parents=True, exist_ok=True)
    catalogue_sha = hashlib.sha256(b"mini-catalogue").hexdigest()
    (rel_dir / "manifest.json").write_text(
        json.dumps(
            {
                "release_id": release_id,
                "schema_version": "1.0",
                "released_at": "2026-12-02T00:00:00Z",
                "coverage": {"models": 1},
                "catalogue_sha256": catalogue_sha,
            }
        ),
        "utf-8",
    )
    use_cases_payload = {
        "schema_version": "1.0",
        "release_id": release_id,
        "input_sha256": "a" * 64,
        "use_cases": [
            {
                "id": "uc-vep",
                "slug": "variant-pathogenicity",
                "title": "Variant pathogenicity",
                "question": "Which model predicts variant effect?",
                "area": "genomics",
                "contexts": ["research"],
                "search_terms": ["vep"],
                "intended_users": ["researchers"],
                "decision": "Rank variants",
                "inputs": ["SNV"],
                "output": "AUROC",
                "setting": "Zero-shot",
                "exclusions": [],
                "clinical_scope": "Research only",
                "evidence_gaps": [],
                "citations": [{"source_id": "src-main", "locator": "Section 1"}],
                "review": {
                    "method": "human_domain_review",
                    "actor": "reviewer",
                    "reviewed_at": "2026-12-01T00:00:00Z",
                    "note": "Approved.",
                },
                "planned_work": [],
            }
        ],
        "mappings": [
            {
                "id": "map-1",
                "use_case_id": "uc-vep",
                "lifecycle": "active",
                "revision": 1,
                "reason": "Direct match.",
                "protocol_id": "prot-vep",
                "relevance": "direct",
                "evaluation_ids": ["eval-1"],
                "citations": [{"source_id": "src-main", "locator": "Section 2"}],
                "evidence_sha256": "b" * 64,
            }
        ],
    }
    (rel_dir / "use-cases.json").write_text(json.dumps(use_cases_payload), "utf-8")
    (rel_dir / "research-manifests.json").write_text(json.dumps({"items": []}), "utf-8")
    (rel_dir / "research-investigations.json").write_text(json.dumps({"items": []}), "utf-8")
    (rel_dir / "research-readiness.json").write_text(json.dumps({"items": []}), "utf-8")
    (rel_dir / "audit-index.json").write_text(json.dumps([]), "utf-8")
    (rel_dir / "audit-runs.json").write_text(json.dumps([]), "utf-8")
    (rel_dir / "audit-resolutions.json").write_text(json.dumps([]), "utf-8")

    disc_file = root / "discrepancies.json"
    disc_file.write_text(
        json.dumps(
            {
                "release_id": release_id,
                "schema_version": 5,
                "rules": {"version": 5, "notes": {"5": "note five", "2": "note two"}},
                "excluded": {"disputed": 0, "concern": 0},
                "discrepancies": [
                    {
                        "id": "disc-1",
                        "previous_ids": ["disc-old"],
                        "resolved": False,
                        "rule": "split-benchmark",
                        "label": "Split finding",
                        "summary": "Summary text",
                        "severity": "medium",
                        "scope": "same-protocol",
                        "identity_basis": "model",
                        "listing": "public",
                        "variant_mismatch": False,
                        "unlinked_protocols": [],
                        "state": "open",
                        "settled": False,
                        "systems": ["cfg-alpha"],
                        "consensus_sources": ["src-main"],
                        "outlier_sources": [],
                        "party_sources": [],
                        "consensus_results": ["res-1"],
                        "outlier_results": [],
                        "party_results": [],
                        "numbers": {"tol": 1e-05},
                        "studies": [],
                        "actions": [],
                    }
                ],
            }
        ),
        "utf-8",
    )
    return rel_dir, disc_file


class ServingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_js_dumps_and_helpers_match_js_rules(self) -> None:
        self.assertEqual(serving.js_dumps({"b": 1, "5": "five", "2": "two", "0": "zero", "a": True}), '{"0":"zero","2":"two","5":"five","b":1,"a":true}')
        self.assertEqual(serving.js_dumps({"tol": 1e-05, "negzero": -0.0}), '{"tol":0.00001,"negzero":0}')
        self.assertLess(serving.collator_key_numeric("a2"), serving.collator_key_numeric("a10"))
        self.assertLess(serving.collator_key_numeric("a_1"), serving.collator_key_numeric("a:1"))
        self.assertEqual(
            serving._profile_sources({"steps": [{"source_ids": ["s1"]}, {"summary_source_ids": ["s2"]}]}),
            ["s1", "s2"],
        )

    def test_js_dumps_writes_nan_and_infinity_as_null(self) -> None:
        # JSON.stringify([NaN, Infinity, -Infinity, {a: NaN}]) === '[null,null,null,{"a":null}]'
        nan, inf = float("nan"), float("inf")
        self.assertEqual(serving.js_dumps([nan, inf, -inf, {"a": nan}]), '[null,null,null,{"a":null}]')
        self.assertEqual(serving.js_dumps(nan), "null")

    def test_js_dumps_refuses_integers_javascript_cannot_hold(self) -> None:
        limit = 2**53 - 1
        self.assertEqual(serving.js_dumps([limit, -limit]), f"[{limit},{-limit}]")
        for value in (limit + 1, -limit - 1, 10**30):
            with self.assertRaises(serving.UnsafeIntegerError):
                serving.js_dumps({"n": value})

    def test_a_record_with_an_unsafe_integer_is_refused_by_name(self) -> None:
        records = _mini_store()
        target = next(r for r in records if r["kind"] == "source")
        target["attributes"]["page_count"] = 2**53
        kb_path = self.dir / "kb.sqlite"
        _build_temp_kb(records, kb_path)
        with self.assertRaises(serving.UnsafeIntegerError) as caught:
            serving.load_public_records(kb_path)
        self.assertIn(target["id"], str(caught.exception))
        self.assertIn("attributes.page_count", str(caught.exception))
        self.assertIn(str(2**53), str(caught.exception))

    def test_record_encoder_distinguishes_stripped_refs_from_full_records(self) -> None:
        recs = _mini_store()
        enc = serving.RecordEncoder(recs)
        by_id = {r["id"]: r for r in recs}
        self.assertEqual(enc.encode_ref(by_id["mod-alpha"]), {"$ref": "mod-alpha"})
        self.assertEqual(enc.encode_ref(by_id["cfg-alpha"]), {"$r": "cfg-alpha"})

    def test_build_serving_sqlite_end_to_end_and_error_checks(self) -> None:
        release_id = "2026-12-02-abc123def456"
        kb_path = self.dir / "kb.sqlite"
        _build_temp_kb(_mini_store(), kb_path)
        rel_dir, disc_file = _write_release_fixtures(self.dir, release_id)
        out_path = self.dir / "serving.sqlite"

        with contextlib.redirect_stdout(io.StringIO()):
            code = serving.main([
                "--db", str(kb_path),
                "--release-dir", str(rel_dir),
                "--discrepancies", str(disc_file),
                "--out", str(out_path),
            ])
        self.assertEqual(code, 0)
        self.assertTrue(out_path.exists())

        db = sqlite3.connect(out_path)
        try:
            meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
            self.assertEqual(meta["serving_contract_version"], "3.5")
            self.assertEqual(meta["release_id"], release_id)
            counts = json.loads(meta["counts_json"])
            self.assertEqual(counts["records"], 13)
            self.assertEqual(counts["result_rows"], 1)
            self.assertEqual(counts["discrepancies"], 1)

            mod_detail = _read_gz_json(db.execute("SELECT gz FROM details WHERE id = ?", ("mod-alpha",)).fetchone()[0])
            self.assertEqual([s["$r"] for s in mod_detail["sources"]], ["src-main", "src-guide"])

            bench_idx = db.execute("SELECT result_id FROM result_index WHERE record_id = ? ORDER BY pos", ("bench-suite",)).fetchall()
            self.assertEqual([r[0] for r in bench_idx], ["res-1"])

            ev_packed = _read_gz_json(db.execute("SELECT gz FROM evidence WHERE record_id = ?", ("res-1",)).fetchone()[0])
            ev_cols = ev_packed["stored"]
            ev_by_field = {
                row[ev_cols.index("field_path")]: dict(zip(ev_cols, row))
                for row in ev_packed["rows"]
            }
            self.assertEqual(ev_by_field["attributes.printed_value"]["evidence_scope"], "individual_claim")
            self.assertEqual(ev_by_field["attributes.printed_value"]["claim_id"], "clm-res-val")

            tier = db.execute("SELECT depth_tier FROM records WHERE id = ?", ("mod-alpha",)).fetchone()[0]
            self.assertEqual(tier, 1)

            disc_idx_raw = gzip.decompress(db.execute("SELECT value FROM blobs WHERE key = ?", ("discrepancy_index",)).fetchone()[0]).decode("utf-8")
            self.assertIn('"notes":{"2":"note two","5":"note five"}', disc_idx_raw)

            uc_base = _read_gz_json(db.execute("SELECT value FROM blobs WHERE key = ?", ("use_case_base",)).fetchone()[0])
            backlink_targets = {tid for tid, _ in uc_base["backlinks"]}
            self.assertEqual(backlink_targets, {"prot-vep", "eval-1", "cfg-alpha", "mod-alpha", "bench-suite"})

            # Check self-comparison and schema completeness.
            schema_problems, reports = compare_serving.compare_files(out_path, out_path)
            self.assertEqual(schema_problems, [])
            self.assertEqual(len(reports), 15)
            self.assertTrue(all(r.ok for r in reports))
        finally:
            db.close()

        # Missing explicit discrepancy path must fail loudly.
        with self.assertRaises(FileNotFoundError):
            serving.build_serving_sqlite(kb_path, rel_dir, self.dir / "missing.json", self.dir / "bad.sqlite")

        # Release mismatch in discrepancies must fail loudly.
        other_disc = self.dir / "other-disc.json"
        other_disc.write_text(json.dumps({"release_id": "2026-12-01-000000000000", "schema_version": 5, "discrepancies": []}), "utf-8")
        with self.assertRaises(ValueError):
            serving.build_serving_sqlite(kb_path, rel_dir, other_disc, self.dir / "bad2.sqlite")

    def test_receipt_matches_the_typescript_receipt(self) -> None:
        release_id = "2026-12-02-abc123def456"
        kb_path = self.dir / "kb.sqlite"
        _build_temp_kb(_mini_store(), kb_path)
        rel_dir, disc_file = _write_release_fixtures(self.dir, release_id)
        out_path = self.dir / "serving" / f"catalogue-{release_id}.sqlite"
        with contextlib.redirect_stdout(io.StringIO()):
            counts = serving.build_serving_sqlite(kb_path, rel_dir, disc_file, out_path)

        receipt_file = self.dir / "serving" / f"catalogue-{release_id}.json"
        text = receipt_file.read_text("utf-8")
        receipt = json.loads(text)
        # The order and layout of JSON.stringify(receipt, null, 2) in scripts/serving/sqlite.ts.
        self.assertEqual(
            list(receipt),
            ["serving_contract_version", "release_id", "file", "bytes", "sha256", "generator_sha256", "counts", "discrepancies_sha256"],
        )
        self.assertTrue(text.startswith('{\n  "serving_contract_version": "3.5",\n  "release_id": '))
        self.assertTrue(text.endswith("}\n"))
        data = out_path.read_bytes()
        self.assertEqual(receipt["file"], out_path.name)
        self.assertEqual(receipt["bytes"], len(data))
        self.assertEqual(receipt["sha256"], hashlib.sha256(data).hexdigest())
        self.assertEqual(receipt["discrepancies_sha256"], hashlib.sha256(disc_file.read_bytes()).hexdigest())
        db = sqlite3.connect(out_path)
        try:
            meta = dict(db.execute("SELECT key, value FROM meta").fetchall())
        finally:
            db.close()
        self.assertEqual(receipt["generator_sha256"], meta["generator_sha256"])
        self.assertEqual(receipt["counts"], counts)
        self.assertEqual(json.dumps(receipt["counts"], separators=(",", ":")), meta["counts_json"])

        # Without discrepancies the receipt has no discrepancies hash, as in sqlite.ts.
        bare = self.dir / "bare" / f"catalogue-{release_id}.sqlite"
        with contextlib.redirect_stdout(io.StringIO()):
            serving.build_serving_sqlite(kb_path, rel_dir, None, bare)
        self.assertNotIn("discrepancies_sha256", json.loads(bare.with_suffix(".json").read_text("utf-8")))

    def test_the_same_inputs_give_the_same_bytes(self) -> None:
        # serving:publish refuses a rebuild by the same generator whose bytes differ from the
        # published file, so the file must not depend on hash seeds or run order.
        release_id = "2026-12-02-abc123def456"
        kb_path = self.dir / "kb.sqlite"
        _build_temp_kb(_mini_store(), kb_path)
        rel_dir, disc_file = _write_release_fixtures(self.dir, release_id)
        digests = []
        for seed in ("1", "2"):
            out = self.dir / seed / f"catalogue-{release_id}.sqlite"
            subprocess.run(
                [sys.executable, str(KB_DIR / "serving.py"), "--db", str(kb_path), "--release-dir", str(rel_dir),
                 "--discrepancies", str(disc_file), "--out", str(out)],
                check=True, capture_output=True, env={**os.environ, "PYTHONHASHSEED": seed},
            )
            digests.append(json.loads(out.with_suffix(".json").read_text("utf-8"))["sha256"])
        self.assertEqual(digests[0], digests[1])


if __name__ == "__main__":
    unittest.main()

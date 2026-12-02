"""Unit tests for kb/promote.py (shape, system resolution, label cache, validation, determinism)."""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import kb.ingest as kb_ingest
import kb.promote as kb_promote
from kb.tools.ingest_twice import _init_temp_git_store

REPO_ROOT = Path(__file__).resolve().parents[2]
PAPER_FIXTURE = REPO_ROOT / "kb" / "tests" / "fixtures" / "ingest_paper"


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows),
        encoding="utf-8",
    )


def _git_commit_all(root: Path, message: str) -> str:
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", message], cwd=root, check=True)
    return subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()


class PromoteUnitTests(unittest.TestCase):
    def test_fixture_shapes_exclusions_and_twice_is_once(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-fixture-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            ing_dir = t / "ing"
            kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=ing_dir, root=root, date_str="2026-12-02")

            p1 = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom1",
                root=root,
                store_commit="commit-1",
                use_label_stage=False,
                run_audit=True,
            )
            p2 = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom2",
                root=root,
                store_commit="commit-1",
                use_label_stage=False,
                run_audit=True,
            )
            self.assertEqual((t / "prom1" / "batch.jsonl").read_bytes(), (t / "prom2" / "batch.jsonl").read_bytes())
            self.assertEqual((t / "prom1" / "promote.json").read_bytes(), (t / "prom2" / "promote.json").read_bytes())
            self.assertEqual(p1["batch_sha256"], p2["batch_sha256"])
            self.assertEqual(p1["output_sha256"], p2["output_sha256"])
            self.assertEqual([tb["shape"] for tb in p1["tables"]], ["systems_in_rows", "systems_in_columns", "refused"])
            self.assertEqual(p1["totals"]["kept_cells"], 14)
            self.assertEqual(p1["totals"]["excluded_cells"], 13)
            self.assertEqual(p1["totals"]["needs_parent"], 3)
            self.assertEqual(p1["totals"]["protocols_created"], 2)
            self.assertEqual(p1["totals"]["protocols_reused"], 0)
            self.assertEqual(p1["totals"]["records"], 26)
            self.assertEqual(p1["checks"]["audit"]["new_findings"].get("placeholder-or-contradictory-value", []), [])
            self.assertEqual(p1["checks"]["audit"]["new_findings"].get("setting-class-mismatch", []), [])

            recs = [json.loads(line) for line in (t / "prom1" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            self.assertEqual(len(recs), 26)
            for rec in recs:
                self.assertEqual(rec["status"], "needs_review")
                if rec["kind"] == "protocol":
                    self.assertIn("task_link_exemption", rec["attributes"])
                    self.assertFalse(rec["attributes"]["pipeline_table"]["matched_to_shared_task"])
                if rec["kind"] == "result":
                    self.assertTrue(rec["attributes"].get("candidate_id"))
                    span = rec["attributes"].get("span")
                    self.assertIsInstance(span, dict)
                    self.assertTrue(span.get("layer_sha256"))
                    self.assertTrue(span.get("exact"))

            added_first = kb_promote.add_batch_py(t / "prom1" / "batch.jsonl", "batch-1", root)
            self.assertEqual(added_first, {"added": 26, "skipped": 0})
            added_second = kb_promote.add_batch_py(t / "prom1" / "batch.jsonl", "batch-1", root)
            self.assertEqual(added_second, {"added": 0, "skipped": 26})

    def test_system_resolution_priority_and_no_loose_match(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-sys-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)

            other_source = "source-aaaaaaaaaaaaaaaaaaaa"
            _write_jsonl(
                root / "data" / "entities" / "sources.jsonl",
                [
                    {
                        "id": other_source,
                        "kind": "source",
                        "name": "Prior paper",
                        "description": "Prior synthetic study.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [],
                        "links": [],
                        "attributes": {"url": "https://example.org/prior", "retrieved_at": "2026-12-01"},
                    }
                ],
            )
            _write_jsonl(
                root / "data" / "entities" / "models.jsonl",
                [
                    {
                        "id": "model-exact-synthbase",
                        "kind": "model",
                        "name": "SynthDNA Base",
                        "description": "Canonical synthetic model for exact and normalised matching.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [other_source],
                        "links": [],
                        "attributes": {"depth_tier": 1, "entity_level": "model", "access": "open_weights"},
                    },
                    {
                        "id": "model-loose-prefix",
                        "kind": "model",
                        "name": "LinearKmer",
                        "description": "Shorter model name that must not loosely match LinearKmer-Ref.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [other_source],
                        "links": [],
                        "attributes": {"depth_tier": 1, "entity_level": "model", "access": "open_weights"},
                    },
                ],
            )
            # Another paper's configuration named SynthDNA-Large must NOT be reused for our paper.
            _write_jsonl(
                root / "data" / "entities" / "configurations.jsonl",
                [
                    {
                        "id": "configuration-otherpaper0000000001",
                        "kind": "configuration",
                        "name": "SynthDNA-Large",
                        "description": "Configuration belonging to a different paper.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [other_source],
                        "links": [],
                        "attributes": {"reported_name": "SynthDNA-Large", "configuration_type": "reported_configuration"},
                    }
                ],
            )
            commit = _git_commit_all(root, "seed models and foreign config")

            ing_dir = t / "ing"
            kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=ing_dir, root=root, date_str="2026-12-02")
            receipt = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom",
                root=root,
                store_commit=commit,
                use_label_stage=False,
                run_audit=True,
            )
            recs = [json.loads(line) for line in (t / "prom" / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
            new_configs = {r["attributes"]["reported_name"]: r for r in recs if r["kind"] == "configuration"}

            # SynthDNA-Base matches model-exact-synthbase by normalised name across Table 1 and Table 2.
            self.assertNotIn("SynthDNA-Base", new_configs)
            # SynthDNA-Large and LinearKmer-Ref do NOT link loosely to LinearKmer or foreign config.
            self.assertIn("SynthDNA-Large", new_configs)
            self.assertIn("LinearKmer-Ref", new_configs)
            for cfg in new_configs.values():
                self.assertEqual(cfg["links"], [])
            # Verify no evaluation links to LinearKmer or foreign config.
            evals = [r for r in recs if r["kind"] == "evaluation"]
            sys_targets = {lk["target_id"] for e in evals for lk in e["links"] if lk["relation"] == "system"}
            self.assertIn("model-exact-synthbase", sys_targets)
            self.assertNotIn("model-loose-prefix", sys_targets)
            self.assertNotIn("configuration-otherpaper0000000001", sys_targets)
            self.assertEqual(receipt["totals"]["systems_resolved"], 1)
            self.assertEqual(receipt["totals"]["needs_parent"], 2)

    def test_drops_cell_without_span_and_refuses_ambiguous_shape(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-span-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            ing_dir = t / "ing"
            kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=ing_dir, root=root, date_str="2026-12-02")

            cand_path = ing_dir / "candidates.jsonl"
            rows = [json.loads(line) for line in cand_path.read_text("utf-8").splitlines() if line.strip()]
            # Drop span on the very first Table 1 result candidate.
            dropped_cid = None
            for row in rows:
                if row["anchor"]["index"] == 0 and row["metric"]["decided"] == "auroc" and row["numeric_value"]:
                    row["span"] = None
                    dropped_cid = row["candidate_id"]
                    break
            self.assertIsNotNone(dropped_cid)
            cand_path.write_text("".join(kb_promote.js_dumps(r) + "\n" for r in rows), encoding="utf-8")

            receipt = kb_promote.promote(
                ing_dir,
                out_dir=t / "prom",
                root=root,
                store_commit="commit-1",
                use_label_stage=False,
                run_audit=False,
            )
            self.assertEqual(receipt["totals"]["kept_cells"], 13)
            t0_excl = {e["candidate_id"]: e["reason"] for e in receipt["tables"][0]["excluded_cells"]}
            self.assertEqual(t0_excl.get(dropped_cid), "missing_span")

            # Shape classification refuses a table with neither metric nor system axis.
            ambiguous_rows = [
                {
                    "anchor": {"caption": "Summary table.", "label": "Table 1"},
                    "row_label": "Alpha",
                    "column_header": ["Beta"],
                    "model": {"decided": None},
                    "metric": {"decided": None},
                }
            ]
            res = kb_promote._classify_table_shape(
                ambiguous_rows,
                metric_labels={},
                store=mock.Mock(resolve_system=mock.Mock(return_value=None)),
                paper_source_ids=set(),
                batch_configs={},
            )
            self.assertEqual(res["shape"], "refused")

            # Also refuses when both rows and columns resolve to metrics cleanly without systems.
            both_metrics_rows = [
                {
                    "anchor": {"caption": "Metric cross-tabulation.", "label": "Table 2"},
                    "row_label": "AUROC",
                    "column_header": ["Spearman"],
                    "model": {"decided": None},
                    "metric": {"decided": None},
                }
            ]
            res_both = kb_promote._classify_table_shape(
                both_metrics_rows,
                metric_labels={"auroc": ["auroc"], "spearman": ["spearman-correlation"]},
                store=mock.Mock(resolve_system=mock.Mock(return_value=None)),
                paper_source_ids=set(),
                batch_configs={},
            )
            self.assertEqual(res_both["shape"], "refused")

    def test_label_stage_is_number_free_and_cache_frozen_to_store_commit(self) -> None:
        with tempfile.TemporaryDirectory(prefix="promote-label-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            other_source = "source-bbbbbbbbbbbbbbbbbbbb"
            proto_id = "protocol-enhancer-synthetic-test"
            _write_jsonl(
                root / "data" / "entities" / "sources.jsonl",
                [
                    {
                        "id": other_source,
                        "kind": "source",
                        "name": "Existing benchmark source",
                        "description": "Prior source defining synthetic enhancer protocol.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [],
                        "links": [],
                        "attributes": {"url": "https://example.org/bench", "retrieved_at": "2026-12-01"},
                    }
                ],
            )
            _write_jsonl(
                root / "data" / "entities" / "protocols.jsonl",
                [
                    {
                        "id": proto_id,
                        "kind": "protocol",
                        "name": "Classification performance on synthetic enhancer held-out sequences",
                        "description": "Synthetic enhancer classification protocol measuring AUROC, AUPRC, and Accuracy.",
                        "status": "reviewed",
                        "facets": {},
                        "source_ids": [other_source],
                        "links": [],
                        "attributes": {},
                    }
                ],
            )
            frozen_commit = _git_commit_all(root, "seed protocol")

            ing_dir = t / "ing"
            kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=ing_dir, root=root, date_str="2026-12-02")

            seen_payloads: list[dict] = []

            def fake_label(*, api_key: str, model: str, payload: dict) -> dict:
                seen_payloads.append(payload)
                if payload["table_label"] == "Table 1":
                    return {"protocol_id": proto_id, "confidence": 0.95, "reason": "exact enhancer protocol match"}
                return {"protocol_id": None, "confidence": 0.1, "reason": "no shared protocol"}

            cache_dir = t / "label-cache"
            with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}), mock.patch.object(
                kb_promote, "_call_anthropic_label", side_effect=fake_label
            ):
                p1 = kb_promote.promote(
                    ing_dir,
                    out_dir=t / "prom1",
                    root=root,
                    store_commit=frozen_commit,
                    label_cache_dir=cache_dir,
                    run_audit=False,
                )
            self.assertEqual(p1["totals"]["protocols_reused"], 1)
            self.assertEqual(p1["totals"]["protocols_created"], 1)
            self.assertEqual(p1["label_stage"]["calls"], 1)
            # Label payloads never contain cell numeric result values.
            payload_text = json.dumps(seen_payloads)
            for cell_val in ("0.912", "0.874", "0.938", "0.642", "0.734", "0.415"):
                self.assertNotIn(cell_val, payload_text)

            # Now mutate store at a newer commit (simulating this paper's records added to main);
            # calling promote again frozen to frozen_commit hits the cache with 0 API calls.
            kb_promote.add_batch_py(t / "prom1" / "batch.jsonl", "batch-label-1", root)
            _git_commit_all(root, "add promoted paper records")

            with mock.patch.dict(os.environ, {"ANTHROPIC_API_KEY": "test-key"}), mock.patch.object(
                kb_promote, "_call_anthropic_label", side_effect=AssertionError("cache should have been hit")
            ):
                p2 = kb_promote.promote(
                    ing_dir,
                    out_dir=t / "prom2",
                    root=root,
                    store_commit=frozen_commit,
                    label_cache_dir=cache_dir,
                    run_audit=False,
                )
            self.assertEqual(p2["label_stage"]["calls"], 0)
            self.assertEqual(p2["label_stage"]["cache_hits"], 1)
            self.assertEqual(p2["totals"]["protocols_reused"], 1)


if __name__ == "__main__":
    unittest.main()

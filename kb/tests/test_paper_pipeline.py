"""Domain-diverse unit tests for kb/paper_pipeline.py."""
from __future__ import annotations

import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

import kb.ingest as kb_ingest
import kb.migrate as kb_migrate
import kb.paper_pipeline as kb_paper_pipeline
from kb.tools.ingest_twice import _init_temp_git_store

REPO_ROOT = Path(__file__).resolve().parents[2]
PAPER_FIXTURE = REPO_ROOT / "kb" / "tests" / "fixtures" / "ingest_paper"


def _write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in rows),
        encoding="utf-8",
    )


def _seed_store(root: Path) -> None:
    prior_source = "source-11111111111111111111"
    stale_source = "source-22222222222222222222"
    _write_jsonl(
        root / "data" / "entities" / "sources.jsonl",
        [
            {
                "id": prior_source,
                "kind": "source",
                "name": "Genomic Benchmark Study A (2025)",
                "description": "Prior genomic sequence benchmark.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {"url": "https://example.org/study-a", "retrieved_at": "2025-10-01"},
            },
            {
                "id": stale_source,
                "kind": "source",
                "name": "Superseded Protein Study B (2024)",
                "description": "Prior superseded protein evaluation.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [],
                "links": [],
                "attributes": {
                    "url": "https://example.org/study-b",
                    "retrieved_at": "2024-11-01",
                    "evidence_concerns": [{"applies_to": ["res-concerned-structfold"]}],
                },
            },
        ],
    )
    _write_jsonl(
        root / "data" / "entities" / "models.jsonl",
        [
            {
                "id": "model-synthdna",
                "kind": "model",
                "name": "SynthDNA",
                "description": "Genomic foundation model.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [],
                "attributes": {"depth_tier": 1, "entity_level": "model", "access": "open_weights"},
            },
            {
                "id": "model-linearkmer",
                "kind": "model",
                "name": "LinearKmer",
                "description": "Short baseline name that must not loosely link LinearKmer-Ref.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [],
                "attributes": {"depth_tier": 1, "entity_level": "model", "access": "open_weights"},
            },
            {
                "id": "model-alphafold3",
                "kind": "model",
                "name": "StructFold-X",
                "description": "Protein structure predictor.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [stale_source],
                "links": [],
                "attributes": {"depth_tier": 2, "entity_level": "model", "access": "open_weights"},
            },
        ],
    )
    _write_jsonl(
        root / "data" / "entities" / "tasks.jsonl",
        [
            {
                "id": "task-promoter-binary",
                "kind": "task",
                "name": "Promoter activity classification",
                "description": "Binary classification of sequence promoters.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [],
                "attributes": {},
            }
        ],
    )
    _write_jsonl(
        root / "data" / "entities" / "datasets.jsonl",
        [
            {
                "id": "data-promoter-holdout",
                "kind": "dataset",
                "name": "PromoterHoldout",
                "description": "Promoter classification holdout set.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [],
                "attributes": {"denominator": 50},
            }
        ],
    )
    _write_jsonl(
        root / "data" / "entities" / "benchmarks.jsonl",
        [
            {
                "id": "bench-promoter-holdout",
                "kind": "benchmark",
                "name": "PromoterHoldout",
                "description": "Same-named benchmark container that must not match same_data_as.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [],
                "attributes": {},
            }
        ],
    )
    _write_jsonl(
        root / "data" / "entities" / "claims.jsonl",
        [
            {
                "id": "claim-promoter-exclusion",
                "kind": "claim",
                "name": "Excluded leaky evaluation",
                "description": "Documents an excluded prior evaluation.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [],
                "attributes": {
                    "excluded_evaluations": [{"id": "eval-claim-excl-structfold", "reason": "leaky split"}],
                },
            }
        ],
    )
    _write_jsonl(
        root / "data" / "entities" / "protocols.jsonl",
        [
            {
                "id": "protocol-promoter-a",
                "kind": "protocol",
                "name": "PromoterHoldout benchmark evaluation",
                "description": "Prior promoter classification protocol.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [{"relation": "evaluates_task", "target_id": "task-promoter-binary"}],
                "attributes": {},
            }
        ],
    )
    _write_jsonl(
        root / "data" / "entities" / "use-cases.jsonl",
        [
            {
                "id": "usecase-genomic-promoters",
                "kind": "use_case",
                "name": "Genomic promoter classification",
                "description": "Selecting predictors for promoter classification.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [{"relation": "assessed_by", "target_id": "protocol-promoter-a"}],
                "attributes": {
                    "slug": "genomic-promoter-classification",
                    "audit_checklist": [
                        {"id": "homology-split", "check": "Verify chromosome/homology split"}
                    ],
                },
            }
        ],
    )
    _write_jsonl(
        root / "data" / "evidence" / "evaluations" / "0.jsonl",
        [
            {
                "id": "eval-prior-synthdna",
                "kind": "evaluation",
                "name": "SynthDNA on PromoterHoldout",
                "description": "Prior evaluation of SynthDNA.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [
                    {"relation": "assessment", "target_id": "protocol-promoter-a"},
                    {"relation": "data", "target_id": "data-promoter-holdout"},
                    {"relation": "system", "target_id": "model-synthdna"},
                ],
                "attributes": {"origin": "author_reported", "split": "test"},
            },
            {
                "id": "eval-prior-linearkmer",
                "kind": "evaluation",
                "name": "LinearKmer on PromoterHoldout",
                "description": "Prior evaluation of LinearKmer.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [
                    {"relation": "assessment", "target_id": "protocol-promoter-a"},
                    {"relation": "data", "target_id": "data-promoter-holdout"},
                    {"relation": "system", "target_id": "model-linearkmer"},
                ],
                "attributes": {"origin": "author_reported", "split": "test"},
            },
            {
                "id": "eval-stale-structfold",
                "kind": "evaluation",
                "name": "Superseded StructFold-X",
                "description": "Superseded evaluation.",
                "status": "superseded",
                "facets": {},
                "source_ids": [stale_source],
                "links": [
                    {"relation": "assessment", "target_id": "protocol-promoter-a"},
                    {"relation": "data", "target_id": "data-promoter-holdout"},
                    {"relation": "system", "target_id": "model-alphafold3"},
                ],
                "attributes": {"origin": "author_reported", "split": "test"},
            },
            {
                "id": "eval-concerned-structfold",
                "kind": "evaluation",
                "name": "Source-concerned StructFold-X",
                "description": "Active status but flagged via source.evidence_concerns.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [stale_source],
                "links": [
                    {"relation": "assessment", "target_id": "protocol-promoter-a"},
                    {"relation": "data", "target_id": "data-promoter-holdout"},
                    {"relation": "system", "target_id": "model-alphafold3"},
                ],
                "attributes": {"origin": "author_reported", "split": "test"},
            },
            {
                "id": "eval-claim-excl-structfold",
                "kind": "evaluation",
                "name": "Claim-excluded StructFold-X",
                "description": "Active status but listed in claim.excluded_evaluations.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [
                    {"relation": "assessment", "target_id": "protocol-promoter-a"},
                    {"relation": "data", "target_id": "data-promoter-holdout"},
                    {"relation": "system", "target_id": "model-alphafold3"},
                ],
                "attributes": {"origin": "author_reported", "split": "test"},
            },
        ],
    )
    _write_jsonl(
        root / "data" / "evidence" / "results" / "0.jsonl",
        [
            {
                "id": "res-prior-synthdna-acc",
                "kind": "result",
                "name": "SynthDNA accuracy 90.0%",
                "description": "Prior SynthDNA accuracy.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [{"relation": "evaluation", "target_id": "eval-prior-synthdna"}],
                "attributes": {"metric": "accuracy", "metric_direction": "higher", "numeric_value": "90.0", "printed_value": "90.0%", "unit": "percent"},
            },
            {
                "id": "res-prior-synthdna-top5",
                "kind": "result",
                "name": "SynthDNA top-5 accuracy 95.0%",
                "description": "Prior SynthDNA top-5.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [{"relation": "evaluation", "target_id": "eval-prior-synthdna"}],
                "attributes": {"metric": "top-5-accuracy", "metric_direction": "higher", "numeric_value": "95.0", "printed_value": "95.0%", "unit": "percent"},
            },
            {
                "id": "res-prior-linearkmer-acc",
                "kind": "result",
                "name": "LinearKmer accuracy 60.0%",
                "description": "Prior LinearKmer accuracy.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [{"relation": "evaluation", "target_id": "eval-prior-linearkmer"}],
                "attributes": {"metric": "accuracy", "metric_direction": "higher", "numeric_value": "60.0", "printed_value": "60.0%", "unit": "percent"},
            },
            {
                "id": "res-prior-linearkmer-top5",
                "kind": "result",
                "name": "LinearKmer top-5 accuracy 70.0%",
                "description": "Prior LinearKmer top-5.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [{"relation": "evaluation", "target_id": "eval-prior-linearkmer"}],
                "attributes": {"metric": "top-5-accuracy", "metric_direction": "higher", "numeric_value": "70.0", "printed_value": "70.0%", "unit": "percent"},
            },
            {
                "id": "res-prior-synthdna-f1",
                "kind": "result",
                "name": "SynthDNA F1 0.85",
                "description": "Prior SynthDNA fraction-scale F1.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [{"relation": "evaluation", "target_id": "eval-prior-synthdna"}],
                "attributes": {"metric": "f1", "metric_direction": "higher", "numeric_value": "0.85", "printed_value": "0.85", "unit": "fraction"},
            },
            {
                "id": "res-stale-structfold-acc",
                "kind": "result",
                "name": "Superseded StructFold accuracy 88.8%",
                "description": "Superseded result.",
                "status": "superseded",
                "facets": {},
                "source_ids": [stale_source],
                "links": [{"relation": "evaluation", "target_id": "eval-stale-structfold"}],
                "attributes": {"metric": "accuracy", "metric_direction": "higher", "numeric_value": "88.8", "printed_value": "88.8%", "unit": "percent"},
            },
            {
                "id": "res-concerned-structfold",
                "kind": "result",
                "name": "Concerned StructFold top-5 77.7%",
                "description": "Flagged via source.evidence_concerns applies_to.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [stale_source],
                "links": [{"relation": "evaluation", "target_id": "eval-concerned-structfold"}],
                "attributes": {"metric": "top-5-accuracy", "metric_direction": "higher", "numeric_value": "77.7", "printed_value": "77.7%", "unit": "percent"},
            },
            {
                "id": "res-claim-excl-structfold",
                "kind": "result",
                "name": "Claim-excluded StructFold F1 0.666",
                "description": "Flagged via claim.excluded_evaluations.",
                "status": "source_checked",
                "facets": {},
                "source_ids": [prior_source],
                "links": [{"relation": "evaluation", "target_id": "eval-claim-excl-structfold"}],
                "attributes": {"metric": "f1", "metric_direction": "higher", "numeric_value": "0.666", "printed_value": "0.666", "unit": "fraction"},
            },
        ],
    )


class PaperPipelineTests(unittest.TestCase):
    def test_end_to_end_fixture_determinism(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pipe-fix-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            ing_dir = t / "ing"
            kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=ing_dir, root=root, date_str="2026-12-02")

            p1 = kb_paper_pipeline.run_paper_pipeline(ingest_dir=ing_dir, out_dir=t / "out1", root=root)
            p2 = kb_paper_pipeline.run_paper_pipeline(ingest_dir=ing_dir, out_dir=t / "out2", root=root)

            self.assertEqual(p1["output_sha256"], p2["output_sha256"])
            self.assertEqual((t / "out1" / "pipeline.json").read_bytes(), (t / "out2" / "pipeline.json").read_bytes())
            self.assertEqual((t / "out1" / "qc_report.md").read_bytes(), (t / "out2" / "qc_report.md").read_bytes())
            self.assertGreater(p1["promote"]["kept_cells"], 0)
            self.assertTrue((t / "out1" / "grounding_changes.jsonl").exists())

    def test_grounding_and_ten_qc_checks_domain_agnostic(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pipe-qc-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            _seed_store(root)

            conn = sqlite3.connect(":memory:")
            orig = Path.cwd()
            try:
                import os
                os.chdir(root)
                kb_migrate.load(conn)
                kb_migrate.derive(conn)
                conn.commit()
            finally:
                os.chdir(orig)

            # Construct a synthetic promoted batch spanning genomics + protein models.
            batch = [
                {"id": "cfg-synth", "kind": "configuration", "name": "SynthDNA*", "description": "Proposed run", "links": [], "attributes": {"reported_name": "SynthDNA*"}},
                {"id": "cfg-linearkmer", "kind": "configuration", "name": "LinearKmer", "description": "Linear baseline", "links": [], "attributes": {"reported_name": "LinearKmer"}},
                {"id": "cfg-ref-no-match", "kind": "configuration", "name": "LinearKmer-Ref", "description": "Extended variant", "links": [], "attributes": {"reported_name": "LinearKmer-Ref"}},
                {"id": "cfg-composite", "kind": "configuration", "name": "SynthDNA + StructFold-X", "description": "Hybrid", "links": [], "attributes": {"reported_name": "SynthDNA + StructFold-X"}},
                {"id": "cfg-oracle", "kind": "configuration", "name": "StructFold-X (DockQ oracle)", "description": "Oracle upper bound", "links": [], "attributes": {"reported_name": "StructFold-X (DockQ oracle)"}},
                {"id": "cfg-null", "kind": "configuration", "name": "Random guess baseline", "description": "Uniform guess", "links": [], "attributes": {"reported_name": "Random guess baseline"}},
                {"id": "cfg-stale", "kind": "configuration", "name": "StructFold-X", "description": "Copied StructFold run", "links": [], "attributes": {"reported_name": "StructFold-X"}},
                {"id": "ds-new", "kind": "dataset_subset", "name": "PromoterHoldout", "description": "Subset", "links": [], "attributes": {"condition": "PromoterHoldout"}},
                {"id": "pr-new", "kind": "protocol", "name": "Table 1 PromoterHoldout", "description": "Table 1", "links": [], "attributes": {"task_link_exemption": "unlinked"}},
                # Fresh SynthDNA: reverses Study A ordering, drifts from 90.0 to 50.0, fails GRIM (.834 at N=50),
                # fails fraction-scale domain bounds and drift, and hits non-adjacent duplicate-k top-k checks.
                {"id": "ev-synth", "kind": "evaluation", "name": "SynthDNA eval", "description": "e", "links": [{"relation": "system", "target_id": "cfg-synth"}, {"relation": "assessment", "target_id": "pr-new"}, {"relation": "data", "target_id": "ds-new"}], "attributes": {"origin": "author_reported", "split": "test", "source_locator": "Table 1, cond A"}},
                {"id": "res-synth-acc", "kind": "result", "name": "Synth acc", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-synth"}], "attributes": {"metric": "accuracy", "metric_direction": "higher", "numeric_value": "50.0", "printed_value": "50.0 (95% CI 52.0-55.0)", "unit": "percent", "uncertainty": {"lower": "52.0", "upper": "55.0"}}},
                {"id": "res-synth-f1", "kind": "result", "name": "Synth F1", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-synth"}], "attributes": {"metric": "f1", "metric_direction": "higher", "numeric_value": "0.50", "printed_value": "0.50", "unit": "fraction"}},
                {"id": "res-synth-top1", "kind": "result", "name": "Synth top1", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-synth"}], "attributes": {"metric": "top-1-accuracy", "metric_direction": "higher", "numeric_value": "0.834", "printed_value": ".834", "unit": "fraction"}},
                {"id": "res-synth-top5", "kind": "result", "name": "Synth top5", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-synth"}], "attributes": {"metric": "top-5-accuracy", "metric_direction": "higher", "numeric_value": "54.0", "printed_value": "54.0%", "unit": "percent"}},
                {"id": "res-synth-top1-dup", "kind": "result", "name": "Synth top1 dup", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-synth"}], "attributes": {"metric": "top-1-accuracy", "metric_direction": "higher", "numeric_value": "0.85", "printed_value": ".85", "unit": "fraction"}},
                {"id": "res-synth-oob", "kind": "result", "name": "Synth corr", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-synth"}], "attributes": {"metric": "pearson-correlation", "metric_direction": "higher", "numeric_value": "1.25", "printed_value": "1.25", "unit": "unitless"}},
                {"id": "res-synth-auroc-oob", "kind": "result", "name": "Synth AUROC", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-synth"}], "attributes": {"metric": "auroc", "metric_direction": "higher", "numeric_value": "1.25", "printed_value": "1.25", "unit": "fraction"}},
                # LinearKmer fresh beats SynthDNA in Table 1, triggering an ordering conflict vs Study A.
                {"id": "ev-lk", "kind": "evaluation", "name": "LK eval", "description": "e", "links": [{"relation": "system", "target_id": "cfg-linearkmer"}, {"relation": "assessment", "target_id": "pr-new"}, {"relation": "data", "target_id": "ds-new"}], "attributes": {"origin": "author_reported", "split": "test", "source_locator": "Table 1, cond B"}},
                {"id": "res-lk-acc", "kind": "result", "name": "LK acc", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-lk"}], "attributes": {"metric": "accuracy", "metric_direction": "higher", "numeric_value": "80.0", "printed_value": "80.0%", "unit": "percent"}},
                {"id": "res-lk-top5", "kind": "result", "name": "LK top5", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-lk"}], "attributes": {"metric": "top-5-accuracy", "metric_direction": "higher", "numeric_value": "82.0", "printed_value": "82.0%", "unit": "percent"}},
                # Table 2: multi-condition copied rows from Study A trigger paper_compilation.
                {"id": "ev-t2-s", "kind": "evaluation", "name": "T2 Synth", "description": "e", "links": [{"relation": "system", "target_id": "cfg-synth"}, {"relation": "assessment", "target_id": "pr-new"}, {"relation": "data", "target_id": "ds-new"}], "attributes": {"origin": "unreported", "split": "test", "source_locator": "Table 2, cond A"}},
                {"id": "res-t2-s1", "kind": "result", "name": "T2 s1", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-t2-s"}], "attributes": {"metric": "accuracy", "metric_direction": "higher", "numeric_value": "90.0", "printed_value": "90.0%", "unit": "percent"}},
                {"id": "res-t2-s2", "kind": "result", "name": "T2 s2", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-t2-s"}], "attributes": {"metric": "top-5-accuracy", "metric_direction": "higher", "numeric_value": "95.0", "printed_value": "95.0%", "unit": "percent"}},
                {"id": "ev-t2-l", "kind": "evaluation", "name": "T2 LK", "description": "e", "links": [{"relation": "system", "target_id": "cfg-linearkmer"}, {"relation": "assessment", "target_id": "pr-new"}, {"relation": "data", "target_id": "ds-new"}], "attributes": {"origin": "unreported", "split": "test", "source_locator": "Table 2, cond B"}},
                {"id": "res-t2-l1", "kind": "result", "name": "T2 l1", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-t2-l"}], "attributes": {"metric": "accuracy", "metric_direction": "higher", "numeric_value": "60.0", "printed_value": "60.0%", "unit": "percent"}},
                # Table 3: copied/unreported StructFold rows hitting superseded, evidence_concerns, and claim.excluded_evaluations.
                {"id": "ev-stale", "kind": "evaluation", "name": "Stale StructFold", "description": "e", "links": [{"relation": "system", "target_id": "cfg-stale"}, {"relation": "assessment", "target_id": "pr-new"}, {"relation": "data", "target_id": "ds-new"}], "attributes": {"origin": "paper_compilation", "split": "test", "source_locator": "Table 3, cond A"}},
                {"id": "res-stale", "kind": "result", "name": "Stale res", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-stale"}], "attributes": {"metric": "accuracy", "metric_direction": "higher", "numeric_value": "88.8", "printed_value": "88.8%", "unit": "percent"}},
                {"id": "ev-concerned", "kind": "evaluation", "name": "Concerned StructFold", "description": "e", "links": [{"relation": "system", "target_id": "cfg-stale"}, {"relation": "assessment", "target_id": "pr-new"}, {"relation": "data", "target_id": "ds-new"}], "attributes": {"origin": "unreported", "split": "test", "source_locator": "Table 3, cond B"}},
                {"id": "res-concerned", "kind": "result", "name": "Concerned res", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-concerned"}], "attributes": {"metric": "top-5-accuracy", "metric_direction": "higher", "numeric_value": "77.7", "printed_value": "77.7%", "unit": "percent"}},
                {"id": "ev-claim-excl", "kind": "evaluation", "name": "Claim-excluded StructFold", "description": "e", "links": [{"relation": "system", "target_id": "cfg-stale"}, {"relation": "assessment", "target_id": "pr-new"}, {"relation": "data", "target_id": "ds-new"}], "attributes": {"origin": "unreported", "split": "test", "source_locator": "Table 3, cond C"}},
                {"id": "res-claim-excl", "kind": "result", "name": "Claim-excl res", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-claim-excl"}], "attributes": {"metric": "f1", "metric_direction": "higher", "numeric_value": "0.666", "printed_value": "0.666", "unit": "fraction"}},
            ]

            index = kb_paper_pipeline.KnowledgeBaseIndex(conn, "doi:10.9999/newpaper")
            grounded = kb_paper_pipeline.ground_promoted_batch(batch, index)
            findings = kb_paper_pipeline.run_paper_qc(grounded, index)
            conn.close()

            # Check non-overfitted linking and use_case matching via assessed_by, protocol, and task
            self.assertEqual(grounded["config_to_root"]["cfg-synth"], "model-synthdna")
            self.assertEqual(grounded["config_to_root"]["cfg-linearkmer"], "model-linearkmer")
            self.assertNotIn("cfg-ref-no-match", grounded["config_to_root"])
            self.assertNotIn("cfg-composite", grounded["config_to_root"])
            self.assertEqual(grounded["control_roles"]["cfg-oracle"], "oracle_control")
            self.assertEqual(grounded["control_roles"]["cfg-null"], "null_control")
            self.assertEqual(grounded["ds_to_canon"]["ds-new"], "data-promoter-holdout")
            self.assertEqual(grounded["linked_tasks"], ["task-promoter-binary"])
            self.assertEqual([u["id"] for u in grounded["matched_use_cases"]], ["usecase-genomic-promoters"])
            self.assertIn("ev-t2-s", grounded["copied_eval_links"])
            self.assertIn("ev-t2-l", grounded["copied_eval_links"])

            stale_hits = {tuple(f["record_ids"]) for f in findings if f["rule"] == "stale-or-concerned-compilation"}
            self.assertEqual(
                stale_hits,
                {
                    ("res-stale", "res-stale-structfold-acc"),
                    ("res-concerned", "res-concerned-structfold"),
                    ("res-claim-excl", "res-claim-excl-structfold"),
                },
            )
            drift_hits = {f["record_ids"][0] for f in findings if f["rule"] == "cross-study-value-drift"}
            self.assertEqual(drift_hits, {"res-synth-acc", "res-synth-f1", "res-synth-top5", "res-lk-acc"})
            oob_hits = {f["record_ids"][0] for f in findings if f["rule"] == "domain-bounds"}
            self.assertEqual(oob_hits, {"res-synth-oob", "res-synth-auroc-oob"})
            topk_pairs = {tuple(f["record_ids"]) for f in findings if f["rule"] == "topk-monotonicity"}
            self.assertEqual(
                topk_pairs,
                {
                    ("res-synth-top1", "res-synth-top5"),
                    ("res-synth-top1-dup", "res-synth-top5"),
                },
            )
            # Non-digit prefixes in printed_value still extract exact decimal places for GRIM.
            self.assertEqual(kb_paper_pipeline._infer_proportion_and_decimals(83.3, "percent", " 83.3%"), (0.833, 3))
            self.assertEqual(kb_paper_pipeline._infer_proportion_and_decimals(0.834, "fraction", "~.834"), (0.834, 3))

            rules = {f["rule"] for f in findings}
            for expected_rule in {
                "point-outside-ci",
                "domain-bounds",
                "topk-monotonicity",
                "grim-granularity",
                "control-configuration-detected",
                "copied-table-provenance",
                "stale-or-concerned-compilation",
                "cross-study-ordering-conflict",
                "cross-study-value-drift",
                "use-case-pitfall-checklist",
            }:
                self.assertIn(expected_rule, rules, f"Missing expected QC rule: {expected_rule}")

    def test_unified_ground_delegation_and_fixture_with_seeded_parents(self) -> None:
        self.assertFalse(hasattr(kb_paper_pipeline, "_clean_system_label"))
        with tempfile.TemporaryDirectory(prefix="pipe-uni-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            _seed_store(root)

            # Seed checkpoints on SynthDNA, alias on LinearKmer, generic arch ResNet, method CADD,
            # service AlphaFold 3 Server, and a cross-study probe pipeline UTRBERT-3mer.
            models_path = root / "data" / "entities" / "models.jsonl"
            models = [json.loads(l) for l in models_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            for m in models:
                if m["id"] == "model-synthdna":
                    m["attributes"]["checkpoints"] = [{"checkpoint": "SynthDNA-Base"}, {"checkpoint": "SynthDNA-Large"}]
                elif m["id"] == "model-linearkmer":
                    m["attributes"]["aliases"] = ["LinearKmer-Ref"]
            models.append(
                {
                    "id": "model-resnet-tape",
                    "kind": "model",
                    "name": "TAPE ResNet",
                    "description": "TAPE ResNet.",
                    "status": "source_checked",
                    "facets": {},
                    "source_ids": ["source-11111111111111111111"],
                    "links": [],
                    "attributes": {"reported_name": "ResNet"},
                }
            )
            models.extend(
                [
                    {
                        "id": "method-cadd",
                        "kind": "method",
                        "name": "CADD",
                        "description": "CADD score.",
                        "status": "source_checked",
                        "facets": {},
                        "source_ids": ["source-11111111111111111111"],
                        "links": [],
                        "attributes": {},
                    },
                    {
                        "id": "service-af3",
                        "kind": "service",
                        "name": "AlphaFold 3 Server",
                        "description": "AlphaFold 3 web server.",
                        "status": "discovered",
                        "facets": {},
                        "source_ids": ["source-11111111111111111111"],
                        "links": [],
                        "attributes": {},
                    },
                    {
                        "id": "pipe-utrbert-3mer",
                        "kind": "pipeline",
                        "name": "UTRBERT-3mer",
                        "description": "Probe pipeline.",
                        "status": "source_checked",
                        "facets": {},
                        "source_ids": ["source-11111111111111111111"],
                        "links": [],
                        "attributes": {},
                    },
                ]
            )
            _write_jsonl(models_path, models)

            # 1. Fixture paper with seeded parent models links all 3 configs via ground.py (with checkpoints).
            ing_dir = t / "ing"
            kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=ing_dir, root=root, date_str="2026-12-02")
            res = kb_paper_pipeline.run_paper_pipeline(ingest_dir=ing_dir, out_dir=t / "out", root=root)
            self.assertEqual(res["grounding"]["linked_configurations"], 3)
            self.assertEqual(res["grounding"]["unresolved_configurations"], 0)
            linked_cfgs = {
                r["name"]: r
                for r in (json.loads(l) for l in (t / "out" / "linked_batch.jsonl").read_text(encoding="utf-8").splitlines() if l.strip())
                if r["kind"] == "configuration"
            }
            self.assertEqual(linked_cfgs["SynthDNA-Base"]["attributes"].get("checkpoint"), "SynthDNA-Base")
            self.assertEqual(linked_cfgs["SynthDNA-Large"]["attributes"].get("checkpoint"), "SynthDNA-Large")

            # 2. Direct ground_promoted_batch test with tightened control roles, method/service, generic arch, and probe pipeline.
            conn = sqlite3.connect(":memory:")
            orig = Path.cwd()
            try:
                import os
                os.chdir(root)
                kb_migrate.load(conn)
                kb_migrate.derive(conn)
                conn.commit()
            finally:
                os.chdir(orig)
            index = kb_paper_pipeline.KnowledgeBaseIndex(conn, "doi:10.9999/other")
            self.assertFalse(hasattr(index, "root_by_squash"))
            batch = [
                {"id": "c-cadd", "kind": "configuration", "name": "CADD", "description": "c", "links": [], "attributes": {"reported_name": "CADD"}},
                {"id": "c-af3s", "kind": "configuration", "name": "AlphaFold 3 Server", "description": "c", "links": [], "attributes": {"reported_name": "AlphaFold 3 Server"}},
                {"id": "c-resnet", "kind": "configuration", "name": "ResNet", "description": "c", "links": [], "attributes": {"reported_name": "ResNet"}},
                {"id": "c-utr", "kind": "configuration", "name": "UTRBERT-3mer", "description": "c", "links": [], "attributes": {"reported_name": "UTRBERT-3mer"}},
                {"id": "c-simclr", "kind": "configuration", "name": "SimCLR + random forest", "description": "c", "links": [], "attributes": {"reported_name": "SimCLR + random forest"}},
                {"id": "c-ri", "kind": "configuration", "name": "Random-Init", "description": "c", "links": [], "attributes": {"reported_name": "Random-Init"}},
                {"id": "c-rf", "kind": "configuration", "name": "Random Forest", "description": "c", "links": [], "attributes": {"reported_name": "Random Forest"}},
                {"id": "c-rand", "kind": "configuration", "name": "Random", "description": "c", "links": [], "attributes": {"reported_name": "Random"}},
            ]
            grounded = kb_paper_pipeline.ground_promoted_batch(batch, index)
            conn.close()
            self.assertEqual(grounded["config_to_root"]["c-cadd"], "method-cadd")
            self.assertEqual(grounded["config_to_root"]["c-af3s"], "service-af3")
            self.assertNotIn("c-resnet", grounded["config_to_root"])
            self.assertNotIn("c-utr", grounded["config_to_root"])
            self.assertEqual(grounded["control_roles"], {"c-rand": "null_control"})
            self.assertNotIn("c-simclr", grounded["control_roles"])
            self.assertNotIn("c-ri", grounded["control_roles"])
            self.assertNotIn("c-rf", grounded["control_roles"])

    def test_printed_x100_domain_bounds_and_drift(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pipe-x100-") as tmp:
            t = Path(tmp)
            root = t / "store"
            _init_temp_git_store(root)
            _seed_store(root)
            res_path = root / "data" / "evidence" / "results" / "0.jsonl"
            prior_rows = [json.loads(l) for l in res_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            prior_rows.append(
                {
                    "id": "res-prior-synthdna-auprc",
                    "kind": "result",
                    "name": "SynthDNA AUPRC 0.423",
                    "description": "Prior unit-interval AUPRC.",
                    "status": "source_checked",
                    "facets": {},
                    "source_ids": ["source-11111111111111111111"],
                    "links": [{"relation": "evaluation", "target_id": "eval-prior-synthdna"}],
                    "attributes": {"metric": "auprc", "metric_direction": "higher", "numeric_value": "0.423", "printed_value": "0.423", "unit": "unitless"},
                }
            )
            _write_jsonl(res_path, prior_rows)

            conn = sqlite3.connect(":memory:")
            orig = Path.cwd()
            try:
                import os
                os.chdir(root)
                kb_migrate.load(conn)
                kb_migrate.derive(conn)
                conn.commit()
            finally:
                os.chdir(orig)

            batch = [
                {"id": "cfg-s", "kind": "configuration", "name": "SynthDNA", "description": "s", "links": [], "attributes": {"reported_name": "SynthDNA"}},
                {"id": "ds-new", "kind": "dataset_subset", "name": "PromoterHoldout", "description": "Subset", "links": [], "attributes": {"condition": "PromoterHoldout"}},
                {"id": "pr-new", "kind": "protocol", "name": "Table 1 PromoterHoldout", "description": "Table 1", "links": [], "attributes": {"task_link_exemption": "unlinked"}},
                {"id": "ev-s", "kind": "evaluation", "name": "SynthDNA eval", "description": "e", "links": [{"relation": "system", "target_id": "cfg-s"}, {"relation": "assessment", "target_id": "pr-new"}, {"relation": "data", "target_id": "ds-new"}], "attributes": {"origin": "author_reported", "split": "test", "source_locator": "Table 1, row SynthDNA"}},
                {"id": "r-x100-ok", "kind": "result", "name": "Synth AUPRC x100", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-s"}], "attributes": {"metric": "auprc", "metric_direction": "higher", "numeric_value": "42.3", "printed_value": "42.3", "unit": "unitless", "unit_detail": "printed x100"}},
                {"id": "r-x100-drift", "kind": "result", "name": "Synth AUPRC x100 drift", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-s"}], "attributes": {"metric": "auprc", "metric_direction": "higher", "numeric_value": "75.0", "printed_value": "75.0", "unit": "unitless", "unit_detail": "printed x100"}},
                {"id": "r-x100-oob", "kind": "result", "name": "Synth AUPRC x100 oob", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-s"}], "attributes": {"metric": "auprc", "metric_direction": "higher", "numeric_value": "104.5", "printed_value": "104.5", "unit": "unitless", "unit_detail": "printed x100"}},
                {"id": "r-plain-oob", "kind": "result", "name": "Synth AUROC plain oob", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-s"}], "attributes": {"metric": "auroc", "metric_direction": "higher", "numeric_value": "42.3", "printed_value": "42.3", "unit": "unitless"}},
            ]
            index = kb_paper_pipeline.KnowledgeBaseIndex(conn, "doi:10.9999/newpaper")
            grounded = kb_paper_pipeline.ground_promoted_batch(batch, index)
            findings = kb_paper_pipeline.run_paper_qc(grounded, index)
            conn.close()

            oob_ids = {f["record_ids"][0] for f in findings if f["rule"] == "domain-bounds"}
            self.assertEqual(oob_ids, {"r-x100-oob", "r-plain-oob"})
            drift_ids = {f["record_ids"][0] for f in findings if f["rule"] == "cross-study-value-drift"}
            self.assertEqual(drift_ids, {"r-x100-drift"})

    def test_modality_and_circular_judge_qc(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pipe-mod-") as tmp:
            root = Path(tmp) / "store"
            _init_temp_git_store(root)
            _seed_store(root)
            conn = sqlite3.connect(":memory:")
            orig = Path.cwd()
            try:
                import os
                os.chdir(root)
                kb_migrate.load(conn)
                kb_migrate.derive(conn)
                conn.commit()
            finally:
                os.chdir(orig)

            batch = [
                {"id": "cfg-a", "kind": "configuration", "name": "HyInv-Proto", "description": "m", "links": [], "attributes": {"reported_name": "HyInv-Proto"}},
                {"id": "ev-judge", "kind": "evaluator", "name": "ESMFold2 self-consistency", "description": "j", "links": [], "attributes": {"evidence_modality": "in_silico_proxy", "judge_evaluator_id": "esmfold2", "judge_shares_training_reward": True}},
                {"id": "ds-bind", "kind": "dataset", "name": "CXCR4 Binder Set", "description": "d", "links": [], "attributes": {}},
                {"id": "pr-proxy", "kind": "protocol", "name": "In-silico refolding hit rate", "description": "p", "links": [{"relation": "evaluator", "target_id": "ev-judge"}], "attributes": {"task_link_exemption": "unlinked", "evidence_modality": "in_silico_proxy", "judge_shares_training_reward": True}},
                {"id": "pr-proxy-nojudge", "kind": "protocol", "name": "Unattributed refolding yield", "description": "p", "links": [], "attributes": {"task_link_exemption": "unlinked", "evidence_modality": "in_silico_proxy"}},
                {"id": "pr-wet", "kind": "protocol", "name": "SPR wet-lab hit rate", "description": "p", "links": [], "attributes": {"task_link_exemption": "unlinked", "evidence_modality": "wet_lab_assay"}},
                {"id": "e1", "kind": "evaluation", "name": "e1", "description": "e", "links": [{"relation": "system", "target_id": "cfg-a"}, {"relation": "assessment", "target_id": "pr-proxy"}, {"relation": "data", "target_id": "ds-bind"}], "attributes": {"origin": "author_reported"}},
                {"id": "e2", "kind": "evaluation", "name": "e2", "description": "e", "links": [{"relation": "system", "target_id": "cfg-a"}, {"relation": "assessment", "target_id": "pr-proxy-nojudge"}, {"relation": "data", "target_id": "ds-bind"}], "attributes": {"origin": "author_reported"}},
                {"id": "e3", "kind": "evaluation", "name": "e3", "description": "e", "links": [{"relation": "system", "target_id": "cfg-a"}, {"relation": "assessment", "target_id": "pr-wet"}, {"relation": "data", "target_id": "ds-bind"}], "attributes": {"origin": "author_reported"}},
                {"id": "r1", "kind": "result", "name": "r1", "description": "r", "links": [{"relation": "evaluation", "target_id": "e1"}], "attributes": {"metric": "hit-rate", "metric_direction": "higher", "numeric_value": "3.43", "printed_value": "3.43%", "unit": "percent"}},
                {"id": "r2", "kind": "result", "name": "r2", "description": "r", "links": [{"relation": "evaluation", "target_id": "e2"}], "attributes": {"metric": "hit-rate", "metric_direction": "higher", "numeric_value": "1.14", "printed_value": "1.14%", "unit": "percent"}},
                {"id": "r3", "kind": "result", "name": "r3", "description": "r", "links": [{"relation": "evaluation", "target_id": "e3"}], "attributes": {"metric": "hit-rate", "metric_direction": "higher", "numeric_value": "2.00", "printed_value": "2.00%", "unit": "percent"}},
            ]
            index = kb_paper_pipeline.KnowledgeBaseIndex(conn, "doi:10.9999/modality")
            grounded = kb_paper_pipeline.ground_promoted_batch(batch, index)
            findings = kb_paper_pipeline.run_paper_qc(grounded, index)
            conn.close()

            by_rule = {}
            for f in findings:
                by_rule.setdefault(f["rule"], []).append(f)
            self.assertIn("circular-in-silico-judge", by_rule)
            self.assertEqual({f["record_ids"][0] for f in by_rule["circular-in-silico-judge"]}, {"ev-judge", "pr-proxy"})
            self.assertIn("in-silico-proxy-missing-judge", by_rule)
            self.assertEqual(by_rule["in-silico-proxy-missing-judge"][0]["record_ids"][0], "pr-proxy-nojudge")
            self.assertIn("mixed-evidence-modality", by_rule)
            self.assertEqual(by_rule["mixed-evidence-modality"][0]["details"]["dataset"], "ds-bind")

    def test_mismatched_denominator_and_pooled_cohorts_qc(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pipe-denom-") as tmp:
            root = Path(tmp) / "store"
            _init_temp_git_store(root)
            _seed_store(root)
            conn = sqlite3.connect(":memory:")
            orig = Path.cwd()
            try:
                import os
                os.chdir(root)
                kb_migrate.load(conn)
                kb_migrate.derive(conn)
                conn.commit()
            finally:
                os.chdir(orig)

            batch = [
                {"id": "c-yang", "kind": "configuration", "name": "Yang-Server", "description": "m", "links": [], "attributes": {"reported_name": "Yang-Server"}},
                {"id": "c-af3", "kind": "configuration", "name": "AlphaFold 3", "description": "m", "links": [], "attributes": {"reported_name": "AlphaFold 3"}},
                {"id": "c-colab", "kind": "configuration", "name": "ColabFold", "description": "m", "links": [], "attributes": {"reported_name": "ColabFold"}},
                {"id": "ds-casp16", "kind": "dataset", "name": "CASP16 Public Domains", "description": "d", "links": [], "attributes": {"canonical_test_n": 75, "pooled_cohorts": ["SAbDab2-88", "Ab-FoldBench-112"]}},
                {"id": "pr-casp16", "kind": "protocol", "name": "CASP16 Table 1", "description": "p", "links": [], "attributes": {"task_link_exemption": "unlinked"}},
                {"id": "e-yang", "kind": "evaluation", "name": "ey", "description": "e", "links": [{"relation": "system", "target_id": "c-yang"}, {"relation": "assessment", "target_id": "pr-casp16"}, {"relation": "data", "target_id": "ds-casp16"}], "attributes": {"origin": "author_reported", "split": "test", "evaluated_n": 75}},
                {"id": "e-af3", "kind": "evaluation", "name": "ea", "description": "e", "links": [{"relation": "system", "target_id": "c-af3"}, {"relation": "assessment", "target_id": "pr-casp16"}, {"relation": "data", "target_id": "ds-casp16"}], "attributes": {"origin": "author_reported", "split": "test", "evaluated_n": 73}},
                {"id": "e-colab", "kind": "evaluation", "name": "ec", "description": "e", "links": [{"relation": "system", "target_id": "c-colab"}, {"relation": "assessment", "target_id": "pr-casp16"}, {"relation": "data", "target_id": "ds-casp16"}], "attributes": {"origin": "author_reported", "split": "test", "coverage": {"evaluated": 60, "relevant": 75}}},
                {"id": "ry", "kind": "result", "name": "ry", "description": "r", "links": [{"relation": "evaluation", "target_id": "e-yang"}], "attributes": {"metric": "tm-score", "metric_direction": "higher", "numeric_value": "0.81", "printed_value": "0.81", "unit": "unitless"}},
                {"id": "ra", "kind": "result", "name": "ra", "description": "r", "links": [{"relation": "evaluation", "target_id": "e-af3"}], "attributes": {"metric": "tm-score", "metric_direction": "higher", "numeric_value": "0.79", "printed_value": "0.79", "unit": "unitless"}},
                {"id": "rc", "kind": "result", "name": "rc", "description": "r", "links": [{"relation": "evaluation", "target_id": "e-colab"}], "attributes": {"metric": "tm-score", "metric_direction": "higher", "numeric_value": "0.74", "printed_value": "0.74", "unit": "unitless"}},
            ]
            index = kb_paper_pipeline.KnowledgeBaseIndex(conn, "doi:10.9999/denom")
            grounded = kb_paper_pipeline.ground_promoted_batch(batch, index)
            findings = kb_paper_pipeline.run_paper_qc(grounded, index)
            conn.close()

            denom_hits = [f for f in findings if f["rule"] == "mismatched-row-denominator"]
            self.assertGreaterEqual(len(denom_hits), 3)
            row_hit_ids = {f["record_ids"][0] for f in denom_hits if "missing_n" in f["details"]}
            self.assertEqual(row_hit_ids, {"ra", "rc"})
            pooled_hits = [f for f in findings if f["rule"] == "pooled-multi-cohort"]
            self.assertEqual(len(pooled_hits), 1)
            self.assertEqual(pooled_hits[0]["details"]["missing_sub_cohorts"], ["SAbDab2-88", "Ab-FoldBench-112"])

    def test_split_license_and_http_probe_qc(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pipe-lic-") as tmp:
            root = Path(tmp) / "store"
            _init_temp_git_store(root)
            _seed_store(root)
            conn = sqlite3.connect(":memory:")
            orig = Path.cwd()
            try:
                import os
                os.chdir(root)
                kb_migrate.load(conn)
                kb_migrate.derive(conn)
                conn.commit()
            finally:
                os.chdir(orig)

            batch = [
                {
                    "id": "m-regbench",
                    "kind": "model",
                    "name": "AlphaGemini",
                    "description": "Mixed MIT code and 404 repo + non-commercial weights",
                    "links": [],
                    "attributes": {
                        "code_license": "MIT",
                        "weights_license": "AlphaGenome Non-Commercial",
                        "weights_access": "public_unauthenticated",
                        "repo_url": "https://github.com/example/regbench-missing",
                    },
                },
                {
                    "id": "m-pdlm",
                    "kind": "model",
                    "name": "PDLM",
                    "description": "Private 401 weights and pending license",
                    "links": [],
                    "attributes": {
                        "code_license": "LICENSE_PENDING",
                        "weights_access": "public_unauthenticated",
                        "weights_url": "https://huggingface.co/example/pdlm-private",
                    },
                },
                {
                    "id": "m-zo1",
                    "kind": "model",
                    "name": "Zo-1",
                    "description": "Gated approval form",
                    "links": [],
                    "attributes": {
                        "code_license": "MIT",
                        "weights_access": "gated_approval",
                        "weights_url": "https://huggingface.co/example/zo1-gated",
                    },
                },
                {
                    "id": "m-clean",
                    "kind": "model",
                    "name": "OpenModel",
                    "description": "Clean MIT open weights",
                    "links": [],
                    "attributes": {
                        "code_license": "MIT",
                        "weights_license": "MIT",
                        "weights_access": "public_unauthenticated",
                        "weights_url": "https://huggingface.co/example/open-model",
                    },
                },
            ]
            status_map = {
                "https://github.com/example/regbench-missing": 404,
                "https://huggingface.co/example/pdlm-private": 401,
                "https://huggingface.co/example/zo1-gated": 403,
                "https://huggingface.co/example/open-model": 200,
            }
            urls = [
                url
                for r in batch
                for _, url in kb_paper_pipeline._collect_artifact_urls(r["attributes"])
            ]
            probes = kb_paper_pipeline.probe_artifact_urls(urls, fetcher=lambda u: status_map[u])

            index = kb_paper_pipeline.KnowledgeBaseIndex(conn, "doi:10.9999/lic")
            grounded = kb_paper_pipeline.ground_promoted_batch(batch, index)
            findings = kb_paper_pipeline.run_paper_qc(grounded, index, probe_results=probes)
            conn.close()

            lic_hits = {f["record_ids"][0]: f for f in findings if f["rule"] == "artifact-access-or-license-mismatch"}
            self.assertEqual(set(lic_hits), {"m-regbench", "m-pdlm", "m-zo1"})
            self.assertEqual(lic_hits["m-regbench"]["severity"], "high")
            self.assertEqual(lic_hits["m-pdlm"]["severity"], "high")
            self.assertEqual(lic_hits["m-zo1"]["severity"], "high")

    def test_transitive_upstream_overlap_and_knowledge_cutoff_qc(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pipe-up-") as tmp:
            root = Path(tmp) / "store"
            _init_temp_git_store(root)
            _seed_store(root)
            conn = sqlite3.connect(":memory:")
            orig = Path.cwd()
            try:
                import os
                os.chdir(root)
                kb_migrate.load(conn)
                kb_migrate.derive(conn)
                conn.commit()
            finally:
                os.chdir(orig)

            batch = [
                {"id": "ds-target", "kind": "dataset", "name": "Spectraverse-CASP17", "description": "t", "links": [], "attributes": {"benchmark_release_date": "2024-06-01"}},
                {"id": "up-iceberg", "kind": "model", "name": "ICEBERG 2.1", "description": "u", "links": [{"relation": "trained_on", "target_id": "ds-target"}], "attributes": {"upstream_overlap": {"exact_overlap_pct": 36.56}}},
                {"id": "cfg-rerank", "kind": "configuration", "name": "MS-AGG Reranker", "description": "r", "links": [{"relation": "uses_upstream_component", "target_id": "up-iceberg"}], "attributes": {"reported_name": "MS-AGG Reranker", "knowledge_cutoff_date": "2025-10-01"}},
                {"id": "pr-up", "kind": "protocol", "name": "Table 2", "description": "p", "links": [], "attributes": {"task_link_exemption": "unlinked"}},
                {"id": "ev-up", "kind": "evaluation", "name": "MS-AGG eval", "description": "e", "links": [{"relation": "system", "target_id": "cfg-rerank"}, {"relation": "assessment", "target_id": "pr-up"}, {"relation": "data", "target_id": "ds-target"}], "attributes": {"origin": "author_reported", "split": "test"}},
                {"id": "r-up", "kind": "result", "name": "MS-AGG score", "description": "r", "links": [{"relation": "evaluation", "target_id": "ev-up"}], "attributes": {"metric": "top-1-accuracy", "metric_direction": "higher", "numeric_value": "71.2", "printed_value": "71.2%", "unit": "percent"}},
            ]
            index = kb_paper_pipeline.KnowledgeBaseIndex(conn, "doi:10.9999/upstream")
            grounded = kb_paper_pipeline.ground_promoted_batch(batch, index)
            findings = kb_paper_pipeline.run_paper_qc(grounded, index)
            conn.close()

            rules = {f["rule"] for f in findings}
            self.assertIn("transitive-upstream-overlap", rules)
            self.assertIn("knowledge-cutoff-postdates-benchmark", rules)

    def test_structured_metric_parameters_and_cross_study_guard_qc(self) -> None:
        with tempfile.TemporaryDirectory(prefix="pipe-mp-") as tmp:
            root = Path(tmp) / "store"
            _init_temp_git_store(root)
            _seed_store(root)
            res_path = root / "data" / "evidence" / "results" / "0.jsonl"
            prior_rows = [json.loads(l) for l in res_path.read_text(encoding="utf-8").splitlines() if l.strip()]
            prior_rows.append(
                {
                    "id": "res-prior-pearson-unpert",
                    "kind": "result",
                    "name": "SynthDNA Pearson unperturbed_control 0.73",
                    "description": "Prior unperturbed_control Pearson delta.",
                    "status": "source_checked",
                    "facets": {},
                    "source_ids": ["source-11111111111111111111"],
                    "links": [{"relation": "evaluation", "target_id": "eval-prior-synthdna"}],
                    "attributes": {
                        "metric": "pearson-r",
                        "metric_direction": "higher",
                        "numeric_value": "0.73",
                        "printed_value": "0.73",
                        "unit": "unitless",
                        "metric_parameters": {"reference_baseline": "unperturbed_control"},
                    },
                }
            )
            _write_jsonl(res_path, prior_rows)

            conn = sqlite3.connect(":memory:")
            orig = Path.cwd()
            try:
                import os
                os.chdir(root)
                kb_migrate.load(conn)
                kb_migrate.derive(conn)
                conn.commit()
            finally:
                os.chdir(orig)

            batch = [
                {"id": "cfg-sd", "kind": "configuration", "name": "SynthDNA", "description": "s", "links": [], "attributes": {"reported_name": "SynthDNA"}},
                {"id": "cfg-base", "kind": "configuration", "name": "GPT-6.1", "description": "g", "links": [], "attributes": {"reported_name": "GPT-6.1"}},
                {"id": "ds-mp", "kind": "dataset_subset", "name": "PromoterHoldout", "description": "Subset", "links": [], "attributes": {"condition": "PromoterHoldout"}},
                {"id": "pr-mp", "kind": "protocol", "name": "Table 3", "description": "t", "links": [], "attributes": {"task_link_exemption": "unlinked"}},
                {"id": "ev-cent", "kind": "evaluation", "name": "centroid eval", "description": "e", "links": [{"relation": "system", "target_id": "cfg-sd"}, {"relation": "assessment", "target_id": "pr-mp"}, {"relation": "data", "target_id": "ds-mp"}], "attributes": {"origin": "author_reported", "split": "test"}},
                {"id": "ev-k10", "kind": "evaluation", "name": "pass@10 eval", "description": "e", "links": [{"relation": "system", "target_id": "cfg-base"}, {"relation": "assessment", "target_id": "pr-mp"}, {"relation": "data", "target_id": "ds-mp"}], "attributes": {"origin": "author_reported", "split": "test"}},
                {
                    "id": "r-cent",
                    "kind": "result",
                    "name": "Pearson centroid 0.00",
                    "description": "r",
                    "links": [{"relation": "evaluation", "target_id": "ev-cent"}],
                    "attributes": {
                        "metric": "pearson-r",
                        "metric_direction": "higher",
                        "numeric_value": "0.00",
                        "printed_value": "0.00",
                        "unit": "unitless",
                        "metric_parameters": {
                            "reference_baseline": "perturbation_centroid",
                            "eval_precision": "BF16",
                            "eval_precision_matches_package_default": False,
                        },
                    },
                },
                {
                    "id": "r-k1",
                    "kind": "result",
                    "name": "Pass@1",
                    "description": "r",
                    "links": [{"relation": "evaluation", "target_id": "ev-cent"}],
                    "attributes": {
                        "metric": "success-rate",
                        "metric_direction": "higher",
                        "numeric_value": "0.19",
                        "printed_value": "19.0%",
                        "unit": "fraction",
                        "metric_parameters": {"attempt_budget_k": 1},
                    },
                },
                {
                    "id": "r-k10",
                    "kind": "result",
                    "name": "Pass@10",
                    "description": "r",
                    "links": [{"relation": "evaluation", "target_id": "ev-k10"}],
                    "attributes": {
                        "metric": "success-rate",
                        "metric_direction": "higher",
                        "numeric_value": "0.66",
                        "printed_value": "66.0%",
                        "unit": "fraction",
                        "metric_parameters": {"attempt_budget_k": 10},
                    },
                },
            ]
            index = kb_paper_pipeline.KnowledgeBaseIndex(conn, "doi:10.9999/mp")
            grounded = kb_paper_pipeline.ground_promoted_batch(batch, index)
            findings = kb_paper_pipeline.run_paper_qc(grounded, index)
            conn.close()

            rules = {f["rule"] for f in findings}
            self.assertIn("eval-precision-default-mismatch", rules)
            self.assertIn("metric-parameter-mismatch", rules)
            # Incompatible reference_baseline (perturbation_centroid vs unperturbed_control) must NOT trigger cross-study drift.
            self.assertNotIn("cross-study-value-drift", rules)


if __name__ == "__main__":
    unittest.main()

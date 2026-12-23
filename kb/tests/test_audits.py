"""Unit tests for the kb/audits content audit pack and runner."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import sqlite3
import tempfile
import unittest
import zipfile
from pathlib import Path

from kb import audit
from kb.audits import Audit, AuditContext, AuditResult, Finding, finding_id
from kb.audits.duplicate_evaluation_metric import AUDIT as DUPLICATE_EVALUATION_METRIC
from kb.audits.folds_share_identifiers import AUDIT as FOLDS_SHARE_IDENTIFIERS
from kb.audits.forbidden_use_case_tie import AUDIT as FORBIDDEN_USE_CASE_TIE
from kb.audits.mislabeled_model_kind import AUDIT as MISLABELED_MODEL_KIND
from kb.audits.non_parameter_size import AUDIT as NON_PARAMETER_SIZE
from kb.audits.placeholder_or_contradictory_value import AUDIT as PLACEHOLDER_OR_CONTRADICTORY_VALUE
from kb.audits.setting_class_mismatch import AUDIT as SETTING_CLASS_MISMATCH
from kb.audits.split_studies import AUDIT as SPLIT_STUDIES
from kb.audits.unparented_configurations import AUDIT as UNPARENTED_CONFIGURATIONS
from kb.audits.version_cell_drift import AUDIT as VERSION_CELL_DRIFT


def create_schema(db: sqlite3.Connection, include_curation: bool = True) -> None:
    """Create the minimal knowledge-base schema needed by content audits."""
    db.executescript(
        """
        CREATE TABLE record (
            id TEXT PRIMARY KEY,
            kind TEXT NOT NULL,
            name TEXT,
            description TEXT,
            status TEXT NOT NULL,
            facets TEXT DEFAULT '[]',
            attribute_order TEXT DEFAULT '[]',
            extra TEXT DEFAULT '{}',
            top_extra TEXT DEFAULT '{}'
        );
        CREATE TABLE record_source (
            record_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            source_id TEXT NOT NULL
        );
        CREATE TABLE link (
            from_id TEXT NOT NULL,
            position INTEGER NOT NULL,
            relation TEXT NOT NULL,
            to_id TEXT NOT NULL,
            extra TEXT DEFAULT '{}'
        );
        CREATE TABLE source (
            id TEXT PRIMARY KEY,
            url TEXT,
            artifact_url TEXT,
            doi TEXT,
            sha256 TEXT,
            media_type TEXT,
            retrieved_at TEXT,
            version TEXT,
            licence TEXT,
            publication_status TEXT
        );
        CREATE TABLE source_study (
            source_id TEXT PRIMARY KEY,
            study_id TEXT NOT NULL
        );
        CREATE TABLE system (
            id TEXT PRIMARY KEY,
            tier TEXT,
            entity_level TEXT,
            reported_name TEXT,
            version TEXT,
            checkpoint TEXT,
            configuration_type TEXT,
            reported_configuration TEXT,
            parameters_text TEXT,
            training_setting TEXT,
            representation TEXT,
            head TEXT,
            access TEXT,
            licence TEXT,
            training_data TEXT,
            profile TEXT,
            run_guide TEXT,
            parent_id TEXT,
            root_id TEXT
        );
        CREATE TABLE assessment (
            id TEXT PRIMARY KEY,
            tier TEXT,
            metric TEXT,
            direction TEXT,
            unit TEXT,
            metric_qualifier TEXT,
            aggregation TEXT,
            protocol_text TEXT,
            dataset_text TEXT,
            task_text TEXT,
            version TEXT,
            splits TEXT,
            scope_note TEXT,
            profile TEXT,
            run_guide TEXT,
            run_recipes TEXT,
            run_documentation TEXT
        );
        CREATE TABLE evaluation (
            id TEXT PRIMARY KEY,
            origin TEXT,
            protocol_text TEXT,
            version TEXT,
            adaptation TEXT,
            conditions TEXT,
            comparison TEXT,
            source_locator TEXT,
            system_id TEXT,
            assessment_id TEXT
        );
        CREATE TABLE observation (
            id TEXT PRIMARY KEY,
            metric TEXT,
            direction TEXT,
            unit TEXT,
            unit_detail TEXT,
            value_text TEXT,
            printed_value TEXT,
            metric_qualifier TEXT,
            aggregation TEXT,
            scoring_conditions TEXT,
            uncertainty TEXT,
            source_locator TEXT,
            source_table TEXT,
            value REAL,
            evaluation_id TEXT,
            study_id TEXT
        );
        CREATE TABLE claim (
            id TEXT PRIMARY KEY,
            field TEXT,
            value TEXT,
            previous_value TEXT,
            target_id TEXT,
            relevance TEXT,
            rationale TEXT,
            source_locator TEXT
        );
        CREATE TABLE use_case (
            id TEXT PRIMARY KEY,
            tier TEXT,
            slug TEXT,
            question TEXT,
            decision TEXT
        );
        """
    )
    if include_curation:
        db.executescript(
            """
            CREATE TABLE setting (
                id TEXT PRIMARY KEY,
                name TEXT,
                definition TEXT,
                cluster TEXT,
                task_id TEXT,
                basis TEXT
            );
            CREATE TABLE protocol_setting (
                protocol_id TEXT NOT NULL,
                setting_id TEXT NOT NULL,
                grade TEXT NOT NULL,
                metric TEXT,
                differences TEXT,
                why TEXT,
                basis TEXT
            );
            CREATE TABLE grounding (
                observation_id TEXT PRIMARY KEY,
                system_key TEXT,
                system_label TEXT,
                system_basis TEXT,
                adaptation TEXT,
                subset TEXT,
                subset_basis TEXT,
                confidence TEXT
            );
            CREATE VIEW setting_observation_v AS
            SELECT ps.setting_id, ps.grade, o.id, o.metric, o.direction, o.unit,
                   o.value, o.printed_value, o.metric_qualifier, o.aggregation,
                   o.scoring_conditions, o.source_locator, r.status, o.study_id,
                   o.evaluation_id, e.origin, e.adaptation, e.system_id,
                   sys.root_id, sr.name AS system_name, rr.name AS root_name,
                   rr.kind AS root_kind, e.assessment_id, ar.kind AS assessment_kind,
                   ar.name AS assessment_name
            FROM protocol_setting ps
            JOIN evaluation e ON e.assessment_id = ps.protocol_id
            JOIN observation o ON o.evaluation_id = e.id
            JOIN record r ON r.id = o.id
            JOIN system sys ON sys.id = e.system_id
            JOIN record sr ON sr.id = e.system_id
            LEFT JOIN record rr ON rr.id = sys.root_id
            JOIN record ar ON ar.id = e.assessment_id;
            """
        )


def add_source(
    db: sqlite3.Connection,
    sid: str,
    name: str,
    url: str,
    doi: str | None = None,
    study_id: str | None = None,
    extra: dict | None = None,
    status: str = "source_checked",
) -> None:
    db.execute(
        "INSERT INTO record (id, kind, name, status, extra) VALUES (?, 'source', ?, ?, ?)",
        (sid, name, status, json.dumps(extra or {})),
    )
    db.execute(
        "INSERT INTO source (id, url, doi) VALUES (?, ?, ?)",
        (sid, url, doi),
    )
    db.execute(
        "INSERT INTO source_study (source_id, study_id) VALUES (?, ?)",
        (sid, study_id or sid),
    )


def add_result(
    db: sqlite3.Connection,
    res_id: str,
    eval_id: str,
    sys_id: str,
    assess_id: str,
    metric: str,
    unit: str,
    val: float | None,
    printed: str | None,
    qual: str | None = None,
    sources: list[str] | None = None,
    extra: dict | None = None,
    name: str | None = None,
) -> None:
    if not db.execute("SELECT 1 FROM record WHERE id = ?", (eval_id,)).fetchone():
        db.execute("INSERT INTO record (id, kind, name, status) VALUES (?, 'evaluation', ?, 'source_checked')", (eval_id, eval_id))
        db.execute(
            "INSERT INTO evaluation (id, system_id, assessment_id) VALUES (?, ?, ?)",
            (eval_id, sys_id, assess_id),
        )
    db.execute(
        "INSERT INTO record (id, kind, name, status, extra) VALUES (?, 'result', ?, 'source_checked', ?)",
        (res_id, name or res_id, json.dumps(extra or {})),
    )
    db.execute(
        """
        INSERT INTO observation (id, metric, unit, value, printed_value, metric_qualifier, evaluation_id, study_id)
        VALUES (?, ?, ?, ?, ?, ?, ?, 'st1')
        """,
        (res_id, metric, unit, val, printed, qual, eval_id),
    )
    for pos, sid in enumerate(sources or []):
        db.execute("INSERT INTO record_source (record_id, position, source_id) VALUES (?, ?, ?)", (res_id, pos, sid))


class AuditUnitTests(unittest.TestCase):
    def _mem_db(self, include_curation: bool = True) -> sqlite3.Connection:
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        create_schema(db, include_curation=include_curation)
        return db

    def test_missing_inputs_return_not_checked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            empty_db = sqlite3.connect(":memory:")
            self.addCleanup(empty_db.close)
            ctx = AuditContext(db=empty_db, root=Path(tmp))
            for a in audit.ALL_AUDITS:
                res = a.run(ctx)
                self.assertEqual(res.status, "not checked", f"{a.id} did not report not checked")
                self.assertTrue(res.reason)

    def test_split_studies_and_inflation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = self._mem_db()
            add_source(db, "s-pre-v1", "Paper Alpha Study", "https://arxiv.org/abs/2501.00001v1", study_id="st-a")
            add_source(db, "s-pre-v2", "Paper Alpha Study", "https://arxiv.org/abs/2501.00001v2", study_id="st-b")
            # Near miss: linked by companion_of.
            add_source(db, "s-main", "Companion Work", "https://pmc.ncbi.nlm.nih.gov/articles/PMC1/", study_id="st-c")
            add_source(db, "s-supp", "Companion Work: Supplement", "https://doi.org/10.1000/x", doi="10.1000/x", study_id="st-c")
            db.execute("INSERT INTO link (from_id, position, relation, to_id) VALUES ('s-supp', 0, 'companion_of', 's-main')")
            db.execute("INSERT INTO record (id, kind, name, status) VALUES ('m1', 'model', 'M1', 'source_checked')")
            db.execute("INSERT INTO system (id, root_id) VALUES ('m1', 'm1')")
            db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p1', 'protocol', 'P1', 'source_checked')")
            db.execute("INSERT INTO assessment (id) VALUES ('p1')")
            add_result(db, "r1", "e1", "m1", "p1", "auroc", "unitless", 0.8, "0.80", sources=["s-pre-v1"])
            add_result(db, "r2", "e2", "m1", "p1", "auroc", "unitless", 0.81, "0.81", sources=["s-pre-v2"])
            add_result(db, "r3", "e3", "m1", "p1", "auroc", "unitless", 0.82, "0.82", sources=["s-main", "s-supp"])

            disc_path = root / "discrepancies.json"
            disc_path.write_text(
                json.dumps(
                    {
                        "discrepancies": [
                            {
                                "id": "d-1",
                                "resolved": False,
                                "studies": [
                                    {"key": "st-a", "role": "consensus", "source_ids": ["s-pre-v1"]},
                                    {"key": "st-b", "role": "consensus", "source_ids": ["s-pre-v2"]},
                                ],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )
            boards_path = root / "boards.json"
            boards_path.write_text(
                json.dumps(
                    {
                        "boards": [
                            {
                                "use_case_id": "uc1",
                                "studies": {
                                    "st-a": {"source_ids": ["s-pre-v1"]},
                                    "st-b": {"source_ids": ["s-pre-v2"]},
                                },
                                "rows": [{"model_id": "m1", "studies": {"st-a": 1, "st-b": 1}}],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            res = SPLIT_STUDIES.run(AuditContext(db=db, root=root, boards_path=boards_path, discrepancies_path=disc_path))
            self.assertEqual(res.status, "checked")
            self.assertEqual(len(res.findings), 1)
            self.assertEqual(res.findings[0].record_ids, ["s-pre-v1", "s-pre-v2"])
            self.assertEqual(res.summary["discrepancies_inflated"], 1)
            self.assertEqual(res.summary["board_rows_inflated"], 1)

            # Without optional JSONs, inflation must explicitly say "not checked".
            res_no_json = SPLIT_STUDIES.run(AuditContext(db=db, root=root))
            self.assertIn("not checked", str(res_no_json.summary["discrepancies_inflated"]))

    def test_unparented_configurations(self) -> None:
        db = self._mem_db()
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('m1', 'model', 'M1', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('cfg-orphan', 'configuration', 'Orphan', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('cfg-linked', 'configuration', 'Linked', 'source_checked')")
        db.execute("INSERT INTO link (from_id, position, relation, to_id) VALUES ('cfg-linked', 0, 'configuration_of', 'm1')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p1', 'protocol', 'P1', 'source_checked')")
        db.execute("INSERT INTO assessment (id) VALUES ('p1')")
        add_result(db, "r1", "e1", "cfg-orphan", "p1", "auroc", "unitless", 0.7, "0.70")
        add_result(db, "r2", "e2", "cfg-orphan", "p1", "accuracy", "fraction", 0.8, "0.80")
        add_result(db, "r3", "e3", "cfg-linked", "p1", "auroc", "unitless", 0.9, "0.90")

        # A combined system has no single parent model by design.
        db.execute(
            "INSERT INTO record (id, kind, name, status, extra) VALUES ('cfg-combo', 'configuration', 'Combo', 'source_checked', ?)",
            (json.dumps({"combination_rule": "mean of two models"}),),
        )
        add_result(db, "r4", "e4", "cfg-combo", "p1", "auroc", "unitless", 0.9, "0.90")

        res = UNPARENTED_CONFIGURATIONS.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual(len(res.findings), 1)
        self.assertEqual(res.findings[0].record_ids, ["cfg-orphan"])
        self.assertEqual(res.findings[0].values["stranded_results"], 2)

    def test_mislabeled_model_kind(self) -> None:
        db = self._mem_db()
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('bm1', 'benchmark', 'BM1', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('bm2', 'benchmark', 'BM2', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p1', 'protocol', 'P1', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p2', 'protocol', 'P2', 'source_checked')")
        db.execute("INSERT INTO assessment (id) VALUES ('p1'), ('p2')")
        db.execute("INSERT INTO link (from_id, position, relation, to_id) VALUES ('p1', 0, 'part_of', 'bm1'), ('p2', 0, 'part_of', 'bm2')")

        # True positive: single-benchmark model named baseline without profile.
        db.execute(
            "INSERT INTO record (id, kind, name, description, status) VALUES ('mod-base', 'model', 'Bench CNN baseline', 'Simple baseline trained in BM1.', 'source_checked')"
        )
        db.execute("INSERT INTO system (id, root_id) VALUES ('mod-base', 'mod-base')")
        add_result(db, "r1", "e1", "mod-base", "p1", "auroc", "unitless", 0.6, "0.60")

        # Near miss: model scored across two benchmarks.
        db.execute(
            "INSERT INTO record (id, kind, name, description, status) VALUES ('mod-real', 'model', 'RealFM', 'Zero-shot baseline evaluated on BM1 and BM2.', 'source_checked')"
        )
        db.execute(
            "INSERT INTO system (id, root_id, profile) VALUES (?, ?, ?)",
            ("mod-real", "mod-real", '\x00{"family":"FM"}'),
        )
        add_result(db, "r2", "e2", "mod-real", "p1", "auroc", "unitless", 0.85, "0.85")
        add_result(db, "r3", "e3", "mod-real", "p2", "auroc", "unitless", 0.86, "0.86")

        res = MISLABELED_MODEL_KIND.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual([f.values["model_id"] for f in res.findings], ["mod-base"])

    def test_non_parameter_size(self) -> None:
        db = self._mem_db()
        # True positive: token bypasses discrepancies.is_non_parameter_size ("32K-ctx") but means context length.
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('cfg-ctx', 'configuration', 'MyDNA-32K-ctx', 'source_checked')")
        db.execute("INSERT INTO system (id) VALUES ('cfg-ctx')")
        # Near miss: valid 500M parameter checkpoint on Nucleotide Transformer ("NT-v2-500M").
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('cfg-ok', 'configuration', 'NT-v2-500M', 'source_checked')")
        db.execute("INSERT INTO system (id) VALUES ('cfg-ok')")

        res = NON_PARAMETER_SIZE.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual(len(res.findings), 1)
        self.assertEqual(res.findings[0].record_ids, ["cfg-ctx"])
        self.assertEqual(res.findings[0].rule, "context-length")

    def test_version_cell_drift(self) -> None:
        db = self._mem_db()
        add_source(db, "s-v1", "Paper V1", "https://arxiv.org/pdf/2605.19752", study_id="st-v")
        add_source(db, "s-v2", "Paper V2", "https://arxiv.org/pdf/2605.19752v2", study_id="st-v")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('m-shared', 'model', 'SharedRoot', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('sys1', 'configuration', 'DeepSets', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('sys2', 'configuration', 'DeepSet [Paper v2]', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('sys3', 'configuration', 'MIST (other config)', 'source_checked')")
        db.execute("INSERT INTO system (id, root_id) VALUES ('m-shared', 'm-shared'), ('sys1', 'm-shared'), ('sys2', 'm-shared'), ('sys3', 'm-shared')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p-v1', 'protocol', 'MassSpecGym formula split: no formula, R@1', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p-v2', 'protocol', 'MassSpecGym-formula-formula-free R@1', 'source_checked')")
        db.execute("INSERT INTO assessment (id) VALUES ('p-v1'), ('p-v2')")

        add_result(db, "r-v1", "e-v1", "sys1", "p-v1", "top-1-accuracy", "percent", 22.2, "22.2", qual="retrieval", sources=["s-v1"])
        add_result(db, "r-v2", "e-v2", "sys2", "p-v2", "top-1-accuracy", "percent", 4.7, "4.7 ± 0.6", qual="retrieval", sources=["s-v2"])
        # Near miss 1: different configuration under the same root_id must not collide.
        add_result(db, "r-other-cfg", "e-other-cfg", "sys3", "p-v2", "top-1-accuracy", "percent", 99.0, "99.0", qual="retrieval", sources=["s-v2"])
        # Near miss 2: same value on spectraverse.
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p-ok-1', 'protocol', 'SpectraVerse no formula', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p-ok-2', 'protocol', 'SpectraVerse formula-free', 'source_checked')")
        db.execute("INSERT INTO assessment (id) VALUES ('p-ok-1'), ('p-ok-2')")
        add_result(db, "r-ok-1", "e-ok-1", "sys1", "p-ok-1", "top-1-accuracy", "percent", 12.0, "12.0", qual="retrieval", sources=["s-v1"])
        add_result(db, "r-ok-2", "e-ok-2", "sys2", "p-ok-2", "top-1-accuracy", "percent", 12.0, "12.0", qual="retrieval", sources=["s-v2"])

        res = VERSION_CELL_DRIFT.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual(len(res.findings), 1)
        self.assertEqual(res.findings[0].record_ids, ["r-v1", "r-v2"])

    def test_placeholder_or_contradictory_value(self) -> None:
        db = self._mem_db()
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('m1', 'model', 'M1', 'source_checked')")
        db.execute("INSERT INTO system (id) VALUES ('m1')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p1', 'protocol', 'P1', 'source_checked')")
        db.execute("INSERT INTO assessment (id) VALUES ('p1')")

        add_result(db, "r-oom", "e1", "m1", "p1", "auroc", "unitless", 0.0, "OOM")
        add_result(db, "r-diff", "e1", "m1", "p1", "auroc", "unitless", 0.91, "0.52")
        add_result(db, "r-pct", "e1", "m1", "p1", "accuracy", "fraction", 85.4, "85.4")
        # Near miss: rounded within printed precision, and bracketed value explained by scope_note.
        add_result(db, "r-round", "e1", "m1", "p1", "auroc", "unitless", 0.8541, "0.854")
        add_result(
            db,
            "r-bracket",
            "e1",
            "m1",
            "p1",
            "count",
            "count",
            2.0,
            "28 (2)",
            extra={"scope_note": "value in brackets (sex chromosomes)"},
        )

        res = PLACEHOLDER_OR_CONTRADICTORY_VALUE.run(AuditContext(db=db, root=Path(".")))
        got = {(f.rule, f.record_ids[0]) for f in res.findings}
        self.assertEqual(
            got,
            {
                ("placeholder-with-numeric", "r-oom"),
                ("printed-numeric-mismatch", "r-diff"),
                ("percent-as-fraction", "r-pct"),
            },
        )

    def test_setting_class_mismatch(self) -> None:
        db = self._mem_db(include_curation=True)
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('m1', 'model', 'M1', 'source_checked')")
        db.execute("INSERT INTO system (id, root_id) VALUES ('m1', 'm1')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p1', 'protocol', 'P1', 'source_checked')")
        db.execute("INSERT INTO assessment (id) VALUES ('p1')")
        db.execute(
            "INSERT INTO setting (id, name, definition) VALUES ('s-mis', 'ClinVar missense AUROC', 'Human missense SNVs')"
        )
        db.execute(
            "INSERT INTO protocol_setting (protocol_id, setting_id, grade) VALUES ('p1', 's-mis', 'near')"
        )
        add_result(db, "r-bad", "e1", "m1", "p1", "auroc", "unitless", 0.9, "0.90", qual="ClinVar Splice variant subset", name="M1 AUROC, ClinVar Splice")
        add_result(db, "r-ok", "e1", "m1", "p1", "auroc", "unitless", 0.85, "0.85", qual="ClinVar missense SNVs", name="M1 AUROC, ClinVar Missense")

        # A result under a setting the setting table does not hold is passed over.
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p2', 'protocol', 'P2', 'source_checked')")
        db.execute("INSERT INTO assessment (id) VALUES ('p2')")
        db.execute("INSERT INTO protocol_setting (protocol_id, setting_id, grade) VALUES ('p2', 's-gone', 'near')")
        add_result(db, "r-gone", "e2", "m1", "p2", "auroc", "unitless", 0.9, "0.90", qual="Splice variants", name="M1 splice")

        res = SETTING_CLASS_MISMATCH.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual(len(res.findings), 1)
        self.assertEqual(res.findings[0].record_ids, ["r-bad", "s-mis"])

        # Missing curation tables must report "not checked".
        db_no_cur = self._mem_db(include_curation=False)
        res_missing = SETTING_CLASS_MISMATCH.run(AuditContext(db=db_no_cur, root=Path(".")))
        self.assertEqual(res_missing.status, "not checked")

    def test_forbidden_use_case_tie(self) -> None:
        db = self._mem_db()
        db.execute(
            "INSERT INTO record (id, kind, name, status, extra) VALUES ('uc1', 'use_case', 'UC1', 'source_checked', ?)",
            (json.dumps({"exclusions": ["tumour-only calling"]}),),
        )
        db.execute("INSERT INTO use_case (id) VALUES ('uc1')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p-parent', 'protocol', 'Parent Bench', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p-part', 'protocol', 'Part Bench', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p-tumour', 'protocol', 'Illumina tumour-only SNVs', 'source_checked')")
        db.execute("INSERT INTO record (id, kind, name, status) VALUES ('p-clean', 'protocol', 'Matched tumour-normal SNVs', 'source_checked')")
        db.execute("INSERT INTO link (from_id, position, relation, to_id) VALUES ('p-part', 0, 'part_of', 'p-parent')")

        for cid, pid, rel, status in [
            ("c-parent", "p-parent", "direct", "source_checked"),
            ("c-part", "p-part", "direct", "source_checked"),
            ("c-tumour", "p-tumour", "proxy", "source_checked"),
            ("c-clean", "p-clean", "direct", "source_checked"),
            # Near miss: non-active ("excluded") claim should not be flagged.
            ("c-ignored", "p-tumour", "not_relevant", "excluded"),
        ]:
            db.execute("INSERT INTO record (id, kind, name, status) VALUES (?, 'claim', ?, ?)", (cid, cid, status))
            db.execute(
                "INSERT INTO claim (id, field, relevance) VALUES (?, ?, ?)",
                (cid, f"links:assessed_by:{pid}", rel),
            )
            db.execute("INSERT INTO link (from_id, position, relation, to_id) VALUES (?, 0, 'subject', 'uc1')", (cid,))

        res = FORBIDDEN_USE_CASE_TIE.run(AuditContext(db=db, root=Path(".")))
        rules = {f.rule for f in res.findings}
        self.assertEqual(rules, {"parent-and-part", "listed-exclusion"})
        self.assertEqual(len(res.findings), 2)

    def test_forbidden_use_case_tie_reports_a_pair_once_and_skips_a_withdrawn_use_case(self) -> None:
        db = self._mem_db()
        for uc, status in (("uc1", "source_checked"), ("uc-old", "superseded")):
            db.execute("INSERT INTO record (id, kind, name, status) VALUES (?, 'use_case', ?, ?)", (uc, uc, status))
            db.execute("INSERT INTO use_case (id) VALUES (?)", (uc,))
        # A whole and its fold that also name each other as parts: found by the links, then by the names.
        for pid in ("bench-all", "bench-fold-1"):
            db.execute("INSERT INTO record (id, kind, name, status) VALUES (?, 'protocol', ?, 'source_checked')", (pid, pid))
        db.execute("INSERT INTO link (from_id, position, relation, to_id) VALUES ('bench-fold-1', 0, 'part_of', 'bench-all')")
        db.execute("INSERT INTO link (from_id, position, relation, to_id) VALUES ('bench-all', 0, 'part_of', 'bench-fold-1')")
        for cid, pid, uc in (("c-all", "bench-all", "uc1"), ("c-fold", "bench-fold-1", "uc1"), ("c-old", "bench-all", "uc-old")):
            db.execute("INSERT INTO record (id, kind, name, status) VALUES (?, 'claim', ?, 'source_checked')", (cid, cid))
            db.execute("INSERT INTO claim (id, field, relevance) VALUES (?, ?, 'direct')", (cid, f"links:assessed_by:{pid}"))
            db.execute("INSERT INTO link (from_id, position, relation, to_id) VALUES (?, 0, 'subject', ?)", (cid, uc))
        res = FORBIDDEN_USE_CASE_TIE.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual([(f.rule, sorted(f.record_ids)) for f in res.findings], [("parent-and-part", ["c-all", "c-fold", "uc1"])])

    def test_small_audit_helpers(self) -> None:
        from kb import discrepancies
        from kb.audits import AuditResult, non_parameter_size, placeholder_or_contradictory_value, setting_class_mismatch

        def kind(text: str) -> str | None:
            return non_parameter_size._classify_non_param(text, discrepancies.SIZE.search(text))

        self.assertEqual(kind("conservation from phyloP 100M"), "species-count")
        self.assertEqual(kind("HyenaDNA 32k"), "context-length")
        self.assertIsNone(kind("Transformer 32k"))
        named = "DeltaSplice, splicing-based classification of splice variants"
        self.assertIsNone(setting_class_mismatch._incompatible_signal(["missense"], named, "", "", ""))
        self.assertIsNotNone(setting_class_mismatch._incompatible_signal(["missense"], "splice variants", "", "", ""))
        self.assertTrue(placeholder_or_contradictory_value._rounds_to("12", 0.12, True))
        self.assertFalse(placeholder_or_contradictory_value._rounds_to("12", 0.12, False))
        result = AuditResult(audit_id="a", statement="s", status="pass", needs=[], summary={"checked": 3})
        self.assertEqual(result.to_dict()["summary"], {"checked": 3})

    def test_folds_share_identifiers_and_missing_archive(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            db = self._mem_db()
            db.execute("INSERT INTO record (id, kind, name, status) VALUES ('bm-leak', 'benchmark', 'Leaky BM', 'source_checked')")
            db.execute("INSERT INTO record (id, kind, name, status) VALUES ('bm-ok', 'benchmark', 'Clean BM', 'source_checked')")
            add_source(db, "src-leak-train", "Train split", "https://example.org/train_split.csv")
            add_source(db, "src-leak-test", "Test split", "https://example.org/test_split.csv")
            add_source(db, "src-ok-zip", "Clean folds zip", "https://example.org/cv_splits.zip")
            db.execute("INSERT INTO record_source (record_id, position, source_id) VALUES ('bm-leak', 0, 'src-leak-train'), ('bm-leak', 1, 'src-leak-test'), ('bm-ok', 0, 'src-ok-zip')")

            # Missing manifest/registry -> not checked.
            res_no_manifest = FOLDS_SHARE_IDENTIFIERS.run(AuditContext(db=db, root=root))
            self.assertEqual(res_no_manifest.status, "not checked")

            (root / "data" / "archive" / "objects").mkdir(parents=True)
            (root / "data" / "omics" / "layers").mkdir(parents=True)

            train_bytes = b"id,label\nMOL_1,1\nMOL_2,0\n"
            test_bytes = b"id,label\nMOL_2,1\nMOL_3,0\n"
            zip_buf = io.BytesIO()
            with zipfile.ZipFile(zip_buf, "w") as zf:
                zf.writestr("splits/folds.csv", "molecule_id,fold\nCLEAN_1,train\nCLEAN_2,test\n")
            zip_bytes = zip_buf.getvalue()

            manifest_entries = []
            registry_entries = []
            cache_dir = root / "data" / "archive" / "cache"

            for origin, mtype, sids, raw_bytes, cpath in [
                ("https://example.org/train_split.csv", "text/csv", ["src-leak-train"], train_bytes, None),
                ("https://example.org/test_split.csv", "text/csv", ["src-leak-test"], test_bytes, None),
                ("https://example.org/cv_splits.zip", "application/zip", ["src-ok-zip"], zip_bytes, "splits/folds.csv"),
            ]:
                sha = hashlib.sha256(raw_bytes).hexdigest()
                manifest_entries.append({"sha256": sha, "origin": origin, "media_type": mtype, "source_ids": sids})
                if cpath:
                    registry_entries.append(
                        {
                            "layer_sha256": hashlib.sha256(b"inner").hexdigest(),
                            "object_sha256": sha,
                            "container_path": cpath,
                            "normaliser": "raw",
                            "media_type": "text/csv",
                            "source_ids": sids,
                        }
                    )
                obj_path = cache_dir / sha[:2] / f"{sha}.gz"
                obj_path.parent.mkdir(parents=True, exist_ok=True)
                obj_path.write_bytes(gzip.compress(raw_bytes))

            (root / "data" / "archive" / "objects" / "test.jsonl").write_text(
                "\n".join(json.dumps(e) for e in manifest_entries) + "\n", encoding="utf-8"
            )
            (root / "data" / "omics" / "layers" / "registry.jsonl").write_text(
                "\n".join(json.dumps(e) for e in registry_entries) + "\n", encoding="utf-8"
            )

            res = FOLDS_SHARE_IDENTIFIERS.run(AuditContext(db=db, root=root, archive_cache=cache_dir))
            self.assertEqual(res.status, "checked")
            self.assertEqual(res.summary["benchmarks_run"], ["bm-leak", "bm-ok"])
            self.assertEqual(len(res.findings), 1)
            self.assertEqual(res.findings[0].record_ids, ["bm-leak"])
            self.assertEqual(res.findings[0].values["sample_shared_identifiers"], ["MOL_2"])

            # Empty cache with manifest present -> not checked (never silent pass).
            empty_cache = root / "empty-cache"
            res_empty = FOLDS_SHARE_IDENTIFIERS.run(AuditContext(db=db, root=root, archive_cache=empty_cache))
            self.assertEqual(res_empty.status, "not checked")
            self.assertIn("private archive", res_empty.reason or "")

    def test_duplicate_evaluation_metric_positive_near_miss_and_missing(self) -> None:
        empty_db = sqlite3.connect(":memory:")
        self.addCleanup(empty_db.close)
        missing = DUPLICATE_EVALUATION_METRIC.run(AuditContext(db=empty_db, root=Path(".")))
        self.assertEqual(missing.status, "not checked")

        db = self._mem_db()
        db.executemany(
            "INSERT INTO record (id, kind, name, status, extra) VALUES (?, ?, ?, ?, ?)",
            [
                ("eval-1", "evaluation", "Eval 1", "needs_review", "{}"),
                ("res-a", "result", "Res A", "needs_review", "{}"),
                ("res-b", "result", "Res B", "needs_review", "{}"),
                ("res-diff-qual", "result", "Res C", "needs_review", "{}"),
                ("res-superseded", "result", "Res D", "superseded", "{}"),
            ],
        )
        db.execute("INSERT INTO evaluation (id) VALUES ('eval-1')")
        db.executemany(
            "INSERT INTO observation (id, evaluation_id, metric, metric_qualifier) VALUES (?, ?, ?, ?)",
            [
                ("res-a", "eval-1", "auroc", None),
                ("res-b", "eval-1", "auroc", None),
                ("res-diff-qual", "eval-1", "auroc", "Dataset B"),
                ("res-superseded", "eval-1", "auroc", None),
            ],
        )
        res = DUPLICATE_EVALUATION_METRIC.run(AuditContext(db=db, root=Path(".")))
        self.assertEqual(res.status, "checked")
        self.assertEqual(len(res.findings), 1)
        self.assertEqual(res.findings[0].record_ids, ["eval-1", "res-a", "res-b"])
        self.assertEqual(res.findings[0].values["metric"], "auroc")

    def test_runner_baseline_and_advisory(self) -> None:
        self.assertEqual(finding_id("a1", ["r2", "r1"]), finding_id("a1", ["r1", "r2"]))
        f1 = Finding(audit_id="a1", rule="r", record_ids=["rec1"], values={}, action="fix rec1")
        f2 = Finding(audit_id="a1", rule="r", record_ids=["rec2"], values={}, action="fix rec2")
        res_blocking = AuditResult(audit_id="a1", statement="s", status="checked", needs=[], findings=[f1, f2])
        res_advisory = AuditResult(audit_id="a2", statement="s", status="checked", needs=[], findings=[f2], advisory=True)

        # New blocking finding fails; baseline finding passes; resolved finding passes; advisory never fails.
        _, fail_new = audit.evaluate_baseline([res_blocking], {"a1": {f1.finding_id}})
        self.assertTrue(fail_new)

        diffs_ok, fail_ok = audit.evaluate_baseline([res_blocking], {"a1": {f1.finding_id, f2.finding_id, "old-fixed-id"}})
        self.assertFalse(fail_ok)
        self.assertEqual(diffs_ok["a1"]["fixed"], ["old-fixed-id"])

        _, fail_adv = audit.evaluate_baseline([res_advisory], {"a2": set()})
        self.assertFalse(fail_adv)


if __name__ == "__main__":
    unittest.main()

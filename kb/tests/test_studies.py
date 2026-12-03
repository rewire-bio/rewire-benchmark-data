"""Sources that share a DOI or companion link are one study, on the real store.

Run after building the database (python3 kb/migrate.py):
  python3 -m unittest kb/tests/test_studies.py
KB_DB names another database.
"""
from __future__ import annotations

import collections
import os
import sqlite3
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "kb"))

import discrepancies  # noqa: E402

DB = os.environ.get("KB_DB", str(ROOT / "kb" / "build" / "kb.sqlite"))

BEELINE = (
    "acquired-source-0f6c059ffdc338b70a5c",
    "acquired-source-31344fb7e5e8ae6b9666",
    "acquired-source-3156602fda847ae943b4",
    "expansion-p3-beeline",
)
BEELINE_FINDER = (
    "acquired-source-0f6c059ffdc338b70a5c",
    "acquired-source-31344fb7e5e8ae6b9666",
    "acquired-source-3156602fda847ae943b4",
)
MSALIGN = (
    "evidence-official-760ab2fa8c396aeb796c",
    "uc20260930-source-msalign-v2",
)
FLIP2_LOCAL = (
    "rewire-local-20260920-source-flip2-composition",
    "rewire-local-20260920-source-flip2-train-mean",
    "rewire-local-20260921-source-composition22",
    "rewire-local-20260921-source-esm2-35m",
    "rewire-local-20260921-source-esm2-8m",
)
TRROSETTARNA = (
    "model-pages-20261126-batch3-trrosettarna-source-package-env",
    "model-pages-20261126-batch3-trrosettarna-source-package-readme",
    "model-pages-20261126-batch3-trrosettarna-source-paper",
    "model-pages-20261126-batch3-trrosettarna-source-zenodo",
)
TRROSETTARNA_FINDER = (
    "model-pages-20261126-batch3-trrosettarna-source-paper",
    "model-pages-20261126-batch3-trrosettarna-source-zenodo",
)

# Each entry: (label, expected_study, expected_migrate_members, expected_finder_members).
# Finder members are the subset indexed by discrepancies._studies (result-cited or companion-linked).
SPLIT_STUDY_GROUPS = (
    (
        "FENG_DNA_FM",
        "doi:10.1038/s41467-025-65823-8",
        (
            "dna-foundation-models-2025",
            "evidence-expansion-dna-foundation-models-2025-5d8ca9bc",
            "feng-dna-fm-20261013-source-supplementary-data",
            "feng-dna-fm-20261013-source-supplementary-information",
        ),
        (
            "dna-foundation-models-2025",
            "evidence-expansion-dna-foundation-models-2025-5d8ca9bc",
            "feng-dna-fm-20261013-source-supplementary-data",
        ),
    ),
    (
        "ALPHAGENOME",
        "doi:10.1038/s41586-025-10014-0",
        (
            "evidence-official-56e5abfb5f12f1cd3b20",
            "gfm-guide-20261014-source-alphagenome-article",
            "source-alphagenome-nature2026-supplementary-methods",
            "source-alphagenome-nature2026-tables",
        ),
        ("source-alphagenome-nature2026-tables",),
    ),
    (
        "EVO2",
        "doi:10.1038/s41586-026-10176-5",
        (
            "benchmark-pages-20261127-batch1-evo-2-paper-zero-shot-human-variant-effect-evaluations-brixi-et-al-2026-source-si",
            "evidence-official-8717ffb993cc8f7eddec",
            "gfm-guides-20261014-evo2-brixi2026-source-supplementary-data-1",
            "gfm-guides-20261014-evo2-brixi2026-source-supplementary-information",
        ),
        (
            "gfm-guides-20261014-evo2-brixi2026-source-supplementary-data-1",
            "gfm-guides-20261014-evo2-brixi2026-source-supplementary-information",
        ),
    ),
    (
        "GLYCANGT",
        "doi:10.1093/bioinformatics/btag147",
        (
            "evidence-official-87c70bddba97a72a5e5d",
            "model-coverage-glycangt-table-s4-20260923-source",
        ),
        (
            "evidence-official-87c70bddba97a72a5e5d",
            "model-coverage-glycangt-table-s4-20260923-source",
        ),
    ),
    (
        "FOLDBENCH",
        "doi:10.1038/s41467-025-67127-3",
        (
            "benchmark-pages-20261127-batch3-foldbench-source-paper",
            "ucc-research-source-foldbench-paper",
            "ucc-research-source-foldbench-supp",
        ),
        ("ucc-research-source-foldbench-supp",),
    ),
    (
        "SCTAB",
        "doi:10.1038/s41467-024-51059-5",
        (
            "benchmark-pages-20261127-batch4-sctab-published-annotation-evaluation-source-supp",
            "ucc-research-source-sctab-paper",
            "ucc-research-source-sctab-supp",
        ),
        (
            "ucc-research-source-sctab-paper",
            "ucc-research-source-sctab-supp",
        ),
    ),
    (
        "PERTURBENCH",
        "doi:10.48550/arxiv.2408.10609",
        (
            "evidence-expansion-perturbench-5c480456",
            "lit-cells-networks-20261011-perturbench-v4-source-wu2025",
        ),
        (
            "evidence-expansion-perturbench-5c480456",
            "lit-cells-networks-20261011-perturbench-v4-source-wu2025",
        ),
    ),
    (
        "CAFA3",
        "doi:10.1186/s13059-019-1835-8",
        (
            "acquired-source-7470044466b466152cf1",
            "acquired-source-8594fdd08941d9338591",
            "acquired-source-8729ad22565c7a738b41",
            "evidence-expansion-p2-evidence-discovery-final-cafa3-3802f37548d7",
        ),
        (
            "acquired-source-7470044466b466152cf1",
            "acquired-source-8594fdd08941d9338591",
            "acquired-source-8729ad22565c7a738b41",
        ),
    ),
    (
        "DART_EVAL",
        "doi:10.52202/079017-1981",
        (
            "dart-eval-regulatory-2024",
            "evidence-expansion-p2-evidence-discovery-final-dart-4194b137ba55",
        ),
        (
            "dart-eval-regulatory-2024",
            "evidence-expansion-p2-evidence-discovery-final-dart-4194b137ba55",
        ),
    ),
)

EXCLUSIVE_STUDY_GROUPS = (
    ("BEELINE", "doi:10.1038/s41592-019-0690-6", BEELINE, BEELINE_FINDER),
    ("MSALIGN", "doi:10.48550/arxiv.2605.19752", MSALIGN, MSALIGN),
    ("TRROSETTARNA", "doi:10.1038/s41467-023-42528-4", TRROSETTARNA, TRROSETTARNA_FINDER),
    *SPLIT_STUDY_GROUPS,
)


class Studies(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.db = sqlite3.connect(DB)
        cls.index = discrepancies.Index(discrepancies.Graph(cls.db), {})

    @classmethod
    def tearDownClass(cls):
        cls.db.close()

    def assert_migrate_group(
        self, db: sqlite3.Connection, label: str, expected_study: str, expected_members: tuple[str, ...]
    ) -> None:
        by_member = {
            sid: study
            for sid, study in db.execute(
                f"SELECT source_id, study_id FROM source_study WHERE source_id IN ({', '.join('?' * len(expected_members))})",
                expected_members,
            )
        }
        self.assertEqual(
            set(by_member.keys()),
            set(expected_members),
            f"{label}: missing source(s) in source_study",
        )
        self.assertEqual(
            set(by_member.values()),
            {expected_study},
            f"{label}: unexpected study_id in source_study: {by_member}",
        )
        all_in_study = {
            sid for (sid,) in db.execute("SELECT source_id FROM source_study WHERE study_id = ?", (expected_study,))
        }
        self.assertEqual(
            all_in_study,
            set(expected_members),
            f"{label}: source_study membership mismatch for {expected_study}",
        )

    def assert_finder_group(
        self,
        index: discrepancies.Index,
        label: str,
        expected_key: str,
        all_members: tuple[str, ...],
        expected_finder_members: tuple[str, ...],
    ) -> None:
        member_studies = {}
        member_keys = {}
        for sid in expected_finder_members:
            iri = discrepancies.ID + sid
            self.assertIn(iri, index.study, f"{label}: {sid} missing from discrepancies.Index.study")
            study = index.study[iri]
            member_studies[sid] = study
            member_keys[sid] = index.study_keys[study]
        self.assertEqual(
            len(set(member_studies.values())),
            1,
            f"{label}: finder assigned multiple studies: {member_studies}",
        )
        self.assertEqual(
            set(member_keys.values()),
            {expected_key},
            f"{label}: finder study_key mismatch: {member_keys}",
        )
        # Any group member without results today must still land in the same study if indexed.
        for sid in all_members:
            iri = discrepancies.ID + sid
            if iri in index.study:
                self.assertEqual(
                    index.study_keys[index.study[iri]],
                    expected_key,
                    f"{label}: {sid} indexed under wrong finder key",
                )
        actual_members = {
            discrepancies.local(s)
            for s, study in index.study.items()
            if index.study_keys[study] == expected_key
        }
        self.assertEqual(
            actual_members,
            set(expected_finder_members),
            f"{label}: finder membership mismatch for {expected_key}",
        )

    def test_sources_sharing_a_doi_are_one_study(self):
        studies = collections.defaultdict(set)
        for doi, study in self.db.execute(
                "SELECT lower(s.doi), ss.study_id FROM source s JOIN source_study ss ON ss.source_id = s.id "
                "WHERE s.doi IS NOT NULL AND s.doi NOT LIKE char(0) || '%'"):
            studies[doi].add(study)
        split = {doi: sorted(found) for doi, found in studies.items() if len(found) > 1}
        self.assertEqual(split, {})

    def test_exclusive_work_groups_in_migrate(self):
        for label, expected_study, members, _ in EXCLUSIVE_STUDY_GROUPS:
            with self.subTest(group=label):
                self.assert_migrate_group(self.db, label, expected_study, members)

    def test_exclusive_work_groups_in_discrepancies(self):
        for label, expected_key, all_members, finder_members in EXCLUSIVE_STUDY_GROUPS:
            with self.subTest(group=label):
                self.assert_finder_group(self.index, label, expected_key, all_members, finder_members)

    def test_flip2_local_group(self):
        self.assert_migrate_group(
            self.db,
            "FLIP2_LOCAL",
            "rewire-local-20260920-source-flip2-composition",
            FLIP2_LOCAL,
        )
        # discrepancies._studies merges all github.com/rewire-bio/rewire-benchmarks sources together.
        finder_keys = {
            sid: self.index.study_keys[self.index.study[discrepancies.ID + sid]]
            for sid in FLIP2_LOCAL
        }
        self.assertEqual(
            set(finder_keys.values()),
            {"repository:https://github.com/rewire-bio/rewire-benchmarks"},
        )


if __name__ == "__main__":
    unittest.main()

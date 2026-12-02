"""Unit tests for kb/identity.py."""
from __future__ import annotations

import json
import re
import sys
import unittest
from pathlib import Path

KB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KB_DIR))
sys.path.insert(0, str(KB_DIR / "tools"))

import identity  # noqa: E402
import ingest_twice  # noqa: E402

ID_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")


class StudyKeyTests(unittest.TestCase):
    def test_doi_normalisation_and_resolver_stripping(self) -> None:
        a = identity.study_key({
            "attributes": {
                "doi": "https://dx.doi.org/10.7554/eLife.89083/",
                "url": "https://elifesciences.org/articles/89083",
                "artifact_sha256": "a" * 64,
            }
        })
        b = identity.study_key({
            "attributes": {
                "doi": "DOI:10.7554/ELIFE.89083",
                "url": "https://doi.org/10.7554/eLife.89083",
                "artifact_sha256": "b" * 64,
            }
        })
        self.assertEqual(a, "doi:10.7554/elife.89083")
        self.assertEqual(a, b)

    def test_two_downloads_of_biorxiv_pdf_give_same_study_key_despite_different_bytes(self) -> None:
        first = {
            "id": "batch1-source-paper",
            "kind": "source",
            "attributes": {
                "doi": "10.64898/2026.04.21.719816",
                "url": "https://doi.org/10.64898/2026.04.21.719816",
                "artifact_url": "https://www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf",
                "version": "bioRxiv preprint version 1, posted 2026-04-23",
                "retrieved_at": "2026-10-11T00:00:00Z",
                "artifact_sha256": "1" * 64,
            },
        }
        second = {
            "id": "batch2-source-paper",
            "kind": "source",
            "attributes": {
                "doi": "https://doi.org/10.64898/2026.04.21.719816",
                "url": "https://www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf",
                "version": "bioRxiv v1",
                "retrieved_at": "2026-11-26T12:00:00Z",
                "artifact_sha256": "2" * 64,
            },
        }
        self.assertEqual(identity.study_key(first), "doi:10.64898/2026.04.21.719816@v1")
        self.assertEqual(identity.study_key(first), identity.study_key(second))

    def test_different_biorxiv_and_arxiv_versions_differ(self) -> None:
        v1 = identity.study_key({
            "attributes": {
                "doi": "10.1101/2025.07.20.665723",
                "url": "https://www.biorxiv.org/content/10.1101/2025.07.20.665723v1.full.pdf",
            }
        })
        v2 = identity.study_key({
            "attributes": {
                "doi": "10.1101/2025.07.20.665723",
                "url": "https://www.biorxiv.org/content/10.1101/2025.07.20.665723v2.full.pdf",
            }
        })
        self.assertNotEqual(v1, v2)
        self.assertEqual(v1, "doi:10.1101/2025.07.20.665723@v1")
        self.assertEqual(v2, "doi:10.1101/2025.07.20.665723@v2")

        ax1 = identity.study_key({"attributes": {"url": "https://arxiv.org/pdf/2506.14796v1"}})
        ax2 = identity.study_key({"attributes": {"url": "https://arxiv.org/abs/2506.14796", "version": "arXiv 2506.14796v2"}})
        self.assertEqual(ax1, "arxiv:2506.14796v1")
        self.assertEqual(ax2, "arxiv:2506.14796v2")
        self.assertNotEqual(ax1, ax2)

    def test_arxiv_and_biorxiv_doi_keep_version_suffix(self) -> None:
        key = identity.study_key({"attributes": {"doi": "10.48550/arXiv.2506.14796v3"}})
        self.assertEqual(key, "doi:10.48550/arxiv.2506.14796@v3")
        no_doi_rxiv = identity.study_key({
            "attributes": {
                "url": "https://www.biorxiv.org/content/10.64898/2026.10.28.762639v2",
                "version": "10.64898/2026.10.28.762639 version 2",
            }
        })
        self.assertEqual(no_doi_rxiv, "biorxiv:10.64898/2026.10.28.762639@v2")

    def test_precedence_doi_over_preprint_over_repo_over_address(self) -> None:
        tier, _ = identity.study_key_with_kind({
            "attributes": {
                "doi": "10.48550/arXiv.2506.14796",
                "url": "https://arxiv.org/pdf/2506.14796v1",
                "artifact_sha256": "a" * 64,
            }
        })
        self.assertEqual(tier, "doi")

        tier, _ = identity.study_key_with_kind({
            "attributes": {"url": "https://arxiv.org/pdf/2506.14796v1", "artifact_sha256": "a" * 64}
        })
        self.assertEqual(tier, "preprint")

        commit = "2b369911bb5b4b0dda914521b9475cad1656b2ac"
        tier, _ = identity.study_key_with_kind({
            "attributes": {
                "url": f"https://github.com/facebookresearch/esm/blob/{commit}/README.md",
                "artifact_sha256": "a" * 64,
            }
        })
        self.assertEqual(tier, "repo")

        tier, _ = identity.study_key_with_kind({
            "attributes": {"url": "https://example.org/table.csv", "artifact_sha256": "a" * 64}
        })
        self.assertEqual(tier, "address_hash")

    def test_repo_with_commit_normalises_github_gitlab_and_hf(self) -> None:
        commit = "2b369911bb5b4b0dda914521b9475cad1656b2ac"
        blob = identity.study_key({
            "attributes": {"url": f"https://github.com/FacebookResearch/ESM/blob/{commit}/README.md", "artifact_sha256": "1" * 64}
        })
        raw = identity.study_key({
            "attributes": {"artifact_url": f"https://raw.githubusercontent.com/facebookresearch/esm/{commit}/README.md", "artifact_sha256": "2" * 64}
        })
        other_file = identity.study_key({
            "attributes": {"artifact_url": f"https://raw.githubusercontent.com/facebookresearch/esm/{commit}/LICENSE", "artifact_sha256": "2" * 64}
        })
        self.assertEqual(blob, f"repo:github.com/facebookresearch/esm@{commit}/README.md")
        self.assertEqual(blob, raw)
        self.assertNotEqual(blob, other_file)

        gl_api = identity.study_key({
            "attributes": {
                "url": "http://gitlab.lcqb.upmc.fr/tekpinar/PRESCOTT",
                "artifact_url": f"https://gitlab.lcqb.upmc.fr/api/v4/projects/131/repository/files/LICENSE.txt/raw?ref={commit}",
            }
        })
        gl_web = identity.study_key({
            "attributes": {"url": f"https://gitlab.lcqb.upmc.fr/tekpinar/PRESCOTT/-/raw/{commit}/LICENSE.txt"}
        })
        self.assertEqual(gl_api, gl_web)

        hf_raw = identity.study_key({
            "attributes": {"artifact_url": f"https://huggingface.co/Macwiatrak/Bacformer/raw/{commit}/README.md"}
        })
        hf_blob = identity.study_key({
            "attributes": {"url": f"https://huggingface.co/macwiatrak/bacformer/blob/{commit}/README.md"}
        })
        self.assertEqual(hf_raw, hf_blob)

    def test_repo_without_commit_falls_back_to_address_plus_hash(self) -> None:
        tier, key = identity.study_key_with_kind({
            "attributes": {
                "url": "https://github.com/facebookresearch/esm",
                "artifact_sha256": "c" * 64,
            }
        })
        self.assertEqual(tier, "address_hash")
        self.assertEqual(key, f"url:github.com/facebookresearch/esm#{'c' * 64}")

    def test_address_normalisation_and_content_hash(self) -> None:
        k1 = identity.study_key({
            "attributes": {
                "url": "HTTP://Example.ORG/data/table/?utm_source=x&fbclid=y&trk=z&usp=sharing&id=2&a=1#section",
                "artifact_sha256": "d" * 64,
            }
        })
        k2 = identity.study_key({
            "attributes": {
                "url": "https://example.org/data/table?a=1&id=2",
                "artifact_sha256": "d" * 64,
            }
        })
        k3 = identity.study_key({
            "attributes": {
                "url": "https://example.org/data/table?a=1&id=2",
                "artifact_sha256": "e" * 64,
            }
        })
        self.assertEqual(k1, "url:example.org/data/table?a=1&id=2#" + "d" * 64)
        self.assertEqual(k1, k2)
        self.assertNotEqual(k1, k3)


class SourceKeyTests(unittest.TestCase):
    def test_paper_and_supplement_share_study_key_but_differ_in_source_key(self) -> None:
        paper = {
            "attributes": {
                "doi": "10.1038/s41467-026-72570-x",
                "url": "https://doi.org/10.1038/s41467-026-72570-x",
                "artifact_url": "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC13342640/fullTextXML",
                "artifact_sha256": "1" * 64,
            }
        }
        supp = {
            "attributes": {
                "doi": "10.1038/s41467-026-72570-x",
                "url": "https://doi.org/10.1038/s41467-026-72570-x",
                "artifact_url": "https://static-content.springer.com/esm/art%3A10.1038%2Fs41467-026-72570-x/MediaObjects/41467_2026_72570_MOESM3_ESM.xlsx",
                "artifact_sha256": "2" * 64,
            }
        }
        self.assertEqual(identity.study_key(paper), identity.study_key(supp))
        self.assertNotEqual(identity.source_key(paper), identity.source_key(supp))
        self.assertNotEqual(identity.source_id(paper), identity.source_id(supp))

    def test_html_pdf_and_supplement_have_distinct_source_keys(self) -> None:
        html = {
            "attributes": {
                "url": "https://arxiv.org/html/2408.10609v1",
                "artifact_sha256": "1" * 64,
            }
        }
        pdf = {
            "attributes": {
                "url": "https://arxiv.org/pdf/2408.10609v1",
                "artifact_sha256": "2" * 64,
            }
        }
        abs_page = {
            "attributes": {
                "url": "https://arxiv.org/abs/2408.10609v1",
                "artifact_sha256": "3" * 64,
            }
        }
        self.assertEqual(identity.study_key(html), "arxiv:2408.10609v1")
        self.assertEqual(identity.study_key(html), identity.study_key(pdf))
        self.assertEqual(identity.study_key(html), identity.study_key(abs_page))
        self.assertEqual(len({identity.source_key(html), identity.source_key(pdf), identity.source_key(abs_page)}), 3)

    def test_archive_member_takes_precedence_over_artifact_url(self) -> None:
        s1 = {
            "attributes": {
                "doi": "10.1126/sciadv.ady9432",
                "url": "https://doi.org/10.1126/sciadv.ady9432",
                "artifact_url": "https://pmc-oa-opendata.s3.amazonaws.com/PMC13353424.1/sciadv.ady9432_data_files_s1_and_s2.zip",
                "artifact_member": "ady9432_data_file_s1.xlsx",
                "artifact_sha256": "1" * 64,
            }
        }
        s2 = {
            "attributes": {
                "doi": "10.1126/sciadv.ady9432",
                "url": "https://doi.org/10.1126/sciadv.ady9432",
                "artifact_url": "https://pmc-oa-opendata.s3.amazonaws.com/PMC13353424.1/sciadv.ady9432_data_files_s1_and_s2.zip",
                "archive_member": "./ady9432_data_file_s2.xlsx",
                "artifact_sha256": "2" * 64,
            }
        }
        # Same archive member from a mirror URL with different bytes keeps one source key.
        s1_mirror = {
            "attributes": {
                "doi": "10.1126/sciadv.ady9432",
                "url": "https://doi.org/10.1126/sciadv.ady9432",
                "artifact_url": "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC13353424/supplementaryFiles",
                "artifact_member": "ady9432_data_file_s1.xlsx",
                "artifact_sha256": "3" * 64,
            }
        }
        self.assertEqual(identity.study_key(s1), identity.study_key(s2))
        self.assertEqual(identity.source_key_with_kind(s1)[0], "member")
        self.assertNotEqual(identity.source_key(s1), identity.source_key(s2))
        self.assertEqual(identity.source_key(s1), identity.source_key(s1_mirror))

    def test_role_distinguishes_artifacts_when_no_member_or_file_url_is_given(self) -> None:
        main = {
            "attributes": {
                "doi": "10.1234/example",
                "url": "https://doi.org/10.1234/example",
                "source_type": "main text",
                "artifact_sha256": "1" * 64,
            }
        }
        main_re = {
            "attributes": {
                "doi": "10.1234/example",
                "url": "https://dx.doi.org/10.1234/example",
                "source_type": "Main_Text",
                "artifact_sha256": "2" * 64,
            }
        }
        supp = {
            "attributes": {
                "doi": "10.1234/example",
                "url": "https://doi.org/10.1234/example",
                "source_type": "supplement 1",
                "artifact_sha256": "3" * 64,
            }
        }
        self.assertEqual(identity.source_key_with_kind(main)[0], "role")
        self.assertEqual(identity.source_key(main), identity.source_key(main_re))
        self.assertNotEqual(identity.source_key(main), identity.source_key(supp))

    def test_content_hash_is_used_only_when_nothing_else_distinguishes_artifact(self) -> None:
        a = {
            "attributes": {
                "doi": "10.1234/example",
                "url": "https://doi.org/10.1234/example",
                "artifact_sha256": "a" * 64,
            }
        }
        b = {
            "attributes": {
                "doi": "10.1234/example",
                "url": "https://doi.org/10.1234/example",
                "artifact_sha256": "b" * 64,
            }
        }
        self.assertEqual(identity.source_key_with_kind(a)[0], "hash")
        self.assertNotEqual(identity.source_key(a), identity.source_key(b))

    def test_two_downloads_of_biorxiv_pdf_give_same_source_key_and_id(self) -> None:
        first = {
            "attributes": {
                "doi": "10.64898/2026.04.21.719816",
                "url": "https://doi.org/10.64898/2026.04.21.719816",
                "artifact_url": "https://www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf",
                "version": "bioRxiv v1",
                "retrieved_at": "2026-10-11T00:00:00Z",
                "artifact_sha256": "1" * 64,
            }
        }
        second = {
            "attributes": {
                "doi": "https://doi.org/10.64898/2026.04.21.719816",
                "url": "https://www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf?utm_source=feed",
                "artifact_url": "https://www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf",
                "version": "bioRxiv preprint version 1",
                "retrieved_at": "2026-12-01T00:00:00Z",
                "artifact_sha256": "2" * 64,
            }
        }
        self.assertEqual(identity.source_key(first), identity.source_key(second))
        self.assertEqual(identity.source_id(first), identity.source_id(second))


class RecordIdTests(unittest.TestCase):
    def test_source_id_invariant_to_outside_fields_and_separates_supplement(self) -> None:
        a = {
            "id": "ignored",
            "kind": "source",
            "name": "Title A",
            "description": "First run",
            "status": "discovered",
            "attributes": {
                "doi": "10.64898/2026.04.21.719816",
                "artifact_url": "https://www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf",
                "retrieved_at": "2026-10-01T00:00:00Z",
                "artifact_sha256": "1" * 64,
            },
        }
        b = {
            "id": "different",
            "kind": "source",
            "name": "Title B",
            "description": "Second run",
            "status": "source_checked",
            "attributes": {
                "doi": "https://doi.org/10.64898/2026.04.21.719816",
                "url": "https://www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf",
                "retrieved_at": "2026-11-26T00:00:00Z",
                "artifact_sha256": "2" * 64,
            },
        }
        supp = {
            "attributes": {
                "doi": "10.64898/2026.04.21.719816",
                "url": "https://doi.org/10.64898/2026.04.21.719816",
                "artifact_url": "https://www.biorxiv.org/content/biorxiv/early/2026/04/23/2026.04.21.719816/DC1/embed/media-1.xlsx",
                "version": "bioRxiv v1",
                "artifact_sha256": "3" * 64,
            },
        }
        c = {
            "attributes": {
                "doi": "10.64898/2026.04.21.719816",
                "url": "https://www.biorxiv.org/content/10.64898/2026.04.21.719816v2.full.pdf",
                "artifact_sha256": "1" * 64,
            },
        }
        id_a = identity.source_id(a)
        id_b = identity.source_id(b)
        id_supp = identity.source_id(supp)
        id_c = identity.source_id(c)
        self.assertRegex(id_a, ID_PATTERN)
        self.assertTrue(id_a.startswith("source-"))
        self.assertEqual(id_a, id_b)
        self.assertNotEqual(id_a, id_supp)
        self.assertEqual(identity.study_key(a), identity.study_key(supp))
        self.assertNotEqual(id_a, id_c)

    def test_configuration_id_invariance_and_sensitivity(self) -> None:
        base = dict(
            source_key="doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf",
            system_name="Evo 2 7B",
            configuration_of="model-evo-2",
            checkpoint="evo2_7b_base",
            training_setting="zero_shot",
        )
        first = identity.configuration_id(**base)
        second = identity.configuration_id(**base)
        self.assertEqual(first, second)
        self.assertRegex(first, ID_PATTERN)
        self.assertTrue(first.startswith("configuration-"))
        self.assertNotEqual(first, identity.configuration_id(**{**base, "checkpoint": "evo2_40b"}))
        self.assertNotEqual(first, identity.configuration_id(**{**base, "system_name": "Evo 2 40B"}))
        self.assertNotEqual(first, identity.configuration_id(**{**base, "source_key": "doi:10.64898/2026.04.21.719816@v1|addr:example.org/supp.xlsx"}))

    def test_protocol_id_invariance_and_sensitivity(self) -> None:
        base = dict(
            source_key="doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf",
            benchmark_id="benchmark-clinvar",
            dataset="ClinVar missense SNVs",
            procedure="Zero-shot variant effect scoring",
            metric="auroc",
            split="all",
        )
        first = identity.protocol_id(**base)
        second = identity.protocol_id(**base)
        self.assertEqual(first, second)
        self.assertRegex(first, ID_PATTERN)
        self.assertTrue(first.startswith("protocol-"))
        self.assertNotEqual(first, identity.protocol_id(**{**base, "split": "coding"}))
        self.assertNotEqual(first, identity.protocol_id(**{**base, "metric": "auprc"}))
        self.assertNotEqual(first, identity.protocol_id(**{**base, "source_key": "doi:10.64898/2026.04.21.719816@v1|addr:example.org/supp.xlsx"}))

    def test_evaluation_id_invariance_and_sensitivity(self) -> None:
        proto = identity.protocol_id(source_key="doi:10.1/a|addr:example.org/a.pdf", procedure="Test A")
        cfg = identity.configuration_id(source_key="doi:10.1/a|addr:example.org/a.pdf", system_name="Model X")
        first = identity.evaluation_id(protocol_id=proto, configuration_id=cfg)
        second = identity.evaluation_id(protocol_id=proto, configuration_id=cfg)
        self.assertEqual(first, second)
        self.assertRegex(first, ID_PATTERN)
        self.assertTrue(first.startswith("evaluation-"))
        other_cfg = identity.configuration_id(source_key="doi:10.1/a|addr:example.org/a.pdf", system_name="Model Y")
        self.assertNotEqual(first, identity.evaluation_id(protocol_id=proto, configuration_id=other_cfg))

    def test_result_id_invariance_and_sensitivity(self) -> None:
        base = dict(
            source_key="doi:10.64898/2026.04.21.719816@v1|addr:www.biorxiv.org/content/10.64898/2026.04.21.719816v1.full.pdf",
            locator='Table 1, row "Evo 2 7B", column "AUROC"',
            metric="auroc",
            system_name="Evo 2 7B",
        )
        first = identity.result_id(**base)
        second = identity.result_id(**base)
        self.assertEqual(first, second)
        self.assertRegex(first, ID_PATTERN)
        self.assertTrue(first.startswith("result-"))
        cand = identity.result_id(
            source_key=base["source_key"],
            candidate_id="abcd1234abcd1234",
            metric=base["metric"],
            system_name=base["system_name"],
        )
        self.assertNotEqual(first, cand)
        self.assertNotEqual(first, identity.result_id(**{**base, "metric": "auprc"}))
        self.assertNotEqual(first, identity.result_id(**{**base, "system_name": "Evo 2 40B"}))
        self.assertNotEqual(first, identity.result_id(**{**base, "locator": 'Table 2, row "Evo 2 7B", column "AUROC"'}))
        # Different source file in the same study produces a different result_id.
        self.assertNotEqual(
            first,
            identity.result_id(**{**base, "source_key": "doi:10.64898/2026.04.21.719816@v1|addr:example.org/supp.xlsx"}),
        )


class IngestTwiceTests(unittest.TestCase):
    def test_fixture_builds_byte_identical_twice(self) -> None:
        first, second, records = ingest_twice.run_twice()
        self.assertEqual(first, second)
        self.assertEqual(len(records), 18)
        for rec in records:
            self.assertRegex(rec["id"], ID_PATTERN)
        ingest_twice.check_invariants()

    def test_paper_and_supplement_share_study_key_with_distinct_source_ids(self) -> None:
        fixture = json.loads(ingest_twice.DEFAULT_FIXTURE.read_text("utf-8"))
        paper = fixture["sources"]["paper"]
        supplement = fixture["sources"]["supplement"]
        self.assertEqual(identity.study_key(paper), identity.study_key(supplement))
        self.assertNotEqual(identity.source_key(paper), identity.source_key(supplement))
        self.assertNotEqual(identity.source_id(paper), identity.source_id(supplement))

    def test_redownloaded_biorxiv_pdf_keeps_all_record_ids(self) -> None:
        fixture_a = json.loads(ingest_twice.DEFAULT_FIXTURE.read_text("utf-8"))
        fixture_b = json.loads(ingest_twice.DEFAULT_FIXTURE.read_text("utf-8"))
        fixture_b["sources"]["paper"] = fixture_b["redownloaded_paper"]
        self.assertEqual(identity.source_id(fixture_a["sources"]["paper"]), identity.source_id(fixture_b["sources"]["paper"]))
        ids_a = [r["id"] for r in ingest_twice.build_records(fixture_a)]
        ids_b = [r["id"] for r in ingest_twice.build_records(fixture_b)]
        self.assertEqual(ids_a, ids_b)


if __name__ == "__main__":
    unittest.main()

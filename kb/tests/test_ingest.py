"""Unit tests for kb/ingest.py and kb/tools/ingest_issue.py."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KB_DIR))
sys.path.insert(0, str(KB_DIR / "tools"))

import extract as kb_extract  # noqa: E402
import identity  # noqa: E402
import ingest as kb_ingest  # noqa: E402
import ingest_issue  # noqa: E402

PAPER_FIXTURE = KB_DIR / "tests" / "fixtures" / "ingest_paper"


def _init_store(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".gitignore").write_text("/data/archive/cache/\nkb/build/\n", encoding="utf-8")
    (root / "data" / "entities").mkdir(parents=True, exist_ok=True)
    (root / "data" / "entities" / "sources.jsonl").write_text("", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@rewire.it"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test Runner"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)


class IngestTests(unittest.TestCase):
    def test_directory_prefers_jats_xml_and_twice_is_once(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "repo"
            _init_store(root)
            out1 = tmp_path / "out1"
            out2 = tmp_path / "out2"

            r1 = kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=out1, root=root, date_str="2026-12-01")
            self.assertEqual(r1["study_key"], "doi:10.9999/rewire.fixture.ingest.1")
            self.assertEqual(r1["totals"], {"sources": 1, "tables": 3, "candidate_cells": 27})
            self.assertEqual(r1["used_for_tables"][0]["copy_kind"], "jats_xml")
            self.assertEqual(len(kb_ingest.load_sources(root)), 1)

            subprocess.run(["git", "add", "."], cwd=root, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "run1"], cwd=root, check=True)

            r2 = kb_ingest.ingest(str(PAPER_FIXTURE), out_dir=out2, root=root, date_str="2026-12-02")
            self.assertEqual((out1 / "candidates.jsonl").read_bytes(), (out2 / "candidates.jsonl").read_bytes())
            self.assertEqual(r1["output_sha256"], r2["output_sha256"])
            self.assertEqual((out1 / "ingest.json").read_bytes(), (out2 / "ingest.json").read_bytes())
            self.assertEqual(len(kb_ingest.load_sources(root)), 1)
            status = subprocess.run(["git", "status", "--porcelain"], cwd=root, capture_output=True, text=True, check=True)
            self.assertEqual(status.stdout.strip(), "")

    def test_single_html_file_extracts_both_tables(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "repo"
            _init_store(root)
            out = tmp_path / "out"
            r = kb_ingest.ingest(str(PAPER_FIXTURE / "paper.html"), out_dir=out, root=root, date_str="2026-12-02")
            self.assertEqual(r["totals"], {"sources": 1, "tables": 3, "candidate_cells": 27})
            self.assertEqual(r["used_for_tables"][0]["copy_kind"], "html")

    def test_html_captions_match_grid_rules(self) -> None:
        doc = (
            "<!doctype html><html><body>"
            '<figure class="ltx_table"><figcaption>Table 1: Benchmark scores</figcaption>'
            "<table><thead><tr><th>Model</th><th>AUROC</th></tr></thead><tbody><tr><td>A</td><td>0.91</td></tr></tbody></table></figure>"
            '<section class="tw"><h4 class="obj_head">Table 2.</h4><div class="caption p"><p>Validation summary</p></div>'
            '<div class="tbl-box"><table><thead><tr><th>Model</th><th>F1</th></tr></thead><tbody><tr><td>B</td><td>0.82</td></tr></tbody></table></div></section>'
            "<h3>Table 3. Preceding heading caption</h3>"
            "<table><thead><tr><th>Model</th><th>MCC</th></tr></thead><tbody><tr><td>C</td><td>0.73</td></tr></tbody></table>"
            "<p>Table 4: unrelated paragraph stays for caption window.</p>"
            "<table><thead><tr><th>Model</th><th>MCC</th></tr></thead><tbody><tr><td>D</td><td>0.64</td></tr></tbody></table>"
            "<h4>Table 5 shows that unrelated prose heading does not become a caption.</h4>"
            "<table><thead><tr><th>Model</th><th>MCC</th></tr></thead><tbody><tr><td>E</td><td>0.55</td></tr></tbody></table>"
            "</body></html>"
        )
        grid, _ = kb_extract.grid_of(doc, "html", "0" * 64)
        self.assertEqual(grid["normaliser"], "html-table-grid@2")
        tables = grid["tables"]
        self.assertEqual(len(tables), 5)
        self.assertIsNone(tables[0]["label"])
        self.assertEqual(tables[0]["caption"]["text"], "Table 1: Benchmark scores")
        self.assertEqual(tables[1]["label"]["text"], "Table 2.")
        self.assertEqual(tables[1]["caption"]["text"], "Validation summary")
        self.assertEqual(tables[2]["caption"]["text"], "Table 3. Preceding heading caption")
        self.assertIsNone(tables[3]["label"])
        self.assertIsNone(tables[3]["caption"])
        self.assertIsNone(tables[4]["label"])
        self.assertIsNone(tables[4]["caption"])

    def test_pdf_yields_zero_candidates_with_no_grid_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "repo"
            _init_store(root)
            pdf_file = tmp_path / "sample.pdf"
            pdf_file.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n")
            out = tmp_path / "out"
            r = kb_ingest.ingest(str(pdf_file), out_dir=out, root=root, date_str="2026-12-02")
            self.assertEqual(r["totals"]["candidate_cells"], 0)
            self.assertEqual((out / "candidates.jsonl").read_text("utf-8"), "")
            self.assertTrue(any(ref["reason"] == "no_grid_for_normaliser" for ref in r["refusals"]))

    def test_redownloaded_biorxiv_pdf_keeps_first_archived_copy_and_notes_second_hash(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / "repo"
            _init_store(root)

            # First archived bioRxiv PDF inside the repo's inbox/
            inbox_dir = root / "inbox"
            inbox_dir.mkdir(parents=True, exist_ok=True)
            pdf_path = inbox_dir / "10.64898_2026.04.21.719816v1.full.pdf"
            first_bytes = b"%PDF-1.4\n%first-download-bytes\n%%EOF\n"
            second_bytes = b"%PDF-1.4\n%second-download-bytes-different-timestamp\n%%EOF\n"
            first_sha = kb_ingest.sha256_bytes(first_bytes)
            second_sha = kb_ingest.sha256_bytes(second_bytes)

            # Pre-seed an existing bioRxiv source record whose source_key matches the local path URL.
            origin_url = kb_ingest.local_url_for_path(pdf_path, root)
            probe = kb_ingest.make_source_descriptor(
                url="https://doi.org/10.64898/2026.04.21.719816",
                artifact_url=origin_url,
                sha256=first_sha,
                media_type="application/pdf",
                title="Preprint PDF",
                version="bioRxiv v1",
                doi="10.64898/2026.04.21.719816",
                retrieved_at="2026-12-01T00:00:00Z",
            )
            sid = identity.source_id(identity.source_key(probe))
            rec = {**probe, "id": sid}
            kb_ingest.py_put_object(first_bytes, root)
            kb_ingest.py_upsert_manifest(
                sha256=first_sha,
                raw_bytes=first_bytes,
                media_type="application/pdf",
                origin=origin_url,
                requested_url=None,
                source_id=sid,
                retrieved_at="2026-12-01T00:00:00Z",
                root=root,
            )
            kb_ingest.py_add_source_record(rec, "ingest/initial", root)

            # Now write different bytes at the same source path and run ingest.
            pdf_path.write_bytes(second_bytes)
            out = tmp_path / "out"
            r = kb_ingest.ingest(str(pdf_path), out_dir=out, root=root, date_str="2026-12-02")
            self.assertEqual(len(kb_ingest.load_sources(root)), 1)
            self.assertEqual(r["sources"][0]["source_id"], sid)
            self.assertEqual(r["sources"][0]["artifact_sha256"], first_sha)
            self.assertEqual(r["sources"][0]["alternate_hashes"], [second_sha])
            manifest = kb_ingest.read_manifest_map(root)
            self.assertIn(first_sha, manifest)
            self.assertNotIn(second_sha, manifest)


class IngestIssueTests(unittest.TestCase):
    def test_extracts_attachment_doi_url_and_pmcid(self) -> None:
        self.assertEqual(
            ingest_issue.extract_paper_target("See [paper.pdf](https://github.com/user-attachments/files/12345/paper.pdf)."),
            "https://github.com/user-attachments/files/12345/paper.pdf",
        )
        self.assertEqual(
            ingest_issue.extract_paper_target("Please ingest https://doi.org/10.1093/bioinformatics/btaf417."),
            "10.1093/bioinformatics/btaf417",
        )
        self.assertEqual(
            ingest_issue.extract_paper_target("DOI: 10.64898/2026.09.16.26363192"),
            "10.64898/2026.09.16.26363192",
        )
        self.assertEqual(
            ingest_issue.extract_paper_target("Look at https://arxiv.org/abs/2506.14796v1 and https://x.com/user/status/1"),
            "https://arxiv.org/abs/2506.14796v1",
        )
        self.assertEqual(ingest_issue.extract_paper_target("Check PMC12342186"), "PMC12342186")
        self.assertIsNone(ingest_issue.extract_paper_target("Just prose with no identifier."))

    def test_formats_plain_word_receipt_and_checks_marker(self) -> None:
        receipt = {
            "study_key": "doi:10.9999/test",
            "output_sha256": "a" * 64,
            "candidates_sha256": "b" * 64,
            "totals": {"sources": 1, "tables": 2, "candidate_cells": 14},
            "used_for_tables": [{"copy_kind": "jats_xml", "source_id": "source-1", "tables": 2, "candidate_cells": 14}],
            "copies": [{"kind": "jats_xml", "status": "stored", "reason": None}],
            "sources": [{"source_id": "source-1", "obtained_via": "jats_xml", "artifact_sha256": "c" * 64, "tables": 2, "candidate_cells": 14, "alternate_hashes": []}],
            "refusals": [],
        }
        body = ingest_issue.format_receipt_comment(receipt, changed=True, run_url="https://github.com/org/repo/actions/runs/1")
        self.assertIn("Copy used for tables", body)
        self.assertIn("2 tables, 14 candidate cells", body)
        self.assertTrue(ingest_issue.has_matching_comment([{"body": body}], "doi:10.9999/test", "a" * 64))
        rerun = ingest_issue.format_receipt_comment(receipt, changed=False, unchanged_rerun=True)
        self.assertIn("changed nothing", rerun)


if __name__ == "__main__":
    unittest.main()

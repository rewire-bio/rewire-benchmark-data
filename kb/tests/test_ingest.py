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

REPO_ROOT = KB_DIR.parent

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

    def test_misaligned_row_missing_leading_blank_and_short_row_refused(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            _init_store(root)
            xml = """<?xml version="1.0" encoding="utf-8"?>
<article><front><article-meta><article-id pub-id-type="doi">10.9999/test.misaligned</article-id></article-meta></front><body><sec><title>Results</title>
<table-wrap id="t1"><label>Table 1</label><caption><p>Scores.</p></caption>
<table>
  <thead><tr><th>Family</th><th>Model</th><th>AUROC</th><th>AUPRC</th></tr></thead>
  <tbody>
    <tr><td>Linear</td><td>Baseline-A</td><td>0.710</td><td>0.650</td></tr>
    <tr><td></td><td>Baseline-B</td><td>0.740</td><td>0.680</td></tr>
    <tr><td>Tree</td><td>Tree-A</td><td>0.810</td><td>0.790</td></tr>
    <tr><td>Shifted</td><td>0.544</td><td>0.442</td><td></td></tr>
    <tr><td>Short</td><td>Short-A</td><td>0.610</td></tr>
  </tbody>
</table></table-wrap>
</sec></body></article>"""
            out = kb_ingest.kb_extract.extract_markup_candidates(
                raw_bytes=xml.encode("utf-8"),
                copy_kind="jats_xml",
                source_id="source-test",
                obj_sha="a" * 64,
                root=root,
            )
            cands = out["candidates"]
            values = {c["printed_value"] for c in cands}
            self.assertEqual(values, {"0.710", "0.650", "0.740", "0.680", "0.810", "0.790"})
            by_row = {m["row"]: m for m in out["misaligned_rows"]}
            self.assertIn(4, by_row)
            self.assertEqual(by_row[4]["table_index"], 0)
            self.assertIn("shifted", by_row[4]["reason"])
            self.assertIn(5, by_row)
            self.assertEqual(by_row[5]["reason"], "cell_count_mismatch")

            # ingest() surfaces misaligned rows as refusals too.
            xml_path = root / "shifted.xml"
            xml_path.write_text(xml, encoding="utf-8")
            ing = kb_ingest.ingest(str(xml_path), out_dir=Path(tmp) / "ing", root=root, date_str="2026-12-02")
            self.assertTrue(any(ref["reason"].startswith("misaligned_row:") for ref in ing["refusals"]))

    def test_numeric_second_stub_is_not_flagged_misaligned(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            _init_store(root)
            xml = """<?xml version="1.0" encoding="utf-8"?>
<article><body><sec><title>Results</title>
<table-wrap id="t1"><label>Table 1</label><caption><p>K-mer sweep.</p></caption>
<table>
  <thead><tr><th>Model</th><th>K-mer</th><th>AUROC</th><th>AUPRC</th></tr></thead>
  <tbody>
    <tr><td>SynthDNA</td><td>3</td><td>0.810</td><td>0.750</td></tr>
    <tr><td></td><td>5</td><td>0.840</td><td>0.780</td></tr>
    <tr><td></td><td>7</td><td>0.860</td><td>0.800</td></tr>
    <tr><td></td><td>9</td><td>0.855</td><td></td></tr>
  </tbody>
</table></table-wrap>
</sec></body></article>"""
            out = kb_ingest.kb_extract.extract_markup_candidates(
                raw_bytes=xml.encode("utf-8"),
                copy_kind="jats_xml",
                source_id="source-test",
                obj_sha="b" * 64,
                root=root,
            )
            self.assertEqual(out["misaligned_rows"], [])
            self.assertTrue(any(c["printed_value"] == "0.855" for c in out["candidates"]))

    def test_row_label_parts_fill_down_duplicates_and_single_stub_noop(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            _init_store(root)
            xml = """<?xml version="1.0" encoding="utf-8"?>
<article><body><sec><title>Results</title>
<table-wrap id="t1"><label>Table 1</label><caption><p>Group label printed once with fill-down and duplicates.</p></caption>
<table>
  <thead><tr><th>Dataset</th><th>Backbone</th><th>Model</th><th>AUROC</th><th>AUPRC</th></tr></thead>
  <tbody>
    <tr><td>HuRI</td><td>GCN</td><td>MLP</td><td>0.710</td><td>0.650</td></tr>
    <tr><td></td><td></td><td>RF</td><td>0.740</td><td>0.680</td></tr>
    <tr><td>OGBl</td><td></td><td>MLP</td><td>0.810</td><td>0.790</td></tr>
    <tr><td>HuRI</td><td>GCN</td><td>RF</td><td>0.755</td><td>0.695</td></tr>
    <tr><td>Average</td><td></td><td></td><td>0.754</td><td>0.704</td></tr>
  </tbody>
</table></table-wrap>
<table-wrap id="t2"><label>Table 2</label><caption><p>Repeated category in second column keeps first column as row_label.</p></caption>
<table>
  <thead><tr><th>Model</th><th>Category</th><th>AUROC</th><th>AUPRC</th></tr></thead>
  <tbody>
    <tr><td>Alpha</td><td>Linear</td><td>0.812</td><td>0.750</td></tr>
    <tr><td>Beta</td><td>Linear</td><td>0.834</td><td>0.770</td></tr>
  </tbody>
</table></table-wrap>
<table-wrap id="t3"><label>Table 3</label><caption><p>Single label column stays a no-op.</p></caption>
<table>
  <thead><tr><th>Model</th><th>AUROC</th><th>AUPRC</th></tr></thead>
  <tbody>
    <tr><td>Gamma</td><td>0.901</td><td>0.880</td></tr>
    <tr><td>Gamma</td><td>0.902</td><td>0.881</td></tr>
    <tr><td></td><td>0.903</td><td>0.882</td></tr>
  </tbody>
</table></table-wrap>
</sec></body></article>"""
            out = kb_ingest.kb_extract.extract_markup_candidates(
                raw_bytes=xml.encode("utf-8"),
                copy_kind="jats_xml",
                source_id="source-test",
                obj_sha="c" * 64,
                root=root,
            )
            cands = out["candidates"]
            by_val = {c["printed_value"]: c for c in cands}

            # Table 1: group label carries down per column independently; locator joins non-empty parts.
            self.assertEqual(by_val["0.710"]["row_label"], "HuRI")
            self.assertEqual(by_val["0.710"]["row_label_parts"], ["HuRI", "GCN", "MLP"])
            self.assertEqual(by_val["0.710"]["row_label_unresolved"], None)
            self.assertIn("row 'HuRI | GCN | MLP'", by_val["0.710"]["source_locator"])

            self.assertEqual(by_val["0.740"]["row_label"], "")
            self.assertEqual(by_val["0.740"]["row_label_parts"], ["HuRI", "GCN", "RF"])
            # Row 4 carried down to [HuRI, GCN, RF] as well -> both rows flagged duplicate_row_label, not deleted.
            self.assertEqual(by_val["0.740"]["row_label_unresolved"], "duplicate_row_label")
            self.assertEqual(by_val["0.755"]["row_label_parts"], ["HuRI", "GCN", "RF"])
            self.assertEqual(by_val["0.755"]["row_label_unresolved"], "duplicate_row_label")

            # Changing col 0 to OGBl resets carried inner columns rather than leaking GCN.
            self.assertEqual(by_val["0.810"]["row_label_parts"], ["OGBl", "", "MLP"])
            self.assertIsNone(by_val["0.810"]["row_label_unresolved"])

            # Changing col 0 to Average resets inner columns too instead of inheriting GCN/RF.
            self.assertEqual(by_val["0.754"]["row_label_parts"], ["Average", "", ""])

            # Table 2: repeated category in col 2 keeps first column as row_label.
            self.assertEqual(by_val["0.812"]["row_label"], "Alpha")
            self.assertEqual(by_val["0.812"]["row_label_parts"], ["Alpha", "Linear"])
            self.assertIsNone(by_val["0.812"]["row_label_unresolved"])
            self.assertEqual(by_val["0.834"]["row_label"], "Beta")
            self.assertEqual(by_val["0.834"]["row_label_parts"], ["Beta", "Linear"])

            # Table 3: single-label-column table does not fill down blank rows or flag duplicate labels.
            self.assertEqual(by_val["0.901"]["row_label_parts"], ["Gamma"])
            self.assertIsNone(by_val["0.901"]["row_label_unresolved"])
            self.assertEqual(by_val["0.902"]["row_label_parts"], ["Gamma"])
            self.assertIsNone(by_val["0.902"]["row_label_unresolved"])
            self.assertEqual(by_val["0.903"]["row_label"], "")
            self.assertEqual(by_val["0.903"]["row_label_parts"], [])
            self.assertIsNone(by_val["0.903"]["row_label_unresolved"])
            self.assertNotIn("row '", by_val["0.903"]["source_locator"])

    def test_printed_unit_prefix_scoping_and_unicode_minus(self) -> None:
        self.assertEqual(kb_extract.printed_unit("12.5", "% saved"), "percent")
        self.assertEqual(kb_extract.printed_unit("12.5", "% change"), "percent")
        self.assertEqual(kb_extract.printed_unit("12.5", "% cost-savings"), "percent")
        self.assertIsNone(kb_extract.printed_unit("12.5", "Sample+10%WGS"))
        self.assertEqual(kb_extract.read_cell_value("\u2212 208.11"), ("-208.11", None))

        decider = kb_extract.build_decider(REPO_ROOT)
        cond_under_acc, _ = kb_extract.decide_cell(
            decider,
            metric_levels=["% tumour", "Accuracy"],
            metric_read_from="column_header",
            system_text="ModelA",
            system_read_from="row_label",
            assessment_text="Bench",
            assessment_read_from="caption",
            printed_value="0.91",
            header_present=True,
            header_reason="",
        )
        self.assertEqual(cond_under_acc["metric"]["decided"], "accuracy")
        self.assertIsNone(cond_under_acc["unit"]["decided"])

        pct_saving, _ = kb_extract.decide_cell(
            decider,
            metric_levels=["% cost-savings"],
            metric_read_from="column_header",
            system_text="AWS",
            system_read_from="row_label",
            assessment_text="Bench",
            assessment_read_from="caption",
            printed_value="12.5",
            header_present=True,
            header_reason="",
        )
        self.assertEqual(pct_saving["unit"]["decided"], "percent")
        self.assertIsNone(pct_saving["metric"]["decided"])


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

    def test_shared_grid_pass_cases_match_expected_misaligned_and_row_parts(self) -> None:
        cases = json.loads((REPO_ROOT / "shared" / "omics" / "extract" / "grid-pass-cases.json").read_text("utf-8"))
        for case in cases:
            with self.subTest(case=case["name"]):
                out = kb_extract.extract_markup_candidates(
                    raw_bytes=case["html"].encode("utf-8"),
                    copy_kind="html",
                    source_id=f"case-{case['name']}",
                    obj_sha="0" * 64,
                    root=REPO_ROOT,
                )
                got_mis = [
                    {"row": int(m["row"]), "reason": m["reason"]}
                    for m in out["misaligned_rows"]
                ]
                self.assertEqual(got_mis, case["expected_misaligned"])
                got_cells = [
                    {
                        "row": int(c["position"]["row"]),
                        "value": c["printed_value"],
                        "row_label_parts": c.get("row_label_parts") or [],
                        "row_label_unresolved": c.get("row_label_unresolved"),
                        "row_section": c.get("row_section"),
                        "locator": c["source_locator"].split(" (layer ")[0],
                    }
                    for c in out["candidates"]
                ]
                self.assertEqual(got_cells, case["expected_cells"])

    def test_ts_extract_source_records_misaligned_row_refusals(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _init_store(root)
            orig_run = kb_ingest.subprocess.run

            class FakeProc:
                returncode = 0
                stderr = ""
                stdout = ""

            def fake_run(cmd, **_kwargs):
                out_idx = cmd.index("--out") + 1
                batch_idx = cmd.index("--batch") + 1
                ext_dir = Path(cmd[out_idx]) / cmd[batch_idx] / "extract"
                ext_dir.mkdir(parents=True, exist_ok=True)
                (ext_dir / "candidates.jsonl").write_text("", encoding="utf-8")
                (ext_dir / "coverage.json").write_text(
                    json.dumps({
                        "layers": [{"tables": 1}],
                        "skipped": [],
                        "misaligned_rows": [
                            {"table_index": 0, "row": 2, "reason": "value_position_shifted_left", "copy_kind": "html"}
                        ],
                    }),
                    encoding="utf-8",
                )
                return FakeProc()

            orig_tsx_bin = kb_ingest.tsx_bin
            kb_ingest.subprocess.run = fake_run  # type: ignore[assignment]
            kb_ingest.tsx_bin = lambda: Path("tsx")  # type: ignore[assignment]
            try:
                cands, tables_n, refusals = kb_ingest.ts_extract_source(
                    "src-ts-mis", root, "2026-12-04", obj_sha="a" * 64, copy_kind="html"
                )
            finally:
                kb_ingest.subprocess.run = orig_run
                kb_ingest.tsx_bin = orig_tsx_bin
            self.assertEqual(cands, [])
            self.assertEqual(tables_n, 1)
            self.assertEqual(
                refusals,
                [{
                    "copy_kind": "html",
                    "target": "src-ts-mis",
                    "reason": "misaligned_row:value_position_shifted_left",
                    "detail": "table=0 row=2",
                }],
            )


if __name__ == "__main__":
    unittest.main()

"""Unit tests for kb/tools/ingest_issue.py."""
from __future__ import annotations

import unittest

import kb.tools.ingest_issue as ingest_issue


class IngestIssueTests(unittest.TestCase):
    def test_extracts_doi_from_issue_template_body(self) -> None:
        body = (
            "### Paper identifier or URL\n\n"
            "10.1038/s41588-023-01465-0\n\n"
            "### Target biological use case (optional)\n\n"
            "splicing-follow-up\n"
        )
        self.assertEqual(ingest_issue.extract_paper_target(body), "10.1038/s41588-023-01465-0")

    def test_format_comment_includes_pipeline_qc_when_provided(self) -> None:
        receipt = {
            "study_key": "doi:10.1234/example",
            "output_sha256": "a" * 64,
            "candidates_sha256": "b" * 64,
            "totals": {"sources": 1, "tables": 2, "candidate_cells": 10},
            "used_for_tables": [{"copy_kind": "pmc_xml", "source_id": "source-1", "tables": 2, "candidate_cells": 10}],
            "copies": [{"kind": "pmc_xml", "status": "ok"}],
            "sources": [{"source_id": "source-1", "obtained_via": "pmc_xml", "artifact_sha256": "c" * 64, "tables": 2, "candidate_cells": 10}],
            "refusals": [],
        }
        pipeline = {
            "output_sha256": "d" * 64,
            "promote": {"kept_cells": 8, "records": 14, "batch_sha256": "e" * 64},
            "grounding": {
                "linked_configurations": 2,
                "control_configurations": 1,
                "linked_datasets": 1,
                "linked_tasks": 1,
                "copied_evaluations": 1,
                "unresolved_configurations": 1,
                "unlinked_protocols": 0,
            },
            "qc_counts": {"high": 1, "medium": 1, "info": 1},
            "qc_findings": [
                {"rule": "point-outside-ci", "severity": "high", "summary": "Value outside CI."},
                {"rule": "grim-granularity", "severity": "medium", "summary": "Impossible proportion for N=50."},
            ],
        }
        md = ingest_issue.format_receipt_comment(receipt, changed=True, pipeline_receipt=pipeline)
        self.assertIn("Entity grounding and automated QC", md)
        self.assertIn("point-outside-ci", md)
        self.assertIn("grim-granularity", md)
        self.assertIn("<!-- paper-ingest:study=doi:10.1234/example:sha256=", md)

        plain = ingest_issue.format_receipt_comment(receipt, changed=False)
        self.assertNotIn("Entity grounding and automated QC", plain)


if __name__ == "__main__":
    unittest.main()

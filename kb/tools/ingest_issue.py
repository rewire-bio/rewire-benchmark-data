"""Helper for ingest.yml: extract targets from paper issues and format plain-word receipts.

Usage:
    python3 kb/tools/ingest_issue.py extract --body-file issue_body.txt
    python3 kb/tools/ingest_issue.py check-comments --comments-file comments.json --receipt ingest.json
    python3 kb/tools/ingest_issue.py format --receipt ingest.json [--changed] [--unchanged-rerun] [--run-url URL]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
from pathlib import Path
from typing import Any

ATTACHMENT_RE = re.compile(
    r"https://github\.com/(?:user-attachments/files/[^\s<>\"'`\)]+|[^/\s]+/[^/\s]+/files/[^\s<>\"'`\)]+)",
    re.IGNORECASE,
)
DOI_URL_RE = re.compile(r"https?://(?:dx\.)?doi\.org/(10\.\d{4,9}/[^\s<>\"'`\)]+)", re.IGNORECASE)
BARE_DOI_RE = re.compile(r"(?:^|[\s(>\"'`]|doi:\s*)(10\.\d{4,9}/[^\s<>\"'`\)]+)", re.IGNORECASE)
URL_RE = re.compile(r"https?://[^\s<>\"'`\)]+", re.IGNORECASE)
PMCID_RE = re.compile(r"\b(PMC\d{4,10})\b", re.IGNORECASE)
IGNORED_URL_RE = re.compile(
    r"(?:linkedin\.com|twitter\.com|x\.com/|bsky\.app|github\.com/[^/]+/[^/]+/(?:issues|pull)/)",
    re.IGNORECASE,
)


def _strip_trailing_punct(text: str) -> str:
    return text.rstrip(".,;:!?")


def extract_paper_target(issue_body: str) -> str | None:
    """Extract an attached file URL, DOI, web URL, or PMCID from an issue body."""
    body = str(issue_body or "")
    att = ATTACHMENT_RE.search(body)
    if att:
        return _strip_trailing_punct(att.group(0))

    doi_url = DOI_URL_RE.search(body)
    if doi_url:
        return _strip_trailing_punct(urllib.parse.unquote(doi_url.group(1))).rstrip("/.")

    bare_doi = BARE_DOI_RE.search(body)
    if bare_doi:
        return _strip_trailing_punct(bare_doi.group(1)).rstrip("/.")

    for match in URL_RE.finditer(body):
        candidate = _strip_trailing_punct(match.group(0))
        if not IGNORED_URL_RE.search(candidate):
            return candidate

    pmc = PMCID_RE.search(body)
    if pmc:
        return pmc.group(1).upper()
    return None


def marker_for(study_key: str, output_sha256: str) -> str:
    return f"<!-- paper-ingest:study={study_key}:sha256={output_sha256} -->"


def has_matching_comment(comments: list[dict[str, Any]], study_key: str, output_sha256: str) -> bool:
    needle = marker_for(study_key, output_sha256)
    return any(needle in str(comment.get("body") or "") for comment in comments)


def format_receipt_comment(
    receipt: dict[str, Any],
    *,
    changed: bool,
    unchanged_rerun: bool = False,
    run_url: str = "",
    branch_note: str = "",
    pipeline_receipt: dict[str, Any] | None = None,
) -> str:
    totals = receipt.get("totals") or {}
    sources = receipt.get("sources") or []
    copies = receipt.get("copies") or []
    refusals = receipt.get("refusals") or []
    used = receipt.get("used_for_tables") or []
    study_key = receipt.get("study_key", "")
    out_sha = receipt.get("output_sha256", "")

    lines: list[str] = []
    if unchanged_rerun:
        lines.append("### Paper ingestion rerun (no changes)")
        lines.append("")
        lines.append(
            f"Running ingestion again for study `{study_key}` changed nothing: "
            "no new source records or archive manifest rows were written, and the receipt hash is unchanged."
        )
    else:
        lines.append("### Paper ingestion receipt")
        lines.append("")
        if changed:
            lines.append(
                f"Archived and read study `{study_key}`. Source records and archive manifest rows were updated; "
                "no pull request was opened and no result records were written."
            )
        else:
            lines.append(
                f"Checked study `{study_key}`. No new source records or archive manifest rows were needed "
                "(existing store records and archived bytes were reused)."
            )

    if branch_note:
        lines.append(branch_note)

    lines.append("")
    if used:
        used_desc = ", ".join(
            f"`{u['copy_kind']}` (`{u['source_id']}`: {u['tables']} tables, {u['candidate_cells']} candidate cells)"
            for u in used
        )
        lines.append(f"- **Copy used for tables:** {used_desc}")
    else:
        lines.append("- **Copy used for tables:** none (0 tables and 0 candidate cells read)")

    lines.append(
        f"- **Totals:** {totals.get('sources', 0)} source(s), "
        f"{totals.get('tables', 0)} table(s), {totals.get('candidate_cells', 0)} candidate cell(s)"
    )

    tried_desc = []
    for copy in copies:
        status = copy.get("status", "")
        reason = copy.get("reason")
        tag = f"{copy.get('kind')}: {status}" + (f" ({reason})" if reason else "")
        tried_desc.append(tag)
    if tried_desc:
        lines.append(f"- **Copies checked:** {'; '.join(tried_desc)}")

    if sources:
        lines.append("")
        lines.append("**Sources**")
        lines.append("")
        for src in sources:
            alt = src.get("alternate_hashes") or []
            alt_note = f"; re-downloaded hash noted: `{alt[0][:12]}...`" if alt else ""
            lines.append(
                f"- `{src['source_id']}` via `{src['obtained_via']}` "
                f"(sha256 `{src['artifact_sha256'][:12]}...`, tables={src['tables']}, "
                f"cells={src['candidate_cells']}{alt_note})"
            )

    if refusals:
        lines.append("")
        lines.append("**Could not read / refusals**")
        lines.append("")
        for ref in refusals:
            detail = f" ({ref['detail']})" if ref.get("detail") else ""
            lines.append(f"- `{ref.get('copy_kind')}` at `{ref.get('target')}`: {ref.get('reason')}{detail}")

    lines.append("")
    lines.append(
        f"- **Receipt hash:** `{out_sha}` | **Candidates hash:** `{receipt.get('candidates_sha256', '')}`"
    )
    if pipeline_receipt:
        prom = pipeline_receipt.get("promote") or {}
        gr = pipeline_receipt.get("grounding") or {}
        qcounts = pipeline_receipt.get("qc_counts") or {}
        qfindings = pipeline_receipt.get("qc_findings") or []
        lines.append("")
        lines.append("**Entity grounding and automated QC**")
        lines.append("")
        lines.append(
            f"- **Promoted draft:** {prom.get('kept_cells', 0)} cell(s), {prom.get('records', 0)} record(s) "
            f"(not committed automatically; `promote` hash `{str(prom.get('batch_sha256', ''))[:12]}`)"
        )
        lines.append(
            f"- **Auto-grounded:** {gr.get('linked_configurations', 0)} configuration(s) linked, "
            f"{gr.get('control_configurations', 0)} control(s) tagged, {gr.get('linked_datasets', 0)} dataset(s) linked, "
            f"{gr.get('linked_tasks', 0)} task link(s), {gr.get('copied_evaluations', 0)} copied baseline evaluation(s)"
        )
        lines.append(
            f"- **Remaining manual links:** {gr.get('unresolved_configurations', 0)} configuration(s) needing parent, "
            f"{gr.get('unlinked_protocols', 0)} unlinked protocol(s)"
        )
        lines.append(
            f"- **QC flags:** {qcounts.get('high', 0)} high, {qcounts.get('medium', 0)} medium, {qcounts.get('info', 0)} info "
            f"(pipeline hash `{str(pipeline_receipt.get('output_sha256', ''))[:12]}`)"
        )
        for item in [f for f in qfindings if f.get("severity") in ("high", "medium")][:12]:
            lines.append(f"- **[{str(item.get('severity', '')).upper()}] `{item.get('rule', '')}`:** {item.get('summary', '')}")
    if run_url:
        lines.append(f"- **Workflow run:** {run_url}")
    lines.append("")
    lines.append(marker_for(study_key, out_sha))
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="Issue helper for ingest.yml.")
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_ext = sub.add_parser("extract", help="Extract DOI, URL, or attached file URL from issue body.")
    p_ext.add_argument("--body-file", type=Path, required=True)

    p_chk = sub.add_parser("check-comments", help="Check whether issue already has a matching receipt comment.")
    p_chk.add_argument("--comments-file", type=Path, required=True)
    p_chk.add_argument("--receipt", type=Path, required=True)

    p_fmt = sub.add_parser("format", help="Format a plain-words Markdown receipt comment.")
    p_fmt.add_argument("--receipt", type=Path, required=True)
    p_fmt.add_argument("--pipeline-receipt", type=Path, default=None)
    p_fmt.add_argument("--changed", action="store_true")
    p_fmt.add_argument("--unchanged-rerun", action="store_true")
    p_fmt.add_argument("--run-url", default="")
    p_fmt.add_argument("--branch-note", default="")

    args = parser.parse_args()
    if args.cmd == "extract":
        target = extract_paper_target(args.body_file.read_text("utf-8"))
        if target:
            print(target)
        return 0
    if args.cmd == "check-comments":
        comments = json.loads(args.comments_file.read_text("utf-8"))
        receipt = json.loads(args.receipt.read_text("utf-8"))
        matched = has_matching_comment(comments, receipt["study_key"], receipt["output_sha256"])
        print("true" if matched else "false")
        return 0
    if args.cmd == "format":
        receipt = json.loads(args.receipt.read_text("utf-8"))
        pipeline_receipt = (
            json.loads(args.pipeline_receipt.read_text("utf-8"))
            if args.pipeline_receipt is not None and args.pipeline_receipt.exists()
            else None
        )
        print(
            format_receipt_comment(
                receipt,
                changed=args.changed,
                unchanged_rerun=args.unchanged_rerun,
                run_url=args.run_url,
                branch_note=args.branch_note,
                pipeline_receipt=pipeline_receipt,
            )
        )
        return 0
    return 1


if __name__ == "__main__":
    raise SystemExit(main())

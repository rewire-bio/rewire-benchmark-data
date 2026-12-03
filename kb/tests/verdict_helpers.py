"""Test helpers for table verifier and PR gate unit tests under kb/tests/."""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

KB_DIR = Path(__file__).resolve().parents[1]
if str(KB_DIR) not in sys.path:
    sys.path.insert(0, str(KB_DIR))

import verify  # noqa: E402


def extract_claims_from_prompt(user_payload: str) -> list[dict[str, Any]]:
    """Extract promoted claims JSON from delimited model user prompt data blocks."""
    start_tag = "<promoted_claims_data>\n"
    end_tag = "\n</promoted_claims_data>"
    if start_tag in user_payload and end_tag in user_payload:
        body = user_payload.split(start_tag, 1)[1].split(end_tag, 1)[0]
        return json.loads(body.replace("<\\/promoted_claims_data>", "</promoted_claims_data>"))
    return json.loads(user_payload.split("Promoted claims JSON:\n", 1)[1])


def make_test_cleared_verdict_doc(
    *,
    root: Path,
    source_id: str,
    artifact_sha256: str,
    table_index: int,
    table_label: str,
    results: list[dict[str, Any]],
    records_by_id: dict[str, dict[str, Any]],
    verdict_dir: Path,
    model_mode: str = "live",
    model_id: str = "claude-haiku-4-5-20251001",
    request_id: str = "req_test_helper",
    deterministic_digest: str = "0" * 64,
    date_str: str = "2026-12-03",
) -> dict[str, Any]:
    """Construct a synthetic cleared verdict file strictly inside kb/tests/."""
    table_hash = verify.compute_table_content_hash(
        verifier_version=verify.VERIFIER_VERSION,
        source_id=source_id,
        artifact_sha256=artifact_sha256,
        table_index=table_index,
        results=results,
        records_by_id=records_by_id,
    )
    _, prompt_sha = verify._load_prompt_text_and_hash(root)
    result_ids = sorted(str(r["id"]) for r in results)
    raw_outcomes = [
        {"result_id": rid, "verdict": "confirmed", "reason": "", "mismatched_fields": []}
        for rid in result_ids
    ]
    vdoc = {
        "schema_version": "1",
        "verifier_version": verify.VERIFIER_VERSION,
        "table_content_hash": table_hash,
        "verdict": "cleared",
        "date": date_str,
        "verified_at": f"{date_str}T00:00:00Z",
        "source_id": source_id,
        "artifact_sha256": artifact_sha256,
        "table_index": table_index,
        "table_label": table_label,
        "result_ids": result_ids,
        "readers": {
            "deterministic": {"id": verify.DETERMINISTIC_READER_ID, "digest": deterministic_digest},
            "model": {
                "id": model_id,
                "mode": model_mode,
                "prompt_path": str(verify.PROMPT_REL_PATH),
                "prompt_sha256": prompt_sha,
                "request_id": request_id,
                "raw_response": {
                    "id": "msg_test_helper",
                    "model": model_id,
                    "content": [{"type": "text", "text": json.dumps({"outcomes": raw_outcomes})}],
                },
            },
        },
        "outcomes": [
            {
                "result_id": rid,
                "verdict": "cleared",
                "reasons": [],
                "deterministic": {"verdict": "confirmed", "reasons": []},
                "model": {"verdict": "confirmed", "reasons": [], "mismatched_fields": []},
                "grounding": {"grounded": True, "reason": ""},
            }
            for rid in result_ids
        ],
    }
    vpath = verdict_dir / verify.VERDICT_VERSION_DIR / f"{table_hash}.json"
    vpath.parent.mkdir(parents=True, exist_ok=True)
    vpath.write_text(json.dumps(vdoc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {
        "verdict_path": vpath,
        "summary": {
            "date": date_str,
            "tables": [
                {
                    "source_id": source_id,
                    "table_index": table_index,
                    "table_label": table_label,
                    "table_content_hash": table_hash,
                    "verdict": "cleared",
                    "verdict_file": vpath.relative_to(root).as_posix() if vpath.is_relative_to(root) else vpath.as_posix(),
                    "outcomes": vdoc["outcomes"],
                }
            ],
        },
    }

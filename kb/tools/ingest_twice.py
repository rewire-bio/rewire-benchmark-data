"""Build records twice from a fixture and verify byte-identical output.

Usage:
    python3 kb/tools/ingest_twice.py [--fixture kb/tests/fixtures/ingest_twice.json]

Each stage turns the previous stage's outputs into deterministic records using
the content-derived ID functions in kb/identity.py. Later ingestion nodes can
append stages (for example grounding, review or store writing) to the pipeline.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

KB_DIR = Path(__file__).resolve().parents[1]
if str(KB_DIR) not in sys.path:
    sys.path.insert(0, str(KB_DIR))

import identity  # noqa: E402

DEFAULT_FIXTURE = KB_DIR / "tests" / "fixtures" / "ingest_twice.json"


def stage_source(fixture: dict[str, Any]) -> tuple[str, str, dict[str, Any]]:
    raw = fixture["source"]
    skey = identity.source_key(raw)
    sid = identity.source_id(skey)
    record = {
        "id": sid,
        "kind": "source",
        "name": raw["name"],
        "description": raw["description"],
        "status": raw.get("status", "discovered"),
        "facets": raw.get("facets", {}),
        "source_ids": [],
        "links": [],
        "attributes": dict(raw["attributes"]),
    }
    return skey, sid, record


def stage_configurations(
    skey: str,
    sid: str,
    candidates: list[dict[str, Any]],
) -> tuple[dict[tuple[str, str, str], str], list[dict[str, Any]]]:
    ids: dict[tuple[str, str, str], str] = {}
    records: list[dict[str, Any]] = []
    for row in candidates:
        key = (row["system_name"], row.get("checkpoint", ""), row.get("training_setting", ""))
        if key in ids:
            continue
        cid = identity.configuration_id(
            source_key=skey,
            system_name=row["system_name"],
            checkpoint=row.get("checkpoint", ""),
            training_setting=row.get("training_setting", ""),
        )
        ids[key] = cid
        attrs: dict[str, Any] = {"reported_name": row["system_name"]}
        if row.get("checkpoint"):
            attrs["checkpoint"] = row["checkpoint"]
        if row.get("training_setting"):
            attrs["training_setting"] = row["training_setting"]
        records.append({
            "id": cid,
            "kind": "configuration",
            "name": row["system_name"],
            "description": f"Source-reported configuration for {row['system_name']}.",
            "status": "discovered",
            "facets": {},
            "source_ids": [sid],
            "links": [],
            "attributes": attrs,
        })
    return ids, records


def stage_protocols(
    skey: str,
    sid: str,
    candidates: list[dict[str, Any]],
) -> tuple[dict[tuple[str, str, str, str, str], str], list[dict[str, Any]]]:
    ids: dict[tuple[str, str, str, str, str], str] = {}
    records: list[dict[str, Any]] = []
    for row in candidates:
        key = (
            row["procedure"],
            row.get("dataset", ""),
            row.get("metric", ""),
            row.get("unit", ""),
            row.get("split", ""),
        )
        if key in ids:
            continue
        pid = identity.protocol_id(
            source_key=skey,
            procedure=row["procedure"],
            dataset=row.get("dataset", ""),
            metric=row.get("metric", ""),
            unit=row.get("unit", ""),
            split=row.get("split", ""),
        )
        ids[key] = pid
        attrs: dict[str, Any] = {
            "procedure": row["procedure"],
            "metric": row["metric"],
            "metric_direction": row["metric_direction"],
            "unit": row["unit"],
        }
        if row.get("dataset"):
            attrs["dataset"] = row["dataset"]
        records.append({
            "id": pid,
            "kind": "protocol",
            "name": f"{row['procedure']} ({row['metric']})",
            "description": f"Source-defined protocol: {row['procedure']}.",
            "status": "discovered",
            "facets": {},
            "source_ids": [sid],
            "links": [],
            "attributes": attrs,
        })
    return ids, records


def stage_evaluations(
    sid: str,
    candidates: list[dict[str, Any]],
    config_ids: dict[tuple[str, str, str], str],
    proto_ids: dict[tuple[str, str, str, str, str], str],
) -> tuple[dict[tuple[str, str], str], list[dict[str, Any]]]:
    ids: dict[tuple[str, str], str] = {}
    records: list[dict[str, Any]] = []
    for row in candidates:
        cid = config_ids[(row["system_name"], row.get("checkpoint", ""), row.get("training_setting", ""))]
        pid = proto_ids[(row["procedure"], row.get("dataset", ""), row.get("metric", ""), row.get("unit", ""), row.get("split", ""))]
        pair = (pid, cid)
        if pair in ids:
            continue
        eid = identity.evaluation_id(protocol_id=pid, configuration_id=cid)
        ids[pair] = eid
        records.append({
            "id": eid,
            "kind": "evaluation",
            "name": f"{row['system_name']} on {row['procedure']} ({row['metric']})",
            "description": f"Evaluation of {row['system_name']} on {row['procedure']}.",
            "status": "discovered",
            "facets": {},
            "source_ids": [sid],
            "links": [
                {"relation": "system", "target_id": cid},
                {"relation": "assessment", "target_id": pid},
            ],
            "attributes": {
                "origin": "author_reported",
                "protocol": row["procedure"],
                "comparison": {
                    "protocol_id": pid,
                    "split": row.get("split") or None,
                },
            },
        })
    return ids, records


def stage_results(
    skey: str,
    sid: str,
    candidates: list[dict[str, Any]],
    config_ids: dict[tuple[str, str, str], str],
    proto_ids: dict[tuple[str, str, str, str, str], str],
    eval_ids: dict[tuple[str, str], str],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for row in candidates:
        cid = config_ids[(row["system_name"], row.get("checkpoint", ""), row.get("training_setting", ""))]
        pid = proto_ids[(row["procedure"], row.get("dataset", ""), row.get("metric", ""), row.get("unit", ""), row.get("split", ""))]
        eid = eval_ids[(pid, cid)]
        rid = identity.result_id(
            source_key=skey,
            candidate_id=row.get("candidate_id", ""),
            locator=row.get("source_locator", ""),
            metric=row["metric"],
            system_name=row["system_name"],
        )
        records.append({
            "id": rid,
            "kind": "result",
            "name": f"{row['system_name']} ({row['metric']})",
            "description": "Reported measurement from fixture candidate.",
            "status": "discovered",
            "facets": {},
            "source_ids": [sid],
            "links": [{"relation": "evaluation", "target_id": eid}],
            "attributes": {
                "metric": row["metric"],
                "metric_direction": row["metric_direction"],
                "unit": row["unit"],
                "printed_value": row["printed_value"],
                "numeric_value": row["numeric_value"],
                "source_locator": row["source_locator"],
            },
        })
    return records


def build_records(fixture: dict[str, Any]) -> list[dict[str, Any]]:
    """Run all build stages and return records sorted by ID."""
    candidates = fixture["candidates"]
    skey, sid, src_record = stage_source(fixture)
    config_ids, config_records = stage_configurations(skey, sid, candidates)
    proto_ids, proto_records = stage_protocols(skey, sid, candidates)
    eval_ids, eval_records = stage_evaluations(sid, candidates, config_ids, proto_ids)
    result_records = stage_results(skey, sid, candidates, config_ids, proto_ids, eval_ids)
    all_records = [src_record, *config_records, *proto_records, *eval_records, *result_records]
    all_records.sort(key=lambda r: r["id"])
    return all_records


def serialise_jsonl(records: list[dict[str, Any]]) -> bytes:
    lines = [json.dumps(record, ensure_ascii=False, separators=(",", ":")) for record in records]
    return ("\n".join(lines) + "\n").encode("utf-8")


def run_twice(fixture_path: Path = DEFAULT_FIXTURE) -> tuple[bytes, bytes, list[dict[str, Any]]]:
    """Load the fixture twice independently, build records each time, and return both byte outputs."""
    fixture_one = json.loads(fixture_path.read_text("utf-8"))
    fixture_two = json.loads(fixture_path.read_text("utf-8"))
    records_one = build_records(fixture_one)
    records_two = build_records(fixture_two)
    return serialise_jsonl(records_one), serialise_jsonl(records_two), records_one


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify deterministic ingestion from a fixture.")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    args = parser.parse_args()
    first, second, records = run_twice(args.fixture)
    if first != second:
        print("ERROR: building twice produced different bytes", file=sys.stderr)
        return 1
    ids = [r["id"] for r in records]
    if len(ids) != len(set(ids)):
        print("ERROR: duplicate record IDs produced", file=sys.stderr)
        return 1
    digest = hashlib.sha256(first).hexdigest()
    print(f"ingest_twice OK: {len(records)} records, sha256={digest}, bytes={len(first)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

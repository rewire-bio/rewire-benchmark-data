"""Build records twice from a fixture and verify byte-identical output.

Usage:
    python3 kb/tools/ingest_twice.py [--fixture kb/tests/fixtures/ingest_twice.json]

Each stage turns the previous stage's outputs into deterministic records using
the study key, source key and content-derived ID functions in kb/identity.py.
Later ingestion nodes can append stages (for example grounding, review or
store writing) to the pipeline.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

KB_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = KB_DIR.parent
for _p in (str(REPO_ROOT), str(KB_DIR)):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import identity  # noqa: E402
import ingest as kb_ingest  # noqa: E402
import migrate as kb_migrate  # noqa: E402
import promote as kb_promote  # noqa: E402

DEFAULT_FIXTURE = KB_DIR / "tests" / "fixtures" / "ingest_twice.json"
DEFAULT_PAPER_FIXTURE = KB_DIR / "tests" / "fixtures" / "ingest_paper"


def stage_sources(fixture: dict[str, Any]) -> tuple[dict[str, tuple[str, str, str]], list[dict[str, Any]]]:
    raw_sources = fixture.get("sources")
    if raw_sources is None:
        raw_sources = {"paper": fixture["source"]}
    source_meta: dict[str, tuple[str, str, str]] = {}
    records: list[dict[str, Any]] = []
    for ref, raw in raw_sources.items():
        st_key = identity.study_key(raw)
        skey = identity.source_key(raw)
        sid = identity.source_id(skey)
        source_meta[ref] = (st_key, skey, sid)
        records.append({
            "id": sid,
            "kind": "source",
            "name": raw["name"],
            "description": raw["description"],
            "status": raw.get("status", "discovered"),
            "facets": raw.get("facets", {}),
            "source_ids": [],
            "links": [],
            "attributes": dict(raw["attributes"]),
        })
    return source_meta, records


def _candidate_source(row: dict[str, Any], source_meta: dict[str, tuple[str, str, str]]) -> tuple[str, str]:
    ref = row.get("source")
    if ref is None:
        ref = next(iter(source_meta))
    _, skey, sid = source_meta[ref]
    return skey, sid


def stage_configurations(
    source_meta: dict[str, tuple[str, str, str]],
    candidates: list[dict[str, Any]],
) -> tuple[dict[tuple[str, str, str, str], str], list[dict[str, Any]]]:
    ids: dict[tuple[str, str, str, str], str] = {}
    records: list[dict[str, Any]] = []
    for row in candidates:
        skey, sid = _candidate_source(row, source_meta)
        key = (skey, row["system_name"], row.get("checkpoint", ""), row.get("training_setting", ""))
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
    source_meta: dict[str, tuple[str, str, str]],
    candidates: list[dict[str, Any]],
) -> tuple[dict[tuple[str, str, str, str, str, str], str], list[dict[str, Any]]]:
    ids: dict[tuple[str, str, str, str, str, str], str] = {}
    records: list[dict[str, Any]] = []
    for row in candidates:
        skey, sid = _candidate_source(row, source_meta)
        key = (
            skey,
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
    source_meta: dict[str, tuple[str, str, str]],
    candidates: list[dict[str, Any]],
    config_ids: dict[tuple[str, str, str, str], str],
    proto_ids: dict[tuple[str, str, str, str, str, str], str],
) -> tuple[dict[tuple[str, str], str], list[dict[str, Any]]]:
    ids: dict[tuple[str, str], str] = {}
    records: list[dict[str, Any]] = []
    for row in candidates:
        skey, sid = _candidate_source(row, source_meta)
        cid = config_ids[(skey, row["system_name"], row.get("checkpoint", ""), row.get("training_setting", ""))]
        pid = proto_ids[(skey, row["procedure"], row.get("dataset", ""), row.get("metric", ""), row.get("unit", ""), row.get("split", ""))]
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
    source_meta: dict[str, tuple[str, str, str]],
    candidates: list[dict[str, Any]],
    config_ids: dict[tuple[str, str, str, str], str],
    proto_ids: dict[tuple[str, str, str, str, str, str], str],
    eval_ids: dict[tuple[str, str], str],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    for row in candidates:
        skey, sid = _candidate_source(row, source_meta)
        cid = config_ids[(skey, row["system_name"], row.get("checkpoint", ""), row.get("training_setting", ""))]
        pid = proto_ids[(skey, row["procedure"], row.get("dataset", ""), row.get("metric", ""), row.get("unit", ""), row.get("split", ""))]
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
    source_meta, src_records = stage_sources(fixture)
    config_ids, config_records = stage_configurations(source_meta, candidates)
    proto_ids, proto_records = stage_protocols(source_meta, candidates)
    eval_ids, eval_records = stage_evaluations(source_meta, candidates, config_ids, proto_ids)
    result_records = stage_results(source_meta, candidates, config_ids, proto_ids, eval_ids)
    all_records = [*src_records, *config_records, *proto_records, *eval_records, *result_records]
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


def check_invariants(fixture_path: Path = DEFAULT_FIXTURE) -> None:
    """Verify study/source split and bioRxiv re-download invariance on the fixture."""
    fixture = json.loads(fixture_path.read_text("utf-8"))
    source_meta, _ = stage_sources(fixture)
    if "paper" in source_meta and "supplement" in source_meta:
        paper_study, paper_skey, paper_sid = source_meta["paper"]
        supp_study, supp_skey, supp_sid = source_meta["supplement"]
        if paper_study != supp_study:
            raise AssertionError(f"paper and supplement study keys differ: {paper_study} vs {supp_study}")
        if paper_skey == supp_skey or paper_sid == supp_sid:
            raise AssertionError("paper and supplement must have distinct source keys and source IDs")
    if "redownloaded_paper" in fixture:
        ids_before = [r["id"] for r in build_records(fixture)]
        redownloaded = json.loads(json.dumps(fixture))
        redownloaded["sources"]["paper"] = redownloaded["redownloaded_paper"]
        ids_after = [r["id"] for r in build_records(redownloaded)]
        if ids_before != ids_after:
            raise AssertionError("redownloading the bioRxiv PDF changed record IDs")


def _init_temp_git_store(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    (root / ".gitignore").write_text("/data/archive/cache/\nkb/build/\n", encoding="utf-8")
    (root / "data" / "entities").mkdir(parents=True, exist_ok=True)
    (root / "data" / "entities" / "sources.jsonl").write_text("", encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.email", "test@rewire.it"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "Test Runner"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=root, check=True)


def check_ingest_paper_twice(paper_dir: Path = DEFAULT_PAPER_FIXTURE) -> dict[str, Any]:
    """Run kb/ingest.py, kb/promote.py, and idempotent store add twice offline without an LLM call."""
    with tempfile.TemporaryDirectory(prefix="ingest-twice-") as tmp:
        tmp_path = Path(tmp)
        repo_root = tmp_path / "store"
        _init_temp_git_store(repo_root)
        out1 = tmp_path / "out1"
        out2 = tmp_path / "out2"
        prom1_dir = tmp_path / "prom1"
        prom1_repeat_dir = tmp_path / "prom1_repeat"
        prom2_dir = tmp_path / "prom2"

        receipt1 = kb_ingest.ingest(str(paper_dir), out_dir=out1, root=repo_root, date_str="2026-12-02")
        if receipt1["totals"]["tables"] != 3 or receipt1["totals"]["candidate_cells"] != 27:
            raise AssertionError(f"expected 3 tables and 27 candidates from {paper_dir}, got {receipt1['totals']}")
        if receipt1["used_for_tables"][0]["copy_kind"] != "jats_xml":
            raise AssertionError(f"expected jats_xml to be used for tables, got {receipt1['used_for_tables']}")

        sources_after_1 = kb_ingest.load_sources(repo_root)
        if len(sources_after_1) != 1:
            raise AssertionError(f"expected 1 source record after first run, got {len(sources_after_1)}")

        subprocess.run(["git", "add", "."], cwd=repo_root, check=True)
        subprocess.run(["git", "commit", "-q", "-m", "after ingest 1"], cwd=repo_root, check=True)

        out1_repeat = tmp_path / "out1_repeat"
        receipt1_repeat = kb_ingest.ingest(str(paper_dir), out_dir=out1_repeat, root=repo_root, date_str="2026-12-02")
        if (out1 / "candidates.jsonl").read_bytes() != (out1_repeat / "candidates.jsonl").read_bytes():
            raise AssertionError("candidates.jsonl differed between first and second ingest runs")
        if receipt1["output_sha256"] != receipt1_repeat["output_sha256"]:
            raise AssertionError("ingest.json receipt hash differed between first and second ingest runs")
        if (out1 / "ingest.json").read_bytes() != (out1_repeat / "ingest.json").read_bytes():
            raise AssertionError("ingest.json bytes differed between first and second ingest runs")
        if len(kb_ingest.load_sources(repo_root)) != 1:
            raise AssertionError("second ingest run added duplicate source record")

        prom1 = kb_promote.promote(
            out1,
            out_dir=prom1_dir,
            root=repo_root,
            store_commit="fixture-store-commit",
            use_label_stage=False,
            run_audit=True,
        )
        prom1_repeat = kb_promote.promote(
            out1,
            out_dir=prom1_repeat_dir,
            root=repo_root,
            store_commit="fixture-store-commit",
            use_label_stage=False,
            run_audit=True,
        )
        if (prom1_dir / "batch.jsonl").read_bytes() != (prom1_repeat_dir / "batch.jsonl").read_bytes():
            raise AssertionError("batch.jsonl differed between repeated promote runs")
        if (prom1_dir / "promote.json").read_bytes() != (prom1_repeat_dir / "promote.json").read_bytes():
            raise AssertionError("promote.json differed between repeated promote runs")
        if prom1["batch_sha256"] != prom1_repeat["batch_sha256"] or prom1["output_sha256"] != prom1_repeat["output_sha256"]:
            raise AssertionError("promote receipt hashes differed between repeated runs")

        shapes = [t["shape"] for t in prom1["tables"]]
        if shapes != ["systems_in_rows", "systems_in_columns", "refused"]:
            raise AssertionError(f"unexpected fixture table shapes: {shapes}")
        if prom1["totals"]["kept_cells"] != 14 or prom1["totals"]["excluded_cells"] != 13:
            raise AssertionError(f"unexpected fixture promote cell totals: {prom1['totals']}")
        if prom1["totals"]["needs_parent"] != 3 or prom1["totals"]["records"] != 26:
            raise AssertionError(f"unexpected fixture record totals: {prom1['totals']}")

        prom_records = [json.loads(line) for line in (prom1_dir / "batch.jsonl").read_text("utf-8").splitlines() if line.strip()]
        for rec in prom_records:
            if rec["kind"] == "result":
                if rec["status"] != "needs_review":
                    raise AssertionError(f"unexpected status on promoted result {rec['id']}: {rec['status']}")
                if not rec["attributes"].get("span") or not rec["attributes"].get("candidate_id"):
                    raise AssertionError(f"promoted result missing span or candidate_id: {rec['id']}")

        tsx_bin = REPO_ROOT / "node_modules" / ".bin" / "tsx"
        updated_db: Path | None = None
        if tsx_bin.is_file():
            cmd1 = [
                str(tsx_bin),
                str(REPO_ROOT / "scripts" / "omics" / "records.ts"),
                "add",
                "--root",
                str(repo_root),
                str((prom1_dir / "batch.jsonl").resolve()),
                "fixture-promote-1",
            ]
            r_add1 = subprocess.run(cmd1, cwd=REPO_ROOT, capture_output=True, text=True, check=True)
            if "Added 26 records." not in r_add1.stdout:
                raise AssertionError(f"unexpected first add output: {r_add1.stdout}")

            subprocess.run(["git", "add", "."], cwd=repo_root, check=True)
            subprocess.run(["git", "commit", "-q", "-m", "after promote add 1"], cwd=repo_root, check=True)

            r_add1_again = subprocess.run(cmd1, cwd=REPO_ROOT, capture_output=True, text=True, check=True)
            if "Added 0 records; skipped 26" not in r_add1_again.stdout:
                raise AssertionError(f"adding same batch a second time was not idempotent: {r_add1_again.stdout}")
        else:
            updated_db = tmp_path / "updated.sqlite"
            orig_cwd = Path.cwd()
            try:
                os.chdir(repo_root)
                conn = sqlite3.connect(updated_db)
                kb_migrate.load(conn)
                kb_migrate.derive(conn)
                conn.commit()
                kb_promote.insert_records_into_db(conn, repo_root, prom_records)
                conn.close()
            finally:
                os.chdir(orig_cwd)

        receipt2 = kb_ingest.ingest(str(paper_dir), out_dir=out2, root=repo_root, date_str="2026-12-02")
        if len(kb_ingest.load_sources(repo_root)) != 1:
            raise AssertionError("ingest after promote added duplicate source record")
        if receipt2["totals"] != receipt1["totals"]:
            raise AssertionError(f"ingest totals changed after promote: {receipt2['totals']} vs {receipt1['totals']}")

        prom2 = kb_promote.promote(
            out2,
            out_dir=prom2_dir,
            root=repo_root,
            db_path=updated_db,
            store_commit="fixture-store-commit",
            use_label_stage=False,
            run_audit=True,
        )
        if (prom2_dir / "batch.jsonl").read_bytes() != (prom1_dir / "batch.jsonl").read_bytes():
            raise AssertionError("second promote batch.jsonl differed from first after adding batch to store")
        if prom2["totals"]["configurations_new"] != 0 or prom2["totals"]["needs_parent"] != 3:
            raise AssertionError(f"unexpected needs_parent or configurations_new after store update: {prom2['totals']}")
        if prom2["totals"]["kept_cells"] != 14:
            raise AssertionError(f"second promote kept cell count changed: {prom2['totals']}")

        if tsx_bin.is_file():
            cmd2 = [
                str(tsx_bin),
                str(REPO_ROOT / "scripts" / "omics" / "records.ts"),
                "add",
                "--root",
                str(repo_root),
                str((prom2_dir / "batch.jsonl").resolve()),
                "fixture-promote-1",
            ]
            r_add2 = subprocess.run(cmd2, cwd=REPO_ROOT, capture_output=True, text=True, check=True)
            if f"Added 0 records; skipped {prom2['totals']['records']}" not in r_add2.stdout:
                raise AssertionError(f"second add should skip all existing records, got {r_add2.stdout}")

        status = subprocess.run(["git", "status", "--porcelain"], cwd=repo_root, capture_output=True, text=True, check=True)
        if status.stdout.strip():
            raise AssertionError(f"second ingest-promote-add run dirtied git status: {status.stdout}")

        return {"ingest": receipt1, "promote": prom1}


def main() -> int:
    parser = argparse.ArgumentParser(description="Verify deterministic ingestion from fixtures.")
    parser.add_argument("--fixture", type=Path, default=DEFAULT_FIXTURE)
    parser.add_argument("--paper-fixture", type=Path, default=DEFAULT_PAPER_FIXTURE)
    args = parser.parse_args()
    first, second, records = run_twice(args.fixture)
    if first != second:
        print("ERROR: building twice produced different bytes", file=sys.stderr)
        return 1
    ids = [r["id"] for r in records]
    if len(ids) != len(set(ids)):
        print("ERROR: duplicate record IDs produced", file=sys.stderr)
        return 1
    check_invariants(args.fixture)
    fixture_res = check_ingest_paper_twice(args.paper_fixture)
    paper_receipt = fixture_res["ingest"]
    prom_receipt = fixture_res["promote"]
    digest = hashlib.sha256(first).hexdigest()
    print(
        f"ingest_twice OK: {len(records)} fixture records (sha256={digest}), "
        f"paper fixture {paper_receipt['totals']['tables']} tables / "
        f"{paper_receipt['totals']['candidate_cells']} candidates, "
        f"{prom_receipt['totals']['results_created']} results / "
        f"{prom_receipt['totals']['records']} promoted records (sha256={prom_receipt['output_sha256']})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

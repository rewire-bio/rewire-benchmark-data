#!/usr/bin/env python3
"""Score model-extractor output with the benchmark's own Stage 1 to 3 code.

The benchmark's per-paper pipeline call (`stages._run_paper_pipeline_isolated`) is replaced, for
this process only, by a function that returns the extractor's stored candidates and records in
the same shape. Pairing, attachment and agreement then run unchanged.

Usage:
    python kb/model_extract/score.py --extract <dir from run.py> --out <dir> --db <base sqlite path>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import importlib.util  # noqa: E402

from common import PAPERS_PATH, REPO_ROOT, StoreSnapshot, build_base_sqlite, load_selected_papers  # noqa: E402


def _sha(obj: Any) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def make_replacement(extract_dir: Path):
    def fake_pipeline(*, source_id: str, run_dir: Path, **_kw: Any) -> dict[str, Any]:
        path = extract_dir / "papers" / f"{source_id}.json"
        doc = json.loads(path.read_text()) if path.is_file() else {"candidates": [], "records": [], "promote_json": {"tables": []}, "tables": 0}
        if "lazy" in doc:
            # A very large output: rebuild it from the stored session now, in full, rather than from a file.
            from model_extract.harness import outputs_from_stored

            lz = doc["lazy"]
            doc = outputs_from_stored(source_id, Path(lz["sealed"]), Path(lz["stored"]), Path(lz["scratch"]))
        cands = doc["candidates"]
        recs = doc["records"]
        kept = sum(len(t["kept_cells"]) for t in doc["promote_json"]["tables"])
        h_c, h_r = _sha(cands), _sha(recs)
        receipt = {
            "ingest": {"tables": doc["tables"], "candidate_cells": len(cands), "output_sha256": h_c},
            "promote": {"kept_cells": kept, "batch_sha256": h_r, "output_sha256": h_r},
            "grounding": {"grounding_changes_sha256": "", "linked_batch_sha256": h_r},
            "qc_findings": [],
            "output_sha256": _sha([h_c, h_r]),
        }
        return {
            "receipt": receipt,
            "ingest_json": {"totals": {"tables": doc["tables"]}, "candidates_sha256": h_c, "copies": [1], "sources": [{"source_id": source_id}]},
            "candidates": cands,
            "batch_records": recs,
            "promote_json": doc["promote_json"],
            "linked_records": recs,
            "source_records": [],
            "ingest_source_ids": [source_id],
            "removed_ids": set(),
            "db_path": None,
            "work_dir": run_dir,
            "elapsed_s": 0.0,
            "total_with_prep_s": 0.0,
            "breakdown_s": {},
            "peak_py_mb": 0.0,
            "hashes": {
                "ingest_output_sha256": h_c, "candidates_sha256": h_c, "promote_batch_sha256": h_r,
                "promote_output_sha256": h_r, "grounding_changes_sha256": "", "linked_batch_sha256": h_r,
                "pipeline_output_sha256": receipt["output_sha256"], "tool_agnostic_sha256": receipt["output_sha256"],
            },
        }

    return fake_pipeline


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--extract", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--db", type=Path, required=True)
    ap.add_argument("--set", dest="split", default="dev", choices=("dev",))
    ap.add_argument("--papers", type=Path, default=PAPERS_PATH, help="Paper list (papers.jsonl)")
    ap.add_argument("--scorer", type=Path, default=KB / "benchmark" / "stages.py",
                    help="stages.py to score with, loaded unchanged (default: this checkout's)")
    args = ap.parse_args()

    spec = importlib.util.spec_from_file_location("stages", args.scorer)
    stages = importlib.util.module_from_spec(spec)
    sys.modules["stages"] = stages
    spec.loader.exec_module(stages)

    papers = load_selected_papers(args.papers, split=args.split)
    snapshot = StoreSnapshot.load(REPO_ROOT)
    if not args.db.is_file():
        build_base_sqlite(REPO_ROOT, args.db)

    per_paper: dict[str, dict[str, Any]] = {}
    real_eval = stages._evaluate_single_paper

    def keep_eval(**kw: Any) -> dict[str, Any]:
        res = real_eval(**kw)
        per_paper[res["source_id"]] = res
        return res

    stages._run_paper_pipeline_isolated = make_replacement(args.extract)
    stages._evaluate_single_paper = keep_eval
    scratch = args.out / "scratch"
    scratch.mkdir(parents=True, exist_ok=True)
    res = stages.run_papers_stages_1_2_3_6_7(
        root=REPO_ROOT, base_db_path=args.db, snapshot=snapshot, papers=papers,
        scratch_dir=scratch, repeats=1, checkpoint_dir=None, resume=False, workers=1,
    )
    args.out.mkdir(parents=True, exist_ok=True)
    s2, s3 = res["stage2"], res["stage3"]
    summary = {
        "scorer": str(args.scorer),
        "found_at_right_cell": s2["matched_total"],
        "position_matched": s2.get("position_matched"),
        "unique_value_matched": s2.get("unique_value_matched"),
        "gold_total": s2["gold_results_total"],
        "same_row_value_col_differs": s2.get("same_row_value_col_differs"),
        "value_found_row_lost": s2.get("value_found_row_lost"),
        "ambiguous": s2.get("ambiguous"),
        "candidates": s2.get("unmatched_pipeline_cells", 0) + s2["matched_total"],
        "matched_and_promoted": s3["matched_and_promoted"],
        "promoted_results": s3.get("promoted_results"),
        "promoted_unmatched": s3.get("promoted_unmatched"),
        "dropped_in_promote": s3["dropped_in_promote"],
        "drop_reasons": s3.get("drop_reasons"),
        "fields": {f: {k: st.get(k) for k in ("agree", "disagree", "both_missing", "agreement_all")} for f, st in s3["fields"].items() if st.get("status") != "not_measured"},
        "per_paper": [
            {
                "source_id": sid,
                "gold": r["gold_results_total"],
                "candidates": r["cands_n"],
                "found": r["position_matched"] + r["unique_value_matched"],
                "position": r["position_matched"],
                "unique": r["unique_value_matched"],
                "col_differs": r["same_row_value_col_differs"],
                "row_lost": r["value_found_row_lost"],
                "ambiguous": r["ambiguous"],
                "matched_and_promoted": r["matched_and_promoted"],
                "promoted": r["promoted_results"],
                "drop_reasons": r["drop_reasons_exact"],
            }
            for sid, r in sorted(per_paper.items())
            if not r.get("cache_missing")
        ],
        "cache_missing": sorted(sid for sid, r in per_paper.items() if r.get("cache_missing")),
    }
    (args.out / "score.json").write_text(json.dumps(summary, indent=2))
    (args.out / "stage3.json").write_text(json.dumps({"stage2": s2, "stage3": s3}, indent=1, default=str))
    pool = [row for r in per_paper.values() for row in r.get("promoted_pool_rows", [])]
    import gzip

    with gzip.open(args.out / "promoted_pool.jsonl.gz", "wt") as fh:
        for row in pool:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    with open(args.out / "disagreements.jsonl", "w") as fh:
        for r in per_paper.values():
            for row in r.get("disagreements_rows", []):
                fh.write(json.dumps(row, ensure_ascii=False, default=str) + "\n")
    print(json.dumps({k: v for k, v in summary.items() if k != "per_paper"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

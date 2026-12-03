#!/usr/bin/env python3
"""Run the paper intake benchmark across Stages 1 to 7.

Usage:
    python3 kb/benchmark/run.py [--set dev|test|all] [--stage ...] --out <dir>
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import platform
import shutil
import sys
import tempfile
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import (  # noqa: E402
    PAPERS_PATH,
    REPO_ROOT,
    StoreSnapshot,
    build_base_sqlite,
    canonical_json_dumps,
    fetch_public_release_object,
    load_selected_papers,
    sha256_canonical,
)
from gold import build_stage5_known_findings  # noqa: E402
from stages import (  # noqa: E402
    BENCHMARK_DATE,
    run_papers_stages_1_2_3_6_7,
    run_stage4_grounding,
    run_stage5_quality_checks,
)

ALL_STAGES = ("1", "2", "3", "4", "5", "6", "7")


def _parse_stages(raw: list[str] | None) -> list[str]:
    if not raw:
        return list(ALL_STAGES)
    tokens: list[str] = []
    for item in raw:
        for part in item.split(","):
            tok = part.strip().lower()
            if not tok:
                continue
            if tok == "all":
                return list(ALL_STAGES)
            if tok not in ALL_STAGES:
                raise ValueError(f"Unknown stage '{tok}'; expected one of {', '.join(ALL_STAGES)} or 'all'")
            if tok not in tokens:
                tokens.append(tok)
    return sorted(tokens, key=int)


def _write_jsonl(path: Path, rows: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as fh:
        for r in rows:
            fh.write(json.dumps(r, ensure_ascii=False, sort_keys=True) + "\n")


def format_scorecard_markdown(scorecard: dict[str, Any]) -> str:
    m = scorecard["metrics"]
    lines: list[str] = [
        f"# Paper Intake Benchmark Scorecard ({scorecard['set']})",
        "",
        f"- **Stages:** {', '.join(scorecard['stages'])}",
        f"- **Selected papers:** {scorecard['paper_counts']['total']} ({scorecard['paper_counts']['dev']} dev, {scorecard['paper_counts']['test']} test)",
        f"- **Scorecard hash:** `{scorecard['scorecard_sha256']}`",
        "",
    ]

    if "stage1" in m:
        s1 = m["stage1"]
        ov = s1["overall"]
        lines.extend([
            "## Stage 1: Coverage",
            "",
            f"- Evaluated: {ov['evaluated']}/{ov['papers']} (cache missing: {ov['cache_missing']})",
            f"- Tables >= 1: {ov['with_table']} ({ov['table_share']:.1%})",
            f"- Numeric candidates >= 1: {ov['with_numeric_candidate']} ({ov['candidate_share']:.1%})",
            f"- Zero-yield reasons: {ov['zero_yield_reasons']}",
            "",
            "| Stratum | Papers | Evaluated | Tables>=1 | Candidates>=1 | Candidate share | Zero-yield reasons |",
            "| --- | ---: | ---: | ---: | ---: | ---: | --- |",
        ])
        for st, b in sorted(s1["by_stratum"].items()):
            lines.append(
                f"| {st} | {b['papers']} | {b['evaluated']} | {b['with_table']} | {b['with_numeric_candidate']} | "
                f"{b['candidate_share']:.1%} | {b['zero_yield_reasons']} |"
            )
        lines.append("")

    if "stage2" in m:
        s2 = m["stage2"]
        lines.extend([
            "## Stage 2: Cells",
            "",
            f"- Gold store results (non-circular, excluded promoted_by={s2['excluded_promoted_by_results']}): {s2['gold_results_total']}",
            f"- Matched exact printed: {s2['matched_exact_printed']} ({s2['recall_exact_printed']:.1%})",
            f"- Matched numeric equivalent: {s2['matched_total']} ({s2['recall_numeric_equivalent']:.1%})",
            f"- Unmatched pipeline cells: {s2['unmatched_pipeline_cells']} (adjudication sample: {s2['precision_sample_count']})",
            "",
        ])

    if "stage3" in m:
        s3 = m["stage3"]
        lines.extend([
            "## Stage 3: Attachment",
            "",
            f"- Matched cells: {s3['matched_cells']}, matched and promoted: {s3['matched_and_promoted']}, dropped in promote: {s3['dropped_in_promote']}",
            f"- Disagreement sample count: {s3['disagreement_sample_count']} of {s3['disagreements_total']}",
            "",
            "| Field | Agree | Disagree | Both missing | Agreement (all) | Agreement (populated) |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ])
        for f, st in s3["fields"].items():
            lines.append(
                f"| {f} | {st['agree']} | {st['disagree']} | {st['both_missing']} | "
                f"{st['agreement_all']:.1%} | {st['agreement_populated']:.1%} |"
            )
        lines.append("")

    if "stage4" in m:
        s4 = m["stage4"]
        gp = s4["implementations"]["ground_promoted_batch"]
        vr = s4["implementations"]["verify_name_rule"]
        lines.extend([
            "## Stage 4: Grounding",
            "",
            f"- `kb/ground.py` present on main: {s4['implementations']['kb_ground_py']['present']}",
            f"- Total wrong-parent cases written: {s4['wrong_parent_total']}",
            "",
            "| Implementation | Gold dataset | Total | Correct | Wrong | Abstained | Accuracy (decisions) | Abstention rate |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for ds in ("pre554_configurations", "curation_grounding"):
            g = gp[ds]
            lines.append(
                f"| ground_promoted_batch | {ds} | {g['total']} | {g['correct_parent']} | {g['wrong_parent']} | "
                f"{g['abstained']} | {g['accuracy_among_decisions']:.1%} | {g['abstention_rate']:.1%} |"
            )
        for ds in ("pre554_configurations", "curation_grounding"):
            v = vr[ds]
            lines.append(
                f"| verify_name_rule (yes/no) | {ds} | {v['total']} | {v['matched']} | {v['rejected']} | 0 | {v['pass_rate']:.1%} | 0.0% |"
            )
        lines.append("")

    if "stage5" in m:
        s5 = m["stage5"]
        ov5 = s5["known_findings_overall_non_massspecgym"]
        lines.extend([
            "## Stage 5: Quality Checks",
            "",
            f"- TypeScript store checks (C14-C16) available: {s5['ts_checks_available']}",
            f"- Discrepancy review claims by outcome: {s5['discrepancy_review_claim_counts_by_outcome']}",
            f"- Known findings recall (excluding MassSpecGym design set): {ov5['found']}/{ov5['evaluated']} ({ov5['recall']:.1%})",
            "",
            "| Category | Total | Evaluated | Cache missing | Found | Missed | Recall |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for cat, b in s5["known_findings_by_category"].items():
            lines.append(
                f"| {cat} | {b['total']} | {b['evaluated']} | {b['cache_missing']} | {b['found']} | {b['missed']} | {b['recall']:.1%} |"
            )
        mr = s5["massspecgym_design_set_row"]
        lines.append(
            f"| massspecgym_design_set (excluded from recall) | {mr['total']} | {mr['evaluated']} | {mr['cache_missing']} | {mr['found']} | {mr['missed']} | {mr['recall']:.1%} |"
        )
        sf = s5["seeded_faults"]
        lines.extend([
            "",
            f"- Seeded faults on clean test papers ({len(sf['clean_test_papers'])} papers): {sf['total_raised_expected']}/{sf['total_injected']} ({sf['overall_detection_rate']:.1%})",
            "",
            "| Fault | Expected checks | Injected | Raised (expected) | Detection rate | Raised by check |",
            "| --- | --- | ---: | ---: | ---: | --- |",
        ])
        for fk, fb in sf["by_fault"].items():
            lines.append(
                f"| {fk} | {', '.join(fb['expected_checks'])} | {fb['injected']} | {fb['raised_expected']} | {fb['detection_rate']:.1%} | {fb['by_check']} |"
            )
        uf = s5["unmodified_test_flags"]
        lines.extend([
            "",
            f"- Unmodified test paper flags: {uf['total_flags']} across {uf['clean_test_papers_count']} papers (sample written: {uf['sample_count']}): {uf['by_check_or_rule']}",
            "",
        ])

    if "stage6" in m:
        s6 = m["stage6"]
        lines.extend([
            "## Stage 6: Repeatability",
            "",
            f"- Papers checked twice: {s6['hashes_equal']}/{s6['papers_checked']} equal ({s6['hashes_equal_rate']:.1%})",
            f"- Mismatches: {s6['mismatches']}",
            "",
        ])

    if "stage7" in scorecard.get("cost", {}):
        s7 = scorecard["cost"]["stage7"]
        lines.extend([
            "## Stage 7: Cost",
            "",
            f"- Papers timed: {s7['papers_timed']}",
            f"- Total wall seconds: {s7['total_wall_seconds']:.2f}s (mean {s7['mean_wall_seconds']:.2f}s, max {s7['max_wall_seconds']:.2f}s)",
            f"- Max Python traced allocation: {s7['max_python_alloc_mb']:.2f} MiB, process peak RSS: {s7['process_peak_rss_mb']:.2f} MiB",
            "",
        ])

    return "\n".join(lines)


def run_benchmark(
    *,
    root: Path = REPO_ROOT,
    papers_path: Path = PAPERS_PATH,
    split: str = "all",
    stages: list[str] | None = None,
    out_dir: Path,
    fetch_release: bool = False,
) -> dict[str, Any]:
    active_stages = stages if stages is not None else list(ALL_STAGES)
    papers = load_selected_papers(papers_path, split=split)
    snapshot = StoreSnapshot.load(root)

    out_dir.mkdir(parents=True, exist_ok=True)
    samples_dir = out_dir / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)

    need_paper_runs = any(s in active_stages for s in ("1", "2", "3", "5", "6", "7"))
    if fetch_release:
        keys = {p["archive_key"] for p in papers if "github-release" in (p.get("mirrors") or [])}
        if "5" in active_stages:
            kf = build_stage5_known_findings(root, snapshot)
            for b in ("discrepancy_review_cases", "alphagenome_off_by_one", "bergquist_copy_of_pejaver", "evidence_concerns", "massspecgym_design_set"):
                for item in kf[b]:
                    if item.get("archive_key"):
                        keys.add(item["archive_key"])
        for key in sorted(keys):
            fetch_public_release_object(key, root)

    metrics: dict[str, Any] = {}
    cost_section: dict[str, Any] = {}

    with tempfile.TemporaryDirectory(prefix="intake-bench-") as tmp_str:
        scratch_dir = Path(tmp_str)
        base_db_path = build_base_sqlite(root, scratch_dir / "base_kb.sqlite")

        paper_promoted_cache: dict[str, Any] = {}
        if need_paper_runs:
            repeats = 2 if "6" in active_stages else 1
            res = run_papers_stages_1_2_3_6_7(
                root=root,
                base_db_path=base_db_path,
                snapshot=snapshot,
                papers=papers,
                scratch_dir=scratch_dir,
                repeats=repeats,
            )
            if "1" in active_stages:
                metrics["stage1"] = res["stage1"]
            if "2" in active_stages:
                metrics["stage2"] = res["stage2"]
                _write_jsonl(samples_dir / "precision_cells.jsonl", res["samples"]["precision_cells"])
            if "3" in active_stages:
                metrics["stage3"] = res["stage3"]
                _write_jsonl(samples_dir / "attachment_disagreements.jsonl", res["samples"]["attachment_disagreements"])
            if "6" in active_stages:
                metrics["stage6"] = res["stage6"]
            if "7" in active_stages:
                cost_section["stage7"] = res["stage7"]
            paper_promoted_cache = res["paper_promoted_cache"]

        if "4" in active_stages:
            s4_res = run_stage4_grounding(
                root=root,
                base_db_path=base_db_path,
                snapshot=snapshot,
                scratch_dir=scratch_dir,
            )
            metrics["stage4"] = s4_res["stage4"]
            _write_jsonl(samples_dir / "grounding_wrong_parents.jsonl", s4_res["wrong_parents"])

        if "5" in active_stages:
            s5_res = run_stage5_quality_checks(
                root=root,
                base_db_path=base_db_path,
                snapshot=snapshot,
                paper_promoted_cache=paper_promoted_cache,
                scratch_dir=scratch_dir,
            )
            metrics["stage5"] = s5_res["stage5"]
            _write_jsonl(samples_dir / "qc_false_alarms.jsonl", s5_res["false_alarm_sample"])

    hashed_payload = {
        "schema_version": "intake-benchmark-scorecard@1",
        "set": split,
        "stages": active_stages,
        "paper_counts": {
            "total": len(papers),
            "dev": sum(1 for p in papers if p["split"] == "dev"),
            "test": sum(1 for p in papers if p["split"] == "test"),
        },
        "metrics": metrics,
    }
    scorecard_sha256 = sha256_canonical(hashed_payload)
    scorecard = {
        **hashed_payload,
        "cost": cost_section,
        "scorecard_sha256": scorecard_sha256,
        "metadata": {
            "benchmark_date": BENCHMARK_DATE,
            "python": platform.python_version(),
            "platform": sys.platform,
            "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        },
    }

    (out_dir / "scorecard.json").write_text(
        json.dumps(scorecard, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )
    (out_dir / "scorecard.md").write_text(format_scorecard_markdown(scorecard), encoding="utf-8")
    return scorecard


def list_needed_sources(
    *,
    root: Path = REPO_ROOT,
    papers_path: Path = PAPERS_PATH,
    split: str = "all",
    stages: list[str] | None = None,
) -> list[str]:
    active_stages = stages if stages is not None else list(ALL_STAGES)
    papers = load_selected_papers(papers_path, split=split)
    sources = {p["source_id"] for p in papers}
    if "5" in active_stages:
        snap = StoreSnapshot.load(root)
        kf = build_stage5_known_findings(root, snap)
        for b in ("discrepancy_review_cases", "alphagenome_off_by_one", "bergquist_copy_of_pejaver", "evidence_concerns", "massspecgym_design_set"):
            for item in kf[b]:
                if item.get("source_id"):
                    sources.add(item["source_id"])
    return sorted(sources)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", dest="split", choices=("dev", "test", "all"), default="all")
    parser.add_argument("--stage", action="append", help="Stages to run (1..7, comma-separated or repeated, or 'all')")
    parser.add_argument("--out", type=Path, help="Output directory for scorecard and samples")
    parser.add_argument("--list-sources", type=Path, help="Write needed archive source IDs to a file and exit")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root")
    parser.add_argument("--papers", type=Path, default=PAPERS_PATH, help="Path to papers.jsonl")
    parser.add_argument("--fetch-release", action="store_true", help="Fetch public GitHub Release objects if missing locally")
    args = parser.parse_args()

    try:
        stages = _parse_stages(args.stage)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.list_sources is not None:
        sids = list_needed_sources(root=args.root, papers_path=args.papers, split=args.split, stages=stages)
        args.list_sources.parent.mkdir(parents=True, exist_ok=True)
        args.list_sources.write_text("\n".join(sids) + "\n", encoding="utf-8")
        print(f"Wrote {len(sids)} source IDs to {args.list_sources}")
        return 0

    if args.out is None:
        print("--out is required unless --list-sources is given", file=sys.stderr)
        return 2

    scorecard = run_benchmark(
        root=args.root,
        papers_path=args.papers,
        split=args.split,
        stages=stages,
        out_dir=args.out,
        fetch_release=args.fetch_release,
    )
    print(f"Wrote scorecard to {args.out / 'scorecard.json'} (hash={scorecard['scorecard_sha256']})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

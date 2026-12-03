#!/usr/bin/env python3
"""Run the paper intake benchmark across Stages 1 to 7.

Usage:
    python3 kb/benchmark/run.py [--set dev|test|all] [--stage ...] --out <dir>
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import platform
import shutil
import sys
import tempfile
import time
import traceback
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import (  # noqa: E402
    PAPERS_PATH,
    REPO_ROOT,
    StoreSnapshot,
    atomic_write_json,
    atomic_write_text,
    build_base_sqlite,
    canonical_json_dumps,
    compute_input_hashes,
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
    failed = scorecard.get("failed_stages") or []
    lines: list[str] = [
        f"# Paper Intake Benchmark Scorecard ({scorecard['set']})",
        "",
        f"- **Stages:** {', '.join(scorecard['stages'])}",
        f"- **Selected papers:** {scorecard['paper_counts']['total']} ({scorecard['paper_counts']['dev']} dev, {scorecard['paper_counts']['test']} test)",
        f"- **Scorecard hash:** `{scorecard['scorecard_sha256']}`",
    ]
    if failed:
        lines.append(f"- **Failed stages:** {', '.join(failed)}")
    lines.append("")

    stage_status = scorecard.get("stage_status") or {}
    if failed:
        lines.extend(["## Stage Failures", ""])
        for st_name in failed:
            err = (stage_status.get(st_name) or {}).get("error") or {}
            lines.append(f"- **{st_name}**: {err.get('type', 'Error')}: {err.get('message', '')}")
        lines.append("")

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
        dc = s4["implementations"]["decide_configuration"]
        vr = s4["implementations"]["verify_name_rule"]
        lines.extend([
            "## Stage 4: Grounding",
            "",
            f"- Total wrong-parent cases written: {s4['wrong_parent_total']}",
            "",
            "| Implementation | Gold dataset | Total | Correct | Wrong | Abstained | Accuracy (decisions) | Abstention rate |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        for ds in ("pre554_configurations", "curation_grounding"):
            g = dc[ds]
            lines.append(
                f"| decide_configuration | {ds} | {g['total']} | {g['correct_parent']} | {g['wrong_parent']} | "
                f"{g['abstained']} | {g['accuracy_among_decisions']:.1%} | {g['abstention_rate']:.1%} |"
            )
        for mode_label, vr_mode in (("verify_name_rule (default)", vr["default"]), ("verify_name_rule (strict=True)", vr["strict"])):
            for ds in ("pre554_configurations", "curation_grounding"):
                v = vr_mode[ds]
                lines.append(
                    f"| {mode_label} | {ds} | {v['total']} | {v['matched']} | {v['rejected']} | 0 | {v['pass_rate']:.1%} | 0.0% |"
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

    cost = scorecard.get("cost") or {}
    if "stage7" in cost or "stages" in cost:
        lines.extend(["## Stage 7: Cost", ""])
        if "total_wall_seconds" in cost:
            lines.append(f"- Total benchmark wall seconds: {cost['total_wall_seconds']:.2f}s (workers: {cost.get('workers', 1)})")
        if "stage7" in cost:
            s7 = cost["stage7"]
            lines.extend([
                f"- Papers timed: {s7['papers_timed']}",
                f"- Sum of paper run1 wall seconds: {s7['total_wall_seconds']:.2f}s (mean {s7['mean_wall_seconds']:.2f}s, max {s7['max_wall_seconds']:.2f}s)",
                f"- Max Python traced allocation: {s7['max_python_alloc_mb']:.2f} MiB, process peak RSS: {s7['process_peak_rss_mb']:.2f} MiB",
            ])
            if s7.get("breakdown_seconds"):
                lines.append(f"- Papers substep totals (seconds): {s7['breakdown_seconds']}")
        if "stages" in cost:
            lines.extend([
                "",
                "| Phase / Stage | Wall seconds | Details |",
                "| --- | ---: | --- |",
            ])
            for phase_name, info in cost["stages"].items():
                det = {k: v for k, v in info.items() if k not in ("wall_seconds", "known_findings_per_item")}
                lines.append(f"| {phase_name} | {info.get('wall_seconds', 0.0):.2f}s | {det} |")
        lines.append("")

    return "\n".join(lines)


def _stage_ckpt_path(out_dir: Path, stage_num: str) -> Path:
    return out_dir / f"stage-{stage_num}.json"


def _write_stage_ckpt(
    out_dir: Path,
    stage_num: str,
    *,
    status: str,
    input_hash: str,
    wall_seconds: float,
    data: Any = None,
    error: dict[str, str] | None = None,
) -> None:
    atomic_write_json(
        _stage_ckpt_path(out_dir, stage_num),
        {
            "stage": stage_num,
            "status": status,
            "input_hash": input_hash,
            "wall_seconds": round(wall_seconds, 4),
            "data": data,
            "error": error,
        },
        indent=2,
    )


def _load_stage_ckpt(
    out_dir: Path,
    stage_num: str,
    *,
    input_hash: str,
    required_files: tuple[Path, ...] = (),
) -> dict[str, Any] | None:
    p = _stage_ckpt_path(out_dir, stage_num)
    if not p.is_file():
        return None
    if any(not rf.is_file() for rf in required_files):
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if doc.get("status") != "ok" or doc.get("input_hash") != input_hash:
        return None
    return doc


def _load_promoted_cache_from_checkpoints(
    out_dir: Path,
    papers: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    cache: dict[str, dict[str, Any]] = {}
    for p in papers:
        sid = p["source_id"]
        ckpt = out_dir / "papers" / f"{sid}.json"
        if not ckpt.is_file():
            continue
        try:
            doc = json.loads(ckpt.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        entry = doc.get("promoted_cache_entry")
        if entry:
            cache[sid] = entry
    return cache


def run_benchmark(
    *,
    root: Path = REPO_ROOT,
    papers_path: Path = PAPERS_PATH,
    split: str = "all",
    stages: list[str] | None = None,
    out_dir: Path,
    fetch_release: bool = False,
    resume: bool = False,
    workers: int = 0,
) -> dict[str, Any]:
    t_run_start = time.perf_counter()
    active_stages = stages if stages is not None else list(ALL_STAGES)
    effective_workers = min(4, os.cpu_count() or 1) if workers <= 0 else workers
    papers = load_selected_papers(papers_path, split=split)
    snapshot = StoreSnapshot.load(root)
    input_hashes = compute_input_hashes(root)
    papers_sha256 = sha256_canonical(papers)
    repeats = 2 if "6" in active_stages else 1

    out_dir.mkdir(parents=True, exist_ok=True)
    samples_dir = out_dir / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)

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
    cost_stages: dict[str, Any] = {}
    cost_section: dict[str, Any] = {"workers": effective_workers, "stages": cost_stages}
    stage_status: dict[str, dict[str, Any]] = {}

    def build_and_write_scorecard() -> dict[str, Any]:
        failed = [f"stage{n}" for n in active_stages if (stage_status.get(f"stage{n}") or {}).get("status") == "failed"]
        cost_section["total_wall_seconds"] = round(time.perf_counter() - t_run_start, 3)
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
            "stage_status": stage_status,
            "failed_stages": failed,
            "scorecard_sha256": scorecard_sha256,
            "metadata": {
                "benchmark_date": BENCHMARK_DATE,
                "python": platform.python_version(),
                "platform": sys.platform,
                "generated_at_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            },
        }
        atomic_write_json(out_dir / "scorecard.json", scorecard, indent=2)
        atomic_write_text(out_dir / "scorecard.md", format_scorecard_markdown(scorecard))
        return scorecard

    paper_stages = [s for s in ("1", "2", "3", "6", "7") if s in active_stages]
    paper_input_hash_base = {
        **input_hashes,
        "papers_sha256": papers_sha256,
        "split": split,
    }
    paper_stage_hashes = {
        s: sha256_canonical({**paper_input_hash_base, "stage": s, "repeats": repeats})
        for s in paper_stages
    }
    stage4_input_hash = sha256_canonical({**input_hashes, "stage": "4"})
    stage5_input_hash = sha256_canonical({**input_hashes, "papers_sha256": papers_sha256, "split": split, "stage": "5"})

    cached_paper_ckpts: dict[str, dict[str, Any]] = {}
    if resume and paper_stages:
        req_map = {
            "1": (),
            "2": (samples_dir / "precision_cells.jsonl",),
            "3": (samples_dir / "attachment_disagreements.jsonl",),
            "6": (),
            "7": (),
        }
        for s in paper_stages:
            loaded = _load_stage_ckpt(out_dir, s, input_hash=paper_stage_hashes[s], required_files=req_map[s])
            if loaded is not None:
                cached_paper_ckpts[s] = loaded

    need_run_paper_stages = bool(paper_stages) and len(cached_paper_ckpts) < len(paper_stages)
    if cached_paper_ckpts and not need_run_paper_stages:
        for s, doc in cached_paper_ckpts.items():
            if s == "7":
                cost_section["stage7"] = doc["data"]
                cost_stages["papers_1_2_3_6_7"] = {
                    "wall_seconds": doc["data"].get("stage_wall_seconds", doc["wall_seconds"]),
                    "breakdown_seconds": doc["data"].get("breakdown_seconds", {}),
                    "resumed": True,
                }
            else:
                metrics[f"stage{s}"] = doc["data"]
            stage_status[f"stage{s}"] = {"status": "ok", "wall_seconds": doc["wall_seconds"], "resumed": True}
        build_and_write_scorecard()

    s4_cached = _load_stage_ckpt(
        out_dir, "4", input_hash=stage4_input_hash, required_files=(samples_dir / "grounding_wrong_parents.jsonl",)
    ) if (resume and "4" in active_stages) else None
    s5_cached = _load_stage_ckpt(
        out_dir, "5", input_hash=stage5_input_hash, required_files=(samples_dir / "qc_false_alarms.jsonl",)
    ) if (resume and "5" in active_stages) else None

    need_db = need_run_paper_stages or ("5" in active_stages and s5_cached is None)

    with tempfile.TemporaryDirectory(prefix="intake-bench-") as tmp_str:
        scratch_dir = Path(tmp_str)
        base_db_path: Path = scratch_dir / "base_kb.sqlite"
        if need_db:
            t_db0 = time.perf_counter()
            build_base_sqlite(root, base_db_path)
            cost_stages["base_db_build"] = {"wall_seconds": round(time.perf_counter() - t_db0, 3)}

        paper_promoted_cache: dict[str, Any] = {}
        if need_run_paper_stages:
            t_p0 = time.perf_counter()
            try:
                res = run_papers_stages_1_2_3_6_7(
                    root=root,
                    base_db_path=base_db_path,
                    snapshot=snapshot,
                    papers=papers,
                    scratch_dir=scratch_dir,
                    repeats=repeats,
                    checkpoint_dir=out_dir,
                    resume=resume,
                    input_hash_base=paper_input_hash_base,
                    workers=effective_workers,
                )
                p_wall = time.perf_counter() - t_p0
                cost_stages["papers_1_2_3_6_7"] = {
                    "wall_seconds": round(p_wall, 3),
                    "sum_paper_wall_seconds": res["stage7"]["total_wall_seconds"],
                    "breakdown_seconds": res["stage7"].get("breakdown_seconds", {}),
                }
                if "1" in active_stages:
                    metrics["stage1"] = res["stage1"]
                    _write_stage_ckpt(out_dir, "1", status="ok", input_hash=paper_stage_hashes["1"], wall_seconds=p_wall, data=res["stage1"])
                    stage_status["stage1"] = {"status": "ok", "wall_seconds": round(p_wall, 3)}
                if "2" in active_stages:
                    metrics["stage2"] = res["stage2"]
                    _write_jsonl(samples_dir / "precision_cells.jsonl", res["samples"]["precision_cells"])
                    _write_stage_ckpt(out_dir, "2", status="ok", input_hash=paper_stage_hashes["2"], wall_seconds=p_wall, data=res["stage2"])
                    stage_status["stage2"] = {"status": "ok", "wall_seconds": round(p_wall, 3)}
                if "3" in active_stages:
                    metrics["stage3"] = res["stage3"]
                    _write_jsonl(samples_dir / "attachment_disagreements.jsonl", res["samples"]["attachment_disagreements"])
                    _write_stage_ckpt(out_dir, "3", status="ok", input_hash=paper_stage_hashes["3"], wall_seconds=p_wall, data=res["stage3"])
                    stage_status["stage3"] = {"status": "ok", "wall_seconds": round(p_wall, 3)}
                if "6" in active_stages:
                    metrics["stage6"] = res["stage6"]
                    _write_stage_ckpt(out_dir, "6", status="ok", input_hash=paper_stage_hashes["6"], wall_seconds=p_wall, data=res["stage6"])
                    stage_status["stage6"] = {"status": "ok", "wall_seconds": round(p_wall, 3)}
                if "7" in active_stages:
                    cost_section["stage7"] = res["stage7"]
                    _write_stage_ckpt(out_dir, "7", status="ok", input_hash=paper_stage_hashes["7"], wall_seconds=p_wall, data=res["stage7"])
                    stage_status["stage7"] = {"status": "ok", "wall_seconds": round(p_wall, 3)}
                paper_promoted_cache = res["paper_promoted_cache"]
            except Exception as exc:
                p_wall = time.perf_counter() - t_p0
                err_obj = {"type": type(exc).__name__, "message": str(exc), "traceback": traceback.format_exc()}
                for s in paper_stages:
                    _write_stage_ckpt(out_dir, s, status="failed", input_hash=paper_stage_hashes[s], wall_seconds=p_wall, error=err_obj)
                    stage_status[f"stage{s}"] = {"status": "failed", "wall_seconds": round(p_wall, 3), "error": err_obj}
            build_and_write_scorecard()

        if "4" in active_stages:
            if s4_cached is not None:
                metrics["stage4"] = s4_cached["data"]
                stage_status["stage4"] = {"status": "ok", "wall_seconds": s4_cached["wall_seconds"], "resumed": True}
                cost_stages["stage4"] = {"wall_seconds": s4_cached["wall_seconds"], "resumed": True}
            else:
                t_s4 = time.perf_counter()
                try:
                    s4_res = run_stage4_grounding(
                        root=root,
                        base_db_path=base_db_path,
                        snapshot=snapshot,
                        scratch_dir=scratch_dir,
                        workers=effective_workers,
                    )
                    s4_wall = time.perf_counter() - t_s4
                    metrics["stage4"] = s4_res["stage4"]
                    _write_jsonl(samples_dir / "grounding_wrong_parents.jsonl", s4_res["wrong_parents"])
                    _write_stage_ckpt(out_dir, "4", status="ok", input_hash=stage4_input_hash, wall_seconds=s4_wall, data=s4_res["stage4"])
                    stage_status["stage4"] = {"status": "ok", "wall_seconds": round(s4_wall, 3)}
                    cost_stages["stage4"] = {"wall_seconds": round(s4_wall, 3), "breakdown_seconds": s4_res.get("timing_s", {})}
                except Exception as exc:
                    s4_wall = time.perf_counter() - t_s4
                    err_obj = {"type": type(exc).__name__, "message": str(exc), "traceback": traceback.format_exc()}
                    _write_stage_ckpt(out_dir, "4", status="failed", input_hash=stage4_input_hash, wall_seconds=s4_wall, error=err_obj)
                    stage_status["stage4"] = {"status": "failed", "wall_seconds": round(s4_wall, 3), "error": err_obj}
            build_and_write_scorecard()

        if "5" in active_stages:
            if s5_cached is not None:
                metrics["stage5"] = s5_cached["data"]
                stage_status["stage5"] = {"status": "ok", "wall_seconds": s5_cached["wall_seconds"], "resumed": True}
                cost_stages["stage5"] = {"wall_seconds": s5_cached["wall_seconds"], "resumed": True}
            else:
                if not paper_promoted_cache and split != "dev":
                    paper_promoted_cache = _load_promoted_cache_from_checkpoints(out_dir, papers)
                t_s5 = time.perf_counter()
                try:
                    s5_res = run_stage5_quality_checks(
                        root=root,
                        base_db_path=base_db_path,
                        snapshot=snapshot,
                        paper_promoted_cache=paper_promoted_cache,
                        scratch_dir=scratch_dir,
                        checkpoint_dir=out_dir,
                        resume=resume,
                        input_hash_base=input_hashes,
                        workers=effective_workers,
                    )
                    s5_wall = time.perf_counter() - t_s5
                    metrics["stage5"] = s5_res["stage5"]
                    _write_jsonl(samples_dir / "qc_false_alarms.jsonl", s5_res["false_alarm_sample"])
                    _write_stage_ckpt(out_dir, "5", status="ok", input_hash=stage5_input_hash, wall_seconds=s5_wall, data=s5_res["stage5"])
                    stage_status["stage5"] = {"status": "ok", "wall_seconds": round(s5_wall, 3)}
                    cost_stages["stage5"] = {"wall_seconds": round(s5_wall, 3), "breakdown_seconds": s5_res.get("timing_s", {})}
                except Exception as exc:
                    s5_wall = time.perf_counter() - t_s5
                    err_obj = {"type": type(exc).__name__, "message": str(exc), "traceback": traceback.format_exc()}
                    _write_stage_ckpt(out_dir, "5", status="failed", input_hash=stage5_input_hash, wall_seconds=s5_wall, error=err_obj)
                    stage_status["stage5"] = {"status": "failed", "wall_seconds": round(s5_wall, 3), "error": err_obj}
            build_and_write_scorecard()

    return build_and_write_scorecard()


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
    parser.add_argument("--resume", action="store_true", help="Skip papers and stages whose saved outputs match input hashes")
    parser.add_argument("--workers", type=int, default=0, help="Worker processes (0 selects min(4, cpu_count))")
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
        resume=args.resume,
        workers=args.workers,
    )
    print(f"Wrote scorecard to {args.out / 'scorecard.json'} (hash={scorecard['scorecard_sha256']})")
    if scorecard.get("failed_stages"):
        print(f"Benchmark had failed stages: {', '.join(scorecard['failed_stages'])}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

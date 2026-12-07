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
    ensure_cached_base_sqlite,
    fetch_public_release_object,
    MIN_HELD_BACK_GROUP,
    load_selected_papers,
    prune_cache_dir,
    read_archive_bytes,
    register_cache_run,
    sha256_canonical,
    touch_cache_entry,
)
from gold import build_stage5_known_findings  # noqa: E402
from stages import (  # noqa: E402
    BENCHMARK_DATE,
    base_bundle_cache_key,
    base_bundle_paths,
    build_and_save_base_bundle,
    load_base_meta_bundle,
    run_papers_stages_1_2_3_6_7,
    run_stage4_grounding,
    run_stage5_quality_checks,
)
import ingest as kb_ingest  # noqa: E402

ALL_STAGES = ("1", "2", "3", "4", "5", "6", "7")
FAST_STAGES = ("1", "2", "3", "7")


def default_cache_dir() -> Path:
    env_cache = os.environ.get("INTAKE_BENCH_CACHE", "").strip()
    return Path(env_cache) if env_cache else (Path.home() / ".cache" / "rewire-intake-bench")


def _check_fast_tools() -> None:
    if os.environ.get("ARCHIVE_CACHE"):
        raise RuntimeError("ARCHIVE_CACHE must not be set in --fast mode; archive cache is pinned to <root>/data/archive/cache")
    if kb_ingest.tsx_bin() is None:
        raise RuntimeError("node_modules/.bin/tsx is required in --fast mode; run npm ci first")
    if shutil.which("pdftotext") is None:
        raise RuntimeError("pdftotext is required in --fast mode; install poppler")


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


def _pct(val: float | None, *, not_measured_msg: str = "not measured") -> str:
    if val is None:
        return not_measured_msg
    return f"{val:.1%}"


def export_dev_adjudication_samples(
    samples_dir: Path,
    dest_dir: Path,
    *,
    papers_path: Path = PAPERS_PATH,
) -> dict[str, int]:
    """Copy adjudication JSONL files for dev/non-test scope with non-open-access text stripped."""
    test_sids: set[str] = set()
    if papers_path.is_file():
        for line in papers_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            p = json.loads(line)
            if p.get("split") == "test" and p.get("source_id"):
                test_sids.add(str(p["source_id"]))

    counts: dict[str, int] = {}
    dest_dir.mkdir(parents=True, exist_ok=True)
    for fname in (
        "precision_cells.jsonl",
        "attachment_disagreements.jsonl",
        "grounding_wrong_parents.jsonl",
        "qc_false_alarms.jsonl",
    ):
        src = samples_dir / fname
        if not src.is_file():
            continue
        rows_out: list[dict[str, Any]] = []
        for raw_line in src.read_text(encoding="utf-8").splitlines():
            if not raw_line.strip():
                continue
            row = json.loads(raw_line)
            if row.get("split") == "test" or row.get("source_id") in test_sids:
                continue
            if "table_text" in row and not row.get("open_access", True):
                row = {k: v for k, v in row.items() if k != "table_text"}
            rows_out.append(row)
        _write_jsonl(dest_dir / fname, rows_out)
        counts[fname] = len(rows_out)
    return counts


def format_scorecard_markdown(scorecard: dict[str, Any]) -> str:
    m = scorecard["metrics"]
    failed = scorecard.get("failed_stages") or []
    ih = scorecard.get("input_hashes") or {}
    lines: list[str] = [
        f"# Paper Intake Benchmark Scorecard ({scorecard['set']})",
        "",
        f"- **Stages:** {', '.join(scorecard['stages'])}",
        f"- **Selected papers:** {scorecard['paper_counts']['total']} ({scorecard['paper_counts']['dev']} dev, {scorecard['paper_counts']['test']} test)",
        f"- **Scorecard hash:** `{scorecard['scorecard_sha256']}`",
    ]
    mode = scorecard.get("run_mode") or {}
    mode_notes = []
    if mode.get("fast"):
        mode_notes.append("fast (one run per paper, memory not measured)")
    if mode.get("paper_filter"):
        mode_notes.append(f"limited to {len(mode['paper_filter'])} paper(s) with --paper")
    if mode.get("cache"):
        mode_notes.append("disk caches used")
    if mode_notes:
        lines.append(f"- **Run mode:** {'; '.join(mode_notes)}. Not a baseline run.")
    if ih:
        lines.append(f"- **Store SHA-256:** `{ih.get('store_sha256', '')}` | **Code SHA-256:** `{ih.get('code_sha256', '')}`")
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
        by_sp1 = s1.get("by_split") or {}
        if by_sp1:
            lines.append("")
            for sp_name in ("dev", "test"):
                if sp_name in by_sp1:
                    sb = by_sp1[sp_name]
                    lines.append(
                        f"- Split `{sp_name}` totals: {sb['evaluated']}/{sb['papers']} evaluated, "
                        f"tables>=1={sb['with_table']} ({sb['table_share']:.1%}), "
                        f"candidates>=1={sb['with_numeric_candidate']} ({sb['candidate_share']:.1%}), "
                        f"zero_yield={sb.get('zero_yield_reasons', {})}"
                    )
        lines.append("")

    if "stage2" in m:
        s2 = m["stage2"]
        wt3 = s2.get("without_top3_papers") or {}
        ul = s2.get("unparsed_gold_locators") or {}
        lines.extend([
            "## Stage 2: Cells",
            "",
            f"- Gold store results (non-circular, excluded promoted_by={s2.get('excluded_promoted_by_results', 0)}): {s2['gold_results_total']}",
            f"- Position-matched recall: {s2.get('position_matched', 0)}/{s2['gold_results_total']} ({_pct(s2.get('recall_position_matched'))})",
            f"- Unique-value recall: {s2.get('unique_value_matched', 0)}/{s2['gold_results_total']} ({_pct(s2.get('recall_unique_value'))})",
            f"- Headline recall (position + unique): {s2['matched_total']}/{s2['gold_results_total']} ({_pct(s2.get('recall_numeric_equivalent'))})",
            f"- Ambiguous (shared value in table without unique/position resolution, excluded from recall): {s2.get('ambiguous', 0)}",
            f"- Same row and value, column label differs (excluded from recall): {s2.get('same_row_value_col_differs', 0)}",
            f"- Value found in the table, row label lost (excluded from recall): {s2.get('value_found_row_lost', 0)}",
            f"- Exact printed value among paired cells: {s2['matched_exact_printed']} ({_pct(s2.get('recall_exact_printed'))})",
            f"- Unmatched pipeline cells: {s2['unmatched_pipeline_cells']} | Promoted sample pool: {s2.get('promoted_sample_pool', 0)} (unmatched: {s2.get('promoted_unmatched_sample_pool', 0)}; precision sample: {s2['precision_sample_count']})",
        ])
        if wt3:
            wt3_g = wt3.get("gold_results_total", 0)
            wt3_m = wt3.get("matched_total", 0)
            lines.append(
                f"- Development headline without 3 largest development papers ({', '.join(wt3.get('excluded_papers') or [])}): "
                f"{wt3_m}/{wt3_g} ({_pct(wt3.get('recall_headline'), not_measured_msg='not measured: 0 remaining gold results')}); "
                f"ambiguous={wt3.get('ambiguous', 0)}, "
                f"same_row_value_col_differs={wt3.get('same_row_value_col_differs', 0)}, "
                f"value_found_row_lost={wt3.get('value_found_row_lost', 0)}"
            )
        if ul:
            lines.append(f"- Unparsed gold locators: {ul.get('total', 0)} (by form: {ul.get('by_form', {})})")
            ex_map = ul.get("examples_by_form") or {}
            for fm, exs in sorted(ex_map.items()):
                shown = [e for e in exs if e.get("split") == "dev"]
                if shown:
                    lines.append(f"  - `{fm}` dev examples: {[e['source_locator'] for e in shown[:2]]}")
        per_p = s2.get("per_paper") or []
        by_sp2 = s2.get("by_split") or {}
        if per_p or by_sp2:
            lines.extend([
                "",
                "| Paper | Split | Stratum | Gold | Cands | Pos | Uniq | Headline | Ambig | ColDiff | RowLost | Unparsed |",
                "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            ])
            shown_rows = [
                pr for pr in sorted(per_p, key=lambda r: (r.get("split", ""), -int(r.get("matched_total") or 0), r["source_id"]))
                if scorecard.get("set") != "all" or pr.get("split") != "test"
            ]
            for pr in shown_rows:
                lines.append(
                    f"| {pr['source_id']} | {pr.get('split', '')} | {pr.get('stratum', '')} | {pr['gold_results']} | "
                    f"{pr['pipeline_candidates']} | {pr.get('position_matched', 0)} | {pr.get('unique_value_matched', 0)} | "
                    f"{pr['matched_total']} ({_pct(pr.get('recall_numeric_equiv'))}) | {pr.get('ambiguous', 0)} | "
                    f"{pr.get('same_row_value_col_differs', 0)} | {pr.get('value_found_row_lost', 0)} | "
                    f"{pr.get('unparsed_gold_locators', 0)} |"
                )
            if scorecard.get("set") == "all":
                test_rows = [pr for pr in per_p if pr.get("split") == "test"]
                tb = by_sp2.get("test") or {}
                t_gold = int(tb.get("gold_results") if "gold_results" in tb else sum(r.get("gold_results", 0) for r in test_rows))
                t_cands = int(tb.get("pipeline_candidates") if "pipeline_candidates" in tb else sum(r.get("pipeline_candidates", 0) for r in test_rows))
                t_pos = int(tb.get("position_matched") if "position_matched" in tb else sum(r.get("position_matched", 0) for r in test_rows))
                t_uniq = int(tb.get("unique_value_matched") if "unique_value_matched" in tb else sum(r.get("unique_value_matched", 0) for r in test_rows))
                t_matched = t_pos + t_uniq
                t_amb = int(tb.get("ambiguous") if "ambiguous" in tb else sum(r.get("ambiguous", 0) for r in test_rows))
                t_coldiff = int(tb.get("same_row_value_col_differs") if "same_row_value_col_differs" in tb else sum(r.get("same_row_value_col_differs", 0) for r in test_rows))
                t_rowlost = int(tb.get("value_found_row_lost") if "value_found_row_lost" in tb else sum(r.get("value_found_row_lost", 0) for r in test_rows))
                t_unp = int(tb.get("unparsed_gold_locators") if "unparsed_gold_locators" in tb else sum(r.get("unparsed_gold_locators", 0) for r in test_rows))
                t_rec = (t_matched / t_gold) if t_gold else 0.0
                lines.append(
                    f"| test (aggregate totals, {scorecard.get('paper_counts', {}).get('test', len(test_rows))} papers) | test | all | "
                    f"{t_gold} | {t_cands} | {t_pos} | {t_uniq} | {t_matched} ({_pct(t_rec)}) | "
                    f"{t_amb} | {t_coldiff} | {t_rowlost} | {t_unp} |"
                )
        lines.append("")

    if "stage3" in m:
        s3 = m["stage3"]
        dl = s3.get("dataset_linked_to_existing") or {}
        lines.extend([
            "## Stage 3: Attachment",
            "",
            f"- Scored on: `{s3.get('scored_on', 'linked_batch.jsonl')}`",
            f"- Promoted results: {s3.get('promoted_results', 0)} (matched and promoted: {s3['matched_and_promoted']}, promoted with no store counterpart: {s3.get('promoted_unmatched', 0)})",
            f"- Matched cells: {s3['matched_cells']}, matched and promoted: {s3['matched_and_promoted']}, dropped in promote: {s3['dropped_in_promote']}",
            f"- dataset linked to an existing store dataset or subset record: {dl.get('linked', 0)} of {dl.get('total', s3['matched_and_promoted'])}"
            + (f" ({dl['rate']:.1%})" if dl.get("rate") is not None else " (not measured: 0 matched promoted cells)"),
            "- `split`: not measured: the pipeline does not produce this field",
            "- `dataset_or_subset`: not measured: the pipeline does not produce this field",
            f"- 2ome-lm-2025 Table 1 swapped-cell disagreements: {s3.get('twome_lm_table1_swapped_disagreements', 'n/a')}",
            f"- Disagreement sample count: {s3['disagreement_sample_count']} of {s3['disagreements_total']}",
            "",
            "| Field | Agree | Disagree | Both missing | Agreement (all) | Agreement (populated) |",
            "| --- | ---: | ---: | ---: | ---: | ---: |",
        ])
        for f, st in s3["fields"].items():
            if st.get("status") == "not_measured":
                lines.append(f"| {f} | - | - | - | not measured | {st.get('reason', 'not measured')} |")
            else:
                lines.append(
                    f"| {f} | {st['agree']} | {st['disagree']} | {st['both_missing']} | "
                    f"{_pct(st.get('agreement_all'))} | {_pct(st.get('agreement_populated'))} |"
                )
        cohorts = s3.get("cohorts") or {}
        if cohorts:
            lines.extend(["", "### Stage 3 by Paper Cohort", ""])
            for cname, clabel in (("development_papers", "Development papers (2ome-lm-2025, clape-smb-2024)"), ("other_papers", "Other papers")):
                co = cohorts.get(cname) or {}
                cdl = co.get("dataset_linked_to_existing") or {}
                lines.append(
                    f"- **{clabel}**: promoted_results={co.get('promoted_results', 0)}, "
                    f"matched={co.get('matched_cells', 0)}, matched_and_promoted={co.get('matched_and_promoted', 0)}, "
                    f"promoted_unmatched={co.get('promoted_unmatched', 0)}, dropped={co.get('dropped_in_promote', 0)}, "
                    f"dataset_linked={cdl.get('linked', 0)}/{cdl.get('total', 0)}"
                )
                for fn in ("reported_name", "metric", "direction", "unit"):
                    fst = (co.get("fields") or {}).get(fn) or {}
                    lines.append(
                        f"  - `{fn}`: agree={fst.get('agree', 0)}/{fst.get('compared', 0)} "
                        f"(all={_pct(fst.get('agreement_all'))}, pop={_pct(fst.get('agreement_populated'))})"
                    )
        per_p3 = s3.get("per_paper") or []
        s3_by_sp = s3.get("by_split") or {}
        if per_p3 or "test" in s3_by_sp:
            lines.extend([
                "",
                "### Stage 3 Promoted Outputs by Paper",
                "",
                "| Paper | Split | Matched | Promoted | Promoted & matched | Promoted unmatched | Dropped |",
                "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
            ])
            shown_p3 = [
                p for p in per_p3
                if scorecard.get("set") != "all" or p.get("split") != "test"
            ]
            for p3 in shown_p3:
                lines.append(
                    f"| {p3['source_id']} | {p3.get('split', '')} | {p3.get('matched_cells', 0)} | "
                    f"{p3.get('promoted_results', 0)} | {p3.get('matched_and_promoted', 0)} | "
                    f"{p3.get('promoted_unmatched', 0)} | {p3.get('dropped_in_promote', 0)} |"
                )
            if scorecard.get("set") == "all":
                ts3 = s3_by_sp.get("test") or {}
                if ts3:
                    test_p3_rows = [p for p in per_p3 if p.get("split") == "test"]
                    lines.append(
                        f"| test (aggregate totals, {scorecard.get('paper_counts', {}).get('test', len(test_p3_rows))} papers) | test | "
                        f"{ts3.get('matched_cells', 0)} | {ts3.get('promoted_results', 0)} | "
                        f"{ts3.get('matched_and_promoted', 0)} | {ts3.get('promoted_unmatched', 0)} | "
                        f"{ts3.get('dropped_in_promote', 0)} |"
                    )
        drop_reasons = s3.get("drop_reasons") or {}
        if drop_reasons or s3["dropped_in_promote"]:
            lines.extend(["", "### Promotion Drop Reasons (matched gold cells not promoted)", "", f"- Overall by reason: {drop_reasons}"])
            by_p_drops = s3.get("drop_reasons_by_paper") or []
            s3_by_sp = s3.get("by_split") or {}
            if by_p_drops or ("test" in s3_by_sp and (s3_by_sp["test"].get("dropped_in_promote") or 0) > 0):
                lines.extend([
                    "",
                    "| Paper | Split | Matched | Promoted | Dropped | Drop reasons |",
                    "| --- | --- | ---: | ---: | ---: | --- |",
                ])
                shown_drops = [
                    dr for dr in by_p_drops
                    if scorecard.get("set") != "all" or dr.get("split") != "test"
                ]
                for dr in shown_drops:
                    lines.append(
                        f"| {dr['source_id']} | {dr['split']} | {dr['matched_cells']} | {dr['matched_and_promoted']} | "
                        f"{dr['dropped_in_promote']} | {dr['reasons']} |"
                    )
                if scorecard.get("set") == "all":
                    td = s3_by_sp.get("test") or {}
                    if td:
                        lines.append(
                            f"| test (aggregate totals across {td.get('papers_with_drops', 0)} papers with drops) | test | "
                            f"{td.get('matched_cells', 0)} | {td.get('matched_and_promoted', 0)} | "
                            f"{td.get('dropped_in_promote', 0)} | {td.get('reasons', {})} |"
                        )
        lines.append("")

    if "stage4" in m:
        s4 = m["stage4"]
        dc = s4["implementations"]["decide_configuration"]
        vr = s4["implementations"]["verify_name_rule"]
        g = dc["pre554_configurations"]
        wb = g.get("wrong_parent_breakdown") or {}
        decs = int(g.get("decisions") if "decisions" in g else (int(g.get("correct_parent", 0)) + int(g.get("wrong_parent", 0))))
        strict_wrong = int(wb.get("wrong", g.get("wrong_parent", 0)))
        adj_acc = g.get("adjusted_accuracy_among_decisions")
        if adj_acc is None and decs:
            adj_acc = (decs - strict_wrong) / decs
        wrong_over_dec = g.get("strict_wrong_over_decisions")
        if wrong_over_dec is None and decs:
            wrong_over_dec = strict_wrong / decs
        lines.extend([
            "## Stage 4: Grounding",
            "",
            f"- Total wrong-parent cases written: {s4['wrong_parent_total']} "
            + (
                f"(uses_model_target={wb.get('uses_model_target', 0)}, "
                f"variant_or_family_related={wb.get('variant_or_family_related', 0)}, "
                f"wrong={wb.get('wrong', 0)})"
                if wb
                else ""
            ),
            f"- decide_configuration accuracy among decisions ({decs}): "
            f"raw={_pct(g.get('accuracy_among_decisions'))} ({g['correct_parent']}/{decs}), "
            f"adjusted={_pct(adj_acc)} (wrong/decisions={strict_wrong}/{decs} = {_pct(wrong_over_dec)}; "
            f"uses_model_target={wb.get('uses_model_target', 0)}, "
            f"variant_or_family_related={wb.get('variant_or_family_related', 0)})",
        ])
        if s4.get("curation_grounding_dropped"):
            lines.append(f"- `curation_grounding`: dropped ({s4.get('curation_grounding_drop_reason', '')})")
        if s4.get("gold_parent_links_provenance"):
            lines.append(f"- Gold parent-link provenance: {s4['gold_parent_links_provenance']}")
        lines.extend([
            "",
            "| Implementation | Gold dataset | Total | Correct | Wrong (uses_model / family / wrong) | Abstained | Raw accuracy | Adjusted accuracy | Abstention rate |",
            "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
            f"| decide_configuration | pre554_configurations | {g['total']} | {g['correct_parent']} | "
            f"{g['wrong_parent']} ({wb.get('uses_model_target', 0)} / {wb.get('variant_or_family_related', 0)} / {strict_wrong}) | "
            f"{g['abstained']} | {g['accuracy_among_decisions']:.1%} | "
            f"{_pct(adj_acc)} ({strict_wrong}/{decs} wrong) | {g['abstention_rate']:.1%} |",
        ])
        def_label = vr["default"].get("label") or "default (tuned on this gold)"
        for mode_label, vr_mode in ((f"verify_name_rule ({def_label})", vr["default"]), ("verify_name_rule (strict=True)", vr["strict"])):
            v = vr_mode["pre554_configurations"]
            lines.append(
                f"| {mode_label} | pre554_configurations | {v['total']} | {v['matched']} | {v['rejected']} | 0 | {v['pass_rate']:.1%} | - | 0.0% |"
            )
        lines.append("")

    if "stage5" in m:
        s5 = m["stage5"]
        ov5 = s5["known_findings_overall_non_massspecgym"]
        fn = ov5.get("funnel") or {}
        no_impl_n = int(ov5.get("no_check_implemented") or 0)
        no_impl_missing = ov5.get("no_check_implemented_missing_checks") or {}
        lines.extend([
            "## Stage 5: Quality Checks",
            "",
            f"- TypeScript store checks (C14-C16) available: {s5['ts_checks_available']}",
            f"- Provenance caveat: {s5.get('discrepancy_review_provenance_note', '')}",
            f"- Discrepancy review claims by outcome (all): {s5['discrepancy_review_claim_counts_by_outcome']} "
            f"(latest per unique discrepancy: {s5.get('discrepancy_review_latest_counts_by_outcome', {})})",
            f"- Evidence concerns classification (64 store entries): {s5.get('evidence_concerns_classification_counts', {})}",
        ])
        if s5.get("skipped_test_findings_count"):
            lines.append(f"- Known findings on test papers skipped in `{scorecard['set']}` set: {s5['skipped_test_findings_count']}")
        lines.extend([
            f"- Known-issue targets recall (with implemented check, unique papers={ov5.get('unique_papers', 'n/a')}): "
            f"{ov5['found']}/{ov5['evaluated']} ({_pct(ov5.get('recall'))})",
            f"- Known-issue targets with no check implemented (outside recall denominator): {no_impl_n}"
            + (f" (missing checks: {no_impl_missing})" if no_impl_missing else ""),
            f"- Funnel (targets with implemented check): total={fn.get('total', ov5['evaluated'])}, readable={fn.get('paper_readable', 'n/a')}, "
            f"tables={fn.get('tables_extracted', 'n/a')}, promoted={fn.get('cells_promoted', 'n/a')}, "
            f"expected_check_raised={fn.get('expected_check_raised', ov5['found'])}",
            "",
            "| Category | Eval | No check impl | Readable | Tables | Promoted | Expected raised | Recall |",
            "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
        ])
        # Per-category rows only where no held-back finding is included: several categories hold
        # findings from one or two papers, so a held-back row would be a per-paper score.
        by_category = s5["known_findings_by_category"] if scorecard.get("set") == "dev" else {}
        if not by_category:
            lines.append("| (categories reported on the development set only) | | | | | | | |")
        for cat, b in by_category.items():
            bf = b.get("funnel") or {}
            lines.append(
                f"| {cat} | {b['evaluated']} | {b.get('no_check_implemented', 0)} | {bf.get('paper_readable', '-')} | {bf.get('tables_extracted', '-')} | "
                f"{bf.get('cells_promoted', '-')} | {b['found']} | {_pct(b.get('recall'))} |"
            )
        neg = s5.get("negative_controls_discrepancy_reviews") or {}
        if neg:
            nf = neg.get("funnel") or {}
            lines.append(
                f"| negative_controls (explained + false-positive) | {neg['evaluated']} | 0 | {nf.get('paper_readable', '-')} | "
                f"{nf.get('tables_extracted', '-')} | {nf.get('cells_promoted', '-')} | {neg['found']} (false alarms) | {_pct(neg.get('recall'))} |"
            )
        mr = s5["massspecgym_design_set_row"]
        mf = mr.get("funnel") or {}
        lines.append(
            f"| massspecgym_design_set (excluded from recall) | {mr['evaluated']} | 0 | {mf.get('paper_readable', '-')} | "
            f"{mf.get('tables_extracted', '-')} | {mf.get('cells_promoted', '-')} | {mr['found']} | {_pct(mr.get('recall'))} |"
        )
        # A committed baseline leaves these out when one or two held-back papers would be readable.
        sf = s5.get("seeded_faults")
        if sf is not None:
            smoke_label = sf.get("smoke_test_label")
            if not smoke_label:
                inj_tot = int(sf.get("fault_injectors_total") or 0)
                inj_det = int(sf.get("fault_injectors_detected") or 0)
                dev_n = int(sf.get("eligible_dev_papers") or 0)
                smoke_label = f"fault injectors detected: {inj_det} of {inj_tot} (smoke test on {dev_n} development papers)"
            lines.extend([
                "",
                f"- Seeded faults smoke test: {smoke_label} (total injections={sf.get('total_injected', 0)}, detected on injected record={sf.get('total_detected_on_injected_record', 0)})",
                f"- Seeded faults test-half status: {sf.get('test_half_status', 'not measured')}",
                "",
                "| Fault | Expected checks | Injections | Detected on injected record | Smoke test pass | Checks on injected record |",
                "| --- | --- | ---: | ---: | --- | --- |",
            ])
            for fk, fb in sf["by_fault"].items():
                inj_n = int(fb.get("injected") or 0)
                det_n = int(fb.get("detected_on_injected_record") or 0)
                pass_str = f"{'pass' if fb.get('smoke_test_passed') else 'fail'} ({det_n}/{inj_n})" if inj_n > 0 else "not measured"
                lines.append(
                    f"| {fk} | {', '.join(fb['expected_checks'])} | {inj_n} | {det_n} | {pass_str} | {fb['by_check']} |"
                )
        else:
            lines.extend(["", "- Seeded faults smoke test: not reported for this set", ""])
        uf = s5.get("unmodified_test_flags")
        if uf is not None:
            uf_n = uf.get("clean_eligible_papers_count", uf.get("clean_test_papers_count", 0))
            lines.extend([
                "",
                f"- Unmodified clean paper flags: {uf['total_flags']} across {uf_n} eligible papers (sample written: {uf['sample_count']}): {uf['by_check_or_rule']}",
                "",
            ])

    if "stage6" in m:
        s6 = m["stage6"]
        lines.extend([
            "## Stage 6: Repeatability",
            "",
            f"- Papers checked twice (all steps end-to-end): {s6['hashes_equal']}/{s6['papers_checked']} equal ({_pct(s6.get('hashes_equal_rate'))})",
            f"- Mismatches: {s6['mismatches']}",
        ])
        by_step = s6.get("by_step") or {}
        if by_step:
            lines.extend([
                "",
                "| Step | Papers with output | Hashes equal | Rate / Status |",
                "| --- | ---: | ---: | --- |",
            ])
            for step_k in ("extraction", "promotion", "grounding"):
                sb = by_step.get(step_k) or {}
                if sb.get("status") == "not_measured":
                    lines.append(f"| {step_k} | 0 | 0 | {sb.get('reason', 'not measured')} |")
                else:
                    lines.append(
                        f"| {step_k} | {sb.get('papers_with_output', 0)} | {sb.get('hashes_equal', 0)} | {_pct(sb.get('hashes_equal_rate'))} |"
                    )
        lines.append("")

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
                (
                    f"- Max Python traced allocation: not measured in fast mode, process peak RSS: {s7['process_peak_rss_mb']:.2f} MiB"
                    if mode.get("fast")
                    else f"- Max Python traced allocation: {s7['max_python_alloc_mb']:.2f} MiB, process peak RSS: {s7['process_peak_rss_mb']:.2f} MiB"
                ),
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
                if isinstance(det.get("breakdown_seconds"), dict):
                    det["breakdown_seconds"] = {
                        bk: bv for bk, bv in det["breakdown_seconds"].items() if bk != "known_findings_per_item"
                    }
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


def held_back_partition(metrics: dict[str, Any], papers: list[dict[str, Any]], cohort: str = "all") -> dict[str, Any] | None:
    """Held-back totals split into clean papers and papers seen during development.

    Aggregates only, and only for the full set: a cohort run's groups would differ from the full
    run's by a few papers. Returns None when either group would hold fewer than
    MIN_HELD_BACK_GROUP papers, since such a group, or the difference from the held-back total,
    is a per-paper score.
    """
    if cohort != "all":
        return None
    test_papers = [p for p in papers if p.get("split") == "test"]
    s2 = metrics.get("stage2") or {}
    if not test_papers or not s2.get("per_paper"):
        return None
    seen_n = sum(1 for p in test_papers if p.get("seen_in_development"))
    if any(0 < n < MIN_HELD_BACK_GROUP for n in (seen_n, len(test_papers) - seen_n)):
        return None
    s1_rows = {r["source_id"]: r for r in (metrics.get("stage1") or {}).get("papers") or []}
    s2_rows = {r["source_id"]: r for r in s2.get("per_paper") or []}
    s3_rows = {r["source_id"]: r for r in (metrics.get("stage3") or {}).get("per_paper") or []}
    out: dict[str, Any] = {}
    for group, members in (
        ("clean", [p for p in test_papers if not p.get("seen_in_development")]),
        ("seen_in_development", [p for p in test_papers if p.get("seen_in_development")]),
    ):
        sids = [p["source_id"] for p in members]
        gold = sum(int((s2_rows.get(sid) or {}).get("gold_results") or 0) for sid in sids)
        found = sum(int((s2_rows.get(sid) or {}).get("matched_total") or 0) for sid in sids)
        out[group] = {
            "papers": len(sids),
            "with_numeric_candidate": sum(1 for sid in sids if int((s1_rows.get(sid) or {}).get("candidates") or 0) > 0),
            "gold_results": gold,
            "found": found,
            "recall_headline": round(found / gold, 4) if gold else None,
            "found_and_promoted": sum(int((s3_rows.get(sid) or {}).get("matched_and_promoted") or 0) for sid in sids),
            "promoted_results": sum(int((s3_rows.get(sid) or {}).get("promoted_results") or 0) for sid in sids),
        }
    return out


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
    fast: bool = False,
    paper_ids: list[str] | None = None,
    cache_dir: Path | None = None,
    include_held_back: bool = False,
    cohort: str = "all",
) -> dict[str, Any]:
    t_run_start = time.perf_counter()
    if cache_dir is not None and not fast:
        raise ValueError(
            "--cache-dir requires --fast: a run without --fast never reads or writes a cache, "
            "so that its repeat run and its timings measure the pipeline"
        )
    if fast:
        if split != "dev" and not include_held_back:
            raise ValueError(
                f"--fast scores the development papers only (got --set {split}); "
                "pass --include-held-back to run it over the held-back half"
            )
        _check_fast_tools()
        if stages is None:
            active_stages = list(FAST_STAGES)
        else:
            bad_fast = [s for s in stages if s not in FAST_STAGES]
            if bad_fast:
                raise ValueError(f"--fast supports only stages 1, 2, 3, and 7 (got {', '.join(bad_fast)})")
            active_stages = list(stages)
    else:
        active_stages = stages if stages is not None else list(ALL_STAGES)

    effective_workers = min(4, os.cpu_count() or 1) if workers <= 0 else workers
    all_papers = load_selected_papers(papers_path, split=split, cohort=cohort)
    papers_sha256 = sha256_canonical(all_papers)
    normalized_paper_ids = list(dict.fromkeys(paper_ids)) if paper_ids else []
    if normalized_paper_ids:
        known_sids = {p["source_id"] for p in all_papers}
        unknown_sids = [sid for sid in normalized_paper_ids if sid not in known_sids]
        if unknown_sids:
            raise ValueError(f"Unknown --paper source_id(s) for split={split!r}: {', '.join(unknown_sids)}")
        wanted_sids = set(normalized_paper_ids)
        papers = [p for p in all_papers if p["source_id"] in wanted_sids]
    else:
        papers = all_papers

    if fast:
        missing_cache = [p["source_id"] for p in papers if read_archive_bytes(p["archive_key"], root) is None]
        if missing_cache:
            raise RuntimeError(f"Missing cached archive bytes in --fast mode for: {', '.join(missing_cache)}")

    if cache_dir is not None:
        register_cache_run(cache_dir, root)
        prune_cache_dir(cache_dir)

    paper_filter_key = sorted(normalized_paper_ids) if normalized_paper_ids else None
    snapshot: StoreSnapshot | None = None

    def get_snapshot() -> StoreSnapshot:
        nonlocal snapshot
        if snapshot is None:
            snapshot = StoreSnapshot.load(root)
        return snapshot

    # Only the cached fast loop may skip the load (a warm base bundle replaces it). Elsewhere it
    # happens here, before any timer starts, and a failure stops the run.
    if cache_dir is None:
        get_snapshot()

    input_hashes = compute_input_hashes(root, cache_dir=cache_dir)
    repeats = 1 if fast else (2 if "6" in active_stages else 1)
    measure_memory = not fast

    out_dir.mkdir(parents=True, exist_ok=True)
    samples_dir = out_dir / "samples"
    samples_dir.mkdir(parents=True, exist_ok=True)

    if fetch_release:
        keys = {p["archive_key"] for p in papers if "github-release" in (p.get("mirrors") or [])}
        if "5" in active_stages:
            kf = build_stage5_known_findings(root, get_snapshot(), split=split, cohort=cohort)
            for b in ("targets", "negative_controls", "massspecgym_design_set"):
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
        held_back = held_back_partition(metrics, papers, cohort)
        if held_back:
            metrics["held_back"] = held_back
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
            "input_hashes": input_hashes,
            "cost": cost_section,
            "stage_status": stage_status,
            "failed_stages": failed,
            "scorecard_sha256": scorecard_sha256,
            "run_mode": {
                "fast": fast,
                "paper_filter": paper_filter_key,
                "cache": cache_dir is not None,
                "cohort": cohort,
            },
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
        "paper_filter": paper_filter_key,
        "measure_memory": measure_memory,
    }
    paper_stage_hashes = {
        s: sha256_canonical({**paper_input_hash_base, "stage": s, "repeats": repeats})
        for s in paper_stages
    }
    stage4_input_hash = sha256_canonical({**input_hashes, "stage": "4"})
    stage5_input_hash = sha256_canonical({
        **input_hashes,
        "papers_sha256": papers_sha256,
        "split": split,
        "paper_filter": paper_filter_key,
        "stage": "5",
    })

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
        base_db_key = ""
        if need_db:
            t_db0 = time.perf_counter()
            if cache_dir is not None:
                base_db_path, base_db_cached, base_db_key = ensure_cached_base_sqlite(
                    root, cache_dir, input_hashes["store_sha256"]
                )
                cost_stages["base_db_build"] = {
                    "wall_seconds": round(time.perf_counter() - t_db0, 3),
                    "cached": base_db_cached,
                }
            else:
                build_base_sqlite(root, base_db_path)
                cost_stages["base_db_build"] = {"wall_seconds": round(time.perf_counter() - t_db0, 3)}

        paper_promoted_cache: dict[str, Any] = {}
        if need_run_paper_stages:
            t_p0 = time.perf_counter()
            try:
                base_bundle: dict[str, Any] | None = None
                base_kb_cache: Any = None
                base_kb_cache_path: Path | None = None
                if cache_dir is not None:
                    t_bc0 = time.perf_counter()
                    bundle_papers = all_papers if split == "all" else load_selected_papers(papers_path, split="all")
                    bundle_key = base_bundle_cache_key(root, base_db_key, sha256_canonical(bundle_papers))
                    meta_path, kb_path = base_bundle_paths(cache_dir, bundle_key, root)
                    loaded_meta = load_base_meta_bundle(meta_path) if kb_path.is_file() else None
                    if loaded_meta is not None:
                        touch_cache_entry(meta_path)
                        touch_cache_entry(kb_path)
                        base_bundle = loaded_meta
                        bundle_cached = True
                    else:
                        base_bundle, base_kb_cache = build_and_save_base_bundle(
                            root=root,
                            base_db_path=base_db_path,
                            snapshot=get_snapshot(),
                            all_papers=bundle_papers,
                            meta_path=meta_path,
                            kb_path=kb_path,
                        )
                        bundle_cached = False
                    base_kb_cache_path = kb_path
                    if "base_db_build" in cost_stages:
                        cost_stages["base_db_build"]["bundle_cached"] = bundle_cached
                        cost_stages["base_db_build"]["bundle_wall_seconds"] = round(time.perf_counter() - t_bc0, 3)

                res = run_papers_stages_1_2_3_6_7(
                    root=root,
                    base_db_path=base_db_path,
                    snapshot=None if base_bundle is not None else get_snapshot(),
                    papers=papers,
                    scratch_dir=scratch_dir,
                    repeats=repeats,
                    checkpoint_dir=out_dir,
                    resume=resume,
                    input_hash_base=paper_input_hash_base,
                    workers=effective_workers,
                    measure_memory=measure_memory,
                    cache_dir=cache_dir,
                    base_bundle=base_bundle,
                    base_kb_cache=base_kb_cache,
                    base_kb_cache_path=base_kb_cache_path,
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
                        snapshot=get_snapshot(),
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
                if not paper_promoted_cache:
                    paper_promoted_cache = _load_promoted_cache_from_checkpoints(out_dir, papers)
                t_s5 = time.perf_counter()
                try:
                    s5_res = run_stage5_quality_checks(
                        root=root,
                        base_db_path=base_db_path,
                        snapshot=get_snapshot(),
                        paper_promoted_cache=paper_promoted_cache,
                        scratch_dir=scratch_dir,
                        checkpoint_dir=out_dir,
                        resume=resume,
                        input_hash_base=input_hashes,
                        workers=effective_workers,
                        split=split,
                        cohort=cohort,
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
    cohort: str = "all",
) -> list[str]:
    active_stages = stages if stages is not None else list(ALL_STAGES)
    papers = load_selected_papers(papers_path, split=split, cohort=cohort)
    sources = {p["source_id"] for p in papers}
    if "5" in active_stages:
        snap = StoreSnapshot.load(root)
        kf = build_stage5_known_findings(root, snap, split=split, cohort=cohort)
        for b in ("targets", "negative_controls", "massspecgym_design_set"):
            for item in kf[b]:
                if item.get("source_id"):
                    sources.add(item["source_id"])
    return sorted(sources)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--set", dest="split", choices=("dev", "test", "all"), default=None, help="Papers to run (default all; dev with --fast)")
    parser.add_argument("--stage", action="append", help="Stages to run (1..7, comma-separated or repeated, or 'all')")
    parser.add_argument("--out", type=Path, help="Output directory for scorecard and samples")
    parser.add_argument("--list-sources", type=Path, help="Write needed archive source IDs to a file and exit")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Repository root")
    parser.add_argument("--papers", type=Path, default=PAPERS_PATH, help="Path to papers.jsonl")
    parser.add_argument("--fetch-release", action="store_true", help="Fetch public GitHub Release objects if missing locally")
    parser.add_argument("--resume", action="store_true", help="Skip papers and stages whose saved outputs match input hashes")
    parser.add_argument("--workers", type=int, default=0, help="Worker processes (0 selects min(4, cpu_count))")
    parser.add_argument("--fast", action="store_true", help="Fast local loop over the development papers: stages 1,2,3,7, one run per paper, no tracemalloc, disk caches")
    parser.add_argument("--include-held-back", action="store_true", help="Let --fast run with --set test or --set all")
    parser.add_argument("--paper", action="append", default=None, help="Filter to a specific source_id (repeatable)")
    parser.add_argument(
        "--cohort",
        choices=("all", "v1", "v2"),
        default="all",
        help="Run one cohort only; v1 is the original 40 papers, checked against baseline-v1.json",
    )
    parser.add_argument("--cache-dir", type=Path, default=None, help="Disk cache directory; needs --fast (default $INTAKE_BENCH_CACHE or ~/.cache/rewire-intake-bench). Without --fast no cache is used")
    args = parser.parse_args()
    if args.split is None:
        args.split = "dev" if args.fast else "all"
    if args.cache_dir is not None and not args.fast:
        print("--cache-dir requires --fast; a run without --fast never reads or writes a cache", file=sys.stderr)
        return 2

    try:
        stages = _parse_stages(args.stage) if args.stage is not None else (list(FAST_STAGES) if args.fast else list(ALL_STAGES))
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.list_sources is not None:
        sids = list_needed_sources(root=args.root, papers_path=args.papers, split=args.split, stages=stages, cohort=args.cohort)
        args.list_sources.parent.mkdir(parents=True, exist_ok=True)
        args.list_sources.write_text("\n".join(sids) + "\n", encoding="utf-8")
        print(f"Wrote {len(sids)} source IDs to {args.list_sources}")
        return 0

    if args.out is None:
        print("--out is required unless --list-sources is given", file=sys.stderr)
        return 2

    resolved_cache_dir = args.cache_dir
    if resolved_cache_dir is None and args.fast:
        resolved_cache_dir = default_cache_dir()

    try:
        scorecard = run_benchmark(
            root=args.root,
            papers_path=args.papers,
            split=args.split,
            stages=stages,
            out_dir=args.out,
            fetch_release=args.fetch_release,
            resume=args.resume,
            workers=args.workers,
            fast=args.fast,
            paper_ids=args.paper,
            cache_dir=resolved_cache_dir,
            include_held_back=args.include_held_back,
            cohort=args.cohort,
        )
    except (ValueError, RuntimeError) as exc:
        print(str(exc), file=sys.stderr)
        return 2
    print(f"Wrote scorecard to {args.out / 'scorecard.json'} (hash={scorecard['scorecard_sha256']})")
    if scorecard.get("failed_stages"):
        print(f"Benchmark had failed stages: {', '.join(scorecard['failed_stages'])}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

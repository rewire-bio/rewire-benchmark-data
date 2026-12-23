#!/usr/bin/env python3
"""Compare a paper intake benchmark scorecard against the committed baseline.

Usage:
    python3 kb/benchmark/check.py [--scorecard <path>] [--baseline kb/benchmark/baseline.json] [--write-baseline]
"""
from __future__ import annotations

import argparse
import copy
import json
import re
from pathlib import Path
import sys
import tempfile
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import PAPERS_PATH, REPO_ROOT  # noqa: E402
from publish import (  # noqa: E402
    PUBLISHED_EXTRA_KEYS,
    clean_held_back_ids,
    contains_any,
    membership_sha256,
    has_test_rows,
    held_back_set,
    held_back_set_problems,
    WITHHELD_MESSAGE,
    load_papers,
    missing_clean_papers,
    publishable_totals,
    published_markdown,
    published_scorecard,
    seen_held_back_count,
)
from run import export_dev_adjudication_samples, run_benchmark  # noqa: E402

DEFAULT_BASELINE = BENCH_DIR / "baseline.json"

# Stated regression tolerances per metric group.
# Rate metrics (0..1) allow 0.01 (1 percentage point) drift before failing.
# Stage 6 repeatability must stay 1.0 (0.0 tolerance).
TOLERANCES: dict[str, dict[str, Any]] = {
    "rate_higher": {"direction": "higher", "tolerance": 0.01},
    "rate_lower": {"direction": "lower", "tolerance": 0.01},
    "repeatability": {"direction": "higher", "tolerance": 0.0},
    "count_lower_strict": {"direction": "lower", "tolerance": 1},
    "count_lower_flags": {"direction": "lower", "tolerance": 2},
    "count_higher_promoted": {"direction": "higher", "tolerance": 10},
}


def _infer_stage_denominator_cache_missing(scorecard: dict[str, Any]) -> tuple[int, list[str]]:
    """Return total cache_missing count and descriptive issues across Stage 1 and Stage 5."""
    m = scorecard.get("metrics") or {}
    missing_total = 0
    details: list[str] = []

    s1 = m.get("stage1")
    if isinstance(s1, dict):
        ov_miss = int((s1.get("overall") or {}).get("cache_missing") or 0)
        if ov_miss > 0:
            missing_total += ov_miss
            details.append(f"stage1.overall.cache_missing={ov_miss}")
        else:
            st_miss = sum(int(b.get("cache_missing") or 0) for b in (s1.get("by_stratum") or {}).values())
            if st_miss > 0:
                missing_total += st_miss
                details.append(f"stage1.by_stratum.cache_missing={st_miss}")

    s5 = m.get("stage5")
    if isinstance(s5, dict):
        s5_miss = 0
        kf_ov = s5.get("known_findings_overall_non_massspecgym") or {}
        if int(kf_ov.get("cache_missing") or 0) > 0:
            s5_miss += int(kf_ov["cache_missing"])
        else:
            for b in (s5.get("known_findings_by_category") or {}).values():
                s5_miss += int(b.get("cache_missing") or 0)
        neg = s5.get("negative_controls_discrepancy_reviews") or {}
        s5_miss += int(neg.get("cache_missing") or 0)
        msg = s5.get("massspecgym_design_set_row") or {}
        s5_miss += int(msg.get("cache_missing") or 0)
        if s5_miss > 0:
            missing_total += s5_miss
            details.append(f"stage5.cache_missing={s5_miss}")

    return missing_total, details


def extract_tracked_metrics(scorecard: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract comparable scalar (or not_measured) metrics from a scorecard with direction, tolerance, and denominator."""
    m = scorecard.get("metrics") or {}
    out: list[dict[str, Any]] = []

    def add(key: str, val: Any, spec_name: str, *, denom: Any = None, not_measured_reason: str | None = None) -> None:
        spec = TOLERANCES[spec_name]
        if val is None or not_measured_reason is not None:
            if not_measured_reason is not None or (denom is not None and int(denom) == 0):
                out.append({
                    "key": key,
                    "status": "not_measured",
                    "value": None,
                    "reason": not_measured_reason or "not measured",
                    "direction": spec["direction"],
                    "tolerance": spec["tolerance"],
                    "denominator": int(denom) if denom is not None else 0,
                })
            return
        out.append({
            "key": key,
            "status": "measured",
            "value": float(val),
            "direction": spec["direction"],
            "tolerance": spec["tolerance"],
            "denominator": int(denom) if denom is not None else None,
        })

    if "stage1" in m:
        s1 = m["stage1"]
        ov = s1.get("overall") or {}
        ov_denom = ov.get("papers")
        ov_nm = "not measured: 0 papers" if ("papers" in ov and int(ov_denom or 0) == 0) else None
        add("stage1.overall.table_share", ov.get("table_share"), "rate_higher", denom=ov_denom, not_measured_reason=ov_nm)
        add("stage1.overall.candidate_share", ov.get("candidate_share"), "rate_higher", denom=ov_denom, not_measured_reason=ov_nm)
        for st, b in sorted((s1.get("by_stratum") or {}).items()):
            st_denom = b.get("papers")
            st_nm = f"not measured: 0 papers in stratum {st}" if ("papers" in b and int(st_denom or 0) == 0) else None
            add(f"stage1.by_stratum.{st}.table_share", b.get("table_share"), "rate_higher", denom=st_denom, not_measured_reason=st_nm)
            add(f"stage1.by_stratum.{st}.candidate_share", b.get("candidate_share"), "rate_higher", denom=st_denom, not_measured_reason=st_nm)

    if "stage2" in m:
        s2 = m["stage2"]
        g_tot = s2.get("gold_results_total")
        s2_nm = "not measured: 0 gold results" if ("gold_results_total" in s2 and int(g_tot or 0) == 0) else None
        add("stage2.recall_position_matched", s2.get("recall_position_matched"), "rate_higher", denom=g_tot, not_measured_reason=s2_nm)
        add("stage2.recall_unique_value", s2.get("recall_unique_value"), "rate_higher", denom=g_tot, not_measured_reason=s2_nm)
        add("stage2.recall_exact_printed", s2.get("recall_exact_printed"), "rate_higher", denom=g_tot, not_measured_reason=s2_nm)
        add("stage2.recall_numeric_equivalent", s2.get("recall_numeric_equivalent"), "rate_higher", denom=g_tot, not_measured_reason=s2_nm)
        wt3 = s2.get("without_top3_papers") or {}
        if wt3:
            wt3_g = wt3.get("gold_results_total")
            wt3_nm = "not measured: no gold results outside top 3" if ("gold_results_total" in wt3 and int(wt3_g or 0) == 0) else None
            add(
                "stage2.without_top3_papers.recall_headline",
                None if wt3_nm else wt3.get("recall_headline"),
                "rate_higher",
                denom=wt3_g,
                not_measured_reason=wt3_nm,
            )

    if "stage3" in m:
        s3 = m["stage3"]
        if "matched_and_promoted" in s3:
            add("stage3.matched_and_promoted", s3.get("matched_and_promoted"), "count_higher_promoted")
        dl = s3.get("dataset_linked_to_existing") or {}
        if dl:
            dl_tot = dl.get("total")
            dl_nm = "not measured: 0 matched promoted cells" if ("total" in dl and int(dl_tot or 0) == 0) else None
            add(
                "stage3.dataset_linked_to_existing.rate",
                None if dl_nm else dl.get("rate"),
                "rate_higher",
                denom=dl_tot,
                not_measured_reason=dl_nm,
            )
        for f, st in sorted((s3.get("fields") or {}).items()):
            if f in ("split", "dataset_or_subset") or st.get("status") == "not_measured":
                # Pipeline does not produce split or dataset_or_subset; never assert 0% baselines on them.
                continue
            cmp_n = st.get("compared")
            cmp_nm = "not measured: 0 cells compared" if ("compared" in st and int(cmp_n or 0) == 0) else None
            non_empty = (int(cmp_n) - int(st.get("both_missing") or 0)) if cmp_n is not None else None
            ne_nm = "not measured: 0 populated cells compared" if (non_empty is not None and non_empty == 0) else None
            add(
                f"stage3.fields.{f}.agreement_all",
                None if cmp_nm else st.get("agreement_all"),
                "rate_higher",
                denom=cmp_n,
                not_measured_reason=cmp_nm,
            )
            add(
                f"stage3.fields.{f}.agreement_populated",
                None if ne_nm else st.get("agreement_populated"),
                "rate_higher",
                denom=non_empty,
                not_measured_reason=ne_nm,
            )

    if "stage4" in m:
        s4 = m["stage4"]
        dc = (s4.get("implementations") or {}).get("decide_configuration") or {}
        pre_dc = dc.get("pre554_configurations")
        if pre_dc is not None:
            d_tot = pre_dc.get("total")
            add(
                "stage4.decide_configuration.pre554_configurations.accuracy_among_decisions",
                pre_dc.get("accuracy_among_decisions"),
                "rate_higher",
                denom=d_tot,
            )
            if "adjusted_accuracy_among_decisions" in pre_dc:
                add(
                    "stage4.decide_configuration.pre554_configurations.adjusted_accuracy_among_decisions",
                    pre_dc.get("adjusted_accuracy_among_decisions"),
                    "rate_higher",
                    denom=d_tot,
                )
            add(
                "stage4.decide_configuration.pre554_configurations.abstention_rate",
                pre_dc.get("abstention_rate"),
                "rate_lower",
                denom=d_tot,
            )
        vr = (s4.get("implementations") or {}).get("verify_name_rule") or {}
        for mode in ("default", "strict"):
            vr_mode = vr.get(mode) or {}
            pre_vr = vr_mode.get("pre554_configurations")
            if pre_vr is not None:
                add(
                    f"stage4.verify_name_rule.{mode}.pre554_configurations.pass_rate",
                    pre_vr.get("pass_rate"),
                    "rate_higher",
                    denom=pre_vr.get("total"),
                )
        pre_tot_denom = (pre_dc or {}).get("total")
        add("stage4.wrong_parent_total", s4.get("wrong_parent_total"), "count_lower_strict", denom=pre_tot_denom)
        wb = (pre_dc or {}).get("wrong_parent_breakdown") or {}
        if "wrong" in wb:
            add("stage4.wrong_parent_genuinely_wrong", wb.get("wrong"), "count_lower_strict", denom=pre_tot_denom)

    if "stage5" in m:
        s5 = m["stage5"]
        kf = s5.get("known_findings_overall_non_massspecgym") or {}
        if kf:
            kf_eval = kf.get("evaluated")
            kf_nm = "not measured: 0 known findings evaluated" if ("evaluated" in kf and int(kf_eval or 0) == 0) else None
            add(
                "stage5.known_findings.recall",
                None if kf_nm else kf.get("recall"),
                "rate_higher",
                denom=kf_eval,
                not_measured_reason=kf_nm,
            )
        for cat, b in sorted((s5.get("known_findings_by_category") or {}).items()):
            b_eval = b.get("evaluated")
            b_nm = "not measured: 0 findings evaluated" if ("evaluated" in b and int(b_eval or 0) == 0) else None
            add(
                f"stage5.known_findings.{cat}.recall",
                None if b_nm else b.get("recall"),
                "rate_higher",
                denom=b_eval,
                not_measured_reason=b_nm,
            )
        neg = s5.get("negative_controls_discrepancy_reviews") or {}
        if neg:
            neg_eval = neg.get("evaluated")
            neg_nm = "not measured: 0 negative controls evaluated" if ("evaluated" in neg and int(neg_eval or 0) == 0) else None
            add(
                "stage5.negative_controls.false_alarm_rate",
                None if neg_nm else neg.get("recall"),
                "rate_lower",
                denom=neg_eval,
                not_measured_reason=neg_nm,
            )
        sf = s5.get("seeded_faults") or {}
        if sf:
            elig_n = (
                sf["eligible_papers"]
                if "eligible_papers" in sf
                else (len(sf["clean_test_papers"]) if "clean_test_papers" in sf else None)
            )
            tot_inj = sf.get("total_injected")
            sf_nm = None
            if (
                str(sf.get("overall_status") or "").startswith("not measured")
                or (elig_n is not None and int(elig_n) == 0)
                or (tot_inj is not None and int(tot_inj) == 0)
            ):
                sf_nm = (
                    sf["overall_status"]
                    if str(sf.get("overall_status") or "").startswith("not measured")
                    else "not measured: 0 eligible clean papers kept promoted cells"
                )
            add(
                "stage5.seeded_faults.smoke_test_pass_share",
                None if sf_nm else sf.get("smoke_test_pass_share"),
                "rate_higher",
                denom=int(tot_inj or 0) if sf_nm is not None else tot_inj,
                not_measured_reason=sf_nm,
            )
            if "fault_injectors_total" in sf:
                inj_tot = sf.get("fault_injectors_total")
                add(
                    "stage5.seeded_faults.fault_injectors_pass_share",
                    None if sf_nm else sf.get("fault_injectors_pass_share"),
                    "rate_higher",
                    denom=int(inj_tot or 0) if sf_nm is not None else inj_tot,
                    not_measured_reason=sf_nm,
                )
            for fk, fb in sorted((sf.get("by_fault") or {}).items()):
                f_inj = fb.get("injected")
                if f_inj is None or int(f_inj) > 0:
                    add(
                        f"stage5.seeded_faults.{fk}.smoke_test_pass_share",
                        fb.get("smoke_test_pass_share"),
                        "rate_higher",
                        denom=f_inj,
                    )
        uf = s5.get("unmodified_test_flags") or {}
        if uf:
            uf_papers = (
                uf["clean_eligible_papers_count"]
                if "clean_eligible_papers_count" in uf
                else uf.get("clean_test_papers_count")
            )
            uf_nm = "not measured: 0 clean papers with promoted cells" if (uf_papers is not None and int(uf_papers) == 0) else None
            add(
                "stage5.unmodified_test_flags.total_flags",
                None if uf_nm else uf.get("total_flags"),
                "count_lower_flags",
                denom=uf_papers,
                not_measured_reason=uf_nm,
            )

    if "stage6" in m:
        s6 = m["stage6"]
        p_chk = s6.get("papers_checked")
        p_nm = (
            "not measured: 0 papers checked"
            if (s6.get("status") == "not_measured" or ("papers_checked" in s6 and int(p_chk or 0) == 0))
            else None
        )
        add(
            "stage6.hashes_equal_rate",
            None if p_nm else s6.get("hashes_equal_rate"),
            "repeatability",
            denom=p_chk,
            not_measured_reason=p_nm,
        )
        for step_k, sb in sorted((s6.get("by_step") or {}).items()):
            sw = sb.get("papers_with_output")
            sw_nm = (
                sb.get("reason") or f"not measured: 0 papers produced {step_k} output"
                if (sb.get("status") == "not_measured" or ("papers_with_output" in sb and int(sw or 0) == 0))
                else None
            )
            add(
                f"stage6.by_step.{step_k}.hashes_equal_rate",
                None if sw_nm else sb.get("hashes_equal_rate"),
                "repeatability",
                denom=sw,
                not_measured_reason=sw_nm,
            )

    return out


def _expected_stages_in_scorecard(sc: dict[str, Any]) -> list[str]:
    out: list[str] = []
    for s in sc.get("stages") or []:
        s_str = str(s)
        if s_str in ("1", "2", "3", "4", "5", "6") and s_str not in out:
            out.append(s_str)
    if not out:
        for k in ("stage1", "stage2", "stage3", "stage4", "stage5", "stage6"):
            if k in (sc.get("metrics") or {}):
                out.append(k.removeprefix("stage"))
    return out


def compare_against_baseline(
    scorecard: dict[str, Any],
    baseline_doc: dict[str, Any],
    *,
    strict_hashes: bool = False,
) -> dict[str, Any]:
    """Compare scorecard against matching set entry in baseline.json."""
    split = scorecard.get("set", "all")
    sets = baseline_doc.get("sets") or {}
    base_scorecard = sets.get(split) or (baseline_doc if baseline_doc.get("set") == split else None)
    if base_scorecard is None:
        raise KeyError(f"Baseline does not contain an entry for set '{split}'")

    base_stages = _expected_stages_in_scorecard(base_scorecard)
    cur_stages_declared = set(str(s) for s in (scorecard.get("stages") or []))
    cur_metrics = scorecard.get("metrics") or {}
    cur_stage_status = scorecard.get("stage_status") or {}
    cur_failed_list = set(scorecard.get("failed_stages") or [])

    structural_failures: list[dict[str, Any]] = []
    for st_num in base_stages:
        st_key = f"stage{st_num}"
        st_status = (cur_stage_status.get(st_key) or {}).get("status")
        if st_key in cur_failed_list or st_status == "failed":
            structural_failures.append({"type": "failed_stage", "stage": st_key, "detail": f"Stage {st_key} failed"})
        elif st_num not in cur_stages_declared or st_key not in cur_metrics:
            structural_failures.append({"type": "missing_stage", "stage": st_key, "detail": f"Baseline stage {st_key} is missing from run"})

    # Reject any run with missing archive objects (e.g., missing R2 credentials / incomplete cache pull).
    cache_missing_total, cache_missing_details = _infer_stage_denominator_cache_missing(scorecard)
    if cache_missing_total > 0:
        structural_failures.append({
            "type": "cache_missing",
            "count": cache_missing_total,
            "details": cache_missing_details,
            "detail": (
                f"Archive cache missing {cache_missing_total} object(s) ({', '.join(cache_missing_details)}); "
                "possible missing R2 archive credentials or incomplete cache pull; refusing to pass with smaller denominators."
            ),
        })

    base_list = extract_tracked_metrics(base_scorecard)
    if not base_list:
        structural_failures.append({
            "type": "empty_baseline_metrics",
            "detail": "Baseline contains zero tracked metrics; refusing vacuous pass",
        })
    cur_map = {item["key"]: item for item in extract_tracked_metrics(scorecard)}

    changes: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    comparisons: list[dict[str, Any]] = []
    missing_metrics: list[dict[str, Any]] = []
    denominator_mismatches: list[dict[str, Any]] = []

    for base_item in base_list:
        k = base_item["key"]
        cur = cur_map.get(k)
        if cur is None:
            miss_row = {"key": k, "baseline": base_item.get("value"), "reason": "metric missing from current run"}
            missing_metrics.append(miss_row)
            regressions.append({
                "key": k,
                "baseline": base_item.get("value"),
                "current": None,
                "delta": None,
                "direction": base_item["direction"],
                "tolerance": base_item["tolerance"],
                "regressed": True,
                "reason": "missing_metric",
            })
            continue

        b_status = base_item.get("status", "measured")
        c_status = cur.get("status", "measured")
        if b_status == "not_measured":
            if c_status == "not_measured":
                comparisons.append({
                    "key": k,
                    "status": "not_measured",
                    "baseline": None,
                    "current": None,
                    "delta": 0.0,
                    "regressed": False,
                })
            else:
                # Changing from "not measured" to "measured" is reported, not failed.
                row = {
                    "key": k,
                    "status": "became_measured",
                    "baseline": "not_measured",
                    "current": cur["value"],
                    "delta": None,
                    "direction": cur["direction"],
                    "tolerance": cur["tolerance"],
                    "regressed": False,
                }
                comparisons.append(row)
                changes.append(row)
            continue

        if c_status == "not_measured":
            row = {
                "key": k,
                "status": "became_not_measured",
                "baseline": base_item["value"],
                "current": "not_measured",
                "delta": None,
                "direction": cur["direction"],
                "tolerance": cur["tolerance"],
                "regressed": True,
                "reason": cur.get("reason") or "became_not_measured",
            }
            comparisons.append(row)
            changes.append(row)
            regressions.append(row)
            continue

        bval = float(base_item["value"])
        cval = float(cur["value"])
        b_denom = base_item.get("denominator")
        c_denom = cur.get("denominator")
        denom_diff = (b_denom is not None and c_denom is not None and int(b_denom) != int(c_denom))
        if denom_diff:
            denominator_mismatches.append({
                "key": k,
                "baseline_denominator": int(b_denom),
                "current_denominator": int(c_denom),
            })

        delta = round(cval - bval, 6)
        tol = cur["tolerance"]
        if cur["direction"] == "higher":
            val_regressed = cval < (bval - tol - 1e-12)
        else:
            val_regressed = cval > (bval + tol + 1e-12)
        regressed = bool(val_regressed or denom_diff)

        row = {
            "key": k,
            "baseline": bval,
            "current": cval,
            "baseline_denominator": b_denom,
            "current_denominator": c_denom,
            "denominator_changed": denom_diff,
            "delta": delta,
            "direction": cur["direction"],
            "tolerance": tol,
            "regressed": regressed,
        }
        comparisons.append(row)
        if abs(delta) > 1e-12 or denom_diff:
            changes.append(row)
        if regressed:
            regressions.append(row)

    # Compare store content hash & pipeline code hash against baseline.
    base_hashes_meta = base_scorecard.get("input_hashes") or baseline_doc.get("input_hashes") or {}
    cur_hashes_meta = scorecard.get("input_hashes") or {}
    base_store_sha = base_hashes_meta.get("store_sha256")
    cur_store_sha = cur_hashes_meta.get("store_sha256")
    base_code_sha = base_hashes_meta.get("code_sha256")
    cur_code_sha = cur_hashes_meta.get("code_sha256")
    store_hash_changed = bool(base_store_sha and cur_store_sha and base_store_sha != cur_store_sha)
    code_hash_changed = bool(base_code_sha and cur_code_sha and base_code_sha != cur_code_sha)

    # Compare Stage 6 paper hashes against baseline's committed hashes
    base_hashes = ((base_scorecard.get("metrics") or {}).get("stage6") or {}).get("paper_hashes") or {}
    cur_hashes = ((scorecard.get("metrics") or {}).get("stage6") or {}).get("paper_hashes") or {}
    hash_diffs: list[dict[str, Any]] = []
    hashes_checked = 0
    tool_agnostic_equal = 0
    pipeline_equal = 0
    for sid, ch in sorted(cur_hashes.items()):
        bh = base_hashes.get(sid)
        if not bh:
            continue
        hashes_checked += 1
        ta_eq = ch.get("tool_agnostic_sha256") == bh.get("tool_agnostic_sha256")
        pp_eq = ch.get("pipeline_output_sha256") == bh.get("pipeline_output_sha256")
        if ta_eq:
            tool_agnostic_equal += 1
        if pp_eq:
            pipeline_equal += 1
        if not ta_eq or not pp_eq:
            hash_diffs.append({
                "source_id": sid,
                "tool_agnostic_equal": ta_eq,
                "pipeline_output_equal": pp_eq,
                "baseline_pipeline_sha256": bh.get("pipeline_output_sha256"),
                "current_pipeline_sha256": ch.get("pipeline_output_sha256"),
                "baseline_agnostic_sha256": bh.get("tool_agnostic_sha256"),
                "current_agnostic_sha256": ch.get("tool_agnostic_sha256"),
            })

    hash_regressed = strict_hashes and any(not d["tool_agnostic_equal"] for d in hash_diffs)
    passed = (
        len(structural_failures) == 0
        and len(regressions) == 0
        and not hash_regressed
    )
    return {
        "set": split,
        "baseline_scorecard_sha256": base_scorecard.get("scorecard_sha256"),
        "current_scorecard_sha256": scorecard.get("scorecard_sha256"),
        "store_sha256_baseline": base_store_sha,
        "store_sha256_current": cur_store_sha,
        "store_hash_changed": store_hash_changed,
        "code_sha256_baseline": base_code_sha,
        "code_sha256_current": cur_code_sha,
        "code_hash_changed": code_hash_changed,
        "compared_count": len(comparisons),
        "structural_failures": structural_failures,
        "missing_metrics": missing_metrics,
        "denominator_mismatches": denominator_mismatches,
        "changes": changes,
        "regressions": regressions,
        "hashes_checked": hashes_checked,
        "tool_agnostic_equal": tool_agnostic_equal,
        "pipeline_output_equal": pipeline_equal,
        "hash_diffs": hash_diffs,
        "passed": passed,
    }


def _redact_test_per_paper_rows(metrics: dict[str, Any]) -> dict[str, Any]:
    """Strip per-paper test rows in committed baseline.json while retaining split totals and stage6.paper_hashes."""
    clean = copy.deepcopy(metrics)
    s1 = clean.get("stage1")
    if isinstance(s1, dict) and isinstance(s1.get("papers"), list):
        s1["papers"] = [p for p in s1["papers"] if p.get("split") != "test"]
    s2 = clean.get("stage2")
    if isinstance(s2, dict):
        if isinstance(s2.get("per_paper"), list):
            s2["per_paper"] = [p for p in s2["per_paper"] if p.get("split") != "test"]
        ul = s2.get("unparsed_gold_locators")
        if isinstance(ul, dict) and isinstance(ul.get("examples_by_form"), dict):
            ul["examples_by_form"] = {
                fm: [ex for ex in exs if ex.get("split") != "test"]
                for fm, exs in ul["examples_by_form"].items()
            }
    s3 = clean.get("stage3")
    if isinstance(s3, dict):
        if isinstance(s3.get("drop_reasons_by_paper"), list):
            s3["drop_reasons_by_paper"] = [p for p in s3["drop_reasons_by_paper"] if p.get("split") != "test"]
        if isinstance(s3.get("per_paper"), list):
            s3["per_paper"] = [p for p in s3["per_paper"] if p.get("split") != "test"]
    s5 = clean.get("stage5")
    if isinstance(s5, dict):
        if isinstance(s5.get("no_check_implemented_targets"), list):
            s5["no_check_implemented_targets"] = [
                t for t in s5["no_check_implemented_targets"] if t.get("split") != "test"
            ]
        kfd = s5.get("known_findings_details")
        if isinstance(kfd, dict):
            s5["known_findings_details"] = {
                bk: [r for r in rows if r.get("split") != "test"]
                for bk, rows in kfd.items()
                if isinstance(rows, list)
            }
        sf = s5.get("seeded_faults")
        if isinstance(sf, dict):
            ct_set = set(sf.get("clean_test_papers") or [])
            if ct_set:
                if isinstance(sf.get("clean_test_papers"), list):
                    sf["clean_test_papers"] = []
                if isinstance(sf.get("clean_eligible_papers"), list):
                    sf["clean_eligible_papers"] = [p for p in sf["clean_eligible_papers"] if p not in ct_set]
    return clean


def compare_held_back(scorecard: dict[str, Any], base_entry: dict[str, Any], papers: list[dict[str, Any]]) -> dict[str, Any]:
    """Gate a run that includes held-back papers: structural checks, then the committed clean
    held-back totals. Totals over any other membership are never compared or printed."""
    base = base_entry.get("held_back") or {}
    failures: list[str] = []
    notes: list[str] = []
    failed = list(scorecard.get("failed_stages") or [])
    if failed:
        failures.append(f"failed stages: {', '.join(failed)}")
    missing_stages = [s for s in base_entry.get("stages") or [] if s not in (scorecard.get("stages") or [])]
    if missing_stages:
        failures.append(f"stages missing from the run: {', '.join(missing_stages)}")
    n_cache_missing, _details = _infer_stage_denominator_cache_missing(scorecard)
    if n_cache_missing:
        failures.append(f"{n_cache_missing} paper(s) or Stage 5 item(s) had no archived bytes (cache_missing)")
    if base_entry.get("paper_counts") and scorecard.get("paper_counts") != base_entry.get("paper_counts"):
        failures.append("paper counts differ from the committed baseline")
    cur = publishable_totals(scorecard, papers, base)
    if cur is None:
        n_missing = missing_clean_papers(scorecard, papers)
        failures.append(f"{WITHHELD_MESSAGE} ({n_missing} clean held-back paper(s) missing from the run)")
        return {"failures": failures, "notes": notes, "digest_equal": None, "current": None}
    for key in ("gold_results", "found", "recall_headline", "found_and_promoted", "promoted_results", "agreement", "repeatability", "digest"):
        if key in base and key not in cur:
            failures.append(f"held_back.{key} missing from the current run")
    if "recall_headline" in base and "recall_headline" in cur:
        if cur.get("gold_results") != base.get("gold_results"):
            failures.append(f"held_back.gold_results: baseline {base.get('gold_results')}, current {cur.get('gold_results')}")
        elif (cur["recall_headline"] or 0) < (base["recall_headline"] or 0) - TOLERANCES["rate_higher"]["tolerance"] - 1e-12:
            failures.append(f"held_back.recall_headline fell: {base['recall_headline']} to {cur['recall_headline']}")
    if "found_and_promoted" in base and "found_and_promoted" in cur:
        if cur["found_and_promoted"] < base["found_and_promoted"] - TOLERANCES["count_higher_promoted"]["tolerance"]:
            failures.append(f"held_back.found_and_promoted fell: {base['found_and_promoted']} to {cur['found_and_promoted']}")
        if cur.get("promoted_results") != base.get("promoted_results"):
            notes.append(f"held_back.promoted_results: {base.get('promoted_results')} to {cur.get('promoted_results')} (reported, not gated)")
    for field, bval in (base.get("agreement") or {}).items():
        cval = (cur.get("agreement") or {}).get(field)
        if isinstance(bval, (int, float)) and isinstance(cval, (int, float)) and cval < bval - TOLERANCES["rate_higher"]["tolerance"] - 1e-12:
            failures.append(f"held_back.agreement.{field} fell: {bval} to {cval}")
    rep = cur.get("repeatability") or {}
    if rep and rep.get("hashes_equal") != rep.get("papers_checked"):
        failures.append(f"held_back.repeatability: {rep.get('hashes_equal')}/{rep.get('papers_checked')}")
    digest_equal = (cur.get("digest") == base.get("digest")) if "digest" in base else None
    if digest_equal is False:
        notes.append("held-back output digest differs from the baseline")
    return {"failures": failures, "notes": notes, "digest_equal": digest_equal, "current": cur}


# Words in held-back source ids that say nothing about which paper it is.
DOC_SCAN_COMMON_WORDS = frozenset({
    "source", "article", "tables", "supplement", "supplementary", "additional", "preprint", "official",
    "evidence", "expansion", "somatic", "structural", "regulatory", "variant", "clinical", "splicing",
    "pathogen", "interactions", "structure", "cells", "networks", "fusion", "leukaemia", "ranking",
    "reanalysis", "oncogenicity", "ctdnafrag", "ctdnameth", "ctdnalit", "ctdnajam", "perturbation",
    "response", "follow", "binder", "acquired", "coverage", "execution", "models", "foundation",
    "biorxiv", "arxiv", "zenodo", "figure", "dataset", "pheno", "tgtval", "rare", "synthetic",
}).union({"otheromics", "microbial", "lit-rna"})


def baseline_doc_problems(name: str, doc: dict[str, Any], test_ids: set[str]) -> list[str]:
    problems: list[str] = []
    cohort = str(doc.get("cohort") or "all")
    for set_name, entry in sorted((doc.get("sets") or {}).items()):
        tag = f"{name}:{set_name}"
        hits = contains_any(entry, test_ids)
        if hits:
            problems.append(f"{tag} names {len(hits)} held-back paper id(s)")
        if set_name == "dev":
            if has_test_rows(entry):
                problems.append(f"{tag} has rows with split test")
            continue
        if cohort != "all":
            problems.append(f"{tag}: a cohort baseline may hold the dev set only")
        problems.extend(f"{name}:{p}" for p in held_back_set_problems(entry, set_name))
    return problems


SMALL_MEMBERSHIP_CHANGE = 3


def membership_change_problem(
    old_hb: dict[str, Any] | None,
    new_hb: dict[str, Any] | None,
    papers: list[dict[str, Any]],
    old_ids: set[str] | None = None,
) -> str | None:
    """Why two committed held-back blocks would give single papers' figures, or None.

    A change of the clean set by 1 or 2 papers is allowed only when the new block withholds its
    totals (--accept-membership-change), or when gold results moved by more than the changed
    papers explain, so the difference is not those papers' own figures.
    """
    if not old_hb or not new_hb or not old_hb.get("membership_sha256"):
        return None
    if old_hb["membership_sha256"] == new_hb.get("membership_sha256"):
        return None
    new_ids = set(clean_held_back_ids(papers))
    if old_ids is not None:
        changed = old_ids ^ new_ids
        size = len(changed)
    else:
        changed = None
        size = abs(int(old_hb.get("papers") or 0) - int(new_hb.get("papers") or 0)) or 1
    if size >= SMALL_MEMBERSHIP_CHANGE:
        return None
    if "gold_results" not in new_hb or "gold_results" not in old_hb:
        return None
    if changed is not None:
        gold = {p["source_id"]: int(p.get("number_of_gold_results") or 0) for p in papers}
        explained = sum(gold.get(sid, 0) for sid in changed & new_ids) - sum(gold.get(sid, 0) for sid in changed - new_ids)
        if int(new_hb["gold_results"]) - int(old_hb["gold_results"]) != explained:
            return None
    return (
        f"the clean held-back set changes by {size} paper(s) while the totals move only as those papers explain, "
        "so the old and new totals would give their own figures; write with --accept-membership-change "
        "(totals withheld for that write) or change the set 3 or more papers at a time"
    )


def count_falls(current: dict[str, Any], previous: dict[str, Any]) -> int:
    """How many tracked metrics moved the wrong way against an earlier scorecard, at any size."""
    prev = {t["key"]: t for t in extract_tracked_metrics(previous) if t.get("status") == "measured"}
    falls = 0
    for t in extract_tracked_metrics(current):
        p = prev.get(t["key"])
        if p is None or t.get("status") != "measured":
            continue
        if (t["direction"] == "higher" and t["value"] < p["value"]) or (t["direction"] == "lower" and t["value"] > p["value"]):
            falls += 1
    return falls


def git_show(ref_path: str, root: Path = REPO_ROOT) -> str | None:
    import subprocess

    res = subprocess.run(["git", "show", ref_path], cwd=root, capture_output=True, text=True)
    return res.stdout if res.returncode == 0 else None


def last_full_held_back(
    ref: str, set_name: str = "all", root: Path = REPO_ROOT
) -> tuple[dict[str, Any] | None, set[str] | None]:
    """The newest committed held_back block with totals reachable from ref, with its clean ids.

    A block written with --accept-membership-change carries no totals, so the comparison that
    matters for a new full write is with the last full one, however many withheld writes followed.
    """
    import subprocess

    res = subprocess.run(
        ["git", "log", "--format=%H", ref, "--", "kb/benchmark/baseline.json"], cwd=root, capture_output=True, text=True
    )
    for sha in res.stdout.split():
        text = git_show(f"{sha}:kb/benchmark/baseline.json", root)
        if not text:
            continue
        hb = ((json.loads(text).get("sets") or {}).get(set_name) or {}).get("held_back")
        if not hb or "gold_results" not in hb:
            continue
        papers_text = git_show(f"{sha}:kb/benchmark/papers.jsonl", root) or ""
        ids = set(clean_held_back_ids([json.loads(l) for l in papers_text.splitlines() if l.strip()]))
        if membership_sha256(sorted(ids)) != hb.get("membership_sha256"):
            return hb, None
        return hb, ids
    return None, None


def held_back_carriers() -> list[str]:
    """Tracked JSON files that carry a held_back block."""
    import subprocess

    res = subprocess.run(["git", "grep", "-l", '"held_back"', "--", "*.json"], cwd=REPO_ROOT, capture_output=True, text=True)
    return sorted(line for line in res.stdout.splitlines() if line.strip())


def allowlist_audit(bench_dir: Path, docs_paths: Any = None, base_ref: str | None = None) -> list[str]:
    """Fail on anything committed that describes held-back papers beyond the allowlisted totals."""
    papers = load_papers(bench_dir / "papers.jsonl")
    test_ids = {p["source_id"] for p in papers if p["split"] == "test"}
    problems: list[str] = []
    clean_digest = membership_sha256(clean_held_back_ids(papers))
    for path in sorted(bench_dir.glob("baseline*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        problems.extend(baseline_doc_problems(path.name, doc, test_ids))
        for set_name, entry in (doc.get("sets") or {}).items():
            hb = entry.get("held_back")
            if hb is not None and hb.get("membership_sha256") != clean_digest:
                problems.append(f"{path.name}:{set_name}: held_back membership is not the clean set in papers.jsonl")
    carriers = [c for c in held_back_carriers() if c != "kb/benchmark/baseline.json"]
    if carriers:
        problems.append(f"only kb/benchmark/baseline.json may carry a held_back block; also found in {len(carriers)} file(s)")
    if base_ref:
        cur_path = bench_dir / "baseline.json"
        if cur_path.is_file():
            cur_doc = json.loads(cur_path.read_text(encoding="utf-8"))
            for set_name, entry in (cur_doc.get("sets") or {}).items():
                if set_name == "dev":
                    continue
                old_hb, old_ids = last_full_held_back(base_ref, set_name)
                why = membership_change_problem(old_hb, entry.get("held_back"), papers, old_ids)
                if why:
                    problems.append(f"baseline.json:{set_name} against the last full write before {base_ref}: {why}")
    if docs_paths is None:
        docs_paths = []
    elif isinstance(docs_paths, Path):
        docs_paths = [docs_paths]
    dev_words: set[str] = set()
    for p in papers:
        if p["split"] != "test":
            dev_words.update(re.findall(r"[a-z]{4,}", p["source_id"].lower()))
    for docs_path in docs_paths:
        if not docs_path.is_file():
            continue
        text = docs_path.read_text(encoding="utf-8").lower()
        for sid in sorted(test_ids):
            if sid.lower() in text:
                problems.append(f"{docs_path.name} names held-back paper {sid}")
        flagged: set[str] = set()
        for p in papers:
            if p["split"] != "test":
                continue
            sid = p["source_id"].lower()
            # Author-year tokens such as smith2024 also match "Smith 2024" in prose.
            for name, year in re.findall(r"([a-z]{3,})(\d{4})", sid):
                if name + year not in flagged and re.search(rf"\b{name}\s*{year}\b", text):
                    flagged.add(name + year)
            for word in re.findall(r"[a-z]{6,}", sid):
                if word in dev_words or word in DOC_SCAN_COMMON_WORDS or word in flagged:
                    continue
                if re.search(rf"\b{word}", text):
                    flagged.add(word)
        problems.extend(f"{docs_path.name} mentions {tok}, part of a held-back paper id" for tok in sorted(flagged))
    return problems


def published_problems(pub: dict[str, Any], papers: list[dict[str, Any]]) -> list[str]:
    test_ids = {p["source_id"] for p in papers if p["split"] == "test"}
    problems = held_back_set_problems(pub, "published", PUBLISHED_EXTRA_KEYS)
    hits = contains_any(pub, test_ids)
    if hits:
        problems.append(f"published scorecard names {len(hits)} held-back paper id(s)")
    return problems


def _strip_transient_cost(scorecard: dict[str, Any]) -> dict[str, Any]:
    """Keep deterministic metrics and non-timestamp metadata in committed baseline."""
    out = {
        "schema_version": scorecard["schema_version"],
        "set": scorecard["set"],
        "stages": scorecard["stages"],
        "paper_counts": scorecard["paper_counts"],
        "metrics": _redact_test_per_paper_rows(scorecard["metrics"]),
        "scorecard_sha256": scorecard["scorecard_sha256"],
    }
    if scorecard.get("input_hashes"):
        out["input_hashes"] = scorecard["input_hashes"]
    return out


def scorecard_cohort(scorecard: dict[str, Any]) -> str:
    mode = scorecard.get("run_mode") or {}
    return str(mode.get("cohort") or (scorecard.get("metadata") or {}).get("cohort") or "all")


def cohort_mismatch_reason(scorecard: dict[str, Any], baseline_doc: dict[str, Any] | None, baseline_path: Path) -> str | None:
    """A cohort run belongs only to its own baseline file (baseline-<cohort>.json), and a full run
    never to a cohort baseline, so a subset can neither replace nor be judged as the full set."""
    cohort = scorecard_cohort(scorecard)
    if cohort != "all" and baseline_path.name != f"baseline-{cohort}.json":
        return f"a scorecard of cohort {cohort} goes with baseline-{cohort}.json, not {baseline_path.name}"
    if cohort == "all" and baseline_path.name.startswith("baseline-"):
        return f"a full scorecard does not go with the cohort baseline {baseline_path.name}"
    if baseline_doc is not None:
        base_cohort = str(baseline_doc.get("cohort") or "all")
        if base_cohort != cohort:
            return f"the scorecard is cohort {cohort} but {baseline_path.name} records cohort {base_cohort}"
    return None


def baseline_refusal_reason(scorecard: dict[str, Any]) -> str | None:
    """Why this scorecard must not become a baseline, or None when it came from a normal full run."""
    mode = scorecard.get("run_mode") or {}
    reasons = []
    if mode.get("fast"):
        reasons.append("it was produced with --fast")
    if mode.get("paper_filter"):
        reasons.append(f"it covers only the papers named with --paper ({len(mode['paper_filter'])})")
    if mode.get("cache"):
        reasons.append("it used disk caches")
    return "; ".join(reasons) if reasons else None


def committed_set(scorecard: dict[str, Any], papers: list[dict[str, Any]]) -> dict[str, Any]:
    """The development set is committed in full; a set with held-back papers as allowlisted totals
    over the whole clean set (held_back is None, and --write-baseline refuses, if any is missing)."""
    if scorecard["set"] == "dev":
        return _strip_transient_cost(scorecard)
    return held_back_set(scorecard, papers)


def build_baseline_document(
    all_scorecard: dict[str, Any],
    dev_scorecard: dict[str, Any] | None = None,
    papers: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    papers = papers if papers is not None else load_papers()
    sets: dict[str, Any] = {all_scorecard["set"]: committed_set(all_scorecard, papers)}
    if dev_scorecard is not None:
        sets[dev_scorecard["set"]] = committed_set(dev_scorecard, papers)
    doc: dict[str, Any] = {
        "schema_version": "intake-benchmark-baseline@1",
        "tolerances": TOLERANCES,
        "sets": sets,
    }
    cohort = scorecard_cohort(all_scorecard)
    if cohort != "all":
        doc["cohort"] = cohort
    if all_scorecard.get("input_hashes"):
        doc["input_hashes"] = all_scorecard["input_hashes"]
    return doc


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scorecard", type=Path, help="Path to a generated scorecard.json")
    parser.add_argument("--dev-scorecard", type=Path, help="Optional dev-set scorecard.json when writing baseline")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE, help="Baseline JSON path")
    parser.add_argument("--set", dest="split", choices=("dev", "test", "all"), default="all", help="Split to run if --scorecard is omitted")
    parser.add_argument("--write-baseline", action="store_true", help="Write or update baseline JSON from --scorecard")
    parser.add_argument("--samples-dir", type=Path, help="Path to samples directory from a dev CI run (used with --write-adjudication-dev)")
    parser.add_argument("--write-adjudication-dev", type=Path, help="Export filtered dev-only adjudication JSONL samples into this directory")
    parser.add_argument("--strict-hashes", action="store_true", help="Fail if Stage 6 tool-agnostic hashes differ from baseline")
    parser.add_argument("--json", action="store_true", help="Emit comparison report as JSON")
    parser.add_argument(
        "--publish-to",
        type=Path,
        help="Write the publishable form of --scorecard (allowlisted held-back totals only) and its scorecard.md here",
    )
    parser.add_argument(
        "--accept-membership-change",
        action="store_true",
        help="With --write-baseline: accept a change of the clean held-back set by 1 or 2 papers by withholding the totals for this write",
    )
    parser.add_argument(
        "--base-ref",
        default=None,
        help="With --audit-held-back: also compare baseline.json's held_back block with the one at this git ref",
    )
    parser.add_argument(
        "--count-falls-against",
        type=Path,
        help="Print only how many tracked metrics fell against this earlier full-run scorecard; never fails",
    )
    parser.add_argument(
        "--refuse-falls",
        action="store_true",
        help="With --count-falls-against: exit non-zero if any tracked metric fell beyond tolerance",
    )
    parser.add_argument(
        "--audit-held-back",
        action="store_true",
        help="Fail if a committed baseline or docs/intake-benchmark.md carries held-back content outside the allowlist",
    )
    parser.add_argument(
        "--previous-scorecard",
        type=Path,
        help="Reference full-run scorecard (uncommitted, encrypted in CI) to run every gate against; prints counts only",
    )
    args = parser.parse_args()

    if args.publish_to is not None:
        if args.scorecard is None or not args.scorecard.is_file():
            print("--publish-to needs --scorecard pointing to a scorecard.json", file=sys.stderr)
            return 2
        full = json.loads(args.scorecard.read_text(encoding="utf-8"))
        papers = load_papers()
        base_hb = None
        if full.get("set") != "dev":
            # Totals are shown only for exactly the committed clean set; with no committed set to
            # match, nothing is shown.
            base_doc = json.loads(args.baseline.read_text(encoding="utf-8")) if args.baseline.is_file() else {}
            base_hb = ((base_doc.get("sets") or {}).get(full.get("set")) or {}).get("held_back") or {"membership_sha256": None}
        pub = published_scorecard(full, papers, base_hb)
        problems = published_problems(pub, papers)
        if problems:
            for pr in problems:
                print(f"[FAIL] publish: {pr}", file=sys.stderr)
            return 2
        args.publish_to.mkdir(parents=True, exist_ok=True)
        (args.publish_to / "scorecard.json").write_text(json.dumps(pub, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (args.publish_to / "scorecard.md").write_text(published_markdown(pub, seen_held_back_count(papers)), encoding="utf-8")
        print(f"Wrote publishable scorecard to {args.publish_to}")
        return 0

    if args.count_falls_against is not None:
        if args.scorecard is None or not args.scorecard.is_file() or not args.count_falls_against.is_file():
            print("Tracked metrics that fell against the previous reference: unknown (no previous reference)")
            return 0
        cur_sc = json.loads(args.scorecard.read_text(encoding="utf-8"))
        prev_sc = json.loads(args.count_falls_against.read_text(encoding="utf-8"))
        verdict = compare_against_baseline(cur_sc, {"sets": {cur_sc["set"]: prev_sc}})
        # A metric whose denominator changed (a gold change, the usual reason to reseed) is not a fall.
        moved_denominators = {d["key"] for d in verdict["denominator_mismatches"]}
        beyond = sum(1 for r in verdict["regressions"] if r["key"] not in moved_denominators)
        print(
            f"Tracked metrics that fell against the previous reference: {count_falls(cur_sc, prev_sc)} "
            f"({beyond} beyond tolerance)"
        )
        if beyond and args.refuse_falls:
            print("Refusing the reseed: tracked metrics fell beyond tolerance; dispatch with accept_lower_reference to accept them.")
            return 1
        return 0

    if args.audit_held_back:
        problems = allowlist_audit(args.baseline.parent, sorted((REPO_ROOT / "docs").glob("intake*.md")), args.base_ref)
        for pr in problems:
            print(f"[FAIL] held-back allowlist: {pr}")
        print(f"Held-back allowlist audit: {len(problems)} problem(s)")
        if problems or args.scorecard is None:
            return 1 if problems else 0

    if args.write_adjudication_dev is not None:
        if args.samples_dir is None or not args.samples_dir.is_dir():
            print("--samples-dir pointing to an existing directory is required with --write-adjudication-dev", file=sys.stderr)
            return 2
        counts = export_dev_adjudication_samples(args.samples_dir, args.write_adjudication_dev)
        print(f"Wrote dev adjudication samples to {args.write_adjudication_dev}: {counts}")
        if not args.write_baseline and args.scorecard is None:
            return 0

    if args.scorecard is not None:
        if not args.scorecard.is_file():
            print(f"Scorecard file not found: {args.scorecard}", file=sys.stderr)
            return 2
        scorecard = json.loads(args.scorecard.read_text(encoding="utf-8"))
    else:
        with tempfile.TemporaryDirectory(prefix="bench-check-") as td:
            scorecard = run_benchmark(root=REPO_ROOT, papers_path=PAPERS_PATH, split=args.split, out_dir=Path(td))

    if args.write_baseline:
        refusal = baseline_refusal_reason(scorecard)
        if refusal:
            print(f"Refusing --write-baseline: primary scorecard is not from a normal run: {refusal}", file=sys.stderr)
            return 2
        cohort_refusal = cohort_mismatch_reason(scorecard, None, args.baseline)
        if cohort_refusal:
            print(f"Refusing --write-baseline: {cohort_refusal}", file=sys.stderr)
            return 2
        all_miss, all_miss_det = _infer_stage_denominator_cache_missing(scorecard)
        if all_miss > 0:
            print(
                f"Refusing --write-baseline: primary scorecard has cache_missing={all_miss} ({', '.join(all_miss_det)})",
                file=sys.stderr,
            )
            return 2
        dev_sc = None
        if args.dev_scorecard is not None:
            if not args.dev_scorecard.is_file():
                print(f"Dev scorecard file not found: {args.dev_scorecard}", file=sys.stderr)
                return 2
            dev_sc = json.loads(args.dev_scorecard.read_text(encoding="utf-8"))
            dev_refusal = baseline_refusal_reason(dev_sc)
            if dev_refusal:
                print(f"Refusing --write-baseline: dev scorecard is not from a normal run: {dev_refusal}", file=sys.stderr)
                return 2
            if scorecard_cohort(dev_sc) != scorecard_cohort(scorecard):
                print("Refusing --write-baseline: the dev and primary scorecards come from different cohorts", file=sys.stderr)
                return 2
            dev_miss, dev_miss_det = _infer_stage_denominator_cache_missing(dev_sc)
            if dev_miss > 0:
                print(
                    f"Refusing --write-baseline: dev scorecard has cache_missing={dev_miss} ({', '.join(dev_miss_det)})",
                    file=sys.stderr,
                )
                return 2
        doc = build_baseline_document(scorecard, dev_sc)
        existing_sets_before: dict[str, Any] = {}
        if args.baseline.is_file():
            # A run covers one set; keep the committed baseline of the sets this run did not measure.
            existing = json.loads(args.baseline.read_text(encoding="utf-8"))
            existing_refusal = cohort_mismatch_reason(scorecard, existing, args.baseline)
            if existing_refusal:
                print(f"Refusing --write-baseline: {existing_refusal}", file=sys.stderr)
                return 2
            existing_sets_before = existing.get("sets") or {}
            for name, kept in existing_sets_before.items():
                doc["sets"].setdefault(name, kept)
            if scorecard["set"] != "all" and existing.get("input_hashes"):
                doc["input_hashes"] = existing["input_hashes"]
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        test_ids = {p["source_id"] for p in load_papers() if p["split"] == "test"}
        problems = baseline_doc_problems(args.baseline.name, doc, test_ids)
        for set_name, entry in doc["sets"].items():
            if set_name == "dev":
                continue
            if entry.get("held_back") is None:
                problems.append(f"{set_name}: the run does not cover every clean held-back paper")
                continue
            old = ((existing_sets_before or {}).get(set_name) or {}).get("held_back") or {}
            old_ids = None
            if "gold_results" in old:
                committed_papers_text = git_show("HEAD:kb/benchmark/papers.jsonl")
                if committed_papers_text:
                    old_ids = set(clean_held_back_ids([json.loads(l) for l in committed_papers_text.splitlines() if l.strip()]))
                    if membership_sha256(sorted(old_ids)) != old.get("membership_sha256"):
                        old_ids = None
            else:
                # The baseline on disk withholds its totals: compare with the last full write in history.
                old, old_ids = last_full_held_back("HEAD", set_name)
                old = old or {}
            if membership_change_problem(old, entry["held_back"], load_papers(), old_ids):
                if args.accept_membership_change:
                    entry["held_back"] = {k: entry["held_back"][k] for k in ("papers", "membership_sha256")}
                    entry["held_back_withheld"] = "clean held-back set changed by fewer than 3 papers; totals withheld for this write"
                else:
                    problems.append(f"{set_name}: {membership_change_problem(old, entry['held_back'], load_papers(), old_ids)}")
        if problems:
            print("Refusing --write-baseline: the baseline would carry held-back content outside the allowlist:", file=sys.stderr)
            for pr in problems:
                print(f"  {pr}", file=sys.stderr)
            return 2
        args.baseline.write_text(json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote baseline to {args.baseline}")
        return 0

    if not args.baseline.is_file():
        print(f"Baseline file not found: {args.baseline}", file=sys.stderr)
        return 2
    baseline_doc = json.loads(args.baseline.read_text(encoding="utf-8"))
    if baseline_doc.get("placeholder"):
        print(f"Baseline {args.baseline} is an unpopulated placeholder; run CI and write baseline first.", file=sys.stderr)
        return 2
    compare_refusal = cohort_mismatch_reason(scorecard, baseline_doc, args.baseline)
    if compare_refusal:
        print(f"Cannot compare: {compare_refusal}", file=sys.stderr)
        return 2

    if scorecard.get("set") not in (baseline_doc.get("sets") or {}):
        print(
            f"Refusing: {args.baseline.name} has no entry for set {scorecard.get('set')!r}. Held-back papers are checked "
            "only within --set all, as totals over the whole clean held-back set.",
            file=sys.stderr,
        )
        return 2
    base_entry = (baseline_doc.get("sets") or {}).get(scorecard.get("set")) or {}
    if "held_back" in base_entry and "metrics" not in base_entry:
        return _check_held_back_run(scorecard, base_entry, args.previous_scorecard)

    try:
        verdict = compare_against_baseline(scorecard, baseline_doc, strict_hashes=args.strict_hashes)
    except KeyError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(verdict, indent=2, sort_keys=True))
    else:
        print(f"Intake benchmark check ({verdict['set']}): compared {verdict['compared_count']} metrics")
        if verdict.get("store_hash_changed"):
            print(
                f"Note: the gold moved (store_sha256 changed from {verdict['store_sha256_baseline']} to {verdict['store_sha256_current']}); "
                "score or denominator changes may come from newly merged store records."
            )
        if verdict.get("structural_failures"):
            print("Structural failures:")
            for sf in verdict["structural_failures"]:
                print(f"  [FAIL] {sf['type']}: {sf['detail']}")
        if verdict["changes"]:
            print("Changes vs baseline:")
            for c in verdict["changes"]:
                tag = "REGRESSION" if c["regressed"] else "changed"
                if isinstance(c.get("delta"), (int, float)):
                    print(
                        f"  [{tag}] {c['key']}: baseline={c['baseline']} current={c['current']} "
                        f"(delta={c['delta']:+.4f}, tol={c['tolerance']})"
                    )
                else:
                    print(f"  [{tag}] {c['key']}: baseline={c.get('baseline')} current={c.get('current')}")
        else:
            print("No metric changes vs baseline.")
        if verdict.get("missing_metrics"):
            print("Missing baseline metrics:")
            for mm in verdict["missing_metrics"]:
                print(f"  [FAIL] {mm['key']}: {mm['reason']}")
        if verdict.get("denominator_mismatches"):
            print("Denominator mismatches:")
            for dm in verdict["denominator_mismatches"]:
                print(
                    f"  [FAIL] {dm['key']}: baseline_denom={dm['baseline_denominator']} "
                    f"current_denom={dm['current_denominator']}"
                )
        print(
            f"Committed hashes matched: tool_agnostic={verdict['tool_agnostic_equal']}/{verdict['hashes_checked']}, "
            + f"pipeline_output={verdict['pipeline_output_equal']}/{verdict['hashes_checked']}"
        )
        if verdict["hash_diffs"]:
            for hd in verdict["hash_diffs"][:10]:
                print(f"  hash diff: {hd['source_id']} (agnostic_eq={hd['tool_agnostic_equal']}, pipeline_eq={hd['pipeline_output_equal']})")

    return 0 if verdict["passed"] else 1


def _check_held_back_run(scorecard: dict[str, Any], base_entry: dict[str, Any], previous_path: Path | None) -> int:
    """Check a run that includes held-back papers. CI logs are public, so this prints only the
    committed totals and counts of failures against the uncommitted previous scorecard."""
    papers = load_papers()
    res = compare_held_back(scorecard, base_entry, papers)
    print(f"Intake benchmark check ({scorecard.get('set')}): clean held-back totals against the committed baseline")
    print(f"Held-back papers seen during development (outside these totals): {seen_held_back_count(papers)}")
    for f in res["failures"]:
        print(f"  [FAIL] {f}")
    for n in res["notes"]:
        print(f"  note: {n}")
    if not res["failures"]:
        print("No held-back total regressed.")
    passed = not res["failures"]
    if previous_path is not None:
        if not previous_path.is_file():
            print(f"[FAIL] no reference full-run scorecard at {previous_path}", file=sys.stderr)
            return 1
        previous = json.loads(previous_path.read_text(encoding="utf-8"))
        verdict = compare_against_baseline(scorecard, {"sets": {scorecard["set"]: previous}})
        n_fail = len(verdict["regressions"]) + len(verdict["structural_failures"]) + len(verdict["missing_metrics"]) + len(verdict["denominator_mismatches"])
        print(
            f"Every gate against the reference full run: {verdict['compared_count']} metrics compared, "
            f"{n_fail} failure(s), {len(verdict['changes'])} change(s), "
            f"{verdict['tool_agnostic_equal']}/{verdict['hashes_checked']} paper hashes equal"
        )
        passed = passed and n_fail == 0
    return 0 if passed else 1

if __name__ == "__main__":
    raise SystemExit(main())

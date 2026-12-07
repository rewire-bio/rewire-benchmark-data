#!/usr/bin/env python3
"""Compare a paper intake benchmark scorecard against the committed baseline.

Usage:
    python3 kb/benchmark/check.py [--scorecard <path>] [--baseline kb/benchmark/baseline.json] [--write-baseline]
"""
from __future__ import annotations

import argparse
import copy
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import MIN_HELD_BACK_GROUP, PAPERS_PATH, REPO_ROOT, sha256_canonical  # noqa: E402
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

    hb_clean = (m.get("held_back") or {}).get("clean") or {}
    if hb_clean:
        hb_g = hb_clean.get("gold_results")
        add(
            "held_back.clean.recall_headline",
            hb_clean.get("recall_headline"),
            "rate_higher",
            denom=hb_g,
            not_measured_reason="not measured: 0 gold results on clean held-back papers" if not hb_g else None,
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

    # Held-back papers are compared as one digest, since the baseline keeps no per-paper entry.
    base_s6 = (base_scorecard.get("metrics") or {}).get("stage6") or {}
    cur_s6 = (scorecard.get("metrics") or {}).get("stage6") or {}
    held_back_hashes_equal: bool | None = None
    if isinstance(base_s6.get("held_back_hashes"), dict):
        cur_digest = cur_s6.get("held_back_hashes") or held_back_hash_digest(cur_hashes)
        bd = base_s6["held_back_hashes"]
        ta_eq = cur_digest.get("tool_agnostic_sha256") == bd.get("tool_agnostic_sha256")
        pp_eq = cur_digest.get("pipeline_output_sha256") == bd.get("pipeline_output_sha256")
        held_back_hashes_equal = ta_eq and pp_eq
        if not held_back_hashes_equal:
            hash_diffs.append({
                "source_id": f"held-back papers ({bd.get('papers')}, one digest)",
                "tool_agnostic_equal": ta_eq,
                "pipeline_output_equal": pp_eq,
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
        "held_back_hashes_equal": held_back_hashes_equal,
        "passed": passed,
    }


def held_back_hash_digest(paper_hashes: dict[str, Any]) -> dict[str, Any]:
    """One digest over the held-back papers' Stage 6 hashes, in place of per-paper entries."""
    test = {sid: e for sid, e in sorted(paper_hashes.items()) if (e or {}).get("split") == "test"}
    return {
        "papers": len(test),
        "tool_agnostic_sha256": sha256_canonical([[sid, e.get("tool_agnostic_sha256")] for sid, e in test.items()]),
        "pipeline_output_sha256": sha256_canonical([[sid, e.get("pipeline_output_sha256")] for sid, e in test.items()]),
    }


def _small(n: Any) -> bool:
    return isinstance(n, int) and 0 < n < MIN_HELD_BACK_GROUP


def _redact_test_per_paper_rows(metrics: dict[str, Any]) -> dict[str, Any]:
    """Strip per-paper held-back results from a committed baseline set, keeping only totals over
    at least MIN_HELD_BACK_GROUP held-back papers (see held_back_disclosure_problems)."""
    clean = copy.deepcopy(metrics)
    s6 = clean.get("stage6")
    paper_hashes = (s6 or {}).get("paper_hashes") if isinstance(s6, dict) else None
    test_strata: dict[str, int] = {}
    if isinstance(paper_hashes, dict):
        for entry in paper_hashes.values():
            if (entry or {}).get("split") == "test":
                st = str(entry.get("stratum") or "")
                test_strata[st] = test_strata.get(st, 0) + 1
        if test_strata:
            s6["held_back_hashes"] = held_back_hash_digest(paper_hashes)
            s6["paper_hashes"] = {sid: e for sid, e in paper_hashes.items() if (e or {}).get("split") != "test"}
            test_sids = {sid for sid, e in paper_hashes.items() if (e or {}).get("split") == "test"}
            if isinstance(s6.get("mismatches"), list):
                s6["mismatches"] = [m for m in s6["mismatches"] if m.get("source_id") not in test_sids]
    hb = clean.get("held_back")
    if isinstance(hb, dict) and any(_small((g or {}).get("papers")) for g in hb.values()):
        clean.pop("held_back")
    s1 = clean.get("stage1")
    if isinstance(s1, dict) and isinstance(s1.get("papers"), list):
        s1["papers"] = [p for p in s1["papers"] if p.get("split") != "test"]
    if isinstance(s1, dict) and isinstance(s1.get("by_stratum"), dict):
        s1["by_stratum"] = {st: row for st, row in s1["by_stratum"].items() if not _small(test_strata.get(st, 0))}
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
        # Exact drop reasons quote table headers and cell values, so they name single papers.
        if test_strata:
            s3.pop("drop_reasons_exact", None)
        test_split = (s3.get("by_split") or {}).get("test")
        if isinstance(test_split, dict):
            test_split.pop("reasons_exact", None)
    s5 = clean.get("stage5")
    if isinstance(s5, dict):
        # A category is committed only when its held-back findings come from no paper or from
        # at least MIN_HELD_BACK_GROUP papers.
        kfd_all = s5.get("known_findings_details") or {}
        cats = s5.get("known_findings_by_category")
        if isinstance(cats, dict):
            keep = {}
            for cat, row in cats.items():
                test_rows = [r for r in kfd_all.get(cat) or [] if r.get("split") == "test"]
                all_papers = {r.get("source_id") for r in test_rows}
                evaluated_papers = {r.get("source_id") for r in test_rows if r.get("has_implemented_check")}
                if not _small(len(all_papers)) and not _small(len(evaluated_papers)):
                    keep[cat] = row
            s5["known_findings_by_category"] = keep
        sf_counts = s5.get("seeded_faults") or {}
        if _small(sf_counts.get("eligible_test_papers")):
            s5.pop("seeded_faults", None)
        if _small((s5.get("unmodified_test_flags") or {}).get("clean_test_papers_count")):
            s5.pop("unmodified_test_flags", None)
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


def held_back_disclosure_problems(
    docs: dict[str, dict[str, Any]],
    papers: list[dict[str, Any]],
    known_findings: list[dict[str, Any]],
) -> list[str]:
    """Problems that would let a held-back paper's own figures be read from committed baselines.

    Every committed figure that covers held-back papers is a group. A group of 1 or 2 held-back
    papers is a per-paper score, and so is the difference between a group and a subgroup when the
    difference is 1 or 2 papers, across all the given baseline documents.
    """
    problems: list[str] = []
    groups: dict[str, frozenset[str]] = {}
    test_kf_by_bucket: dict[str, list[dict[str, Any]]] = {}
    for row in known_findings:
        if row.get("split") == "test":
            test_kf_by_bucket.setdefault(str(row.get("bucket")), []).append(row)

    for doc_name, doc in sorted(docs.items()):
        cohort = str(doc.get("cohort") or "all")
        cohort_papers = [p for p in papers if cohort == "all" or p.get("cohort") == cohort]
        test = [p for p in cohort_papers if p["split"] == "test"]
        for set_name, entry in sorted((doc.get("sets") or {}).items()):
            if set_name == "dev" or not test:
                continue
            tag = f"{doc_name}:{set_name}"
            m = entry.get("metrics") or {}
            groups[f"{tag}:held-back papers"] = frozenset(p["source_id"] for p in test)
            hb = m.get("held_back") or {}
            if hb:
                seen = frozenset(p["source_id"] for p in test if p.get("seen_in_development"))
                groups[f"{tag}:held_back.seen_in_development"] = seen
                groups[f"{tag}:held_back.clean"] = frozenset(p["source_id"] for p in test) - seen
            for st in (m.get("stage1") or {}).get("by_stratum") or {}:
                groups[f"{tag}:stage1.by_stratum.{st}"] = frozenset(p["source_id"] for p in test if p.get("stratum") == st)
            s5 = m.get("stage5") or {}
            for cat in s5.get("known_findings_by_category") or {}:
                rows = test_kf_by_bucket.get(cat, [])
                groups[f"{tag}:stage5.{cat}"] = frozenset(str(r.get("source_id")) for r in rows)
            for label, n in (
                ("stage5.seeded_faults.eligible_test_papers", (s5.get("seeded_faults") or {}).get("eligible_test_papers")),
                ("stage5.unmodified_test_flags.clean_test_papers_count", (s5.get("unmodified_test_flags") or {}).get("clean_test_papers_count")),
            ):
                if _small(n):
                    problems.append(f"{tag}:{label} covers {n} held-back paper(s)")
            s6 = m.get("stage6") or {}
            leaked = sorted(sid for sid, e in (s6.get("paper_hashes") or {}).items() if (e or {}).get("split") == "test")
            if leaked:
                problems.append(f"{tag}:stage6.paper_hashes has {len(leaked)} per-paper held-back entries")
            s3 = m.get("stage3") or {}
            if "drop_reasons_exact" in s3 or "reasons_exact" in ((s3.get("by_split") or {}).get("test") or {}):
                problems.append(f"{tag}:stage3 commits exact drop reasons for held-back papers")

    for name, members in sorted(groups.items()):
        if _small(len(members)):
            problems.append(f"{name} covers {len(members)} held-back paper(s)")
    names = sorted(groups)
    for a in names:
        for b in names:
            big, small = groups[a], groups[b]
            if a != b and small < big and _small(len(big - small)):
                problems.append(f"{a} minus {b} isolates {len(big - small)} held-back paper(s)")
    return problems


def audit_committed_baselines(bench_dir: Path) -> list[str]:
    docs = {
        path.name: json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(bench_dir.glob("baseline*.json"))
    }
    papers = [json.loads(line) for line in (bench_dir / "papers.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    kf_path = bench_dir / "known_findings.jsonl"
    known = [json.loads(line) for line in kf_path.read_text(encoding="utf-8").splitlines() if line.strip()] if kf_path.is_file() else []
    return held_back_disclosure_problems(docs, papers, known)


def compare_categories_with_previous(current: dict[str, Any], previous: dict[str, Any]) -> list[str]:
    """Per-category known-finding recall against an earlier full run's scorecard.

    Category rows that cover one or two held-back papers are never committed, so on main and
    nightly runs they are gated against the previous successful run's uncommitted scorecard.
    Messages name the category only: CI logs are public.
    """
    tol = TOLERANCES["rate_higher"]["tolerance"]
    cur = ((current.get("metrics") or {}).get("stage5") or {}).get("known_findings_by_category") or {}
    prev = ((previous.get("metrics") or {}).get("stage5") or {}).get("known_findings_by_category") or {}
    failures = []
    for cat, prow in sorted(prev.items()):
        crow = cur.get(cat)
        if crow is None:
            failures.append(f"stage5 category {cat} missing from the current run")
            continue
        if crow.get("evaluated") != prow.get("evaluated"):
            failures.append(f"stage5 category {cat}: the number of evaluated findings changed")
            continue
        pr, cr = prow.get("recall"), crow.get("recall")
        if isinstance(pr, (int, float)) and isinstance(cr, (int, float)) and cr < pr - tol - 1e-12:
            failures.append(f"stage5 category {cat}: recall fell")
    return failures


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


def build_baseline_document(
    all_scorecard: dict[str, Any],
    dev_scorecard: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sets: dict[str, Any] = {all_scorecard["set"]: _strip_transient_cost(all_scorecard)}
    if dev_scorecard is not None:
        sets[dev_scorecard["set"]] = _strip_transient_cost(dev_scorecard)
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
        "--redact-to",
        type=Path,
        help="Write --scorecard with held-back per-paper figures removed, plus its scorecard.md, into this directory",
    )
    parser.add_argument(
        "--audit-held-back",
        action="store_true",
        help="Fail if the committed baselines let any held-back paper's own figures be read or subtracted out",
    )
    parser.add_argument(
        "--previous-scorecard",
        type=Path,
        help="Earlier full-run scorecard (not committed) to gate per-category Stage 5 recall against",
    )
    args = parser.parse_args()

    if args.redact_to is not None:
        if args.scorecard is None or not args.scorecard.is_file():
            print("--redact-to needs --scorecard pointing to a scorecard.json", file=sys.stderr)
            return 2
        from run import format_scorecard_markdown  # noqa: E402

        full = json.loads(args.scorecard.read_text(encoding="utf-8"))
        redacted = {k: v for k, v in full.items() if k != "metrics"}
        redacted["metrics"] = _redact_test_per_paper_rows(full.get("metrics") or {})
        args.redact_to.mkdir(parents=True, exist_ok=True)
        (args.redact_to / "scorecard.json").write_text(json.dumps(redacted, indent=2, sort_keys=True) + "\n", encoding="utf-8")
        (args.redact_to / "scorecard.md").write_text(format_scorecard_markdown(redacted), encoding="utf-8")
        print(f"Wrote redacted scorecard to {args.redact_to}")
        return 0

    if args.audit_held_back:
        problems = audit_committed_baselines(args.baseline.parent)
        for pr in problems:
            print(f"[FAIL] held-back disclosure: {pr}")
        print(f"Held-back disclosure audit: {len(problems)} problem(s)")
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
        if args.baseline.is_file():
            # A run covers one set; keep the committed baseline of the sets this run did not measure.
            existing = json.loads(args.baseline.read_text(encoding="utf-8"))
            existing_refusal = cohort_mismatch_reason(scorecard, existing, args.baseline)
            if existing_refusal:
                print(f"Refusing --write-baseline: {existing_refusal}", file=sys.stderr)
                return 2
            for name, kept in (existing.get("sets") or {}).items():
                doc["sets"].setdefault(name, kept)
            if scorecard["set"] != "all" and existing.get("input_hashes"):
                doc["input_hashes"] = existing["input_hashes"]
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        docs = {
            p.name: json.loads(p.read_text(encoding="utf-8"))
            for p in sorted(args.baseline.parent.glob("baseline*.json"))
            if p.name != args.baseline.name
        }
        docs[args.baseline.name] = doc
        papers = [json.loads(l) for l in PAPERS_PATH.read_text(encoding="utf-8").splitlines() if l.strip()]
        kf_path = PAPERS_PATH.parent / "known_findings.jsonl"
        known = [json.loads(l) for l in kf_path.read_text(encoding="utf-8").splitlines() if l.strip()] if kf_path.is_file() else []
        problems = held_back_disclosure_problems(docs, papers, known)
        if problems:
            print("Refusing --write-baseline: the baseline would disclose held-back figures:", file=sys.stderr)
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
            + (f"held-back digest equal={verdict['held_back_hashes_equal']}, " if verdict.get("held_back_hashes_equal") is not None else "")
            + f"pipeline_output={verdict['pipeline_output_equal']}/{verdict['hashes_checked']}"
        )
        if verdict["hash_diffs"]:
            for hd in verdict["hash_diffs"][:10]:
                print(f"  hash diff: {hd['source_id']} (agnostic_eq={hd['tool_agnostic_equal']}, pipeline_eq={hd['pipeline_output_equal']})")

    passed = verdict["passed"]
    if args.previous_scorecard is not None:
        if args.previous_scorecard.is_file():
            previous = json.loads(args.previous_scorecard.read_text(encoding="utf-8"))
            cat_failures = compare_categories_with_previous(scorecard, previous)
            for cf in cat_failures:
                print(f"  [REGRESSION] {cf} (against the previous full run)")
            print(f"Stage 5 categories against the previous full run: {len(cat_failures)} regression(s)")
            passed = passed and not cat_failures
        else:
            print(f"No previous full-run scorecard at {args.previous_scorecard}; per-category Stage 5 gate skipped")
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())

"""Benchmark stage evaluators (Stages 1 to 7) for the paper intake pipeline."""
from __future__ import annotations

import collections
import copy
import json
import os
from pathlib import Path
import random
import re
import resource
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import tracemalloc
from typing import Any

from common import (
    REPO_ROOT,
    StoreSnapshot,
    detect_fetch_refused,
    load_archive_index,
    materialize_filtered_jsonl_store,
    prepare_paper_workspace,
    read_archive_bytes,
    sha256_canonical,
)
from gold import build_stage4_gold, build_stage5_known_findings, is_massspecgym_source

KB_DIR = REPO_ROOT / "kb"
if str(KB_DIR) not in sys.path:
    sys.path.insert(0, str(KB_DIR))

import discrepancies as kb_disc  # noqa: E402
import migrate as kb_migrate  # noqa: E402
import paper_pipeline as kb_pp  # noqa: E402
import promote as kb_promote  # noqa: E402
import verify as kb_verify  # noqa: E402

BENCHMARK_DATE = "2026-12-03"
SEED = 20261203

QC_RULES: tuple[str, ...] = (
    "point-outside-ci",
    "domain-bounds",
    "topk-monotonicity",
    "grim-granularity",
    "control-configuration-detected",
    "copied-table-provenance",
    "stale-or-concerned-compilation",
    "cross-study-ordering-conflict",
    "cross-study-value-drift",
    "use-case-pitfall-checklist",
)

SEEDED_FAULT_DEFS: list[tuple[str, str, tuple[str, ...]]] = [
    ("point_outside_ci", "a point estimate moved outside its interval", ("point-outside-ci", "C14")),
    ("domain_bounds", "a value outside its metric bounds", ("domain-bounds",)),
    ("topk_inverted", "a top-k curve inverted", ("topk-monotonicity", "C14")),
    ("grim_impossibility", "a proportion that cannot be a whole count of N", ("grim-granularity",)),
    ("copied_table", "a table copied from another paper in the store", ("copied-table-provenance", "C15")),
    ("copied_disputed_row", "a copied row whose origin is disputed", ("stale-or-concerned-compilation",)),
    ("system_reordering", "a pair of systems reordered against two other studies", ("cross-study-ordering-conflict", "discrepancies")),
    ("value_drift_30pct", "a value moved 30 percent from the store value", ("cross-study-value-drift",)),
]

TS_CHECKS_RUNNER = r"""
import fs from "node:fs";
import path from "node:path";
import { loadInput } from "./scripts/omics/checks/cli";
import { ciAndTopkSanity } from "./scripts/omics/checks/ci_and_topk_sanity";
import { undeclaredCompilation } from "./scripts/omics/checks/undeclared_compilation";
import { unmarkedControlWinner } from "./scripts/omics/checks/unmarked_control_winner";

const reqPath = process.argv[2];
const req = JSON.parse(fs.readFileSync(reqPath, "utf8"));
const base = loadInput(req.root || ".");
const baseIds = new Set(base.records.map((r) => r.id));

const checks = [ciAndTopkSanity, undeclaredCompilation, unmarkedControlWinner];
const out = {};

for (const sc of req.scenarios) {
  const remove = new Set(sc.remove_ids || []);
  const add = sc.add_records || [];
  const recs = base.records.filter((r) => !remove.has(r.id)).concat(add);
  const input = {
    records: recs,
    results: recs.filter((r) => r.kind === "result"),
    sources: recs.filter((r) => r.kind === "source"),
    metrics: base.metrics,
    units: base.units,
  };
  const addIds = new Set(add.map((r) => r.id));
  const findings = [];
  for (const chk of checks) {
    for (const f of chk.run(input)) {
      findings.push(f);
    }
  }
  out[sc.name] = findings;
}
fs.writeFileSync(req.out_path, JSON.stringify(out));
"""


def _peak_rss_mb() -> float:
    rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return rss / (1024.0 * 1024.0) if sys.platform == "darwin" else rss / 1024.0


def _table_tokens_from_locator(locator: str, extra_title: str = "") -> tuple[set[str], set[str]]:
    """Extract normalized table identifiers and sheet names from a locator or caption."""
    text = f"{locator or ''} {extra_title or ''}".lower()
    table_ids: set[str] = set()
    sheets: set[str] = set()

    for m in re.finditer(r"\bsheet\s+['\"]([^'\"]+)['\"]", text):
        raw_sheet = m.group(1).strip()
        squash = re.sub(r"[^a-z0-9]+", "", raw_sheet)
        if squash:
            sheets.add(squash)
        m_num = re.search(r"(?:supp?(?:lementary)?\s*table|suptable|table|tab)\s*[-_ ]*(s?\d+[a-z]?)", raw_sheet, re.I)
        if m_num:
            table_ids.add(m_num.group(1).lower())

    # Supplementary Table S3 / Table S3 / Extended Data Table 2 / Table 2
    for m in re.finditer(
        r"(?:extended\s+data\s+|supp?(?:lementary|lemental)?\s+)?table\s*(?:no\.?\s*)?(s?\d+[a-z]?)",
        text,
    ):
        tok = m.group(1).lower()
        prefix = text[max(0, m.start() - 20) : m.start()]
        if ("supp" in prefix or "additional" in prefix) and not tok.startswith("s"):
            table_ids.add(f"s{tok}")
        table_ids.add(tok)

    for m in re.finditer(r"\bsup(?:plementary)?table\s*[-_ ]*(\d+[a-z]?)", text):
        table_ids.add(f"s{m.group(1).lower()}")
        table_ids.add(m.group(1).lower())

    return table_ids, sheets


def _tables_match(store_loc: str, store_table: str, cand: dict[str, Any]) -> bool:
    s_tabs, s_sheets = _table_tokens_from_locator(f"{store_table} {store_loc}")
    if not s_tabs and not s_sheets:
        return False
    anchor = cand.get("anchor") or {}
    c_loc = cand.get("source_locator") or (cand.get("locator") or {}).get("printed") or ""
    c_title = f"{anchor.get('label') or ''} {anchor.get('caption') or ''}"
    c_tabs, c_sheets = _table_tokens_from_locator(c_loc, c_title)
    if s_sheets and c_sheets and (s_sheets & c_sheets):
        return True
    if s_tabs and c_tabs and (s_tabs & c_tabs):
        return True
    return False


def _norm_printed(val: str) -> str:
    s = str(val or "").strip().replace("\u2212", "-").replace(",", "")
    if s.startswith("+"):
        s = s[1:]
    return re.sub(r"\s+", " ", s)


def _leading_number_str(val: str) -> str | None:
    norm = _norm_printed(val)
    m = re.match(r"^(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)", norm)
    return m.group(1) if m else None


def _float_or_none(val: Any) -> float | None:
    if val is None or val == "":
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = _leading_number_str(str(val))
    if s is None:
        return None
    try:
        return float(s)
    except ValueError:
        return None


def _cell_match_kind(store_res: dict[str, Any], cand: dict[str, Any]) -> str | None:
    """Return 'exact_printed', 'numeric_equivalent', or None for table + value match."""
    s_attrs = store_res.get("attributes") or {}
    if not _tables_match(str(s_attrs.get("source_locator") or ""), str(s_attrs.get("source_table") or ""), cand):
        return None

    s_printed = _norm_printed(str(s_attrs.get("printed_value") or s_attrs.get("numeric_value") or ""))
    c_printed = _norm_printed(str(cand.get("printed_value") or cand.get("numeric_value") or ""))
    if not s_printed or not c_printed:
        return None

    s_core = _norm_printed(s_printed.rstrip("%").strip())
    c_core = _norm_printed(c_printed.rstrip("%").strip())
    if s_printed == c_printed or s_core == c_core:
        return "exact_printed"

    # Match leading scalar before parenthetical CI or +/- uncertainty when identical string.
    s_lead = _leading_number_str(s_core)
    c_lead = _leading_number_str(c_core)
    if s_lead and c_lead and s_lead == c_lead:
        return "exact_printed"

    s_num = _float_or_none(s_attrs.get("numeric_value")) or _float_or_none(s_lead)
    c_num = _float_or_none(cand.get("numeric_value")) or _float_or_none(c_lead)
    if s_num is not None and c_num is not None:
        # Handle spreadsheet trimming of trailing zeros (0.8 vs 0.800) at 1e-9.
        if abs(s_num - c_num) <= 1e-9 * max(1.0, abs(s_num), abs(c_num)):
            return "numeric_equivalent"
        # Handle % vs fraction normalization mismatch only when unit differs by 100x? Keep strict: do not count 100x as same printed value.
    return None


def _table_context_snippet(cand: dict[str, Any]) -> str:
    anchor = cand.get("anchor") or {}
    span = cand.get("span") or {}
    header = " | ".join(str(h) for h in (cand.get("column_header") or []))
    row_lbl = str(cand.get("row_label") or "")
    prefix = str(span.get("prefix") or "").replace("\n", " ")
    suffix = str(span.get("suffix") or "").replace("\n", " ")
    return (
        f"label={anchor.get('label') or ''} | caption={anchor.get('caption') or ''} | "
        f"row={row_lbl} | cols={header} | text={prefix} [{span.get('exact') or cand.get('printed_value')}] {suffix}"
    )


def _norm_field(val: Any) -> str | None:
    if val is None:
        return None
    s = re.sub(r"\s+", " ", str(val).strip().lower())
    return s or None


def _extract_store_attachment(res: dict[str, Any], snap: StoreSnapshot) -> dict[str, str | None]:
    attrs = res.get("attributes") or {}
    ev_id = next((l["target_id"] for l in (res.get("links") or []) if l.get("relation") in ("evaluation", "about")), None)
    ev = snap.evals_by_id.get(ev_id) if ev_id else None
    ev_attrs = (ev or {}).get("attributes") or {}
    sys_id = next((l["target_id"] for l in ((ev or {}).get("links") or []) if l.get("relation") == "system"), None)
    sys_rec = snap.systems_by_id.get(sys_id) if sys_id else None
    sys_attrs = (sys_rec or {}).get("attributes") or {}
    ds_id = next((l["target_id"] for l in ((ev or {}).get("links") or []) if l.get("relation") == "data"), None)
    ds_rec = snap.datasets_by_id.get(ds_id) if ds_id else None

    reported_name = sys_attrs.get("reported_name") or sys_attrs.get("reported_configuration") or (sys_rec or {}).get("name")
    comp = ev_attrs.get("comparison") if isinstance(ev_attrs.get("comparison"), dict) else {}
    split = ev_attrs.get("split") or comp.get("split") or ((ds_rec or {}).get("attributes") or {}).get("split")
    dataset_or_subset = (ds_rec or {}).get("name") or ev_attrs.get("dataset")
    return {
        "reported_name": str(reported_name) if reported_name else None,
        "metric": str(attrs.get("metric")) if attrs.get("metric") else None,
        "direction": str(attrs.get("metric_direction")) if attrs.get("metric_direction") else None,
        "unit": str(attrs.get("unit")) if attrs.get("unit") else None,
        "split": str(split) if split else None,
        "dataset_or_subset": str(dataset_or_subset) if dataset_or_subset else None,
    }


def _extract_promoted_attachment(res: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> dict[str, str | None]:
    attrs = res.get("attributes") or {}
    ev_id = next((l["target_id"] for l in (res.get("links") or []) if l.get("relation") in ("evaluation", "about")), None)
    ev = by_id.get(ev_id) if ev_id else None
    ev_attrs = (ev or {}).get("attributes") or {}
    sys_id = next((l["target_id"] for l in ((ev or {}).get("links") or []) if l.get("relation") == "system"), None)
    sys_rec = by_id.get(sys_id) if sys_id else None
    sys_attrs = (sys_rec or {}).get("attributes") or {}
    ds_id = next((l["target_id"] for l in ((ev or {}).get("links") or []) if l.get("relation") == "data"), None)
    ds_rec = by_id.get(ds_id) if ds_id else None

    reported_name = sys_attrs.get("reported_name") or (sys_rec or {}).get("name")
    comp = ev_attrs.get("comparison") if isinstance(ev_attrs.get("comparison"), dict) else {}
    split = attrs.get("split") or ev_attrs.get("split") or comp.get("split")
    dataset_or_subset = (ds_rec or {}).get("name") or ev_attrs.get("dataset")
    return {
        "reported_name": str(reported_name) if reported_name else None,
        "metric": str(attrs.get("metric")) if attrs.get("metric") else None,
        "direction": str(attrs.get("metric_direction")) if attrs.get("metric_direction") else None,
        "unit": str(attrs.get("unit")) if attrs.get("unit") else None,
        "split": str(split) if split else None,
        "dataset_or_subset": str(dataset_or_subset) if dataset_or_subset else None,
    }


def _run_paper_pipeline_isolated(
    *,
    root: Path,
    base_db_path: Path,
    snapshot: StoreSnapshot,
    source_id: str,
    archive_key: str,
    raw_bytes: bytes,
    obj_meta: dict[str, Any],
    run_dir: Path,
    strip_sources: set[str] | None = None,
) -> dict[str, Any]:
    work_dir = run_dir / "work"
    out_dir = run_dir / "out"
    rel_target, db_path, removed_ids = prepare_paper_workspace(
        root=root,
        base_db_path=base_db_path,
        snapshot=snapshot,
        source_id=source_id,
        archive_key=archive_key,
        raw_bytes=raw_bytes,
        obj_meta=obj_meta,
        work_dir=work_dir,
        strip_sources=strip_sources,
    )

    tracemalloc.start()
    t0 = time.perf_counter()
    receipt = kb_pp.run_paper_pipeline(
        target=rel_target,
        out_dir=out_dir,
        root=work_dir,
        db_path=db_path,
        date_str=BENCHMARK_DATE,
        store_commit="",
    )
    elapsed_s = time.perf_counter() - t0
    _, peak_bytes = tracemalloc.get_traced_memory()
    tracemalloc.stop()

    ingest_json = json.loads((out_dir / "ingest.json").read_text(encoding="utf-8"))
    candidates = [
        json.loads(l) for l in (out_dir / "candidates.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()
    ]
    batch_records = [
        json.loads(l) for l in (out_dir / "batch.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()
    ]
    linked_records = [
        json.loads(l) for l in (out_dir / "linked_batch.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()
    ]

    # Tool-agnostic hash excludes ingest tool_versions (python minor version).
    tool_agnostic_summary = {
        "candidates_sha256": ingest_json.get("candidates_sha256", ""),
        "promote_batch_sha256": receipt["promote"].get("batch_sha256", ""),
        "grounding_changes_sha256": receipt["grounding"].get("grounding_changes_sha256", ""),
        "linked_batch_sha256": receipt["grounding"].get("linked_batch_sha256", ""),
        "qc_findings": receipt.get("qc_findings", []),
    }

    return {
        "receipt": receipt,
        "ingest_json": ingest_json,
        "candidates": candidates,
        "batch_records": batch_records,
        "linked_records": linked_records,
        "ingest_sources": ingest_json.get("sources") or [],
        "removed_ids": removed_ids,
        "db_path": db_path,
        "work_dir": work_dir,
        "elapsed_s": round(elapsed_s, 4),
        "peak_py_mb": round(peak_bytes / (1024.0 * 1024.0), 3),
        "hashes": {
            "ingest_output_sha256": receipt["ingest"].get("output_sha256", ""),
            "candidates_sha256": ingest_json.get("candidates_sha256", ""),
            "promote_batch_sha256": receipt["promote"].get("batch_sha256", ""),
            "promote_output_sha256": receipt["promote"].get("output_sha256", ""),
            "grounding_changes_sha256": receipt["grounding"].get("grounding_changes_sha256", ""),
            "linked_batch_sha256": receipt["grounding"].get("linked_batch_sha256", ""),
            "pipeline_output_sha256": receipt.get("output_sha256", ""),
            "tool_agnostic_sha256": sha256_canonical(tool_agnostic_summary),
        },
    }


def _classify_zero_yield(paper: dict[str, Any], raw_bytes: bytes | None, obj_meta: dict[str, Any], ingest_json: dict[str, Any]) -> str:
    if raw_bytes is None:
        return "cache_missing"
    if detect_fetch_refused(obj_meta, raw_bytes) is not None:
        return "fetch_refused"
    if ingest_json.get("refusals"):
        # Check if ingest itself recorded only unsupported/fetch refusal vs missing grid
        reasons = {str(r.get("reason") or "") for r in ingest_json.get("refusals") or []}
        if any("interstitial" in x or "403" in x or "refused" in x for x in reasons):
            return "fetch_refused"
    mt = (obj_meta.get("media_type") or "").lower()
    tables_n = int((ingest_json.get("totals") or {}).get("tables") or 0)
    if tables_n > 0:
        return "layer_present_but_no_grid"
    subtype = paper.get("subtype") or ""
    if subtype in ("pdf", "zip_container") or "pdf" in mt or "zip" in mt or not ingest_json.get("copies"):
        return "no_machine_readable_layer"
    return "layer_present_but_no_grid"


def run_papers_stages_1_2_3_6_7(
    *,
    root: Path,
    base_db_path: Path,
    snapshot: StoreSnapshot,
    papers: list[dict[str, Any]],
    scratch_dir: Path,
    repeats: int = 2,
) -> dict[str, Any]:
    """Run Stages 1, 2, 3, 6, and 7 on the selected papers."""
    objs_by_sha, _ = load_archive_index(root)

    coverage_by_stratum: dict[str, dict[str, Any]] = collections.defaultdict(
        lambda: {
            "papers": 0,
            "cache_missing": 0,
            "evaluated": 0,
            "with_table": 0,
            "with_numeric_candidate": 0,
            "zero_yield_reasons": collections.Counter(),
        }
    )
    stage1_papers: list[dict[str, Any]] = []

    gold_total = 0
    matched_exact = 0
    matched_equiv = 0
    excluded_promoted = 0
    unmatched_pipeline_total = 0
    unmatched_pool: list[dict[str, Any]] = []
    cells_by_split: dict[str, dict[str, int]] = collections.defaultdict(lambda: collections.Counter())
    per_paper_cells: list[dict[str, Any]] = []

    matched_cells_count = 0
    matched_and_promoted = 0
    dropped_in_promote = 0
    attach_fields = ("reported_name", "metric", "direction", "unit", "split", "dataset_or_subset")
    attach_stats: dict[str, dict[str, int]] = {
        f: {"compared": 0, "agree": 0, "disagree": 0, "both_missing": 0, "store_only": 0, "pipeline_only": 0}
        for f in attach_fields
    }
    disagreements_all: list[dict[str, Any]] = []

    repeat_checked = 0
    repeat_equal = 0
    repeat_mismatches: list[dict[str, Any]] = []
    paper_hashes: dict[str, dict[str, Any]] = {}
    paper_promoted_cache: dict[str, dict[str, Any]] = {}

    cost_rows: list[dict[str, Any]] = []

    for paper in papers:
        sid = paper["source_id"]
        stratum = paper["stratum"]
        split = paper["split"]
        key = paper["archive_key"]
        raw_bytes = read_archive_bytes(key, root)
        obj_meta = objs_by_sha.get(key, {"sha256": key, "media_type": paper.get("media_type", ""), "origin": paper.get("origin", "")})

        st_bucket = coverage_by_stratum[stratum]
        st_bucket["papers"] += 1

        if raw_bytes is None:
            st_bucket["cache_missing"] += 1
            st_bucket["zero_yield_reasons"]["cache_missing"] += 1
            stage1_papers.append({
                "source_id": sid, "split": split, "stratum": stratum,
                "tables": 0, "candidates": 0, "zero_yield_reason": "cache_missing",
            })
            continue

        run_dir_1 = scratch_dir / "papers" / sid / "run1"
        res1 = _run_paper_pipeline_isolated(
            root=root,
            base_db_path=base_db_path,
            snapshot=snapshot,
            source_id=sid,
            archive_key=key,
            raw_bytes=raw_bytes,
            obj_meta=obj_meta,
            run_dir=run_dir_1,
        )

        # Stage 6 repeatability pass (keep work workspace for run1 only when Stage 5 needs it)
        if repeats >= 2:
            run_dir_2 = scratch_dir / "papers" / sid / "run2"
            res2 = _run_paper_pipeline_isolated(
                root=root,
                base_db_path=base_db_path,
                snapshot=snapshot,
                source_id=sid,
                archive_key=key,
                raw_bytes=raw_bytes,
                obj_meta=obj_meta,
                run_dir=run_dir_2,
            )
            repeat_checked += 1
            diff_fields = [k for k in res1["hashes"] if res1["hashes"][k] != res2["hashes"][k]]
            if not diff_fields:
                repeat_equal += 1
            else:
                repeat_mismatches.append({"source_id": sid, "diff_fields": diff_fields})
            shutil.rmtree(run_dir_2, ignore_errors=True)

        paper_hashes[sid] = {
            "split": split,
            "stratum": stratum,
            "archive_key": key,
            **res1["hashes"],
        }

        if split == "test" and not is_massspecgym_source(sid) and res1["receipt"]["promote"]["kept_cells"] > 0:
            paper_promoted_cache[sid] = {
                "paper": paper,
                "batch_records": res1["batch_records"],
                "linked_records": res1["linked_records"],
                "ingest_sources": res1["ingest_sources"],
                "qc_findings": res1["receipt"]["qc_findings"],
                "removed_ids": res1["removed_ids"],
                "db_path": res1["db_path"],
                "work_dir": res1["work_dir"],
            }
        else:
            shutil.rmtree(run_dir_1, ignore_errors=True)

        # Stage 7 cost
        cost_rows.append({
            "source_id": sid,
            "split": split,
            "stratum": stratum,
            "elapsed_s": res1["elapsed_s"],
            "peak_py_mb": res1["peak_py_mb"],
            "candidates": res1["receipt"]["ingest"]["candidate_cells"],
            "kept_cells": res1["receipt"]["promote"]["kept_cells"],
        })

        # Stage 1 coverage
        st_bucket["evaluated"] += 1
        tables_n = int(res1["receipt"]["ingest"]["tables"])
        cands_n = int(res1["receipt"]["ingest"]["candidate_cells"])
        if tables_n > 0:
            st_bucket["with_table"] += 1
        if cands_n > 0:
            st_bucket["with_numeric_candidate"] += 1
            z_reason = None
        else:
            z_reason = _classify_zero_yield(paper, raw_bytes, obj_meta, res1["ingest_json"])
            st_bucket["zero_yield_reasons"][z_reason] += 1
        stage1_papers.append({
            "source_id": sid,
            "split": split,
            "stratum": stratum,
            "tables": tables_n,
            "candidates": cands_n,
            "zero_yield_reason": z_reason,
        })

        # Stage 2 cells: non-circular gold check
        all_checked = [r for r in snapshot.results_by_source.get(sid, []) if r.get("status") in ("source_checked", "reproduced")]
        gold_results = snapshot.checked_gold_results(sid)
        excluded_promoted += len(all_checked) - len(gold_results)

        cands = res1["candidates"]
        used_cand_indices: set[int] = set()
        matches_for_paper: list[tuple[dict[str, Any], dict[str, Any], str]] = []

        # Greedy 1-to-1 matching preferring exact_printed over numeric_equivalent.
        for s_rec in gold_results:
            exact_idx = None
            equiv_idx = None
            for idx_c, cand in enumerate(cands):
                if idx_c in used_cand_indices:
                    continue
                kind = _cell_match_kind(s_rec, cand)
                if kind == "exact_printed":
                    exact_idx = idx_c
                    break
                if kind == "numeric_equivalent" and equiv_idx is None:
                    equiv_idx = idx_c
            chosen = exact_idx if exact_idx is not None else equiv_idx
            if chosen is not None:
                used_cand_indices.add(chosen)
                mk = "exact_printed" if exact_idx is not None else "numeric_equivalent"
                matches_for_paper.append((s_rec, cands[chosen], mk))
                if mk == "exact_printed":
                    matched_exact += 1
                    cells_by_split[split]["matched_exact"] += 1
                else:
                    matched_equiv += 1
                    cells_by_split[split]["matched_equiv"] += 1

        paper_gold_n = len(gold_results)
        gold_total += paper_gold_n
        cells_by_split[split]["gold_results"] += paper_gold_n
        paper_matched_exact = sum(1 for _, _, mk in matches_for_paper if mk == "exact_printed")
        paper_matched_total = len(matches_for_paper)
        per_paper_cells.append({
            "source_id": sid,
            "split": split,
            "stratum": stratum,
            "gold_results": paper_gold_n,
            "pipeline_candidates": len(cands),
            "matched_exact_printed": paper_matched_exact,
            "matched_total": paper_matched_total,
            "recall_exact": round(paper_matched_exact / paper_gold_n, 4) if paper_gold_n else 0.0,
            "recall_numeric_equiv": round(paper_matched_total / paper_gold_n, 4) if paper_gold_n else 0.0,
        })

        for idx_c, cand in enumerate(cands):
            if idx_c not in used_cand_indices:
                unmatched_pipeline_total += 1
                unmatched_pool.append({
                    "source_id": sid,
                    "doi": paper["doi"],
                    "split": split,
                    "stratum": stratum,
                    "candidate_id": cand.get("candidate_id"),
                    "source_locator": cand.get("source_locator"),
                    "printed_value": cand.get("printed_value"),
                    "numeric_value": cand.get("numeric_value"),
                    "metric_decided": (cand.get("metric") or {}).get("decided"),
                    "model_printed": (cand.get("model") or {}).get("printed"),
                    "table_text": _table_context_snippet(cand),
                })

        # Stage 3 attachment on Stage 2 matched cells
        prom_by_id = {r["id"]: r for r in res1["batch_records"]}
        prom_results_by_key: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list)
        for r in res1["batch_records"]:
            if r.get("kind") != "result":
                continue
            attrs = r.get("attributes") or {}
            loc = str(attrs.get("source_locator") or "")
            pv = _norm_printed(str(attrs.get("printed_value") or ""))
            prom_results_by_key[(loc, pv)].append(r)

        used_prom_ids: set[str] = set()
        for s_rec, cand, _mk in matches_for_paper:
            matched_cells_count += 1
            c_loc = str(cand.get("source_locator") or (cand.get("locator") or {}).get("printed") or "")
            c_pv = _norm_printed(str(cand.get("printed_value") or ""))
            prom_match = None
            for pr in prom_results_by_key.get((c_loc, c_pv), []):
                if pr["id"] not in used_prom_ids:
                    prom_match = pr
                    break
            if prom_match is None:
                # Fallback match on candidate locator prefix
                for pr in res1["batch_records"]:
                    if pr.get("kind") != "result" or pr["id"] in used_prom_ids:
                        continue
                    pattrs = pr.get("attributes") or {}
                    if pattrs.get("source_locator") == c_loc:
                        prom_match = pr
                        break
            if prom_match is None:
                dropped_in_promote += 1
                continue

            used_prom_ids.add(prom_match["id"])
            matched_and_promoted += 1
            s_fields = _extract_store_attachment(s_rec, snapshot)
            p_fields = _extract_promoted_attachment(prom_match, prom_by_id)
            for field in attach_fields:
                st = attach_stats[field]
                st["compared"] += 1
                sv_raw = s_fields[field]
                pv_raw = p_fields[field]
                sv_norm = _norm_field(sv_raw)
                pv_norm = _norm_field(pv_raw)
                if sv_norm is None and pv_norm is None:
                    st["both_missing"] += 1
                elif sv_norm == pv_norm:
                    st["agree"] += 1
                else:
                    st["disagree"] += 1
                    if sv_norm is not None and pv_norm is None:
                        st["store_only"] += 1
                    elif sv_norm is None and pv_norm is not None:
                        st["pipeline_only"] += 1
                    disagreements_all.append({
                        "source_id": sid,
                        "split": split,
                        "stratum": stratum,
                        "field": field,
                        "store_result_id": s_rec["id"],
                        "promoted_result_id": prom_match["id"],
                        "store_value": sv_raw,
                        "pipeline_value": pv_raw,
                        "source_locator": c_loc,
                        "printed_value": cand.get("printed_value"),
                        "table_text": _table_context_snippet(cand),
                    })

    # Fixed-seed sampling for precision cells (20 dev, 40 test) & attachment disagreements (20 dev, 40 test)
    rng = random.Random(SEED)
    unmatched_dev = sorted([u for u in unmatched_pool if u["split"] == "dev"], key=lambda x: (x["source_id"], str(x["candidate_id"])))
    unmatched_test = sorted([u for u in unmatched_pool if u["split"] == "test"], key=lambda x: (x["source_id"], str(x["candidate_id"])))
    precision_sample = rng.sample(unmatched_dev, min(20, len(unmatched_dev))) + rng.sample(
        unmatched_test, min(40, len(unmatched_test))
    )

    dis_dev = sorted([d for d in disagreements_all if d["split"] == "dev"], key=lambda x: (x["source_id"], x["store_result_id"], x["field"]))
    dis_test = sorted([d for d in disagreements_all if d["split"] == "test"], key=lambda x: (x["source_id"], x["store_result_id"], x["field"]))
    if dis_dev or dis_test:
        # Allocate 20 dev + 40 test when both splits have disagreements, filling remainder up to 60 from the other.
        take_dev = min(20, len(dis_dev))
        take_test = min(40, len(dis_test))
        rem = 60 - take_dev - take_test
        if rem > 0 and len(dis_test) > take_test:
            extra = min(rem, len(dis_test) - take_test)
            take_test += extra
            rem -= extra
        if rem > 0 and len(dis_dev) > take_dev:
            take_dev += min(rem, len(dis_dev) - take_dev)
        disagreement_sample = rng.sample(dis_dev, take_dev) + rng.sample(dis_test, take_test)
    else:
        disagreement_sample = []

    # Summarize Stage 1
    tot_eval = sum(b["evaluated"] for b in coverage_by_stratum.values())
    tot_tab = sum(b["with_table"] for b in coverage_by_stratum.values())
    tot_cand = sum(b["with_numeric_candidate"] for b in coverage_by_stratum.values())
    overall_reasons = collections.Counter()
    by_stratum_summary: dict[str, Any] = {}
    for st_name, b in sorted(coverage_by_stratum.items()):
        overall_reasons.update(b["zero_yield_reasons"])
        ev = b["evaluated"]
        by_stratum_summary[st_name] = {
            "papers": b["papers"],
            "evaluated": ev,
            "cache_missing": b["cache_missing"],
            "with_table": b["with_table"],
            "with_numeric_candidate": b["with_numeric_candidate"],
            "table_share": round(b["with_table"] / ev, 4) if ev else 0.0,
            "candidate_share": round(b["with_numeric_candidate"] / ev, 4) if ev else 0.0,
            "zero_yield_reasons": dict(sorted(b["zero_yield_reasons"].items())),
        }

    stage1 = {
        "overall": {
            "papers": len(papers),
            "evaluated": tot_eval,
            "cache_missing": sum(b["cache_missing"] for b in coverage_by_stratum.values()),
            "with_table": tot_tab,
            "with_numeric_candidate": tot_cand,
            "table_share": round(tot_tab / tot_eval, 4) if tot_eval else 0.0,
            "candidate_share": round(tot_cand / tot_eval, 4) if tot_eval else 0.0,
            "zero_yield_reasons": dict(sorted(overall_reasons.items())),
        },
        "by_stratum": by_stratum_summary,
        "papers": stage1_papers,
    }

    matched_total = matched_exact + matched_equiv
    stage2 = {
        "gold_results_total": gold_total,
        "excluded_promoted_by_results": excluded_promoted,
        "matched_exact_printed": matched_exact,
        "matched_numeric_equivalent": matched_equiv,
        "matched_total": matched_total,
        "recall_exact_printed": round(matched_exact / gold_total, 4) if gold_total else 0.0,
        "recall_numeric_equivalent": round(matched_total / gold_total, 4) if gold_total else 0.0,
        "unmatched_pipeline_cells": unmatched_pipeline_total,
        "precision_sample_count": len(precision_sample),
        "by_split": {sp: dict(cnt) for sp, cnt in sorted(cells_by_split.items())},
        "per_paper": per_paper_cells,
    }

    field_rates: dict[str, Any] = {}
    for f, st in attach_stats.items():
        non_empty = st["compared"] - st["both_missing"]
        field_rates[f] = {
            **st,
            "agreement_all": round((st["agree"] + st["both_missing"]) / st["compared"], 4) if st["compared"] else 0.0,
            "agreement_populated": round(st["agree"] / non_empty, 4) if non_empty else 0.0,
        }
    stage3 = {
        "matched_cells": matched_cells_count,
        "matched_and_promoted": matched_and_promoted,
        "dropped_in_promote": dropped_in_promote,
        "fields": field_rates,
        "disagreements_total": len(disagreements_all),
        "disagreement_sample_count": len(disagreement_sample),
    }

    stage6 = {
        "papers_checked": repeat_checked,
        "hashes_equal": repeat_equal,
        "hashes_equal_rate": round(repeat_equal / repeat_checked, 4) if repeat_checked else 0.0,
        "mismatches": repeat_mismatches,
        "paper_hashes": paper_hashes,
    }

    elapsed_list = [r["elapsed_s"] for r in cost_rows]
    stage7 = {
        "papers_timed": len(cost_rows),
        "total_wall_seconds": round(sum(elapsed_list), 3),
        "mean_wall_seconds": round(sum(elapsed_list) / len(elapsed_list), 3) if elapsed_list else 0.0,
        "max_wall_seconds": round(max(elapsed_list), 3) if elapsed_list else 0.0,
        "max_python_alloc_mb": round(max((r["peak_py_mb"] for r in cost_rows), default=0.0), 3),
        "process_peak_rss_mb": round(_peak_rss_mb(), 3),
        "per_paper": cost_rows,
    }

    return {
        "stage1": stage1,
        "stage2": stage2,
        "stage3": stage3,
        "stage6": stage6,
        "stage7": stage7,
        "samples": {
            "precision_cells": precision_sample,
            "attachment_disagreements": disagreement_sample,
        },
        "paper_promoted_cache": paper_promoted_cache,
    }


def _strip_grounding_links_in_db(db_path: Path, cfg_ids: set[str]) -> None:
    """Remove parent links for gold configurations from SQLite so index lookup cannot leak."""
    conn = sqlite3.connect(db_path)
    try:
        conn.execute("DELETE FROM link WHERE relation IN ('configuration_of', 'variant_of', 'alias_of', 'family') AND from_id IN (SELECT id FROM record WHERE kind = 'configuration')")
        # Also remove the evaluated configurations themselves from record so name/id echo cannot help.
        cid_list = sorted(cfg_ids)
        for i in range(0, len(cid_list), 500):
            chunk = cid_list[i : i + 500]
            ph = ",".join("?" for _ in chunk)
            for table, col in (("system", "id"), ("record_source", "record_id"), ("link", "from_id"), ("link", "to_id"), ("record", "id")):
                conn.execute(f"DELETE FROM {table} WHERE {col} IN ({ph})", chunk)
        conn.commit()
    finally:
        conn.close()


def _score_ground_promoted_batch(
    cases: list[dict[str, Any]],
    index: kb_pp.KnowledgeBaseIndex,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    batch_inputs = [c["stripped_record"] for c in cases]
    # Deduplicate by id when evaluating curation rows sharing one config_id, then project back cleanly.
    unique_by_id: dict[str, dict[str, Any]] = {}
    for c in cases:
        unique_by_id[c["stripped_record"]["id"]] = c["stripped_record"]
    res = kb_pp.ground_promoted_batch(list(unique_by_id.values()), index)
    config_to_root = res["config_to_root"]

    correct = 0
    wrong = 0
    abstained = 0
    wrong_cases: list[dict[str, Any]] = []
    for c in cases:
        cid = c["stripped_record"]["id"]
        pred = config_to_root.get(cid)
        if not pred:
            abstained += 1
        elif pred == c["gold_root_id"] or pred == c["gold_parent_id"]:
            correct += 1
        else:
            wrong += 1
            wrong_cases.append({
                "implementation": "ground_promoted_batch",
                "dataset": c["dataset"],
                "case_id": c["case_id"],
                "reported_name": c["reported_name"],
                "gold_root_id": c["gold_root_id"],
                "gold_root_name": c["gold_root_name"],
                "predicted_parent_id": pred,
            })

    total = len(cases)
    decisions = correct + wrong
    summary = {
        "total": total,
        "correct_parent": correct,
        "wrong_parent": wrong,
        "abstained": abstained,
        "decisions": decisions,
        "accuracy_among_decisions": round(correct / decisions, 4) if decisions else 0.0,
        "abstention_rate": round(abstained / total, 4) if total else 0.0,
    }
    return summary, wrong_cases


def _score_verifier_name_rule(
    cases: list[dict[str, Any]],
    records_by_id: dict[str, dict[str, Any]],
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    alias_cache: dict[str, list[str]] = {}
    matched = 0
    rejected = 0
    mismatches: list[dict[str, Any]] = []
    for c in cases:
        parent_id = c["gold_root_id"]
        if parent_id not in alias_cache:
            prec = records_by_id.get(parent_id)
            alias_cache[parent_id] = kb_verify._collect_parent_aliases(prec, records_by_id) if prec else []
        ok = kb_verify._reported_name_matches_parent(c["reported_name"], alias_cache[parent_id])
        if ok:
            matched += 1
        else:
            rejected += 1
            if len(mismatches) < 200:
                mismatches.append({
                    "implementation": "verify_reported_name_rule",
                    "dataset": c["dataset"],
                    "case_id": c["case_id"],
                    "reported_name": c["reported_name"],
                    "gold_root_id": parent_id,
                    "gold_root_name": c["gold_root_name"],
                    "aliases_sample": alias_cache[parent_id][:5],
                })
    total = len(cases)
    return {
        "total": total,
        "matched": matched,
        "rejected": rejected,
        "pass_rate": round(matched / total, 4) if total else 0.0,
    }, mismatches


def run_stage4_grounding(
    *,
    root: Path,
    base_db_path: Path,
    snapshot: StoreSnapshot,
    scratch_dir: Path,
) -> dict[str, Any]:
    """Evaluate all grounding implementations on non-circular pre-PR554 and curation gold."""
    gold = build_stage4_gold(root, snapshot)
    pre_cases = gold["pre554_configurations"]
    cur_cases = gold["curation_grounding"]

    all_cfg_ids = {c["stripped_record"]["id"] for c in pre_cases} | {c["stripped_record"]["id"] for c in cur_cases}
    stage4_db = scratch_dir / "stage4_kb.sqlite"
    stage4_db.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(base_db_path, stage4_db)
    _strip_grounding_links_in_db(stage4_db, all_cfg_ids)

    conn = sqlite3.connect(stage4_db)
    try:
        index = kb_pp.KnowledgeBaseIndex(conn, "__stage4_grounding_eval__")
        gp_pre, wrong_pre = _score_ground_promoted_batch(pre_cases, index)
        gp_cur, wrong_cur = _score_ground_promoted_batch(cur_cases, index)
    finally:
        conn.close()
        if stage4_db.exists():
            stage4_db.unlink()

    vr_pre, vmis_pre = _score_verifier_name_rule(pre_cases, snapshot.records_by_id)
    vr_cur, vmis_cur = _score_verifier_name_rule(cur_cases, snapshot.records_by_id)

    return {
        "stage4": {
            "implementations": {
                "ground_promoted_batch": {
                    "present": True,
                    "pre554_configurations": gp_pre,
                    "curation_grounding": gp_cur,
                },
                "kb_ground_py": {
                    "present": (root / "kb/ground.py").exists(),
                },
                "verify_name_rule": {
                    "present": True,
                    "pre554_configurations": vr_pre,
                    "curation_grounding": vr_cur,
                },
            },
            "exclusions": {
                "pre554_configurations": gold["pre554_exclusions"],
                "curation_grounding": gold["curation_exclusions"],
            },
            "wrong_parent_total": len(wrong_pre) + len(wrong_cur),
        },
        "wrong_parents": wrong_pre + wrong_cur,
        "verifier_rejections_sample": vmis_pre + vmis_cur,
    }


def _run_discrepancies_with_records(
    *,
    root: Path,
    work_dir: Path,
    db_path: Path,
    records: list[dict[str, Any]],
    paper_source_ids: set[str],
    directions: dict[str, str],
    rules: dict[str, Any],
) -> list[dict[str, Any]]:
    tmp_db = db_path.parent / "disc_tmp.sqlite"
    shutil.copyfile(db_path, tmp_db)
    prev_cwd = Path.cwd()
    inserted_ids = {r["id"] for r in records if r.get("id")}
    try:
        os.chdir(work_dir)
        conn = sqlite3.connect(tmp_db)
        try:
            kb_promote.insert_records_into_db(conn, work_dir, records, paper_source_ids=paper_source_ids)
            derived = kb_disc.derive(kb_disc.Graph(conn), directions, rules)
        finally:
            conn.close()
    finally:
        os.chdir(prev_cwd)
        if tmp_db.exists():
            tmp_db.unlink()

    hits: list[dict[str, Any]] = []
    for item in derived.report:
        parties = set(item.get("party_sources") or [])
        p_results = set(item.get("party_results") or [])
        if (parties & paper_source_ids) or (p_results & inserted_ids):
            hits.append({
                "check": "discrepancies",
                "rule": item.get("rule") or "discrepancy",
                "severity": item.get("severity") or "medium",
                "subject": item.get("id") or "",
                "summary": item.get("summary") or item.get("label") or "",
                "record_ids": sorted(p_results & inserted_ids),
            })
    return hits


def _run_ts_checks_batch(
    *,
    root: Path,
    scenarios: list[dict[str, Any]],
    scratch_dir: Path,
) -> dict[str, list[dict[str, Any]]] | None:
    tsx_bin = root / "node_modules/.bin/tsx"
    if not tsx_bin.is_file() or not scenarios:
        return None
    ts_script = scratch_dir / "_run_c14_c16.ts"
    req_path = scratch_dir / "_c14_c16_req.json"
    out_path = scratch_dir / "_c14_c16_out.json"
    ts_script.write_text(TS_CHECKS_RUNNER, encoding="utf-8")
    req_path.write_text(
        json.dumps({"root": str(root), "out_path": str(out_path), "scenarios": scenarios}, ensure_ascii=False),
        encoding="utf-8",
    )
    proc = subprocess.run(
        [str(tsx_bin), str(ts_script), str(req_path)],
        cwd=str(root),
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0 or not out_path.exists():
        return None
    raw_out = json.loads(out_path.read_text(encoding="utf-8"))
    # Filter findings to those touching an injected record or study source
    filtered: dict[str, list[dict[str, Any]]] = {}
    for sc in scenarios:
        name = sc["name"]
        target_ids = {r["id"] for r in sc["add_records"] if r.get("id")} | set(sc.get("paper_source_ids") or [])
        hits = []
        for f in raw_out.get(name, []):
            subj = str(f.get("subject") or "")
            det = str(f.get("detail") or "")
            if any(tid in subj or tid in det for tid in target_ids):
                hits.append({
                    "check": f.get("check"),
                    "rule": f.get("rule"),
                    "severity": "medium",
                    "subject": subj,
                    "summary": det,
                })
        filtered[name] = hits
    return filtered


def _find_clean_test_papers(
    paper_promoted_cache: dict[str, dict[str, Any]],
    known: dict[str, Any],
    snapshot: StoreSnapshot,
) -> list[str]:
    """Exclude papers/DOIs involved in known findings or concerns from clean test fault injection."""
    dirty_sources: set[str] = set()
    for bucket in ("discrepancy_review_cases", "alphagenome_off_by_one", "bergquist_copy_of_pejaver", "evidence_concerns", "massspecgym_design_set"):
        for item in known[bucket]:
            for sid in item.get("all_source_ids") or ([item["source_id"]] if item.get("source_id") else []):
                dirty_sources.add(sid)
    dirty_studies = snapshot.study_companion_sources(dirty_sources)
    clean = [sid for sid in sorted(paper_promoted_cache) if sid not in dirty_studies]
    if not clean:
        # Fallback to any non-concern, non-MSG test paper with promoted cells if all had sibling links.
        clean = [sid for sid in sorted(paper_promoted_cache) if sid not in dirty_sources]
    return clean


def _find_store_donors(index: kb_pp.KnowledgeBaseIndex) -> dict[str, Any]:
    """Identify real canonical store records for realistic fault injection into promoted batches."""
    import search as kb_search

    def _unique_root_name(root_id: str) -> str | None:
        rec = index.records.get(root_id) or {}
        name = str(rec.get("name") or "").strip()
        if not name:
            return None
        sq = kb_search.squash(name)
        return name if len(index.root_by_squash.get(sq, set())) == 1 else None

    def _unique_ds_name(ds_id: str) -> str | None:
        rec = index.records.get(ds_id) or {}
        name = str(rec.get("name") or "").strip()
        if not name:
            return None
        sq = kb_search.squash(name)
        return name if len(index.dataset_by_squash.get(sq, set())) == 1 else None

    # 1. Dataset with extractable N in [5, 10000] for GRIM
    grim_ds: tuple[str, int] | None = None
    for rid, rec in sorted(index.records.items()):
        if rec.get("kind") != "dataset":
            continue
        n = kb_pp._extract_sample_size(rec.get("extra") or {})
        if n is not None and 20 <= n <= 500:
            name = _unique_ds_name(rid)
            if name:
                grim_ds = (name, int(n))
                break

    # 2. Store evaluation/study with >=3 fresh observations on the same (study, dataset, metric) for copied-table
    by_study_ds_metric: dict[tuple[str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for e in index.other_obs:
        if not e.get("is_concerned") and e.get("root_id") and e.get("dataset_canon") and e.get("metric"):
            if _unique_root_name(e["root_id"]) and _unique_ds_name(e["dataset_canon"]):
                by_study_ds_metric[(e["study_id"], e["dataset_canon"], e["metric"])].append(e)
    copied_rows: list[dict[str, Any]] = []
    for _k, rows in sorted(by_study_ds_metric.items()):
        uniq_roots = {}
        for r in rows:
            uniq_roots.setdefault(r["root_id"], r)
        if len(uniq_roots) >= 3:
            copied_rows = list(uniq_roots.values())[:3]
            break

    # 3. Concerned/disputed row in store for stale-or-concerned-compilation
    concerned_row = next(
        (
            e
            for e in index.other_obs
            if e.get("is_concerned")
            and e.get("root_id")
            and e.get("dataset_canon")
            and _unique_root_name(e["root_id"])
            and _unique_ds_name(e["dataset_canon"])
        ),
        None,
    )

    # 4. Two studies agreeing on ordering of (ra, rb) across >=2 comparisons each
    reorder_donor: dict[str, Any] | None = None
    by_root_ds_m = collections.defaultdict(list)
    for e in index.other_obs:
        if e.get("root_id") and e.get("dataset_canon") and not e.get("is_concerned"):
            if _unique_ds_name(e["dataset_canon"]):
                by_root_ds_m[(e["study_id"], e["dataset_canon"], e["metric"], kb_pp._norm_unit(e["unit"]))].append(e)

    pair_study_wins: dict[tuple[str, str], dict[str, list[tuple[str, str, dict[str, Any], dict[str, Any]]]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    for (st, dsc, met, u), rows in sorted(by_root_ds_m.items()):
        by_r = {r["root_id"]: r for r in rows}
        rids = sorted(by_r)
        for i in range(len(rids)):
            for j in range(i + 1, len(rids)):
                ra, rb = rids[i], rids[j]
                ea, eb = by_r[ra], by_r[rb]
                if abs(ea["value"] - eb["value"]) <= 0.01:
                    continue
                hb = ea.get("direction") != "lower"
                winner = ra if ((ea["value"] > eb["value"]) if hb else (ea["value"] < eb["value"])) else rb
                pair_study_wins[(ra, rb)][st].append((winner, dsc, ea, eb))
    for (ra, rb), st_map in sorted(pair_study_wins.items()):
        ra_name = _unique_root_name(ra)
        rb_name = _unique_root_name(rb)
        if not ra_name or not rb_name:
            continue
        agree_studies = []
        for st, comps in sorted(st_map.items()):
            if len(comps) >= 2 and len({c[0] for c in comps}) == 1:
                agree_studies.append((st, comps))
        if len(agree_studies) >= 2 and len({c[0] for _, comps in agree_studies[:2] for c in comps}) == 1:
            comps = agree_studies[0][1][:2]
            reorder_donor = {
                "ra": ra,
                "rb": rb,
                "ra_name": ra_name,
                "rb_name": rb_name,
                "winner": comps[0][0],
                "comps": comps,
            }
            break

    # 5. Value-drift donor row with clear numeric scale
    drift_donor = next(
        (
            e
            for e in index.other_obs
            if not e.get("is_concerned")
            and e.get("root_id")
            and e.get("dataset_canon")
            and 0.15 <= abs(e["value"]) <= 0.70
            and _unique_root_name(e["root_id"])
            and _unique_ds_name(e["dataset_canon"])
        ),
        None,
    )

    return {
        "grim_ds": grim_ds,
        "copied_rows": copied_rows,
        "concerned_row": concerned_row,
        "reorder_donor": reorder_donor,
        "drift_donor": drift_donor,
    }


def _inject_fault(
    fault_key: str,
    base_batch: list[dict[str, Any]],
    index: kb_pp.KnowledgeBaseIndex,
    donors: dict[str, Any],
    rng: random.Random,
) -> list[dict[str, Any]] | None:
    """Create a mutated copy of a promoted batch with one named fault injected."""
    batch = copy.deepcopy(base_batch)
    results = [r for r in batch if r.get("kind") == "result"]
    evals = {r["id"]: r for r in batch if r.get("kind") == "evaluation"}
    configs = {r["id"]: r for r in batch if r.get("kind") == "configuration"}
    datasets = {r["id"]: r for r in batch if r.get("kind") in ("dataset", "dataset_subset")}
    if not results:
        return None
    src_ids = list(results[0].get("source_ids") or ["bench-injected-src"])

    if fault_key == "point_outside_ci":
        r = rng.choice(results)
        attrs = r.setdefault("attributes", {})
        attrs["metric"] = attrs.get("metric") or "auroc"
        attrs["unit"] = "fraction"
        attrs["uncertainty"] = {"type": "ci95", "low": 0.41, "high": 0.51}
        attrs["numeric_value"] = "0.86"
        attrs["printed_value"] = "0.860 [0.410, 0.510]"
        return batch

    if fault_key == "domain_bounds":
        r = rng.choice(results)
        attrs = r.setdefault("attributes", {})
        attrs["metric"] = "auroc"
        attrs["unit"] = "fraction"
        attrs.pop("uncertainty", None)
        attrs["numeric_value"] = "1.42"
        attrs["printed_value"] = "1.420"
        return batch

    if fault_key == "topk_inverted":
        ev_id = next(iter(evals), None)
        pr_id = next((l["target_id"] for l in (evals[ev_id].get("links") or []) if l.get("relation") == "assessment"), None) if ev_id else None
        if not ev_id:
            return None
        if not pr_id:
            pr_id = f"protocol-fault-{rng.randint(1000, 9999)}"
            batch.append({"id": pr_id, "kind": "protocol", "name": "Top-k retrieval", "source_ids": src_ids, "links": [], "attributes": {"promoted_by": "kb/promote.py"}})
            evals[ev_id].setdefault("links", []).append({"relation": "assessment", "target_id": pr_id})
        evals[ev_id].setdefault("attributes", {}).pop("origin", None)
        r1 = copy.deepcopy(results[0])
        r1["id"] = f"{r1['id']}-topk1"
        r1["links"] = [{"relation": "evaluation", "target_id": ev_id}]
        r1["attributes"] = {"metric": "top-1-recall", "metric_direction": "higher", "unit": "fraction", "numeric_value": "0.910", "printed_value": "0.910", "promoted_by": "kb/promote.py"}
        r2 = copy.deepcopy(r1)
        r2["id"] = f"{results[0]['id']}-topk5"
        r2["attributes"] = {"metric": "top-5-recall", "metric_direction": "higher", "unit": "fraction", "numeric_value": "0.380", "printed_value": "0.380", "promoted_by": "kb/promote.py"}
        batch.extend([r1, r2])
        return batch

    if fault_key == "grim_impossibility":
        if not donors.get("grim_ds"):
            return None
        ds_name, n_val = donors["grim_ds"]
        # Pick an impossible 3-significant-digit percentage (xx.1% for N without factor 1000)
        bad_pct = None
        for cand_p in (31.9, 43.7, 61.3, 17.9):
            prop = cand_p / 100.0
            if abs((round(prop * n_val) / n_val) - prop) > 0.0006:
                bad_pct = cand_p
                break
        if bad_pct is None:
            return None
        r = rng.choice(results)
        ev_id = next((l["target_id"] for l in (r.get("links") or []) if l.get("relation") == "evaluation"), None)
        ev = evals.get(ev_id)
        if not ev:
            return None
        ds_id = next((l["target_id"] for l in (ev.get("links") or []) if l.get("relation") == "data"), None)
        if ds_id and ds_id in datasets:
            datasets[ds_id]["name"] = ds_name
        else:
            new_ds_id = f"dataset-subset-grim-{rng.randint(1000, 9999)}"
            batch.append({"id": new_ds_id, "kind": "dataset_subset", "name": ds_name, "source_ids": src_ids, "links": [], "attributes": {"promoted_by": "kb/promote.py"}})
            ev.setdefault("links", []).append({"relation": "data", "target_id": new_ds_id})
        r["attributes"].update({"metric": "accuracy", "unit": "percent", "numeric_value": str(bad_pct), "printed_value": f"{bad_pct:.1f}"})
        return batch

    if fault_key == "copied_table":
        rows = donors.get("copied_rows") or []
        if len(rows) < 3:
            return None
        ds_rec = index.records.get(rows[0]["dataset_canon"]) or {}
        ds_id = f"ds-copied-{rng.randint(1000, 9999)}"
        batch.append({"id": ds_id, "kind": "dataset_subset", "name": ds_rec.get("name") or rows[0]["dataset_canon"], "source_ids": src_ids, "links": [], "attributes": {"promoted_by": "kb/promote.py"}})
        for idx_i, ext in enumerate(rows):
            root_rec = index.records.get(ext["root_id"]) or {}
            cfg_id = f"cfg-copied-{idx_i}-{rng.randint(1000, 9999)}"
            ev_id = f"ev-copied-{idx_i}-{rng.randint(1000, 9999)}"
            res_id = f"res-copied-{idx_i}-{rng.randint(1000, 9999)}"
            batch.append({"id": cfg_id, "kind": "configuration", "name": root_rec.get("name") or ext["root_id"], "source_ids": src_ids, "links": [], "attributes": {"reported_name": root_rec.get("name") or ext["root_id"], "promoted_by": "kb/promote.py"}})
            batch.append({"id": ev_id, "kind": "evaluation", "name": f"Copied eval {idx_i}", "source_ids": src_ids, "links": [{"relation": "system", "target_id": cfg_id}, {"relation": "data", "target_id": ds_id}], "attributes": {"promoted_by": "kb/promote.py", "source_locator": f"Table 99, row '{idx_i}'"}})
            batch.append({"id": res_id, "kind": "result", "name": f"Copied result {idx_i}", "source_ids": src_ids, "links": [{"relation": "evaluation", "target_id": ev_id}], "attributes": {"metric": ext["metric"], "metric_direction": ext.get("direction") or "higher", "unit": ext["unit"], "numeric_value": str(ext["value"]), "printed_value": str(ext["value"]), "promoted_by": "kb/promote.py", "source_locator": f"Table 99, row '{idx_i}', col '{ext['metric']}'"}})
        return batch

    if fault_key == "copied_disputed_row":
        ext = donors.get("concerned_row")
        if not ext:
            return None
        root_rec = index.records.get(ext["root_id"]) or {}
        ds_rec = index.records.get(ext["dataset_canon"]) or {}
        cfg_id = f"cfg-disp-{rng.randint(1000, 9999)}"
        ds_id = f"ds-disp-{rng.randint(1000, 9999)}"
        ev_id = f"ev-disp-{rng.randint(1000, 9999)}"
        res_id = f"res-disp-{rng.randint(1000, 9999)}"
        batch.extend([
            {"id": cfg_id, "kind": "configuration", "name": root_rec.get("name") or ext["root_id"], "source_ids": src_ids, "links": [], "attributes": {"reported_name": root_rec.get("name") or ext["root_id"], "promoted_by": "kb/promote.py"}},
            {"id": ds_id, "kind": "dataset_subset", "name": ds_rec.get("name") or ext["dataset_canon"], "source_ids": src_ids, "links": [], "attributes": {"promoted_by": "kb/promote.py"}},
            {"id": ev_id, "kind": "evaluation", "name": "Copied disputed eval", "source_ids": src_ids, "links": [{"relation": "system", "target_id": cfg_id}, {"relation": "data", "target_id": ds_id}], "attributes": {"origin": "paper_compilation", "promoted_by": "kb/promote.py"}},
            {"id": res_id, "kind": "result", "name": "Copied disputed res", "source_ids": src_ids, "links": [{"relation": "evaluation", "target_id": ev_id}], "attributes": {"metric": ext["metric"], "metric_direction": ext.get("direction") or "higher", "unit": ext["unit"], "numeric_value": str(ext["value"]), "printed_value": str(ext["value"]), "promoted_by": "kb/promote.py"}},
        ])
        return batch

    if fault_key == "system_reordering":
        donor = donors.get("reorder_donor")
        if not donor:
            return None
        # Avoid max-pooling collision if base_batch already evaluates ra or rb on the same slices.
        donor_names = {donor["ra_name"].lower(), donor["rb_name"].lower()}
        colliding_cfgs = {
            cid for cid, c in configs.items()
            if str((c.get("attributes") or {}).get("reported_name") or c.get("name") or "").lower() in donor_names
        }
        if colliding_cfgs:
            colliding_evs = {
                eid for eid, ev in evals.items()
                if any(l.get("relation") == "system" and l.get("target_id") in colliding_cfgs for l in (ev.get("links") or []))
            }
            batch = [
                rec for rec in batch
                if not (rec.get("kind") == "result" and any(l.get("target_id") in colliding_evs for l in (rec.get("links") or [])))
            ]
        cfg_a = f"cfg-reord-a-{rng.randint(1000, 9999)}"
        cfg_b = f"cfg-reord-b-{rng.randint(1000, 9999)}"
        batch.extend([
            {"id": cfg_a, "kind": "configuration", "name": donor["ra_name"], "source_ids": src_ids, "links": [], "attributes": {"reported_name": donor["ra_name"], "promoted_by": "kb/promote.py"}},
            {"id": cfg_b, "kind": "configuration", "name": donor["rb_name"], "source_ids": src_ids, "links": [], "attributes": {"reported_name": donor["rb_name"], "promoted_by": "kb/promote.py"}},
        ])
        # Emit swapped values across the two datasets
        for idx_i, (_w, dsc, ea, eb) in enumerate(donor["comps"]):
            ds_rec = index.records.get(dsc) or {}
            ds_id = f"ds-reord-{idx_i}-{rng.randint(1000, 9999)}"
            batch.append({"id": ds_id, "kind": "dataset_subset", "name": ds_rec.get("name") or dsc, "source_ids": src_ids, "links": [], "attributes": {"promoted_by": "kb/promote.py"}})
            # Flip values between A and B so winner reverses
            for cfg_id, flipped_from in ((cfg_a, eb), (cfg_b, ea)):
                ev_id = f"ev-reord-{idx_i}-{cfg_id}"
                res_id = f"res-reord-{idx_i}-{cfg_id}"
                batch.append({"id": ev_id, "kind": "evaluation", "name": "Reordered eval", "source_ids": src_ids, "links": [{"relation": "system", "target_id": cfg_id}, {"relation": "data", "target_id": ds_id}], "attributes": {"split": flipped_from.get("split") or "", "promoted_by": "kb/promote.py"}})
                batch.append({"id": res_id, "kind": "result", "name": "Reordered result", "source_ids": src_ids, "links": [{"relation": "evaluation", "target_id": ev_id}], "attributes": {"metric": flipped_from["metric"], "metric_direction": flipped_from.get("direction") or "higher", "unit": flipped_from["unit"], "numeric_value": str(flipped_from["value"]), "printed_value": str(flipped_from["value"]), "promoted_by": "kb/promote.py"}})
        return batch

    if fault_key == "value_drift_30pct":
        ext = donors.get("drift_donor")
        if not ext:
            return None
        root_rec = index.records.get(ext["root_id"]) or {}
        ds_rec = index.records.get(ext["dataset_canon"]) or {}
        new_val = round(float(ext["value"]) * 1.30, 4)
        cfg_id = f"cfg-drift-{rng.randint(1000, 9999)}"
        ds_id = f"ds-drift-{rng.randint(1000, 9999)}"
        ev_id = f"ev-drift-{rng.randint(1000, 9999)}"
        res_id = f"res-drift-{rng.randint(1000, 9999)}"
        batch.extend([
            {"id": cfg_id, "kind": "configuration", "name": root_rec["name"], "source_ids": src_ids, "links": [], "attributes": {"reported_name": root_rec["name"], "promoted_by": "kb/promote.py"}},
            {"id": ds_id, "kind": "dataset_subset", "name": ds_rec["name"], "source_ids": src_ids, "links": [], "attributes": {"promoted_by": "kb/promote.py"}},
            {"id": ev_id, "kind": "evaluation", "name": "Value drift eval", "source_ids": src_ids, "links": [{"relation": "system", "target_id": cfg_id}, {"relation": "data", "target_id": ds_id}], "attributes": {"split": ext.get("split") or "", "promoted_by": "kb/promote.py"}},
            {"id": res_id, "kind": "result", "name": "Value drift result", "source_ids": src_ids, "links": [{"relation": "evaluation", "target_id": ev_id}], "attributes": {"metric": ext["metric"], "metric_direction": ext.get("direction") or "higher", "unit": ext["unit"], "numeric_value": str(new_val), "printed_value": str(new_val), "promoted_by": "kb/promote.py"}},
        ])
        return batch

    return None


def run_stage5_quality_checks(
    *,
    root: Path,
    base_db_path: Path,
    snapshot: StoreSnapshot,
    paper_promoted_cache: dict[str, dict[str, Any]],
    scratch_dir: Path,
) -> dict[str, Any]:
    """Run Stage 5 quality check evaluations (known findings, MassSpecGym row, seeded faults, false alarms)."""
    known = build_stage5_known_findings(root, snapshot)
    objs_by_sha, _ = load_archive_index(root)
    directions = kb_disc.default_directions(root / "data/vocab/metric.ttl")
    disc_rules = kb_disc.load_rules(root)

    # Deduplicate Known-Finding pipeline runs by (source_id, archive_key) to avoid running identical inputs twice.
    kf_items: list[dict[str, Any]] = []
    for bucket in ("discrepancy_review_cases", "alphagenome_off_by_one", "bergquist_copy_of_pejaver", "evidence_concerns", "massspecgym_design_set"):
        kf_items.extend(known[bucket])

    kf_run_cache: dict[tuple[str, str], dict[str, Any]] = {}
    ts_scenarios: list[dict[str, Any]] = []

    for item in kf_items:
        sid = item.get("source_id")
        akey = item.get("archive_key")
        if not sid or not akey:
            continue
        cache_k = (sid, akey)
        if cache_k in kf_run_cache:
            continue
        raw_bytes = read_archive_bytes(akey, root)
        if raw_bytes is None:
            kf_run_cache[cache_k] = {"status": "cache_missing", "checks_raised": [], "qc_findings": [], "disc_hits": []}
            continue

        obj_meta = objs_by_sha.get(akey, {"sha256": akey, "media_type": "", "origin": ""})
        run_dir = scratch_dir / "kf" / f"{sid}_{akey[:10]}"
        strip_set = set(item.get("all_source_ids") or [sid])
        # Note: when running Bergquist copy of Pejaver, strip ONLY Bergquist (not Pejaver)
        if item["category"] == "bergquist_copy_of_pejaver":
            strip_set = {sid}
        res = _run_paper_pipeline_isolated(
            root=root,
            base_db_path=base_db_path,
            snapshot=snapshot,
            source_id=sid,
            archive_key=akey,
            raw_bytes=raw_bytes,
            obj_meta=obj_meta,
            run_dir=run_dir,
            strip_sources=strip_set,
        )
        qc_findings = res["receipt"]["qc_findings"]
        kept = int(res["receipt"]["promote"]["kept_cells"])
        disc_hits: list[dict[str, Any]] = []
        paper_src_ids = {s["id"] for s in res["ingest_sources"] if s.get("id")} | strip_set
        if kept > 0:
            full_recs = list(res["linked_records"]) + list(res["ingest_sources"])
            disc_hits = _run_discrepancies_with_records(
                root=root,
                work_dir=res["work_dir"],
                db_path=res["db_path"],
                records=full_recs,
                paper_source_ids=paper_src_ids,
                directions=directions,
                rules=disc_rules,
            )
            ts_scenarios.append({
                "name": f"kf::{sid}::{akey}",
                "remove_ids": sorted(res["removed_ids"]),
                "add_records": full_recs,
                "paper_source_ids": sorted(paper_src_ids),
            })
        shutil.rmtree(run_dir, ignore_errors=True)
        kf_run_cache[cache_k] = {
            "status": "evaluated",
            "tables": int(res["receipt"]["ingest"]["tables"]),
            "candidates": int(res["receipt"]["ingest"]["candidate_cells"]),
            "kept_cells": kept,
            "qc_findings": qc_findings,
            "disc_hits": disc_hits,
        }

    # Unmodified clean test papers baseline & seeded fault injection
    clean_test_sids = _find_clean_test_papers(paper_promoted_cache, known, snapshot)
    rng = random.Random(SEED)

    base_conn = sqlite3.connect(base_db_path)
    try:
        global_index = kb_pp.KnowledgeBaseIndex(base_conn, "__stage5_donors__")
        donors = _find_store_donors(global_index)
    finally:
        base_conn.close()

    unmodified_flags_pool: list[dict[str, Any]] = []
    unmodified_counts_by_rule: collections.Counter[str] = collections.Counter()
    seeded_results_by_fault: dict[str, dict[str, Any]] = {
        fk: {"description": fdesc, "expected_checks": list(exp), "injected": 0, "raised_expected": 0, "raised_any_non_info": 0, "by_check": collections.Counter()}
        for fk, fdesc, exp in SEEDED_FAULT_DEFS
    }
    seeded_ts_meta: dict[str, tuple[str, tuple[str, ...]]] = {}

    # Also register unmodified clean test papers for TS C14-C16
    for sid in clean_test_sids:
        entry = paper_promoted_cache[sid]
        full_recs = list(entry["linked_records"]) + list(entry["ingest_sources"])
        ts_scenarios.append({
            "name": f"clean::{sid}",
            "remove_ids": sorted(entry["removed_ids"]),
            "add_records": full_recs,
            "paper_source_ids": [sid] + [s["id"] for s in entry["ingest_sources"] if s.get("id")],
        })
        for f in entry["qc_findings"]:
            rule = f["rule"]
            unmodified_counts_by_rule[rule] += 1
            unmodified_flags_pool.append({
                "source_id": sid,
                "check": rule,
                "severity": f.get("severity"),
                "summary": f.get("summary"),
                "record_ids": f.get("record_ids", []),
            })
        clean_disc = _run_discrepancies_with_records(
            root=root,
            work_dir=entry["work_dir"],
            db_path=entry["db_path"],
            records=full_recs,
            paper_source_ids=set([sid] + [s["id"] for s in entry["ingest_sources"] if s.get("id")]),
            directions=directions,
            rules=disc_rules,
        )
        for d in clean_disc:
            unmodified_counts_by_rule[f"discrepancies:{d['rule']}"] += 1
            unmodified_flags_pool.append({
                "source_id": sid,
                "check": f"discrepancies:{d['rule']}",
                "severity": d.get("severity"),
                "summary": d.get("summary"),
                "record_ids": d.get("record_ids", []),
            })

        # Inject each of the 8 faults one at a time into this clean test paper's promoted batch
        p_conn = sqlite3.connect(entry["db_path"])
        try:
            p_index = kb_pp.KnowledgeBaseIndex(p_conn, entry["paper"]["source_id"])
            for fk, _fdesc, exp_checks in SEEDED_FAULT_DEFS:
                mutated_batch = _inject_fault(fk, entry["batch_records"], p_index, donors, rng)
                if mutated_batch is None:
                    continue
                seeded_results_by_fault[fk]["injected"] += 1
                grounded = kb_pp.ground_promoted_batch(mutated_batch, p_index)
                qcf = kb_pp.run_paper_qc(grounded, p_index)
                p_src_ids = {sid} | {s["id"] for s in entry["ingest_sources"] if s.get("id")}
                disc_h = _run_discrepancies_with_records(
                    root=root,
                    work_dir=entry["work_dir"],
                    db_path=entry["db_path"],
                    records=list(grounded["linked_records"]) + list(entry["ingest_sources"]),
                    paper_source_ids=p_src_ids,
                    directions=directions,
                    rules=disc_rules,
                )
                raised_rules = {f["rule"] for f in qcf}
                non_info_rules = {f["rule"] for f in qcf if f.get("severity") in ("high", "medium")}
                if disc_h:
                    raised_rules.add("discrepancies")
                    non_info_rules.add("discrepancies")
                for rr in raised_rules:
                    seeded_results_by_fault[fk]["by_check"][rr] += 1

                # Stash TS check request; finalize raised_expected after TS batch runs if available
                sc_name = f"fault::{sid}::{fk}"
                seeded_ts_meta[sc_name] = (fk, exp_checks)
                ts_scenarios.append({
                    "name": sc_name,
                    "remove_ids": sorted(entry["removed_ids"]),
                    "add_records": list(grounded["linked_records"]) + list(entry["ingest_sources"]),
                    "paper_source_ids": sorted(p_src_ids),
                    "_raised_rules": sorted(raised_rules),
                    "_non_info_rules": sorted(non_info_rules),
                })
        finally:
            p_conn.close()

    # Clean up remaining cached run1 workspaces for clean test papers
    for entry in paper_promoted_cache.values():
        shutil.rmtree(entry["work_dir"].parent, ignore_errors=True)

    # Execute TS checks (C14-C16) in one batch subprocess if node_modules/.bin/tsx exists
    ts_payload_scenarios = [
        {k: v for k, v in s.items() if not k.startswith("_")} for s in ts_scenarios
    ]
    ts_hits_by_name = _run_ts_checks_batch(root=root, scenarios=ts_payload_scenarios, scratch_dir=scratch_dir)
    ts_available = ts_hits_by_name is not None

    # Merge TS C14-C16 findings into Known findings, Unmodified false alarms, and Seeded faults
    if ts_hits_by_name:
        for (sid, akey), res_entry in kf_run_cache.items():
            ts_h = ts_hits_by_name.get(f"kf::{sid}::{akey}", [])
            res_entry["ts_hits"] = ts_h
        for sid in clean_test_sids:
            for th in ts_hits_by_name.get(f"clean::{sid}", []):
                cname = str(th.get("check") or "C14-C16")
                unmodified_counts_by_rule[cname] += 1
                unmodified_flags_pool.append({
                    "source_id": sid,
                    "check": cname,
                    "severity": th.get("severity"),
                    "summary": th.get("summary"),
                    "record_ids": [th.get("subject")] if th.get("subject") else [],
                })
    for sc in ts_scenarios:
        if not sc["name"].startswith("fault::"):
            continue
        fk, exp_checks = seeded_ts_meta[sc["name"]]
        raised_rules = set(sc.get("_raised_rules") or [])
        non_info_rules = set(sc.get("_non_info_rules") or [])
        if ts_hits_by_name:
            for th in ts_hits_by_name.get(sc["name"], []):
                chk = str(th.get("check") or "")
                if chk:
                    raised_rules.add(chk)
                    non_info_rules.add(chk)
                    seeded_results_by_fault[fk]["by_check"][chk] += 1
        if any(e in raised_rules for e in exp_checks):
            seeded_results_by_fault[fk]["raised_expected"] += 1
        if non_info_rules:
            seeded_results_by_fault[fk]["raised_any_non_info"] += 1

    # Summarize Known Findings (excluding MassSpecGym from recall!)
    def evaluate_known_bucket(items: list[dict[str, Any]], *, allow_massspecgym: bool = False) -> dict[str, Any]:
        rows_out: list[dict[str, Any]] = []
        found = 0
        missed = 0
        cache_missing = 0
        miss_reasons: collections.Counter[str] = collections.Counter()
        for it in items:
            if it.get("is_massspecgym") and not allow_massspecgym:
                continue
            sid = it.get("source_id")
            akey = it.get("archive_key")
            run_res = kf_run_cache.get((sid, akey)) if (sid and akey) else None
            if run_res is None:
                missed += 1
                miss_reasons["no_archived_object"] += 1
                rows_out.append({**it, "status": "missed", "miss_reason": "no_archived_object", "checks_raised": []})
                continue
            if run_res["status"] == "cache_missing":
                cache_missing += 1
                rows_out.append({**it, "status": "cache_missing", "miss_reason": "cache_missing", "checks_raised": []})
                continue

            actionable_qc = [f["rule"] for f in run_res.get("qc_findings", []) if f.get("severity") in ("high", "medium")]
            disc_checks = [f"discrepancies:{d['rule']}" for d in run_res.get("disc_hits", [])]
            ts_checks = [f"{t['check']}:{t['rule']}" for t in run_res.get("ts_hits", [])]
            all_raised = sorted(set(actionable_qc + disc_checks + ts_checks))
            if all_raised:
                found += 1
                rows_out.append({**it, "status": "found", "checks_raised": all_raised})
            else:
                missed += 1
                if run_res.get("tables", 0) == 0:
                    mr = "no_table_extracted"
                elif run_res.get("kept_cells", 0) == 0:
                    mr = "zero_promoted_results"
                else:
                    mr = "no_flag_raised"
                miss_reasons[mr] += 1
                rows_out.append({**it, "status": "missed", "miss_reason": mr, "checks_raised": []})

        eval_total = found + missed
        return {
            "total": len(rows_out),
            "evaluated": eval_total,
            "cache_missing": cache_missing,
            "found": found,
            "missed": missed,
            "recall": round(found / eval_total, 4) if eval_total else 0.0,
            "miss_reasons": dict(sorted(miss_reasons.items())),
            "cases": rows_out,
        }

    kf_non_msg_dr = evaluate_known_bucket(known["discrepancy_review_cases"], allow_massspecgym=False)
    kf_alavi = evaluate_known_bucket(known["alphagenome_off_by_one"], allow_massspecgym=False)
    kf_bergquist = evaluate_known_bucket(known["bergquist_copy_of_pejaver"], allow_massspecgym=False)
    kf_concerns = evaluate_known_bucket(known["evidence_concerns"], allow_massspecgym=False)
    kf_msg_row = evaluate_known_bucket(known["massspecgym_design_set"], allow_massspecgym=True)

    recall_found = kf_non_msg_dr["found"] + kf_alavi["found"] + kf_bergquist["found"] + kf_concerns["found"]
    recall_eval = kf_non_msg_dr["evaluated"] + kf_alavi["evaluated"] + kf_bergquist["evaluated"] + kf_concerns["evaluated"]

    # Fixed-seed sample of up to 40 flags on unmodified clean test papers for adjudication
    unmod_sorted = sorted(unmodified_flags_pool, key=lambda x: (x["source_id"], str(x["check"]), str(x["summary"])))
    false_alarm_sample = rng.sample(unmod_sorted, min(40, len(unmod_sorted)))

    seeded_summary: dict[str, Any] = {}
    tot_injected = 0
    tot_raised_expected = 0
    for fk, s in seeded_results_by_fault.items():
        inj = s["injected"]
        rexp = s["raised_expected"]
        tot_injected += inj
        tot_raised_expected += rexp
        seeded_summary[fk] = {
            "description": s["description"],
            "expected_checks": s["expected_checks"],
            "injected": inj,
            "raised_expected": rexp,
            "raised_any_non_info": s["raised_any_non_info"],
            "detection_rate": round(rexp / inj, 4) if inj else 0.0,
            "by_check": dict(sorted(s["by_check"].items())),
        }

    stage5 = {
        "ts_checks_available": ts_available,
        "discrepancy_review_claim_counts_by_outcome": known["discrepancy_review_outcome_counts"],
        "discrepancy_review_latest_counts_by_outcome": known["discrepancy_review_latest_outcome_counts"],
        "known_findings_overall_non_massspecgym": {
            "evaluated": recall_eval,
            "found": recall_found,
            "missed": recall_eval - recall_found,
            "recall": round(recall_found / recall_eval, 4) if recall_eval else 0.0,
        },
        "known_findings_by_category": {
            "discrepancy_review": {k: v for k, v in kf_non_msg_dr.items() if k != "cases"},
            "alphagenome_off_by_one": {k: v for k, v in kf_alavi.items() if k != "cases"},
            "bergquist_copy_of_pejaver": {k: v for k, v in kf_bergquist.items() if k != "cases"},
            "evidence_concerns": {k: v for k, v in kf_concerns.items() if k != "cases"},
        },
        "massspecgym_design_set_row": {k: v for k, v in kf_msg_row.items() if k != "cases"},
        "known_findings_details": {
            "discrepancy_review": kf_non_msg_dr["cases"],
            "alphagenome_off_by_one": kf_alavi["cases"],
            "bergquist_copy_of_pejaver": kf_bergquist["cases"],
            "evidence_concerns": kf_concerns["cases"],
            "massspecgym_design_set": kf_msg_row["cases"],
        },
        "seeded_faults": {
            "clean_test_papers": clean_test_sids,
            "total_injected": tot_injected,
            "total_raised_expected": tot_raised_expected,
            "overall_detection_rate": round(tot_raised_expected / tot_injected, 4) if tot_injected else 0.0,
            "by_fault": seeded_summary,
        },
        "unmodified_test_flags": {
            "clean_test_papers_count": len(clean_test_sids),
            "total_flags": len(unmodified_flags_pool),
            "by_check_or_rule": dict(sorted(unmodified_counts_by_rule.items())),
            "sample_count": len(false_alarm_sample),
        },
    }

    return {
        "stage5": stage5,
        "false_alarm_sample": false_alarm_sample,
    }

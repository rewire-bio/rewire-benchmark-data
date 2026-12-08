"""Benchmark stage evaluators (Stages 1 to 7) for the paper intake pipeline."""
from __future__ import annotations

from contextlib import contextmanager, nullcontext
import collections
import concurrent.futures
import copy
import inspect
import json
import os
from pathlib import Path
import pickle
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

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import (
    IsolatedSqliteConnectionProxy,
    REPO_ROOT,
    StoreSnapshot,
    WRITABLE_DATA_SUBDIRS,
    atomic_write_json,
    cache_root_tag,
    canonical_json_dumps,
    clone_sqlite_to_memory,
    compute_input_hashes,
    detect_fetch_refused,
    hash_files,
    hash_writable_data_tree,
    load_archive_index,
    load_work_dir_source_records,
    materialize_filtered_jsonl_store,
    prepare_paper_workspace,
    python_import_closure,
    read_archive_bytes,
    sha256_bytes,
    sha256_canonical,
    strip_study_from_sqlite,
    touch_cache_entry,
)
from gold import PARENT_RELS, build_stage4_gold, build_stage5_known_findings, is_massspecgym_source

KB_DIR = REPO_ROOT / "kb"
if str(KB_DIR) not in sys.path:
    sys.path.insert(0, str(KB_DIR))

import audit as kb_audit  # noqa: E402
import discrepancies as kb_disc  # noqa: E402
import extract as kb_extract  # noqa: E402
import ground as kb_ground  # noqa: E402
import grounding_rules as kb_gr  # noqa: E402
import ingest as kb_ingest  # noqa: E402
import migrate as kb_migrate  # noqa: E402
import paper_pipeline as kb_pp  # noqa: E402
import promote as kb_promote  # noqa: E402
import queries as kb_queries  # noqa: E402
import verify as kb_verify  # noqa: E402

BENCHMARK_DATE = "2026-12-03"
SEED = 20261203
EMPTY_SHA256 = "e3b0c44298fc1c149afbf4c8996fb92427ae41e4649b934ca495991b7852b855"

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

TS_CHECKS_RUNNER_BODY = r"""
const reqPath = process.argv[2];
const req = JSON.parse(fs.readFileSync(reqPath, "utf8"));
const base = loadInput(req.root || ".");

const checks = [ciAndTopkSanity, undeclaredCompilation, unmarkedControlWinner];
const out: Record<string, unknown[]> = {};

for (const sc of req.scenarios) {
  const remove = new Set(sc.remove_ids || []);
  const add = sc.add_records || [];
  const addIds = new Set(add.map((r: { id: string }) => r.id));
  const recs = base.records.filter((r) => !remove.has(r.id) && !addIds.has(r.id)).concat(add);
  const input = {
    records: recs,
    results: recs.filter((r) => r.kind === "result"),
    sources: recs.filter((r) => r.kind === "source"),
    metrics: base.metrics,
    units: base.units,
  };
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


def _render_ts_checks_runner(root: Path) -> str:
    checks_dir = root.resolve() / "scripts/omics/checks"
    header = "\n".join([
        'import fs from "node:fs";',
        f'import {{ loadInput }} from {json.dumps((checks_dir / "cli").as_posix())};',
        f'import {{ ciAndTopkSanity }} from {json.dumps((checks_dir / "ci_and_topk_sanity").as_posix())};',
        f'import {{ undeclaredCompilation }} from {json.dumps((checks_dir / "undeclared_compilation").as_posix())};',
        f'import {{ unmarkedControlWinner }} from {json.dumps((checks_dir / "unmarked_control_winner").as_posix())};',
    ])
    return header + "\n" + TS_CHECKS_RUNNER_BODY


def _peak_rss_mb() -> float:
    rss = float(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)
    return rss / (1024.0 * 1024.0) if sys.platform == "darwin" else rss / 1024.0


OPEN_ACCESS_TIERS = frozenset({"t0-public", "t1-public-nc"})


def _load_layer_container_map(root: Path) -> dict[str, str]:
    """Map layer_sha256 (and its 12-char prefix) to archive container_path from layers/registry.jsonl."""
    out: dict[str, str] = {}
    reg_path = root / "data/omics/layers/registry.jsonl"
    if not reg_path.is_file():
        return out
    for line in reg_path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        cp = row.get("container_path")
        lsha = row.get("layer_sha256")
        if cp and lsha:
            out[str(lsha)] = str(cp)
            out[str(lsha)[:12]] = str(cp)
    return out


def _is_open_access_source(obj_meta: dict[str, Any], source_rec: dict[str, Any]) -> bool:
    """Return True only when both archive visibility/tier and source licence allow excerpting text."""
    vis = str(obj_meta.get("visibility") or "").lower()
    tier = str(obj_meta.get("archive_tier") or "").lower()
    if vis != "public" or tier not in OPEN_ACCESS_TIERS:
        return False
    attrs = source_rec.get("attributes") or {}
    lic = str(attrs.get("licence") or attrs.get("license") or obj_meta.get("observed_licence") or "").lower()
    if re.search(r"\bnd\b|no[- ]?deriv", lic):
        return False
    for restricted_tok in ("all rights reserved", "no reuse", "publisher copyright"):
        if restricted_tok in lic and "cc-by" not in lic and "creativecommons.org/licenses/by/" not in lic:
            return False
    return True


def _table_tokens_from_locator(locator: str, extra_title: str = "") -> tuple[set[str], set[str]]:
    """Extract normalized table identifiers and sheet names from a locator, caption, or container path."""
    text = f"{locator or ''} {extra_title or ''}".lower()
    table_ids: set[str] = set()
    sheets: set[str] = set()

    def _add_sheet(raw_sheet: str) -> None:
        cleaned = raw_sheet.strip()
        squash = re.sub(r"[^a-z0-9]+", "", cleaned)
        if squash:
            sheets.add(squash)
        m_num = re.search(
            r"(?:supp?(?:lementary)?\s*table|suptable|table|tab)\s*[-_ ]*(s?\d+[a-z]?)",
            cleaned,
            re.I,
        )
        if m_num:
            tok = m_num.group(1).lower()
            table_ids.add(tok)
            if tok.startswith("s"):
                table_ids.add(tok[1:])
        m_sup_s = re.search(r"\bsup+[-_ ]*s(\d+[a-z]?)\b", cleaned, re.I)
        if m_sup_s:
            num = m_sup_s.group(1).lower()
            table_ids.add(f"s{num}")
            table_ids.add(num)

    for m in re.finditer(r"\bsheet\s+['\"]([^'\"]+)['\"]", text):
        _add_sheet(m.group(1))

    # Quoted or bare SHEET!CELL notation (for example "'Suppl Table 3'!K8" or "fig2hi!D7").
    for m in re.finditer(r"'([^']+)'!\$?[a-z]{1,3}\$?\d+", text):
        _add_sheet(m.group(1))
    for m in re.finditer(r"\b([a-z0-9_.-]+)!\$?[a-z]{1,3}\$?\d+", text):
        _add_sheet(m.group(1))

    # Supplementary Table S3 / Table S3 / Extended Data Table 2 / Table 2 / Table_S4.xlsx
    for m in re.finditer(
        r"(?:extended\s+data\s+|supp?(?:lementary|lemental)?\s+)?table[\s_-]*(?:no\.?\s*)?(s?\d+[a-z]?)",
        text,
    ):
        tok = m.group(1).lower()
        prefix = text[max(0, m.start() - 20) : m.start()]
        if ("supp" in prefix or "additional" in prefix) and not tok.startswith("s"):
            table_ids.add(f"s{tok}")
        if tok.startswith("s") and len(tok) > 1:
            table_ids.add(tok[1:])
        table_ids.add(tok)

    # Prefix supplementary table forms such as "S1 Table", "S2 Table", "SuppS2", "SupTable9".
    for m in re.finditer(r"\bs(\d+[a-z]?)\s+table\b", text):
        num = m.group(1).lower()
        table_ids.add(f"s{num}")
        table_ids.add(num)

    for m in re.finditer(r"\bsup(?:p(?:lementary|lemental)?)?[\s_-]*(?:table[\s_-]*)?s?(\d+[a-z]?)\b", text):
        num = m.group(1).lower()
        table_ids.add(f"s{num}")
        table_ids.add(num)

    return table_ids, sheets


def _classify_unparsed_locator(loc: str) -> str:
    low = (loc or "").strip().lower()
    if not low:
        return "empty"
    if "source csv row" in low or ("csv" in low and "row" in low):
        return "figure_csv_row_col"
    if any(tok in low for tok in ("fig.", "fig ", "figure ")) and "table" not in low:
        return "figure_or_panel"
    if any(tok in low for tok in ("results", "section", "abstract", "methods", "discussion", "paragraph")):
        return "section_or_prose"
    return "other"


def _cand_container_path(cand: dict[str, Any], container_by_layer_sha: dict[str, str] | None = None) -> str:
    if not container_by_layer_sha:
        return ""
    lsha = str(cand.get("layer_sha256") or "")
    if lsha and lsha in container_by_layer_sha:
        return container_by_layer_sha[lsha]
    c_loc = str(cand.get("source_locator") or "")
    m = re.search(r"\(layer\s+([0-9a-f]+)\)", c_loc, re.I)
    if m:
        return container_by_layer_sha.get(m.group(1).lower(), "")
    return ""


def _tables_match(
    store_loc: str,
    store_table: str,
    cand: dict[str, Any],
    container_by_layer_sha: dict[str, str] | None = None,
    *,
    paper_single_sheet1: bool = False,
) -> bool:
    s_tabs, s_sheets = _table_tokens_from_locator(f"{store_table} {store_loc}")
    if not s_tabs and not s_sheets:
        return False
    anchor = cand.get("anchor") or {}
    c_loc = cand.get("source_locator") or (cand.get("locator") or {}).get("printed") or ""
    c_container = _cand_container_path(cand, container_by_layer_sha)
    c_title = f"{anchor.get('label') or ''} {anchor.get('caption') or ''} {c_container}"
    c_tabs, c_sheets = _table_tokens_from_locator(c_loc, c_title)

    # Disallow matching different zip/container tables merely because both default to 'Sheet1'.
    non_generic_shared_sheets = (s_sheets & c_sheets) - {"sheet1"}
    if non_generic_shared_sheets:
        return True
    if "sheet1" in (s_sheets & c_sheets):
        if s_tabs and c_tabs:
            if s_tabs & c_tabs:
                return True
            return False
        if not s_tabs and not c_tabs:
            return True
    if s_tabs and c_tabs and (s_tabs & c_tabs):
        return True
    if paper_single_sheet1 and not c_tabs and c_sheets == {"sheet1"} and ("1" in s_tabs or "s1" in s_tabs):
        return True
    return False


def _norm_pos_text(val: str) -> str:
    s = str(val or "").strip().lower()
    s = s.replace("\u2212", "-").replace("\u2013", "-").replace("\u2014", "-").replace("'", "'")
    s = s.strip("\"' ")
    return re.sub(r"\s+", " ", s)


def _extract_cell_refs(locator: str, *, is_gold: bool, cand: dict[str, Any] | None = None) -> list[str]:
    loc = str(locator or "")
    if not is_gold:
        if cand is not None:
            pos = cand.get("position")
            if isinstance(pos, dict) and pos.get("cell"):
                return [str(pos["cell"]).replace("$", "").upper()]
        m = re.search(r"\bcell\s+\$?([A-Z]{1,3})\$?(\d+)\b", loc)
        return [f"{m.group(1)}{m.group(2)}"] if m else []

    # Gold locators may cite range plus specific mean/estimate cell (e.g. Sheet1!A38:E38 (mean D38, SD E38)).
    explicit = re.findall(r"\b(?:mean|value|point|est(?:imate)?)\s+\$?([A-Z]{1,3})\$?(\d+)\b", loc, re.I)
    if explicit:
        return [f"{c.upper()}{r}" for c, r in explicit]

    refs: list[str] = []
    for m in re.finditer(r"(?:\bcell\s+|(?:[A-Za-z0-9_.-]+|'[^']+')!)\$?([A-Z]{1,3})\$?(\d+)\b(?!\s*:)", loc):
        prefix = loc[max(0, m.start() - 18) : m.start()].lower()
        if re.search(r"\b(?:method|target|row|tool|col(?:umn)?|sd)\s+$", prefix):
            continue
        ref = f"{m.group(1).upper()}{m.group(2)}"
        if ref not in refs:
            refs.append(ref)
    if not refs:
        for m in re.finditer(r"(?:\bsheet\s+['\"][^'\"]+['\"]|\))\s*,\s*\$?([A-Z]{1,3})\$?(\d+)\b", loc):
            ref = f"{m.group(1).upper()}{m.group(2)}"
            if ref not in refs:
                refs.append(ref)
    return refs


def _extract_row_col(
    locator: str,
    *,
    is_gold: bool,
    cand: dict[str, Any] | None = None,
) -> tuple[str | None, list[str], str | None, str]:
    """Extract normalized (row_label, col_headers, block_label, context_text)."""
    loc = str(locator or "")
    if not is_gold and cand is not None:
        row_raw = str(cand.get("row_label") or "").strip()
        if not row_raw:
            mr = re.search(r",\s*row\s+'([^']+)'", loc)
            if mr:
                row_raw = mr.group(1)
        cols_raw = cand.get("column_header") or []
        if isinstance(cols_raw, str):
            cols_raw = [cols_raw]
        cols_clean = [_norm_pos_text(str(c)) for c in cols_raw if str(c).strip()]
        col_forms: list[str] = []
        if cols_clean:
            joined = " ".join(cols_clean)
            if joined not in col_forms:
                col_forms.append(joined)
            if " | ".join(cols_clean) not in col_forms:
                col_forms.append(" | ".join(cols_clean))
            for part in reversed(cols_clean):
                if part not in col_forms:
                    col_forms.append(part)
        else:
            mc = re.search(r",\s*column\s+'([^']+)'", loc)
            if mc:
                c_norm = _norm_pos_text(mc.group(1))
                if c_norm:
                    col_forms.append(c_norm)
        span = cand.get("span") or {}
        ctx = _norm_pos_text(f"{row_raw} {' '.join(col_forms)} {span.get('prefix') or ''}")
        return (_norm_pos_text(row_raw) or None), col_forms, None, ctx

    block_norm = None
    mb = re.search(r"\bblock\s+(['\"])(.+?)\1", loc, re.I)
    if mb:
        block_norm = _norm_pos_text(mb.group(2)) or None

    row_norm = None
    mr = re.search(r"\b(?:row|tool)\s+(['\"])(.+?)\1", loc, re.I)
    if mr:
        row_norm = _norm_pos_text(mr.group(2)) or None
    else:
        mr2 = re.search(
            r"\b(?:row|tool)\s+(?:\d+\s+)?(.+?)(?=(?:\s*,\s*(?:column|col\b)|\s*;|\s*$))",
            loc,
            re.I,
        )
        if mr2:
            row_norm = _norm_pos_text(mr2.group(1)) or None

    col_norm = None
    mc = re.search(r"\bcolumn\s+(['\"])(.+?)\1", loc, re.I)
    if mc:
        col_norm = _norm_pos_text(mc.group(2)) or None
    else:
        mc2 = re.search(
            r"\bcolumn\s+(?:\d+\s*:\s*)?(.+?)(?=(?:\s*;|\s*\((?:single-value|mean|layer)\b|\s*$))",
            loc,
            re.I,
        )
        if mc2:
            col_norm = _norm_pos_text(mc2.group(1)) or None

    return row_norm, ([col_norm] if col_norm else []), block_norm, ""


def _drop_reason_bucket(reason: str) -> str:
    r = str(reason or "").strip()
    if not r:
        return "not_in_promoted_output"
    if r == "already_in_store":
        return "already_in_store"
    head = r.split(";", 1)[0].split(":", 1)[0].strip()
    if head.startswith("table shape undetermined"):
        return "table_shape_undetermined"
    return head or "excluded"


def _index_promote_report(
    promote_json: dict[str, Any],
) -> tuple[dict[str, str], dict[int, str], dict[str, str]]:
    """Index promote.json drop reasons, table shape reasons, and kept result-to-candidate mappings."""
    drop_reason_by_cid: dict[str, str] = {}
    shape_reason_by_tidx: dict[int, str] = {}
    promoted_cid_by_resid: dict[str, str] = {}
    for tbl in promote_json.get("tables") or promote_json.get("table_reports") or []:
        tidx = tbl.get("table_index")
        if tidx is not None and tbl.get("shape_reason"):
            shape_reason_by_tidx[int(tidx)] = str(tbl["shape_reason"])
        for kc in tbl.get("kept_cells") or []:
            if kc.get("result_id") and kc.get("candidate_id"):
                promoted_cid_by_resid[str(kc["result_id"])] = str(kc["candidate_id"])
        for ex in tbl.get("excluded_cells") or []:
            if ex.get("candidate_id"):
                drop_reason_by_cid[str(ex["candidate_id"])] = str(
                    ex.get("reason") or tbl.get("shape_reason") or "excluded"
                )
        for ais in tbl.get("already_in_store") or []:
            if ais.get("candidate_id"):
                drop_reason_by_cid[str(ais["candidate_id"])] = "already_in_store"
    return drop_reason_by_cid, shape_reason_by_tidx, promoted_cid_by_resid


_METRIC_LABELS_CACHE: dict[str, list[str]] | None = None


def _metric_labels_vocab() -> dict[str, list[str]]:
    global _METRIC_LABELS_CACHE
    if _METRIC_LABELS_CACHE is None:
        _METRIC_LABELS_CACHE = kb_extract.load_scheme_labels("metric", REPO_ROOT)
    return _METRIC_LABELS_CACHE


def _col_metric_and_prefix(col_text: str, metric_labels: dict[str, list[str]]) -> tuple[str | None, str]:
    """Resolve an unambiguous metric concept and any leading condition prefix from a column label."""
    norm = re.sub(r"\s+", " ", (col_text or "").strip())
    if not norm:
        return None, ""
    if " | " in norm:
        prefix, tail = norm.rsplit(" | ", 1)
        dec, _, _ = kb_extract.resolve_metric_heading(metric_labels, tail.strip())
        if dec is not None:
            return dec, prefix.strip()
    dec, _, _ = kb_extract.resolve_metric_heading(metric_labels, norm)
    if dec is not None:
        return dec, ""
    words = norm.split()
    for width in range(min(5, len(words)), 0, -1):
        suffix = " ".join(words[-width:])
        dec, _, _ = kb_extract.resolve_metric_heading(metric_labels, suffix)
        if dec is not None:
            return dec, " ".join(words[:-width]).strip()
    return None, ""


def _prefix_tokens(prefix: str) -> list[str]:
    return [tok for tok in re.split(r"[\s|]+", prefix or "") if tok]


def _prefix_names_group(col_prefix: str, store_prefix: str) -> bool:
    """Whether a column's parent prefix appears in the store column as a run of whole tokens.

    Tokens split on spaces and bars only, so `seen` is not found in `unseen`, `test` not in
    `test-hard`, and `ds1` not in `ds10`.
    """
    needle = _prefix_tokens(col_prefix)
    hay = _prefix_tokens(store_prefix)
    if not needle or len(needle) > len(hay):
        return False
    return any(hay[i : i + len(needle)] == needle for i in range(len(hay) - len(needle) + 1))


def _cand_table_group_key(cand: dict[str, Any], container_by_layer_sha: dict[str, str] | None = None) -> tuple[str, int, str]:
    anchor = cand.get("anchor") or {}
    lsha = str(cand.get("layer_sha256") or "")
    tidx = int(anchor.get("table_index")) if anchor.get("table_index") is not None else -1
    tlabel = str(anchor.get("label") or _cand_container_path(cand, container_by_layer_sha) or "")
    return (lsha, tidx, tlabel)


def _pair_paper_cells(
    gold_results: list[dict[str, Any]],
    cands: list[dict[str, Any]],
    container_by_layer_sha: dict[str, str] | None = None,
) -> dict[str, Any]:
    """Pair store gold results against pipeline candidates by position first, else unique table+value.

    Returns exact counts and matched pairs:
    - 'position_matched': both sides have position and it agrees (sheet+cell ref or row+col).
    - 'unique_value': position absent on at least one side, and value is unique in table on both sides.
    - 'ambiguous': value exists in a matching pipeline table without unique/position resolution.
    - 'same_row_value_col_differs': table, row, and value agree, but column label differs.
    - 'value_found_row_lost': value found in a matching table, but row label is missing or displaced.
    - 'matches': list of (s_rec, cand, value_kind, match_basis).
    """
    layer_sheets: dict[str, set[str]] = collections.defaultdict(set)
    cand_infos: list[dict[str, Any]] = []
    cand_col_sigs_by_table: dict[tuple[str, int, str], collections.Counter[str]] = collections.defaultdict(collections.Counter)
    cand_col_paths_by_table: dict[tuple[str, int, str], set[tuple[str, ...]]] = collections.defaultdict(set)
    metric_labels = _metric_labels_vocab()

    cands_by_tok: dict[str, set[int]] = collections.defaultdict(set)
    for idx_c, cand in enumerate(cands):
        anchor = cand.get("anchor") or {}
        c_loc = str(cand.get("source_locator") or (cand.get("locator") or {}).get("printed") or "")
        c_container = _cand_container_path(cand, container_by_layer_sha)
        c_title = f"{anchor.get('label') or ''} {anchor.get('caption') or ''} {c_container}"
        c_tabs, c_sheets = _table_tokens_from_locator(c_loc, c_title)
        lsha = str(cand.get("layer_sha256") or "")
        for t in c_tabs:
            cands_by_tok[f"t:{t}"].add(idx_c)
        for sh in c_sheets:
            layer_sheets[lsha].add(sh)
            cands_by_tok[f"s:{sh}"].add(idx_c)
        c_refs = _extract_cell_refs(c_loc, is_gold=False, cand=cand)
        c_row, c_cols, _blk, c_ctx = _extract_row_col(c_loc, is_gold=False, cand=cand)
        tkey = _cand_table_group_key(cand, container_by_layer_sha)
        if c_cols:
            cand_col_sigs_by_table[tkey][c_cols[0]] += 1
            cand_col_paths_by_table[tkey].add(tuple(c_cols))
        cand_infos.append({
            "idx": idx_c,
            "cand": cand,
            "tabs": c_tabs,
            "sheets": c_sheets,
            "refs": c_refs,
            "row": c_row,
            "cols": c_cols,
            "ctx": c_ctx,
            "layer": lsha,
            "table_key": tkey,
            "val_sig": _cell_value_sig(cand.get("printed_value"), cand.get("numeric_value")),
            "val_key": _value_bucket_key(
                (cand.get("printed_value") or ""),
                cand.get("numeric_value"),
            ),
        })

    all_cand_sheets = {sh for shs in layer_sheets.values() for sh in shs}
    paper_single_sheet1 = (all_cand_sheets == {"sheet1"}) and bool(cands)

    # Track store locators and per-table value counts on the store side.
    store_infos: list[dict[str, Any]] = []
    store_table_val_counts: dict[tuple[tuple[str, ...], tuple[str, ...], str], int] = collections.Counter()
    unparsed_locators: list[dict[str, str]] = []

    for idx_s, s_rec in enumerate(gold_results):
        s_attrs = s_rec.get("attributes") or {}
        s_loc = str(s_attrs.get("source_locator") or "")
        s_table = str(s_attrs.get("source_table") or "")
        s_tabs, s_sheets = _table_tokens_from_locator(f"{s_table} {s_loc}")
        if not s_tabs and not s_sheets:
            unparsed_locators.append({
                "result_id": s_rec["id"],
                "form": _classify_unparsed_locator(s_loc),
                "source_locator": s_loc,
            })
        s_refs = _extract_cell_refs(s_loc, is_gold=True)
        s_row, s_cols, s_block, _ = _extract_row_col(s_loc, is_gold=True)
        vkey = _value_bucket_key(
            str(s_attrs.get("printed_value") or ""),
            s_attrs.get("numeric_value"),
        )
        tgroup = (tuple(sorted(s_tabs)), tuple(sorted(s_sheets - {"sheet1"})))
        if vkey:
            store_table_val_counts[(tgroup[0], tgroup[1], vkey)] += 1
        store_infos.append({
            "idx": idx_s,
            "rec": s_rec,
            "loc": s_loc,
            "table": s_table,
            "tabs": s_tabs,
            "sheets": s_sheets,
            "refs": s_refs,
            "row": s_row,
            "cols": s_cols,
            "block": s_block,
            "tgroup": tgroup,
            "val_sig": _cell_value_sig(s_attrs.get("printed_value"), s_attrs.get("numeric_value")),
            "val_key": vkey,
        })

    # Precompute unique column suffixes and canonical metric counts per table.
    cand_leaf_unique: dict[tuple[tuple[str, int, str], str], bool] = {}
    cand_metric_col_counts: dict[tuple[tuple[str, int, str], str], int] = collections.Counter()
    cand_metric_col_prefixes: dict[tuple[tuple[str, int, str], str], set[str]] = collections.defaultdict(set)
    cand_col_metric_cache: dict[str, tuple[str | None, str]] = {}
    for tkey, path_set in cand_col_paths_by_table.items():
        for c_tuple in path_set:
            # Resolve the column leaf metric (full path or `parent | leaf`, never an ancestor alone).
            col_sig = next((x for x in c_tuple if " | " in x), c_tuple[0])
            cm, c_pref = cand_col_metric_cache.setdefault(
                col_sig, _col_metric_and_prefix(col_sig, metric_labels)
            )
            if cm is not None:
                cand_metric_col_counts[(tkey, cm)] += 1
                cand_metric_col_prefixes[(tkey, cm)].add(c_pref)
    for ci in cand_infos:
        tkey = ci["table_key"]
        for c_col in ci["cols"]:
            if (tkey, c_col) in cand_leaf_unique:
                continue
            matches_for_leaf = sum(
                1 for sig in cand_col_sigs_by_table[tkey]
                if sig == c_col or sig.endswith(f" {c_col}") or sig.endswith(f"| {c_col}")
            )
            cand_leaf_unique[(tkey, c_col)] = (matches_for_leaf == 1)

    def _sets_tables_match(si: dict[str, Any], ci: dict[str, Any]) -> bool:
        s_tabs, s_sheets = si["tabs"], si["sheets"]
        c_tabs, c_sheets = ci["tabs"], ci["sheets"]
        if not s_tabs and not s_sheets:
            return False
        if (s_sheets & c_sheets) - {"sheet1"}:
            return True
        if "sheet1" in (s_sheets & c_sheets):
            if s_tabs and c_tabs:
                return bool(s_tabs & c_tabs)
            if not s_tabs and not c_tabs:
                return True
        if s_tabs and c_tabs and (s_tabs & c_tabs):
            return True
        if paper_single_sheet1 and not c_tabs and c_sheets == {"sheet1"} and ("1" in s_tabs or "s1" in s_tabs):
            return True
        return False

    def _positions_rel(si: dict[str, Any], ci: dict[str, Any]) -> str:
        if si["refs"] and ci["refs"]:
            return "match" if (set(si["refs"]) & set(ci["refs"])) else "cell_ref_mismatch"
        if si["row"] and si["cols"] and ci["row"] and ci["cols"]:
            s_row = si["row"]
            c_row = ci["row"]
            row_ok = (c_row == s_row)
            if not row_ok and si["block"]:
                row_ok = (c_row == f"{si['block']} {s_row}") or (c_row == f"{si['block']} | {s_row}")
            s_col = si["cols"][0]
            col_ok = False
            for c_col in ci["cols"]:
                if c_col == s_col:
                    col_ok = True
                    break
                if len(c_col) >= 2 and s_col.endswith(" " + c_col) and cand_leaf_unique.get((ci["table_key"], c_col)):
                    col_ok = True
                    break
            if not col_ok and s_col not in cand_col_sigs_by_table[ci["table_key"]]:
                s_metric, s_prefix = cand_col_metric_cache.setdefault(
                    s_col, _col_metric_and_prefix(s_col, metric_labels)
                )
                if s_metric is not None:
                    c_target = next((x for x in ci["cols"] if " | " in x), ci["cols"][0])
                    c_metric, c_prefix = cand_col_metric_cache.setdefault(
                        c_target, _col_metric_and_prefix(c_target, metric_labels)
                    )
                    if c_metric == s_metric:
                        metric_cols_n = cand_metric_col_counts.get((ci["table_key"], s_metric), 0)
                        # Where the metric repeats under several column groups, the store column must
                        # name this column's group and no other group of the same metric.
                        named_groups = [
                            pref
                            for pref in cand_metric_col_prefixes.get((ci["table_key"], s_metric), ())
                            if _prefix_names_group(pref, s_prefix)
                        ]
                        if metric_cols_n == 1 or named_groups == [c_prefix]:
                            col_ok = True
            if row_ok and col_ok:
                return "match"
            if row_ok and not col_ok:
                return "col_mismatch"
            if (not row_ok) and col_ok:
                return "row_mismatch_col_match"
            return "pos_mismatch"
        return "unknown"

    # Build compatible edges per store cell via preindexed table tokens.
    edges_by_s: dict[int, list[tuple[int, str, str]]] = collections.defaultdict(list)
    for si in store_infos:
        if not si["tabs"] and not si["sheets"]:
            continue
        compat_idxs: set[int] = set()
        for t in si["tabs"]:
            compat_idxs.update(cands_by_tok.get(f"t:{t}", ()))
        for sh in si["sheets"]:
            compat_idxs.update(cands_by_tok.get(f"s:{sh}", ()))
        if paper_single_sheet1 and ("1" in si["tabs"] or "s1" in si["tabs"]):
            compat_idxs.update(cands_by_tok.get("s:sheet1", ()))
        if not compat_idxs:
            continue
        s_val_sig = si["val_sig"]
        if not s_val_sig[0]:
            continue
        for c_idx in sorted(compat_idxs):
            ci = cand_infos[c_idx]
            if not _sets_tables_match(si, ci):
                continue
            vkind = _sig_match_kind(s_val_sig, ci["val_sig"])
            if vkind is None:
                continue
            pos_rel = _positions_rel(si, ci)
            edges_by_s[si["idx"]].append((c_idx, vkind, pos_rel))

    used_cand_indices: set[int] = set()
    used_store_indices: set[int] = set()
    matches_out: list[tuple[dict[str, Any], dict[str, Any], str, str]] = []
    pos_matched_n = 0
    unique_matched_n = 0
    ambiguous_n = 0
    same_row_value_col_differs_n = 0
    value_found_row_lost_n = 0

    # Pass 1: exact position match (sheet+cell ref or row+col).
    for si in store_infos:
        pos_edges = [e for e in edges_by_s.get(si["idx"], []) if e[2] == "match" and e[0] not in used_cand_indices]
        if not pos_edges:
            continue
        # If multiple block candidates share identical row+col, prefer unique block mention in context.
        if len(pos_edges) > 1 and si["block"]:
            blk = si["block"]
            blk_edges = [e for e in pos_edges if blk in cand_infos[e[0]]["ctx"]]
            if len(blk_edges) == 1:
                pos_edges = blk_edges
        # If still multiple candidates at the exact same position in the table without disambiguation, wait unless unique cell_ref.
        if len(pos_edges) > 1:
            if not (si["refs"] and all(set(cand_infos[e[0]]["refs"]) & set(si["refs"]) for e in pos_edges)):
                continue
        pos_edges.sort(key=lambda e: (0 if e[1] == "exact_printed" else 1, e[0]))
        c_idx, vkind, _ = pos_edges[0]
        used_cand_indices.add(c_idx)
        used_store_indices.add(si["idx"])
        pos_matched_n += 1
        matches_out.append((si["rec"], cand_infos[c_idx]["cand"], vkind, "position_matched"))

    # Pass 2: unique-value fallback when position wasn't resolved on both sides, else classify unmatched value-found buckets.
    for si in store_infos:
        if si["idx"] in used_store_indices:
            continue
        all_val_edges = edges_by_s.get(si["idx"], [])
        if not all_val_edges:
            continue
        # Count total matching candidates across compatible tables (not just unused ones).
        c_count_in_compat_tables = len(all_val_edges)
        s_count_in_table = store_table_val_counts.get((si["tgroup"][0], si["tgroup"][1], si["val_key"]), 1)
        # If any edge had explicit position match but was skipped above (multi-block collision), treat as ambiguous.
        has_pos_match_blocked = any(e[2] == "match" for e in all_val_edges)
        unknown_pos_edges = [e for e in all_val_edges if e[2] == "unknown" and e[0] not in used_cand_indices]

        if (
            not has_pos_match_blocked
            and s_count_in_table == 1
            and c_count_in_compat_tables == 1
            and len(unknown_pos_edges) == 1
        ):
            c_idx, vkind, _ = unknown_pos_edges[0]
            used_cand_indices.add(c_idx)
            used_store_indices.add(si["idx"])
            unique_matched_n += 1
            matches_out.append((si["rec"], cand_infos[c_idx]["cand"], vkind, "unique_value"))
        elif has_pos_match_blocked:
            ambiguous_n += 1
        elif any(e[2] == "col_mismatch" for e in all_val_edges):
            same_row_value_col_differs_n += 1
        elif any(e[2] == "row_mismatch_col_match" for e in all_val_edges) or (
            si["row"] is not None
            and not si["refs"]
            and any(e[2] == "unknown" and not cand_infos[e[0]]["row"] and not cand_infos[e[0]]["refs"] for e in all_val_edges)
        ):
            value_found_row_lost_n += 1
        elif any(e[2] == "unknown" for e in all_val_edges):
            # Ambiguous when position could not decide and uniqueness failed.
            ambiguous_n += 1

    return {
        "matches": matches_out,
        "used_cand_indices": used_cand_indices,
        "position_matched": pos_matched_n,
        "unique_value_matched": unique_matched_n,
        "ambiguous": ambiguous_n,
        "same_row_value_col_differs": same_row_value_col_differs_n,
        "value_found_row_lost": value_found_row_lost_n,
        "unparsed_locators": unparsed_locators,
    }


_NORM_WS_RE = re.compile(r"\s+")
_LEADING_NUM_RE = re.compile(r"^(-?(?:\d+(?:\.\d+)?|\.\d+)(?:[eE][+-]?\d+)?)")


def _norm_printed(val: str) -> str:
    s = str(val or "").strip().replace("\u2212", "-").replace(",", "")
    if s.startswith("+"):
        s = s[1:]
    return _NORM_WS_RE.sub(" ", s)


def _leading_number_str(val: str) -> str | None:
    norm = _norm_printed(val)
    m = _LEADING_NUM_RE.match(norm)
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


def _cell_value_sig(pv_raw: Any, nv_raw: Any) -> tuple[str, str, str | None, float | None]:
    printed = _norm_printed(str(pv_raw if pv_raw not in (None, "") else ("" if nv_raw is None else nv_raw)))
    if not printed:
        return ("", "", None, None)
    core = _norm_printed(printed.rstrip("%").strip())
    lead = _leading_number_str(core)
    num = _float_or_none(nv_raw)
    if num is None:
        num = _float_or_none(lead)
    return (printed, core, lead, num)


def _sig_match_kind(
    s_sig: tuple[str, str, str | None, float | None],
    c_sig: tuple[str, str, str | None, float | None],
) -> str | None:
    s_printed, s_core, s_lead, s_num = s_sig
    c_printed, c_core, c_lead, c_num = c_sig
    if not s_printed or not c_printed:
        return None
    if s_printed == c_printed or s_core == c_core:
        return "exact_printed"
    if s_lead and c_lead and s_lead == c_lead:
        return "exact_printed"
    if s_num is not None and c_num is not None:
        if abs(s_num - c_num) <= 1e-9 * max(1.0, abs(s_num), abs(c_num)):
            return "numeric_equivalent"
    return None


def _value_bucket_key(printed: Any, numeric: Any) -> str:
    lead = _leading_number_str(str(printed or ""))
    num = _float_or_none(numeric)
    if num is None:
        num = _float_or_none(lead)
    if num is not None:
        return f"n:{num:.9g}"
    p = _norm_printed(str(printed or ""))
    return f"p:{p}" if p else ""


def _cell_match_kind_values_only(store_res: dict[str, Any], cand: dict[str, Any]) -> str | None:
    s_attrs = store_res.get("attributes") or {}
    return _sig_match_kind(
        _cell_value_sig(s_attrs.get("printed_value"), s_attrs.get("numeric_value")),
        _cell_value_sig(cand.get("printed_value"), cand.get("numeric_value")),
    )


def _cell_match_kind(
    store_res: dict[str, Any],
    cand: dict[str, Any],
    container_by_layer_sha: dict[str, str] | None = None,
) -> str | None:
    """Return 'exact_printed', 'numeric_equivalent', or None for table + value match."""
    s_attrs = store_res.get("attributes") or {}
    if not _tables_match(
        str(s_attrs.get("source_locator") or ""),
        str(s_attrs.get("source_table") or ""),
        cand,
        container_by_layer_sha,
    ):
        return None
    return _cell_match_kind_values_only(store_res, cand)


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


def _extract_promoted_attachment(res: dict[str, Any], by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    attrs = res.get("attributes") or {}
    ev_id = next((l["target_id"] for l in (res.get("links") or []) if l.get("relation") in ("evaluation", "about")), None)
    ev = by_id.get(ev_id) if ev_id else None
    ev_attrs = (ev or {}).get("attributes") or {}
    sys_id = next((l["target_id"] for l in ((ev or {}).get("links") or []) if l.get("relation") == "system"), None)
    sys_rec = by_id.get(sys_id) if sys_id else None
    sys_attrs = (sys_rec or {}).get("attributes") or {}
    ds_id = next((l["target_id"] for l in ((ev or {}).get("links") or []) if l.get("relation") == "data"), None)
    ds_rec = by_id.get(ds_id) if ds_id else None
    ds_same_as = [
        l["target_id"]
        for l in ((ds_rec or {}).get("links") or [])
        if l.get("relation") == "same_data_as" and l.get("target_id")
    ]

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
        "dataset_linked_targets": ds_same_as,
    }


@contextmanager
def _time_pipeline_substeps():
    """Record wall seconds for substeps inside kb_pp.run_paper_pipeline without editing pipeline code."""
    timings: dict[str, float] = {
        "ingest": 0.0,
        "promote": 0.0,
        "kb_index": 0.0,
        "ground": 0.0,
        "qc": 0.0,
    }
    orig_ingest = kb_pp.kb_ingest.ingest
    orig_promote = kb_pp.kb_promote.promote
    orig_idx = kb_pp.KnowledgeBaseIndex
    orig_ground = kb_pp.ground_promoted_batch
    orig_qc = kb_pp.run_paper_qc

    def timed_ingest(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        try:
            return orig_ingest(*args, **kwargs)
        finally:
            timings["ingest"] += time.perf_counter() - t0

    def timed_promote(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        try:
            return orig_promote(*args, **kwargs)
        finally:
            timings["promote"] += time.perf_counter() - t0

    class TimedKnowledgeBaseIndex(orig_idx):  # type: ignore[misc, valid-type]
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            t0 = time.perf_counter()
            try:
                super().__init__(*args, **kwargs)
            finally:
                timings["kb_index"] += time.perf_counter() - t0

    def timed_ground(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        try:
            return orig_ground(*args, **kwargs)
        finally:
            timings["ground"] += time.perf_counter() - t0

    def timed_qc(*args: Any, **kwargs: Any) -> Any:
        t0 = time.perf_counter()
        try:
            return orig_qc(*args, **kwargs)
        finally:
            timings["qc"] += time.perf_counter() - t0

    kb_pp.kb_ingest.ingest = timed_ingest
    kb_pp.kb_promote.promote = timed_promote
    kb_pp.KnowledgeBaseIndex = TimedKnowledgeBaseIndex
    kb_pp.ground_promoted_batch = timed_ground
    kb_pp.run_paper_qc = timed_qc
    try:
        yield timings
    finally:
        kb_pp.kb_ingest.ingest = orig_ingest
        kb_pp.kb_promote.promote = orig_promote
        kb_pp.KnowledgeBaseIndex = orig_idx
        kb_pp.ground_promoted_batch = orig_ground
        kb_pp.run_paper_qc = orig_qc


def _dedupe_records_by_id(records: list[dict[str, Any]]) -> list[dict[str, Any]]:
    seen: set[str] = set()
    out: list[dict[str, Any]] = []
    for rec in records:
        if not isinstance(rec, dict):
            raise ValueError(f"Expected record dict, got {type(rec).__name__}")
        rid = rec.get("id")
        if not rid or not rec.get("kind"):
            raise ValueError(f"Record missing required 'id' or 'kind': keys={sorted(rec.keys())}")
        rid_s = str(rid)
        if rid_s not in seen:
            seen.add(rid_s)
            out.append(rec)
    return out


class _BaseKnowledgeBaseCache:
    """Pre-parsed base SQLite rows so workers rebuild KnowledgeBaseIndex per paper in under a second."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.records: dict[str, dict[str, Any]] = {}
        for rid, kind, name, desc, status, extra_s in conn.execute(
            "SELECT id, kind, name, description, status, extra FROM record"
        ).fetchall():
            self.records[rid] = {
                "id": rid,
                "kind": kind,
                "name": name or "",
                "description": desc or "",
                "status": status or "",
                "extra": json.loads(extra_s) if extra_s else {},
            }

        self.links_by_from: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        for fid, rel, tid in conn.execute(
            "SELECT from_id, relation, to_id FROM link ORDER BY from_id, position"
        ).fetchall():
            self.links_by_from[fid].append({"relation": rel, "target_id": tid})

        self.record_sources: dict[str, set[str]] = collections.defaultdict(set)
        for rid, sid in conn.execute("SELECT record_id, source_id FROM record_source").fetchall():
            self.record_sources[rid].add(sid)

        self.source_study: dict[str, str] = {}
        for sid, st in conn.execute("SELECT source_id, study_id FROM source_study").fetchall():
            self.source_study[sid] = st

        system_reported_name: dict[str, str] = {}
        for sid, rep_name in conn.execute("SELECT id, reported_name FROM system").fetchall():
            if rep_name and not str(rep_name).startswith("\x00"):
                system_reported_name[sid] = str(rep_name)

        self.base_store_records: dict[str, dict[str, Any]] = {}
        for rid, rec in self.records.items():
            attrs = dict(rec["extra"])
            if rid in system_reported_name and not attrs.get("reported_name"):
                attrs["reported_name"] = system_reported_name[rid]
            self.base_store_records[rid] = {
                "id": rid,
                "kind": rec["kind"],
                "name": rec["name"],
                "description": rec["description"],
                "status": rec["status"],
                "source_ids": sorted(self.record_sources.get(rid, ())),
                "links": list(self.links_by_from.get(rid, ())),
                "attributes": attrs,
            }

        self.obs_rows: list[tuple[Any, ...]] = []
        q = """
            SELECT o.id, o.metric, o.direction, o.unit, o.value, o.printed_value, o.metric_qualifier,
                   o.uncertainty, ov.status, ov.study_id, o.evaluation_id, ov.origin, ov.adaptation,
                   ov.system_id, ov.root_id, ov.root_kind, ov.assessment_id
            FROM observation o
            JOIN observation_v ov ON ov.id = o.id
            ORDER BY o.id
        """
        for row in conn.execute(q).fetchall():
            (
                oid, metric, direction, unit, val, printed, qual,
                raw_unc, status, study_id, eval_id, origin, adaptation,
                sys_id, root_id, _root_kind, _assess_id,
            ) = row
            if val is None or not root_id:
                continue
            obs_extra = self.records.get(oid, {}).get("extra", {})
            ci = kb_pp._parse_ci(printed or "", raw_unc if raw_unc is not None else obs_extra.get("uncertainty"))
            self.obs_rows.append((
                oid, metric, direction, unit or "", float(val), printed or "", qual or "",
                status or "", study_id or "", eval_id or "", origin or "", adaptation or "",
                sys_id or "", root_id, ci,
            ))


def _populate_fast_kb_index(
    idx: kb_pp.KnowledgeBaseIndex,
    cache: _BaseKnowledgeBaseCache,
    conn: sqlite3.Connection,
    current_study_key: str,
    removed_ids: set[str],
) -> None:
    """Populate a KnowledgeBaseIndex matching kb_pp.KnowledgeBaseIndex(conn, current_study_key)."""
    idx.conn = conn
    idx.current_study_key = current_study_key
    idx.records = {rid: rec for rid, rec in cache.records.items() if rid not in removed_ids}

    idx.links_from = collections.defaultdict(list)
    idx.aliases = {}
    links_lost_target: set[str] = set()
    for fid, lnks in cache.links_by_from.items():
        if fid in removed_ids:
            continue
        if removed_ids and any(l["target_id"] in removed_ids for l in lnks):
            links_lost_target.add(fid)
            filtered = [l for l in lnks if l["target_id"] not in removed_ids]
        else:
            filtered = lnks
        if filtered:
            idx.links_from[fid] = filtered
            for l in filtered:
                if l["relation"] == "alias_of":
                    idx.aliases[fid] = l["target_id"]

    idx.record_sources = collections.defaultdict(set)
    for rid, sids in cache.record_sources.items():
        if rid not in removed_ids:
            idx.record_sources[rid] = set(sids)

    idx.source_study = {sid: st for sid, st in cache.source_study.items() if sid not in removed_ids}

    idx.excluded_eval_ids = set()
    idx.concerned_target_ids = set()
    idx.use_cases_by_protocol = collections.defaultdict(list)
    idx.use_cases_by_target = collections.defaultdict(list)
    idx.store_records = {}
    idx.dataset_by_squash = collections.defaultdict(set)

    for rid, rec in idx.records.items():
        kind = rec["kind"]
        status = rec["status"]
        extra = rec["extra"]
        if kind == "source":
            for concern in extra.get("evidence_concerns") or []:
                if isinstance(concern, dict):
                    for tid in concern.get("applies_to") or []:
                        idx.concerned_target_ids.add(str(tid))
        elif kind == "claim" and status not in kb_pp.CONCERN_STATUSES:
            for ex in extra.get("excluded_evaluations") or []:
                if isinstance(ex, dict) and ex.get("id"):
                    idx.excluded_eval_ids.add(str(ex["id"]))
                elif isinstance(ex, str) and ex:
                    idx.excluded_eval_ids.add(ex)
        elif kind == "use_case" and status not in kb_pp.CONCERN_STATUSES:
            for ex in extra.get("excluded_evaluations") or []:
                if isinstance(ex, dict) and ex.get("id"):
                    idx.excluded_eval_ids.add(str(ex["id"]))
                elif isinstance(ex, str) and ex:
                    idx.excluded_eval_ids.add(ex)
            for lnk in idx.links_from.get(rid, []):
                if lnk["relation"] == "assessed_by":
                    idx.use_cases_by_protocol[lnk["target_id"]].append(rec)
                idx.use_cases_by_target[lnk["target_id"]].append(rec)

        if rid in links_lost_target:
            base_srec = cache.base_store_records[rid]
            idx.store_records[rid] = {**base_srec, "links": list(idx.links_from.get(rid, ()))}
        else:
            idx.store_records[rid] = cache.base_store_records[rid]

    idx.ground_index = kb_ground.build_store_index(idx.store_records)

    for rid, rec in idx.records.items():
        if rec["kind"] not in ("dataset", "dataset_subset") or rec["status"] in kb_pp.CONCERN_STATUSES:
            continue
        canon = idx.canonical(rid)
        if idx.records.get(canon, {}).get("status") in kb_pp.CONCERN_STATUSES:
            continue
        if idx.records.get(canon, {}).get("kind") not in ("dataset", "dataset_subset"):
            continue
        for cand in [rec["name"], rec["extra"].get("short_name", "")]:
            if isinstance(cand, str) and cand.strip():
                sq = kb_pp.kb_search.squash(cand)
                if sq:
                    idx.dataset_by_squash[sq].add(canon)

    idx.eval_data_canon = {}
    idx.eval_task = {}
    idx.dataset_tasks = collections.defaultdict(set)
    idx.protocol_task = {}
    idx.task_to_use_cases = collections.defaultdict(list)
    for fid, lnks in idx.links_from.items():
        rec = idx.records.get(fid)
        if not rec or rec["status"] in kb_pp.CONCERN_STATUSES:
            continue
        if rec["kind"] == "protocol":
            for l in lnks:
                if l["relation"] == "evaluates_task":
                    t_id = idx.canonical(l["target_id"])
                    idx.protocol_task[fid] = t_id
                    for uc in idx.use_cases_by_protocol.get(fid, []):
                        idx.task_to_use_cases[t_id].append(uc)
                    break
    for fid, lnks in idx.links_from.items():
        rec = idx.records.get(fid)
        if not rec or rec["status"] in kb_pp.CONCERN_STATUSES:
            continue
        if rec["kind"] == "evaluation":
            ds_id = next((l["target_id"] for l in lnks if l["relation"] == "data"), None)
            pr_id = next((l["target_id"] for l in lnks if l["relation"] == "assessment"), None)
            task_id = idx.protocol_task.get(pr_id or "", "")
            if ds_id:
                ds_canon = idx.resolve_dataset_canonical(ds_id)
                idx.eval_data_canon[fid] = ds_canon
                if task_id:
                    idx.dataset_tasks[ds_canon].add(task_id)
            if task_id:
                idx.eval_task[fid] = task_id

    idx.other_obs = []
    idx.obs_by_study_root_metric = collections.defaultdict(list)
    idx.other_studies_with_root = collections.defaultdict(set)
    idx.obs_by_root_dataset_metric = collections.defaultdict(list)
    idx.obs_by_task_or_dataset = collections.defaultdict(list)

    for (
        oid, metric, direction, unit, val, printed, qual,
        status, study_id, eval_id, origin, adaptation,
        sys_id, root_id, ci,
    ) in cache.obs_rows:
        if study_id == current_study_key:
            continue
        if oid in removed_ids or eval_id in removed_ids or sys_id in removed_ids or root_id in removed_ids:
            continue
        sys_extra = idx.records.get(sys_id, {}).get("extra", {})
        eval_rec = idx.records.get(eval_id, {})
        obs_rec = idx.records.get(oid, {})
        split_val = str(eval_rec.get("extra", {}).get("split") or "").strip().lower()
        is_concerned = (
            status in kb_pp.CONCERN_STATUSES
            or eval_rec.get("status") in kb_pp.CONCERN_STATUSES
            or eval_id in idx.excluded_eval_ids
            or eval_id in idx.concerned_target_ids
            or oid in idx.concerned_target_ids
            or sys_id in idx.concerned_target_ids
            or bool(eval_rec.get("extra", {}).get("evidence_concerns"))
            or bool(obs_rec.get("extra", {}).get("evidence_concerns"))
        )
        is_control = bool(sys_extra.get("method_role"))
        ds_canon = idx.eval_data_canon.get(eval_id, "")
        task_id = idx.eval_task.get(eval_id, "")
        obs_unit_detail = str(obs_rec.get("extra", {}).get("unit_detail") or "")
        entry = {
            "id": oid,
            "metric": metric,
            "direction": direction,
            "unit": unit,
            "unit_detail": obs_unit_detail,
            "is_x100": kb_pp._is_printed_x100(unit, obs_unit_detail),
            "value": val,
            "printed_value": printed,
            "metric_qualifier": qual,
            "status": status,
            "study_id": study_id,
            "evaluation_id": eval_id,
            "origin": origin,
            "adaptation": adaptation,
            "system_id": sys_id,
            "root_id": root_id,
            "dataset_canon": ds_canon,
            "split": split_val,
            "task_id": task_id,
            "is_concerned": is_concerned,
            "is_control": is_control,
            "ci": ci,
        }
        idx.other_obs.append(entry)
        if not is_concerned and origin != "paper_compilation" and not is_control:
            idx.other_studies_with_root[root_id].add(study_id)
            idx.obs_by_study_root_metric[(study_id, root_id, metric)].append(entry)
            if ds_canon:
                idx.obs_by_root_dataset_metric[(root_id, ds_canon, metric)].append(entry)
                idx.obs_by_task_or_dataset[f"ds:{ds_canon}"].append(entry)
            if task_id:
                idx.obs_by_task_or_dataset[f"task:{task_id}"].append(entry)


class _BaseDiscCache:
    """Pre-loaded discrepancy Graph components for fast per-paper and per-fault overlays."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.rows = conn.execute("SELECT id, kind, name, status FROM record").fetchall()
        self.sources = conn.execute("SELECT record_id, source_id FROM record_source ORDER BY record_id, position").fetchall()
        self.links = conn.execute("SELECT from_id, relation, to_id FROM link ORDER BY from_id, position").fetchall()
        self.base_graph = kb_disc.Graph(conn)
        self.base_all_ids = {r[0] for r in self.rows}


def _build_fast_disc_graph(
    disc_cache: _BaseDiscCache,
    mem_conn: sqlite3.Connection,
    removed_ids: set[str],
    clean_records: list[dict[str, Any]],
    extra_sources: list[dict[str, Any]],
) -> kb_disc.Graph:
    """Construct kb_disc.Graph for (base_db - removed_ids + inserted) without copying SQLite."""
    existing_remaining = disc_cache.base_all_ids - removed_ids
    to_insert: list[dict[str, Any]] = []
    for r in clean_records + extra_sources:
        rid = r["id"]
        if rid not in existing_remaining:
            existing_remaining.add(rid)
            to_insert.append(r)

    new_rows = [row for row in disc_cache.rows if row[0] not in removed_ids]
    new_sources = [row for row in disc_cache.sources if row[0] not in removed_ids]
    new_links = [row for row in disc_cache.links if row[0] not in removed_ids and row[2] not in removed_ids]
    links_lost_target = {row[0] for row in disc_cache.links if row[0] not in removed_ids and row[2] in removed_ids}

    for r in to_insert:
        new_rows.append((r["id"], r["kind"], r.get("name"), r.get("status")))
        for sid in r.get("source_ids") or []:
            new_sources.append((r["id"], sid))
        for lk in r.get("links") or []:
            new_links.append((r["id"], lk["relation"], lk["target_id"]))

    public = kb_queries.public_ids(new_rows, new_sources, new_links)
    keep_from_base = (public & disc_cache.base_graph.public_ids) - removed_ids - links_lost_target
    keep_iris = {kb_disc.node(rid) for rid in keep_from_base}

    facts: dict[str, dict[str, Any]] = {
        pred: {subj: vals for subj, vals in by_subj.items() if subj in keep_iris}
        for pred, by_subj in disc_cache.base_graph.facts.items()
    }
    kind_map = {subj: k for subj, k in disc_cache.base_graph.kind.items() if subj in keep_iris}

    need_encode = public - keep_from_base
    if need_encode:
        to_insert_by_id = {r["id"]: r for r in to_insert}
        new_sets: dict[str, dict[str, set[Any]]] = collections.defaultdict(lambda: collections.defaultdict(set))
        new_lists: dict[str, dict[str, list[Any]]] = collections.defaultdict(lambda: collections.defaultdict(list))
        for rid in sorted(need_encode):
            rec = to_insert_by_id.get(rid)
            if rec is None:
                rec = kb_migrate.rebuild(mem_conn, rid)
            if rid in links_lost_target and rid not in to_insert_by_id:
                rec = {
                    **rec,
                    "links": [l for l in (rec.get("links") or []) if l.get("target_id") not in removed_ids],
                }
            subject = kb_disc.node(rid)
            kind_map[subject] = rec["kind"]
            name = rec.get("name")
            if isinstance(name, str) and name != "":
                new_sets["label"][subject].add(name)
            status = rec.get("status")
            if status:
                new_sets["status"][subject].add(kb_disc.iri(kb_disc.concept("status", status)))
            for sid in rec.get("source_ids") or []:
                new_sets["source"][subject].add(kb_disc.node(sid))
            for lk in rec.get("links") or []:
                rel = lk.get("relation") or ""
                tid = lk.get("target_id") or ""
                if rel in kb_disc.LINKS or rel == "source":
                    new_sets[rel][subject].add(kb_disc.node(tid))
            for attr, val in (rec.get("attributes") or {}).items():
                if attr not in kb_disc.ATTRIBUTES:
                    continue
                how = kb_disc.ATTRIBUTES[attr]
                for item in kb_disc.exported(val, how):
                    if how == "json":
                        new_lists[attr][subject].append(item)
                    else:
                        new_sets[attr][subject].add(item)
        for pred, by_subj in new_sets.items():
            dst = facts.setdefault(pred, {})
            for subj, svals in by_subj.items():
                dst[subj] = sorted(svals)
        for pred, by_subj in new_lists.items():
            dst = facts.setdefault(pred, {})
            for subj, lvals in by_subj.items():
                dst[subj] = lvals

    g = object.__new__(kb_disc.Graph)
    g.kind = kind_map
    g.facts = facts
    g.public_ids = public
    return g


def base_bundle_cache_key(root: Path, base_db_key: str, papers_sha256: str) -> str:
    """Compute cache key for the persisted _BaseKnowledgeBaseCache and gold bundle metadata."""
    key_paths = [
        root / "kb" / "paper_pipeline.py",
        root / "kb" / "ground.py",
        root / "kb" / "grounding_rules.py",
        root / "kb" / "benchmark" / "stages.py",
        root / "kb" / "benchmark" / "common.py",
        root / "kb" / "benchmark" / "gold.py",
        root / "shared" / "omics" / "extract" / "metric-heading-rules.json",
    ]
    return sha256_canonical({
        "base_db_key": base_db_key,
        "papers_sha256": papers_sha256,
        "code_sha256": hash_files(key_paths, root),
        "py": f"{sys.version_info[0]}.{sys.version_info[1]}",
        "proto": pickle.HIGHEST_PROTOCOL,
    })[:32]


def base_bundle_paths(cache_dir: Path, bundle_key: str, root: Path) -> tuple[Path, Path]:
    base_cache_dir = cache_dir / "base_cache" / cache_root_tag(root)
    return base_cache_dir / f"{bundle_key}.meta.pkl", base_cache_dir / f"{bundle_key}.kb.pkl"


def _atomic_write_pickle(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        with open(tmp, "wb") as fh:
            pickle.dump(payload, fh, protocol=pickle.HIGHEST_PROTOCOL)
        tmp.replace(path)
    finally:
        if tmp.exists():
            tmp.unlink(missing_ok=True)


def load_base_meta_bundle(meta_path: Path) -> dict[str, Any] | None:
    if not meta_path.is_file():
        return None
    try:
        with open(meta_path, "rb") as fh:
            doc = pickle.load(fh)
        if isinstance(doc, dict) and "gold_bundles" in doc and "sources_by_id" in doc:
            return doc
    except (OSError, EOFError, pickle.UnpicklingError):
        return None
    return None


def build_and_save_base_bundle(
    *,
    root: Path,
    base_db_path: Path,
    snapshot: StoreSnapshot,
    all_papers: list[dict[str, Any]],
    meta_path: Path,
    kb_path: Path,
) -> tuple[dict[str, Any], _BaseKnowledgeBaseCache]:
    objs_by_sha, _ = load_archive_index(root)
    layer_containers = _load_layer_container_map(root)
    gold_bundles = {
        p["source_id"]: _build_paper_gold_bundle(p["source_id"], snapshot)
        for p in all_papers
    }
    meta_bundle: dict[str, Any] = {
        "sources_by_id": snapshot.sources_by_id,
        "objs_by_sha": objs_by_sha,
        "layer_containers": layer_containers,
        "gold_bundles": gold_bundles,
    }
    ro_conn = sqlite3.connect(f"file:{base_db_path}?mode=ro", uri=True)
    try:
        base_kb_cache = _BaseKnowledgeBaseCache(ro_conn)
    finally:
        ro_conn.close()
    _atomic_write_pickle(kb_path, base_kb_cache)
    _atomic_write_pickle(meta_path, meta_bundle)
    keep_names = {meta_path.name, kb_path.name}
    for old in meta_path.parent.glob("*.pkl"):
        if old.name not in keep_names:
            old.unlink(missing_ok=True)
    return meta_bundle, base_kb_cache


def _finding_sigs(
    results: list[kb_audit.AuditResult],
) -> dict[str, tuple[str, dict[tuple[str, tuple[str, ...]], dict[str, Any]]]]:
    out: dict[str, tuple[str, dict[tuple[str, tuple[str, ...]], dict[str, Any]]]] = {}
    for res in results:
        sigs = {
            (f.rule, tuple(f.record_ids)): {"rule": f.rule, "record_ids": f.record_ids, "action": f.action}
            for f in res.findings
        }
        out[res.audit_id] = (res.status, sigs)
    return out


def _execute_two_pass_batch_audit(
    *,
    mem_conn: sqlite3.Connection,
    root_dir: Path,
    records: list[dict[str, Any]],
    paper_source_ids: set[str] | frozenset[str],
) -> dict[str, Any]:
    """Batch audit of a run without caches: every audit before the insert and again after it, as kb/promote.py does."""
    proxy = IsolatedSqliteConnectionProxy(mem_conn)
    before_results = kb_audit.run_audits(proxy, root_dir)  # type: ignore[arg-type]
    mem_conn.execute("SAVEPOINT bench_audit")
    try:
        kb_promote.insert_records_into_db(proxy, root_dir, records, paper_source_ids=paper_source_ids)  # type: ignore[arg-type]
        after_results = kb_audit.run_audits(proxy, root_dir)  # type: ignore[arg-type]
    finally:
        mem_conn.execute("ROLLBACK TO SAVEPOINT bench_audit")
        mem_conn.execute("RELEASE SAVEPOINT bench_audit")

    b_map = _finding_sigs(before_results)
    a_map = _finding_sigs(after_results)
    new_findings: dict[str, list[dict[str, Any]]] = {}
    batch_ids = {r["id"] for r in records}
    for aid in sorted(a_map):
        _a_status, a_sigs = a_map[aid]
        _, b_sigs = b_map.get(aid, ("not checked", {}))
        added = [v for k, v in sorted(a_sigs.items()) if k not in b_sigs and (set(v["record_ids"]) & batch_ids)]
        if added:
            new_findings[aid] = added
    return {
        "checked": True,
        "new_findings": new_findings,
        "statuses": {aid: a_map[aid][0] for aid in sorted(a_map)},
    }


def _execute_worker_batch_audit(
    *,
    mem_conn: sqlite3.Connection,
    root_dir: Path,
    records: list[dict[str, Any]],
    paper_source_ids: set[str] | frozenset[str],
    removed_ids: set[str],
    cache_dir: Path | None,
    store_sha256: str,
    audit_code_hashes: dict[str, str] | None,
) -> tuple[dict[str, Any], str]:
    """Batch audit of the cached fast loop: after-first reduction and on-disk full/before memos.

    It returns the same report as _execute_two_pass_batch_audit with less work, so a run without
    caches does not use it: there the audit cost is part of what stage 7 measures.
    """
    full_path: Path | None = None
    before_path: Path | None = None
    if cache_dir is not None and store_sha256 and audit_code_hashes is not None:
        records_bytes = "".join(kb_promote.js_dumps(r) + "\n" for r in records).encode("utf-8")
        records_sha256 = sha256_bytes(records_bytes)
        work_data_sha256 = hash_writable_data_tree(root_dir)
        before_key = sha256_canonical({
            "v": 1,
            "store_sha256": store_sha256,
            "removed_ids": sorted(removed_ids),
            "work_data_sha256": work_data_sha256,
            "audit_closure_sha256": audit_code_hashes["audit_closure_sha256"],
            "report_shape_sha256": audit_code_hashes["report_shape_sha256"],
        })[:32]
        full_key = sha256_canonical({
            "before_key": before_key,
            "paper_source_ids": sorted(paper_source_ids),
            "records_sha256": records_sha256,
            "insert_src_sha256": audit_code_hashes["insert_src_sha256"],
        })[:32]
        audit_cache_dir = cache_dir / "audit"
        full_path = audit_cache_dir / f"full_{full_key}.json"
        before_path = audit_cache_dir / f"before_{before_key}.json"
        if full_path.is_file():
            touch_cache_entry(full_path)
            try:
                cached_report = json.loads(full_path.read_text(encoding="utf-8"))
                if (
                    isinstance(cached_report, dict)
                    and "checked" in cached_report
                    and "new_findings" in cached_report
                    and "statuses" in cached_report
                ):
                    return cached_report, "full_memo"
            except (OSError, json.JSONDecodeError):
                pass

    proxy = IsolatedSqliteConnectionProxy(mem_conn)
    # The memo keys do not cover files outside the work directory, so these inputs are pinned.
    audit_kwargs: dict[str, Any] = {
        "boards_path": root_dir / "_bench_absent" / "boards.json",
        "discrepancies_path": root_dir / "_bench_absent" / "discrepancies.json",
        "archive_cache": root_dir / "data" / "archive" / "cache",
    }
    mem_conn.execute("SAVEPOINT bench_audit")
    try:
        kb_promote.insert_records_into_db(
            proxy, root_dir, records, paper_source_ids=set(paper_source_ids)  # type: ignore[arg-type]
        )
        after_results = kb_audit.run_audits(proxy, root_dir, **audit_kwargs)  # type: ignore[arg-type]
    finally:
        mem_conn.execute("ROLLBACK TO SAVEPOINT bench_audit")
        mem_conn.execute("RELEASE SAVEPOINT bench_audit")

    a_map = _finding_sigs(after_results)
    batch_ids = {r["id"] for r in records}
    needed_aids = {
        aid
        for aid, (_status, sigs) in a_map.items()
        if any(set(v["record_ids"]) & batch_ids for v in sigs.values())
    }

    b_map: dict[str, tuple[str, dict[tuple[str, tuple[str, ...]], dict[str, Any]]]] = {}
    mode = "reduced"
    if needed_aids:
        cached_before: dict[str, Any] = {}
        if before_path is not None and before_path.is_file():
            touch_cache_entry(before_path)
            try:
                doc = json.loads(before_path.read_text(encoding="utf-8"))
                if isinstance(doc, dict):
                    cached_before = doc
            except (OSError, json.JSONDecodeError):
                cached_before = {}
        for aid in needed_aids:
            entry = cached_before.get(aid)
            if isinstance(entry, dict) and isinstance(entry.get("status"), str) and isinstance(entry.get("findings"), list):
                sigs = {
                    (item["rule"], tuple(item["record_ids"])): {
                        "rule": item["rule"],
                        "record_ids": item["record_ids"],
                        "action": item["action"],
                    }
                    for item in entry["findings"]
                }
                b_map[aid] = (entry["status"], sigs)

        missing_aids = needed_aids - set(b_map)
        if missing_aids:
            # Never call run_audits with an empty set: audit.py treats falsy only as all audits.
            before_partial = kb_audit.run_audits(proxy, root_dir, only=missing_aids, **audit_kwargs)  # type: ignore[arg-type]
            partial_map = _finding_sigs(before_partial)
            b_map.update(partial_map)
            if before_path is not None:
                merged_before = dict(cached_before)
                if before_path.is_file():
                    try:
                        disk_doc = json.loads(before_path.read_text(encoding="utf-8"))
                        if isinstance(disk_doc, dict):
                            merged_before.update(disk_doc)
                    except (OSError, json.JSONDecodeError):
                        pass
                for aid, (st, sigs) in partial_map.items():
                    merged_before[aid] = {
                        "status": st,
                        "findings": [sigs[k] for k in sorted(sigs)],
                    }
                atomic_write_json(before_path, merged_before, indent=None)
        elif before_path is not None:
            mode = "before_memo"

    new_findings: dict[str, list[dict[str, Any]]] = {}
    for aid in sorted(a_map):
        _a_status, a_sigs = a_map[aid]
        _, b_sigs = b_map.get(aid, ("not checked", {}))
        added = [v for k, v in sorted(a_sigs.items()) if k not in b_sigs and (set(v["record_ids"]) & batch_ids)]
        if added:
            new_findings[aid] = added
    report = {
        "checked": True,
        "new_findings": new_findings,
        "statuses": {aid: a_map[aid][0] for aid in sorted(a_map)},
    }
    if full_path is not None:
        atomic_write_json(full_path, report, indent=None)
    return report, mode


def _audit_code_hashes(root: Path) -> dict[str, str]:
    audit_files = python_import_closure([root / "kb" / "audit.py"], root)
    report_shape_src = "".join([
        inspect.getsource(_finding_sigs),
        inspect.getsource(_execute_worker_batch_audit),
    ])
    return {
        "audit_closure_sha256": hash_files(audit_files, root),
        "insert_src_sha256": sha256_bytes(inspect.getsource(kb_promote.insert_records_into_db).encode("utf-8")),
        "report_shape_sha256": sha256_bytes(report_shape_src.encode("utf-8")),
    }


def ingest_code_cache_key(root: Path, *, bench_date: str = BENCHMARK_DATE, use_ts: bool | None = None) -> str:
    """Compute once-per-run ingest key covering ingest code, TS/JSON trees, vocab, node lock, and tools.

    The TypeScript command line tools under scripts/ import from shared/ and lib/, so all three trees are hashed.
    """
    resolved_ts = (kb_ingest.tsx_bin() is not None) if use_ts is None else use_ts
    # When tsx is present, kb/ingest.py calls ts_extract_source and never kb_extract.
    exclude = {root / "kb" / "extract.py"} if resolved_ts else None
    py_files = python_import_closure(
        [root / "kb" / "ingest.py", root / "kb" / "identity.py"],
        root,
        exclude=exclude,
    )
    key_files: list[Path] = list(py_files)
    if not resolved_ts:
        key_files.append(root / "shared" / "omics" / "extract" / "metric-heading-rules.json")
    for base in (root / "scripts", root / "shared", root / "lib"):
        if base.is_dir():
            for dirpath, dirnames, filenames in os.walk(base, followlinks=True):
                dirnames[:] = sorted(d for d in dirnames if d != "__pycache__")
                for fname in sorted(filenames):
                    if fname.endswith((".ts", ".mts", ".mjs", ".json")):
                        key_files.append(Path(dirpath) / fname)
    for base in (root / "data" / "vocab", root / "data" / "ontology"):
        if base.is_dir():
            for dirpath, dirnames, filenames in os.walk(base, followlinks=True):
                dirnames.sort()
                for fname in sorted(filenames):
                    key_files.append(Path(dirpath) / fname)
    for rel in ("package.json", "package-lock.json", "tsconfig.json", "node_modules/.package-lock.json"):
        p = root / rel
        if p.is_file():
            key_files.append(p)
    return sha256_canonical({
        "v": 1,
        "use_ts": resolved_ts,
        "bench_date": bench_date,
        "tool_versions": kb_ingest.tool_versions(resolved_ts, True),
        "files_sha256": hash_files(key_files, root),
    })[:32]


def _ingest_paper_cache_key(
    *,
    ingest_code_key: str,
    source_id: str,
    archive_key: str,
    rel_target: str,
    obj_meta: dict[str, Any],
    raw_sha256: str,
) -> str:
    return sha256_canonical({
        "v": 1,
        "ingest_code_key": ingest_code_key,
        "source_id": source_id,
        "archive_key": archive_key,
        "rel_target": rel_target,
        "obj_meta": obj_meta,
        "raw_sha256": raw_sha256,
    })[:32]


def _is_allowed_ingest_rel(rel_p: str) -> bool:
    if not rel_p or rel_p.startswith("/") or "\\" in rel_p:
        return False
    parts = rel_p.split("/")
    if any(part in ("", ".", "..") for part in parts):
        return False
    if rel_p in ("out/ingest.json", "out/candidates.jsonl"):
        return True
    return any(rel_p.startswith(f"{sub}/") for sub in WRITABLE_DATA_SUBDIRS)


def _restore_ingest_cache(
    entry_dir: Path,
    *,
    out_dir: Path,
    work_dir: Path,
    expected_key: str,
) -> bool:
    """Restore verified ingest outputs from cache entry; return False on any missing/corrupt data."""
    manifest_path = entry_dir / "manifest.json"
    if not manifest_path.is_file():
        return False
    touch_cache_entry(entry_dir)
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    if not isinstance(manifest, dict) or manifest.get("ingest_key") != expected_key:
        return False
    files = manifest.get("files")
    if not isinstance(files, dict):
        return False
    if "out/ingest.json" not in files or "out/candidates.jsonl" not in files:
        return False

    loaded: dict[str, bytes] = {}
    for rel_p, exp_sha in files.items():
        if not isinstance(rel_p, str) or not isinstance(exp_sha, str) or not _is_allowed_ingest_rel(rel_p):
            return False
        src = entry_dir / rel_p
        if not src.is_file() or src.is_symlink():
            return False
        try:
            raw = src.read_bytes()
        except OSError:
            return False
        if sha256_bytes(raw) != exp_sha:
            return False
        loaded[rel_p] = raw

    try:
        ingest_doc = json.loads(loaded["out/ingest.json"].decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return False
    if not isinstance(ingest_doc, dict) or ingest_doc.get("candidates_sha256") != files["out/candidates.jsonl"]:
        return False

    out_dir.mkdir(parents=True, exist_ok=True)
    for rel_p, raw in loaded.items():
        if rel_p.startswith("out/"):
            dst = out_dir / rel_p[len("out/"):]
        else:
            dst = work_dir / rel_p
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.write_bytes(raw)
    return True


class IngestTimeoutError(RuntimeError):
    """A normal run stops on an ingest timeout: a timed-out step gives a different output,
    which would otherwise be scored and counted as a repeatability failure."""


def _ingest_timeout_error(source_id: str, detail: str, split: str | None) -> IngestTimeoutError:
    # CI logs are public, so a held-back paper is never named.
    who = "a held-back paper" if split in (None, "test") else source_id
    return IngestTimeoutError(f"ingest of {who} timed out ({detail}); rerun on a less loaded machine")


def _mentions_timeout(row: Any) -> bool:
    return _timeout_text(row) is not None


def _timeout_text(row: Any) -> str | None:
    if not isinstance(row, dict):
        return None
    for val in row.values():
        if isinstance(val, str):
            low = val.lower()
            if "etimedout" in low or "timed out" in low:
                return val[:300]
    return None


def _ingest_run_saw_timeout(ingest_doc: dict[str, Any], work_dir: Path) -> bool:
    return _ingest_timeout_detail(ingest_doc, work_dir) is not None


def _ingest_timeout_detail(ingest_doc: dict[str, Any], work_dir: Path) -> str | None:
    """The text of the first ingest step that timed out in this run, or None.

    ingest.json lists a failed member as a refusal only when the object produced no layer
    and no other refusal, so the per-member rows in unsupported.jsonl are read as well.
    The work directory starts empty, so every row there comes from this run.
    """
    for ref in ingest_doc.get("refusals") or []:
        text = _timeout_text(ref)
        if text is not None:
            return text
    unsupported = work_dir / "data" / "omics" / "layers" / "unsupported.jsonl"
    try:
        lines = unsupported.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    for line in lines:
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            low = line.lower()
            if "etimedout" in low or "timed out" in low:
                return line[:300]
            continue
        text = _timeout_text(row)
        if text is not None:
            return text
    return None


def _discard_ingest_cache_entry(entry_dir: Path) -> None:
    """Remove an entry that failed verification so the next save can replace it."""
    if not entry_dir.exists():
        return
    doomed = entry_dir.parent / f".bad.{entry_dir.name}.{os.getpid()}"
    shutil.rmtree(doomed, ignore_errors=True)
    try:
        entry_dir.rename(doomed)
    except OSError:
        return
    shutil.rmtree(doomed, ignore_errors=True)


def _save_ingest_cache(
    entry_dir: Path,
    *,
    out_dir: Path,
    work_dir: Path,
    ingest_key: str,
) -> None:
    """Atomically write ingest outputs and writable work_dir/data subtree into cache with SHA-256 manifest."""
    ingest_path = out_dir / "ingest.json"
    cand_path = out_dir / "candidates.jsonl"
    if not ingest_path.is_file() or not cand_path.is_file():
        return
    try:
        ingest_bytes = ingest_path.read_bytes()
        cand_bytes = cand_path.read_bytes()
        ingest_doc = json.loads(ingest_bytes.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return
    cand_sha = sha256_bytes(cand_bytes)
    if not isinstance(ingest_doc, dict) or ingest_doc.get("candidates_sha256") != cand_sha:
        return
    if _ingest_run_saw_timeout(ingest_doc, work_dir):
        return

    entry_dir.parent.mkdir(parents=True, exist_ok=True)
    staging_dir = entry_dir.parent / f".tmp.{ingest_key}.{os.getpid()}"
    shutil.rmtree(staging_dir, ignore_errors=True)
    try:
        (staging_dir / "out").mkdir(parents=True, exist_ok=True)
        (staging_dir / "out" / "ingest.json").write_bytes(ingest_bytes)
        (staging_dir / "out" / "candidates.jsonl").write_bytes(cand_bytes)
        files: dict[str, str] = {
            "out/ingest.json": sha256_bytes(ingest_bytes),
            "out/candidates.jsonl": cand_sha,
        }
        for sub in WRITABLE_DATA_SUBDIRS:
            base = work_dir / sub
            if not base.is_dir():
                continue
            for dirpath, dirnames, filenames in os.walk(base):
                dirnames.sort()
                for fname in sorted(filenames):
                    src = Path(dirpath) / fname
                    if not src.is_file() or src.is_symlink():
                        continue
                    rel_p = src.relative_to(work_dir).as_posix()
                    raw = src.read_bytes()
                    dst = staging_dir / rel_p
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    dst.write_bytes(raw)
                    files[rel_p] = sha256_bytes(raw)
        atomic_write_json(
            staging_dir / "manifest.json",
            {
                "schema_version": 1,
                "ingest_key": ingest_key,
                "candidates_sha256": cand_sha,
                "files": files,
            },
            indent=None,
        )
        try:
            staging_dir.rename(entry_dir)
        except OSError:
            if not entry_dir.is_dir():
                raise
    finally:
        if staging_dir.exists():
            shutil.rmtree(staging_dir, ignore_errors=True)


class _WorkerContext:
    """Per-process reusable in-memory SQLite database and parsed base caches."""

    def __init__(
        self,
        *,
        root: Path,
        base_db_path: Path,
        sources_by_id: dict[str, dict[str, Any]],
        objs_by_sha: dict[str, dict[str, Any]],
        load_disc_cache: bool = False,
        base_kb_cache: _BaseKnowledgeBaseCache | None = None,
        base_kb_cache_path: Path | None = None,
        layer_containers: dict[str, str] | None = None,
        cache_dir: Path | None = None,
        store_sha256: str = "",
        audit_code_hashes: dict[str, str] | None = None,
        ingest_code_key: str = "",
    ) -> None:
        self.root = root
        self.mem_conn = clone_sqlite_to_memory(base_db_path)
        if base_kb_cache is not None:
            self.base_kb_cache = base_kb_cache
        elif base_kb_cache_path is not None and base_kb_cache_path.is_file():
            with open(base_kb_cache_path, "rb") as fh:
                self.base_kb_cache = pickle.load(fh)
        else:
            self.base_kb_cache = _BaseKnowledgeBaseCache(self.mem_conn)
        self.base_disc_cache: _BaseDiscCache | None = _BaseDiscCache(self.mem_conn) if load_disc_cache else None
        self.sources_by_id = sources_by_id
        self.objs_by_sha = objs_by_sha
        self.layer_containers = layer_containers if layer_containers is not None else _load_layer_container_map(root)
        self.cache_dir = cache_dir
        self.store_sha256 = store_sha256
        if audit_code_hashes is not None:
            self.audit_code_hashes: dict[str, str] | None = audit_code_hashes
        elif cache_dir is not None and store_sha256:
            self.audit_code_hashes = _audit_code_hashes(root)
        else:
            self.audit_code_hashes = None
        if ingest_code_key:
            self.ingest_code_key = ingest_code_key
        elif cache_dir is not None:
            self.ingest_code_key = ingest_code_cache_key(root)
        else:
            self.ingest_code_key = ""

    def ensure_disc_cache(self) -> _BaseDiscCache:
        if self.base_disc_cache is None:
            self.base_disc_cache = _BaseDiscCache(self.mem_conn)
        return self.base_disc_cache

    def close(self) -> None:
        self.mem_conn.close()


_POOL_WORKER_CTX: _WorkerContext | None = None


def _init_pool_worker(
    root: Path,
    base_db_path: Path,
    sources_by_id: dict[str, dict[str, Any]],
    objs_by_sha: dict[str, dict[str, Any]],
    load_disc_cache: bool,
    base_kb_cache_path: Path | None = None,
    layer_containers: dict[str, str] | None = None,
    cache_dir: Path | None = None,
    store_sha256: str = "",
    audit_code_hashes: dict[str, str] | None = None,
    ingest_code_key: str = "",
) -> None:
    global _POOL_WORKER_CTX
    _POOL_WORKER_CTX = _WorkerContext(
        root=root,
        base_db_path=base_db_path,
        sources_by_id=sources_by_id,
        objs_by_sha=objs_by_sha,
        load_disc_cache=load_disc_cache,
        base_kb_cache_path=base_kb_cache_path,
        layer_containers=layer_containers,
        cache_dir=cache_dir,
        store_sha256=store_sha256,
        audit_code_hashes=audit_code_hashes,
        ingest_code_key=ingest_code_key,
    )


@contextmanager
def _patch_worker_db(
    worker_ctx: _WorkerContext,
    db_sentinel: Path,
    removed_ids: set[str],
    audit_modes: list[str] | None = None,
):
    """Route pipeline DB reads and batch audit through worker_ctx.mem_conn inside a SAVEPOINT."""
    orig_records_cls = kb_promote.kb_queries.Records
    orig_open_kb = kb_pp._open_kb_connection
    orig_kb_index_cls = kb_pp.KnowledgeBaseIndex
    orig_batch_audit = kb_promote._run_batch_audit
    mem_conn = worker_ctx.mem_conn
    sentinel_resolved = db_sentinel.resolve()

    def _matches_sentinel(raw_path: str | Path | None) -> bool:
        if raw_path is None:
            return False
        try:
            return Path(raw_path).resolve() == sentinel_resolved
        except OSError:
            return Path(raw_path) == db_sentinel

    class _WorkerRecords(orig_records_cls):  # type: ignore[misc, valid-type]
        def __init__(self, db_path: str = "kb/build/kb.sqlite", discrepancies: str | None = None) -> None:
            if _matches_sentinel(db_path):
                self.db_path = db_path
                self.discrepancies_path = discrepancies
                self.db = IsolatedSqliteConnectionProxy(mem_conn)  # type: ignore[assignment]
                mapping = json.loads((kb_queries.ROOT / "data" / "ontology" / "mapping.json").read_text("utf-8"))
                prefixes = {**mapping["prefixes"], **kb_queries.PREFIXES, "skos": "http://www.w3.org/2004/02/skos/core#"}
                self.prefixes = prefixes
                self.namespaces = sorted(((ns, p) for p, ns in prefixes.items()), key=lambda x: -len(x[0]))
                self.kind_class = {kind: entry["types"][0] for kind, entry in mapping["classes"].items()}
            else:
                super().__init__(db_path, discrepancies=discrepancies)

    def _worker_open_kb(root_dir: Path, db_path: Path | None):
        if _matches_sentinel(db_path):
            return IsolatedSqliteConnectionProxy(mem_conn), None
        return orig_open_kb(root_dir, db_path)

    class _FastKnowledgeBaseIndex(orig_kb_index_cls):  # type: ignore[misc, valid-type]
        def __init__(self, conn: sqlite3.Connection, current_study_key: str) -> None:
            if getattr(conn, "_conn", None) is mem_conn or conn is mem_conn:
                _populate_fast_kb_index(self, worker_ctx.base_kb_cache, conn, current_study_key, removed_ids)
            else:
                super().__init__(conn, current_study_key)

    def _worker_batch_audit(
        db_path: Path,
        root_dir: Path,
        records: list[dict[str, Any]],
        *,
        paper_source_ids: set[str] = frozenset(),
    ) -> dict[str, Any]:
        if not _matches_sentinel(db_path):
            return orig_batch_audit(db_path, root_dir, records, paper_source_ids=paper_source_ids)
        if worker_ctx.cache_dir is None:
            return _execute_two_pass_batch_audit(
                mem_conn=mem_conn, root_dir=root_dir, records=records, paper_source_ids=paper_source_ids
            )
        report, mode = _execute_worker_batch_audit(
            mem_conn=mem_conn,
            root_dir=root_dir,
            records=records,
            paper_source_ids=paper_source_ids,
            removed_ids=removed_ids,
            cache_dir=worker_ctx.cache_dir,
            store_sha256=worker_ctx.store_sha256,
            audit_code_hashes=worker_ctx.audit_code_hashes,
        )
        if audit_modes is not None:
            audit_modes.append(mode)
        return report

    kb_promote.kb_queries.Records = _WorkerRecords  # type: ignore[misc]
    kb_pp._open_kb_connection = _worker_open_kb
    kb_pp.KnowledgeBaseIndex = _FastKnowledgeBaseIndex  # type: ignore[misc]
    kb_promote._run_batch_audit = _worker_batch_audit
    try:
        yield
    finally:
        kb_promote.kb_queries.Records = orig_records_cls  # type: ignore[misc]
        kb_pp._open_kb_connection = orig_open_kb
        kb_pp.KnowledgeBaseIndex = orig_kb_index_cls  # type: ignore[misc]
        kb_promote._run_batch_audit = orig_batch_audit


def _build_paper_gold_bundle(sid: str, snapshot: StoreSnapshot) -> dict[str, Any]:
    all_checked = [r for r in snapshot.results_by_source.get(sid, []) if r.get("status") in ("source_checked", "reproduced")]
    gold_results = snapshot.checked_gold_results(sid)
    attachments_by_id = {r["id"]: _extract_store_attachment(r, snapshot) for r in gold_results}
    return {
        "study_sources": sorted(snapshot.study_companion_sources({sid})),
        "excluded_promoted": len(all_checked) - len(gold_results),
        "gold_results": gold_results,
        "attachments_by_id": attachments_by_id,
    }


def _run_paper_pipeline_isolated(
    *,
    root: Path,
    base_db_path: Path,
    snapshot: StoreSnapshot | None = None,
    source_id: str,
    archive_key: str,
    raw_bytes: bytes,
    obj_meta: dict[str, Any],
    run_dir: Path,
    strip_sources: set[str] | None = None,
    study_sources_override: set[str] | None = None,
    worker_ctx: _WorkerContext | None = None,
    measure_memory: bool = True,
) -> dict[str, Any]:
    work_dir = run_dir / "work"
    out_dir = run_dir / "out"
    mem_conn = worker_ctx.mem_conn if worker_ctx is not None else None
    if mem_conn is not None:
        mem_conn.execute("SAVEPOINT bench_paper")
    rollback_s = 0.0
    try:
        t_prep0 = time.perf_counter()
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
            study_sources_override=study_sources_override,
            mem_conn=mem_conn,
        )
        t_prep = time.perf_counter() - t_prep0

        ingest_key = ""
        ingest_entry_dir: Path | None = None
        ingest_cached: bool | None = None
        ingest_hit = False
        if (
            worker_ctx is not None
            and worker_ctx.cache_dir is not None
            and worker_ctx.ingest_code_key
            and not os.environ.get("ARCHIVE_CACHE")
        ):
            ingest_key = _ingest_paper_cache_key(
                ingest_code_key=worker_ctx.ingest_code_key,
                source_id=source_id,
                archive_key=archive_key,
                rel_target=rel_target,
                obj_meta=obj_meta,
                raw_sha256=sha256_bytes(raw_bytes),
            )
            ingest_entry_dir = worker_ctx.cache_dir / "ingest" / ingest_key
            ingest_hit = _restore_ingest_cache(
                ingest_entry_dir,
                out_dir=out_dir,
                work_dir=work_dir,
                expected_key=ingest_key,
            )
            ingest_cached = ingest_hit
            if not ingest_hit:
                _discard_ingest_cache_entry(ingest_entry_dir)

        peak_bytes = 0
        if measure_memory:
            tracemalloc.start()
        t0 = time.perf_counter()
        audit_modes: list[str] = []
        patch_ctx = (
            _patch_worker_db(worker_ctx, db_path, removed_ids, audit_modes=audit_modes)
            if worker_ctx is not None
            else nullcontext()
        )
        try:
            with patch_ctx:
                with _time_pipeline_substeps() as sub_t:
                    receipt = kb_pp.run_paper_pipeline(
                        target=None if ingest_hit else rel_target,
                        ingest_dir=out_dir if ingest_hit else None,
                        out_dir=out_dir,
                        root=work_dir,
                        db_path=db_path,
                        date_str=BENCHMARK_DATE,
                        store_commit="",
                    )
        finally:
            elapsed_s = time.perf_counter() - t0
            if measure_memory:
                _, peak_bytes = tracemalloc.get_traced_memory()
                tracemalloc.stop()

        if ingest_entry_dir is not None and not ingest_hit:
            _save_ingest_cache(
                ingest_entry_dir,
                out_dir=out_dir,
                work_dir=work_dir,
                ingest_key=ingest_key,
            )
    finally:
        if mem_conn is not None:
            t_rb0 = time.perf_counter()
            mem_conn.execute("ROLLBACK TO SAVEPOINT bench_paper")
            mem_conn.execute("RELEASE SAVEPOINT bench_paper")
            rollback_s = time.perf_counter() - t_rb0

    ingest_json = json.loads((out_dir / "ingest.json").read_text(encoding="utf-8"))
    ingest_timeout = _ingest_timeout_detail(ingest_json, work_dir)
    candidates = [
        json.loads(l) for l in (out_dir / "candidates.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()
    ]
    batch_records = [
        json.loads(l) for l in (out_dir / "batch.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()
    ]
    promote_path = out_dir / "promote.json"
    promote_json = json.loads(promote_path.read_text(encoding="utf-8")) if promote_path.is_file() else {}
    linked_records = [
        json.loads(l) for l in (out_dir / "linked_batch.jsonl").read_text(encoding="utf-8").splitlines() if l.strip()
    ]
    ingest_source_ids = [
        str(s["source_id"])
        for s in (ingest_json.get("sources") or [])
        if isinstance(s, dict) and s.get("source_id")
    ]
    source_records = load_work_dir_source_records(
        work_dir,
        snapshot=snapshot,
        source_ids=set(ingest_source_ids),
    )
    if snapshot is None and worker_ctx is not None:
        have_src = {r["id"] for r in source_records}
        for isid in sorted(set(ingest_source_ids)):
            if isid not in have_src and isid in worker_ctx.sources_by_id:
                source_records.append(worker_ctx.sources_by_id[isid])
        source_records.sort(key=lambda r: r["id"])

    # Tool-agnostic hash excludes ingest tool_versions (python minor version).
    tool_agnostic_summary = {
        "candidates_sha256": ingest_json.get("candidates_sha256", ""),
        "promote_batch_sha256": receipt["promote"].get("batch_sha256", ""),
        "grounding_changes_sha256": receipt["grounding"].get("grounding_changes_sha256", ""),
        "linked_batch_sha256": receipt["grounding"].get("linked_batch_sha256", ""),
        "qc_findings": receipt.get("qc_findings", []),
    }

    breakdown_s = {
        "workspace_prep": round(t_prep, 4),
        "ingest": round(sub_t["ingest"], 4),
        "promote": round(sub_t["promote"], 4),
        "kb_index": round(sub_t["kb_index"], 4),
        "ground": round(sub_t["ground"], 4),
        "qc": round(sub_t["qc"], 4),
        "rollback": round(rollback_s, 4),
    }

    audit_cached: bool | None = None
    audit_mode: str | None = None
    if audit_modes:
        audit_cached = all(m == "full_memo" for m in audit_modes)
        audit_mode = audit_modes[-1]

    return {
        "receipt": receipt,
        "ingest_json": ingest_json,
        "candidates": candidates,
        "batch_records": batch_records,
        "promote_json": promote_json,
        "linked_records": linked_records,
        "source_records": source_records,
        "ingest_source_ids": ingest_source_ids,
        "removed_ids": removed_ids,
        "db_path": db_path,
        "work_dir": work_dir,
        "elapsed_s": round(elapsed_s, 4),
        "total_with_prep_s": round(elapsed_s + t_prep, 4),
        "breakdown_s": breakdown_s,
        "peak_py_mb": round(peak_bytes / (1024.0 * 1024.0), 3),
        "ingest_cached": ingest_cached,
        "ingest_timeout": ingest_timeout,
        "audit_cached": audit_cached,
        "audit_mode": audit_mode,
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


def _evaluate_single_paper(
    *,
    paper: dict[str, Any],
    root: Path,
    base_db_path: Path,
    snapshot: StoreSnapshot | None = None,
    objs_by_sha: dict[str, dict[str, Any]] | None = None,
    scratch_dir: Path,
    repeats: int,
    input_hash: str,
    measure_memory: bool = True,
    worker_ctx: _WorkerContext | None = None,
    gold_bundle: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sid = paper["source_id"]
    stratum = paper["stratum"]
    split = paper["split"]
    key = paper["archive_key"]
    raw_bytes = read_archive_bytes(key, root)
    if objs_by_sha is None:
        objs_by_sha = worker_ctx.objs_by_sha if worker_ctx is not None else {}
    obj_meta = objs_by_sha.get(key, {"sha256": key, "media_type": paper.get("media_type", ""), "origin": paper.get("origin", "")})

    if raw_bytes is None:
        return {
            "source_id": sid,
            "split": split,
            "stratum": stratum,
            "input_hash": input_hash,
            "cache_missing": True,
            "worker_peak_rss_mb": round(_peak_rss_mb(), 3),
            "stage1_paper": {
                "source_id": sid,
                "split": split,
                "stratum": stratum,
                "tables": 0,
                "candidates": 0,
                "zero_yield_reason": "cache_missing",
            },
        }

    if gold_bundle is None:
        assert snapshot is not None
        gold_bundle = _build_paper_gold_bundle(sid, snapshot)
    study_sources_override = set(gold_bundle["study_sources"])

    def _run_once(run_dir: Path, *, measure_mem: bool) -> dict[str, Any]:
        return _run_paper_pipeline_isolated(
            root=root,
            base_db_path=base_db_path,
            snapshot=snapshot,
            source_id=sid,
            archive_key=key,
            raw_bytes=raw_bytes,
            obj_meta=obj_meta,
            run_dir=run_dir,
            study_sources_override=study_sources_override,
            worker_ctx=worker_ctx,
            measure_memory=measure_mem,
        )

    run_dir_1 = scratch_dir / "papers" / sid / "run1"
    res1 = _run_once(run_dir_1, measure_mem=measure_memory)
    # Only the cached fast loop retries a timed-out ingest, once, so that a slow machine does
    # not leave a paper uncached. The normal path keeps the first attempt, which stages 6 and 7 measure.
    ingest_timeout_retried = False
    if worker_ctx is not None and worker_ctx.cache_dir is not None and res1["ingest_timeout"]:
        shutil.rmtree(run_dir_1, ignore_errors=True)
        res1 = _run_once(run_dir_1, measure_mem=measure_memory)
        ingest_timeout_retried = True
    if res1["ingest_timeout"]:
        raise _ingest_timeout_error(sid, str(res1["ingest_timeout"]), split)

    repeat_checked = 0
    repeat_equal = 0
    repeat_mismatch: dict[str, Any] | None = None
    repeat_by_step: dict[str, tuple[bool, bool]] = {
        "extraction": (False, False),
        "promotion": (False, False),
        "grounding": (False, False),
    }
    repeat_elapsed_s = 0.0
    if repeats >= 2:
        run_dir_2 = scratch_dir / "papers" / sid / "run2"
        res2 = _run_once(run_dir_2, measure_mem=False)
        if res2["ingest_timeout"]:
            raise _ingest_timeout_error(sid, str(res2["ingest_timeout"]), split)
        repeat_elapsed_s = res2["total_with_prep_s"]
        repeat_checked = 1
        h1, h2 = res1["hashes"], res2["hashes"]
        diff_fields = [k for k in h1 if h1[k] != h2[k]]
        if not diff_fields:
            repeat_equal = 1
        else:
            repeat_mismatch = {"source_id": sid, "diff_fields": diff_fields}

        ext_has = h1.get("candidates_sha256", "") not in ("", EMPTY_SHA256)
        ext_eq = ext_has and (h1.get("candidates_sha256") == h2.get("candidates_sha256"))
        pro_has = h1.get("promote_batch_sha256", "") not in ("", EMPTY_SHA256)
        pro_eq = pro_has and (h1.get("promote_batch_sha256") == h2.get("promote_batch_sha256"))
        gnd_has = h1.get("linked_batch_sha256", "") not in ("", EMPTY_SHA256)
        gnd_eq = gnd_has and (
            h1.get("linked_batch_sha256") == h2.get("linked_batch_sha256")
            and h1.get("grounding_changes_sha256") == h2.get("grounding_changes_sha256")
        )
        repeat_by_step = {
            "extraction": (ext_has, ext_eq),
            "promotion": (pro_has, pro_eq),
            "grounding": (gnd_has, gnd_eq),
        }
        shutil.rmtree(run_dir_2, ignore_errors=True)

    shutil.rmtree(run_dir_1, ignore_errors=True)

    paper_hash_entry = {
        "split": split,
        "stratum": stratum,
        "archive_key": key,
        **res1["hashes"],
    }

    kept_cells = int(res1["receipt"]["promote"]["kept_cells"])
    promoted_cache_entry: dict[str, Any] | None = None
    if not is_massspecgym_source(sid) and kept_cells > 0:
        promoted_cache_entry = {
            "split": split,
            "paper": paper,
            "batch_records": res1["batch_records"],
            "linked_records": res1["linked_records"],
            "source_records": res1["source_records"],
            "ingest_source_ids": res1["ingest_source_ids"],
            "qc_findings": res1["receipt"]["qc_findings"],
            "removed_ids": sorted(res1["removed_ids"]),
        }

    cost_row = {
        "source_id": sid,
        "split": split,
        "stratum": stratum,
        "elapsed_s": res1["elapsed_s"],
        "total_with_prep_s": res1["total_with_prep_s"],
        "repeat_elapsed_s": round(repeat_elapsed_s, 4),
        "breakdown_s": res1["breakdown_s"],
        "peak_py_mb": res1["peak_py_mb"],
        "candidates": res1["receipt"]["ingest"]["candidate_cells"],
        "kept_cells": kept_cells,
    }
    if res1.get("ingest_cached") is not None:
        cost_row["ingest_cached"] = res1["ingest_cached"]
    if ingest_timeout_retried:
        cost_row["ingest_timeout_retried"] = True
    if res1.get("audit_cached") is not None:
        cost_row["audit_cached"] = res1["audit_cached"]
        cost_row["audit_mode"] = res1["audit_mode"]

    tables_n = int(res1["receipt"]["ingest"]["tables"])
    cands_n = int(res1["receipt"]["ingest"]["candidate_cells"])
    z_reason = None if cands_n > 0 else _classify_zero_yield(paper, raw_bytes, obj_meta, res1["ingest_json"])
    stage1_paper = {
        "source_id": sid,
        "split": split,
        "stratum": stratum,
        "tables": tables_n,
        "candidates": cands_n,
        "zero_yield_reason": z_reason,
    }

    gold_results = gold_bundle["gold_results"]
    excluded_promoted = int(gold_bundle["excluded_promoted"])

    container_map = worker_ctx.layer_containers if worker_ctx is not None else _load_layer_container_map(root)
    src_rec = (
        worker_ctx.sources_by_id.get(sid, {})
        if worker_ctx is not None
        else (snapshot.sources_by_id.get(sid, {}) if snapshot is not None else {})
    )
    is_open_access = _is_open_access_source(obj_meta, src_rec)

    cands = res1["candidates"]
    t_score0 = time.perf_counter()
    pairing = _pair_paper_cells(gold_results, cands, container_map)
    matches_for_paper = pairing["matches"]
    used_cand_indices = pairing["used_cand_indices"]
    paper_matched_exact = sum(1 for _s, _c, mk, _mb in matches_for_paper if mk == "exact_printed")
    paper_matched_equiv = sum(1 for _s, _c, mk, _mb in matches_for_paper if mk == "numeric_equivalent")
    paper_pos_matched = int(pairing["position_matched"])
    paper_unique_matched = int(pairing["unique_value_matched"])
    paper_ambiguous = int(pairing["ambiguous"])
    paper_same_row_col_diff = int(pairing["same_row_value_col_differs"])
    paper_row_lost = int(pairing["value_found_row_lost"])
    paper_unparsed_locators = pairing["unparsed_locators"]

    paper_gold_n = len(gold_results)
    paper_matched_total = len(matches_for_paper)
    per_paper_cell_row = {
        "source_id": sid,
        "split": split,
        "stratum": stratum,
        "gold_results": paper_gold_n,
        "pipeline_candidates": len(cands),
        "matched_exact_printed": paper_matched_exact,
        "matched_total": paper_matched_total,
        "position_matched": paper_pos_matched,
        "unique_value_matched": paper_unique_matched,
        "ambiguous": paper_ambiguous,
        "same_row_value_col_differs": paper_same_row_col_diff,
        "value_found_row_lost": paper_row_lost,
        "unparsed_gold_locators": len(paper_unparsed_locators),
        "recall_exact": round(paper_matched_exact / paper_gold_n, 4) if paper_gold_n else 0.0,
        "recall_position_matched": round(paper_pos_matched / paper_gold_n, 4) if paper_gold_n else 0.0,
        "recall_unique_value": round(paper_unique_matched / paper_gold_n, 4) if paper_gold_n else 0.0,
        "recall_numeric_equiv": round(paper_matched_total / paper_gold_n, 4) if paper_gold_n else 0.0,
    }

    unmatched_pool_rows: list[dict[str, Any]] = []
    for idx_c, cand in enumerate(cands):
        if idx_c not in used_cand_indices:
            row_u: dict[str, Any] = {
                "pool": "unmatched_raw_candidate",
                "source_id": sid,
                "doi": paper["doi"],
                "split": split,
                "stratum": stratum,
                "open_access": is_open_access,
                "candidate_id": cand.get("candidate_id"),
                "source_locator": cand.get("source_locator"),
                "printed_value": cand.get("printed_value"),
                "numeric_value": cand.get("numeric_value"),
                "metric_decided": (cand.get("metric") or {}).get("decided"),
                "model_printed": (cand.get("model") or {}).get("printed"),
            }
            if is_open_access:
                row_u["table_text"] = _table_context_snippet(cand)
            unmatched_pool_rows.append(row_u)

    # Index promote.json drop reasons and kept candidate-to-result mappings.
    promote_json = res1.get("promote_json") or {}
    drop_reason_by_cid, shape_reason_by_tidx, promoted_cid_by_resid = _index_promote_report(promote_json)

    # Stage 3 scores grounded output (`linked_records` after ground_promoted_batch).
    scored_records = res1["linked_records"] if res1["linked_records"] else res1["batch_records"]
    prom_by_id = {r["id"]: r for r in scored_records}
    prom_results_by_key: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    prom_results_by_cid: dict[str, dict[str, Any]] = {}
    for r in scored_records:
        if r.get("kind") != "result":
            continue
        attrs = r.get("attributes") or {}
        loc = str(attrs.get("source_locator") or "")
        pv = _norm_printed(str(attrs.get("printed_value") or ""))
        prom_results_by_key[(loc, pv)].append(r)
        cid_k = promoted_cid_by_resid.get(r["id"])
        if cid_k:
            prom_results_by_cid[cid_k] = r

    attach_fields = ("reported_name", "metric", "direction", "unit")
    attach_counts: dict[str, dict[str, int]] = {
        f: {"compared": 0, "agree": 0, "disagree": 0, "both_missing": 0, "store_only": 0, "pipeline_only": 0}
        for f in attach_fields
    }
    dataset_linked_count = 0
    matched_cells_count = 0
    matched_and_promoted = 0
    dropped_in_promote = 0
    drop_reasons_paper: collections.Counter[str] = collections.Counter()
    drop_reasons_exact_paper: collections.Counter[str] = collections.Counter()
    disagreements_rows: list[dict[str, Any]] = []
    used_prom_ids: set[str] = set()

    for s_rec, cand, _mk, _mb in matches_for_paper:
        matched_cells_count += 1
        c_loc = str(cand.get("source_locator") or (cand.get("locator") or {}).get("printed") or "")
        c_pv = _norm_printed(str(cand.get("printed_value") or ""))
        cid_val = str(cand.get("candidate_id") or "")
        prom_match = prom_results_by_cid.get(cid_val)
        if prom_match is not None and prom_match["id"] in used_prom_ids:
            prom_match = None
        if prom_match is None:
            for pr in prom_results_by_key.get((c_loc, c_pv), []):
                if pr["id"] not in used_prom_ids:
                    prom_match = pr
                    break
        if prom_match is None:
            for pr in scored_records:
                if pr.get("kind") != "result" or pr["id"] in used_prom_ids:
                    continue
                pattrs = pr.get("attributes") or {}
                if pattrs.get("source_locator") == c_loc:
                    prom_match = pr
                    break
        if prom_match is None:
            dropped_in_promote += 1
            raw_reason = drop_reason_by_cid.get(cid_val)
            if not raw_reason:
                tidx = (cand.get("anchor") or {}).get("table_index")
                if tidx is not None and int(tidx) in shape_reason_by_tidx:
                    raw_reason = shape_reason_by_tidx[int(tidx)]
                else:
                    raw_reason = "not_in_promoted_output"
            drop_reasons_exact_paper[raw_reason] += 1
            drop_reasons_paper[_drop_reason_bucket(raw_reason)] += 1
            continue

        used_prom_ids.add(prom_match["id"])
        matched_and_promoted += 1
        s_fields = gold_bundle["attachments_by_id"][s_rec["id"]]
        p_fields = _extract_promoted_attachment(prom_match, prom_by_id)
        if p_fields.get("dataset_linked_targets"):
            dataset_linked_count += 1
        for field in attach_fields:
            st = attach_counts[field]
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
                row_d: dict[str, Any] = {
                    "source_id": sid,
                    "split": split,
                    "stratum": stratum,
                    "open_access": is_open_access,
                    "field": field,
                    "store_result_id": s_rec["id"],
                    "promoted_result_id": prom_match["id"],
                    "store_value": sv_raw,
                    "pipeline_value": pv_raw,
                    "source_locator": c_loc,
                    "printed_value": cand.get("printed_value"),
                }
                if is_open_access:
                    row_d["table_text"] = _table_context_snippet(cand)
                disagreements_rows.append(row_d)

    cand_by_loc_pv: dict[tuple[str, str], dict[str, Any]] = {}
    cand_by_cid: dict[str, dict[str, Any]] = {}
    for cand in cands:
        cl = str(cand.get("source_locator") or (cand.get("locator") or {}).get("printed") or "")
        pv = _norm_printed(str(cand.get("printed_value") or ""))
        cand_by_loc_pv.setdefault((cl, pv), cand)
        if cand.get("candidate_id"):
            cand_by_cid[str(cand["candidate_id"])] = cand

    promoted_pool_rows: list[dict[str, Any]] = []
    for r in scored_records:
        if r.get("kind") != "result":
            continue
        attrs = r.get("attributes") or {}
        p_att = _extract_promoted_attachment(r, prom_by_id)
        rloc = str(attrs.get("source_locator") or "")
        rpv = _norm_printed(str(attrs.get("printed_value") or ""))
        cid_match = promoted_cid_by_resid.get(r["id"])
        src_cand = (cand_by_cid.get(cid_match) if cid_match else None) or cand_by_loc_pv.get((rloc, rpv))
        if src_cand is not None:
            anc = src_cand.get("anchor") or {}
            table_name = str(anc.get("label") or "").strip() or f"{anc.get('kind', 'table')}#{anc.get('index', anc.get('table_index', 0))}"
        else:
            table_name = rloc.split(",", 1)[0].strip() or "unknown"
        row_p: dict[str, Any] = {
            "pool": "promoted_output",
            "source_id": sid,
            "doi": paper["doi"],
            "split": split,
            "stratum": stratum,
            "open_access": is_open_access,
            "result_id": r["id"],
            "candidate_id": cid_match or (src_cand.get("candidate_id") if src_cand else None),
            "table": table_name,
            "matched_to_gold": r["id"] in used_prom_ids,
            "source_locator": rloc,
            "printed_value": attrs.get("printed_value"),
            "numeric_value": attrs.get("numeric_value"),
            "metric_decided": p_att.get("metric"),
            "model_printed": p_att.get("reported_name"),
            "unit": p_att.get("unit"),
            "direction": p_att.get("direction"),
        }
        if is_open_access and src_cand is not None:
            row_p["table_text"] = _table_context_snippet(src_cand)
        promoted_pool_rows.append(row_p)

    promoted_results_count = len(promoted_pool_rows)
    promoted_unmatched_count = max(0, promoted_results_count - matched_and_promoted)
    cost_row["breakdown_s"]["scoring"] = round(time.perf_counter() - t_score0, 4)

    return {
        "source_id": sid,
        "split": split,
        "stratum": stratum,
        "input_hash": input_hash,
        "cache_missing": False,
        "stage1_paper": stage1_paper,
        "tables_n": tables_n,
        "cands_n": cands_n,
        "z_reason": z_reason,
        "gold_results_total": paper_gold_n,
        "excluded_promoted": excluded_promoted,
        "matched_exact": paper_matched_exact,
        "matched_equiv": paper_matched_equiv,
        "position_matched": paper_pos_matched,
        "unique_value_matched": paper_unique_matched,
        "ambiguous": paper_ambiguous,
        "same_row_value_col_differs": paper_same_row_col_diff,
        "value_found_row_lost": paper_row_lost,
        "unparsed_locators": paper_unparsed_locators,
        "per_paper_cell_row": per_paper_cell_row,
        "unmatched_pool_rows": unmatched_pool_rows,
        "promoted_pool_rows": promoted_pool_rows,
        "promoted_results": promoted_results_count,
        "promoted_unmatched": promoted_unmatched_count,
        "matched_cells_count": matched_cells_count,
        "matched_and_promoted": matched_and_promoted,
        "dropped_in_promote": dropped_in_promote,
        "dataset_linked_count": dataset_linked_count,
        "drop_reasons": dict(drop_reasons_paper),
        "drop_reasons_exact": dict(drop_reasons_exact_paper),
        "attach_counts": attach_counts,
        "disagreements_rows": disagreements_rows,
        "repeat_checked": repeat_checked,
        "repeat_equal": repeat_equal,
        "repeat_mismatch": repeat_mismatch,
        "repeat_by_step": repeat_by_step,
        "paper_hash_entry": paper_hash_entry,
        "cost_row": cost_row,
        "promoted_cache_entry": promoted_cache_entry,
        "worker_peak_rss_mb": round(_peak_rss_mb(), 3),
    }


def _evaluate_paper_task(task: tuple[dict[str, Any], dict[str, Any], Path, Path, Path, int, str, bool]) -> dict[str, Any]:
    paper, gold_bundle, root, base_db_path, scratch_dir, repeats, input_hash, measure_memory = task
    assert _POOL_WORKER_CTX is not None
    return _evaluate_single_paper(
        paper=paper,
        root=root,
        base_db_path=base_db_path,
        snapshot=None,
        objs_by_sha=_POOL_WORKER_CTX.objs_by_sha,
        scratch_dir=scratch_dir,
        repeats=repeats,
        input_hash=input_hash,
        measure_memory=measure_memory,
        worker_ctx=_POOL_WORKER_CTX,
        gold_bundle=gold_bundle,
    )


def run_papers_stages_1_2_3_6_7(
    *,
    root: Path,
    base_db_path: Path,
    snapshot: StoreSnapshot | None,
    papers: list[dict[str, Any]],
    scratch_dir: Path,
    repeats: int = 2,
    checkpoint_dir: Path | None = None,
    resume: bool = False,
    input_hash_base: dict[str, Any] | None = None,
    workers: int = 1,
    measure_memory: bool = True,
    cache_dir: Path | None = None,
    base_bundle: dict[str, Any] | None = None,
    base_kb_cache: _BaseKnowledgeBaseCache | None = None,
    base_kb_cache_path: Path | None = None,
) -> dict[str, Any]:
    """Run Stages 1, 2, 3, 6, and 7 on the selected papers."""
    if cache_dir is not None and repeats >= 2:
        raise ValueError("a cache directory cannot be combined with repeat runs: the repeat would be a cache restore")
    t_stage_start = time.perf_counter()
    if base_bundle is not None:
        objs_by_sha = base_bundle["objs_by_sha"]
        sources_by_id = base_bundle["sources_by_id"]
        layer_containers = base_bundle.get("layer_containers")
        gold_bundles_map = base_bundle.get("gold_bundles") or {}
    else:
        assert snapshot is not None
        objs_by_sha, _ = load_archive_index(root)
        sources_by_id = snapshot.sources_by_id
        layer_containers = None
        gold_bundles_map = {}

    results_by_sid: dict[str, dict[str, Any]] = {}
    ckpt_paths: dict[str, Path] = {}
    todo_tasks: list[tuple[dict[str, Any], dict[str, Any], Path, Path, Path, int, str, bool]] = []
    todo_has_bytes = False
    for paper in papers:
        sid = paper["source_id"]
        key = paper["archive_key"]
        cache_present = read_archive_bytes(key, root) is not None
        paper_input_hash = sha256_canonical({
            "paper": paper,
            "repeats": repeats,
            "cache_present": cache_present,
            "measure_memory": measure_memory,
            **(input_hash_base or {}),
        })
        ckpt_path = (checkpoint_dir / "papers" / f"{sid}.json") if checkpoint_dir is not None else None
        if ckpt_path is not None:
            ckpt_paths[sid] = ckpt_path
        if resume and ckpt_path is not None and ckpt_path.is_file():
            try:
                saved = json.loads(ckpt_path.read_text(encoding="utf-8"))
                if saved.get("input_hash") == paper_input_hash:
                    results_by_sid[sid] = saved
                    continue
            except (OSError, json.JSONDecodeError):
                pass
        if cache_present:
            todo_has_bytes = True
        if sid in gold_bundles_map:
            gold_bundle = gold_bundles_map[sid]
        else:
            assert snapshot is not None
            gold_bundle = _build_paper_gold_bundle(sid, snapshot)
        todo_tasks.append((paper, gold_bundle, root, base_db_path, scratch_dir, repeats, paper_input_hash, measure_memory))

    if todo_tasks:
        effective_store_sha = (input_hash_base or {}).get("store_sha256") or ""
        if cache_dir is not None and not effective_store_sha:
            effective_store_sha = compute_input_hashes(root, cache_dir=cache_dir)["store_sha256"]
        audit_hashes = _audit_code_hashes(root) if (cache_dir is not None and effective_store_sha) else None
        ingest_key_code = ingest_code_cache_key(root) if (cache_dir is not None and not os.environ.get("ARCHIVE_CACHE")) else ""
        if workers > 1 and len(todo_tasks) > 1 and todo_has_bytes:
            max_workers = min(workers, len(todo_tasks))
            with concurrent.futures.ProcessPoolExecutor(
                max_workers=max_workers,
                initializer=_init_pool_worker,
                initargs=(
                    root,
                    base_db_path,
                    sources_by_id,
                    objs_by_sha,
                    False,
                    base_kb_cache_path,
                    layer_containers,
                    cache_dir,
                    effective_store_sha,
                    audit_hashes,
                    ingest_key_code,
                ),
            ) as executor:
                futs = {executor.submit(_evaluate_paper_task, task): task[0]["source_id"] for task in todo_tasks}
                for fut in concurrent.futures.as_completed(futs):
                    res = fut.result()
                    sid = res["source_id"]
                    if sid in ckpt_paths:
                        atomic_write_json(ckpt_paths[sid], res, indent=None)
                    results_by_sid[sid] = res
        else:
            wctx = (
                _WorkerContext(
                    root=root,
                    base_db_path=base_db_path,
                    sources_by_id=sources_by_id,
                    objs_by_sha=objs_by_sha,
                    load_disc_cache=False,
                    base_kb_cache=base_kb_cache,
                    base_kb_cache_path=base_kb_cache_path,
                    layer_containers=layer_containers,
                    cache_dir=cache_dir,
                    store_sha256=effective_store_sha,
                    audit_code_hashes=audit_hashes,
                    ingest_code_key=ingest_key_code,
                )
                if todo_has_bytes
                else None
            )
            try:
                for paper, gold_bundle, t_root, t_db, t_scratch, t_repeats, p_hash, t_measure in todo_tasks:
                    res = _evaluate_single_paper(
                        paper=paper,
                        root=t_root,
                        base_db_path=t_db,
                        snapshot=snapshot,
                        objs_by_sha=objs_by_sha,
                        scratch_dir=t_scratch,
                        repeats=t_repeats,
                        input_hash=p_hash,
                        measure_memory=t_measure,
                        worker_ctx=wctx,
                        gold_bundle=gold_bundle,
                    )
                    sid = res["source_id"]
                    if sid in ckpt_paths:
                        atomic_write_json(ckpt_paths[sid], res, indent=None)
                    results_by_sid[sid] = res
            finally:
                if wctx is not None:
                    wctx.close()

    paper_results = [results_by_sid[p["source_id"]] for p in papers]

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
    coverage_by_split: dict[str, dict[str, Any]] = collections.defaultdict(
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
    pos_matched_total = 0
    unique_matched_total = 0
    ambiguous_total = 0
    same_row_col_diff_total = 0
    row_lost_total = 0
    excluded_promoted = 0
    unmatched_pool: list[dict[str, Any]] = []
    promoted_pool: list[dict[str, Any]] = []
    unparsed_locators_all: list[dict[str, Any]] = []
    cells_by_split: dict[str, dict[str, int]] = collections.defaultdict(lambda: collections.Counter())
    per_paper_cells: list[dict[str, Any]] = []

    matched_cells_count = 0
    promoted_results_total = 0
    matched_and_promoted = 0
    promoted_unmatched_total = 0
    dropped_in_promote = 0
    dataset_linked_total = 0
    drop_reasons_total: collections.Counter[str] = collections.Counter()
    drop_reasons_exact_total: collections.Counter[str] = collections.Counter()
    drop_reasons_by_paper: list[dict[str, Any]] = []
    stage3_per_paper: list[dict[str, Any]] = []
    stage3_by_split: dict[str, dict[str, Any]] = collections.defaultdict(
        lambda: {
            "papers_with_drops": 0,
            "matched_cells": 0,
            "promoted_results": 0,
            "matched_and_promoted": 0,
            "promoted_unmatched": 0,
            "dropped_in_promote": 0,
            "reasons": collections.Counter(),
            "reasons_exact": collections.Counter(),
        }
    )
    attach_fields = ("reported_name", "metric", "direction", "unit")
    attach_stats: dict[str, dict[str, int]] = {
        f: {"compared": 0, "agree": 0, "disagree": 0, "both_missing": 0, "store_only": 0, "pipeline_only": 0}
        for f in attach_fields
    }
    dev_papers_set = {"2ome-lm-2025", "clape-smb-2024"}
    cohort_accum: dict[str, dict[str, Any]] = {
        c_name: {
            "matched_cells": 0,
            "promoted_results": 0,
            "matched_and_promoted": 0,
            "promoted_unmatched": 0,
            "dropped_in_promote": 0,
            "dataset_linked": 0,
            "fields": {
                f: {"compared": 0, "agree": 0, "disagree": 0, "both_missing": 0, "store_only": 0, "pipeline_only": 0}
                for f in attach_fields
            },
        }
        for c_name in ("development_papers", "other_papers")
    }
    disagreements_all: list[dict[str, Any]] = []

    repeat_checked = 0
    repeat_equal = 0
    repeat_mismatches: list[dict[str, Any]] = []
    repeat_step_counts: dict[str, dict[str, int]] = {
        step: {"checked": 0, "equal": 0}
        for step in ("extraction", "promotion", "grounding")
    }
    paper_hashes: dict[str, dict[str, Any]] = {}
    paper_promoted_cache: dict[str, dict[str, Any]] = {}
    cost_rows: list[dict[str, Any]] = []

    for pr in paper_results:
        sid = pr["source_id"]
        split = pr["split"]
        stratum = pr["stratum"]
        st_bucket = coverage_by_stratum[stratum]
        sp_bucket = coverage_by_split[split]
        st_bucket["papers"] += 1
        sp_bucket["papers"] += 1

        if pr.get("cache_missing"):
            st_bucket["cache_missing"] += 1
            st_bucket["zero_yield_reasons"]["cache_missing"] += 1
            sp_bucket["cache_missing"] += 1
            sp_bucket["zero_yield_reasons"]["cache_missing"] += 1
            stage1_papers.append(pr["stage1_paper"])
            continue

        st_bucket["evaluated"] += 1
        sp_bucket["evaluated"] += 1
        if pr["tables_n"] > 0:
            st_bucket["with_table"] += 1
            sp_bucket["with_table"] += 1
        if pr["cands_n"] > 0:
            st_bucket["with_numeric_candidate"] += 1
            sp_bucket["with_numeric_candidate"] += 1
        elif pr["z_reason"]:
            st_bucket["zero_yield_reasons"][pr["z_reason"]] += 1
            sp_bucket["zero_yield_reasons"][pr["z_reason"]] += 1
        stage1_papers.append(pr["stage1_paper"])

        gold_total += pr["gold_results_total"]
        excluded_promoted += pr["excluded_promoted"]
        matched_exact += pr["matched_exact"]
        matched_equiv += pr["matched_equiv"]
        pos_matched_total += pr["position_matched"]
        unique_matched_total += pr["unique_value_matched"]
        ambiguous_total += pr["ambiguous"]
        same_row_col_diff_total += pr["same_row_value_col_differs"]
        row_lost_total += pr["value_found_row_lost"]
        cells_by_split[split]["gold_results"] += pr["gold_results_total"]
        cells_by_split[split]["pipeline_candidates"] += int((pr.get("per_paper_cell_row") or {}).get("pipeline_candidates") or 0)
        cells_by_split[split]["matched_exact"] += pr["matched_exact"]
        cells_by_split[split]["matched_equiv"] += pr["matched_equiv"]
        cells_by_split[split]["position_matched"] += pr["position_matched"]
        cells_by_split[split]["unique_value_matched"] += pr["unique_value_matched"]
        cells_by_split[split]["ambiguous"] += pr["ambiguous"]
        cells_by_split[split]["same_row_value_col_differs"] += pr["same_row_value_col_differs"]
        cells_by_split[split]["value_found_row_lost"] += pr["value_found_row_lost"]
        cells_by_split[split]["unparsed_gold_locators"] += int((pr.get("per_paper_cell_row") or {}).get("unparsed_gold_locators") or 0)
        per_paper_cells.append(pr["per_paper_cell_row"])
        unmatched_pool.extend(pr["unmatched_pool_rows"])
        promoted_pool.extend(pr.get("promoted_pool_rows") or [])
        for ul in pr.get("unparsed_locators") or []:
            unparsed_locators_all.append({**ul, "source_id": sid, "split": split})

        p_prom_res = int(pr.get("promoted_results", len(pr.get("promoted_pool_rows") or [])))
        p_prom_unm = int(pr.get("promoted_unmatched", max(0, p_prom_res - pr["matched_and_promoted"])))
        matched_cells_count += pr["matched_cells_count"]
        promoted_results_total += p_prom_res
        matched_and_promoted += pr["matched_and_promoted"]
        promoted_unmatched_total += p_prom_unm
        dropped_in_promote += pr["dropped_in_promote"]
        dataset_linked_total += pr.get("dataset_linked_count", 0)
        s3_sp = stage3_by_split[split]
        s3_sp["matched_cells"] += pr["matched_cells_count"]
        s3_sp["promoted_results"] += p_prom_res
        s3_sp["matched_and_promoted"] += pr["matched_and_promoted"]
        s3_sp["promoted_unmatched"] += p_prom_unm
        s3_sp["dropped_in_promote"] += pr["dropped_in_promote"]
        stage3_per_paper.append({
            "source_id": sid,
            "split": split,
            "stratum": stratum,
            "gold_results": pr["gold_results_total"],
            "matched_cells": pr["matched_cells_count"],
            "promoted_results": p_prom_res,
            "matched_and_promoted": pr["matched_and_promoted"],
            "promoted_unmatched": p_prom_unm,
            "dropped_in_promote": pr["dropped_in_promote"],
            "fields": {
                field: {k: int(pr["attach_counts"][field].get(k, 0)) for k in ("agree", "both_missing", "compared")}
                for field in attach_fields
            },
        })
        p_drops = pr.get("drop_reasons") or {}
        if pr["dropped_in_promote"] > 0:
            drop_reasons_total.update(p_drops)
            drop_reasons_exact_total.update(pr.get("drop_reasons_exact") or {})
            s3_sp["papers_with_drops"] += 1
            s3_sp["reasons"].update(p_drops)
            s3_sp["reasons_exact"].update(pr.get("drop_reasons_exact") or {})
            drop_reasons_by_paper.append({
                "source_id": sid,
                "split": split,
                "matched_cells": pr["matched_cells_count"],
                "promoted_results": p_prom_res,
                "matched_and_promoted": pr["matched_and_promoted"],
                "promoted_unmatched": p_prom_unm,
                "dropped_in_promote": pr["dropped_in_promote"],
                "reasons": dict(sorted(p_drops.items(), key=lambda kv: (-kv[1], kv[0]))),
            })
        cohort_key = "development_papers" if sid in dev_papers_set else "other_papers"
        co = cohort_accum[cohort_key]
        co["matched_cells"] += pr["matched_cells_count"]
        co["promoted_results"] += p_prom_res
        co["matched_and_promoted"] += pr["matched_and_promoted"]
        co["promoted_unmatched"] += p_prom_unm
        co["dropped_in_promote"] += pr["dropped_in_promote"]
        co["dataset_linked"] += pr.get("dataset_linked_count", 0)
        for field in attach_fields:
            for k, v in pr["attach_counts"][field].items():
                attach_stats[field][k] += v
                co["fields"][field][k] += v
        disagreements_all.extend(pr["disagreements_rows"])

        repeat_checked += pr["repeat_checked"]
        repeat_equal += pr["repeat_equal"]
        if pr["repeat_checked"]:
            for step_k, (has_out, is_eq) in (pr.get("repeat_by_step") or {}).items():
                if has_out and step_k in repeat_step_counts:
                    repeat_step_counts[step_k]["checked"] += 1
                    if is_eq:
                        repeat_step_counts[step_k]["equal"] += 1
        if pr.get("repeat_mismatch"):
            repeat_mismatches.append(pr["repeat_mismatch"])
        paper_hashes[sid] = pr["paper_hash_entry"]
        cost_rows.append(pr["cost_row"])
        if pr.get("promoted_cache_entry"):
            paper_promoted_cache[sid] = pr["promoted_cache_entry"]

    def _stratified_sample(
        rows: list[dict[str, Any]],
        n_target: int,
        key_fn: Any,
    ) -> list[dict[str, Any]]:
        if n_target <= 0 or not rows:
            return []
        by_paper: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for r in sorted(rows, key=key_fn):
            by_paper[str(r["source_id"])].append(r)
        paper_order = sorted(by_paper)
        rng.shuffle(paper_order)
        for sid_k in paper_order:
            rng.shuffle(by_paper[sid_k])
        picked: list[dict[str, Any]] = []
        idx_map = {sid_k: 0 for sid_k in paper_order}
        while len(picked) < n_target:
            added_round = False
            for sid_k in paper_order:
                if len(picked) >= n_target:
                    break
                lst = by_paper[sid_k]
                pos = idx_map[sid_k]
                if pos < len(lst):
                    picked.append(lst[pos])
                    idx_map[sid_k] = pos + 1
                    added_round = True
            if not added_round:
                break
        return picked

    def _stratified_by_paper_and_table(
        rows: list[dict[str, Any]],
        n_target: int,
        key_fn: Any,
    ) -> list[dict[str, Any]]:
        if n_target <= 0 or not rows:
            return []
        by_paper: dict[str, dict[str, list[dict[str, Any]]]] = collections.defaultdict(
            lambda: collections.defaultdict(list)
        )
        for r in sorted(rows, key=key_fn):
            tbl_k = str(r.get("table") or str(r.get("source_locator") or "").split(",", 1)[0].strip() or "unknown")
            by_paper[str(r["source_id"])][tbl_k].append(r)
        paper_order = sorted(by_paper)
        rng.shuffle(paper_order)
        table_queues: dict[str, list[str]] = {}
        table_cursor: dict[str, int] = {}
        for sid_k in paper_order:
            tbls = sorted(by_paper[sid_k])
            rng.shuffle(tbls)
            for tk in tbls:
                rng.shuffle(by_paper[sid_k][tk])
            table_queues[sid_k] = tbls
            table_cursor[sid_k] = 0
        picked: list[dict[str, Any]] = []
        while len(picked) < n_target:
            added_round = False
            for sid_k in paper_order:
                if len(picked) >= n_target:
                    break
                tbls = table_queues[sid_k]
                if not tbls:
                    continue
                n_tbls = len(tbls)
                for off in range(n_tbls):
                    t_idx = (table_cursor[sid_k] + off) % n_tbls
                    lst = by_paper[sid_k][tbls[t_idx]]
                    if lst:
                        picked.append(lst.pop(0))
                        table_cursor[sid_k] = (t_idx + 1) % n_tbls
                        added_round = True
                        break
            if not added_round:
                break
        return picked

    # Draw stratified precision sample from unmatched promoted cells (by paper and table) and unmatched raw candidates.
    rng = random.Random(SEED)
    def _sample_split_precision(sp_name: str, prom_quota: int, unm_quota: int) -> list[dict[str, Any]]:
        sp_prom_unm = [u for u in promoted_pool if u["split"] == sp_name and not u.get("matched_to_gold")]
        sp_unm = [u for u in unmatched_pool if u["split"] == sp_name]
        chosen_prom = _stratified_by_paper_and_table(
            sp_prom_unm,
            min(len(sp_prom_unm), prom_quota),
            key_fn=lambda x: (x["source_id"], str(x.get("table") or ""), str(x.get("result_id") or x.get("candidate_id"))),
        )
        chosen_unm = _stratified_sample(
            sp_unm,
            min(len(sp_unm), unm_quota),
            key_fn=lambda x: (x["source_id"], str(x.get("candidate_id"))),
        )
        return chosen_prom + chosen_unm

    precision_sample = _sample_split_precision("dev", 60, 20) + _sample_split_precision("test", 60, 20)

    dis_dev = sorted([d for d in disagreements_all if d["split"] == "dev"], key=lambda x: (x["source_id"], x["store_result_id"], x["field"]))
    dis_test = sorted([d for d in disagreements_all if d["split"] == "test"], key=lambda x: (x["source_id"], x["store_result_id"], x["field"]))
    if dis_dev or dis_test:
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

    by_split_stage1_summary: dict[str, Any] = {}
    for sp_name, b in sorted(coverage_by_split.items()):
        ev = b["evaluated"]
        by_split_stage1_summary[sp_name] = {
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
        "by_split": by_split_stage1_summary,
        "papers": stage1_papers,
    }

    matched_total = pos_matched_total + unique_matched_total
    # Headline excluding the three largest matching/gold contributors, over development papers
    # only: held-back figures from it, by name or by subtraction, would be per-paper test scores.
    dev_cells = [r for r in per_paper_cells if r.get("split") == "dev"]
    top3_sids = [
        row["source_id"]
        for row in sorted(
            dev_cells,
            key=lambda r: (-int(r.get("matched_total") or 0), -int(r.get("gold_results") or 0), r["source_id"]),
        )[:3]
    ]
    top3_set = set(top3_sids)
    excl_top3_gold = sum(r["gold_results"] for r in dev_cells if r["source_id"] not in top3_set)
    excl_top3_pos = sum(r["position_matched"] for r in dev_cells if r["source_id"] not in top3_set)
    excl_top3_uniq = sum(r["unique_value_matched"] for r in dev_cells if r["source_id"] not in top3_set)
    excl_top3_amb = sum(r["ambiguous"] for r in dev_cells if r["source_id"] not in top3_set)
    excl_top3_col_diff = sum(r["same_row_value_col_differs"] for r in dev_cells if r["source_id"] not in top3_set)
    excl_top3_row_lost = sum(r["value_found_row_lost"] for r in dev_cells if r["source_id"] not in top3_set)
    excl_top3_matched = excl_top3_pos + excl_top3_uniq

    unparsed_by_form: collections.Counter[str] = collections.Counter()
    unparsed_examples_by_form: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for ul in unparsed_locators_all:
        fm = ul["form"]
        unparsed_by_form[fm] += 1
        if len(unparsed_examples_by_form[fm]) < 5:
            unparsed_examples_by_form[fm].append({
                "source_id": ul["source_id"],
                "split": ul["split"],
                "result_id": ul["result_id"],
                "source_locator": ul["source_locator"],
            })

    stage2 = {
        "gold_results_total": gold_total,
        "excluded_promoted_by_results": excluded_promoted,
        "matched_exact_printed": matched_exact,
        "matched_numeric_equivalent": matched_equiv,
        "position_matched": pos_matched_total,
        "unique_value_matched": unique_matched_total,
        "matched_total": matched_total,
        "ambiguous": ambiguous_total,
        "same_row_value_col_differs": same_row_col_diff_total,
        "value_found_row_lost": row_lost_total,
        "recall_position_matched": round(pos_matched_total / gold_total, 4) if gold_total else 0.0,
        "recall_unique_value": round(unique_matched_total / gold_total, 4) if gold_total else 0.0,
        "recall_exact_printed": round(matched_exact / gold_total, 4) if gold_total else 0.0,
        "recall_numeric_equivalent": round(matched_total / gold_total, 4) if gold_total else 0.0,
        "without_top3_papers": {
            "split": "dev",
            "excluded_papers": top3_sids,
            "gold_results_total": excl_top3_gold,
            "position_matched": excl_top3_pos,
            "unique_value_matched": excl_top3_uniq,
            "matched_total": excl_top3_matched,
            "ambiguous": excl_top3_amb,
            "same_row_value_col_differs": excl_top3_col_diff,
            "value_found_row_lost": excl_top3_row_lost,
            "recall_position_matched": round(excl_top3_pos / excl_top3_gold, 4) if excl_top3_gold else None,
            "recall_unique_value": round(excl_top3_uniq / excl_top3_gold, 4) if excl_top3_gold else None,
            "recall_headline": round(excl_top3_matched / excl_top3_gold, 4) if excl_top3_gold else None,
        },
        "unparsed_gold_locators": {
            "total": len(unparsed_locators_all),
            "by_form": dict(sorted(unparsed_by_form.items())),
            "examples_by_form": dict(unparsed_examples_by_form),
        },
        "unmatched_pipeline_cells": len(unmatched_pool),
        "promoted_sample_pool": len(promoted_pool),
        "promoted_unmatched_sample_pool": sum(1 for u in promoted_pool if not u.get("matched_to_gold")),
        "precision_sample_count": len(precision_sample),
        "by_split": {sp: dict(cnt) for sp, cnt in sorted(cells_by_split.items())},
        "per_paper": per_paper_cells,
    }

    def _finalize_attach_fields(raw_fields: dict[str, dict[str, int]]) -> dict[str, Any]:
        out_f: dict[str, Any] = {}
        for f, st in raw_fields.items():
            non_empty = st["compared"] - st["both_missing"]
            out_f[f] = {
                **st,
                "agreement_all": round((st["agree"] + st["both_missing"]) / st["compared"], 4) if st["compared"] else None,
                "agreement_populated": round(st["agree"] / non_empty, 4) if non_empty else None,
            }
        out_f["split"] = {"status": "not_measured", "reason": "not measured: the pipeline does not produce this field"}
        out_f["dataset_or_subset"] = {"status": "not_measured", "reason": "not measured: the pipeline does not produce this field"}
        return out_f

    twome_t1_swaps = sum(
        1
        for d in disagreements_all
        if d["source_id"] == "2ome-lm-2025"
        and d["field"] in ("reported_name", "metric")
        and "table 1" in str(d.get("source_locator") or "").lower()
    )

    stage3 = {
        "scored_on": "linked_batch.jsonl",
        "matched_cells": matched_cells_count,
        "promoted_results": promoted_results_total,
        "matched_and_promoted": matched_and_promoted,
        "promoted_unmatched": promoted_unmatched_total,
        "dropped_in_promote": dropped_in_promote,
        "dataset_linked_to_existing": {
            "linked": dataset_linked_total,
            "total": matched_and_promoted,
            "rate": round(dataset_linked_total / matched_and_promoted, 4) if matched_and_promoted else None,
        },
        "fields": _finalize_attach_fields(attach_stats),
        "cohorts": {
            c_name: {
                "matched_cells": co["matched_cells"],
                "promoted_results": co["promoted_results"],
                "matched_and_promoted": co["matched_and_promoted"],
                "promoted_unmatched": co["promoted_unmatched"],
                "dropped_in_promote": co["dropped_in_promote"],
                "dataset_linked_to_existing": {
                    "linked": co["dataset_linked"],
                    "total": co["matched_and_promoted"],
                    "rate": round(co["dataset_linked"] / co["matched_and_promoted"], 4) if co["matched_and_promoted"] else None,
                },
                "fields": _finalize_attach_fields(co["fields"]),
            }
            for c_name, co in cohort_accum.items()
        },
        "drop_reasons": dict(sorted(drop_reasons_total.items(), key=lambda kv: (-kv[1], kv[0]))),
        "drop_reasons_exact": dict(sorted(drop_reasons_exact_total.items(), key=lambda kv: (-kv[1], kv[0]))),
        "by_split": {
            sp_name: {
                "papers_with_drops": d["papers_with_drops"],
                "matched_cells": d["matched_cells"],
                "promoted_results": d["promoted_results"],
                "matched_and_promoted": d["matched_and_promoted"],
                "promoted_unmatched": d["promoted_unmatched"],
                "dropped_in_promote": d["dropped_in_promote"],
                "reasons": dict(sorted(d["reasons"].items(), key=lambda kv: (-kv[1], kv[0]))),
                "reasons_exact": dict(sorted(d["reasons_exact"].items(), key=lambda kv: (-kv[1], kv[0]))),
            }
            for sp_name, d in sorted(stage3_by_split.items())
        },
        "per_paper": sorted(stage3_per_paper, key=lambda r: (r["split"], -r["promoted_results"], r["source_id"])),
        "drop_reasons_by_paper": sorted(drop_reasons_by_paper, key=lambda r: (-r["dropped_in_promote"], r["source_id"])),
        "twome_lm_table1_swapped_disagreements": twome_t1_swaps,
        "disagreements_total": len(disagreements_all),
        "disagreement_sample_count": len(disagreement_sample),
    }

    stage6_by_step: dict[str, Any] = {}
    for step_k in ("extraction", "promotion", "grounding"):
        st = repeat_step_counts[step_k]
        chk_n = st["checked"]
        eq_n = st["equal"]
        if chk_n:
            stage6_by_step[step_k] = {
                "status": "measured",
                "papers_with_output": chk_n,
                "hashes_equal": eq_n,
                "hashes_equal_rate": round(eq_n / chk_n, 4),
            }
        else:
            stage6_by_step[step_k] = {
                "status": "not_measured",
                "papers_with_output": 0,
                "hashes_equal": 0,
                "hashes_equal_rate": None,
                "reason": f"not measured: 0 papers produced {step_k} output",
            }

    stage6 = {
        "status": "measured" if repeat_checked else "not_measured",
        "papers_checked": repeat_checked,
        "hashes_equal": repeat_equal,
        "hashes_equal_rate": round(repeat_equal / repeat_checked, 4) if repeat_checked else None,
        "by_step": stage6_by_step,
        "mismatches": repeat_mismatches,
        "paper_hashes": paper_hashes,
    }

    elapsed_list = [r["elapsed_s"] for r in cost_rows]
    breakdown_keys = ("workspace_prep", "ingest", "promote", "kb_index", "ground", "qc", "rollback", "scoring")
    breakdown_totals = {
        k: round(sum((r.get("breakdown_s") or {}).get(k, 0.0) for r in cost_rows), 3)
        for k in breakdown_keys
    }
    breakdown_totals["repeat_run2"] = round(sum(r.get("repeat_elapsed_s", 0.0) for r in cost_rows), 3)
    stage7 = {
        "papers_timed": len(cost_rows),
        "stage_wall_seconds": round(time.perf_counter() - t_stage_start, 3),
        "total_wall_seconds": round(sum(elapsed_list), 3),
        "mean_wall_seconds": round(sum(elapsed_list) / len(elapsed_list), 3) if elapsed_list else 0.0,
        "max_wall_seconds": round(max(elapsed_list), 3) if elapsed_list else 0.0,
        "max_python_alloc_mb": round(max((r["peak_py_mb"] for r in cost_rows), default=0.0), 3),
        "process_peak_rss_mb": round(max([_peak_rss_mb()] + [float(pr.get("worker_peak_rss_mb") or 0.0) for pr in paper_results]), 3),
        "breakdown_seconds": breakdown_totals,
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


def _build_masked_ground_records(
    snapshot: StoreSnapshot,
    cfg_ids: set[str],
) -> dict[str, dict[str, Any]]:
    """Build store records with evaluated configuration records removed and configuration parent links stripped."""
    masked: dict[str, dict[str, Any]] = {}
    for rid, rec in snapshot.records_by_id.items():
        if rid in cfg_ids:
            continue
        if rec.get("kind") == "configuration":
            clean = dict(rec)
            clean["links"] = [l for l in (rec.get("links") or []) if l.get("relation") not in PARENT_RELS]
            masked[rid] = clean
        else:
            masked[rid] = rec
    return masked


_DECIDE_CFG_STORE: Any = None


def _init_decide_cfg_worker(store: Any) -> None:
    global _DECIDE_CFG_STORE
    _DECIDE_CFG_STORE = store


def _decide_cfg_chunk(cfgs: list[dict[str, Any]]) -> list[tuple[str, dict[str, Any]]]:
    assert _DECIDE_CFG_STORE is not None
    return [(cfg["id"], kb_ground.decide_configuration(cfg, _DECIDE_CFG_STORE)) for cfg in cfgs]


def _classify_stage4_wrong_parent(
    case: dict[str, Any],
    pred: str,
    records_by_id: dict[str, dict[str, Any]],
    vf_parents: dict[str, set[str]],
    vf_children: dict[str, set[str]],
) -> str:
    """Classify a non-matching decide_configuration parent into uses_model, variant/family, or wrong."""
    cid = case["case_id"]
    stripped = case.get("stripped_record") or {}
    snap_cfg = records_by_id.get(cid) or {}
    um_targets: set[str] = set()
    for rec_src in (stripped, snap_cfg):
        for lk in rec_src.get("links") or []:
            if lk.get("relation") == "uses_model" and lk.get("target_id"):
                um_targets.add(str(lk["target_id"]))
    if pred in um_targets:
        return "uses_model_target"

    # Check if pred is a variant_of or family ancestor or descendant of gold_root_id / gold_parent_id.
    seeds = {s for s in (case.get("gold_root_id"), case.get("gold_parent_id")) if s}
    ancestors: set[str] = set(seeds)
    q = collections.deque(seeds)
    while q:
        cur = q.popleft()
        for nxt in vf_parents.get(cur, ()):
            if nxt not in ancestors:
                ancestors.add(nxt)
                q.append(nxt)
    descendants: set[str] = set(seeds)
    q = collections.deque(seeds)
    while q:
        cur = q.popleft()
        for nxt in vf_children.get(cur, ()):
            if nxt not in descendants:
                descendants.add(nxt)
                q.append(nxt)
    if pred in ancestors or pred in descendants:
        return "variant_or_family_related"
    return "wrong"


def _score_decide_configuration(
    cases: list[dict[str, Any]],
    store: Any,
    *,
    dec_by_id: dict[str, dict[str, Any]] | None = None,
    records_by_id: dict[str, dict[str, Any]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    if dec_by_id is None:
        dec_by_id = {}
        for c in cases:
            cfg = c["stripped_record"]
            cid = cfg["id"]
            if cid not in dec_by_id:
                dec_by_id[cid] = kb_ground.decide_configuration(cfg, store)

    rec_map = records_by_id or {}
    vf_parents: dict[str, set[str]] = collections.defaultdict(set)
    vf_children: dict[str, set[str]] = collections.defaultdict(set)
    for rid, rec in rec_map.items():
        for lk in rec.get("links") or []:
            if lk.get("relation") in ("variant_of", "family") and lk.get("target_id"):
                tgt = str(lk["target_id"])
                vf_parents[rid].add(tgt)
                vf_children[tgt].add(rid)

    correct = 0
    wrong = 0
    abstained = 0
    wrong_breakdown: collections.Counter[str] = collections.Counter({
        "uses_model_target": 0,
        "variant_or_family_related": 0,
        "wrong": 0,
    })
    by_decision: collections.Counter[str] = collections.Counter()
    by_rule: collections.Counter[str] = collections.Counter()
    wrong_cases: list[dict[str, Any]] = []
    for c in cases:
        cid = c["stripped_record"]["id"]
        dec = dec_by_id[cid]
        d_kind = str(dec.get("decision") or "undecided")
        r_kind = str(dec.get("rule") or "")
        by_decision[d_kind] += 1
        if r_kind:
            by_rule[r_kind] += 1
        pred = dec.get("parent_id") if d_kind == "grounded" else None
        if not pred:
            abstained += 1
        elif pred == c["gold_root_id"] or pred == c["gold_parent_id"]:
            correct += 1
        else:
            wrong += 1
            err_cls = _classify_stage4_wrong_parent(c, pred, rec_map, vf_parents, vf_children)
            wrong_breakdown[err_cls] += 1
            wrong_cases.append({
                "implementation": "decide_configuration",
                "rule": r_kind,
                "dataset": c["dataset"],
                "case_id": c["case_id"],
                "reported_name": c["reported_name"],
                "gold_parent_id": c["gold_parent_id"],
                "gold_root_id": c["gold_root_id"],
                "gold_root_name": c["gold_root_name"],
                "predicted_parent_id": pred,
                "error_class": err_cls,
            })

    total = len(cases)
    decisions = correct + wrong
    strict_wrong = wrong_breakdown["wrong"]
    summary = {
        "total": total,
        "correct_parent": correct,
        "wrong_parent": wrong,
        "wrong_parent_breakdown": {
            "uses_model_target": wrong_breakdown["uses_model_target"],
            "variant_or_family_related": wrong_breakdown["variant_or_family_related"],
            "wrong": strict_wrong,
        },
        "abstained": abstained,
        "decisions": decisions,
        "accuracy_among_decisions": round(correct / decisions, 4) if decisions else 0.0,
        "strict_wrong_over_decisions": round(strict_wrong / decisions, 4) if decisions else 0.0,
        "adjusted_accuracy_among_decisions": round((decisions - strict_wrong) / decisions, 4) if decisions else 0.0,
        "abstention_rate": round(abstained / total, 4) if total else 0.0,
        "by_decision": dict(sorted(by_decision.items())),
        "by_rule": dict(sorted(by_rule.items())),
    }
    return summary, wrong_cases


def _compute_stage4_provenance(root: Path, case_ids: set[str]) -> str:
    """Compute Stage 4 gold parent-link provenance counts from data/provenance/records at runtime."""
    prov_dir = root / "data/provenance/records"
    if not prov_dir.is_dir() or not case_ids:
        return "Provenance unavailable (no data/provenance/records directory in workspace); not created by a bulk name-matching script."
    added_by: collections.Counter[str] = collections.Counter()
    remediation_counts: collections.Counter[str] = collections.Counter()
    matched = 0
    for path in sorted(prov_dir.glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            if rec.get("id") not in case_ids:
                continue
            matched += 1
            added_by[str(rec.get("added_by") or "unknown")] += 1
            for ch in rec.get("changed_by") or []:
                inp = str(ch.get("inputs") or "")
                rev = str(ch.get("review") or "")
                if "parent-link" in inp or "comparator" in inp or "parent-link" in rev or "comparator" in rev:
                    slug = Path(inp).name if inp else Path(rev).stem
                    slug = re.sub(r"^\d{4}-\d{2}-\d{2}-", "", slug)
                    slug = re.sub(r"^configuration-links-\d{8}-", "", slug)
                    slug = re.sub(r"-\d{8}$", "", slug)
                    if slug:
                        remediation_counts[slug] += 1
    records_add = added_by.get("records:add", 0)
    use_case_cov = added_by.get("addUseCaseCoverage", 0)
    migrated = added_by.get("base:migrated", 0)
    other_batches = sum(v for k, v in added_by.items() if k not in ("records:add", "addUseCaseCoverage", "base:migrated"))
    remed_part = ""
    if remediation_counts:
        remed_list = ", ".join(f"{name} ({cnt})" for name, cnt in sorted(remediation_counts.items()))
        remed_part = f" and targeted agent remediation batches ({remed_list})"
    return (
        f"Computed from data/provenance/records ({matched:,} of {len(case_ids):,} cases: "
        f"{records_add:,} records:add, {use_case_cov:,} addUseCaseCoverage, "
        f"{other_batches:,} other extraction and review batches, {migrated:,} base:migrated"
        f"{remed_part}); not created by a bulk name-matching script."
    )


def _score_verifier_name_rule(
    cases: list[dict[str, Any]],
    records_by_id: dict[str, dict[str, Any]],
    *,
    strict: bool = False,
    public_ids: set[str] | None = None,
    alias_children: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    pub = public_ids if public_ids is not None else kb_gr._compute_public_ids_from_dict(records_by_id)
    ac = alias_children if alias_children is not None else kb_gr.build_alias_children_index(records_by_id)
    alias_cache: dict[str, list[str]] = {}
    matched = 0
    rejected = 0
    mismatches: list[dict[str, Any]] = []
    for c in cases:
        parent_id = c["gold_root_id"]
        if parent_id not in alias_cache:
            prec = records_by_id.get(parent_id)
            alias_cache[parent_id] = (
                kb_verify._collect_parent_aliases(
                    prec, records_by_id, public_ids=pub, alias_children=ac
                )
                if prec
                else []
            )
        ok = kb_verify._reported_name_matches_parent(c["reported_name"], alias_cache[parent_id], strict=strict)
        if ok:
            matched += 1
        else:
            rejected += 1
            if len(mismatches) < 200:
                mismatches.append({
                    "implementation": "verify_reported_name_rule_strict" if strict else "verify_reported_name_rule",
                    "strict": strict,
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
    workers: int = 1,
) -> dict[str, Any]:
    """Evaluate kb/ground.py decide_configuration and verify name rule (default and strict) on Stage 4 gold."""
    del base_db_path, scratch_dir
    t0 = time.perf_counter()
    gold = build_stage4_gold(root, snapshot)
    t_gold = time.perf_counter() - t0
    pre_cases = gold["pre554_configurations"]

    all_cfg_ids = {c["stripped_record"]["id"] for c in pre_cases}
    t_idx0 = time.perf_counter()
    masked_records = _build_masked_ground_records(snapshot, all_cfg_ids)
    store = kb_ground.build_store_index(masked_records)
    t_idx = time.perf_counter() - t_idx0

    t_dec0 = time.perf_counter()
    unique_cfg_map: dict[str, dict[str, Any]] = {}
    for c in pre_cases:
        cfg = c["stripped_record"]
        unique_cfg_map.setdefault(cfg["id"], cfg)
    dec_by_id: dict[str, dict[str, Any]] = {}
    unique_cfgs = [unique_cfg_map[cid] for cid in sorted(unique_cfg_map)]
    if workers > 1 and len(unique_cfgs) >= 50:
        max_workers = min(workers, len(unique_cfgs))
        n_chunks = max_workers * 4
        chunk_size = max(1, (len(unique_cfgs) + n_chunks - 1) // n_chunks)
        chunks = [unique_cfgs[i : i + chunk_size] for i in range(0, len(unique_cfgs), chunk_size)]
        with concurrent.futures.ProcessPoolExecutor(
            max_workers=max_workers,
            initializer=_init_decide_cfg_worker,
            initargs=(store,),
        ) as executor:
            for chunk_res in executor.map(_decide_cfg_chunk, chunks):
                for cid, dec in chunk_res:
                    dec_by_id[cid] = dec
    else:
        for cfg in unique_cfgs:
            dec_by_id[cfg["id"]] = kb_ground.decide_configuration(cfg, store)

    dc_pre, wrong_pre = _score_decide_configuration(
        pre_cases,
        store,
        dec_by_id=dec_by_id,
        records_by_id=snapshot.records_by_id,
    )
    t_dec = time.perf_counter() - t_dec0

    pub_ids = kb_gr._compute_public_ids_from_dict(snapshot.records_by_id)
    alias_children = kb_gr.build_alias_children_index(snapshot.records_by_id)

    t_vdef0 = time.perf_counter()
    vr_def_pre, vmis_def_pre = _score_verifier_name_rule(
        pre_cases, snapshot.records_by_id, strict=False, public_ids=pub_ids, alias_children=alias_children
    )
    t_vdef = time.perf_counter() - t_vdef0

    t_vstr0 = time.perf_counter()
    vr_str_pre, vmis_str_pre = _score_verifier_name_rule(
        pre_cases, snapshot.records_by_id, strict=True, public_ids=pub_ids, alias_children=alias_children
    )
    t_vstr = time.perf_counter() - t_vstr0

    return {
        "stage4": {
            "curation_grounding_dropped": bool(gold.get("curation_grounding_dropped", True)),
            "curation_grounding_drop_reason": str(gold.get("curation_grounding_drop_reason") or ""),
            "gold_parent_links_provenance": _compute_stage4_provenance(root, all_cfg_ids),
            "implementations": {
                "decide_configuration": {
                    "pre554_configurations": dc_pre,
                },
                "verify_name_rule": {
                    "default": {
                        "strict": False,
                        "label": "default (tuned on this gold)",
                        "provenance": "tuned on this gold",
                        "pre554_configurations": vr_def_pre,
                    },
                    "strict": {
                        "strict": True,
                        "pre554_configurations": vr_str_pre,
                    },
                },
            },
            "exclusions": {
                "pre554_configurations": gold["pre554_exclusions"],
            },
            "wrong_parent_total": len(wrong_pre),
        },
        "wrong_parents": wrong_pre,
        "verifier_rejections_sample": vmis_def_pre + vmis_str_pre,
        "timing_s": {
            "build_gold": round(t_gold, 4),
            "build_index": round(t_idx, 4),
            "decide_configuration": round(t_dec, 4),
            "verify_name_rule_default": round(t_vdef, 4),
            "verify_name_rule_strict": round(t_vstr, 4),
            "total": round(time.perf_counter() - t0, 4),
        },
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
    worker_ctx: _WorkerContext | None = None,
    removed_ids: set[str] | None = None,
    extra_sources: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    clean_records = _dedupe_records_by_id(records)
    inserted_ids = {r["id"] for r in clean_records}
    if worker_ctx is not None and removed_ids is not None:
        g = _build_fast_disc_graph(
            worker_ctx.ensure_disc_cache(),
            worker_ctx.mem_conn,
            removed_ids,
            clean_records,
            list(extra_sources or []),
        )
        derived = kb_disc.derive(g, directions, rules)
    else:
        tmp_db = db_path.parent / "disc_tmp.sqlite"
        shutil.copyfile(db_path, tmp_db)
        prev_cwd = Path.cwd()
        try:
            os.chdir(work_dir)
            conn = sqlite3.connect(tmp_db)
            try:
                kb_promote.insert_records_into_db(conn, work_dir, clean_records, paper_source_ids=paper_source_ids)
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
    ts_script.write_text(_render_ts_checks_runner(root), encoding="utf-8")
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
        sys.stderr.write(
            f"[benchmark] ts checks runner failed (rc={proc.returncode}): {(proc.stderr or proc.stdout or '').strip()[:500]}\n"
        )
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
    """Return clean papers (dev or test) that kept promoted cells and have no known error/concern/MSG status."""
    dirty_sources: set[str] = set()
    for bucket in ("targets", "negative_controls", "massspecgym_design_set"):
        for item in known.get(bucket) or []:
            for sid in item.get("all_source_ids") or ([item["source_id"]] if item.get("source_id") else []):
                dirty_sources.add(sid)
    for sid, srec in snapshot.sources_by_id.items():
        if (srec.get("attributes") or {}).get("evidence_concerns") or is_massspecgym_source(sid):
            dirty_sources.add(sid)
    for claim in snapshot.claims_by_id.values():
        if (claim.get("attributes") or {}).get("field") == "discrepancy_review":
            for sid in claim.get("source_ids") or []:
                dirty_sources.add(sid)
    dirty_studies = snapshot.study_companion_sources(dirty_sources)
    clean = [sid for sid in sorted(paper_promoted_cache) if sid not in dirty_studies]
    if not clean:
        clean = [sid for sid in sorted(paper_promoted_cache) if sid not in dirty_sources]
    return clean


def _find_store_donors(index: kb_pp.KnowledgeBaseIndex) -> dict[str, Any]:
    """Identify real canonical store records for realistic fault injection into promoted batches."""
    import search as kb_search

    unique_root_cache: dict[str, str | None] = {}

    def _unique_root_name(root_id: str) -> str | None:
        if root_id in unique_root_cache:
            return unique_root_cache[root_id]
        rec = index.records.get(root_id) or {}
        name = str(rec.get("name") or "").strip()
        info = index.ground_index.models_by_id.get(root_id)
        if not name or info is None or info.kind == "pipeline":
            unique_root_cache[root_id] = None
            return None
        probe = {
            "id": "__donor_probe__",
            "kind": "configuration",
            "name": name,
            "attributes": {"reported_name": name},
            "links": [],
            "source_ids": [],
        }
        dec = kb_ground.decide_configuration(probe, index.ground_index)
        ans = name if (dec.get("decision") == "grounded" and dec.get("parent_id") == root_id) else None
        unique_root_cache[root_id] = ans
        return ans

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
                by_root_ds_m[(e["study_id"], e["dataset_canon"], e["metric"], kb_pp._norm_unit(e["unit"]), bool(e.get("is_x100")))].append(e)

    pair_study_wins: dict[tuple[str, str], dict[str, list[tuple[str, str, dict[str, Any], dict[str, Any]]]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    for (st, dsc, met, u, _x100), rows in sorted(by_root_ds_m.items()):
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
                res_attrs = {
                    "metric": flipped_from["metric"],
                    "metric_direction": flipped_from.get("direction") or "higher",
                    "unit": flipped_from["unit"],
                    "numeric_value": str(flipped_from["value"]),
                    "printed_value": str(flipped_from["value"]),
                    "promoted_by": "kb/promote.py",
                }
                if flipped_from.get("unit_detail"):
                    res_attrs["unit_detail"] = flipped_from["unit_detail"]
                batch.append({"id": ev_id, "kind": "evaluation", "name": "Reordered eval", "source_ids": src_ids, "links": [{"relation": "system", "target_id": cfg_id}, {"relation": "data", "target_id": ds_id}], "attributes": {"split": flipped_from.get("split") or "", "promoted_by": "kb/promote.py"}})
                batch.append({"id": res_id, "kind": "result", "name": "Reordered result", "source_ids": src_ids, "links": [{"relation": "evaluation", "target_id": ev_id}], "attributes": res_attrs})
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
        res_attrs = {
            "metric": ext["metric"],
            "metric_direction": ext.get("direction") or "higher",
            "unit": ext["unit"],
            "numeric_value": str(new_val),
            "printed_value": str(new_val),
            "promoted_by": "kb/promote.py",
        }
        if ext.get("unit_detail"):
            res_attrs["unit_detail"] = ext["unit_detail"]
        batch.extend([
            {"id": cfg_id, "kind": "configuration", "name": root_rec["name"], "source_ids": src_ids, "links": [], "attributes": {"reported_name": root_rec["name"], "promoted_by": "kb/promote.py"}},
            {"id": ds_id, "kind": "dataset_subset", "name": ds_rec["name"], "source_ids": src_ids, "links": [], "attributes": {"promoted_by": "kb/promote.py"}},
            {"id": ev_id, "kind": "evaluation", "name": "Value drift eval", "source_ids": src_ids, "links": [{"relation": "system", "target_id": cfg_id}, {"relation": "data", "target_id": ds_id}], "attributes": {"split": ext.get("split") or "", "promoted_by": "kb/promote.py"}},
            {"id": res_id, "kind": "result", "name": "Value drift result", "source_ids": src_ids, "links": [{"relation": "evaluation", "target_id": ev_id}], "attributes": res_attrs},
        ])
        return batch

    return None


def _evaluate_single_kf_item(
    task: tuple[
        str,
        str,
        list[str],
        list[str],
        dict[str, Any],
        Path,
        Path,
        Path,
        dict[str, str],
        dict[str, Any],
        str,
        str,
    ],
    worker_ctx: _WorkerContext,
) -> tuple[tuple[str, str], dict[str, Any], dict[str, Any] | None, dict[str, Any], float, float, str]:
    sid, akey, strip_list, study_sources_list, obj_meta, root, base_db_path, scratch_dir, directions, disc_rules, kf_input_hash, item_split = task
    raw_bytes = read_archive_bytes(akey, root)
    assert raw_bytes is not None
    strip_set = set(strip_list)
    run_dir = scratch_dir / "kf" / f"{sid}_{akey[:10]}"
    t_p0 = time.perf_counter()
    res = _run_paper_pipeline_isolated(
        root=root,
        base_db_path=base_db_path,
        snapshot=None,
        source_id=sid,
        archive_key=akey,
        raw_bytes=raw_bytes,
        obj_meta=obj_meta,
        run_dir=run_dir,
        strip_sources=strip_set,
        study_sources_override=set(study_sources_list),
        worker_ctx=worker_ctx,
        measure_memory=False,
    )
    if res["ingest_timeout"]:
        raise _ingest_timeout_error(sid, str(res["ingest_timeout"]), item_split)
    item_pipe_s = time.perf_counter() - t_p0

    qc_findings = res["receipt"]["qc_findings"]
    kept = int(res["receipt"]["promote"]["kept_cells"])
    disc_hits: list[dict[str, Any]] = []
    paper_src_ids = set(res["ingest_source_ids"]) | strip_set
    ts_sc: dict[str, Any] | None = None
    item_disc_s = 0.0
    if kept > 0:
        source_recs = list(res["source_records"])
        full_recs = _dedupe_records_by_id(list(res["linked_records"]) + source_recs)
        t_d0 = time.perf_counter()
        disc_hits = _run_discrepancies_with_records(
            root=root,
            work_dir=res["work_dir"],
            db_path=res["db_path"],
            records=full_recs,
            paper_source_ids=paper_src_ids,
            directions=directions,
            rules=disc_rules,
            worker_ctx=worker_ctx,
            removed_ids=set(res["removed_ids"]),
            extra_sources=source_recs,
        )
        item_disc_s = time.perf_counter() - t_d0
        ts_sc = {
            "name": f"kf::{sid}::{akey}",
            "remove_ids": sorted(res["removed_ids"]),
            "add_records": full_recs,
            "paper_source_ids": sorted(paper_src_ids),
        }
    shutil.rmtree(run_dir, ignore_errors=True)
    promoted_index: dict[str, Any] = {}
    if kept > 0:
        for r in res["linked_records"]:
            rid = r.get("id")
            if not rid:
                continue
            attrs = r.get("attributes") or {}
            promoted_index[str(rid)] = {
                "kind": r.get("kind"),
                "name": r.get("name"),
                "pv": attrs.get("printed_value"),
                "nv": attrs.get("numeric_value"),
                "metric": attrs.get("metric"),
                "reported_name": attrs.get("reported_name"),
                "links": [
                    str(l["target_id"])
                    for l in (r.get("links") or [])
                    if l.get("target_id")
                ],
            }
    ingest_json = res["ingest_json"]
    paper_readable = (
        detect_fetch_refused(obj_meta, raw_bytes) is None
        and bool(ingest_json.get("copies"))
    )
    run_res = {
        "status": "evaluated",
        "paper_readable": paper_readable,
        "tables": int(res["receipt"]["ingest"]["tables"]),
        "candidates": int(res["receipt"]["ingest"]["candidate_cells"]),
        "kept_cells": kept,
        "qc_findings": qc_findings,
        "disc_hits": disc_hits,
        "promoted_index": promoted_index,
    }
    cost_row = {
        "source_id": sid,
        "archive_key": akey,
        "kept_cells": kept,
        "pipeline_s": round(item_pipe_s, 4),
        "discrepancies_s": round(item_disc_s, 4),
        "breakdown_s": res["breakdown_s"],
    }
    return (sid, akey), run_res, ts_sc, cost_row, item_pipe_s, item_disc_s, kf_input_hash


def _evaluate_kf_task(
    task: tuple[
        str,
        str,
        list[str],
        list[str],
        dict[str, Any],
        Path,
        Path,
        Path,
        dict[str, str],
        dict[str, Any],
        str,
    ],
) -> tuple[tuple[str, str], dict[str, Any], dict[str, Any] | None, dict[str, Any], float, float, str]:
    assert _POOL_WORKER_CTX is not None
    return _evaluate_single_kf_item(task, _POOL_WORKER_CTX)


def _seeded_fault_target_ids(
    base_batch: list[dict[str, Any]],
    mutated_batch: list[dict[str, Any]],
    grounded: dict[str, Any] | None = None,
) -> tuple[set[str], set[str]]:
    """Return record IDs added or mutated by fault injection plus grounded root pairs for reordering."""
    base_by_id = {
        str(r["id"]): canonical_json_dumps(r)
        for r in base_batch
        if isinstance(r, dict) and r.get("id")
    }
    target_ids: set[str] = set()
    added_cfg_ids: set[str] = set()
    for r in mutated_batch:
        if not isinstance(r, dict) or not r.get("id"):
            continue
        rid = str(r["id"])
        kind = str(r.get("kind") or "")
        if kind in ("dataset", "dataset_subset"):
            continue
        if rid not in base_by_id:
            target_ids.add(rid)
            if kind == "configuration":
                added_cfg_ids.add(rid)
        elif kind in ("result", "configuration") and canonical_json_dumps(r) != base_by_id[rid]:
            target_ids.add(rid)
    cfg_to_root = (grounded or {}).get("config_to_root") or {}
    injected_pair_roots = {str(cfg_to_root[cid]) for cid in added_cfg_ids if cfg_to_root.get(cid)}
    return target_ids, injected_pair_roots


def _seeded_finding_hits_injected(
    *,
    record_ids: list[Any] | set[str],
    subject: str,
    rule: str,
    target_ids: set[str],
    injected_pair_roots: set[str],
) -> bool:
    """True iff a QC, discrepancy, or TS finding directly names an injected/mutated record."""
    rec_set = {str(r) for r in (record_ids or []) if r}
    if target_ids and (rec_set & target_ids):
        return True
    if subject and target_ids:
        tokens = {tok for tok in re.split(r"\s+vs\s+|[\s,;]+", str(subject).strip()) if tok}
        if tokens & target_ids:
            return True
    if rule == "cross-study-ordering-conflict" and len(injected_pair_roots) >= 2 and rec_set == injected_pair_roots:
        return True
    return False


def _evaluate_seeded_fault_findings(
    *,
    exp_checks: tuple[str, ...] | list[str],
    qc_findings: list[dict[str, Any]],
    disc_hits: list[dict[str, Any]],
    ts_hits: list[dict[str, Any]],
    target_ids: set[str],
    injected_pair_roots: set[str],
) -> dict[str, Any]:
    """Judge fault detection strictly on findings referencing injected/mutated record IDs."""
    raised_rules: set[str] = set()
    non_info_rules: set[str] = set()
    by_check: collections.Counter[str] = collections.Counter()

    for f in qc_findings:
        rule = str(f.get("rule") or "")
        if not rule:
            continue
        if not _seeded_finding_hits_injected(
            record_ids=f.get("record_ids") or [],
            subject="",
            rule=rule,
            target_ids=target_ids,
            injected_pair_roots=injected_pair_roots,
        ):
            continue
        raised_rules.add(rule)
        by_check[rule] += 1
        if f.get("severity") in ("high", "medium"):
            non_info_rules.add(rule)

    for d in disc_hits:
        rule = str(d.get("rule") or "")
        if not _seeded_finding_hits_injected(
            record_ids=d.get("record_ids") or [],
            subject=str(d.get("subject") or ""),
            rule=rule,
            target_ids=target_ids,
            injected_pair_roots=injected_pair_roots,
        ):
            continue
        raised_rules.add("discrepancies")
        non_info_rules.add("discrepancies")
        if rule:
            raised_rules.add(f"discrepancies:{rule}")
            non_info_rules.add(f"discrepancies:{rule}")
        by_check["discrepancies"] += 1

    for th in ts_hits:
        chk = str(th.get("check") or "")
        rule = str(th.get("rule") or "")
        if not chk:
            continue
        if not _seeded_finding_hits_injected(
            record_ids=[],
            subject=str(th.get("subject") or ""),
            rule=rule,
            target_ids=target_ids,
            injected_pair_roots=injected_pair_roots,
        ):
            continue
        raised_rules.add(chk)
        non_info_rules.add(chk)
        if rule:
            raised_rules.add(rule)
            raised_rules.add(f"{chk}:{rule}")
            non_info_rules.add(rule)
            non_info_rules.add(f"{chk}:{rule}")
        by_check[chk] += 1

    exp_set = {str(e) for e in exp_checks}
    return {
        "raised_rules": sorted(raised_rules),
        "non_info_rules": sorted(non_info_rules),
        "by_check": dict(by_check),
        "detected": bool(raised_rules & exp_set),
    }


def _evaluate_single_clean_test(
    task: tuple[
        str,
        dict[str, Any],
        dict[str, Any],
        Path,
        dict[str, str],
        dict[str, Any],
    ],
    worker_ctx: _WorkerContext,
) -> dict[str, Any]:
    sid, entry, donors, root, directions, disc_rules = task
    paper_rng = random.Random(sha256_canonical({"seed": SEED, "sid": sid}))
    source_recs = list(entry.get("source_records") or [])
    full_recs = _dedupe_records_by_id(list(entry["linked_records"]) + source_recs)
    removed_ids = set(entry["removed_ids"])
    p_src_ids = {sid} | set(entry.get("ingest_source_ids") or []) | {str(r["id"]) for r in source_recs if r.get("id")}

    local_ts_scenarios: list[dict[str, Any]] = [{
        "name": f"clean::{sid}",
        "remove_ids": sorted(entry["removed_ids"]),
        "add_records": full_recs,
        "paper_source_ids": sorted(p_src_ids),
    }]
    local_unmod_flags: list[dict[str, Any]] = []
    local_unmod_counts: collections.Counter[str] = collections.Counter()
    for f in entry["qc_findings"]:
        rule = f["rule"]
        local_unmod_counts[rule] += 1
        local_unmod_flags.append({
            "source_id": sid,
            "check": rule,
            "severity": f.get("severity"),
            "summary": f.get("summary"),
            "record_ids": f.get("record_ids", []),
        })

    t_cd0 = time.perf_counter()
    clean_disc = _run_discrepancies_with_records(
        root=root,
        work_dir=root,
        db_path=Path("unused"),
        records=full_recs,
        paper_source_ids=p_src_ids,
        directions=directions,
        rules=disc_rules,
        worker_ctx=worker_ctx,
        removed_ids=removed_ids,
        extra_sources=source_recs,
    )
    clean_disc_s = time.perf_counter() - t_cd0
    for d in clean_disc:
        local_unmod_counts[f"discrepancies:{d['rule']}"] += 1
        local_unmod_flags.append({
            "source_id": sid,
            "check": f"discrepancies:{d['rule']}",
            "severity": d.get("severity"),
            "summary": d.get("summary"),
            "record_ids": d.get("record_ids", []),
        })

    p_index = object.__new__(kb_pp.KnowledgeBaseIndex)
    _populate_fast_kb_index(
        p_index,
        worker_ctx.base_kb_cache,
        worker_ctx.mem_conn,
        entry["paper"]["source_id"],
        removed_ids,
    )

    fault_gqc_s = 0.0
    fault_disc_s = 0.0
    fault_hits: list[dict[str, Any]] = []
    for fk, _fdesc, exp_checks in SEEDED_FAULT_DEFS:
        t_fg0 = time.perf_counter()
        mutated_batch = _inject_fault(fk, entry["batch_records"], p_index, donors, paper_rng)
        if mutated_batch is None:
            continue
        grounded = kb_pp.ground_promoted_batch(mutated_batch, p_index)
        qcf = kb_pp.run_paper_qc(grounded, p_index)
        fault_gqc_s += time.perf_counter() - t_fg0

        fault_recs = _dedupe_records_by_id(list(grounded["linked_records"]) + source_recs)
        t_fd0 = time.perf_counter()
        disc_h = _run_discrepancies_with_records(
            root=root,
            work_dir=root,
            db_path=Path("unused"),
            records=fault_recs,
            paper_source_ids=p_src_ids,
            directions=directions,
            rules=disc_rules,
            worker_ctx=worker_ctx,
            removed_ids=removed_ids,
            extra_sources=source_recs,
        )
        fault_disc_s += time.perf_counter() - t_fd0
        target_ids, injected_pair_roots = _seeded_fault_target_ids(entry["batch_records"], mutated_batch, grounded)
        judged = _evaluate_seeded_fault_findings(
            exp_checks=exp_checks,
            qc_findings=qcf,
            disc_hits=disc_h,
            ts_hits=[],
            target_ids=target_ids,
            injected_pair_roots=injected_pair_roots,
        )

        sc_name = f"fault::{sid}::{fk}"
        fault_hits.append({
            "fault_key": fk,
            "sc_name": sc_name,
            "exp_checks": exp_checks,
            "raised_rules": judged["raised_rules"],
            "non_info_rules": judged["non_info_rules"],
            "by_check": judged["by_check"],
        })
        local_ts_scenarios.append({
            "name": sc_name,
            "remove_ids": sorted(entry["removed_ids"]),
            "add_records": fault_recs,
            "paper_source_ids": sorted(p_src_ids),
            "_raised_rules": judged["raised_rules"],
            "_non_info_rules": judged["non_info_rules"],
            "_target_ids": sorted(target_ids),
            "_injected_pair_roots": sorted(injected_pair_roots),
        })

    return {
        "sid": sid,
        "ts_scenarios": local_ts_scenarios,
        "unmod_flags": local_unmod_flags,
        "unmod_counts": dict(local_unmod_counts),
        "clean_disc_s": clean_disc_s,
        "fault_gqc_s": fault_gqc_s,
        "fault_disc_s": fault_disc_s,
        "fault_hits": fault_hits,
    }


def _evaluate_clean_test_task(
    task: tuple[
        str,
        dict[str, Any],
        dict[str, Any],
        Path,
        dict[str, str],
        dict[str, Any],
    ],
) -> dict[str, Any]:
    assert _POOL_WORKER_CTX is not None
    return _evaluate_single_clean_test(task, _POOL_WORKER_CTX)


def _collect_finding_candidates(run_res: dict[str, Any]) -> list[dict[str, Any]]:
    cands_f: list[dict[str, Any]] = []
    for f in run_res.get("qc_findings", []):
        if f.get("severity") not in ("high", "medium"):
            continue
        rule = str(f.get("rule") or "")
        cands_f.append({
            "label": rule,
            "check_keys": {rule},
            "record_ids": {str(r) for r in (f.get("record_ids") or []) if r},
            "text": f"{f.get('summary') or ''} {json.dumps(f.get('details') or {}, sort_keys=True)}".lower(),
        })
    for d in run_res.get("disc_hits", []):
        rule = str(d.get("rule") or "")
        cands_f.append({
            "label": f"discrepancies:{rule}",
            "check_keys": {f"discrepancies:{rule}", rule, "discrepancies"},
            "record_ids": {str(r) for r in (d.get("record_ids") or []) if r},
            "text": str(d.get("summary") or "").lower(),
        })
    for t in run_res.get("ts_hits", []):
        chk = str(t.get("check") or "")
        rule = str(t.get("rule") or "")
        subj = str(t.get("subject") or "")
        cands_f.append({
            "label": f"{chk}:{rule}" if rule else chk,
            "check_keys": {k for k in (f"{chk}:{rule}" if rule else chk, chk, rule) if k},
            "record_ids": {subj} if subj else set(),
            "text": str(t.get("summary") or "").lower(),
        })
    return cands_f


def _finding_hits_item_target(
    finding: dict[str, Any],
    target_ids: set[str],
    target_vals: list[str],
    promoted_index: dict[str, Any],
) -> bool:
    if not target_ids and not target_vals:
        return True
    expanded_ids = set(finding["record_ids"])
    frontier = list(finding["record_ids"])
    seen = set(frontier)
    while frontier:
        cur = frontier.pop()
        pinfo = promoted_index.get(cur)
        if not pinfo:
            continue
        for nxt in pinfo.get("links") or []:
            if nxt not in seen:
                seen.add(nxt)
                expanded_ids.add(nxt)
                frontier.append(nxt)
    if target_ids and (expanded_ids & target_ids):
        return True
    if target_vals:
        norm_tvals = {_norm_printed(v) for v in target_vals if v}
        for rid in expanded_ids:
            pinfo = promoted_index.get(rid)
            if not pinfo:
                continue
            for vfield in (pinfo.get("pv"), pinfo.get("nv")):
                if vfield is not None and _norm_printed(str(vfield)) in norm_tvals:
                    return True
        text = finding["text"]
        for v in target_vals:
            if v and v.lower() in text:
                return True
    text = finding["text"]
    for tid in target_ids:
        if tid.lower() in text:
            return True
    return False


def run_stage5_quality_checks(
    *,
    root: Path,
    base_db_path: Path,
    snapshot: StoreSnapshot,
    paper_promoted_cache: dict[str, dict[str, Any]],
    scratch_dir: Path,
    checkpoint_dir: Path | None = None,
    resume: bool = False,
    input_hash_base: dict[str, Any] | None = None,
    workers: int = 1,
    split: str = "all",
    cohort: str = "all",
) -> dict[str, Any]:
    """Run Stage 5 quality check evaluations (known findings funnel, negative controls, seeded faults, false alarms)."""
    t_stage5_start = time.perf_counter()
    t_kf_pipe = 0.0
    t_kf_disc = 0.0
    t_clean_disc = 0.0
    t_fault_gqc = 0.0
    t_fault_disc = 0.0
    t_ts = 0.0

    known = build_stage5_known_findings(root, snapshot, split=split, cohort=cohort)
    objs_by_sha, _ = load_archive_index(root)
    directions = kb_disc.default_directions(root / "data/vocab/metric.ttl")
    disc_rules = kb_disc.load_rules(root)

    # Deduplicate Known-Finding pipeline runs by (source_id, archive_key) across targets, negative controls, and MSG.
    kf_items: list[dict[str, Any]] = []
    for bucket in ("targets", "negative_controls", "massspecgym_design_set"):
        kf_items.extend(known[bucket])

    kf_order: list[tuple[str, str]] = []
    kf_seen: set[tuple[str, str]] = set()
    kf_run_cache: dict[tuple[str, str], dict[str, Any]] = {}
    kf_ts_by_key: dict[tuple[str, str], dict[str, Any] | None] = {}
    kf_cost_by_key: dict[tuple[str, str], dict[str, Any]] = {}
    kf_ckpt_paths: dict[tuple[str, str], Path] = {}
    todo_kf: list[Any] = []
    # A source run for several findings counts as held back if any of them is.
    held_back_kf_sids = {item.get("source_id") for item in kf_items if item.get("split") == "test"}

    for item in kf_items:
        if item.get("polarity") == "target" and not item.get("has_implemented_check", True):
            continue
        sid = item.get("source_id")
        akey = item.get("archive_key")
        if not sid or not akey:
            continue
        cache_k = (sid, akey)
        if cache_k in kf_seen:
            continue
        kf_seen.add(cache_k)
        kf_order.append(cache_k)

        raw_bytes = read_archive_bytes(akey, root)
        if raw_bytes is None:
            kf_run_cache[cache_k] = {
                "status": "cache_missing",
                "paper_readable": False,
                "tables": 0,
                "kept_cells": 0,
                "checks_raised": [],
                "qc_findings": [],
                "disc_hits": [],
                "promoted_index": {},
            }
            continue

        # Strip ONLY the evaluated paper's own study (via companion DOI), never other studies in a discrepancy.
        strip_set = {sid}

        kf_input_hash = sha256_canonical({
            "source_id": sid,
            "archive_key": akey,
            "strip_set": sorted(strip_set),
            **(input_hash_base or {}),
        })
        kf_ckpt = (checkpoint_dir / "stage5_kf" / f"{sid}_{akey[:12]}.json") if checkpoint_dir is not None else None
        if kf_ckpt is not None:
            kf_ckpt_paths[cache_k] = kf_ckpt
        if resume and kf_ckpt is not None and kf_ckpt.is_file():
            try:
                saved = json.loads(kf_ckpt.read_text(encoding="utf-8"))
                if saved.get("input_hash") == kf_input_hash:
                    kf_run_cache[cache_k] = saved["run_res"]
                    if saved.get("ts_scenario"):
                        kf_ts_by_key[cache_k] = saved["ts_scenario"]
                    if saved.get("cost_row"):
                        kf_cost_by_key[cache_k] = saved["cost_row"]
                    continue
            except (OSError, json.JSONDecodeError):
                pass

        study_sources = snapshot.study_companion_sources(strip_set)
        obj_meta = objs_by_sha.get(akey, {"sha256": akey, "media_type": "", "origin": ""})
        todo_kf.append((
            sid,
            akey,
            sorted(strip_set),
            sorted(study_sources),
            obj_meta,
            root,
            base_db_path,
            scratch_dir,
            directions,
            disc_rules,
            kf_input_hash,
            "test" if sid in held_back_kf_sids else str(item.get("split") or "external"),
        ))

    clean_eligible_sids = _find_clean_test_papers(paper_promoted_cache, known, snapshot)
    clean_test_sids = [
        sid for sid in clean_eligible_sids
        if (paper_promoted_cache[sid].get("split") or paper_promoted_cache[sid]["paper"].get("split")) == "test"
    ]
    clean_dev_sids = [
        sid for sid in clean_eligible_sids
        if (paper_promoted_cache[sid].get("split") or paper_promoted_cache[sid]["paper"].get("split")) == "dev"
    ]
    clean_run_sids = clean_eligible_sids
    rng = random.Random(SEED)

    serial_wctx: _WorkerContext | None = None
    if todo_kf:
        if workers > 1 and len(todo_kf) > 1:
            max_workers = min(workers, len(todo_kf))
            with concurrent.futures.ProcessPoolExecutor(
                max_workers=max_workers,
                initializer=_init_pool_worker,
                initargs=(root, base_db_path, snapshot.sources_by_id, objs_by_sha, True),
            ) as executor:
                futs = {executor.submit(_evaluate_kf_task, task): (task[0], task[1]) for task in todo_kf}
                for fut in concurrent.futures.as_completed(futs):
                    ck, run_res, ts_sc, cost_row, item_pipe_s, item_disc_s, kf_hash = fut.result()
                    t_kf_pipe += item_pipe_s
                    t_kf_disc += item_disc_s
                    kf_run_cache[ck] = run_res
                    kf_ts_by_key[ck] = ts_sc
                    kf_cost_by_key[ck] = cost_row
                    if ck in kf_ckpt_paths:
                        atomic_write_json(
                            kf_ckpt_paths[ck],
                            {
                                "input_hash": kf_hash,
                                "run_res": run_res,
                                "ts_scenario": ts_sc,
                                "cost_row": cost_row,
                            },
                            indent=None,
                        )
        else:
            serial_wctx = _WorkerContext(
                root=root,
                base_db_path=base_db_path,
                sources_by_id=snapshot.sources_by_id,
                objs_by_sha=objs_by_sha,
                load_disc_cache=True,
            )
            for task in todo_kf:
                ck, run_res, ts_sc, cost_row, item_pipe_s, item_disc_s, kf_hash = _evaluate_single_kf_item(
                    task, serial_wctx
                )
                t_kf_pipe += item_pipe_s
                t_kf_disc += item_disc_s
                kf_run_cache[ck] = run_res
                kf_ts_by_key[ck] = ts_sc
                kf_cost_by_key[ck] = cost_row
                if ck in kf_ckpt_paths:
                    atomic_write_json(
                        kf_ckpt_paths[ck],
                        {
                            "input_hash": kf_hash,
                            "run_res": run_res,
                            "ts_scenario": ts_sc,
                            "cost_row": cost_row,
                        },
                        indent=None,
                    )

    ts_scenarios: list[dict[str, Any]] = []
    kf_cost_rows: list[dict[str, Any]] = []
    for ck in kf_order:
        if kf_ts_by_key.get(ck):
            ts_scenarios.append(kf_ts_by_key[ck])  # type: ignore[arg-type]
        if ck in kf_cost_by_key:
            kf_cost_rows.append(kf_cost_by_key[ck])

    unmodified_flags_pool: list[dict[str, Any]] = []
    unmodified_counts_by_rule: collections.Counter[str] = collections.Counter()
    seeded_results_by_fault: dict[str, dict[str, Any]] = {
        fk: {"description": fdesc, "expected_checks": list(exp), "injected": 0, "raised_expected": 0, "raised_any_non_info": 0, "by_check": collections.Counter()}
        for fk, fdesc, exp in SEEDED_FAULT_DEFS
    }
    seeded_ts_meta: dict[str, tuple[str, tuple[str, ...]]] = {}

    try:
        if clean_run_sids:
            if serial_wctx is None:
                donor_wctx = _WorkerContext(
                    root=root,
                    base_db_path=base_db_path,
                    sources_by_id=snapshot.sources_by_id,
                    objs_by_sha=objs_by_sha,
                    load_disc_cache=(workers <= 1),
                )
            else:
                donor_wctx = serial_wctx
            try:
                donor_removed_ids: set[str] = {
                    rid
                    for sid in clean_run_sids
                    for rid in (paper_promoted_cache[sid].get("removed_ids") or [])
                }
                global_index = object.__new__(kb_pp.KnowledgeBaseIndex)
                _populate_fast_kb_index(
                    global_index,
                    donor_wctx.base_kb_cache,
                    donor_wctx.mem_conn,
                    "__stage5_donors__",
                    donor_removed_ids,
                )
                donors = _find_store_donors(global_index)
            finally:
                if workers > 1 and donor_wctx is not serial_wctx:
                    donor_wctx.close()
                    donor_wctx = None  # type: ignore[assignment]
                    if serial_wctx is not None:
                        serial_wctx.close()
                        serial_wctx = None

            clean_tasks = [
                (sid, paper_promoted_cache[sid], donors, root, directions, disc_rules)
                for sid in clean_run_sids
            ]
            clean_out_by_sid: dict[str, dict[str, Any]] = {}
            if workers > 1 and len(clean_tasks) > 1:
                if serial_wctx is not None:
                    serial_wctx.close()
                    serial_wctx = None
                max_workers = min(workers, len(clean_tasks))
                with concurrent.futures.ProcessPoolExecutor(
                    max_workers=max_workers,
                    initializer=_init_pool_worker,
                    initargs=(root, base_db_path, snapshot.sources_by_id, objs_by_sha, True),
                ) as executor:
                    futs = {executor.submit(_evaluate_clean_test_task, task): task[0] for task in clean_tasks}
                    for fut in concurrent.futures.as_completed(futs):
                        res_ct = fut.result()
                        clean_out_by_sid[res_ct["sid"]] = res_ct
            else:
                if donor_wctx is None:
                    donor_wctx = _WorkerContext(
                        root=root,
                        base_db_path=base_db_path,
                        sources_by_id=snapshot.sources_by_id,
                        objs_by_sha=objs_by_sha,
                        load_disc_cache=True,
                    )
                    serial_wctx = donor_wctx
                else:
                    donor_wctx.ensure_disc_cache()
                    if serial_wctx is None:
                        serial_wctx = donor_wctx
                for task in clean_tasks:
                    res_ct = _evaluate_single_clean_test(task, donor_wctx)
                    clean_out_by_sid[res_ct["sid"]] = res_ct

            for sid in clean_run_sids:
                res_ct = clean_out_by_sid[sid]
                t_clean_disc += res_ct["clean_disc_s"]
                t_fault_gqc += res_ct["fault_gqc_s"]
                t_fault_disc += res_ct["fault_disc_s"]
                unmodified_flags_pool.extend(res_ct["unmod_flags"])
                for k, cnt in res_ct["unmod_counts"].items():
                    unmodified_counts_by_rule[k] += cnt
                ts_scenarios.extend(res_ct["ts_scenarios"])
                for fh in res_ct["fault_hits"]:
                    fk = fh["fault_key"]
                    seeded_results_by_fault[fk]["injected"] += 1
                    for rr, rcnt in (fh.get("by_check") or {}).items():
                        seeded_results_by_fault[fk]["by_check"][rr] += rcnt
                    seeded_ts_meta[fh["sc_name"]] = (fk, tuple(fh["exp_checks"]))
    finally:
        if serial_wctx is not None:
            serial_wctx.close()

    # Execute TS checks (C14-C16) in one batch subprocess if node_modules/.bin/tsx exists
    ts_payload_scenarios = [
        {k: v for k, v in s.items() if not k.startswith("_")} for s in ts_scenarios
    ]
    t_ts0 = time.perf_counter()
    ts_hits_by_name = _run_ts_checks_batch(root=root, scenarios=ts_payload_scenarios, scratch_dir=scratch_dir)
    t_ts = time.perf_counter() - t_ts0
    ts_available = ts_hits_by_name is not None

    # Merge TS C14-C16 findings into Known findings, Unmodified false alarms, and Seeded faults
    if ts_hits_by_name:
        for (sid, akey), res_entry in kf_run_cache.items():
            ts_h = ts_hits_by_name.get(f"kf::{sid}::{akey}", [])
            res_entry["ts_hits"] = ts_h
        for sid in clean_run_sids:
            for th in ts_hits_by_name.get(f"clean::{sid}", []):
                cname = str(th.get("check") or "C14-C16")
                unmodified_counts_by_rule[cname] += 1
                unmodified_flags_pool.append({
                    "source_id": sid,
                    "split": paper_promoted_cache[sid].get("split") or paper_promoted_cache[sid]["paper"].get("split"),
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
        target_ids = set(sc.get("_target_ids") or [])
        injected_pair_roots = set(sc.get("_injected_pair_roots") or [])
        if ts_hits_by_name:
            ts_judged = _evaluate_seeded_fault_findings(
                exp_checks=exp_checks,
                qc_findings=[],
                disc_hits=[],
                ts_hits=ts_hits_by_name.get(sc["name"], []),
                target_ids=target_ids,
                injected_pair_roots=injected_pair_roots,
            )
            raised_rules.update(ts_judged["raised_rules"])
            non_info_rules.update(ts_judged["non_info_rules"])
            for chk, cnt in ts_judged["by_check"].items():
                seeded_results_by_fault[fk]["by_check"][chk] += cnt
        if any(e in raised_rules for e in exp_checks):
            seeded_results_by_fault[fk]["raised_expected"] += 1
        if non_info_rules:
            seeded_results_by_fault[fk]["raised_any_non_info"] += 1

    def _evaluate_known_bucket(
        items: list[dict[str, Any]],
        *,
        allow_massspecgym: bool = False,
        require_expected_target: bool = True,
    ) -> dict[str, Any]:
        rows_out: list[dict[str, Any]] = []
        readable_n = 0
        tables_n = 0
        promoted_n = 0
        found = 0
        missed = 0
        cache_missing = 0
        no_check_impl_n = 0
        miss_reasons: collections.Counter[str] = collections.Counter()
        missing_checks_counter: collections.Counter[str] = collections.Counter()
        for it in items:
            if it.get("is_massspecgym") and not allow_massspecgym:
                continue
            if require_expected_target and not it.get("has_implemented_check", True):
                no_check_impl_n += 1
                for mchk in it.get("missing_expected_checks") or it.get("expected_checks") or []:
                    missing_checks_counter[str(mchk)] += 1
                rows_out.append({
                    **it,
                    "paper_readable": False,
                    "tables_extracted": False,
                    "cells_promoted": False,
                    "expected_check_raised": False,
                    "status": "no_check_implemented",
                    "miss_reason": "no_check_implemented",
                    "checks_raised": [],
                })
                continue
            sid = it.get("source_id")
            akey = it.get("archive_key")
            run_res = kf_run_cache.get((sid, akey)) if (sid and akey) else None
            if run_res is None:
                missed += 1
                miss_reasons["no_archived_object"] += 1
                rows_out.append({
                    **it,
                    "paper_readable": False,
                    "tables_extracted": False,
                    "cells_promoted": False,
                    "expected_check_raised": False,
                    "status": "missed",
                    "miss_reason": "no_archived_object",
                    "checks_raised": [],
                })
                continue
            if run_res["status"] == "cache_missing":
                cache_missing += 1
                rows_out.append({
                    **it,
                    "paper_readable": False,
                    "tables_extracted": False,
                    "cells_promoted": False,
                    "expected_check_raised": False,
                    "status": "cache_missing",
                    "miss_reason": "cache_missing",
                    "checks_raised": [],
                })
                continue

            is_readable = bool(run_res.get("paper_readable"))
            has_tables = int(run_res.get("tables") or 0) > 0
            has_promo = int(run_res.get("kept_cells") or 0) > 0
            if is_readable:
                readable_n += 1
            if has_tables:
                tables_n += 1
            if has_promo:
                promoted_n += 1

            cands_f = _collect_finding_candidates(run_res)
            all_raised = sorted({f["label"] for f in cands_f})
            if not require_expected_target:
                matched_labels = all_raised
            else:
                exp_set = {str(x) for x in (it.get("expected_checks") or [])}
                t_ids = {str(x) for x in (it.get("target_record_ids") or [])}
                t_vals = [str(x) for x in (it.get("target_values") or [])]
                p_idx = run_res.get("promoted_index") or {}
                matched_labels = sorted({
                    f["label"]
                    for f in cands_f
                    if (not exp_set or (f["check_keys"] & exp_set))
                    and _finding_hits_item_target(f, t_ids, t_vals, p_idx)
                })

            if matched_labels:
                found += 1
                rows_out.append({
                    **it,
                    "paper_readable": is_readable,
                    "tables_extracted": has_tables,
                    "cells_promoted": has_promo,
                    "expected_check_raised": True,
                    "status": "found",
                    "checks_raised": matched_labels,
                    "all_checks_raised": all_raised,
                })
            else:
                missed += 1
                if not is_readable:
                    mr = "unreadable_or_fetch_refused"
                elif not has_tables:
                    mr = "no_table_extracted"
                elif not has_promo:
                    mr = "zero_promoted_results"
                elif all_raised:
                    mr = "wrong_check_or_record"
                else:
                    mr = "no_flag_raised"
                miss_reasons[mr] += 1
                rows_out.append({
                    **it,
                    "paper_readable": is_readable,
                    "tables_extracted": has_tables,
                    "cells_promoted": has_promo,
                    "expected_check_raised": False,
                    "status": "missed",
                    "miss_reason": mr,
                    "checks_raised": [],
                    "all_checks_raised": all_raised,
                })

        eval_total = found + missed
        unique_papers_eval = len({
            r.get("source_id")
            for r in rows_out
            if r.get("status") not in ("cache_missing", "no_check_implemented") and r.get("source_id")
        })
        return {
            "total": len(rows_out),
            "unique_papers": unique_papers_eval,
            "evaluated": eval_total,
            "no_check_implemented": no_check_impl_n,
            "no_check_implemented_missing_checks": dict(sorted(missing_checks_counter.items())),
            "cache_missing": cache_missing,
            "funnel": {
                "total": eval_total,
                "paper_readable": readable_n,
                "tables_extracted": tables_n,
                "cells_promoted": promoted_n,
                "expected_check_raised": found,
            },
            "found": found,
            "missed": missed,
            "recall": round(found / eval_total, 4) if eval_total else None,
            "miss_reasons": dict(sorted(miss_reasons.items())),
            "cases": rows_out,
        }

    # Score known-issue targets overall and by bucket
    targets_res = _evaluate_known_bucket(known["targets"], allow_massspecgym=False, require_expected_target=True)
    by_bucket_res = {
        bname: _evaluate_known_bucket(bitems, allow_massspecgym=False, require_expected_target=True)
        for bname, bitems in sorted(known["targets_by_bucket"].items())
    }
    neg_res = _evaluate_known_bucket(known["negative_controls"], allow_massspecgym=False, require_expected_target=False)
    kf_msg_row = _evaluate_known_bucket(known["massspecgym_design_set"], allow_massspecgym=True, require_expected_target=False)

    # Fixed-seed sample of up to 40 flags on unmodified clean test papers for adjudication
    unmod_sorted = sorted(unmodified_flags_pool, key=lambda x: (x["source_id"], str(x["check"]), str(x["summary"])))
    false_alarm_sample = rng.sample(unmod_sorted, min(40, len(unmod_sorted)))

    seeded_summary: dict[str, Any] = {}
    tot_injected = 0
    tot_raised_expected = 0
    injectors_total = 0
    injectors_detected = 0
    for fk, s in seeded_results_by_fault.items():
        inj = s["injected"]
        rexp = s["raised_expected"]
        tot_injected += inj
        tot_raised_expected += rexp
        if inj > 0:
            injectors_total += 1
            if rexp == inj:
                injectors_detected += 1
        seeded_summary[fk] = {
            "description": s["description"],
            "expected_checks": s["expected_checks"],
            "injected": inj,
            "detected_on_injected_record": rexp,
            "raised_any_non_info_on_injected_record": s["raised_any_non_info"],
            "smoke_test_passed": bool(inj > 0 and rexp == inj),
            "smoke_test_pass_share": round(rexp / inj, 4) if inj else None,
            "by_check": dict(sorted(s["by_check"].items())),
        }

    if clean_eligible_sids and clean_dev_sids and not clean_test_sids:
        smoke_label = (
            f"fault injectors detected: {injectors_detected} of {injectors_total} "
            f"(smoke test on {len(clean_dev_sids)} development papers)"
        )
    elif clean_eligible_sids:
        smoke_label = (
            f"fault injectors detected: {injectors_detected} of {injectors_total} "
            f"(smoke test on {len(clean_dev_sids)} development papers, {len(clean_test_sids)} test papers)"
        )
    else:
        smoke_label = "fault injectors detected: 0 of 0 (smoke test: not measured, 0 eligible clean papers kept promoted cells)"

    stage5 = {
        "split": split,
        "ts_checks_available": ts_available,
        "implemented_check_keys": known.get("implemented_check_keys") or [],
        "discrepancy_review_provenance_note": (
            "Discrepancy-review targets and negative controls originate from kb/discrepancies.py; "
            "this bucket measures whether isolated paper intake reproduces the finder rather than external ground truth. "
            "The three awaiting-correction/confirmed-error claim revisions in the store all belong to one unique discrepancy (discrepancy-52a714eb6bb63442, Alavi 2026 AlphaGenome)."
        ),
        "discrepancy_review_claim_counts_by_outcome": known["discrepancy_review_outcome_counts"],
        "discrepancy_review_latest_counts_by_outcome": known["discrepancy_review_latest_outcome_counts"],
        "evidence_concerns_classification_counts": known.get("evidence_concerns_classification_counts") or {},
        "skipped_test_findings_count": len(known.get("skipped_test_findings") or []),
        "known_findings_overall_non_massspecgym": {
            "total_targets": targets_res["total"],
            "unique_papers": targets_res["unique_papers"],
            "evaluated": targets_res["evaluated"],
            "no_check_implemented": targets_res["no_check_implemented"],
            "no_check_implemented_missing_checks": targets_res["no_check_implemented_missing_checks"],
            "cache_missing": targets_res["cache_missing"],
            "funnel": targets_res["funnel"],
            "found": targets_res["found"],
            "missed": targets_res["missed"],
            "recall": targets_res["recall"],
        },
        "no_check_implemented_targets": known.get("no_check_implemented_targets") or [],
        "known_findings_by_category": {
            bname: {k: v for k, v in bres.items() if k != "cases"}
            for bname, bres in by_bucket_res.items()
        },
        "negative_controls_discrepancy_reviews": {
            k: v for k, v in neg_res.items() if k != "cases"
        },
        "massspecgym_design_set_row": {k: v for k, v in kf_msg_row.items() if k != "cases"},
        "known_findings_details": {
            **{bname: bres["cases"] for bname, bres in by_bucket_res.items()},
            "negative_controls": neg_res["cases"],
            "massspecgym_design_set": kf_msg_row["cases"],
        },
        "seeded_faults": {
            "eligible_papers": len(clean_eligible_sids),
            "eligible_dev_papers": len(clean_dev_sids),
            "eligible_test_papers": len(clean_test_sids),
            "clean_eligible_papers": clean_eligible_sids,
            "clean_dev_papers": clean_dev_sids,
            "clean_test_papers": clean_test_sids,
            "judged_on": "injected_record_ids",
            "test_half_status": "measured" if clean_test_sids else "not measured: 0 test papers kept promoted cells",
            "overall_status": "measured" if clean_eligible_sids else "not measured: 0 eligible papers kept promoted cells",
            "smoke_test_label": smoke_label,
            "fault_injectors_total": injectors_total,
            "fault_injectors_detected": injectors_detected,
            "fault_injectors_pass_share": round(injectors_detected / injectors_total, 4) if injectors_total else None,
            "total_injected": tot_injected,
            "total_detected_on_injected_record": tot_raised_expected,
            "smoke_test_pass_share": round(tot_raised_expected / tot_injected, 4) if tot_injected else None,
            "by_fault": seeded_summary,
        },
        "unmodified_test_flags": {
            "clean_eligible_papers_count": len(clean_eligible_sids),
            "clean_test_papers_count": len(clean_test_sids),
            "total_flags": len(unmodified_flags_pool),
            "by_check_or_rule": dict(sorted(unmodified_counts_by_rule.items())),
            "sample_count": len(false_alarm_sample),
        },
    }

    return {
        "stage5": stage5,
        "false_alarm_sample": false_alarm_sample,
        "timing_s": {
            "known_findings_pipeline": round(t_kf_pipe, 4),
            "known_findings_discrepancies": round(t_kf_disc, 4),
            "clean_test_discrepancies": round(t_clean_disc, 4),
            "seeded_faults_ground_qc": round(t_fault_gqc, 4),
            "seeded_faults_discrepancies": round(t_fault_disc, 4),
            "ts_checks_c14_c16": round(t_ts, 4),
            "total": round(time.perf_counter() - t_stage5_start, 4),
            "known_findings_per_item": kf_cost_rows,
        },
    }

"""End-to-end reproducible benchmark paper intake, store grounding, and automated QC.

Runs the full single-paper intake workflow in deterministic sequence:
1. Archive source bytes and extract table geometry (`kb/ingest.py`) or read an existing
   ingest directory (`ingest.json` + `candidates.jsonl`).
2. Promote structured table candidates into deterministic `needs_review` records
   (`kb/promote.py`), preserving all existing promotion receipts and span contracts.
3. Ground promoted records against an existing store SQLite database (`kb/migrate.py`):
   - configuration grounding and control role classification (`configuration_of` and `method_role`) via `kb/ground.py`
   - exact unique canonical dataset linking (`same_data_as`) and task inheritance (`evaluates_task`)
   - store-wide multi-cell copied-table provenance (`paper_compilation` + `original_evaluation`)
4. Run automated literature QC checks (`point-outside-ci`, `domain-bounds`,
   `topk-monotonicity`, `grim-granularity`, `control-configuration-detected`,
   `copied-table-provenance`, `stale-or-concerned-compilation`,
   `cross-study-ordering-conflict`, `cross-study-value-drift`,
   `use-case-pitfall-checklist`, modality/judge hygiene `#605`,
   denominator/cohort hygiene `#606`, artifact license/access `#607`,
   upstream overlap and knowledge cutoff `#608`, and structured
   `metric_parameters` compatibility `#609`) and emit `pipeline.json`,
   `grounding_changes.jsonl`, `linked_batch.jsonl`, and `qc_report.md`.
"""

from __future__ import annotations

import argparse
import collections
import copy
import hashlib
import json
import os
import platform
import re
import sqlite3
import tempfile
import urllib.error
import urllib.request
from decimal import Decimal
from pathlib import Path
from typing import Any, Callable

KB_DIR = Path(__file__).resolve().parent
REPO_ROOT = KB_DIR.parent
import sys

if str(KB_DIR) not in sys.path:
    sys.path.insert(0, str(KB_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

import ground as kb_ground  # noqa: E402
import ingest as kb_ingest  # noqa: E402
import migrate as kb_migrate  # noqa: E402
import promote as kb_promote  # noqa: E402
import search as kb_search  # noqa: E402

SCHEMA_VERSION = "1"
PIPELINE_VERSION = "kb/paper_pipeline.py@1"

PCT_UNIT_METRICS = frozenset({
    "accuracy", "top-1-accuracy", "top-3-accuracy", "top-5-accuracy",
    "top-10-accuracy", "top-20-accuracy", "top-50-accuracy", "top-100-accuracy",
    "precision", "recall", "specificity", "sensitivity", "hit-rate",
})
UNIT_PROB_METRICS = frozenset({
    "auroc", "auprc", "auc", "pr-auc", "roc-auc", "f1", "f1-score",
    "tanimoto", "tanimoto-similarity", "jaccard", "cosine-similarity",
})
CORR_METRICS = frozenset({
    "mcc", "macro-mcc", "matthews-correlation-coefficient",
    "pearson", "pearson-r", "pearson-correlation", "pearson-r-squared",
    "spearman", "spearman-rho", "spearman-correlation",
    "kendall-tau", "r2", "coefficient-of-determination",
})
PROPORTION_METRICS = frozenset({
    "accuracy", "top-1-accuracy", "top-3-accuracy", "top-5-accuracy",
    "top-10-accuracy", "top-20-accuracy", "precision", "recall",
    "sensitivity", "specificity", "hit-rate",
})
TOPK_RE = re.compile(r"^top-(\d+)-(accuracy|recall|hit-rate|mces|error|mae|rmse)$", re.IGNORECASE)
TOPK_HIGHER = frozenset({"accuracy", "recall", "hit-rate"})
CI_BRACKET_RE = re.compile(
    r"^\s*([-+]?\d*(?:\.\d+)?)\s*(?:%?\s*)?[\[(]\s*(?:9\d%\s*CI[:\s]*)?([-+]?\d*(?:\.\d+)?)\s*(?:[-\u2013,]|\bto\b)\s*([-+]?\d*(?:\.\d+)?)\s*%?\s*[\])]\s*$",
    re.IGNORECASE,
)
PRINT_NUM_RE = re.compile(r"[-+]?(?:\d+(?:\.(\d+))?|\.(\d+))")
X100_DETAIL_RE = re.compile(r"(?:printed\s*)?[\u00d7x]\s*100\b", re.IGNORECASE)
CONCERN_STATUSES = frozenset({"superseded", "disputed", "excluded"})

EVIDENCE_MODALITIES = frozenset({"wet_lab_assay", "in_silico_proxy"})
WET_LAB_ASSAY_METRICS = frozenset({
    "hit-rate", "success-rate", "design-yield", "binding-rate", "experimental-hit-rate",
})
WEIGHTS_ACCESS_VALUES = frozenset({
    "public_unauthenticated", "gated_approval", "private_401", "missing_404", "withheld",
})
OPEN_CODE_LICENSES = frozenset({
    "mit", "apache-2.0", "apache 2.0", "bsd-2-clause", "bsd-3-clause", "isc", "mpl-2.0",
})
RESTRICTED_LICENSE_RE = re.compile(
    r"(non[- ]?commercial|\bnc\b|research[- ]?only|license_pending|noassertion|custom|proprietary|community\s+license)",
    re.IGNORECASE,
)
PENDING_LICENSE_RE = re.compile(r"(license_pending|noassertion)", re.IGNORECASE)
REFERENCE_BASELINES = frozenset({"unperturbed_control", "perturbation_centroid"})
METRIC_PARAMETER_KEYS = frozenset({
    "reference_baseline",
    "eval_precision",
    "eval_precision_matches_package_default",
    "attempt_budget_k",
    "matched_diversity_anchor",
    "mutational_depth_bin",
    "epistasis_residual_only",
})
INCOMPATIBLE_PARAM_KEYS = (
    "reference_baseline",
    "attempt_budget_k",
    "matched_diversity_anchor",
    "mutational_depth_bin",
    "epistasis_residual_only",
)
ISO_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}")


def _canonical_dumps(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _to_float(val: Any) -> float | None:
    if isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return None
        try:
            return float(s)
        except ValueError:
            return None
    return None


def _decode_sql_json(val: Any) -> Any:
    if val is None:
        return None
    if isinstance(val, str):
        s = val[1:] if val.startswith("\x00") else val
        try:
            return json.loads(s)
        except ValueError:
            return None
    return val


def _norm_unit(unit: str) -> str:
    u = (unit or "").strip().lower()
    if u in {"percent", "%", "percentage"}:
        return "percent"
    if u in {"fraction", "proportion"}:
        return "fraction"
    if u in {"", "unitless"}:
        return "unitless"
    return u


def _units_compatible(u1: str, u2: str) -> bool:
    n1, n2 = _norm_unit(u1), _norm_unit(u2)
    if n1 == n2:
        return True
    if {n1, n2} <= {"fraction", "unitless"}:
        return True
    return False


def _is_printed_x100(unit: str, unit_detail: Any) -> bool:
    return _norm_unit(unit) == "unitless" and isinstance(unit_detail, str) and bool(X100_DETAIL_RE.search(unit_detail))


def _parse_ci(printed_value: str, uncertainty: Any) -> tuple[float, float] | None:
    unc = _decode_sql_json(uncertainty)
    if isinstance(unc, dict):
        low = _to_float(unc.get("low", unc.get("lower", unc.get("ci_low"))))
        high = _to_float(unc.get("high", unc.get("upper", unc.get("ci_high"))))
        if low is not None and high is not None:
            return (low, high)
    if isinstance(printed_value, str):
        m = CI_BRACKET_RE.match(printed_value)
        if m:
            try:
                return (float(m.group(2)), float(m.group(3)))
            except ValueError:
                return None
    return None


def _infer_proportion_and_decimals(value: float, unit: str, printed: str) -> tuple[float | None, int | None]:
    raw_dec = 2
    if isinstance(printed, str):
        m = PRINT_NUM_RE.search(printed)
        if m:
            raw_dec = len(m.group(1) or m.group(2) or "")
    n_u = _norm_unit(unit)
    if n_u == "percent":
        if not (0.0 <= value <= 100.0):
            return None, None
        return value / 100.0, raw_dec + 2
    if 0.0 <= value <= 1.0:
        return value, raw_dec
    if 1.0 < value <= 100.0 and "%" in str(printed):
        return value / 100.0, raw_dec + 2
    return None, None


def _extract_sample_size(extra: dict[str, Any]) -> int | None:
    for key in (
        "denominator", "total", "reported_denominator", "scored_count",
        "test_count", "test_variants", "variants", "variant_count",
        "sample_count", "n_samples", "test_size",
    ):
        raw = extra.get(key)
        if isinstance(raw, int) and not isinstance(raw, bool):
            return raw
        if isinstance(raw, str) and raw.strip().isdigit():
            return int(raw.strip())
    return None


def _to_pos_int(raw: Any) -> int | None:
    if isinstance(raw, int) and not isinstance(raw, bool):
        return raw if raw > 0 else None
    if isinstance(raw, str) and raw.strip().isdigit():
        val = int(raw.strip())
        return val if val > 0 else None
    return None


def _extract_evaluated_n(rec_attrs: dict[str, Any], ev_attrs: dict[str, Any]) -> int | None:
    for attrs in (rec_attrs, ev_attrs):
        if not isinstance(attrs, dict):
            continue
        for key in ("evaluated_n", "scored_count", "denominator", "reported_denominator"):
            val = _to_pos_int(attrs.get(key))
            if val is not None:
                return val
        cov = _decode_sql_json(attrs.get("coverage")) if isinstance(attrs.get("coverage"), str) else attrs.get("coverage")
        if isinstance(cov, dict):
            val = _to_pos_int(cov.get("evaluated"))
            if val is not None:
                return val
    return None


def _extract_canonical_n(rec_attrs: dict[str, Any], ev_attrs: dict[str, Any], ds_extra: dict[str, Any]) -> int | None:
    for attrs in (rec_attrs, ev_attrs, ds_extra):
        if not isinstance(attrs, dict):
            continue
        val = _to_pos_int(attrs.get("canonical_test_n"))
        if val is not None:
            return val
        cov = _decode_sql_json(attrs.get("coverage")) if isinstance(attrs.get("coverage"), str) else attrs.get("coverage")
        if isinstance(cov, dict):
            val = _to_pos_int(cov.get("relevant"))
            if val is not None:
                return val
    if isinstance(ds_extra, dict):
        return _extract_sample_size(ds_extra)
    return None


def _extract_metric_parameters(
    res_attrs: dict[str, Any],
    ev_attrs: dict[str, Any],
    pr_attrs: dict[str, Any],
) -> dict[str, Any]:
    merged: dict[str, Any] = {}
    for attrs in (pr_attrs, ev_attrs, res_attrs):
        if not isinstance(attrs, dict):
            continue
        raw = attrs.get("metric_parameters")
        if isinstance(raw, str):
            raw = _decode_sql_json(raw)
        if isinstance(raw, dict):
            for k, v in raw.items():
                if k in METRIC_PARAMETER_KEYS and v is not None:
                    merged[k] = v
        for k in METRIC_PARAMETER_KEYS:
            if k in attrs and attrs[k] is not None:
                merged[k] = attrs[k]
    return merged


def _metric_params_compatible(p1: dict[str, Any], p2: dict[str, Any]) -> tuple[bool, list[str]]:
    if not p1 or not p2:
        return True, []
    conflicts: list[str] = []
    for key in INCOMPATIBLE_PARAM_KEYS:
        if key in p1 and key in p2 and p1[key] is not None and p2[key] is not None:
            if p1[key] != p2[key]:
                conflicts.append(key)
    return (len(conflicts) == 0), conflicts


def _extract_iso_date(raw: Any) -> str | None:
    if not isinstance(raw, str):
        return None
    s = raw.strip()
    m = ISO_DATE_RE.match(s)
    return m.group(0) if m else None


def _collect_artifact_urls(attrs: dict[str, Any]) -> list[tuple[str, str]]:
    urls: list[tuple[str, str]] = []
    for key in ("weights_url", "code_url", "repo_url", "url"):
        val = attrs.get(key)
        if isinstance(val, str) and val.strip().startswith(("http://", "https://")):
            urls.append((key, val.strip()))
    extra_urls = attrs.get("artifact_urls")
    if isinstance(extra_urls, list):
        for item in extra_urls:
            if isinstance(item, str) and item.strip().startswith(("http://", "https://")):
                urls.append(("artifact_url", item.strip()))
    return urls


def probe_artifact_urls(
    urls: list[str],
    *,
    fetcher: Callable[[str], int] | None = None,
    timeout: float = 5.0,
) -> dict[str, dict[str, Any]]:
    """Probe artifact URLs (via HEAD/GET or injected fetcher) and classify access status."""
    results: dict[str, dict[str, Any]] = {}
    for url in sorted(set(u.strip() for u in urls if isinstance(u, str) and u.strip())):
        status_code: int | None = None
        error_msg = ""
        if fetcher is not None:
            try:
                status_code = int(fetcher(url))
            except Exception as exc:  # pragma: no cover - defensive
                error_msg = str(exc)
        else:
            for method in ("HEAD", "GET"):
                req = urllib.request.Request(
                    url,
                    method=method,
                    headers={"User-Agent": "rewire-benchmark-data-intake-probe/1.0"},
                )
                try:
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        status_code = int(getattr(resp, "status", 200))
                    break
                except urllib.error.HTTPError as exc:
                    status_code = int(exc.code)
                    if status_code == 405 and method == "HEAD":
                        continue
                    break
                except Exception as exc:
                    error_msg = str(exc)
                    break

        if status_code is None:
            access = "probe_error"
        elif 200 <= status_code < 400:
            access = "public_unauthenticated"
        elif status_code == 401:
            access = "private_401"
        elif status_code == 403:
            access = "gated_approval"
        elif status_code in (404, 410):
            access = "missing_404"
        else:
            access = "probe_error"
        entry: dict[str, Any] = {"url": url, "status": status_code, "access": access}
        if error_msg:
            entry["error"] = error_msg
        results[url] = entry
    return results


class KnowledgeBaseIndex:
    """Read-only index over kb.sqlite for domain-agnostic entity grounding and QC."""

    def __init__(self, conn: sqlite3.Connection, current_study_key: str) -> None:
        self.conn = conn
        self.current_study_key = current_study_key
        self.records: dict[str, dict[str, Any]] = {}
        self.links_from: dict[str, list[dict[str, str]]] = collections.defaultdict(list)
        self.aliases: dict[str, str] = {}
        self.trained_on: dict[str, set[str]] = collections.defaultdict(set)
        self.upstream_components: dict[str, set[str]] = collections.defaultdict(set)
        self.record_sources: dict[str, set[str]] = collections.defaultdict(set)
        self.source_study: dict[str, str] = {}

        for rid, kind, name, desc, status, extra_s in conn.execute(
            "SELECT id, kind, name, description, status, extra FROM record"
        ).fetchall():
            extra = json.loads(extra_s) if extra_s else {}
            self.records[rid] = {
                "id": rid,
                "kind": kind,
                "name": name or "",
                "description": desc or "",
                "status": status or "",
                "extra": extra,
            }
            for tr_ds in (extra.get("trained_on") or []) if isinstance(extra.get("trained_on"), list) else ([extra["trained_on"]] if isinstance(extra.get("trained_on"), str) else []):
                if tr_ds:
                    self.trained_on[rid].add(str(tr_ds))
            for up_c in (extra.get("upstream_components") or []) if isinstance(extra.get("upstream_components"), list) else ([extra["upstream_components"]] if isinstance(extra.get("upstream_components"), str) else []):
                if up_c:
                    self.upstream_components[rid].add(str(up_c))

        for fid, rel, tid in conn.execute(
            "SELECT from_id, relation, to_id FROM link ORDER BY from_id, position"
        ).fetchall():
            self.links_from[fid].append({"relation": rel, "target_id": tid})
            if rel == "alias_of":
                self.aliases[fid] = tid
            elif rel == "trained_on":
                self.trained_on[fid].add(tid)
            elif rel == "uses_upstream_component":
                self.upstream_components[fid].add(tid)

        for rid, sid in conn.execute("SELECT record_id, source_id FROM record_source").fetchall():
            self.record_sources[rid].add(sid)

        for sid, st in conn.execute("SELECT source_id, study_id FROM source_study").fetchall():
            self.source_study[sid] = st

        self.excluded_eval_ids: set[str] = set()
        self.concerned_target_ids: set[str] = set()
        self.use_cases_by_protocol: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        self.use_cases_by_target: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)

        for rid, rec in self.records.items():
            extra = rec["extra"]
            if rec["kind"] == "source":
                for concern in extra.get("evidence_concerns") or []:
                    if isinstance(concern, dict):
                        for tid in concern.get("applies_to") or []:
                            self.concerned_target_ids.add(str(tid))
            elif rec["kind"] == "claim" and rec["status"] not in CONCERN_STATUSES:
                for ex in extra.get("excluded_evaluations") or []:
                    if isinstance(ex, dict) and ex.get("id"):
                        self.excluded_eval_ids.add(str(ex["id"]))
                    elif isinstance(ex, str) and ex:
                        self.excluded_eval_ids.add(ex)
            elif rec["kind"] == "use_case" and rec["status"] not in CONCERN_STATUSES:
                for ex in extra.get("excluded_evaluations") or []:
                    if isinstance(ex, dict) and ex.get("id"):
                        self.excluded_eval_ids.add(str(ex["id"]))
                    elif isinstance(ex, str) and ex:
                        self.excluded_eval_ids.add(ex)
                for lnk in self.links_from.get(rid, []):
                    if lnk["relation"] == "assessed_by":
                        self.use_cases_by_protocol[lnk["target_id"]].append(rec)
                    self.use_cases_by_target[lnk["target_id"]].append(rec)

        system_reported_name: dict[str, str] = {}
        for sid, rep_name in conn.execute("SELECT id, reported_name FROM system").fetchall():
            if rep_name and not str(rep_name).startswith("\x00"):
                system_reported_name[sid] = str(rep_name)

        # Build the shared kb/ground.py index directly from the loaded SQLite store view.
        self.store_records: dict[str, dict[str, Any]] = {}
        for rid, rec in self.records.items():
            attrs = dict(rec.get("extra") or {})
            if rid in system_reported_name and not attrs.get("reported_name"):
                attrs["reported_name"] = system_reported_name[rid]
            self.store_records[rid] = {
                "id": rid,
                "kind": rec["kind"],
                "name": rec["name"],
                "description": rec["description"],
                "status": rec["status"],
                "source_ids": sorted(self.record_sources.get(rid, ())),
                "links": list(self.links_from.get(rid, ())),
                "attributes": attrs,
            }
        self.ground_index = kb_ground.build_store_index(self.store_records)

        # Index active canonical datasets / dataset_subsets (never benchmarks: same_data_as requires dataset/subset).
        self.dataset_by_squash: dict[str, set[str]] = collections.defaultdict(set)
        for rid, rec in self.records.items():
            if rec["kind"] not in ("dataset", "dataset_subset") or rec["status"] in CONCERN_STATUSES:
                continue
            canon = self.canonical(rid)
            if self.records.get(canon, {}).get("status") in CONCERN_STATUSES:
                continue
            if self.records.get(canon, {}).get("kind") not in ("dataset", "dataset_subset"):
                continue
            for cand in [rec["name"], rec["extra"].get("short_name", "")]:
                if isinstance(cand, str) and cand.strip():
                    sq = kb_search.squash(cand)
                    if sq:
                        self.dataset_by_squash[sq].add(canon)

        # Index evaluation parent links (protocol, dataset, same_data_as targets) and task-to-use-case maps.
        self.eval_data_canon: dict[str, str] = {}
        self.eval_task: dict[str, str] = {}
        self.dataset_tasks: dict[str, set[str]] = collections.defaultdict(set)
        self.protocol_task: dict[str, str] = {}
        self.task_to_use_cases: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        for fid, lnks in self.links_from.items():
            rec = self.records.get(fid)
            if not rec or rec["status"] in CONCERN_STATUSES:
                continue
            if rec["kind"] == "protocol":
                for l in lnks:
                    if l["relation"] == "evaluates_task":
                        t_id = self.canonical(l["target_id"])
                        self.protocol_task[fid] = t_id
                        for uc in self.use_cases_by_protocol.get(fid, []):
                            self.task_to_use_cases[t_id].append(uc)
                        break
        for fid, lnks in self.links_from.items():
            rec = self.records.get(fid)
            if not rec or rec["status"] in CONCERN_STATUSES:
                continue
            if rec["kind"] == "evaluation":
                ds_id = next((l["target_id"] for l in lnks if l["relation"] == "data"), None)
                pr_id = next((l["target_id"] for l in lnks if l["relation"] == "assessment"), None)
                task_id = self.protocol_task.get(pr_id or "", "")
                if ds_id:
                    ds_canon = self.resolve_dataset_canonical(ds_id)
                    self.eval_data_canon[fid] = ds_canon
                    if task_id:
                        self.dataset_tasks[ds_canon].add(task_id)
                if task_id:
                    self.eval_task[fid] = task_id

        # Index external study observations from observation_v (deterministic ORDER BY o.id).
        self.other_obs: list[dict[str, Any]] = []
        self.obs_metric_parameters: dict[str, dict[str, Any]] = {}
        self.obs_by_study_root_metric: dict[tuple[str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
        self.other_studies_with_root: dict[str, set[str]] = collections.defaultdict(set)
        self.obs_by_root_dataset_metric: dict[tuple[str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
        self.obs_by_task_or_dataset: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)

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
                sys_id, root_id, root_kind, assess_id,
            ) = row
            if val is None or not root_id or study_id == current_study_key:
                continue
            sys_extra = self.records.get(sys_id, {}).get("extra", {})
            eval_rec = self.records.get(eval_id, {})
            obs_rec = self.records.get(oid, {})
            eval_extra = eval_rec.get("extra", {})
            obs_extra = obs_rec.get("extra", {})
            assess_extra = self.records.get(assess_id, {}).get("extra", {})
            split_val = str(eval_extra.get("split") or "").strip().lower()
            is_concerned = (
                status in CONCERN_STATUSES
                or eval_rec.get("status") in CONCERN_STATUSES
                or eval_id in self.excluded_eval_ids
                or eval_id in self.concerned_target_ids
                or oid in self.concerned_target_ids
                or sys_id in self.concerned_target_ids
                or bool(eval_extra.get("evidence_concerns"))
                or bool(obs_extra.get("evidence_concerns"))
            )
            is_control = bool(sys_extra.get("method_role"))
            ds_canon = self.eval_data_canon.get(eval_id, "")
            task_id = self.eval_task.get(eval_id, "")
            ci = _parse_ci(printed or "", raw_unc if raw_unc is not None else obs_extra.get("uncertainty"))
            obs_unit_detail = str(obs_extra.get("unit_detail") or "")
            metric_params = _extract_metric_parameters(obs_extra, eval_extra, assess_extra)
            if metric_params:
                self.obs_metric_parameters[oid] = metric_params
            entry = {
                "id": oid,
                "metric": metric,
                "direction": direction,
                "unit": unit or "",
                "unit_detail": obs_unit_detail,
                "is_x100": _is_printed_x100(unit or "", obs_unit_detail),
                "value": float(val),
                "printed_value": printed or "",
                "metric_qualifier": qual or "",
                "status": status or "",
                "study_id": study_id or "",
                "evaluation_id": eval_id or "",
                "origin": origin or "",
                "adaptation": adaptation or "",
                "system_id": sys_id or "",
                "root_id": root_id,
                "dataset_canon": ds_canon,
                "split": split_val,
                "task_id": task_id,
                "is_concerned": is_concerned,
                "is_control": is_control,
                "ci": ci,
            }
            self.other_obs.append(entry)
            if not is_concerned and origin != "paper_compilation" and not is_control:
                self.other_studies_with_root[root_id].add(entry["study_id"])
                self.obs_by_study_root_metric[(entry["study_id"], root_id, metric)].append(entry)
                if ds_canon:
                    self.obs_by_root_dataset_metric[(root_id, ds_canon, metric)].append(entry)
                    self.obs_by_task_or_dataset[f"ds:{ds_canon}"].append(entry)
                if task_id:
                    self.obs_by_task_or_dataset[f"task:{task_id}"].append(entry)

    def canonical(self, record_id: str) -> str:
        cur = record_id
        seen: set[str] = set()
        while cur in self.aliases and cur not in seen:
            seen.add(cur)
            cur = self.aliases[cur]
        return cur

    def resolve_dataset_canonical(self, ds_id: str) -> str:
        cur = self.canonical(ds_id)
        seen: set[str] = {cur}
        while True:
            nxt = next(
                (l["target_id"] for l in self.links_from.get(cur, []) if l["relation"] == "same_data_as"),
                None,
            )
            if not nxt or nxt in seen:
                break
            nxt_c = self.canonical(nxt)
            if nxt_c in seen:
                break
            seen.add(nxt_c)
            cur = nxt_c
        return cur


def _open_kb_connection(root: Path, db_path: Path | None) -> tuple[sqlite3.Connection, tempfile.TemporaryDirectory[str] | None]:
    if db_path is not None and Path(db_path).exists():
        conn = sqlite3.connect(str(db_path))
        return conn, None
    default_db = root / "kb" / "build" / "kb.sqlite"
    if default_db.exists():
        conn = sqlite3.connect(str(default_db))
        return conn, None
    tmp_dir = tempfile.TemporaryDirectory(prefix="paper-pipeline-kb-")
    tmp_db = Path(tmp_dir.name) / "kb.sqlite"
    orig = Path.cwd()
    try:
        os.chdir(root)
        conn = sqlite3.connect(str(tmp_db))
        kb_migrate.load(conn)
        kb_migrate.derive(conn)
        conn.commit()
    finally:
        os.chdir(orig)
    return conn, tmp_dir


def ground_promoted_batch(
    batch_records: list[dict[str, Any]],
    index: KnowledgeBaseIndex,
    *,
    ingest_dir: Path | None = None,
    root: Path | None = None,
) -> dict[str, Any]:
    """Propose deterministic, non-overfitted store links and provenance changes on promoted records."""
    orig_by_id = {r["id"]: r for r in batch_records}
    by_id = {r["id"]: copy.deepcopy(r) for r in batch_records}
    changed_ids: set[str] = set()

    def record_change(rid: str, *, set_fields: dict[str, Any] | None = None, links_add: list[dict[str, str]] | None = None) -> None:
        rec = by_id.get(rid)
        if rec is None:
            return
        changed_ids.add(rid)
        if set_fields:
            for path, val in set_fields.items():
                parts = path.split(".")
                if parts[0] == "attributes":
                    cur = rec.setdefault("attributes", {})
                    for p in parts[1:-1]:
                        cur = cur.setdefault(p, {})
                    if val is None:
                        cur.pop(parts[-1], None)
                    else:
                        cur[parts[-1]] = val
        if links_add:
            for l in links_add:
                if l not in rec.get("links", []):
                    rec.setdefault("links", []).append(dict(l))

    config_to_root: dict[str, str] = {}
    control_roles: dict[str, str] = {}
    unresolved_configs: list[str] = []

    row_locs: dict[str, list[tuple[str, int, str]]] = {}
    source_docs: dict[str, Any] = {}
    raw_xml_roots: dict[str, Any] = {}
    if (
        ingest_dir is not None
        and root is not None
        and (ingest_dir / "ingest.json").is_file()
        and (ingest_dir / "candidates.jsonl").is_file()
    ):
        merged_records = dict(index.store_records)
        for rec in batch_records:
            merged_records.setdefault(str(rec["id"]), rec)
        _, row_locs, source_docs, raw_xml_roots = kb_ground.load_batch_source_context(
            ingest_dir, batch_records, merged_records, root
        )

    # 1. Ground configurations and classify control roles using kb/ground.py's shared decision function.
    doc_sentence_cache: dict[str, list[tuple[str, str, bool]]] = {}
    for rid in sorted(by_id):
        rec = by_id[rid]
        if rec["kind"] != "configuration":
            continue
        dec = kb_ground.decide_configuration(
            rec,
            index.ground_index,
            row_locations=row_locs.get(rid),
            source_docs=source_docs,
            raw_xml_roots=raw_xml_roots,
            doc_sentence_cache=doc_sentence_cache,
        )
        decision_kind = dec["decision"]
        if decision_kind == "grounded" and dec.get("parent_id"):
            target_id = str(dec["parent_id"])
            config_to_root[rid] = target_id
            set_fields: dict[str, Any] = {}
            attrs = rec.get("attributes") or {}
            if dec.get("checkpoint") and not attrs.get("checkpoint"):
                set_fields["attributes.checkpoint"] = dec["checkpoint"]
            if dec.get("version") and not attrs.get("version"):
                set_fields["attributes.version"] = dec["version"]
            record_change(
                rid,
                set_fields=set_fields or None,
                links_add=[{"relation": "configuration_of", "target_id": target_id}],
            )
        elif decision_kind == "baseline_or_method" and dec.get("method_role"):
            role = str(dec["method_role"])
            control_roles[rid] = role
            record_change(rid, set_fields={"attributes.method_role": role})
        else:
            unresolved_configs.append(rid)

    # 2. Canonical dataset linking (`same_data_as`).
    ds_to_canon: dict[str, str] = {}
    for rid in sorted(by_id):
        rec = by_id[rid]
        if rec["kind"] not in ("dataset", "dataset_subset"):
            continue
        cond = str(rec.get("attributes", {}).get("condition") or rec.get("name") or "").strip()
        # Try condition tail or dataset label.
        candidates = [cond]
        if " - " in cond:
            candidates.append(cond.split(" - ")[-1].strip())
        if ": " in cond:
            candidates.append(cond.split(": ")[-1].strip())
        matched: set[str] = set()
        for c in candidates:
            sq = kb_search.squash(c)
            if sq and sq in index.dataset_by_squash:
                matched.update(index.dataset_by_squash[sq])
        if len(matched) == 1:
            target = next(iter(matched))
            ds_to_canon[rid] = target
            record_change(rid, links_add=[{"relation": "same_data_as", "target_id": target}])

    # 3. Canonical task linking (`evaluates_task`) from uniquely linked dataset tasks.
    eval_by_id = {rid: rec for rid, rec in by_id.items() if rec["kind"] == "evaluation"}
    proto_evals: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for ev in eval_by_id.values():
        pr_id = next((l["target_id"] for l in ev.get("links", []) if l["relation"] == "assessment"), None)
        if pr_id:
            proto_evals[pr_id].append(ev)

    linked_tasks: set[str] = set()
    unlinked_protocols: list[str] = []
    for rid in sorted(by_id):
        rec = by_id[rid]
        if rec["kind"] != "protocol":
            continue
        existing_task = next((l["target_id"] for l in rec.get("links", []) if l["relation"] == "evaluates_task"), None)
        if existing_task:
            linked_tasks.add(existing_task)
            continue
        cand_tasks: set[str] = set()
        for ev in proto_evals.get(rid, []):
            ds_id = next((l["target_id"] for l in ev.get("links", []) if l["relation"] == "data"), None)
            if ds_id and ds_id in ds_to_canon:
                cand_tasks.update(index.dataset_tasks.get(ds_to_canon[ds_id], set()))
        if len(cand_tasks) == 1:
            t_id = next(iter(cand_tasks))
            linked_tasks.add(t_id)
            record_change(
                rid,
                links_add=[{"relation": "evaluates_task", "target_id": t_id}],
                set_fields={"attributes.task_link_exemption": None},
            )
        else:
            unlinked_protocols.append(rid)

    # 4. Copied-table detection against `kb.sqlite` (`paper_compilation` + `original_evaluation`).
    results_by_eval: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    results_by_table: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for rid in sorted(by_id):
        rec = by_id[rid]
        if rec["kind"] != "result":
            continue
        ev_id = next((l["target_id"] for l in rec.get("links", []) if l["relation"] in ("evaluation", "about")), None)
        if ev_id:
            results_by_eval[ev_id].append(rec)
            ev = by_id.get(ev_id, {})
            src_tbl = str(rec.get("attributes", {}).get("source_table") or "").strip()
            if src_tbl:
                tbl_key = src_tbl
            else:
                tbl = str(ev.get("attributes", {}).get("source_locator") or "Table")
                tbl_key = tbl.split(" · ")[0].split(", ")[0].strip()
            results_by_table[tbl_key].append(rec)

    copied_eval_links: dict[str, dict[str, Any]] = {}
    for tbl_key, tbl_results in sorted(results_by_table.items()):
        # Gather (root_id, metric, value, unit, eval_id) from this table.
        table_cells: list[tuple[str, str, float, str, str]] = []
        for res in tbl_results:
            ev_id = next((l["target_id"] for l in res.get("links", []) if l["relation"] in ("evaluation", "about")), None)
            ev = by_id.get(ev_id or "", {})
            sys_id = next((l["target_id"] for l in ev.get("links", []) if l["relation"] == "system"), None)
            root_id = config_to_root.get(sys_id or "")
            metric = str(res.get("attributes", {}).get("metric") or "")
            unit = str(res.get("attributes", {}).get("unit") or "")
            val_f = _to_float(res.get("attributes", {}).get("numeric_value"))
            if root_id and metric and val_f is not None and ev_id:
                table_cells.append((root_id, metric, val_f, unit, ev_id))
        if len(table_cells) < 3:
            continue

        # Candidate external studies sharing >= 2 root systems with this table.
        cand_studies: dict[str, int] = collections.Counter()
        roots_in_tbl = {r for r, _, _, _, _ in table_cells}
        for r in roots_in_tbl:
            for st in index.other_studies_with_root.get(r, set()):
                cand_studies[st] += 1

        for study_id, shared_root_cnt in sorted(cand_studies.items()):
            if shared_root_cnt < 2:
                continue
            matched_pairs: list[tuple[str, str, str, float]] = []
            shared_pairs = 0
            for root_id, metric, val, unit, ev_id in table_cells:
                ext_rows = [
                    e for e in index.obs_by_study_root_metric.get((study_id, root_id, metric), [])
                    if _units_compatible(unit, e["unit"])
                ]
                if not ext_rows:
                    continue
                shared_pairs += 1
                best_ext = next((e for e in ext_rows if abs(e["value"] - val) <= 1e-6), None)
                if best_ext is not None:
                    matched_pairs.append((ev_id, best_ext["evaluation_id"], root_id, val))
            matched_roots = {m[2] for m in matched_pairs}
            if len(matched_pairs) >= 3 and len(matched_roots) >= 2 and shared_pairs > 0:
                consistency = len(matched_pairs) / shared_pairs
                if consistency >= 0.85:
                    for ev_id, ext_eval_id, _, _ in matched_pairs:
                        if ev_id not in copied_eval_links:
                            copied_eval_links[ev_id] = {
                                "source_study": study_id,
                                "original_evaluation": ext_eval_id,
                                "table": tbl_key,
                                "consistency": round(consistency, 3),
                            }
                            record_change(
                                ev_id,
                                set_fields={"attributes.origin": "paper_compilation"},
                                links_add=[{"relation": "original_evaluation", "target_id": ext_eval_id}],
                            )

    # Collect matched use cases & checklists (via protocol links, task-to-use-case maps, or direct targets).
    matched_use_cases: dict[str, dict[str, Any]] = {}
    for t_id in linked_tasks:
        for uc in index.task_to_use_cases.get(t_id, []):
            matched_use_cases[uc["id"]] = uc
    for target in list(linked_tasks) + list(ds_to_canon.values()) + list(config_to_root.values()):
        for uc in index.use_cases_by_target.get(target, []):
            matched_use_cases[uc["id"]] = uc

    ordered_changes = []
    for rid in sorted(changed_ids):
        orig = orig_by_id.get(rid)
        updated = by_id.get(rid)
        if orig is None or updated is None:
            continue
        base_sha = _sha256_bytes(kb_promote.js_dumps(orig).encode("utf-8"))
        new_sha = _sha256_bytes(kb_promote.js_dumps(updated).encode("utf-8"))
        if base_sha != new_sha:
            ordered_changes.append({
                "id": rid,
                "base_sha256": base_sha,
                "sha256": new_sha,
                "record": updated,
            })
    ordered_linked = [by_id[r["id"]] for r in batch_records]

    return {
        "changes": ordered_changes,
        "linked_records": ordered_linked,
        "config_to_root": config_to_root,
        "control_roles": control_roles,
        "unresolved_configs": unresolved_configs,
        "ds_to_canon": ds_to_canon,
        "linked_tasks": sorted(linked_tasks),
        "unlinked_protocols": unlinked_protocols,
        "copied_eval_links": copied_eval_links,
        "matched_use_cases": [matched_use_cases[k] for k in sorted(matched_use_cases)],
    }


def run_paper_qc(
    grounded: dict[str, Any],
    index: KnowledgeBaseIndex,
    *,
    probe_results: dict[str, dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Run automated literature QC checks on the grounded paper batch."""
    findings: list[dict[str, Any]] = []
    linked = grounded["linked_records"]
    by_id = {r["id"]: r for r in linked}
    config_to_root = grounded["config_to_root"]
    control_roles = grounded["control_roles"]
    ds_to_canon = grounded["ds_to_canon"]
    copied_eval_links = grounded["copied_eval_links"]
    probe_map = probe_results or {}

    obs_mp_map = getattr(index, "obs_metric_parameters", None)

    def _ext_mp(e: dict[str, Any]) -> dict[str, Any]:
        if isinstance(obs_mp_map, dict):
            return obs_mp_map.get(e["id"], {})
        obs_ex = index.records.get(e.get("id", ""), {}).get("extra", {})
        ev_ex = index.records.get(e.get("evaluation_id", ""), {}).get("extra", {})
        return _extract_metric_parameters(obs_ex, ev_ex, {})

    def _rec_attrs(rid: str) -> dict[str, Any]:
        if rid in by_id:
            a = by_id[rid].get("attributes")
            return a if isinstance(a, dict) else {}
        if rid in index.records:
            a = index.records[rid].get("extra")
            return a if isinstance(a, dict) else {}
        return {}

    # 1. `point-outside-ci`, 2. `domain-bounds`, 4. `grim-granularity`, & accumulate groups for #605/#606/#609.
    topk_groups: dict[tuple[str, str, str, str], dict[str, list[tuple[int, float, str]]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    paper_non_control_cells: list[dict[str, Any]] = []
    slice_eval_denoms: dict[tuple[str, str, str, str], list[tuple[str, str, int]]] = collections.defaultdict(list)
    slice_metric_params: dict[tuple[str, str, str, str], list[tuple[str, dict[str, Any]]]] = collections.defaultdict(list)
    ds_metric_modalities: dict[tuple[str, str], dict[str, list[str]]] = collections.defaultdict(
        lambda: collections.defaultdict(list)
    )
    missing_judge_hits: set[str] = set()
    mismatched_denom_rows: set[str] = set()
    precision_mismatch_seen: set[str] = set()

    for rec in linked:
        if rec["kind"] != "result":
            continue
        attrs = rec.get("attributes", {})
        metric = str(attrs.get("metric") or "")
        unit = str(attrs.get("unit") or "")
        val_f = _to_float(attrs.get("numeric_value"))
        printed = str(attrs.get("printed_value") or "")
        qual = str(attrs.get("metric_qualifier") or "")
        if val_f is None:
            continue
        ev_id = next((l["target_id"] for l in rec.get("links", []) if l["relation"] in ("evaluation", "about")), "")
        ev = by_id.get(ev_id, {})
        ev_attrs = ev.get("attributes", {})
        sys_id = next((l["target_id"] for l in ev.get("links", []) if l["relation"] == "system"), "")
        pr_id = next((l["target_id"] for l in ev.get("links", []) if l["relation"] == "assessment"), "")
        ds_id = next((l["target_id"] for l in ev.get("links", []) if l["relation"] == "data"), "")
        pr_attrs = _rec_attrs(pr_id)
        ds_local_attrs = _rec_attrs(ds_id)
        split_val = str(ev_attrs.get("split") or "").strip().lower()
        root_id = config_to_root.get(sys_id, "")
        ds_canon = ds_to_canon.get(ds_id, "")
        ds_canon_attrs = _rec_attrs(ds_canon) if ds_canon else {}
        ds_merged_attrs = {**ds_canon_attrs, **ds_local_attrs}
        is_copied = ev_id in copied_eval_links or ev_attrs.get("origin") == "paper_compilation"
        is_control = sys_id in control_roles
        metric_params = _extract_metric_parameters(attrs, ev_attrs, pr_attrs)

        # Check 1: point-outside-ci
        ci = _parse_ci(printed, attrs.get("uncertainty"))
        if ci is not None:
            lo, hi = ci
            if lo > hi + 1e-9 or val_f < lo - 1e-6 or val_f > hi + 1e-6:
                findings.append({
                    "rule": "point-outside-ci",
                    "severity": "high",
                    "category": "mathematical_consistency",
                    "summary": f"Result {rec['id']} ({metric}) has value {val_f} outside reported CI [{lo}, {hi}].",
                    "record_ids": [rec["id"]],
                    "details": {"metric": metric, "value": val_f, "ci": [lo, hi], "printed_value": printed},
                })

        # Check 2: domain-bounds
        u_norm = _norm_unit(unit)
        m_lo = metric.lower()
        unit_detail = str(attrs.get("unit_detail") or "")
        is_x100 = _is_printed_x100(unit, unit_detail)
        out_of_bounds = False
        bound_desc = ""
        if u_norm == "percent" and (val_f < -1e-6 or val_f > 100.0 + 1e-6):
            out_of_bounds, bound_desc = True, "[0, 100]%"
        elif (m_lo in UNIT_PROB_METRICS or m_lo in PCT_UNIT_METRICS) and u_norm in {"fraction", "unitless"}:
            if is_x100:
                if val_f < -1e-6 or val_f > 100.0 + 1e-6:
                    out_of_bounds, bound_desc = True, "[0, 100] (printed x100)"
            elif val_f < -1e-6 or val_f > 1.0 + 1e-6:
                out_of_bounds, bound_desc = True, "[0, 1]"
        elif m_lo in CORR_METRICS:
            if is_x100:
                if val_f < -100.0 - 1e-6 or val_f > 100.0 + 1e-6:
                    out_of_bounds, bound_desc = True, "[-100, 100] (printed x100)"
            elif val_f < -1.0 - 1e-6 or val_f > 1.0 + 1e-6:
                out_of_bounds, bound_desc = True, "[-1, 1]"
        if out_of_bounds:
            details: dict[str, Any] = {"metric": metric, "value": val_f, "unit": unit, "expected_bounds": bound_desc}
            if unit_detail:
                details["unit_detail"] = unit_detail
            findings.append({
                "rule": "domain-bounds",
                "severity": "high",
                "category": "mathematical_consistency",
                "summary": f"Result {rec['id']} ({metric}) value {val_f} falls outside domain bounds {bound_desc}.",
                "record_ids": [rec["id"]],
                "details": details,
            })

        # Accumulate Check 3: topk-monotonicity (keep normalized unit to avoid fraction/percent mixing)
        m_topk = TOPK_RE.match(m_lo)
        if m_topk and sys_id and pr_id:
            k_val = int(m_topk.group(1))
            family = m_topk.group(2).lower()
            topk_val = val_f * 100.0 if (
                family in TOPK_HIGHER
                and not is_x100
                and (u_norm == "fraction" or (u_norm == "unitless" and 0.0 <= val_f <= 1.0))
            ) else val_f
            topk_groups[(sys_id, pr_id, split_val, qual)][family].append((k_val, topk_val, rec["id"]))

        # Check 4: grim-granularity (Brown & Heathers 2017)
        if m_lo in PROPORTION_METRICS and ds_canon:
            ds_extra = index.records.get(ds_canon, {}).get("extra", {})
            n_val = _extract_sample_size(ds_extra)
            if n_val is not None and 5 <= n_val <= 10000:
                prop, p_dec = _infer_proportion_and_decimals(val_f, unit, printed)
                if prop is not None and p_dec is not None:
                    eps = 0.5 * (10.0 ** (-p_dec))
                    if 2.0 * eps * n_val < 1.0:
                        nearest_k = round(prop * n_val)
                        if abs((nearest_k / n_val) - prop) > eps + 1e-12:
                            findings.append({
                                "rule": "grim-granularity",
                                "severity": "medium",
                                "category": "mathematical_consistency",
                                "summary": (
                                    f"Result {rec['id']} ({metric}={printed or val_f}) is mathematically impossible "
                                    f"for an integer numerator over dataset size N={n_val}."
                                ),
                                "record_ids": [rec["id"], ds_canon],
                                "details": {"metric": metric, "value": val_f, "unit": unit, "N": n_val, "proportion": prop},
                            })

        # Accumulate Check 11 (#605): modality & judge tracking
        ev_mod = str(ev_attrs.get("evidence_modality") or pr_attrs.get("evidence_modality") or "").strip().lower()
        if not ev_mod:
            ev_links = ev.get("links", []) + by_id.get(pr_id, {}).get("links", [])
            for lnk in ev_links:
                if lnk.get("relation") in ("evaluator", "judged_by"):
                    m_cand = str(_rec_attrs(lnk["target_id"]).get("evidence_modality") or "").strip().lower()
                    if m_cand in EVIDENCE_MODALITIES:
                        ev_mod = m_cand
                        break
        if ev_mod in EVIDENCE_MODALITIES:
            ds_key_mod = ds_canon or ds_id
            if ds_key_mod:
                ds_metric_modalities[(ds_key_mod, m_lo)][ev_mod].append(rec["id"])
            if ev_mod == "in_silico_proxy" and m_lo in WET_LAB_ASSAY_METRICS:
                judge_id = str(ev_attrs.get("judge_evaluator_id") or pr_attrs.get("judge_evaluator_id") or "").strip()
                if not judge_id:
                    ev_links = ev.get("links", []) + by_id.get(pr_id, {}).get("links", [])
                    for lnk in ev_links:
                        if lnk.get("relation") in ("evaluator", "judged_by"):
                            j_attrs = _rec_attrs(lnk["target_id"])
                            cand_j = str(j_attrs.get("judge_evaluator_id") or lnk["target_id"] or "").strip()
                            if j_attrs.get("judge_evaluator_id") or _rec_attrs(lnk["target_id"]):
                                judge_id = cand_j
                                break
                if not judge_id:
                    target_rec_id = pr_id or rec["id"]
                    if target_rec_id not in missing_judge_hits:
                        missing_judge_hits.add(target_rec_id)
                        findings.append({
                            "rule": "in-silico-proxy-missing-judge",
                            "severity": "medium",
                            "category": "modality_hygiene",
                            "summary": (
                                f"In-silico proxy {target_rec_id} reports wet-lab style metric '{metric}' "
                                "without specifying judge_evaluator_id."
                            ),
                            "record_ids": [target_rec_id, rec["id"]],
                            "details": {"metric": metric, "evidence_modality": ev_mod},
                        })

        # Check 12 (#606): per-row denominator tracking and canonical comparison
        eval_n = _extract_evaluated_n(attrs, ev_attrs)
        canon_n = _extract_canonical_n(attrs, ev_attrs, ds_merged_attrs)
        if eval_n is not None:
            if pr_id or ds_id:
                slice_eval_denoms[(pr_id, ds_id, m_lo, split_val)].append((rec["id"], sys_id, eval_n))
            if canon_n is not None and eval_n < canon_n and rec["id"] not in mismatched_denom_rows:
                mismatched_denom_rows.add(rec["id"])
                findings.append({
                    "rule": "mismatched-row-denominator",
                    "severity": "high",
                    "category": "mathematical_consistency",
                    "summary": (
                        f"Result {rec['id']} ({metric}) evaluates {eval_n} items vs canonical test size "
                        f"{canon_n} ({canon_n - eval_n} missing)."
                    ),
                    "record_ids": [rec["id"]] + ([ds_id] if ds_id else []),
                    "details": {"metric": metric, "evaluated_n": eval_n, "canonical_test_n": canon_n, "missing_n": canon_n - eval_n},
                })

        # Accumulate Check 15 (#609): structured metric_parameters
        if metric_params:
            if metric_params.get("eval_precision_matches_package_default") is False and rec["id"] not in precision_mismatch_seen:
                precision_mismatch_seen.add(rec["id"])
                findings.append({
                    "rule": "eval-precision-default-mismatch",
                    "severity": "medium",
                    "category": "reproducibility_hygiene",
                    "summary": (
                        f"Result {rec['id']} ({metric}) ran under eval_precision={metric_params.get('eval_precision')!r} "
                        "rather than the released package default precision."
                    ),
                    "record_ids": [rec["id"]],
                    "details": dict(metric_params),
                })
            if pr_id or ds_id:
                slice_metric_params[(pr_id, ds_id, m_lo, split_val)].append((rec["id"], metric_params))

        if not is_control and root_id:
            paper_non_control_cells.append({
                "result_id": rec["id"],
                "eval_id": ev_id,
                "root_id": root_id,
                "metric": metric,
                "unit": unit,
                "is_x100": is_x100,
                "value": val_f,
                "origin": str(ev_attrs.get("origin") or "unreported"),
                "direction": str(attrs.get("metric_direction") or "higher"),
                "ds_canon": ds_canon,
                "split": split_val,
                "is_copied": is_copied,
                "ci": ci,
                "metric_parameters": metric_params,
            })

    # Emit Check 3: topk-monotonicity (check all pairs k1 < k2)
    for (sys_id, pr_id, split_val, qual), fam_map in sorted(topk_groups.items()):
        for family, pts in sorted(fam_map.items()):
            if len(pts) < 2:
                continue
            pts_sorted = sorted(pts, key=lambda x: (x[0], x[2]))
            higher_better = family in TOPK_HIGHER
            for i in range(len(pts_sorted)):
                for j in range(i + 1, len(pts_sorted)):
                    k1, v1, id1 = pts_sorted[i]
                    k2, v2, id2 = pts_sorted[j]
                    if k1 >= k2:
                        continue
                    if higher_better and v1 > v2 + 0.05:
                        findings.append({
                            "rule": "topk-monotonicity",
                            "severity": "high",
                            "category": "mathematical_consistency",
                            "summary": f"Inverted Top-{k1} ({v1}) > Top-{k2} ({v2}) on higher-is-better {family}.",
                            "record_ids": [id1, id2],
                            "details": {"family": family, "k_small": k1, "v_small": v1, "k_large": k2, "v_large": v2},
                        })
                    else:
                        tol = max(1e-4, 0.0005 * max(abs(v1), abs(v2)))
                        if (not higher_better) and v1 + tol < v2:
                            findings.append({
                                "rule": "topk-monotonicity",
                                "severity": "high",
                                "category": "mathematical_consistency",
                                "summary": f"Inverted Top-{k1} ({v1}) < Top-{k2} ({v2}) on lower-is-better best-of-k {family}.",
                                "record_ids": [id1, id2],
                                "details": {"family": family, "k_small": k1, "v_small": v1, "k_large": k2, "v_large": v2},
                            })

    # Check 5: control-configuration-detected
    if control_roles:
        findings.append({
            "rule": "control-configuration-detected",
            "severity": "info",
            "category": "control_hygiene",
            "summary": f"Auto-tagged {len(control_roles)} oracle/null control configuration(s) to prevent board pollution.",
            "record_ids": sorted(control_roles.keys()),
            "details": {"roles": dict(sorted(control_roles.items()))},
        })

    # Check 6: copied-table-provenance & Check 7: stale-or-concerned-compilation
    if copied_eval_links:
        by_table_source: dict[tuple[str, str], list[str]] = collections.defaultdict(list)
        for ev_id, meta in sorted(copied_eval_links.items()):
            by_table_source[(meta["table"], meta["source_study"])].append(ev_id)
        for (tbl, st), ev_ids in sorted(by_table_source.items()):
            findings.append({
                "rule": "copied-table-provenance",
                "severity": "medium",
                "category": "provenance",
                "summary": f"{tbl} shares {len(ev_ids)} verbatim copied evaluation(s) with prior study {st}; marked as paper_compilation.",
                "record_ids": sorted(ev_ids),
                "details": {"table": tbl, "source_study": st, "count": len(ev_ids)},
            })

    # Stale or concerned compilation check: check copied evals and unreported cells matching concerned store rows.
    concerned_by_rm: dict[tuple[str, str], list[dict[str, Any]]] = collections.defaultdict(list)
    for ext in index.other_obs:
        if ext["is_concerned"]:
            concerned_by_rm[(ext["root_id"], ext["metric"])].append(ext)

    concerned_hits: set[tuple[str, str]] = set()
    for cell in paper_non_control_cells:
        if not cell["is_copied"] and cell["eval_id"] not in copied_eval_links and cell["origin"] not in ("paper_compilation", "unreported"):
            continue
        for ext in concerned_by_rm.get((cell["root_id"], cell["metric"]), ()):
            if not _units_compatible(cell["unit"], ext["unit"]):
                continue
            if cell["ds_canon"] and ext["dataset_canon"] and cell["ds_canon"] != ext["dataset_canon"]:
                continue
            if abs(ext["value"] - cell["value"]) <= 1e-4:
                key = (cell["result_id"], ext["id"])
                if key not in concerned_hits:
                    concerned_hits.add(key)
                    findings.append({
                        "rule": "stale-or-concerned-compilation",
                        "severity": "high",
                        "category": "provenance",
                        "summary": (
                            f"Copied/unreported result {cell['result_id']} ({cell['root_id']} {cell['metric']}={cell['value']}) "
                            f"matches upstream concerned/superseded observation {ext['id']} from {ext['study_id']}."
                        ),
                        "record_ids": [cell["result_id"], ext["id"]],
                        "details": {"upstream_status": ext["status"], "upstream_study": ext["study_id"], "value": cell["value"]},
                    })

    # Check 8: cross-study-ordering-conflict & Check 9: cross-study-value-drift
    fresh_cells = [c for c in paper_non_control_cells if not c["is_copied"]]
    # Group fresh cells by (ds_canon, split, metric, norm_unit, is_x100) to find unit-consistent pairwise orderings.
    cells_by_slice: dict[tuple[str, str, str, str, bool], list[dict[str, Any]]] = collections.defaultdict(list)
    for c in fresh_cells:
        if c["ds_canon"]:
            cells_by_slice[(c["ds_canon"], c["split"], c["metric"], _norm_unit(c["unit"]), c["is_x100"])].append(c)

    pair_votes: dict[tuple[str, str], dict[str, int]] = collections.defaultdict(lambda: {"a": 0, "b": 0})
    pair_shared_ds: dict[tuple[str, str], set[str]] = collections.defaultdict(set)
    for (ds_c, _sp, _m, _u, _x100), rows in cells_by_slice.items():
        if len(rows) < 2:
            continue
        by_root: dict[str, dict[str, Any]] = {}
        for r in rows:
            prev = by_root.get(r["root_id"])
            hb = r["direction"] != "lower"
            if prev is None or (r["value"] > prev["value"] if hb else r["value"] < prev["value"]):
                by_root[r["root_id"]] = r
        roots = sorted(by_root)
        for i in range(len(roots)):
            for j in range(i + 1, len(roots)):
                ra, rb = roots[i], roots[j]
                ok_pair, _ = _metric_params_compatible(by_root[ra].get("metric_parameters", {}), by_root[rb].get("metric_parameters", {}))
                if not ok_pair:
                    continue
                va, vb = by_root[ra]["value"], by_root[rb]["value"]
                if abs(va - vb) <= 1e-6:
                    continue
                hb = by_root[ra]["direction"] != "lower"
                a_wins = (va > vb) if hb else (va < vb)
                pair_votes[(ra, rb)]["a" if a_wins else "b"] += 1
                pair_shared_ds[(ra, rb)].add(ds_c)

    for (ra, rb), votes in sorted(pair_votes.items()):
        tot = votes["a"] + votes["b"]
        if tot < 2:
            continue
        share_a = votes["a"] / tot
        if share_a < 0.75 and (1.0 - share_a) < 0.75:
            continue
        paper_winner = ra if share_a >= 0.75 else rb
        # Check external studies on shared canonical datasets or tasks (same metric + compatible unit).
        shared_keys = [f"ds:{d}" for d in pair_shared_ds[(ra, rb)]]
        for t_id in grounded["linked_tasks"]:
            shared_keys.append(f"task:{t_id}")
        ext_by_study: dict[str, dict[str, int]] = collections.defaultdict(lambda: {"a": 0, "b": 0})
        seen_ext_cmp: set[tuple[str, str, str, str, str]] = set()
        for skey in shared_keys:
            rows = index.obs_by_task_or_dataset.get(skey, [])
            grouped: dict[tuple[str, str, str, str, str, bool], dict[str, dict[str, Any]]] = collections.defaultdict(dict)
            for e in rows:
                if e["root_id"] in (ra, rb):
                    gkey = (e["study_id"], e["dataset_canon"] or e["evaluation_id"], e["split"], e["metric"], _norm_unit(e["unit"]), e["is_x100"])
                    if e["root_id"] not in grouped[gkey]:
                        grouped[gkey][e["root_id"]] = e
            for gkey, rm in grouped.items():
                if gkey in seen_ext_cmp or ra not in rm or rb not in rm:
                    continue
                ok_ext, _ = _metric_params_compatible(_ext_mp(rm[ra]), _ext_mp(rm[rb]))
                if not ok_ext:
                    continue
                seen_ext_cmp.add(gkey)
                va, vb = rm[ra]["value"], rm[rb]["value"]
                if abs(va - vb) <= 1e-6:
                    continue
                hb = rm[ra]["direction"] != "lower"
                ext_by_study[gkey[0]]["a" if ((va > vb) if hb else (va < vb)) else "b"] += 1
        opposite_studies = []
        for st_id, evotes in sorted(ext_by_study.items()):
            etot = evotes["a"] + evotes["b"]
            if etot < 2:
                continue
            esha = evotes["a"] / etot
            if esha >= 0.75 or (1.0 - esha) >= 0.75:
                st_win = ra if esha >= 0.75 else rb
                if st_win != paper_winner:
                    opposite_studies.append(st_id)
        if opposite_studies:
            findings.append({
                "rule": "cross-study-ordering-conflict",
                "severity": "medium",
                "category": "cross_study",
                "summary": (
                    f"Submitted paper ranks {paper_winner} over {rb if paper_winner == ra else ra} "
                    f"({max(votes['a'], votes['b'])}/{tot} comparisons), conflicting with {len(opposite_studies)} prior study(ies)."
                ),
                "record_ids": [ra, rb],
                "details": {"paper_winner": paper_winner, "opposite_studies": opposite_studies},
            })

    # Check 9: cross-study-value-drift (support fraction/unitless [0,1] scale and optional split matching)
    for c in fresh_cells:
        if not c["ds_canon"]:
            continue
        ext_list = index.obs_by_root_dataset_metric.get((c["root_id"], c["ds_canon"], c["metric"]), [])
        best_hit: tuple[float, dict[str, Any]] | None = None
        for e in ext_list:
            if c["split"] and e["split"] and c["split"] != e["split"]:
                continue
            if not _units_compatible(c["unit"], e["unit"]):
                continue
            ok_mp, _ = _metric_params_compatible(c.get("metric_parameters", {}), _ext_mp(e))
            if not ok_mp:
                continue
            v1, v2 = c["value"], e["value"]
            if c["is_x100"] != e["is_x100"] and {_norm_unit(c["unit"]), _norm_unit(e["unit"])} <= {"fraction", "unitless"}:
                v1 = v1 / 100.0 if c["is_x100"] else v1
                v2 = v2 / 100.0 if e["is_x100"] else v2
            rel = abs(v1 - v2) / max(abs(v1), abs(v2), 1e-9)
            u_norm = _norm_unit(c["unit"] or e["unit"])
            both_x100 = c["is_x100"] and e["is_x100"]
            is_unit = u_norm in {"fraction", "unitless"} and not both_x100 and max(abs(v1), abs(v2)) <= 1.0 + 1e-6
            floor = 0.05 if is_unit else 2.0
            if rel < 0.20 or abs(v1 - v2) < floor:
                continue
            if c["ci"] and e["ci"]:
                if max(c["ci"][0], e["ci"][0]) <= min(c["ci"][1], e["ci"][1]):
                    continue
            if best_hit is None or rel > best_hit[0]:
                best_hit = (rel, e)
        if best_hit is not None:
            rel, e = best_hit
            findings.append({
                "rule": "cross-study-value-drift",
                "severity": "medium",
                "category": "cross_study",
                "summary": (
                    f"{c['root_id']} on {c['ds_canon']} ({c['metric']}): paper reports {c['value']} vs. {e['value']} in {e['study_id']} "
                    f"({rel:.1%} relative gap)."
                ),
                "record_ids": [c["result_id"], e["id"]],
                "details": {"paper_value": c["value"], "prior_value": e["value"], "prior_study": e["study_id"], "rel_diff": round(rel, 4)},
            })

    # Check 10: use-case-pitfall-checklist
    checklists = {}
    for uc in grounded["matched_use_cases"]:
        chk = uc["extra"].get("audit_checklist")
        if chk:
            checklists[uc["id"]] = chk
    findings.append({
        "rule": "use-case-pitfall-checklist",
        "severity": "info",
        "category": "checklist",
        "summary": (
            f"Matched {len(grounded['matched_use_cases'])} use case(s); "
            f"{len(grounded['unresolved_configs'])} configuration(s) still need parent linking and "
            f"{len(grounded['unlinked_protocols'])} protocol(s) still need task linking."
        ),
        "record_ids": sorted(checklists.keys()),
        "details": {
            "checklists": checklists,
            "unresolved_configurations": grounded["unresolved_configs"],
            "unlinked_protocols": grounded["unlinked_protocols"],
        },
    })

    # Check 11 (#605): circular in-silico judge & mixed wet-lab vs in-silico proxy modalities
    for rec in linked:
        if rec["kind"] not in ("protocol", "evaluator"):
            continue
        attrs = rec.get("attributes") or {}
        if attrs.get("judge_shares_training_reward") is True:
            findings.append({
                "rule": "circular-in-silico-judge",
                "severity": "high",
                "category": "modality_hygiene",
                "summary": (
                    f"{rec['kind'].capitalize()} {rec['id']} uses an in-silico judge "
                    f"({attrs.get('judge_evaluator_id') or 'unspecified'}) that shares the training reward signal."
                ),
                "record_ids": [rec["id"]],
                "details": {
                    "evidence_modality": attrs.get("evidence_modality"),
                    "judge_evaluator_id": attrs.get("judge_evaluator_id"),
                    "judge_shares_training_reward": True,
                },
            })

    for (ds_key_mod, metric_key), mod_map in sorted(ds_metric_modalities.items()):
        if "wet_lab_assay" in mod_map and "in_silico_proxy" in mod_map:
            rec_ids = sorted(set(mod_map["wet_lab_assay"] + mod_map["in_silico_proxy"]))
            findings.append({
                "rule": "mixed-evidence-modality",
                "severity": "medium",
                "category": "modality_hygiene",
                "summary": (
                    f"Dataset {ds_key_mod} ({metric_key}) mixes wet_lab_assay and in_silico_proxy evaluations "
                    "in the same comparison group."
                ),
                "record_ids": rec_ids,
                "details": {
                    "dataset": ds_key_mod,
                    "metric": metric_key,
                    "wet_lab_assay": sorted(mod_map["wet_lab_assay"]),
                    "in_silico_proxy": sorted(mod_map["in_silico_proxy"]),
                },
            })

    # Check 12 (#606): unequal per-row baseline denominators & unsplit pooled multi-cohort headers
    for (pr_k, ds_k, met_k, sp_k), items in sorted(slice_eval_denoms.items()):
        distinct_n = sorted({n for _, _, n in items})
        if len(distinct_n) > 1:
            findings.append({
                "rule": "mismatched-row-denominator",
                "severity": "high",
                "category": "mathematical_consistency",
                "summary": (
                    f"Rows comparing {met_k} under ({pr_k or ds_k}) evaluate unequal target subsets "
                    f"({', '.join(str(n) for n in distinct_n)})."
                ),
                "record_ids": sorted(rid for rid, _, _ in items),
                "details": {
                    "protocol_id": pr_k,
                    "dataset_id": ds_k,
                    "metric": met_k,
                    "denominators": {rid: n for rid, _, n in items},
                },
            })

    batch_cohort_tokens: set[str] = set()
    for rec in linked:
        if rec["kind"] in ("dataset_subset", "dataset", "protocol"):
            batch_cohort_tokens.add(rec["id"].lower())
            name_low = str(rec.get("name") or "").strip().lower()
            if name_low:
                batch_cohort_tokens.add(name_low)
            sub_attr = str((rec.get("attributes") or {}).get("cohort") or (rec.get("attributes") or {}).get("condition") or "").strip().lower()
            if sub_attr:
                batch_cohort_tokens.add(sub_attr)
    for rec in linked:
        if rec["kind"] not in ("protocol", "dataset", "dataset_subset", "evaluation"):
            continue
        attrs = rec.get("attributes") or {}
        pooled = attrs.get("pooled_cohorts") or attrs.get("sub_cohorts")
        if isinstance(pooled, list) and len(pooled) >= 2:
            missing_cohorts = []
            for coh in pooled:
                tok = str(coh.get("id") or coh.get("name") or coh) if isinstance(coh, dict) else str(coh)
                tok_low = tok.strip().lower()
                if tok_low and not any(tok_low in cand for cand in batch_cohort_tokens if cand != rec["id"].lower()):
                    missing_cohorts.append(tok)
            if missing_cohorts:
                findings.append({
                    "rule": "pooled-multi-cohort",
                    "severity": "medium",
                    "category": "cohort_hygiene",
                    "summary": (
                        f"{rec['kind'].capitalize()} {rec['id']} pools {len(pooled)} cohorts "
                        f"without decomposed sub-cohort records for: {', '.join(missing_cohorts)}."
                    ),
                    "record_ids": [rec["id"]],
                    "details": {"pooled_cohorts": pooled, "missing_sub_cohorts": missing_cohorts},
                })

    # Check 13 (#607): split code/weights licensing and HTTP artifact availability
    for rec in linked:
        if rec["kind"] not in ("model", "configuration", "method", "source"):
            continue
        attrs = rec.get("attributes") or {}
        code_lic = str(attrs.get("code_license") or attrs.get("code_licence") or "").strip()
        wts_lic = str(attrs.get("weights_license") or attrs.get("weights_licence") or "").strip()
        wts_acc = str(attrs.get("weights_access") or "").strip()
        declared_acc = str(attrs.get("access") or "").strip()
        urls = _collect_artifact_urls(attrs)
        bad_probes: list[dict[str, Any]] = []
        for url_key, url_val in urls:
            pr_info = probe_map.get(url_val)
            if pr_info and pr_info.get("access") in ("missing_404", "private_401", "gated_approval"):
                bad_probes.append({**pr_info, "field": url_key})

        high_reasons: list[str] = []
        med_reasons: list[str] = []
        if wts_acc in {"private_401", "missing_404", "withheld"}:
            high_reasons.append(f"weights_access={wts_acc}")
        elif wts_acc == "gated_approval":
            med_reasons.append("weights_access=gated_approval")

        for pr_info in bad_probes:
            acc = pr_info["access"]
            desc = f"{pr_info['field']} HTTP {pr_info['status']} ({acc})"
            if acc in ("missing_404", "private_401"):
                high_reasons.append(desc)
            else:
                med_reasons.append(desc)

        if (code_lic.lower() in OPEN_CODE_LICENSES or declared_acc == "open_weights") and (
            (wts_lic and RESTRICTED_LICENSE_RE.search(wts_lic))
            or wts_acc in {"private_401", "missing_404", "withheld", "gated_approval"}
        ):
            high_reasons.append(
                f"open code/claim ({code_lic or declared_acc}) conflicts with restricted weights ({wts_lic or wts_acc})"
            )

        if (code_lic and PENDING_LICENSE_RE.search(code_lic)) or (wts_lic and PENDING_LICENSE_RE.search(wts_lic)):
            med_reasons.append(f"unresolved license ({code_lic or wts_lic})")

        if high_reasons or med_reasons:
            sev = "high" if high_reasons else "medium"
            reasons = high_reasons + med_reasons
            findings.append({
                "rule": "artifact-access-or-license-mismatch",
                "severity": sev,
                "category": "artifact_availability",
                "summary": f"{rec['kind'].capitalize()} {rec['id']} has artifact/licensing issues: {'; '.join(reasons)}.",
                "record_ids": [rec["id"]],
                "details": {
                    "code_license": code_lic or None,
                    "weights_license": wts_lic or None,
                    "weights_access": wts_acc or None,
                    "probe_hits": bad_probes,
                    "reasons": reasons,
                },
            })

    # Check 14 (#608): transitive upstream training-set overlap & LLM knowledge cutoffs
    idx_up = getattr(index, "upstream_components", None)
    idx_tr = getattr(index, "trained_on", None)
    combined_upstream: dict[str, set[str]] = collections.defaultdict(set)
    combined_trained: dict[str, set[str]] = collections.defaultdict(set)
    if isinstance(idx_up, dict):
        for k, v in idx_up.items():
            combined_upstream[k].update(v)
    if isinstance(idx_tr, dict):
        for k, v in idx_tr.items():
            combined_trained[k].update(v)
    if idx_up is None or idx_tr is None:
        for fid, lnks in getattr(index, "links_from", {}).items():
            for lnk in lnks:
                rel = lnk.get("relation")
                tid = str(lnk.get("target_id") or "")
                if not tid:
                    continue
                if rel == "uses_upstream_component":
                    combined_upstream[fid].add(tid)
                elif rel == "trained_on":
                    combined_trained[fid].add(tid)
        for rid, srec in getattr(index, "records", {}).items():
            s_ex = srec.get("extra") or {}
            for up_c in (s_ex.get("upstream_components") or []) if isinstance(s_ex.get("upstream_components"), list) else ([s_ex["upstream_components"]] if isinstance(s_ex.get("upstream_components"), str) else []):
                if up_c:
                    combined_upstream[rid].add(str(up_c))
            for tr_ds in (s_ex.get("trained_on") or []) if isinstance(s_ex.get("trained_on"), list) else ([s_ex["trained_on"]] if isinstance(s_ex.get("trained_on"), str) else []):
                if tr_ds:
                    combined_trained[rid].add(str(tr_ds))
    for rec in linked:
        rid = rec["id"]
        attrs = rec.get("attributes") or {}
        for lnk in rec.get("links", []):
            rel = lnk.get("relation")
            tid = str(lnk.get("target_id") or "")
            if not tid:
                continue
            if rel == "uses_upstream_component":
                combined_upstream[rid].add(tid)
            elif rel == "trained_on":
                combined_trained[rid].add(tid)
        for up_c in (attrs.get("upstream_components") or []) if isinstance(attrs.get("upstream_components"), list) else ([attrs["upstream_components"]] if isinstance(attrs.get("upstream_components"), str) else []):
            if up_c:
                combined_upstream[rid].add(str(up_c))
        for tr_ds in (attrs.get("trained_on") or []) if isinstance(attrs.get("trained_on"), list) else ([attrs["trained_on"]] if isinstance(attrs.get("trained_on"), str) else []):
            if tr_ds:
                combined_trained[rid].add(str(tr_ds))

    def _resolve_ds(ds_ref: str) -> str:
        if ds_ref in ds_to_canon:
            return ds_to_canon[ds_ref]
        return index.resolve_dataset_canonical(ds_ref) if ds_ref in index.records else ds_ref

    seen_overlap_pairs: set[tuple[str, str]] = set()
    seen_cutoff_pairs: set[tuple[str, str]] = set()
    for rec in linked:
        if rec["kind"] != "evaluation":
            continue
        ev_id = rec["id"]
        sys_id = next((l["target_id"] for l in rec.get("links", []) if l["relation"] == "system"), "")
        pr_id = next((l["target_id"] for l in rec.get("links", []) if l["relation"] == "assessment"), "")
        ds_id = next((l["target_id"] for l in rec.get("links", []) if l["relation"] == "data"), "")
        if not sys_id:
            continue
        root_id = config_to_root.get(sys_id, "")
        target_ds = _resolve_ds(ds_id) if ds_id else ""
        # BFS over uses_upstream_component from sys_id and root_id
        queue: collections.deque[tuple[str, list[str]]] = collections.deque()
        visited_comp: set[str] = set()
        for start in ([sys_id] + ([root_id] if root_id and root_id != sys_id else [])):
            queue.append((start, [start]))
            visited_comp.add(start)
        upstream_nodes: list[tuple[str, list[str]]] = []
        while queue:
            cur, chain = queue.popleft()
            if len(chain) > 1:
                upstream_nodes.append((cur, chain))
            if len(chain) >= 8:
                continue
            for nxt in sorted(combined_upstream.get(cur, ())):
                if nxt not in visited_comp:
                    visited_comp.add(nxt)
                    queue.append((nxt, chain + [nxt]))

        if ds_id:
            target_set = {ds_id, target_ds} - {""}
            for comp_id, chain in upstream_nodes:
                tr_raw = combined_trained.get(comp_id, set())
                tr_resolved = {_resolve_ds(x) for x in tr_raw} | tr_raw
                hit_ds = sorted(target_set & tr_resolved)
                if hit_ds and (ev_id, comp_id) not in seen_overlap_pairs:
                    seen_overlap_pairs.add((ev_id, comp_id))
                    findings.append({
                        "rule": "transitive-upstream-overlap",
                        "severity": "high",
                        "category": "leakage_hygiene",
                        "summary": (
                            f"Evaluation {ev_id} ({sys_id}) depends on upstream component {comp_id} "
                            f"trained on target dataset {', '.join(hit_ds)}."
                        ),
                        "record_ids": [ev_id, comp_id, hit_ds[0]],
                        "details": {"chain": chain, "overlapping_datasets": hit_ds},
                    })
                ov_meta = _rec_attrs(comp_id).get("upstream_overlap")
                if isinstance(ov_meta, dict) and (
                    (_to_float(ov_meta.get("exact_overlap_pct")) or 0.0) > 0.0
                    or (_to_float(ov_meta.get("near_overlap_pct")) or 0.0) > 0.0
                ) and (ev_id, f"{comp_id}:pct") not in seen_overlap_pairs:
                    seen_overlap_pairs.add((ev_id, f"{comp_id}:pct"))
                    findings.append({
                        "rule": "transitive-upstream-overlap",
                        "severity": "high",
                        "category": "leakage_hygiene",
                        "summary": (
                            f"Upstream component {comp_id} reports non-zero training/test overlap "
                            f"against target dataset {ds_id}."
                        ),
                        "record_ids": [ev_id, comp_id, ds_id],
                        "details": {"chain": chain, **ov_meta},
                    })

        ds_rel_date = _extract_iso_date(
            _rec_attrs(ds_id).get("benchmark_release_date")
            or _rec_attrs(ds_id).get("release_date")
            or _rec_attrs(target_ds).get("benchmark_release_date")
            or _rec_attrs(target_ds).get("release_date")
            or _rec_attrs(pr_id).get("benchmark_release_date")
            or _rec_attrs(pr_id).get("release_date")
        )
        if ds_rel_date:
            for cand_node in [sys_id] + ([root_id] if root_id and root_id != sys_id else []) + [c for c, _ in upstream_nodes]:
                cutoff = _extract_iso_date(_rec_attrs(cand_node).get("knowledge_cutoff_date"))
                if cutoff and cutoff > ds_rel_date and (ev_id, cand_node) not in seen_cutoff_pairs:
                    seen_cutoff_pairs.add((ev_id, cand_node))
                    findings.append({
                        "rule": "knowledge-cutoff-postdates-benchmark",
                        "severity": "high",
                        "category": "leakage_hygiene",
                        "summary": (
                            f"Model/component {cand_node} has knowledge_cutoff_date={cutoff} "
                            f"after benchmark release {ds_rel_date} ({ds_id or pr_id})."
                        ),
                        "record_ids": [ev_id, cand_node] + ([ds_id] if ds_id else []),
                        "details": {"knowledge_cutoff_date": cutoff, "benchmark_release_date": ds_rel_date},
                    })

    # Check 15 (#609): mismatched metric_parameters within the same protocol/dataset comparison slice
    for (pr_k, ds_k, met_k, sp_k), mp_items in sorted(slice_metric_params.items()):
        if len(mp_items) < 2:
            continue
        bad_pairs: list[tuple[str, str, list[str]]] = []
        for i in range(len(mp_items)):
            for j in range(i + 1, len(mp_items)):
                id1, p1 = mp_items[i]
                id2, p2 = mp_items[j]
                ok, conflict_keys = _metric_params_compatible(p1, p2)
                if not ok:
                    bad_pairs.append((id1, id2, conflict_keys))
        if bad_pairs:
            conflict_axes = sorted({k for _, _, ks in bad_pairs for k in ks})
            findings.append({
                "rule": "metric-parameter-mismatch",
                "severity": "medium",
                "category": "comparability_hygiene",
                "summary": (
                    f"Results for {met_k} under ({pr_k or ds_k}) mix incompatible metric_parameters "
                    f"({', '.join(conflict_axes)})."
                ),
                "record_ids": sorted({rid for rid, _ in mp_items}),
                "details": {"conflict_axes": conflict_axes, "metric": met_k},
            })

    # Also emit eval-precision-default-mismatch if declared directly on evaluation or protocol without result rows
    for rec in linked:
        if rec["kind"] in ("evaluation", "protocol") and rec["id"] not in precision_mismatch_seen:
            mp = _extract_metric_parameters({}, rec.get("attributes") or {}, {})
            if mp.get("eval_precision_matches_package_default") is False:
                precision_mismatch_seen.add(rec["id"])
                findings.append({
                    "rule": "eval-precision-default-mismatch",
                    "severity": "medium",
                    "category": "reproducibility_hygiene",
                    "summary": (
                        f"{rec['kind'].capitalize()} {rec['id']} ran under eval_precision={mp.get('eval_precision')!r} "
                        "rather than the released package default precision."
                    ),
                    "record_ids": [rec["id"]],
                    "details": dict(mp),
                })

    return findings


def format_qc_markdown(pipeline_receipt: dict[str, Any]) -> str:
    """Render a plain-word Markdown QC report from pipeline.json."""
    g = pipeline_receipt["grounding"]
    findings = pipeline_receipt["qc_findings"]
    by_sev = collections.Counter(f["severity"] for f in findings)
    lines = [
        f"### Reproducible ingestion and QC summary ({pipeline_receipt['study_key']})",
        "",
        (
            f"- **Tables & cells:** {pipeline_receipt['ingest']['tables']} table(s), "
            f"{pipeline_receipt['ingest']['candidate_cells']} candidate cell(s), "
            f"{pipeline_receipt['promote'].get('kept_cells', 0)} promoted cell(s)"
        ),
        (
            f"- **Entity grounding:** {g['linked_configurations']} auto-linked configuration(s), "
            f"{g['control_configurations']} tagged control(s), {g['linked_datasets']} linked dataset(s), "
            f"{g['linked_tasks']} task link(s), {g['copied_evaluations']} copied baseline evaluation(s)"
        ),
        (
            f"- **QC findings:** {by_sev.get('high', 0)} high, {by_sev.get('medium', 0)} medium, "
            f"{by_sev.get('info', 0)} info"
        ),
    ]
    actionable = [f for f in findings if f["severity"] in ("high", "medium")]
    if actionable:
        lines.extend(["", "**Actionable flags**", ""])
        for f in actionable:
            lines.append(f"- **[{f['severity'].upper()}] `{f['rule']}`**: {f['summary']}")
    lines.extend(["", f"- **Pipeline receipt hash:** `{pipeline_receipt['output_sha256']}`"])
    return "\n".join(lines) + "\n"


def run_paper_pipeline(
    target: str | None = None,
    *,
    ingest_dir: Path | None = None,
    out_dir: Path | None = None,
    root: Path = REPO_ROOT,
    db_path: Path | None = None,
    date_str: str | None = None,
    store_commit: str = "",
    probe_urls: bool = False,
    probe_fetcher: Callable[[str], int] | None = None,
) -> dict[str, Any]:
    """Run ingest (if needed), promote, store grounding, and automated QC checks."""
    if ingest_dir is not None:
        resolved_ingest = Path(ingest_dir)
        ingest_receipt = json.loads((resolved_ingest / "ingest.json").read_text("utf-8"))
        out = Path(out_dir) if out_dir is not None else resolved_ingest
    elif target is not None:
        slug = re.sub(r"[^a-z0-9]+", "-", target.lower()).strip("-")[:60] or "paper"
        out = Path(out_dir) if out_dir is not None else (root / "kb" / "build" / "pipeline" / slug)
        ingest_receipt = kb_ingest.ingest(target, out_dir=out, root=root, date_str=date_str)
        resolved_ingest = out
    else:
        raise ValueError("Provide either target or ingest_dir")

    out.mkdir(parents=True, exist_ok=True)
    cand_count = int(ingest_receipt.get("totals", {}).get("candidate_cells", 0))
    if cand_count > 0:
        promote_receipt = kb_promote.promote(
            resolved_ingest,
            out_dir=out,
            root=root,
            db_path=db_path,
            store_commit=store_commit,
            use_label_stage=False,
            run_audit=True,
        )
        batch_lines = (out / "batch.jsonl").read_text("utf-8").splitlines()
        batch_records = [json.loads(l) for l in batch_lines if l.strip()]
    else:
        promote_receipt = {"totals": {"kept_cells": 0, "records": 0, "needs_parent": 0}, "batch_sha256": ""}
        (out / "batch.jsonl").write_text("", encoding="utf-8")
        batch_records = []

    conn, tmp_dir = _open_kb_connection(root, db_path)
    try:
        index = KnowledgeBaseIndex(conn, ingest_receipt.get("study_key", ""))
        grounded = ground_promoted_batch(batch_records, index, ingest_dir=resolved_ingest, root=root)
        probe_results: dict[str, dict[str, Any]] | None = None
        if probe_urls or probe_fetcher is not None:
            candidate_urls: list[str] = []
            for rec in grounded["linked_records"]:
                if rec["kind"] in ("model", "configuration", "method", "source"):
                    for _, url_val in _collect_artifact_urls(rec.get("attributes") or {}):
                        candidate_urls.append(url_val)
            probe_results = probe_artifact_urls(candidate_urls, fetcher=probe_fetcher)
        qc_findings = run_paper_qc(grounded, index, probe_results=probe_results)
    finally:
        conn.close()
        if tmp_dir is not None:
            tmp_dir.cleanup()

    changes_text = "".join(kb_promote.js_dumps(c) + "\n" for c in grounded["changes"])
    linked_text = "".join(kb_promote.js_dumps(r) + "\n" for r in grounded["linked_records"])
    (out / "grounding_changes.jsonl").write_text(changes_text, encoding="utf-8")
    (out / "linked_batch.jsonl").write_text(linked_text, encoding="utf-8")

    payload: dict[str, Any] = {
        "schema_version": SCHEMA_VERSION,
        "pipeline_version": PIPELINE_VERSION,
        "study_key": ingest_receipt.get("study_key", ""),
        "ingest": {
            "tables": ingest_receipt.get("totals", {}).get("tables", 0),
            "candidate_cells": cand_count,
            "output_sha256": ingest_receipt.get("output_sha256", ""),
        },
        "promote": {
            "kept_cells": promote_receipt.get("totals", {}).get("kept_cells", 0),
            "records": promote_receipt.get("totals", {}).get("records", 0),
            "needs_parent": promote_receipt.get("totals", {}).get("needs_parent", 0),
            "batch_sha256": promote_receipt.get("batch_sha256", ""),
            "output_sha256": promote_receipt.get("output_sha256", ""),
        },
        "grounding": {
            "linked_configurations": len(grounded["config_to_root"]),
            "control_configurations": len(grounded["control_roles"]),
            "unresolved_configurations": len(grounded["unresolved_configs"]),
            "linked_datasets": len(grounded["ds_to_canon"]),
            "linked_tasks": len(grounded["linked_tasks"]),
            "unlinked_protocols": len(grounded["unlinked_protocols"]),
            "copied_evaluations": len(grounded["copied_eval_links"]),
            "matched_use_cases": [uc["id"] for uc in grounded["matched_use_cases"]],
            "grounding_changes_sha256": _sha256_bytes(changes_text.encode("utf-8")),
            "linked_batch_sha256": _sha256_bytes(linked_text.encode("utf-8")),
        },
        "qc_findings": qc_findings,
        "qc_counts": {
            "high": sum(1 for f in qc_findings if f["severity"] == "high"),
            "medium": sum(1 for f in qc_findings if f["severity"] == "medium"),
            "info": sum(1 for f in qc_findings if f["severity"] == "info"),
        },
    }
    output_sha256 = _sha256_bytes(_canonical_dumps(payload).encode("utf-8"))
    receipt_out = {
        **payload,
        "output_sha256": output_sha256,
        "environment": {
            "python": platform.python_version(),
        },
    }
    (out / "pipeline.json").write_text(json.dumps(receipt_out, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    (out / "qc_report.md").write_text(format_qc_markdown(receipt_out), encoding="utf-8")
    return receipt_out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Reproducible paper ingestion, store grounding, and QC pipeline.")
    parser.add_argument("target", nargs="?", default=None, help="DOI, PMCID, URL, or file/directory (omit when using --ingest-dir).")
    parser.add_argument("--ingest-dir", type=Path, default=None, help="Existing directory holding ingest.json and candidates.jsonl.")
    parser.add_argument("--out", type=Path, default=None, help="Output directory for pipeline artifacts.")
    parser.add_argument("--root", type=Path, default=REPO_ROOT, help="Store root directory.")
    parser.add_argument("--db", type=Path, default=None, help="Path to kb.sqlite (built automatically if omitted).")
    parser.add_argument("--date", default=None, help="Retrieval date override (YYYY-MM-DD).")
    parser.add_argument("--store-commit", default="", help="Optional store commit hash forwarded to kb/promote.py.")
    parser.add_argument("--probe-urls", action="store_true", help="Probe declared code/weights URLs for HTTP 404/401/403 status.")
    parser.add_argument("--json", action="store_true", help="Print full pipeline.json receipt.")
    args = parser.parse_args(argv)

    receipt = run_paper_pipeline(
        args.target,
        ingest_dir=args.ingest_dir,
        out_dir=args.out,
        root=args.root,
        db_path=args.db,
        date_str=args.date,
        store_commit=args.store_commit,
        probe_urls=args.probe_urls,
    )
    if args.json:
        print(json.dumps(receipt, indent=2, sort_keys=True))
    else:
        g = receipt["grounding"]
        q = receipt["qc_counts"]
        print(
            f"pipeline: study={receipt['study_key']} kept_cells={receipt['promote']['kept_cells']} "
            f"linked_cfg={g['linked_configurations']} controls={g['control_configurations']} "
            f"copied_evals={g['copied_evaluations']} qc(high={q['high']},med={q['medium']},info={q['info']}) "
            f"sha256={receipt['output_sha256'][:12]}"
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

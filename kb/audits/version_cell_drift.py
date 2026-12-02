"""Audit 5: same cell differs between versions of the same paper."""

from __future__ import annotations

import collections
import math
import re
from typing import Any

from kb.audits import Audit, AuditContext, AuditResult, Finding, existing_tables
from kb.audits.split_studies import find_paper_version_pairs

TRAILING_BRACKET_RE = re.compile(r"\s*\[[^\]]+\]\s*$")
FORMULA_FREE_RE = re.compile(r"\b(?:no[- ]formula|formula[- ]free|without[- ]formula)\b", re.IGNORECASE)
FORMULA_SUPPLIED_RE = re.compile(r"\b(?:formula[- ]supplied|formula[- ]oracle|with[- ]formula)\b", re.IGNORECASE)
KNOWN_DATASETS_RE = re.compile(
    r"\b("
    r"massspecgym[-_\s]+(?:formula|mces)"
    r"|nplib1|spectraverse"
    r"|norman19|srivatsan20|frangieh21|jiang24|op3|replogle22|adamson16"
    r")\b",
    re.IGNORECASE,
)


def _norm_system_label(name: str | None) -> str:
    if not name:
        return ""
    s = TRAILING_BRACKET_RE.sub("", name.strip())
    s = re.sub(r"\s+", " ", s.lower()).strip()
    if s == "deepset":
        return "deepsets"
    return s


def _norm_dataset(name: str | None) -> str:
    if not name:
        return ""
    s = name.lower()
    s = re.sub(r"\bv\d+(?:\.\d+)?\b", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s).strip()
    return s


def _canonical_test_signature(a: dict[str, Any]) -> tuple[str, str, bool]:
    """Return (dataset_sig, formula_regime, is_mode_collapse) for matching tests across paper versions."""
    combined = " ".join(
        part
        for part in (a["dataset_name"], a["dataset_text"], a["assessment_name"], a["assessment_id"])
        if part
    )
    low = combined.lower()
    is_mc = "mode collapse" in _norm_dataset(low)
    regime = ""
    if FORMULA_FREE_RE.search(low):
        regime = "no-formula"
    elif FORMULA_SUPPLIED_RE.search(low):
        regime = "formula-supplied"

    if m := KNOWN_DATASETS_RE.search(low):
        ds = re.sub(r"[-_\s]+", "-", m.group(1).lower())
        return ds, regime, is_mc

    ds_norm = _norm_dataset(a["dataset_name"] or a["dataset_text"] or a["assessment_name"])
    return ds_norm, regime, is_mc


def _compatible_tests(a: dict[str, Any], b: dict[str, Any]) -> bool:
    if a["assessment_id"] == b["assessment_id"]:
        return True
    if a["setting_id"] and a["setting_id"] == b["setting_id"]:
        return True
    ds_a, reg_a, mc_a = a["test_sig"]
    ds_b, reg_b, mc_b = b["test_sig"]
    if mc_a != mc_b or reg_a != reg_b:
        return False
    if a["benchmark_id"] and b["benchmark_id"] and a["benchmark_id"] != b["benchmark_id"]:
        return False
    return bool(ds_a and ds_a == ds_b)


def _scale_close(v1: float, v2: float) -> bool:
    if v1 == 0.0 and v2 == 0.0:
        return True
    return math.isclose(v1, v2, rel_tol=1e-6, abs_tol=1e-9)


def run(ctx: AuditContext) -> AuditResult:
    needs = ["record", "record_source", "source", "link", "system", "assessment", "evaluation", "observation"]
    tables = existing_tables(ctx.db)
    missing = [t for t in needs if t not in tables]
    if missing:
        return AuditResult(
            audit_id="version-cell-drift",
            statement="Two results on the same system, test, and metric from versions of one paper report different values.",
            status="not checked",
            needs=needs,
            reason=f"missing database tables: {', '.join(missing)}",
        )

    version_pairs = find_paper_version_pairs(ctx.db)
    if not version_pairs:
        return AuditResult(
            audit_id="version-cell-drift",
            statement="Two results on the same system, test, and metric from versions of one paper report different values.",
            status="checked",
            needs=needs,
            findings=[],
            summary={"version_pairs": 0, "differences": 0},
        )

    version_sources = {s for pair in version_pairs for s in pair}

    bm_names = {
        rid: (name or rid)
        for rid, name in ctx.db.execute(
            "SELECT id, name FROM record WHERE kind = 'benchmark' AND status NOT IN ('excluded', 'superseded')"
        )
    }
    part_of = dict(ctx.db.execute("SELECT from_id, to_id FROM link WHERE relation = 'part_of'").fetchall())
    on_dataset = dict(
        ctx.db.execute("SELECT from_id, to_id FROM link WHERE relation = 'on_dataset'").fetchall()
    )
    ds_names = dict(ctx.db.execute("SELECT id, name FROM record WHERE kind IN ('dataset', 'dataset_subset')").fetchall())

    def top_bm(rid: str | None) -> str | None:
        if not rid:
            return None
        seen = set()
        cur = rid
        while cur in part_of and cur not in seen:
            seen.add(cur)
            cur = part_of[cur]
        return cur if cur in bm_names else None

    ps_setting: dict[str, str] = {}
    if "protocol_setting" in tables:
        for pid, sid in ctx.db.execute("SELECT protocol_id, setting_id FROM protocol_setting WHERE grade IN ('same', 'near')"):
            ps_setting.setdefault(pid, sid)

    rec_sources: dict[str, set[str]] = collections.defaultdict(set)
    for rid, sid in ctx.db.execute(
        """
        SELECT rs.record_id, rs.source_id
        FROM record_source rs
        JOIN record r ON r.id = rs.record_id
        WHERE r.kind IN ('result', 'evaluation')
          AND r.status NOT IN ('excluded', 'superseded')
        """
    ):
        rec_sources[rid].add(sid)

    rows = ctx.db.execute(
        """
        SELECT o.id, o.value, o.printed_value, o.metric, o.unit, o.metric_qualifier, o.aggregation,
               o.evaluation_id, e.system_id, e.assessment_id, a.dataset_text,
               sys.root_id, sr.name, rr.name, ar.name
        FROM observation o
        JOIN record obs_r ON obs_r.id = o.id
        JOIN evaluation e ON e.id = o.evaluation_id
        JOIN record er ON er.id = e.id
        JOIN assessment a ON a.id = e.assessment_id
        JOIN system sys ON sys.id = e.system_id
        JOIN record sr ON sr.id = e.system_id
        LEFT JOIN record rr ON rr.id = sys.root_id
        JOIN record ar ON ar.id = e.assessment_id
        WHERE obs_r.status NOT IN ('excluded', 'superseded', 'disputed')
          AND er.status NOT IN ('excluded', 'superseded')
          AND o.value IS NOT NULL
        """
    ).fetchall()

    by_source: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for (
        oid,
        val,
        printed,
        metric,
        unit,
        qual,
        agg,
        eid,
        sys_id,
        assess_id,
        dataset_text,
        root_id,
        sys_name,
        root_name,
        assess_name,
    ) in rows:
        srcs = rec_sources.get(oid, set()) | rec_sources.get(eid, set())
        matched_v = srcs & version_sources
        if not matched_v:
            continue
        norm_sys = _norm_system_label(root_name or sys_name)
        norm_cfg = _norm_system_label(sys_name)
        ds_id = on_dataset.get(assess_id)
        item = {
            "id": oid,
            "sources": srcs,
            "value": float(val),
            "printed_value": printed,
            "metric": (metric or "").lower(),
            "unit": (unit or "").lower(),
            "qualifier": (qual or "").strip().lower(),
            "aggregation": (agg or "").strip().lower(),
            "assessment_id": assess_id,
            "assessment_name": assess_name or "",
            "dataset_text": dataset_text or "",
            "benchmark_id": top_bm(assess_id),
            "setting_id": ps_setting.get(assess_id),
            "dataset_name": ds_names.get(ds_id, ""),
            "eval_system_id": sys_id,
            "system_id": root_id or sys_id,
            "system_norm": norm_sys,
            "cfg_norm": norm_cfg,
            "system_display": sys_name or root_name or sys_id,
        }
        item["test_sig"] = _canonical_test_signature(item)
        for s in matched_v:
            by_source[s].append(item)

    findings: list[Finding] = []
    seen_obs_pairs: set[tuple[str, str]] = set()
    for (src_a, src_b), pair_signals in sorted(version_pairs.items()):
        obs_a = by_source.get(src_a, [])
        obs_b = by_source.get(src_b, [])
        if not obs_a or not obs_b:
            continue

        idx_b: dict[tuple[str, str, str], list[dict[str, Any]]] = collections.defaultdict(list)
        for item in obs_b:
            if src_a in item["sources"]:
                continue
            idx_b[(item["metric"], item["qualifier"], item["aggregation"])].append(item)

        for oa in obs_a:
            if src_b in oa["sources"]:
                continue
            for ob in idx_b.get((oa["metric"], oa["qualifier"], oa["aggregation"]), ()):
                if oa["id"] == ob["id"]:
                    continue
                same_sys = (oa["eval_system_id"] == ob["eval_system_id"]) or (
                    oa["cfg_norm"] and oa["cfg_norm"] == ob["cfg_norm"]
                )
                if not same_sys:
                    continue
                if not _compatible_tests(oa, ob):
                    continue
                if _scale_close(oa["value"], ob["value"]):
                    continue
                pair_ids = (min(oa["id"], ob["id"]), max(oa["id"], ob["id"]))
                if pair_ids in seen_obs_pairs:
                    continue
                seen_obs_pairs.add(pair_ids)
                findings.append(
                    Finding(
                        audit_id="version-cell-drift",
                        rule="version-value-difference",
                        record_ids=[oa["id"], ob["id"]],
                        values={
                            "sources": [src_a, src_b],
                            "version_signals": pair_signals,
                            "system": oa["system_display"],
                            "metric": oa["metric"],
                            "unit_a": oa["unit"],
                            "unit_b": ob["unit"],
                            "value_a": oa["value"],
                            "value_b": ob["value"],
                            "printed_a": oa["printed_value"],
                            "printed_b": ob["printed_value"],
                            "assessment_a": oa["assessment_id"],
                            "assessment_b": ob["assessment_id"],
                            "delta": round(abs(oa["value"] - ob["value"]), 6),
                        },
                        action=(
                            f"Check paper versions {src_a} ({oa['value']}) and {src_b} ({ob['value']}) for "
                            f"{oa['system_display']} on {oa['metric']}; supersede the stale version or record a discrepancy review."
                        ),
                    )
                )

    findings.sort(key=lambda f: (-f.values["delta"], f.record_ids))
    return AuditResult(
        audit_id="version-cell-drift",
        statement="Two results on the same system, test, and metric from versions of one paper report different values.",
        status="checked",
        needs=needs,
        findings=findings,
        summary={"version_pairs": len(version_pairs), "differences": len(findings)},
    )


AUDIT = Audit(
    id="version-cell-drift",
    statement="Two results on the same system, test, and metric from versions of one paper report different values.",
    needs=["record", "record_source", "source", "link", "system", "assessment", "evaluation", "observation"],
    run=run,
)

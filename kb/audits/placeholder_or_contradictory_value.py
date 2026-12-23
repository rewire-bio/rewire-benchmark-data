"""Audit 6: placeholder printed values with numeric values, printed/numeric contradictions, or percent-as-fraction."""

from __future__ import annotations

import collections
import json
import math
import re
from typing import Any

from kb.audits import Audit, AuditContext, AuditResult, Finding, existing_tables

PLACEHOLDERS = {
    "",
    "-",
    "--",
    "\u2013",
    "\u2014",
    "na",
    "n/a",
    "nan",
    "null",
    "none",
    "oom",
    "inf",
    "-inf",
    "missing",
    "tbd",
}

BOUNDED_BY_ONE_METRICS = {
    "auroc",
    "auprc",
    "accuracy",
    "balanced-accuracy",
    "f1",
    "f1-max",
    "macro-f1",
    "micro-f1",
    "weighted-f1",
    "precision",
    "recall",
    "sensitivity",
    "specificity",
    "mcc",
    "matthews-correlation",
    "pearson-r",
    "spearman-correlation",
    "r2",
    "top-1-accuracy",
    "top-5-accuracy",
    "top-10-accuracy",
    "hit-rate",
    "recall-at-k",
    "map",
    "mrr",
    "ndcg",
    "jaccard",
    "iou",
}

PAREN_PCT_RE = re.compile(r"^\s*\d+\s*\(\s*([+-]?\d+(?:\.\d+)?)%\s*\)\s*$")
BRACKET_COUNT_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*(?:\(|\[)\s*([+-]?\d+(?:\.\d+)?)\s*(?:\)|\])\s*$")
SPREAD_RE = re.compile(r"^\s*([+-]?\d+(?:\.\d+)?)\s*(?:±|\+/-|\+/\u2212)\s*\d")
SCI_RE = re.compile(r"^\s*[+-]?\d+(?:\.\d+)?[eE][+-]?\d+")


def _rounds_to(printed_str: str, value: float, is_pct_mismatch_unit: bool) -> bool:
    """Check whether printed_str and value agree within half a unit of printed precision."""
    target = float(printed_str)
    if "." in printed_str:
        decimals = len(printed_str.split(".", 1)[1])
    else:
        decimals = 0
    tol = 0.5 * (10.0 ** (-decimals)) + 1e-9

    candidates = [value]
    if is_pct_mismatch_unit:
        candidates.append(value * 100.0)
    return any(math.isclose(target, cand, rel_tol=0.0, abs_tol=tol) for cand in candidates)


def run(ctx: AuditContext) -> AuditResult:
    needs = ["record", "observation"]
    tables = existing_tables(ctx.db)
    missing = [t for t in needs if t not in tables]
    if missing:
        return AuditResult(
            audit_id="placeholder-or-contradictory-value",
            statement="A result has a placeholder printed value with a numeric value, a printed/numeric mismatch, or a percent stored under unit fraction.",
            status="not checked",
            needs=needs,
            reason=f"missing database tables: {', '.join(missing)}",
        )

    rows = ctx.db.execute(
        """
        SELECT o.id, o.metric, o.unit, o.value, o.printed_value, r.extra
        FROM observation o
        JOIN record r ON r.id = o.id
        WHERE r.status NOT IN ('excluded', 'superseded', 'disputed')
        """
    ).fetchall()

    findings: list[Finding] = []
    for oid, metric, unit, val, printed_raw, extra_s in rows:
        extra: dict[str, Any] = json.loads(extra_s) if extra_s else {}
        unit_low = (unit or "").strip().lower()
        metric_low = (metric or "").strip().lower()

        if val is not None and unit_low == "fraction" and float(val) > 1.0 and metric_low in BOUNDED_BY_ONE_METRICS:
            findings.append(
                Finding(
                    audit_id="placeholder-or-contradictory-value",
                    rule="percent-as-fraction",
                    record_ids=[oid],
                    values={
                        "result_id": oid,
                        "metric": metric_low,
                        "unit": unit_low,
                        "numeric_value": float(val),
                        "printed_value": printed_raw,
                    },
                    action=(
                        f"Fix {oid}: numeric value {val} exceeds 1.0 for bounded metric {metric_low} "
                        "while unit is fraction; convert to fraction or set unit to percent."
                    ),
                )
            )

        if printed_raw is None or val is None:
            continue

        printed = str(printed_raw).strip().replace("\u2212", "-")
        if printed.lower() in PLACEHOLDERS:
            findings.append(
                Finding(
                    audit_id="placeholder-or-contradictory-value",
                    rule="placeholder-with-numeric",
                    record_ids=[oid],
                    values={
                        "result_id": oid,
                        "metric": metric_low,
                        "printed_value": printed_raw,
                        "numeric_value": float(val),
                    },
                    action=(
                        f"Fix {oid}: printed_value is placeholder {printed_raw!r} but numeric_value is {val}; "
                        "clear numeric_value or restore the real printed number."
                    ),
                )
            )
            continue

        if extra.get("printed_value_basis") or extra.get("numeric_representation"):
            continue
        if SCI_RE.match(printed):
            continue

        num_str: str | None = None
        has_pct = printed.endswith("%")
        if paren := PAREN_PCT_RE.match(printed):
            num_str = paren.group(1)
            has_pct = True
        elif spread := SPREAD_RE.match(printed):
            num_str = spread.group(1)
        elif bracket := BRACKET_COUNT_RE.match(printed):
            scope_note = str(extra.get("scope_note") or "").lower()
            if ("bracket" in scope_note or "parenthes" in scope_note) and _rounds_to(
                bracket.group(2), float(val), is_pct_mismatch_unit=False
            ):
                continue
            num_str = bracket.group(1)
        else:
            cleaned = printed[:-1].strip() if has_pct else printed
            if re.fullmatch(r"[+-]?\d+(?:\.\d+)?", cleaned):
                num_str = cleaned

        if num_str is None:
            continue

        is_pct_allowed = has_pct and unit_low != "percent"
        if not _rounds_to(num_str, float(val), is_pct_mismatch_unit=is_pct_allowed):
            findings.append(
                Finding(
                    audit_id="placeholder-or-contradictory-value",
                    rule="printed-numeric-mismatch",
                    record_ids=[oid],
                    values={
                        "result_id": oid,
                        "metric": metric_low,
                        "unit": unit_low,
                        "printed_value": printed_raw,
                        "parsed_printed": float(num_str),
                        "numeric_value": float(val),
                    },
                    action=(
                        f"Reconcile {oid}: printed_value {printed_raw!r} does not round-match "
                        f"numeric_value {val} (or record numeric_representation / printed_value_basis)."
                    ),
                )
            )

    findings.sort(key=lambda f: (f.rule, f.record_ids))
    return AuditResult(
        audit_id="placeholder-or-contradictory-value",
        statement="A result has a placeholder printed value with a numeric value, a printed/numeric mismatch, or a percent stored under unit fraction.",
        status="checked",
        needs=needs,
        findings=findings,
        summary={
            "results_checked": len(rows),
            "by_rule": dict(collections.Counter(f.rule for f in findings)),
        },
    )


AUDIT = Audit(
    id="placeholder-or-contradictory-value",
    statement="A result has a placeholder printed value with a numeric value, a printed/numeric mismatch, or a percent stored under unit fraction.",
    needs=["record", "observation"],
    run=run,
)

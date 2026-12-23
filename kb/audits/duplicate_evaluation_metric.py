"""Audit 10: active evaluations holding more than one result for the same metric and condition."""

from __future__ import annotations

import collections
import json
from typing import Any

from kb.audits import Audit, AuditContext, AuditResult, Finding, clean_col, existing_tables


def _condition_signature(
    *,
    metric_qualifier: str | None,
    aggregation: str | None,
    scoring_conditions: Any,
    extra: dict[str, Any],
) -> tuple[str, ...]:
    sc = clean_col(scoring_conditions)
    sc_key = (
        json.dumps(sc, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        if sc is not None
        else ""
    )
    return (
        (metric_qualifier or "").strip(),
        (aggregation or "").strip(),
        sc_key,
        str(extra.get("conditioning") or "").strip(),
        str(extra.get("condition") or "").strip(),
        str(extra.get("split") or "").strip(),
        str(extra.get("seed") or "").strip(),
        str(extra.get("label_scope") or "").strip(),
        str(extra.get("criterion") or "").strip(),
        str(extra.get("metric_implementation") or "").strip(),
    )


def run(ctx: AuditContext) -> AuditResult:
    needs = ["record", "evaluation", "observation"]
    tables = existing_tables(ctx.db)
    missing = [t for t in needs if t not in tables]
    statement = (
        "An evaluation never holds two active results for the same metric and condition."
    )
    if missing:
        return AuditResult(
            audit_id="duplicate-evaluation-metric",
            statement=statement,
            status="not checked",
            needs=needs,
            reason=f"missing database tables: {', '.join(missing)}",
        )

    rows = ctx.db.execute(
        """
        SELECT
            o.evaluation_id,
            r.id AS result_id,
            o.metric,
            o.metric_qualifier,
            o.aggregation,
            o.scoring_conditions,
            r.extra
        FROM observation o
        JOIN record r ON r.id = o.id
        JOIN record er ON er.id = o.evaluation_id
        WHERE r.kind = 'result'
          AND (r.status IS NULL OR r.status NOT IN ('excluded', 'superseded'))
          AND (er.status IS NULL OR er.status NOT IN ('excluded', 'superseded'))
          AND o.evaluation_id IS NOT NULL
          AND o.metric IS NOT NULL
        ORDER BY o.evaluation_id ASC, r.id ASC
        """
    ).fetchall()

    grouped: dict[tuple[str, str, tuple[str, ...]], list[str]] = collections.defaultdict(list)
    for eval_id, res_id, metric, qual, agg, sc_raw, extra_s in rows:
        extra = json.loads(extra_s) if extra_s else {}
        sig = _condition_signature(
            metric_qualifier=qual,
            aggregation=agg,
            scoring_conditions=sc_raw,
            extra=extra,
        )
        grouped[(eval_id, metric, sig)].append(res_id)

    findings: list[Finding] = []
    for (eval_id, metric, sig), res_ids in sorted(grouped.items()):
        if len(res_ids) < 2:
            continue
        sorted_res = sorted(res_ids)
        cond_summary = [part for part in sig if part]
        findings.append(
            Finding(
                audit_id="duplicate-evaluation-metric",
                rule="duplicate-evaluation-metric-condition",
                record_ids=[eval_id, *sorted_res],
                values={
                    "evaluation_id": eval_id,
                    "metric": metric,
                    "condition_parts": cond_summary,
                    "result_ids": sorted_res,
                    "count": len(sorted_res),
                },
                action=(
                    f"Split or refine condition qualifiers or protocols for evaluation "
                    f"{eval_id} ({metric}) so each metric and condition appears once "
                    f"({', '.join(sorted_res)})."
                ),
            )
        )

    return AuditResult(
        audit_id="duplicate-evaluation-metric",
        statement=statement,
        status="checked",
        needs=needs,
        findings=findings,
        summary={
            "duplicate_groups": len(findings),
            "duplicate_results": sum(len(f.values["result_ids"]) for f in findings),
        },
    )


AUDIT = Audit(
    id="duplicate-evaluation-metric",
    statement="An evaluation never holds two active results for the same metric and condition.",
    needs=["record", "evaluation", "observation"],
    run=run,
)

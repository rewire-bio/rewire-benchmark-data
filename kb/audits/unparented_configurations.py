"""Audit 2: configuration records with active results and no parent model link."""

from __future__ import annotations

import json

from kb.audits import Audit, AuditContext, AuditResult, Finding, existing_tables

PARENT_RELATIONS = ("configuration_of", "variant_of", "family")


def run(ctx: AuditContext) -> AuditResult:
    needs = ["record", "link", "evaluation", "observation"]
    tables = existing_tables(ctx.db)
    missing = [t for t in needs if t not in tables]
    if missing:
        return AuditResult(
            audit_id="unparented-configurations",
            statement="A configuration with results has no configuration_of, variant_of, or family link, leaving its results unranked.",
            status="not checked",
            needs=needs,
            reason=f"missing database tables: {', '.join(missing)}",
        )

    placeholders = ", ".join("?" for _ in PARENT_RELATIONS)
    rows = ctx.db.execute(
        f"""
        SELECT r.id, r.name, r.extra, r.top_extra, COUNT(DISTINCT o.id) AS stranded_results
        FROM record r
        JOIN evaluation e ON e.system_id = r.id
        JOIN record er ON er.id = e.id
        JOIN observation o ON o.evaluation_id = e.id
        JOIN record obs_r ON obs_r.id = o.id
        WHERE r.kind = 'configuration'
          AND r.status NOT IN ('excluded', 'superseded')
          AND er.status NOT IN ('excluded', 'superseded')
          AND obs_r.status NOT IN ('excluded', 'superseded', 'disputed')
          AND NOT EXISTS (
              SELECT 1 FROM link l
              WHERE l.from_id = r.id
                AND l.relation IN ({placeholders})
          )
        GROUP BY r.id
        ORDER BY stranded_results DESC, r.id ASC
        """,
        PARENT_RELATIONS,
    ).fetchall()

    findings: list[Finding] = []
    total_stranded = 0
    for cid, name, extra_s, top_extra_s, stranded in rows:
        extra = json.loads(extra_s) if extra_s else {}
        top_extra = json.loads(top_extra_s) if top_extra_s else {}
        if extra.get("combination_rule") or top_extra.get("combination_rule"):
            # Combined multi-model systems intentionally omit a single parent model link.
            continue
        total_stranded += stranded
        findings.append(
            Finding(
                audit_id="unparented-configurations",
                rule="no-parent-link",
                record_ids=[cid],
                values={
                    "configuration_id": cid,
                    "name": name or "",
                    "stranded_results": stranded,
                },
                action=(
                    f"Add a configuration_of, variant_of, or family link on {cid} "
                    f"so its {stranded} stranded results can be ranked."
                ),
            )
        )

    return AuditResult(
        audit_id="unparented-configurations",
        statement="A configuration with results has no configuration_of, variant_of, or family link, leaving its results unranked.",
        status="checked",
        needs=needs,
        findings=findings,
        summary={
            "configurations": len(findings),
            "total_stranded_results": total_stranded,
        },
    )


AUDIT = Audit(
    id="unparented-configurations",
    statement="A configuration with results has no configuration_of, variant_of, or family link, leaving its results unranked.",
    needs=["record", "link", "evaluation", "observation"],
    run=run,
)

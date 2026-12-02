"""Audit 7: results grouped under a curation setting whose variant or data class conflicts with the result."""

from __future__ import annotations

import collections
import re

from kb.audits import Audit, AuditContext, AuditResult, Finding, existing_tables

CLASS_CHECKS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "missense",
        re.compile(r"\bmissense\b", re.IGNORECASE),
        re.compile(
            r"\b(?:non[-\s]?missense|synonymous|stop[-\s_]?gain(?:ed)?|nonsense|frameshift|splice|"
            r"intron(?:ic)?|non[-\s]?coding|promoter|utr|intergenic|regulatory|indels?|in-del|"
            r"deletions?|insertions?|structural\s+variants?|truncating|"
            r"non[-\s]?synonymous\s+coding\s+snv|coding\s+snvs?|ncrna)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "indel",
        re.compile(r"\bindels?\b", re.IGNORECASE),
        re.compile(r"\b(?:missense|substitutions?|single\s+nucleotide|snvs?)\b", re.IGNORECASE),
    ),
    (
        "coding",
        re.compile(r"\bcoding\b", re.IGNORECASE),
        re.compile(r"\bnon[-\s]?coding\b", re.IGNORECASE),
    ),
    (
        "noncoding",
        re.compile(r"\bnon[-\s]?coding\b", re.IGNORECASE),
        re.compile(r"(?<!non-)(?<!non\s)\b(?:coding|missense)\b", re.IGNORECASE),
    ),
)

SPLICING_BASE_MODEL_NAME_RE = re.compile(r"\bDeltaSplice\b", re.IGNORECASE)
BROAD_MISSENSE_ALL_RE = re.compile(r"\ball\s+variants\b", re.IGNORECASE)
PROTEIN_ALTERING_SETTING_RE = re.compile(r"\bprotein[-\s]altering\b", re.IGNORECASE)


def _expected_setting_classes(name: str, definition: str) -> list[str]:
    text = f"{name} {definition}"
    expected: list[str] = []
    has_noncoding = bool(re.search(r"\bnon[-\s]?coding\b", text, re.IGNORECASE))
    if re.search(r"\bmissense\b", text, re.IGNORECASE) and not PROTEIN_ALTERING_SETTING_RE.search(definition):
        expected.append("missense")
    if re.search(r"\bindels?\b", text, re.IGNORECASE) and not re.search(
        r"\bindels?\s+and\s+substitutions\b|\bsubstitutions?\s+and\s+indels?\b", text, re.IGNORECASE
    ):
        expected.append("indel")
    if has_noncoding:
        expected.append("noncoding")
    elif re.search(r"\bcoding\b", text, re.IGNORECASE):
        expected.append("coding")
    return expected


def _incompatible_signal(
    expected_classes: list[str],
    result_name: str,
    metric_qualifier: str,
    scoring_conditions: str,
    subset: str,
) -> tuple[str, str] | None:
    """Return (expected_class, matched_conflict_text) when a result's own fields contradict the setting class."""
    fields = [
        ("result_name", result_name),
        ("metric_qualifier", metric_qualifier),
        ("scoring_conditions", scoring_conditions),
        ("grounding_subset", subset),
    ]
    for exp in expected_classes:
        for cls_name, _, conflict_pat in CLASS_CHECKS:
            if cls_name != exp:
                continue
            for field_name, text in fields:
                if not text:
                    continue
                if exp == "missense":
                    if SPLICING_BASE_MODEL_NAME_RE.search(text) and "splicing-based classification" in text.lower():
                        continue
                    if BROAD_MISSENSE_ALL_RE.search(text):
                        continue
                if exp == "indel" and "transfer from snv" in text.lower():
                    continue
                if match := conflict_pat.search(text):
                    return exp, f"{field_name}:{match.group(0)}"
    return None


def run(ctx: AuditContext) -> AuditResult:
    needs = ["setting", "protocol_setting", "setting_observation_v", "observation", "record"]
    tables = existing_tables(ctx.db)
    missing = [t for t in needs if t not in tables]
    if missing:
        return AuditResult(
            audit_id="setting-class-mismatch",
            statement="A result sits under a curation setting whose variant or data class contradicts the result record.",
            status="not checked",
            needs=needs,
            reason=(
                f"missing curation tables ({', '.join(missing)}); "
                "need setting, protocol_setting, and setting_observation_v to compare setting classes"
            ),
        )

    settings = {
        sid: {"name": name or "", "definition": definition or ""}
        for sid, name, definition in ctx.db.execute("SELECT id, name, definition FROM setting").fetchall()
    }
    has_grounding = "grounding" in tables

    query = """
        SELECT sov.setting_id, sov.grade, sov.id, r.name, sov.metric_qualifier,
               sov.scoring_conditions, sov.assessment_id
        FROM setting_observation_v sov
        JOIN record r ON r.id = sov.id
        WHERE r.status NOT IN ('excluded', 'superseded', 'disputed')
    """
    grounding_subset: dict[str, str] = {}
    if has_grounding:
        for oid, sub in ctx.db.execute("SELECT observation_id, subset FROM grounding WHERE subset IS NOT NULL"):
            grounding_subset[oid] = sub

    findings: list[Finding] = []
    for sid, grade, oid, r_name, qual, cond, assess_id in ctx.db.execute(query).fetchall():
        sinfo = settings.get(sid)
        if not sinfo:
            continue
        expected = _expected_setting_classes(sinfo["name"], sinfo["definition"])
        if not expected:
            continue
        sub = grounding_subset.get(oid, "")
        hit = _incompatible_signal(expected, r_name or "", qual or "", cond or "", sub)
        if not hit:
            continue
        exp_cls, signal = hit
        findings.append(
            Finding(
                audit_id="setting-class-mismatch",
                rule=f"{exp_cls}-setting-mismatch",
                record_ids=[oid, sid],
                values={
                    "result_id": oid,
                    "setting_id": sid,
                    "setting_name": sinfo["name"],
                    "grade": grade,
                    "assessment_id": assess_id,
                    "expected_class": exp_cls,
                    "conflict": signal,
                    "result_name": r_name or "",
                    "metric_qualifier": qual or "",
                    "grounding_subset": sub,
                },
                action=(
                    f"Move {oid} ({assess_id}) out of setting {sid} (expected {exp_cls}, "
                    f"found {signal}) or narrow its protocol setting link."
                ),
            )
        )

    findings.sort(key=lambda f: (f.values["setting_id"], f.values["result_id"]))
    return AuditResult(
        audit_id="setting-class-mismatch",
        statement="A result sits under a curation setting whose variant or data class contradicts the result record.",
        status="checked",
        needs=needs,
        findings=findings,
        summary={
            "settings_total": len(settings),
            "mismatches": len(findings),
            "by_setting": dict(collections.Counter(f.values["setting_id"] for f in findings)),
        },
    )


AUDIT = Audit(
    id="setting-class-mismatch",
    statement="A result sits under a curation setting whose variant or data class contradicts the result record.",
    needs=["setting", "protocol_setting", "setting_observation_v", "observation", "record"],
    run=run,
)

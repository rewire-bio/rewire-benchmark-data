"""Audit 4: parsed system size comes from a non-parameter count such as context length, cells, or species."""

from __future__ import annotations

import json
import re
from typing import Any

from kb import discrepancies
from kb.audits import Audit, AuditContext, AuditResult, Finding, existing_tables

AFTER_NON_PARAM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "context-length",
        re.compile(
            r"^(?:[-_\s,;()]*)"
            r"(?:seqlen\b|context\b|ctx\b|window\b|bp\b|kbp\b|tokens?\b|long\s+sequence\b|sequence\s+length\b)",
            re.IGNORECASE,
        ),
    ),
    # Match lowercase "nt" (nucleotides) only so uppercase "NT" model abbreviations do not match.
    ("context-length", re.compile(r"^(?:[-_\s,;()]*)nt\b")),
    (
        "cell-or-transcriptome-count",
        re.compile(r"^(?:[-_\s,;()]*)(?:[a-z0-9-]+\s+){0,2}(?:cells?|transcriptomes?|donors?|nuclei)\b", re.IGNORECASE),
    ),
    (
        "species-count",
        re.compile(r"^(?:[-_\s,;()]*)(?<!multi-)(?<!multi\s)(?:species|mammals?|primates?|phylop)\b", re.IGNORECASE),
    ),
)

BEFORE_NON_PARAM_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("context-length", re.compile(r"(?:seqlen|context|ctx|window)[-_\s]*$", re.IGNORECASE)),
    ("species-count", re.compile(r"phylop[-_\s]*$", re.IGNORECASE)),
)


def _parsed_size_match(fields: list[tuple[str, str]]) -> tuple[str, str, re.Match[str], float] | None:
    """Mirror kb.discrepancies.Index.size: return the first accepted (field, text, match, size)."""
    for field_name, text in fields:
        for match in discrepancies.SIZE.finditer(text):
            if not discrepancies.is_non_parameter_size(text, match):
                val = float(match.group(1)) * discrepancies.SIZE_UNITS[match.group(2).lower()]
                return field_name, text, match, val
    return None


def _classify_non_param(text: str, match: re.Match[str]) -> str | None:
    """Classify whether the matched token denotes context length, cells, or species."""
    if match.group(2).lower() in ("b", "billion", "t", "trillion"):
        return None
    before = text[max(0, match.start() - 20) : match.start()]
    after = text[match.end() : match.end() + 32]
    for category, pat in AFTER_NON_PARAM_PATTERNS:
        if pat.match(after):
            return category
    for category, pat in BEFORE_NON_PARAM_PATTERNS:
        if pat.search(before):
            return category
    if match.group(1) in discrepancies.CONTEXT_LENGTH_NUMBERS and match.group(2).lower() == "k":
        if re.search(r"\b(?:hyena(?:dna)?|caduceus|evo[- ]*1(?:\.\d+)?|lamar)\b", text, re.IGNORECASE):
            return "context-length"
    return None


def _candidate_fields(
    rec_name: str,
    extra: dict[str, Any],
    top_extra: dict[str, Any],
    rep_name: str | None,
    ver: str | None,
    ckpt: str | None,
) -> list[tuple[str, str]]:
    """Mirror Index.size field order: label, model_version, checkpoint, reported_name."""
    raw_fields: list[tuple[str, Any]] = [
        ("name", rec_name),
        ("model_version", top_extra.get("model_version") or extra.get("model_version") or ver),
        ("checkpoint", top_extra.get("checkpoint") or extra.get("checkpoint") or ckpt),
        ("reported_name", rep_name),
    ]
    out: list[tuple[str, str]] = []
    for field_name, val in raw_fields:
        if isinstance(val, str) and val.strip():
            out.append((field_name, val.strip()))
    return out


def run(ctx: AuditContext) -> AuditResult:
    needs = ["record", "system"]
    tables = existing_tables(ctx.db)
    missing = [t for t in needs if t not in tables]
    if missing:
        return AuditResult(
            audit_id="non-parameter-size",
            statement="A model or configuration size parsed from text comes from a context length, cell count, or species count rather than parameters.",
            status="not checked",
            needs=needs,
            reason=f"missing database tables: {', '.join(missing)}",
        )

    rows = ctx.db.execute(
        """
        SELECT r.id, r.kind, r.name, r.extra, r.top_extra,
               s.reported_name, s.version, s.checkpoint
        FROM record r
        JOIN system s ON s.id = r.id
        WHERE r.kind IN ('model', 'configuration')
          AND r.status NOT IN ('excluded', 'superseded')
        """
    ).fetchall()

    findings: list[Finding] = []
    parsed_count = 0
    for rid, kind, name, extra_s, top_extra_s, rep_name, ver, ckpt in rows:
        extra = json.loads(extra_s) if extra_s else {}
        top_extra = json.loads(top_extra_s) if top_extra_s else {}
        fields = _candidate_fields(name or "", extra, top_extra, rep_name, ver, ckpt)
        hit = _parsed_size_match(fields)
        if hit is None:
            continue
        parsed_count += 1
        field_name, text, match, parsed_val = hit
        category = _classify_non_param(text, match)
        if not category:
            continue
        findings.append(
            Finding(
                audit_id="non-parameter-size",
                rule=category,
                record_ids=[rid],
                values={
                    "record_id": rid,
                    "kind": kind,
                    "name": name or "",
                    "parsed_size": parsed_val,
                    "field": field_name,
                    "token": match.group(0),
                    "text": text,
                    "category": category,
                },
                action=(
                    f"Tighten size parsing in kb/discrepancies.py or annotate parameters on {rid} "
                    f"so {match.group(0)!r} ({category}) is not parsed as a parameter count."
                ),
            )
        )

    findings.sort(key=lambda f: f.record_ids)
    return AuditResult(
        audit_id="non-parameter-size",
        statement="A model or configuration size parsed from text comes from a context length, cell count, or species count rather than parameters.",
        status="checked",
        needs=needs,
        findings=findings,
        summary={
            "records_checked": len(rows),
            "records_with_parsed_size": parsed_count,
            "violations": len(findings),
        },
    )


AUDIT = Audit(
    id="non-parameter-size",
    statement="A model or configuration size parsed from text comes from a context length, cell count, or species count rather than parameters.",
    needs=["record", "system"],
    run=run,
)

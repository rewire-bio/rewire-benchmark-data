"""Audit 8: reviewed use-case relevance judgements that break rule 3 (parent+part) or rule 4 (exclusions)."""

from __future__ import annotations

import collections
import json
import re
from typing import Any

from kb.audits import Audit, AuditContext, AuditResult, Finding, existing_tables

REVIEWED_STATUSES = ("source_checked", "reproduced")
ACTIVE_RELEVANCE = ("direct", "proxy")

AGGREGATE_SUFFIX_RE = re.compile(r"-(all|overall|mean)$", re.IGNORECASE)
PART_SUFFIX_RE = re.compile(
    r"-(?:split-\d+|fold-\d+|donor-(?:mean|pseudo)|(?:acceptor|donor)|(?:coding|missense|noncoding|synonymous|intronic)|direct|indirect|snv|snv-filled)$",
    re.IGNORECASE,
)

# Concrete exclusion phrases from docs/use-cases.md and use_case.exclusions mapped to protocol signals.
EXCLUSION_PATTERNS: tuple[tuple[str, re.Pattern[str], re.Pattern[str]], ...] = (
    (
        "tumour-only",
        re.compile(r"\btumou?r[-\s]+only\b", re.IGNORECASE),
        re.compile(r"\b(?:tumou?r[-\s]+only|clairs-to|varnet-t|no matched normal)\b", re.IGNORECASE),
    ),
    (
        "duplications",
        re.compile(r"\bduplications?\b", re.IGNORECASE),
        re.compile(r"\bduplications?\b", re.IGNORECASE),
    ),
    (
        "synthetic-reads",
        re.compile(r"\bsynthetic\b|\bsimulated\b", re.IGNORECASE),
        re.compile(r"\b(?:synthetic|bamsurgeon|simulated)\b", re.IGNORECASE),
    ),
)


def _norm_protocol_stem(pid: str) -> str:
    stem = pid.lower()
    stem = AGGREGATE_SUFFIX_RE.sub("", stem)
    stem = PART_SUFFIX_RE.sub("", stem)
    return stem


def _is_aggregate_id(pid: str) -> bool:
    low = pid.lower()
    if low.endswith("-donor-mean"):
        return False
    return bool(AGGREGATE_SUFFIX_RE.search(low))


def _is_part_id(pid: str) -> bool:
    return bool(PART_SUFFIX_RE.search(pid.lower()))


def run(ctx: AuditContext) -> AuditResult:
    needs = ["record", "link", "claim", "use_case"]
    tables = existing_tables(ctx.db)
    missing = [t for t in needs if t not in tables]
    if missing:
        return AuditResult(
            audit_id="forbidden-use-case-tie",
            statement="Reviewed use-case relevance ties both a test and its parent or parts to one use case, or ties an excluded test.",
            status="not checked",
            needs=needs,
            reason=f"missing database tables: {', '.join(missing)}",
        )

    part_edges: dict[str, set[str]] = collections.defaultdict(set)
    for from_id, rel, to_id in ctx.db.execute(
        "SELECT from_id, relation, to_id FROM link WHERE relation IN ('part_of', 'evaluates_task')"
    ):
        part_edges[from_id].add(to_id)

    def ancestors(node: str) -> set[str]:
        seen: set[str] = set()
        stack = list(part_edges.get(node, ()))
        while stack:
            cur = stack.pop()
            if cur in seen:
                continue
            seen.add(cur)
            stack.extend(part_edges.get(cur, ()))
        return seen

    top_bm: dict[str, str] = {}
    bm_ids = {
        rid
        for (rid,) in ctx.db.execute(
            "SELECT id FROM record WHERE kind = 'benchmark' AND status NOT IN ('excluded', 'superseded')"
        )
    }

    part_of_one = dict(
        ctx.db.execute("SELECT from_id, to_id FROM link WHERE relation = 'part_of'").fetchall()
    )

    def get_bm(rid: str) -> str | None:
        if rid in top_bm:
            return top_bm[rid]
        seen = set()
        cur = rid
        while cur in part_of_one and cur not in seen:
            seen.add(cur)
            cur = part_of_one[cur]
        if cur in bm_ids:
            top_bm[rid] = cur
            return cur
        return None

    uc_rows = ctx.db.execute(
        "SELECT id, name, extra FROM record WHERE kind = 'use_case' AND status NOT IN ('excluded', 'superseded')"
    ).fetchall()
    use_cases: dict[str, dict[str, Any]] = {}
    for uid, uname, extra_s in uc_rows:
        extra = json.loads(extra_s) if extra_s else {}
        exclusions = extra.get("exclusions") or []
        excl_text = " ".join(str(x) for x in exclusions) if isinstance(exclusions, list) else str(exclusions)
        use_cases[uid] = {"name": uname or uid, "exclusions_text": excl_text, "exclusions": exclusions}

    claim_rows = ctx.db.execute(
        """
        SELECT c.id, c.field, c.relevance, l.to_id, ar.name, ar.description
        FROM claim c
        JOIN record cr ON cr.id = c.id
        JOIN link l ON l.from_id = c.id AND l.relation = 'subject'
        JOIN record uc ON uc.id = l.to_id AND uc.kind = 'use_case'
        LEFT JOIN record ar ON ar.id = substr(c.field, 19)
        WHERE cr.status IN ('source_checked', 'reproduced')
          AND c.field LIKE 'links:assessed_by:%'
          AND c.relevance IN ('direct', 'proxy')
        """
    ).fetchall()

    by_uc: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for cid, field, rel, uc_id, test_name, test_desc in claim_rows:
        test_id = field[len("links:assessed_by:") :]
        if uc_id not in use_cases:
            continue
        by_uc[uc_id].append(
            {
                "claim_id": cid,
                "test_id": test_id,
                "relevance": rel,
                "test_name": test_name or test_id,
                "test_desc": test_desc or "",
                "benchmark_id": get_bm(test_id),
                "ancestors": ancestors(test_id),
            }
        )

    findings: list[Finding] = []
    seen_pairs: set[tuple[str, str, str]] = set()

    for uc_id, entries in sorted(by_uc.items()):
        uc_info = use_cases[uc_id]
        # Rule 3a: explicit parent/part_of hierarchy tie within same use case.
        by_test = {e["test_id"]: e for e in entries}
        for e_child in entries:
            for anc_id in e_child["ancestors"]:
                if anc_id in by_test and anc_id != e_child["test_id"]:
                    e_parent = by_test[anc_id]
                    key = (uc_id, min(e_child["claim_id"], e_parent["claim_id"]), max(e_child["claim_id"], e_parent["claim_id"]))
                    if key in seen_pairs:
                        continue
                    seen_pairs.add(key)
                    findings.append(
                        Finding(
                            audit_id="forbidden-use-case-tie",
                            rule="parent-and-part",
                            record_ids=[e_child["claim_id"], e_parent["claim_id"], uc_id],
                            values={
                                "use_case_id": uc_id,
                                "parent_test_id": e_parent["test_id"],
                                "part_test_id": e_child["test_id"],
                                "basis": "explicit-part-of-link",
                            },
                            action=(
                                f"Remove or mark secondary one of {e_parent['claim_id']} ({e_parent['test_id']}) "
                                f"and {e_child['claim_id']} ({e_child['test_id']}) on {uc_id} per rule 3."
                            ),
                        )
                    )

        # Rule 3b: sibling aggregate (-all/-overall/-mean) paired with partition under same stem and benchmark.
        aggregates = [e for e in entries if _is_aggregate_id(e["test_id"])]
        parts = [e for e in entries if _is_part_id(e["test_id"])]
        for agg in aggregates:
            stem_agg = _norm_protocol_stem(agg["test_id"])
            for part in parts:
                if agg["test_id"] == part["test_id"]:
                    continue
                if agg["benchmark_id"] and part["benchmark_id"] and agg["benchmark_id"] != part["benchmark_id"]:
                    continue
                if _norm_protocol_stem(part["test_id"]) != stem_agg:
                    continue
                key = (uc_id, min(agg["claim_id"], part["claim_id"]), max(agg["claim_id"], part["claim_id"]))
                if key in seen_pairs:
                    continue
                seen_pairs.add(key)
                findings.append(
                    Finding(
                        audit_id="forbidden-use-case-tie",
                        rule="parent-and-part",
                        record_ids=[agg["claim_id"], part["claim_id"], uc_id],
                        values={
                            "use_case_id": uc_id,
                            "parent_test_id": agg["test_id"],
                            "part_test_id": part["test_id"],
                            "basis": "aggregate-and-partition-stem",
                        },
                        action=(
                            f"Choose either aggregate {agg['test_id']} or its partition {part['test_id']} "
                            f"for {uc_id} instead of keeping both active (rule 3)."
                        ),
                    )
                )

        # Rule 4: test name explicitly matches a concrete exclusion listed on the use case.
        excl_text = uc_info["exclusions_text"]
        if excl_text:
            for excl_label, uc_pat, test_pat in EXCLUSION_PATTERNS:
                if not uc_pat.search(excl_text):
                    continue
                for e in entries:
                    if test_pat.search(e["test_name"]) or test_pat.search(e["test_id"]):
                        findings.append(
                            Finding(
                                audit_id="forbidden-use-case-tie",
                                rule="listed-exclusion",
                                record_ids=[e["claim_id"], e["test_id"], uc_id],
                                values={
                                    "use_case_id": uc_id,
                                    "claim_id": e["claim_id"],
                                    "test_id": e["test_id"],
                                    "test_name": e["test_name"],
                                    "exclusion": excl_label,
                                },
                                action=(
                                    f"Review claim {e['claim_id']} tying {e['test_id']} to {uc_id}: "
                                    f"the use case excludes {excl_label} (rule 4)."
                                ),
                            )
                        )

    findings.sort(key=lambda f: (f.rule, f.values.get("use_case_id", ""), f.record_ids))
    return AuditResult(
        audit_id="forbidden-use-case-tie",
        statement="Reviewed use-case relevance ties both a test and its parent or parts to one use case, or ties an excluded test.",
        status="checked",
        needs=needs,
        findings=findings,
        summary={
            "reviewed_claims_checked": len(claim_rows),
            "by_rule": dict(collections.Counter(f.rule for f in findings)),
        },
    )


AUDIT = Audit(
    id="forbidden-use-case-tie",
    statement="Reviewed use-case relevance ties both a test and its parent or parts to one use case, or ties an excluded test.",
    needs=["record", "link", "claim", "use_case"],
    run=run,
)

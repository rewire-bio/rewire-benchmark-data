"""Audit 3: model records whose single-benchmark provenance suggests a baseline, table row, or team."""

from __future__ import annotations

import collections
import json
import re
from typing import Any

from kb.audits import Audit, AuditContext, AuditResult, Finding, clean_col, existing_tables

GENERIC_BASELINE_NAMES = {
    "cnn",
    "cnn-rnn",
    "gat",
    "gcn",
    "neuralfp",
    "transformer",
    "mlp",
    "ffn",
    "lstm",
    "resnet",
    "svm",
    "xgboost",
    "random forest",
    "logistic regression",
    "ridge",
    "lasso",
}

TEAM_NAME_RE = re.compile(r"(?:-team\b|\bteam\b)", re.IGNORECASE)
BASELINE_DESC_RE = re.compile(
    r"(?:\bbaseline\s+(?:trained|built)\b"
    r"|\btrained\s+(?:from\s+scratch\s+(?:in|on\s+the\s+task|per\s+task)|per\s+task\s+by\s+the)\b"
    r"|\bbaseline\s+from\s+[A-Z]"
    r"|\bprediction\s+group\b"
    r"|\bchallenge\s+team\b"
    r"|\bfrom\s+the\s+[A-Z0-9][^.,;]{0,40}\s+team\b"
    r"|\b(?:fingerprint|deepsets)\s+predictor\b)",
    re.IGNORECASE,
)
ZERO_SHOT_BASELINE_RE = re.compile(
    r"\bzero-shot\b[^.;]{0,80}\bbaseline\b|\bbaseline\s+from\s+(?:sequence|alignment)\b",
    re.IGNORECASE,
)
TABLE_OR_BASELINE_LOCATOR_RE = re.compile(r"\b(?:baselines?|tables?\s+\d+)\b", re.IGNORECASE)


def _load_top_benchmarks(db: Any) -> tuple[dict[str, str], dict[str, str]]:
    bm_names = {
        rid: (name or rid)
        for rid, name in db.execute(
            "SELECT id, name FROM record WHERE kind = 'benchmark' AND status NOT IN ('excluded', 'superseded')"
        )
    }
    part_of = dict(db.execute("SELECT from_id, to_id FROM link WHERE relation = 'part_of'").fetchall())

    def top_bm(rid: str | None) -> str | None:
        if not rid:
            return None
        seen = set()
        cur = rid
        while cur in part_of and cur not in seen:
            seen.add(cur)
            cur = part_of[cur]
        return cur if cur in bm_names else None

    return bm_names, {
        aid: top
        for aid, in db.execute("SELECT id FROM assessment")
        for top in [top_bm(aid)]
        if top is not None
    }


def _detect_signals(
    name: str,
    desc: str,
    profile: Any,
    extra: dict[str, Any],
) -> list[str]:
    signals: list[str] = []
    name_low = name.strip().lower()

    if ("baseline" in name_low and "bmretriever" not in name_low) or name_low in GENERIC_BASELINE_NAMES:
        signals.append("name:baseline")
    if TEAM_NAME_RE.search(name):
        signals.append("name:team")

    if desc and not ZERO_SHOT_BASELINE_RE.search(desc) and BASELINE_DESC_RE.search(desc):
        signals.append("description:benchmark-baseline-or-team")

    source_loc = str(extra.get("source_locator") or "")
    prov_note = str(extra.get("provenance_note") or "")
    has_profile = profile is not None and profile != "" and profile != {}
    if not has_profile and source_loc and TABLE_OR_BASELINE_LOCATOR_RE.search(source_loc):
        if (
            re.search(r"\bbaselines?\b", source_loc, re.IGNORECASE)
            or "model details as given in" in prov_note.lower()
            or "introduced in the" in prov_note.lower()
        ):
            signals.append(f"unprofiled-table-entry:{source_loc}")

    return signals


def run(ctx: AuditContext) -> AuditResult:
    needs = ["record", "link", "system", "assessment", "evaluation", "observation"]
    tables = existing_tables(ctx.db)
    missing = [t for t in needs if t not in tables]
    if missing:
        return AuditResult(
            audit_id="mislabeled-model-kind",
            statement="A model record has results from only one benchmark and signals a benchmark baseline, table row, or challenge team.",
            status="not checked",
            needs=needs,
            reason=f"missing database tables: {', '.join(missing)}",
        )

    bm_names, assess_top = _load_top_benchmarks(ctx.db)

    # Map every active result (through evaluation.system_id -> system.root_id) to its benchmark.
    sys_roots = dict(ctx.db.execute("SELECT id, COALESCE(root_id, id) FROM system").fetchall())
    model_bms: dict[str, set[str]] = collections.defaultdict(set)
    model_results: dict[str, int] = collections.Counter()

    for sys_id, assess_id, n_obs in ctx.db.execute(
        """
        SELECT e.system_id, e.assessment_id, COUNT(DISTINCT o.id)
        FROM evaluation e
        JOIN record er ON er.id = e.id
        JOIN observation o ON o.evaluation_id = e.id
        JOIN record obs_r ON obs_r.id = o.id
        WHERE er.status NOT IN ('excluded', 'superseded')
          AND obs_r.status NOT IN ('excluded', 'superseded', 'disputed')
        GROUP BY e.system_id, e.assessment_id
        """
    ):
        root_id = sys_roots.get(sys_id, sys_id)
        bm_id = assess_top.get(assess_id)
        if bm_id:
            model_bms[root_id].add(bm_id)
            model_results[root_id] += n_obs

    models = ctx.db.execute(
        """
        SELECT r.id, r.name, r.description, r.extra, s.profile
        FROM record r
        JOIN system s ON s.id = r.id
        WHERE r.kind = 'model'
          AND r.status NOT IN ('excluded', 'superseded')
        """
    ).fetchall()

    findings: list[Finding] = []
    for mid, name, desc, extra_s, profile_raw in models:
        bms = model_bms.get(mid, set())
        if len(bms) != 1:
            continue
        bm_id = next(iter(bms))
        extra = json.loads(extra_s) if extra_s else {}
        profile = clean_col(profile_raw)
        signals = _detect_signals(name or "", desc or "", profile, extra)
        if not signals:
            continue
        n_res = model_results[mid]
        findings.append(
            Finding(
                audit_id="mislabeled-model-kind",
                rule="single-benchmark-non-model-candidate",
                record_ids=[mid, bm_id],
                values={
                    "model_id": mid,
                    "name": name or "",
                    "benchmark_id": bm_id,
                    "benchmark_name": bm_names.get(bm_id, bm_id),
                    "result_count": n_res,
                    "signals": signals,
                },
                action=(
                    f"Review whether {mid} ({name or mid}) should be retyped from model "
                    f"(signals {', '.join(signals)} on benchmark {bm_id}). Do not retype automatically."
                ),
            )
        )

    findings.sort(key=lambda f: (-f.values["result_count"], f.values["model_id"]))
    return AuditResult(
        audit_id="mislabeled-model-kind",
        statement="A model record has results from only one benchmark and signals a benchmark baseline, table row, or challenge team.",
        status="checked",
        needs=needs,
        findings=findings,
        summary={"candidates": len(findings)},
    )


AUDIT = Audit(
    id="mislabeled-model-kind",
    statement="A model record has results from only one benchmark and signals a benchmark baseline, table row, or challenge team.",
    needs=["record", "link", "system", "assessment", "evaluation", "observation"],
    run=run,
)

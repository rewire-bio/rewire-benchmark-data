#!/usr/bin/env python3
"""Run content audits over the knowledge-base SQLite database and archived layers."""

from __future__ import annotations

import argparse
import collections
import json
import os
import sqlite3
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:  # pragma: no cover - only when run as a script
    sys.path.insert(0, str(ROOT))

from kb.audits import Audit, AuditContext, AuditResult
from kb.audits.duplicate_evaluation_metric import AUDIT as DUPLICATE_EVALUATION_METRIC
from kb.audits.folds_share_identifiers import AUDIT as FOLDS_SHARE_IDENTIFIERS
from kb.audits.forbidden_use_case_tie import AUDIT as FORBIDDEN_USE_CASE_TIE
from kb.audits.mislabeled_model_kind import AUDIT as MISLABELED_MODEL_KIND
from kb.audits.non_parameter_size import AUDIT as NON_PARAMETER_SIZE
from kb.audits.placeholder_or_contradictory_value import AUDIT as PLACEHOLDER_OR_CONTRADICTORY_VALUE
from kb.audits.setting_class_mismatch import AUDIT as SETTING_CLASS_MISMATCH
from kb.audits.split_studies import AUDIT as SPLIT_STUDIES
from kb.audits.unparented_configurations import AUDIT as UNPARENTED_CONFIGURATIONS
from kb.audits.version_cell_drift import AUDIT as VERSION_CELL_DRIFT

ALL_AUDITS: list[Audit] = [
    SPLIT_STUDIES,
    UNPARENTED_CONFIGURATIONS,
    MISLABELED_MODEL_KIND,
    NON_PARAMETER_SIZE,
    VERSION_CELL_DRIFT,
    PLACEHOLDER_OR_CONTRADICTORY_VALUE,
    SETTING_CLASS_MISMATCH,
    FORBIDDEN_USE_CASE_TIE,
    FOLDS_SHARE_IDENTIFIERS,
    DUPLICATE_EVALUATION_METRIC,
]


def load_baseline(path: Path) -> dict[str, set[str]]:
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8"))
    audits = raw.get("audits", {})
    return {aid: set(ids) for aid, ids in audits.items()}


def write_baseline(path: Path, results: list[AuditResult]) -> None:
    payload = {
        "schema_version": "1",
        "audits": {
            res.audit_id: sorted({f.finding_id for f in res.findings})
            for res in results
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def run_audits(
    db: sqlite3.Connection,
    root: Path,
    only: set[str] | None = None,
    boards_path: Path | None = None,
    discrepancies_path: Path | None = None,
    archive_cache: Path | None = None,
) -> list[AuditResult]:
    ctx = AuditContext(
        db=db,
        root=root,
        boards_path=boards_path,
        discrepancies_path=discrepancies_path,
        archive_cache=archive_cache,
    )
    audits = [a for a in ALL_AUDITS if not only or a.id in only]
    return [a.run(ctx) for a in audits]


def evaluate_baseline(
    results: list[AuditResult],
    baseline: dict[str, set[str]],
) -> tuple[dict[str, dict[str, Any]], bool]:
    """Compare findings against baseline and return (per_audit_diff, should_fail)."""
    diffs: dict[str, dict[str, Any]] = {}
    should_fail = False
    for res in results:
        if res.status != "checked":
            diffs[res.audit_id] = {
                "status": res.status,
                "reason": res.reason,
                "new": [],
                "fixed": [],
                "unchanged_count": 0,
            }
            continue
        by_id: dict[str, Any] = collections.defaultdict(list)
        for f in res.findings:
            by_id[f.finding_id].append(f)
        current_ids = set(by_id)
        base_ids = baseline.get(res.audit_id, set())
        new_ids = sorted(current_ids - base_ids)
        fixed_ids = sorted(base_ids - current_ids)
        unchanged = len(current_ids & base_ids)
        if new_ids and not res.advisory:
            should_fail = True
        diffs[res.audit_id] = {
            "status": res.status,
            "advisory": res.advisory,
            "new": new_ids,
            "new_findings": [f.to_dict() for nid in new_ids for f in by_id[nid]],
            "fixed": fixed_ids,
            "unchanged_count": unchanged,
        }
    return diffs, should_fail


def format_report(results: list[AuditResult], diffs: dict[str, dict[str, Any]], gh_actions: bool = False) -> str:
    lines: list[str] = []
    prefix = "::error::" if gh_actions else ""
    for res in results:
        d = diffs[res.audit_id]
        if res.status != "checked":
            lines.append(f"[{res.audit_id}] NOT CHECKED: {res.reason}")
            continue
        adv_tag = " [advisory]" if res.advisory else ""
        lines.append(
            f"[{res.audit_id}]{adv_tag} checked: {len(res.findings)} findings "
            f"(new={len(d['new'])}, fixed={len(d['fixed'])}, baseline={d['unchanged_count']})"
        )
        for nf in d["new_findings"]:
            rec_str = ", ".join(nf["record_ids"])
            line = f"  {prefix}NEW {nf['finding_id']} ({nf['rule']}) [{rec_str}]: {nf['action']}"
            lines.append(line)
        if d["fixed"]:
            lines.append(f"  FIXED ({len(d['fixed'])} resolved since baseline): {', '.join(d['fixed'][:5])}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run knowledge-base content audits.")
    parser.add_argument("--db", type=Path, default=ROOT / "kb" / "build" / "kb.sqlite")
    parser.add_argument("--only", action="append", default=[], help="Run only named audit id (repeatable).")
    parser.add_argument("--json", type=Path, default=None, help="Write structured JSON report to file.")
    parser.add_argument("--baseline", type=Path, default=ROOT / "kb" / "audits" / "baseline.json")
    parser.add_argument("--write-baseline", action="store_true", help="Write kb/audits/baseline.json from this run.")
    parser.add_argument("--boards", type=Path, default=ROOT / "kb" / "build" / "boards.json")
    parser.add_argument("--discrepancies", type=Path, default=ROOT / "kb" / "build" / "discrepancies.json")
    parser.add_argument("--archive-cache", type=Path, default=None)
    parser.add_argument("--root", type=Path, default=ROOT)
    args = parser.parse_args(argv)

    known_ids = {a.id for a in ALL_AUDITS}
    only_set = set(args.only)
    unknown = sorted(only_set - known_ids)
    if unknown:
        print(f"Unknown audit id(s): {', '.join(unknown)}. Known: {', '.join(sorted(known_ids))}", file=sys.stderr)
        return 2

    if not args.db.is_file():
        print(f"Database not found: {args.db}", file=sys.stderr)
        return 2

    db = sqlite3.connect(str(args.db))
    try:
        results = run_audits(
            db=db,
            root=args.root,
            only=only_set or None,
            boards_path=args.boards,
            discrepancies_path=args.discrepancies,
            archive_cache=args.archive_cache,
        )
    finally:
        db.close()

    if args.write_baseline:
        if only_set:
            existing = load_baseline(args.baseline)
            merged = dict(existing)
            for res in results:
                merged[res.audit_id] = {f.finding_id for f in res.findings}
            args.baseline.parent.mkdir(parents=True, exist_ok=True)
            args.baseline.write_text(
                json.dumps(
                    {
                        "schema_version": "1",
                        "audits": {k: sorted(v) for k, v in sorted(merged.items())},
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
        else:
            write_baseline(args.baseline, results)

    baseline = load_baseline(args.baseline)
    diffs, should_fail = evaluate_baseline(results, baseline)

    gh_actions = os.environ.get("GITHUB_ACTIONS") == "true"
    print(format_report(results, diffs, gh_actions=gh_actions))

    if args.json is not None:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        report = {
            "schema_version": "1",
            "failed": should_fail,
            "audits": [
                {
                    **res.to_dict(),
                    "diff": {
                        "new": diffs[res.audit_id]["new"],
                        "fixed": diffs[res.audit_id]["fixed"],
                        "unchanged_count": diffs[res.audit_id]["unchanged_count"],
                    },
                }
                for res in results
            ],
        }
        args.json.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    return 1 if should_fail else 0


if __name__ == "__main__":
    raise SystemExit(main())

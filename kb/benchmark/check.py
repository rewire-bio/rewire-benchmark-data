#!/usr/bin/env python3
"""Compare a paper intake benchmark scorecard against the committed baseline.

Usage:
    python3 kb/benchmark/check.py [--scorecard <path>] [--baseline kb/benchmark/baseline.json] [--write-baseline]
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import tempfile
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import PAPERS_PATH, REPO_ROOT  # noqa: E402
from run import run_benchmark  # noqa: E402

DEFAULT_BASELINE = BENCH_DIR / "baseline.json"

# Stated regression tolerances per metric group.
# Rate metrics (0..1) allow 0.01 (1 percentage point) drift before failing.
# Stage 6 repeatability must stay 1.0 (0.0 tolerance).
TOLERANCES: dict[str, dict[str, Any]] = {
    "rate_higher": {"direction": "higher", "tolerance": 0.01},
    "rate_lower": {"direction": "lower", "tolerance": 0.01},
    "repeatability": {"direction": "higher", "tolerance": 0.0},
    "count_lower_strict": {"direction": "lower", "tolerance": 1},
    "count_lower_flags": {"direction": "lower", "tolerance": 2},
}


def extract_tracked_metrics(scorecard: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract comparable scalar metrics from a scorecard with direction and tolerance."""
    m = scorecard.get("metrics") or {}
    out: list[dict[str, Any]] = []

    def add(key: str, val: Any, spec_name: str) -> None:
        if val is None:
            return
        spec = TOLERANCES[spec_name]
        out.append({
            "key": key,
            "value": float(val),
            "direction": spec["direction"],
            "tolerance": spec["tolerance"],
        })

    if "stage1" in m:
        s1 = m["stage1"]
        add("stage1.overall.table_share", s1["overall"].get("table_share"), "rate_higher")
        add("stage1.overall.candidate_share", s1["overall"].get("candidate_share"), "rate_higher")
        for st, b in sorted(s1.get("by_stratum", {}).items()):
            add(f"stage1.by_stratum.{st}.table_share", b.get("table_share"), "rate_higher")
            add(f"stage1.by_stratum.{st}.candidate_share", b.get("candidate_share"), "rate_higher")

    if "stage2" in m:
        s2 = m["stage2"]
        add("stage2.recall_exact_printed", s2.get("recall_exact_printed"), "rate_higher")
        add("stage2.recall_numeric_equivalent", s2.get("recall_numeric_equivalent"), "rate_higher")

    if "stage3" in m:
        s3 = m["stage3"]
        for f, st in sorted((s3.get("fields") or {}).items()):
            add(f"stage3.fields.{f}.agreement_all", st.get("agreement_all"), "rate_higher")
            add(f"stage3.fields.{f}.agreement_populated", st.get("agreement_populated"), "rate_higher")

    if "stage4" in m:
        s4 = m["stage4"]
        dc = (s4.get("implementations") or {}).get("decide_configuration") or {}
        for ds in ("pre554_configurations", "curation_grounding"):
            if ds in dc:
                add(f"stage4.decide_configuration.{ds}.accuracy_among_decisions", dc[ds].get("accuracy_among_decisions"), "rate_higher")
                add(f"stage4.decide_configuration.{ds}.abstention_rate", dc[ds].get("abstention_rate"), "rate_lower")
        vr = (s4.get("implementations") or {}).get("verify_name_rule") or {}
        for mode in ("default", "strict"):
            vr_mode = vr.get(mode) or {}
            for ds in ("pre554_configurations", "curation_grounding"):
                if ds in vr_mode:
                    add(f"stage4.verify_name_rule.{mode}.{ds}.pass_rate", vr_mode[ds].get("pass_rate"), "rate_higher")
        add("stage4.wrong_parent_total", s4.get("wrong_parent_total"), "count_lower_strict")

    if "stage5" in m:
        s5 = m["stage5"]
        kf = s5.get("known_findings_overall_non_massspecgym") or {}
        add("stage5.known_findings.recall", kf.get("recall"), "rate_higher")
        for cat, b in sorted((s5.get("known_findings_by_category") or {}).items()):
            add(f"stage5.known_findings.{cat}.recall", b.get("recall"), "rate_higher")
        sf = s5.get("seeded_faults") or {}
        if sf.get("clean_test_papers"):
            add("stage5.seeded_faults.overall_detection_rate", sf.get("overall_detection_rate"), "rate_higher")
            for fk, fb in sorted((sf.get("by_fault") or {}).items()):
                if fb.get("injected", 0) > 0:
                    add(f"stage5.seeded_faults.{fk}.detection_rate", fb.get("detection_rate"), "rate_higher")
        uf = s5.get("unmodified_test_flags") or {}
        if uf.get("clean_test_papers_count", 0) > 0:
            add("stage5.unmodified_test_flags.total_flags", uf.get("total_flags"), "count_lower_flags")

    if "stage6" in m:
        s6 = m["stage6"]
        add("stage6.hashes_equal_rate", s6.get("hashes_equal_rate"), "repeatability")

    return out


def compare_against_baseline(
    scorecard: dict[str, Any],
    baseline_doc: dict[str, Any],
    *,
    strict_hashes: bool = False,
) -> dict[str, Any]:
    """Compare scorecard against matching set entry in baseline.json."""
    split = scorecard.get("set", "all")
    sets = baseline_doc.get("sets") or {}
    base_scorecard = sets.get(split) or (baseline_doc if baseline_doc.get("set") == split else None)
    if base_scorecard is None:
        raise KeyError(f"Baseline does not contain an entry for set '{split}'")

    base_map = {item["key"]: item for item in extract_tracked_metrics(base_scorecard)}
    cur_list = extract_tracked_metrics(scorecard)

    changes: list[dict[str, Any]] = []
    regressions: list[dict[str, Any]] = []
    comparisons: list[dict[str, Any]] = []

    for cur in cur_list:
        k = cur["key"]
        if k not in base_map:
            continue
        bval = base_map[k]["value"]
        cval = cur["value"]
        delta = round(cval - bval, 6)
        tol = cur["tolerance"]
        if cur["direction"] == "higher":
            regressed = cval < (bval - tol - 1e-12)
        else:
            regressed = cval > (bval + tol + 1e-12)

        row = {
            "key": k,
            "baseline": bval,
            "current": cval,
            "delta": delta,
            "direction": cur["direction"],
            "tolerance": tol,
            "regressed": regressed,
        }
        comparisons.append(row)
        if abs(delta) > 1e-12:
            changes.append(row)
        if regressed:
            regressions.append(row)

    # Compare Stage 6 paper hashes against baseline's committed hashes
    base_hashes = ((base_scorecard.get("metrics") or {}).get("stage6") or {}).get("paper_hashes") or {}
    cur_hashes = ((scorecard.get("metrics") or {}).get("stage6") or {}).get("paper_hashes") or {}
    hash_diffs: list[dict[str, Any]] = []
    hashes_checked = 0
    tool_agnostic_equal = 0
    pipeline_equal = 0
    for sid, ch in sorted(cur_hashes.items()):
        bh = base_hashes.get(sid)
        if not bh:
            continue
        hashes_checked += 1
        ta_eq = ch.get("tool_agnostic_sha256") == bh.get("tool_agnostic_sha256")
        pp_eq = ch.get("pipeline_output_sha256") == bh.get("pipeline_output_sha256")
        if ta_eq:
            tool_agnostic_equal += 1
        if pp_eq:
            pipeline_equal += 1
        if not ta_eq or not pp_eq:
            hash_diffs.append({
                "source_id": sid,
                "tool_agnostic_equal": ta_eq,
                "pipeline_output_equal": pp_eq,
                "baseline_pipeline_sha256": bh.get("pipeline_output_sha256"),
                "current_pipeline_sha256": ch.get("pipeline_output_sha256"),
                "baseline_agnostic_sha256": bh.get("tool_agnostic_sha256"),
                "current_agnostic_sha256": ch.get("tool_agnostic_sha256"),
            })

    hash_regressed = strict_hashes and any(not d["tool_agnostic_equal"] for d in hash_diffs)
    return {
        "set": split,
        "baseline_scorecard_sha256": base_scorecard.get("scorecard_sha256"),
        "current_scorecard_sha256": scorecard.get("scorecard_sha256"),
        "compared_count": len(comparisons),
        "changes": changes,
        "regressions": regressions,
        "hashes_checked": hashes_checked,
        "tool_agnostic_equal": tool_agnostic_equal,
        "pipeline_output_equal": pipeline_equal,
        "hash_diffs": hash_diffs,
        "passed": len(regressions) == 0 and not hash_regressed,
    }


def _strip_transient_cost(scorecard: dict[str, Any]) -> dict[str, Any]:
    """Keep deterministic metrics and non-timestamp metadata in committed baseline."""
    return {
        "schema_version": scorecard["schema_version"],
        "set": scorecard["set"],
        "stages": scorecard["stages"],
        "paper_counts": scorecard["paper_counts"],
        "metrics": scorecard["metrics"],
        "scorecard_sha256": scorecard["scorecard_sha256"],
    }


def build_baseline_document(
    all_scorecard: dict[str, Any],
    dev_scorecard: dict[str, Any] | None = None,
) -> dict[str, Any]:
    sets: dict[str, Any] = {all_scorecard["set"]: _strip_transient_cost(all_scorecard)}
    if dev_scorecard is not None:
        sets[dev_scorecard["set"]] = _strip_transient_cost(dev_scorecard)
    return {
        "schema_version": "intake-benchmark-baseline@1",
        "tolerances": TOLERANCES,
        "sets": sets,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scorecard", type=Path, help="Path to a generated scorecard.json")
    parser.add_argument("--dev-scorecard", type=Path, help="Optional dev-set scorecard.json when writing baseline")
    parser.add_argument("--baseline", type=Path, default=DEFAULT_BASELINE, help="Baseline JSON path")
    parser.add_argument("--set", dest="split", choices=("dev", "test", "all"), default="all", help="Split to run if --scorecard is omitted")
    parser.add_argument("--write-baseline", action="store_true", help="Write or update baseline JSON from --scorecard")
    parser.add_argument("--strict-hashes", action="store_true", help="Fail if Stage 6 tool-agnostic hashes differ from baseline")
    parser.add_argument("--json", action="store_true", help="Emit comparison report as JSON")
    args = parser.parse_args()

    if args.scorecard is not None:
        if not args.scorecard.is_file():
            print(f"Scorecard file not found: {args.scorecard}", file=sys.stderr)
            return 2
        scorecard = json.loads(args.scorecard.read_text(encoding="utf-8"))
    else:
        with tempfile.TemporaryDirectory(prefix="bench-check-") as td:
            scorecard = run_benchmark(root=REPO_ROOT, papers_path=PAPERS_PATH, split=args.split, out_dir=Path(td))

    if args.write_baseline:
        dev_sc = None
        if args.dev_scorecard is not None:
            if not args.dev_scorecard.is_file():
                print(f"Dev scorecard file not found: {args.dev_scorecard}", file=sys.stderr)
                return 2
            dev_sc = json.loads(args.dev_scorecard.read_text(encoding="utf-8"))
        doc = build_baseline_document(scorecard, dev_sc)
        args.baseline.parent.mkdir(parents=True, exist_ok=True)
        args.baseline.write_text(json.dumps(doc, indent=2, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
        print(f"Wrote baseline to {args.baseline}")
        return 0

    if not args.baseline.is_file():
        print(f"Baseline file not found: {args.baseline}", file=sys.stderr)
        return 2
    baseline_doc = json.loads(args.baseline.read_text(encoding="utf-8"))
    if baseline_doc.get("placeholder"):
        print(f"Baseline {args.baseline} is an unpopulated placeholder; run CI and write baseline first.", file=sys.stderr)
        return 2

    try:
        verdict = compare_against_baseline(scorecard, baseline_doc, strict_hashes=args.strict_hashes)
    except KeyError as exc:
        print(str(exc), file=sys.stderr)
        return 2

    if args.json:
        print(json.dumps(verdict, indent=2, sort_keys=True))
    else:
        print(f"Intake benchmark check ({verdict['set']}): compared {verdict['compared_count']} metrics")
        if verdict["changes"]:
            print("Changes vs baseline:")
            for c in verdict["changes"]:
                tag = "REGRESSION" if c["regressed"] else "changed"
                print(
                    f"  [{tag}] {c['key']}: baseline={c['baseline']} current={c['current']} "
                    f"(delta={c['delta']:+.4f}, tol={c['tolerance']})"
                )
        else:
            print("No metric changes vs baseline.")
        print(
            f"Committed hashes matched: tool_agnostic={verdict['tool_agnostic_equal']}/{verdict['hashes_checked']}, "
            f"pipeline_output={verdict['pipeline_output_equal']}/{verdict['hashes_checked']}"
        )
        if verdict["hash_diffs"]:
            for hd in verdict["hash_diffs"][:10]:
                print(f"  hash diff: {hd['source_id']} (agnostic_eq={hd['tool_agnostic_equal']}, pipeline_eq={hd['pipeline_output_equal']})")

    return 0 if verdict["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

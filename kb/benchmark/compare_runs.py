"""Compare two intake benchmark output directories paper by paper for output parity."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

COST_AND_REPEAT_FIELDS = frozenset({
    "cost_row",
    "worker_peak_rss_mb",
    "input_hash",
    "repeat_checked",
    "repeat_equal",
    "repeat_mismatch",
    "repeat_by_step",
})
DEFAULT_STAGES: tuple[str, ...] = ("stage1", "stage2", "stage3")
DEFAULT_SAMPLE_FILES: tuple[str, ...] = (
    "precision_cells.jsonl",
    "attachment_disagreements.jsonl",
)


def strip_paper_volatile_fields(paper_doc: dict[str, Any]) -> dict[str, Any]:
    """Return a paper checkpoint dict without cost, RSS, input hash, or repeat metadata."""
    return {k: v for k, v in paper_doc.items() if k not in COST_AND_REPEAT_FIELDS}


def _first_json_diff(a: Any, b: Any, path: str = "$") -> str | None:
    if type(a) is not type(b):
        return f"{path}: type {type(a).__name__} != {type(b).__name__} ({a!r} vs {b!r})"
    if isinstance(a, dict):
        keys_a = set(a)
        keys_b = set(b)
        if keys_a != keys_b:
            only_a = sorted(keys_a - keys_b)[:5]
            only_b = sorted(keys_b - keys_a)[:5]
            return f"{path}: keys differ (only_a={only_a}, only_b={only_b})"
        for k in sorted(keys_a):
            diff = _first_json_diff(a[k], b[k], f"{path}.{k}")
            if diff is not None:
                return diff
        return None
    if isinstance(a, list):
        if len(a) != len(b):
            return f"{path}: list length {len(a)} != {len(b)}"
        for idx, (va, vb) in enumerate(zip(a, b)):
            diff = _first_json_diff(va, vb, f"{path}[{idx}]")
            if diff is not None:
                return diff
        return None
    if a != b:
        return f"{path}: {a!r} != {b!r}"
    return None


def _check_warm_caches_on_dir(dir_b: Path, paper_names: list[str], errors: list[str]) -> None:
    sc_path = dir_b / "scorecard.json"
    if not sc_path.is_file():
        errors.append(f"Missing scorecard.json in warm directory {dir_b}")
        return
    sc_b = json.loads(sc_path.read_text(encoding="utf-8"))
    base_cost = ((sc_b.get("cost") or {}).get("stages") or {}).get("base_db_build") or {}
    if base_cost.get("cached") is not True:
        errors.append(f"Expected warm base sqlite hit (cached=True), got {base_cost.get('cached')!r}")
    if base_cost.get("bundle_cached") is not True:
        errors.append(f"Expected warm base bundle hit (bundle_cached=True), got {base_cost.get('bundle_cached')!r}")
    for fname in paper_names:
        doc = json.loads((dir_b / "papers" / fname).read_text(encoding="utf-8"))
        if doc.get("cache_missing"):
            continue
        cost_row = doc.get("cost_row") or {}
        sid = doc.get("source_id") or fname
        if cost_row.get("ingest_cached") is not True:
            errors.append(f"{sid}: expected ingest_cached=True in warm run, got {cost_row.get('ingest_cached')!r}")
        if int(cost_row.get("kept_cells") or 0) > 0 and cost_row.get("audit_cached") is not True:
            errors.append(f"{sid}: expected audit_cached=True in warm run, got {cost_row.get('audit_cached')!r}")


def compare_run_dirs(
    dir_a: Path,
    dir_b: Path,
    *,
    subset: bool = False,
    stages: tuple[str, ...] = DEFAULT_STAGES,
    sample_files: tuple[str, ...] = DEFAULT_SAMPLE_FILES,
    assert_warm_b: bool = False,
) -> dict[str, Any]:
    """Compare two benchmark output directories and return a structured parity report."""
    errors: list[str] = []
    papers_dir_a = dir_a / "papers"
    papers_dir_b = dir_b / "papers"
    if not papers_dir_a.is_dir():
        errors.append(f"Missing papers directory in {dir_a}")
    if not papers_dir_b.is_dir():
        errors.append(f"Missing papers directory in {dir_b}")
    if errors:
        return {
            "equal": False,
            "papers_compared": 0,
            "subset": subset,
            "warm_checked": assert_warm_b,
            "errors": errors,
        }

    names_a = sorted(p.name for p in papers_dir_a.glob("*.json"))
    names_b = sorted(p.name for p in papers_dir_b.glob("*.json"))
    if not names_b:
        errors.append(f"No saved paper JSON files found in {papers_dir_b}")

    if not subset:
        if names_a != names_b:
            only_a = sorted(set(names_a) - set(names_b))
            only_b = sorted(set(names_b) - set(names_a))
            errors.append(f"Paper file sets differ (only_a={only_a}, only_b={only_b})")
        target_names = sorted(set(names_a) & set(names_b))
    else:
        missing_in_a = sorted(set(names_b) - set(names_a))
        if missing_in_a:
            errors.append(f"Subset papers missing from baseline run {dir_a}: {missing_in_a}")
        target_names = [n for n in names_b if n in set(names_a)]

    for fname in target_names:
        doc_a = strip_paper_volatile_fields(json.loads((papers_dir_a / fname).read_text(encoding="utf-8")))
        doc_b = strip_paper_volatile_fields(json.loads((papers_dir_b / fname).read_text(encoding="utf-8")))
        diff = _first_json_diff(doc_a, doc_b, path=f"papers/{fname}")
        if diff is not None:
            errors.append(diff)

    if not subset:
        sc_a_path = dir_a / "scorecard.json"
        sc_b_path = dir_b / "scorecard.json"
        if not sc_a_path.is_file() or not sc_b_path.is_file():
            errors.append(f"Missing scorecard.json (a={sc_a_path.is_file()}, b={sc_b_path.is_file()})")
        else:
            sc_a = json.loads(sc_a_path.read_text(encoding="utf-8"))
            sc_b = json.loads(sc_b_path.read_text(encoding="utf-8"))
            metrics_a = sc_a.get("metrics") or {}
            metrics_b = sc_b.get("metrics") or {}
            for st in stages:
                if st not in metrics_a or st not in metrics_b:
                    errors.append(f"Missing {st} in scorecard metrics (a={st in metrics_a}, b={st in metrics_b})")
                    continue
                diff = _first_json_diff(metrics_a[st], metrics_b[st], path=f"metrics.{st}")
                if diff is not None:
                    errors.append(diff)

        for sname in sample_files:
            pa = dir_a / "samples" / sname
            pb = dir_b / "samples" / sname
            if not pa.is_file() or not pb.is_file():
                errors.append(f"Missing sample file {sname} (a={pa.is_file()}, b={pb.is_file()})")
            elif pa.read_bytes() != pb.read_bytes():
                errors.append(f"Sample file differs byte-for-byte: samples/{sname}")

    if assert_warm_b and names_b:
        _check_warm_caches_on_dir(dir_b, names_b, errors)

    return {
        "equal": len(errors) == 0,
        "papers_compared": len(target_names),
        "subset": subset,
        "warm_checked": assert_warm_b,
        "errors": errors,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare two intake benchmark output directories for parity.")
    parser.add_argument("dir_a", type=Path, help="Reference benchmark output directory.")
    parser.add_argument("dir_b", type=Path, help="Candidate benchmark output directory.")
    parser.add_argument(
        "--subset",
        action="store_true",
        help="Allow dir_b to contain a subset of papers from dir_a (for single --paper checks).",
    )
    parser.add_argument(
        "--assert-warm-b",
        action="store_true",
        help="Assert dir_b hit persisted base sqlite, base bundle, ingest, and audit caches.",
    )
    parser.add_argument("--json", action="store_true", help="Print the comparison report as JSON.")
    args = parser.parse_args(argv)

    rep = compare_run_dirs(args.dir_a, args.dir_b, subset=args.subset, assert_warm_b=args.assert_warm_b)
    if args.json:
        print(json.dumps(rep, indent=2, sort_keys=True))
    else:
        status = "EQUAL" if rep["equal"] else "DIFF"
        print(
            f"{status}: {args.dir_a} vs {args.dir_b} "
            f"(papers={rep['papers_compared']}, subset={rep['subset']}, warm_checked={rep['warm_checked']})"
        )
        for err in rep["errors"][:20]:
            print(f"  - {err}")
    return 0 if rep["equal"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

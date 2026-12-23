"""Compare two intake benchmark output directories paper by paper for output parity.

With --baseline, compare one output directory's per-paper output hashes with the committed baseline instead.
With --reference-run, compare them with another run's hashes, for example a run of the merge base's code
on the same store.
"""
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

    if not target_names and not errors:
        errors.append("No paper was compared")

    return {
        "equal": len(errors) == 0,
        "papers_compared": len(target_names),
        "subset": subset,
        "warm_checked": assert_warm_b,
        "errors": errors,
    }


BASELINE_HASH_FIELDS: tuple[str, ...] = ("tool_agnostic_sha256", "pipeline_output_sha256")


def _new_hash_report(label: str) -> dict[str, Any]:
    return {
        "equal": False,
        "set": label,
        "papers_compared": 0,
        "tool_agnostic_equal": 0,
        "pipeline_output_equal": 0,
        "store_matches_baseline": None,
        "diffs": [],
        "errors": [],
    }


def _load_run_docs(run_dir: Path, errors: list[str]) -> dict[str, dict[str, Any]] | None:
    papers_dir = run_dir / "papers"
    if not papers_dir.is_dir():
        errors.append(f"Missing papers directory in {run_dir}")
        return None
    docs: dict[str, dict[str, Any]] = {}
    for path in sorted(papers_dir.glob("*.json")):
        doc = json.loads(path.read_text(encoding="utf-8"))
        docs[str(doc.get("source_id") or path.stem)] = doc
    if not docs:
        errors.append(f"No saved paper JSON files found in {papers_dir}")
    return docs


def _run_store_sha256(run_dir: Path) -> str | None:
    sc_path = run_dir / "scorecard.json"
    if not sc_path.is_file():
        return None
    return (json.loads(sc_path.read_text(encoding="utf-8")).get("input_hashes") or {}).get("store_sha256")


def _compare_hashes(
    rep: dict[str, Any], run_docs: dict[str, dict[str, Any]], base_hashes: dict[str, dict[str, Any]], what: str
) -> None:
    errors: list[str] = rep["errors"]
    only_run = sorted(set(run_docs) - set(base_hashes))
    only_base = sorted(set(base_hashes) - set(run_docs))
    if only_run or only_base:
        errors.append(f"Paper sets differ from {what} (only_run={only_run}, only_{what.replace(' ', '_')}={only_base})")

    for sid in sorted(set(run_docs) & set(base_hashes)):
        entry = run_docs[sid].get("paper_hash_entry")
        if not isinstance(entry, dict):
            errors.append(f"{sid}: no paper_hash_entry in the run (cache_missing={run_docs[sid].get('cache_missing')!r})")
            continue
        rep["papers_compared"] += 1
        same = {f: bool(entry.get(f)) and entry.get(f) == base_hashes[sid].get(f) for f in BASELINE_HASH_FIELDS}
        rep["tool_agnostic_equal"] += int(same["tool_agnostic_sha256"])
        rep["pipeline_output_equal"] += int(same["pipeline_output_sha256"])
        if not all(same.values()):
            rep["diffs"].append({"source_id": sid, **same})
        if not same["tool_agnostic_sha256"]:
            errors.append(f"{sid}: tool_agnostic_sha256 differs from {what}")

    if rep["papers_compared"] == 0 and not errors:
        errors.append("No paper was compared")
    rep["equal"] = not errors


def compare_dir_to_baseline(run_dir: Path, baseline_path: Path, split: str) -> dict[str, Any]:
    """Compare each paper's output hashes in run_dir with the committed baseline of one set.

    tool_agnostic_sha256 covers candidates, promoted batch, grounding and QC findings.
    pipeline_output_sha256 also covers the tool versions, so it can differ on another machine.
    """
    rep = _new_hash_report(split)
    errors: list[str] = rep["errors"]
    run_docs = _load_run_docs(run_dir, errors)
    if run_docs is None:
        return rep
    try:
        baseline = json.loads(baseline_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        errors.append(f"Cannot read baseline {baseline_path}: {exc}")
        return rep
    base_set = (baseline.get("sets") or {}).get(split) or {}
    base_hashes = ((base_set.get("metrics") or {}).get("stage6") or {}).get("paper_hashes") or {}
    if not base_hashes:
        errors.append(f"Baseline {baseline_path} has no stage6.paper_hashes for set {split!r}")
        return rep

    run_store = _run_store_sha256(run_dir)
    base_store = (base_set.get("input_hashes") or {}).get("store_sha256")
    if run_store and base_store:
        rep["store_matches_baseline"] = run_store == base_store
    _compare_hashes(rep, run_docs, base_hashes, "baseline")
    return rep


def compare_dir_to_reference_run(run_dir: Path, reference_dir: Path) -> dict[str, Any]:
    """Compare each paper's output hashes in run_dir with those of a reference run on the same store."""
    rep = _new_hash_report("reference")
    errors: list[str] = rep["errors"]
    run_docs = _load_run_docs(run_dir, errors)
    ref_docs = _load_run_docs(reference_dir, errors)
    if run_docs is None or ref_docs is None:
        return rep
    run_store = _run_store_sha256(run_dir)
    ref_store = _run_store_sha256(reference_dir)
    rep["store_matches_baseline"] = bool(run_store) and run_store == ref_store
    if not rep["store_matches_baseline"]:
        errors.append(f"The reference run used another store (run={run_store!r}, reference={ref_store!r})")
    ref_hashes: dict[str, dict[str, Any]] = {}
    for sid, doc in ref_docs.items():
        entry = doc.get("paper_hash_entry")
        if isinstance(entry, dict):
            ref_hashes[sid] = entry
        else:
            errors.append(f"{sid}: no paper_hash_entry in the reference run (cache_missing={doc.get('cache_missing')!r})")
    _compare_hashes(rep, run_docs, ref_hashes, "reference run")
    return rep


def _main_baseline(args: argparse.Namespace) -> int:
    if args.reference_run is not None:
        rep = compare_dir_to_reference_run(args.dir_a, args.reference_run)
        against = f"reference run {args.reference_run}"
    else:
        rep = compare_dir_to_baseline(args.dir_a, args.baseline, args.baseline_set)
        against = f"baseline {args.baseline} set {rep['set']}"
    if args.json:
        print(json.dumps(rep, indent=2, sort_keys=True))
    else:
        status = "EQUAL" if rep["equal"] else "DIFF"
        print(
            f"{status}: {args.dir_a} vs {against} "
            f"(papers={rep['papers_compared']}, tool_agnostic={rep['tool_agnostic_equal']}/{rep['papers_compared']}, "
            f"pipeline_output={rep['pipeline_output_equal']}/{rep['papers_compared']}, "
            f"store_matches_baseline={rep['store_matches_baseline']})"
        )
        for err in rep["errors"][:40]:
            print(f"  - {err}")
        for diff in rep["diffs"][:40]:
            if diff["tool_agnostic_sha256"]:
                print(f"  - note: {diff['source_id']}: only pipeline_output_sha256 differs (tool versions)")
    return 0 if rep["equal"] else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Compare two intake benchmark output directories for parity.")
    parser.add_argument("dir_a", type=Path, help="Reference benchmark output directory.")
    parser.add_argument("dir_b", type=Path, nargs="?", help="Candidate benchmark output directory.")
    parser.add_argument(
        "--baseline",
        type=Path,
        help="Compare dir_a's per-paper output hashes with this baseline.json instead of with dir_b.",
    )
    parser.add_argument("--baseline-set", choices=("dev", "test", "all"), default="dev", help="Baseline set to compare with.")
    parser.add_argument(
        "--reference-run",
        type=Path,
        help="Compare dir_a's per-paper output hashes with those of this run directory (same store required).",
    )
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
    if args.baseline is not None or args.reference_run is not None:
        if args.dir_b is not None or (args.baseline is not None and args.reference_run is not None):
            parser.error("give one of dir_b, --baseline or --reference-run")
        return _main_baseline(args)
    if args.dir_b is None:
        parser.error("dir_b is required unless --baseline or --reference-run is given")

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

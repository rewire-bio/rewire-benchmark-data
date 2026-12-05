"""Check in CI that the normal benchmark path of a pull request gives the same output as main.

The pull request's normal-path run is compared paper by paper (tool_agnostic_sha256) with:

- kb/benchmark/baseline.json first. Equal hashes on the same store settle it.
- Otherwise (another store, or a baseline that main has not refreshed yet) a run of the base commit's
  benchmark code on the pull request's store, made here, decides.

The only skip is a pull request that changes no file under kb/, shared/, scripts/ or lib/: then no code
change can cause a difference, and the baseline is only out of date. A pull request labelled
intake-output-change turns a difference into a warning and lists the differing papers in the job summary.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import REPO_ROOT, _store_files  # noqa: E402
from compare_runs import compare_dir_to_baseline, compare_dir_to_reference_run  # noqa: E402

CODE_DIRS: tuple[str, ...] = ("kb/", "shared/", "scripts/", "lib/")
OUTPUT_CHANGE_LABEL = "intake-output-change"
# Inputs the reference checkout borrows from this one: large, untracked, and not part of the code compared.
LINKED_INPUTS: tuple[str, ...] = ("data/archive/cache", "node_modules")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout


def changed_paths(root: Path, base_ref: str) -> list[str]:
    return [p for p in _git(root, "diff", "--name-only", base_ref, "HEAD").splitlines() if p]


def touches_code(paths: list[str]) -> bool:
    return any(p.startswith(CODE_DIRS) for p in paths)


def copy_store(src_root: Path, dst_root: Path) -> list[str]:
    """Make dst_root's store files (as the benchmark hashes them) exactly those of src_root."""
    for path in _store_files(dst_root):
        path.unlink()
    copied: list[str] = []
    for path in _store_files(src_root):
        rel = path.relative_to(src_root)
        (dst_root / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dst_root / rel)
        copied.append(rel.as_posix())
    return copied


def prepare_reference_checkout(root: Path, base_ref: str, ref_dir: Path) -> str:
    base_sha = _git(root, "rev-parse", base_ref).strip()
    _git(root, "worktree", "add", "--detach", str(ref_dir), base_sha)
    copy_store(root, ref_dir)
    for rel in LINKED_INPUTS:
        src = root / rel
        dst = ref_dir / rel
        if not src.exists():
            continue
        if dst.is_symlink() or dst.is_file():
            dst.unlink()
        elif dst.is_dir():
            shutil.rmtree(dst)
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.symlink_to(src.resolve(), target_is_directory=True)
    return base_sha


def run_reference(ref_dir: Path, papers: Path, out_dir: Path, workers: int) -> float:
    t0 = time.perf_counter()
    subprocess.run(
        [
            sys.executable, "kb/benchmark/run.py", "--set", "dev", "--stage", "1,2,3",
            "--workers", str(workers), "--papers", str(papers), "--out", str(out_dir),
        ],
        cwd=ref_dir,
        check=True,
    )
    return time.perf_counter() - t0


def pr_labels(pr_number: str | None) -> list[str]:
    if not pr_number:
        return []
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    proc = subprocess.run(
        ["gh", "api", f"repos/{repo}/issues/{pr_number}/labels", "--jq", ".[].name"],
        capture_output=True, text=True,
    )
    return proc.stdout.split() if proc.returncode == 0 else []


def _summary(lines: list[str]) -> None:
    path = os.environ.get("GITHUB_STEP_SUMMARY")
    if path:
        with open(path, "a", encoding="utf-8") as fh:
            fh.write("\n".join(lines) + "\n")


def _report_lines(rep: dict[str, Any], against: str) -> list[str]:
    n = rep["papers_compared"]
    lines = [
        f"{'EQUAL' if rep['equal'] else 'DIFF'}: normal path vs {against} "
        f"(papers={n}, tool_agnostic={rep['tool_agnostic_equal']}/{n}, pipeline_output={rep['pipeline_output_equal']}/{n})"
    ]
    lines.extend(f"  - {e}" for e in rep["errors"][:60])
    return lines


def check(
    *,
    root: Path,
    run_dir: Path,
    baseline: Path,
    base_ref: str,
    work_dir: Path,
    workers: int,
    labels: list[str],
) -> tuple[int, list[str]]:
    """Return (exit code, summary lines)."""
    rep = compare_dir_to_baseline(run_dir, baseline, "dev")
    against = "kb/benchmark/baseline.json"
    if not (rep["equal"] and rep["store_matches_baseline"] is True):
        print("\n".join(_report_lines(rep, against)))
        reason = "the store differs from the baseline's" if rep["store_matches_baseline"] is not True else "the output differs from the baseline"
        if not touches_code(changed_paths(root, base_ref)):
            msg = (
                f"Normal-path comparison skipped: {reason}, and this pull request changes no file under "
                f"{', '.join(CODE_DIRS)}, so no code change can alter the output."
            )
            print(f"::warning::{msg}")
            return 0, [f"**Normal path against main: skipped.** {msg}"]
        ref_dir = work_dir / "reference-checkout"
        ref_out = work_dir / "reference-run"
        base_sha = prepare_reference_checkout(root, base_ref, ref_dir)
        try:
            seconds = run_reference(ref_dir, root / "kb/benchmark/papers.jsonl", ref_out, workers)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(ref_dir)], cwd=root, capture_output=True)
        print(f"::notice::Because {reason}, the base commit {base_sha[:12]} was run on this store ({seconds:.0f} s) as the reference.")
        rep = compare_dir_to_reference_run(run_dir, ref_out)
        against = f"base commit {base_sha[:12]} on this store"

    lines = _report_lines(rep, against)
    print("\n".join(lines))
    if rep["equal"]:
        print(f"::notice::Normal-path output equals {against} for {rep['papers_compared']} papers.")
        return 0, [f"**Normal path against main: equal** ({against}, {rep['papers_compared']} papers)."]
    differing = [d["source_id"] for d in rep["diffs"] if not d["tool_agnostic_sha256"]]
    if OUTPUT_CHANGE_LABEL in labels:
        print(
            f"::warning::Normal-path output differs from {against} for {len(differing)} papers. Accepted because the "
            f"pull request is labelled {OUTPUT_CHANGE_LABEL}; check the list in the job summary, and refresh the "
            "baseline after the merge."
        )
        return 0, [
            f"**Normal path against main: differs, accepted by the {OUTPUT_CHANGE_LABEL} label.** "
            f"Compared with {against}. Papers whose output changed:",
            *[f"- {sid}" for sid in differing],
            *[f"- error: {e}" for e in rep["errors"] if not e.endswith("tool_agnostic_sha256 differs from baseline")
              and not e.endswith("tool_agnostic_sha256 differs from reference run")],
        ]
    print(
        f"::error::The normal benchmark path gives different output from {against}. If this pull request is meant "
        f"to change the output, add the label {OUTPUT_CHANGE_LABEL} and run this job again."
    )
    return 1, [f"**Normal path against main: differs** from {against}.", *lines]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("run_dir", type=Path, help="Output of a normal-path dev run of this checkout (stages 1,2,3).")
    parser.add_argument("--baseline", type=Path, default=REPO_ROOT / "kb/benchmark/baseline.json")
    parser.add_argument("--base-ref", default="HEAD^1", help="Commit whose code is the reference (default: first parent of the merge commit).")
    parser.add_argument("--work-dir", type=Path, required=True, help="Empty directory for the reference checkout and run.")
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--pr-number", default=os.environ.get("PR_NUMBER"))
    args = parser.parse_args(argv)
    code, summary = check(
        root=REPO_ROOT,
        run_dir=args.run_dir,
        baseline=args.baseline,
        base_ref=args.base_ref,
        work_dir=args.work_dir,
        workers=args.workers,
        labels=pr_labels(args.pr_number),
    )
    _summary(summary)
    return code


if __name__ == "__main__":
    sys.exit(main())

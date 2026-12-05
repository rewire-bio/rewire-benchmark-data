"""Check in CI that the normal benchmark path of a pull request gives the same output as main.

The pull request's normal-path run is compared paper by paper (tool_agnostic_sha256) with:

- the base commit's kb/benchmark/baseline.json, never the pull request's copy. Equal hashes on the same
  store settle it, unless the pull request changes baseline.json or a pipeline input that the store hash
  does not cover (FORCE_REFERENCE_INPUTS).
- otherwise a run of the base commit's code, with the base commit's npm dependencies, on the pull
  request's store, made here.

The only skip is a pull request whose every changed path (renames count by old and new path) is a store
file or is in NON_PIPELINE_PATHS: then the code that produces the output is main's.
A pull request labelled intake-output-change turns a difference into a warning and lists the differing
papers in the job summary.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import subprocess
import sys
import time
from typing import Any

BENCH_DIR = Path(__file__).resolve().parent
if str(BENCH_DIR) not in sys.path:
    sys.path.insert(0, str(BENCH_DIR))

from common import REPO_ROOT, STORE_PATTERNS, _store_files  # noqa: E402
from compare_runs import compare_dir_to_baseline, compare_dir_to_reference_run  # noqa: E402

OUTPUT_CHANGE_LABEL = "intake-output-change"
BASELINE_REL = "kb/benchmark/baseline.json"
THIS_WORKFLOW = ".github/workflows/intake-benchmark.yml"
# Paths the normal benchmark path never reads. Directories end in "/". Anything not listed here and not a
# store file is treated as a pipeline input, so a new top-level directory makes the check run, not skip.
NON_PIPELINE_PATHS: tuple[str, ...] = (
    ".agents/", ".claude/", ".github/", "agents/", "docs/", "inbox/", "maintenance/", "tests/", "website/",
    ".gitignore", "AGENTS.md", "LICENSE", "LICENSE-DATA.md", "README.md", "vitest.config.ts",
)
# Pipeline inputs outside the store hash. The baseline's store_sha256 does not cover them, so a change to
# one of them (or to the baseline itself) is always checked against a run of the base commit.
FORCE_REFERENCE_INPUTS: tuple[str, ...] = (
    BASELINE_REL, "kb/benchmark/papers.jsonl", "package.json", "package-lock.json", "tsconfig.json",
    "data/ontology/", "data/vocab/", "prompts/",
)
NPM_INPUTS: tuple[str, ...] = ("package.json", "package-lock.json")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=True).stdout


def changed_paths(root: Path, base_ref: str) -> list[str]:
    """Every path the pull request adds, changes or removes; a rename is listed by both its paths."""
    return [p for p in _git(root, "diff", "--no-renames", "--name-only", base_ref, "HEAD").splitlines() if p]


def _matches(path: str, entries: tuple[str, ...]) -> bool:
    return any(path.startswith(e) if e.endswith("/") else path == e for e in entries)


def is_store_file(path: str) -> bool:
    return any(PurePosixPath(path).full_match(pat) for pat in STORE_PATTERNS)


def touches_pipeline(paths: list[str]) -> bool:
    """True unless every path is a store file or a path the pipeline never reads.

    The store is the same on both sides of the comparison, and this workflow is the check itself.
    """
    for path in paths:
        if path == THIS_WORKFLOW:
            return True
        if is_store_file(path) or _matches(path, NON_PIPELINE_PATHS):
            continue
        return True
    return False


def forces_reference(paths: list[str]) -> bool:
    return any(_matches(p, FORCE_REFERENCE_INPUTS) and not is_store_file(p) for p in paths)


def base_baseline(root: Path, base_ref: str, dest: Path) -> Path:
    """Write the base commit's baseline.json to dest; the pull request's own copy is never trusted."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(_git(root, "show", f"{base_ref}:{BASELINE_REL}"), encoding="utf-8")
    return dest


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


def _link(src: Path, dst: Path) -> None:
    if not src.exists():
        return
    if dst.is_symlink() or dst.is_file():
        dst.unlink()
    elif dst.is_dir():
        shutil.rmtree(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.symlink_to(src.resolve(), target_is_directory=True)


def install_reference_dependencies(root: Path, ref_dir: Path, *, same_npm_inputs: bool) -> str:
    """Give the reference checkout the base commit's npm dependencies.

    When package.json and package-lock.json are the same on both sides, this checkout's node_modules
    is the base's install and is linked. Otherwise npm ci installs from the base's lock file (npm's
    download cache is keyed by package hash, so repeated runs do not download again).
    """
    if same_npm_inputs:
        _link(root / "node_modules", ref_dir / "node_modules")
        return "linked"
    subprocess.run(["npm", "ci", "--no-audit", "--no-fund"], cwd=ref_dir, check=True)
    return "installed"


def prepare_reference_checkout(root: Path, base_ref: str, ref_dir: Path, *, same_npm_inputs: bool) -> tuple[str, str]:
    base_sha = _git(root, "rev-parse", base_ref).strip()
    _git(root, "worktree", "add", "--detach", str(ref_dir), base_sha)
    copy_store(root, ref_dir)
    # Archived source bytes are content-addressed and untracked, so both sides read the same objects.
    _link(root / "data/archive/cache", ref_dir / "data/archive/cache")
    deps = install_reference_dependencies(root, ref_dir, same_npm_inputs=same_npm_inputs)
    return base_sha, deps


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
    baseline: Path | None,
    base_ref: str,
    work_dir: Path,
    workers: int,
    labels: list[str],
) -> tuple[int, list[str]]:
    """Return (exit code, summary lines). baseline=None reads the base commit's baseline.json."""
    paths = changed_paths(root, base_ref)
    if not touches_pipeline(paths):
        msg = (
            "Normal-path comparison skipped: every file this pull request changes is a store file or a file the "
            "benchmark never reads, so the code that produces the output is main's."
        )
        print(f"::warning::{msg}")
        return 0, [f"**Normal path against main: skipped.** {msg}"]

    if baseline is None:
        baseline = base_baseline(root, base_ref, work_dir / "base-baseline.json")
        against = f"{BASELINE_REL} of {base_ref}"
    else:
        against = str(baseline)

    added, removed = dev_set_change(run_dir, baseline)
    set_lines: list[str] = []
    if added or removed:
        change = f"added {added or 'none'}, removed {removed or 'none'}"
        if OUTPUT_CHANGE_LABEL not in labels:
            msg = (
                f"The development papers differ from those in {against} ({change}). A smaller or different set "
                f"would be compared with itself; if the change is intended, add the label {OUTPUT_CHANGE_LABEL}."
            )
            print(f"::error::{msg}")
            return 1, [f"**Normal path against main: development set changed.** {msg}"]
        print(f"::warning::The development papers differ from {against} ({change}); accepted by the {OUTPUT_CHANGE_LABEL} label.")
        set_lines = [
            f"**Development set changed, accepted by the {OUTPUT_CHANGE_LABEL} label.**",
            *[f"- added: {sid}" for sid in added],
            *[f"- removed: {sid}" for sid in removed],
        ]
    code, summary = _compare_with_main(
        root=root, run_dir=run_dir, baseline=baseline, against=against, base_ref=base_ref,
        work_dir=work_dir, workers=workers, labels=labels, paths=paths,
    )
    return code, set_lines + summary


def dev_set_change(run_dir: Path, baseline: Path) -> tuple[list[str], list[str]]:
    """Development source_ids the run has and the baseline lacks, and the other way round."""
    run_ids = set()
    papers_dir = run_dir / "papers"
    if papers_dir.is_dir():
        for path in papers_dir.glob("*.json"):
            doc = json.loads(path.read_text(encoding="utf-8"))
            if doc.get("split", "dev") == "dev":
                run_ids.add(str(doc.get("source_id") or path.stem))
    try:
        doc = json.loads(baseline.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        doc = {}
    base_ids = set(((((doc.get("sets") or {}).get("dev") or {}).get("metrics") or {}).get("stage6") or {}).get("paper_hashes") or {})
    return sorted(run_ids - base_ids), sorted(base_ids - run_ids)


def _compare_with_main(
    *,
    root: Path,
    run_dir: Path,
    baseline: Path,
    against: str,
    base_ref: str,
    work_dir: Path,
    workers: int,
    labels: list[str],
    paths: list[str],
) -> tuple[int, list[str]]:
    rep = compare_dir_to_baseline(run_dir, baseline, "dev")
    forced = forces_reference(paths)
    if forced or not (rep["equal"] and rep["store_matches_baseline"] is True):
        print("\n".join(_report_lines(rep, against)))
        if forced:
            reason = "this pull request changes the baseline or a pipeline input outside the store hash"
        elif rep["store_matches_baseline"] is not True:
            reason = "the store differs from the baseline's"
        else:
            reason = "the output differs from the baseline"
        ref_dir = work_dir / "reference-checkout"
        ref_out = work_dir / "reference-run"
        same_npm = not any(p in NPM_INPUTS for p in paths)
        try:
            base_sha, deps = prepare_reference_checkout(root, base_ref, ref_dir, same_npm_inputs=same_npm)
            seconds = run_reference(ref_dir, root / "kb/benchmark/papers.jsonl", ref_out, workers)
        finally:
            subprocess.run(["git", "worktree", "remove", "--force", str(ref_dir)], cwd=root, capture_output=True)
        print(
            f"::notice::Because {reason}, the base commit {base_sha[:12]} was run on this store as the reference "
            f"({seconds:.0f} s, npm dependencies {deps})."
        )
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
    parser.add_argument(
        "--baseline", type=Path, default=None,
        help="Baseline file to compare with first (default: the base commit's kb/benchmark/baseline.json).",
    )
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

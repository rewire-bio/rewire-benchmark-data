"""Check that a pull request adds or changes no gated needs_review record that enters the public set.

Usage:
  python3 kb/tools/check_pr_public_records.py <base-ref> [<head-ref>] [--root <dir>]
"""
from __future__ import annotations

import argparse
import glob
import json
import subprocess
import sys
from pathlib import Path

KB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KB_DIR))

from queries import public_ids  # noqa: E402

GATED_KINDS = frozenset({"result", "evaluation", "configuration", "protocol", "dataset_subset"})
RECORD_PATHS = ("data/entities", "data/evidence")


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout


def changed_gated_needs_review(root: Path, base_ref: str, head_ref: str = "HEAD") -> list[dict]:
    """Return records added or changed in the diff with status needs_review and a gated kind."""
    changed_files = [
        name
        for name in _git(root, "diff", "--name-only", base_ref, head_ref, "--", *RECORD_PATHS).splitlines()
        if name.endswith(".jsonl")
    ]
    if not changed_files:
        return []

    added_lines: list[str] = []
    removed_lines: set[str] = set()
    diff = _git(root, "diff", "-U0", "--no-renames", base_ref, head_ref, "--", *RECORD_PATHS)
    for line in diff.splitlines():
        if line.startswith("+++") or line.startswith("---"):
            continue
        if line.startswith("+"):
            added_lines.append(line[1:])
        elif line.startswith("-"):
            removed_lines.add(line[1:])

    out: dict[str, dict] = {}
    for raw in added_lines:
        if not raw.strip() or raw in removed_lines:
            continue
        rec = json.loads(raw)
        if rec.get("status") == "needs_review" and rec.get("kind") in GATED_KINDS:
            out[rec["id"]] = rec
    return [out[rid] for rid in sorted(out)]


def load_store_graph(root: Path) -> tuple[list[tuple], list[tuple], list[tuple]]:
    """Read record rows, sources, and links from the canonical JSONL store."""
    rows: list[tuple] = []
    sources: list[tuple] = []
    links: list[tuple] = []
    files = sorted(glob.glob(str(root / "data/entities/*.jsonl"))) + sorted(
        glob.glob(str(root / "data/evidence/*/*.jsonl"))
    )
    for file_path in files:
        with open(file_path, encoding="utf-8") as handle:
            for line in handle:
                if not line.strip():
                    continue
                rec = json.loads(line)
                rid = rec["id"]
                rows.append((rid, rec["kind"], rec["name"], rec["status"]))
                for src in rec.get("source_ids", []):
                    sources.append((rid, src))
                for link in rec.get("links", []):
                    links.append((rid, link["relation"], link["target_id"]))
    return rows, sources, links


def find_leaked_pr_records(root: Path, base_ref: str, head_ref: str = "HEAD") -> tuple[int, list[tuple[str, str]]]:
    """Check changed gated needs_review records against the store's public set."""
    candidates = changed_gated_needs_review(root, base_ref, head_ref)
    if not candidates:
        return 0, []
    rows, sources, links = load_store_graph(root)
    pub = public_ids(rows, sources, links)
    leaked = [(rec["id"], rec["kind"]) for rec in candidates if rec["id"] in pub]
    return len(candidates), leaked


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail if a PR adds/changes a gated needs_review record in the public set.")
    parser.add_argument("base_ref", help="Git base ref to diff against (for example origin/main)")
    parser.add_argument("head_ref", nargs="?", default="HEAD", help="Git head ref (default: HEAD)")
    parser.add_argument("--root", type=Path, default=Path("."), help="Repository root (default: .)")
    args = parser.parse_args(argv)

    checked, leaked = find_leaked_pr_records(args.root, args.base_ref, args.head_ref)
    if leaked:
        formatted = ", ".join(f"{rid} ({kind})" for rid, kind in leaked)
        print(
            f"Error: pull request adds or changes {len(leaked)} needs_review gated record(s) in the public set: {formatted}",
            file=sys.stderr,
        )
        return 1
    print(f"Checked {checked} added/changed needs_review gated record(s); 0 in the public set.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Check that no record written by kb/promote.py becomes public in a PR without a verdict.

A promoted record is known by its `promoted_by` attribute, so the check also fails when a pull
request removes that attribute, or adds a result with the promotion step's fields
(`candidate_id` and `span`) and no `promoted_by`. Until the verifier supplies verdicts, a promoted
record cannot become public at all.

Usage:
  python3 kb/tools/check_pr_public_records.py [<base-ref>] [<head-ref>] [--root <dir>]
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
import json
import subprocess
import sys
from pathlib import Path

KB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KB_DIR))

from migrate import store_files  # noqa: E402
from queries import public_ids  # noqa: E402

PROMOTED_BY_VALUE = "kb/promote.py"


@dataclass(frozen=True)
class StoreSnapshot:
    rows: list[tuple]
    sources: list[tuple]
    links: list[tuple]
    kinds: dict[str, str]
    promoted_ids: set[str]
    unmarked_ids: set[str]


@dataclass(frozen=True)
class PublicDiffReport:
    failed_promoted: list[tuple[str, str]]
    marker_removed: list[tuple[str, str]]
    unmarked: list[tuple[str, str]]
    other_became_public: list[tuple[str, str]]
    stopped_public: list[tuple[str, str]]


def cleared_by_verdict(record_id: str) -> bool:
    # The verifier supplies this once the verdict format exists.
    return False


def _is_store_jsonl(rel_path: str) -> bool:
    if rel_path.startswith("data/entities/"):
        return rel_path.count("/") == 2 and rel_path.endswith(".jsonl")
    if rel_path.startswith("data/evidence/"):
        return rel_path.count("/") == 3 and rel_path.endswith(".jsonl")
    return False


def _ingest_text(
    text: str,
    rows: list[tuple],
    sources: list[tuple],
    links: list[tuple],
    kinds: dict[str, str],
    promoted_ids: set[str],
    unmarked_ids: set[str],
) -> None:
    for line in text.splitlines():
        if not line.strip():
            continue
        rec = json.loads(line)
        rid = rec["id"]
        kind = rec["kind"]
        rows.append((rid, kind, rec["name"], rec["status"]))
        kinds[rid] = kind
        for src in rec.get("source_ids", []):
            sources.append((rid, src))
        for link in rec.get("links", []):
            links.append((rid, link["relation"], link["target_id"]))
        attrs = rec.get("attributes") or {}
        if attrs.get("promoted_by") == PROMOTED_BY_VALUE:
            promoted_ids.add(rid)
        elif kind == "result" and "candidate_id" in attrs and "span" in attrs:
            unmarked_ids.add(rid)


def load_store_snapshot(root: Path) -> StoreSnapshot:
    """Load store graph and promoted markers from the working copy using migrate.store_files."""
    rows: list[tuple] = []
    sources: list[tuple] = []
    links: list[tuple] = []
    kinds: dict[str, str] = {}
    promoted_ids: set[str] = set()
    unmarked_ids: set[str] = set()
    for file_path in store_files(root):
        _ingest_text(Path(file_path).read_text(encoding="utf-8"), rows, sources, links, kinds, promoted_ids, unmarked_ids)
    return StoreSnapshot(rows, sources, links, kinds, promoted_ids, unmarked_ids)


def load_git_snapshot(root: Path, ref: str) -> StoreSnapshot:
    """Load store graph and promoted markers at a git revision without touching the working tree."""
    ls = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", ref, "--", "data/entities", "data/evidence"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    paths = sorted(p for p in ls.stdout.splitlines() if _is_store_jsonl(p))
    rows: list[tuple] = []
    sources: list[tuple] = []
    links: list[tuple] = []
    kinds: dict[str, str] = {}
    promoted_ids: set[str] = set()
    unmarked_ids: set[str] = set()
    if not paths:
        return StoreSnapshot(rows, sources, links, kinds, promoted_ids, unmarked_ids)

    with subprocess.Popen(
        ["git", "cat-file", "--batch"],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write("".join(f"{ref}:{path}\n" for path in paths).encode("utf-8"))
        proc.stdin.close()
        for path in paths:
            header = proc.stdout.readline().decode("utf-8").strip()
            parts = header.split()
            if len(parts) != 3 or parts[1] != "blob":
                raise RuntimeError(f"Unexpected git cat-file header for {ref}:{path}: {header!r}")
            data = proc.stdout.read(int(parts[2]))
            proc.stdout.read(1)
            _ingest_text(data.decode("utf-8"), rows, sources, links, kinds, promoted_ids, unmarked_ids)
        rc = proc.wait()
        if rc != 0:
            raise subprocess.CalledProcessError(rc, ["git", "cat-file", "--batch"])
    return StoreSnapshot(rows, sources, links, kinds, promoted_ids, unmarked_ids)


def check_pr_public_changes(root: Path, base_ref: str = "HEAD^1", head_ref: str = "HEAD") -> PublicDiffReport:
    """Compare base and head public sets and report promoted vs non-promoted changes."""
    base = load_git_snapshot(root, base_ref)
    head = load_store_snapshot(root) if head_ref == "HEAD" else load_git_snapshot(root, head_ref)
    base_pub = public_ids(base.rows, base.sources, base.links)
    head_pub = public_ids(head.rows, head.sources, head.links)

    promoted_ids = base.promoted_ids | head.promoted_ids
    became_public = sorted(head_pub - base_pub)
    stopped_public = sorted(base_pub - head_pub)

    failed_promoted: list[tuple[str, str]] = []
    other_became_public: list[tuple[str, str]] = []
    for rid in became_public:
        kind = head.kinds[rid]
        if rid in promoted_ids and not cleared_by_verdict(rid):
            failed_promoted.append((rid, kind))
        else:
            other_became_public.append((rid, kind))

    stopped_items = [(rid, base.kinds[rid]) for rid in stopped_public]
    marker_removed = sorted(rid for rid in base.promoted_ids - head.promoted_ids if rid in head.kinds)
    unmarked = sorted(head.unmarked_ids - base.unmarked_ids)
    return PublicDiffReport(
        failed_promoted=failed_promoted,
        marker_removed=[(rid, head.kinds[rid]) for rid in marker_removed],
        unmarked=[(rid, head.kinds[rid]) for rid in unmarked],
        other_became_public=other_became_public,
        stopped_public=stopped_items,
    )


def _format_summary(label: str, items: list[tuple[str, str]]) -> str:
    if not items:
        return f"{label}: 0"
    counts = Counter(kind for _, kind in items)
    by_kind = ", ".join(f"{kind}={counts[kind]}" for kind in sorted(counts))
    first_20 = ", ".join(rid for rid, _ in items[:20])
    suffix = f" (first 20 of {len(items)})" if len(items) > 20 else ""
    return f"{label}: {len(items)} ({by_kind}); ids{suffix}: {first_20}"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail if a promoted record enters the public set without a verdict.")
    parser.add_argument("base_ref", nargs="?", default="HEAD^1", help="Git base ref (default: HEAD^1)")
    parser.add_argument("head_ref", nargs="?", default="HEAD", help="Git head ref (default: HEAD)")
    parser.add_argument("--root", type=Path, default=Path("."), help="Repository root (default: .)")
    args = parser.parse_args(argv)

    report = check_pr_public_changes(args.root, args.base_ref, args.head_ref)
    print(_format_summary("Other became public", report.other_became_public))
    print(_format_summary("Stopped being public", report.stopped_public))
    if report.failed_promoted:
        formatted = ", ".join(f"{rid} ({kind})" for rid, kind in report.failed_promoted)
        print(
            f"Error: {len(report.failed_promoted)} promoted record(s) became public without a verdict: {formatted}",
            file=sys.stderr,
        )
        return 1
    failed = 0
    for items, message in (
        (report.marker_removed, "record(s) written by kb/promote.py lost their promoted_by attribute"),
        (report.unmarked, "result(s) carry candidate_id and span but no promoted_by attribute"),
    ):
        if items:
            formatted = ", ".join(f"{rid} ({kind})" for rid, kind in items[:20])
            print(f"Error: {len(items)} {message}: {formatted}", file=sys.stderr)
            failed = 1
    return failed


if __name__ == "__main__":
    raise SystemExit(main())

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
from dataclasses import dataclass, field
import hashlib
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

KB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KB_DIR))

from migrate import store_files  # noqa: E402
from queries import public_ids  # noqa: E402
import verify  # noqa: E402

PROMOTED_BY_VALUE = "kb/promote.py"


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


@dataclass(frozen=True)
class StoreSnapshot:
    rows: list[tuple]
    sources: list[tuple]
    links: list[tuple]
    kinds: dict[str, str]
    promoted_ids: set[str]
    unmarked_ids: set[str]
    records_by_id: dict[str, dict[str, Any]] = field(default_factory=dict, compare=False)
    record_hashes: dict[str, str] = field(default_factory=dict, compare=False)


@dataclass(frozen=True)
class PublicDiffReport:
    failed_promoted: list[tuple[str, str]]
    marker_removed: list[tuple[str, str]]
    unmarked: list[tuple[str, str]]
    other_became_public: list[tuple[str, str]]
    stopped_public: list[tuple[str, str]]


class _VerdictContext:
    def __init__(
        self,
        *,
        root: Path,
        records_by_id: dict[str, dict[str, Any]],
        promoted_ids: set[str],
        head_pub: set[str],
        verdicts_by_path: dict[str, dict[str, Any]],
    ) -> None:
        self.root = root
        self.records_by_id = records_by_id
        self.promoted_ids = promoted_ids
        self.head_pub = head_pub
        self.verdicts_by_path = verdicts_by_path
        self._result_cache: dict[str, bool] = {}
        self._table_recheck_cache: dict[str, bool] = {}
        self.recomputed_tables: int = 0
        self.skipped_archive_recompute: int = 0

        self.results_by_eval: dict[str, list[str]] = {}
        self.evals_by_target: dict[str, list[str]] = {}
        for rec in records_by_id.values():
            rid = rec.get("id")
            if not rid:
                continue
            if rec.get("kind") == "result":
                for lnk in rec.get("links") or []:
                    if lnk.get("relation") == "evaluation":
                        self.results_by_eval.setdefault(lnk["target_id"], []).append(rid)
            elif rec.get("kind") == "evaluation":
                for lnk in rec.get("links") or []:
                    self.evals_by_target.setdefault(lnk["target_id"], []).append(rid)

    def _norm_rel(self, path_str: str) -> str:
        clean = (path_str or "").strip().lstrip("./")
        return clean

    def _find_verdict_for_result(self, rid: str, receipt: str) -> tuple[str, dict[str, Any]] | tuple[None, None]:
        if receipt:
            norm_r = self._norm_rel(receipt)
            doc = self.verdicts_by_path.get(norm_r)
            if doc is not None:
                return norm_r, doc
            return None, None
        for vpath, doc in self.verdicts_by_path.items():
            if doc.get("verdict") == "cleared" and rid in (doc.get("result_ids") or []):
                return vpath, doc
        return None, None

    def _verify_table_recheck(self, vpath: str, vdoc: dict[str, Any], actual_hash: str) -> bool:
        if vpath in self._table_recheck_cache:
            return self._table_recheck_cache[vpath]

        source_id = str(vdoc.get("source_id") or "")
        src_rec = self.records_by_id.get(source_id)
        if not src_rec or src_rec.get("kind") != "source":
            self._table_recheck_cache[vpath] = False
            return False
        src_attrs = src_rec.get("attributes") or {}
        art_sha = str(src_attrs.get("artifact_sha256") or "")
        if not art_sha or art_sha != str(vdoc.get("artifact_sha256") or ""):
            self._table_recheck_cache[vpath] = False
            return False

        table_results = [self.records_by_id[r] for r in (vdoc.get("result_ids") or []) if r in self.records_by_id]
        recheck = verify.recheck_deterministic(
            root=self.root,
            source_id=source_id,
            artifact_sha256=art_sha,
            origin_url=str(src_attrs.get("url") or ""),
            media_type=str(src_attrs.get("media_type") or "application/xml"),
            table_index=int(vdoc.get("table_index", 0)),
            table_label=str(vdoc.get("table_label") or ""),
            table_content_hash=actual_hash,
            results=table_results,
            records_by_id=self.records_by_id,
        )
        if not recheck.get("available"):
            self.skipped_archive_recompute += 1
            self._table_recheck_cache[vpath] = True
            return True

        self.recomputed_tables += 1
        stored_digest = ((vdoc.get("readers") or {}).get("deterministic") or {}).get("digest")
        if recheck.get("digest") != stored_digest:
            self._table_recheck_cache[vpath] = False
            return False
        if recheck.get("grounding_failures"):
            self._table_recheck_cache[vpath] = False
            return False
        if not all(o.get("verdict") == "confirmed" for o in (recheck.get("outcomes") or {}).values()):
            self._table_recheck_cache[vpath] = False
            return False
        self._table_recheck_cache[vpath] = True
        return True

    def _is_cleared_result(self, rid: str) -> bool:
        if rid in self._result_cache:
            return self._result_cache[rid]
        rec = self.records_by_id.get(rid)
        if not rec or rec.get("kind") != "result":
            self._result_cache[rid] = False
            return False
        attrs = rec.get("attributes") or {}
        if attrs.get("promoted_by") != PROMOTED_BY_VALUE or rec.get("status") != "source_checked":
            self._result_cache[rid] = False
            return False
        review = attrs.get("review") or {}
        methods = review.get("method") or []
        reviewers = review.get("reviewer") or []
        if verify.VERIFY_REVIEW_METHOD not in methods or verify.VERIFY_REVIEW_AGENT not in reviewers:
            self._result_cache[rid] = False
            return False
        receipt = str(review.get("receipt") or "")
        vpath, vdoc = self._find_verdict_for_result(rid, receipt)
        if not vdoc or not vpath:
            self._result_cache[rid] = False
            return False
        if vdoc.get("verdict") != "cleared" or vdoc.get("verifier_version") != verify.VERIFIER_VERSION:
            self._result_cache[rid] = False
            return False
        result_ids = vdoc.get("result_ids") or []
        if rid not in result_ids:
            self._result_cache[rid] = False
            return False
        outcome = next((o for o in (vdoc.get("outcomes") or []) if o.get("result_id") == rid), None)
        if not outcome or outcome.get("verdict") != "cleared":
            self._result_cache[rid] = False
            return False
        if (outcome.get("deterministic") or {}).get("verdict") != "confirmed":
            self._result_cache[rid] = False
            return False
        if (outcome.get("model") or {}).get("verdict") != "confirmed":
            self._result_cache[rid] = False
            return False
        if not (outcome.get("grounding") or {}).get("grounded"):
            self._result_cache[rid] = False
            return False

        # Every result listed by the verdict must exist in PR HEAD and still be promoted.
        table_results: list[dict[str, Any]] = []
        for trid in result_ids:
            trec = self.records_by_id.get(trid)
            if not trec or trec.get("kind") != "result" or (trec.get("attributes") or {}).get("promoted_by") != PROMOTED_BY_VALUE:
                self._result_cache[rid] = False
                return False
            table_results.append(trec)

        source_id = str(vdoc.get("source_id") or "")
        src_rec = self.records_by_id.get(source_id)
        if not src_rec or src_rec.get("kind") != "source":
            self._result_cache[rid] = False
            return False
        art_sha = str((src_rec.get("attributes") or {}).get("artifact_sha256") or "")
        actual_hash = verify.compute_table_content_hash(
            verifier_version=verify.VERIFIER_VERSION,
            source_id=source_id,
            artifact_sha256=art_sha,
            table_index=int(vdoc.get("table_index", 0)),
            results=table_results,
            records_by_id=self.records_by_id,
        )
        if actual_hash != vdoc.get("table_content_hash") or Path(vpath).stem != actual_hash:
            self._result_cache[rid] = False
            return False

        eval_id = next((l.get("target_id") for l in (rec.get("links") or []) if l.get("relation") == "evaluation"), "")
        ev = self.records_by_id.get(eval_id) or {}
        sys_id = next((l.get("target_id") for l in (ev.get("links") or []) if l.get("relation") == "system"), "")
        if not verify.check_configuration_grounding(sys_id, self.records_by_id)[0]:
            self._result_cache[rid] = False
            return False

        ok = self._verify_table_recheck(vpath, vdoc, actual_hash)
        self._result_cache[rid] = ok
        return ok

    def is_cleared(self, record_id: str) -> bool:
        rec = self.records_by_id.get(record_id)
        if not rec:
            return False
        kind = rec.get("kind")
        if kind == "result":
            return self._is_cleared_result(record_id)

        public_promoted_results: list[str] = []
        if kind == "evaluation":
            for r_id in self.results_by_eval.get(record_id, []):
                if r_id in self.head_pub and r_id in self.promoted_ids:
                    public_promoted_results.append(r_id)
        elif kind in {"configuration", "protocol", "dataset_subset"}:
            for ev_id in self.evals_by_target.get(record_id, []):
                for r_id in self.results_by_eval.get(ev_id, []):
                    if r_id in self.head_pub and r_id in self.promoted_ids:
                        public_promoted_results.append(r_id)
        else:
            return False

        return bool(public_promoted_results) and all(self._is_cleared_result(r_id) for r_id in public_promoted_results)


_ACTIVE_VERDICT_CONTEXT: _VerdictContext | None = None


def cleared_by_verdict(record_id: str) -> bool:
    """Return True only when a cleared stored verdict backs this promoted record."""
    if _ACTIVE_VERDICT_CONTEXT is None:
        return False
    return _ACTIVE_VERDICT_CONTEXT.is_cleared(record_id)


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
    records_by_id: dict[str, dict[str, Any]],
    record_hashes: dict[str, str],
) -> None:
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        rec = json.loads(stripped)
        rid = rec["id"]
        kind = rec["kind"]
        records_by_id[rid] = rec
        record_hashes[rid] = hashlib.sha256(_canonical_json(rec).encode("utf-8")).hexdigest()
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
    records_by_id: dict[str, dict[str, Any]] = {}
    record_hashes: dict[str, str] = {}
    for file_path in store_files(root):
        _ingest_text(
            Path(file_path).read_text(encoding="utf-8"),
            rows,
            sources,
            links,
            kinds,
            promoted_ids,
            unmarked_ids,
            records_by_id,
            record_hashes,
        )
    return StoreSnapshot(rows, sources, links, kinds, promoted_ids, unmarked_ids, records_by_id, record_hashes)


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
    records_by_id: dict[str, dict[str, Any]] = {}
    record_hashes: dict[str, str] = {}
    if not paths:
        return StoreSnapshot(rows, sources, links, kinds, promoted_ids, unmarked_ids, records_by_id, record_hashes)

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
            _ingest_text(
                data.decode("utf-8"),
                rows,
                sources,
                links,
                kinds,
                promoted_ids,
                unmarked_ids,
                records_by_id,
                record_hashes,
            )
        rc = proc.wait()
        if rc != 0:
            raise subprocess.CalledProcessError(rc, ["git", "cat-file", "--batch"])
    return StoreSnapshot(rows, sources, links, kinds, promoted_ids, unmarked_ids, records_by_id, record_hashes)


def _load_verdicts_worktree(root: Path) -> dict[str, dict[str, Any]]:
    verdicts: dict[str, dict[str, Any]] = {}
    vdir = root / verify.VERDICT_STORE_REL
    if not vdir.exists():
        return verdicts
    for path in sorted(vdir.rglob("*.json")):
        if path.name.endswith(".changes.jsonl"):
            continue
        rel = path.relative_to(root).as_posix()
        verdicts[rel] = json.loads(path.read_text(encoding="utf-8"))
    return verdicts


def _load_verdicts_git(root: Path, ref: str) -> dict[str, dict[str, Any]]:
    ls = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", ref, "--", verify.VERDICT_STORE_REL.as_posix()],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    paths = sorted(p for p in ls.stdout.splitlines() if p.endswith(".json") and not p.endswith(".changes.jsonl"))
    verdicts: dict[str, dict[str, Any]] = {}
    if not paths:
        return verdicts
    with subprocess.Popen(
        ["git", "cat-file", "--batch"],
        cwd=root,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    ) as proc:
        assert proc.stdin is not None and proc.stdout is not None
        proc.stdin.write("".join(f"{ref}:{p}\n" for p in paths).encode("utf-8"))
        proc.stdin.close()
        for path in paths:
            header = proc.stdout.readline().decode("utf-8").strip()
            parts = header.split()
            if len(parts) != 3 or parts[1] != "blob":
                raise RuntimeError(f"Unexpected git cat-file header for {ref}:{path}: {header!r}")
            data = proc.stdout.read(int(parts[2]))
            proc.stdout.read(1)
            verdicts[path] = json.loads(data.decode("utf-8"))
        rc = proc.wait()
        if rc != 0:
            raise subprocess.CalledProcessError(rc, ["git", "cat-file", "--batch"])
    return verdicts


def check_pr_public_changes(root: Path, base_ref: str = "HEAD^1", head_ref: str = "HEAD") -> PublicDiffReport:
    """Compare base and head public sets and report promoted vs non-promoted changes."""
    global _ACTIVE_VERDICT_CONTEXT
    base = load_git_snapshot(root, base_ref)
    head = load_store_snapshot(root) if head_ref == "HEAD" else load_git_snapshot(root, head_ref)
    base_pub = public_ids(base.rows, base.sources, base.links)
    head_pub = public_ids(head.rows, head.sources, head.links)

    promoted_ids = base.promoted_ids | head.promoted_ids
    became_public = sorted(head_pub - base_pub)
    stopped_public = sorted(base_pub - head_pub)

    verdicts = _load_verdicts_worktree(root) if head_ref == "HEAD" else _load_verdicts_git(root, head_ref)
    ctx = _VerdictContext(
        root=root,
        records_by_id=head.records_by_id,
        promoted_ids=promoted_ids,
        head_pub=head_pub,
        verdicts_by_path=verdicts,
    )

    failed_promoted: list[tuple[str, str]] = []
    other_became_public: list[tuple[str, str]] = []
    prev_ctx = _ACTIVE_VERDICT_CONTEXT
    _ACTIVE_VERDICT_CONTEXT = ctx
    try:
        for rid in became_public:
            kind = head.kinds[rid]
            rec = head.records_by_id.get(rid) or {}
            methods = ((rec.get("attributes") or {}).get("review") or {}).get("method") or []
            if rid in promoted_ids:
                if not cleared_by_verdict(rid):
                    failed_promoted.append((rid, kind))
                else:
                    other_became_public.append((rid, kind))
            elif kind == "result" and verify.VERIFY_REVIEW_METHOD in methods:
                failed_promoted.append((rid, kind))
            else:
                other_became_public.append((rid, kind))

        # Re-check promoted records that were already public in base if edited in head.
        already_checked = {rid for rid, _ in failed_promoted}
        for rid in sorted(head_pub & base_pub & promoted_ids):
            if rid in already_checked:
                continue
            if head.record_hashes.get(rid) != base.record_hashes.get(rid):
                if not cleared_by_verdict(rid):
                    failed_promoted.append((rid, head.kinds[rid]))
    finally:
        _ACTIVE_VERDICT_CONTEXT = prev_ctx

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

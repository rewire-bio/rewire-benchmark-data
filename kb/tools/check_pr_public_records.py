"""Check that no record written by kb/promote.py becomes or stays public without verified evidence.

A verdict file is a cache, not evidence. For newly public or modified promoted
tables, this gate re-derives the deterministic table parse, text layer offsets
and hash, grounding, and whole-table coverage from archived source bytes and
requires a live model check with `ANTHROPIC_API_KEY` (either directly via
`--live-model`, or in CI by verifying that the `verify-promoted` job succeeded
for the exact same commit). For untouched already-public promoted records, it
verifies the verdict exists, its content hash matches head, live model proof
metadata is present, whole-table coverage holds, grounding holds, and re-runs
the deterministic reader whenever archive bytes are cached locally.

Usage:
  python3 kb/tools/check_pr_public_records.py [<base-ref>] [<head-ref>] [--root <dir>]
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass, field
import hashlib
import json
import os
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

KB_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(KB_DIR))

from migrate import store_files  # noqa: E402
from queries import public_ids  # noqa: E402
import verify  # noqa: E402

PROMOTED_BY_VALUE = "kb/promote.py"
TRUSTED_SOURCE_HOSTS_REL = "kb/curation/trusted_source_hosts.txt"
SHARED_HOST_SUFFIXES = (".amazonaws.com", ".r2.dev", ".googleapis.com", ".blob.core.windows.net", ".github.io")


def _load_git_file_text(root: Path, ref: str, rel_path: str) -> str | None:
    res = subprocess.run(
        ["git", "show", f"{ref}:{rel_path}"],
        cwd=root,
        check=False,
        capture_output=True,
    )
    if res.returncode != 0:
        return None
    return res.stdout.decode("utf-8")


def _parse_host_allowlist(text: str) -> set[str]:
    hosts: set[str] = set()
    for raw_line in text.splitlines():
        line = raw_line.split("#", 1)[0].strip().lower().rstrip(".")
        if line:
            hosts.add(line)
    return hosts


def _origin_on_allowlist(origin: str, allowlist: set[str]) -> bool:
    """An entry is a host, or a host and path prefix ("www.ebi.ac.uk/europepmc/").

    A host entry also covers its subdomains, except on shared hosting, where anyone can create a
    name under the entry (an S3 bucket called "x.pmc-oa-opendata").
    """
    parsed = urllib.parse.urlparse(origin)
    if parsed.scheme != "https" or parsed.username or parsed.password:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    if port not in (None, 443):
        return False
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        return False
    path = urllib.parse.unquote(parsed.path or "/")
    if "\\" in path or "%" in path or "/../" in path + "/" or "/./" in path + "/" or "//" in path:
        return False
    for entry in allowlist:
        entry_host, slash, prefix = entry.partition("/")
        if host == entry_host:
            if not slash or path.startswith("/" + prefix):
                return True
        elif not slash and host.endswith("." + entry_host) and not entry_host.endswith(SHARED_HOST_SUFFIXES):
            return True
    return False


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
    failure_reasons: dict[str, str] = field(default_factory=dict)
    changed_promoted_results: tuple[str, ...] = ()
    archive_keys_needed: tuple[str, ...] = ()
    tracked_archive_cache: tuple[str, ...] = ()


PROVENANCE_IMMUTABLE_ATTRS = ("url", "artifact_url", "artifact_sha256", "archive_key", "sha256", "hash")
PROVENANCE_IMMUTABLE_TOP = ("url", "archive_key", "sha256", "hash")


def _source_provenance_changes(base_src: dict[str, Any] | None, head_src: dict[str, Any] | None) -> list[str]:
    if base_src is None:
        return ["added_in_pr"]
    if head_src is None:
        return ["missing_in_head"]
    changes: list[str] = []
    base_attrs = base_src.get("attributes") or {}
    head_attrs = head_src.get("attributes") or {}
    for key in PROVENANCE_IMMUTABLE_ATTRS:
        if (base_attrs.get(key) or "") != (head_attrs.get(key) or ""):
            changes.append(f"attributes.{key}")
    for key in PROVENANCE_IMMUTABLE_TOP:
        if (base_src.get(key) or "") != (head_src.get(key) or ""):
            changes.append(key)
    head_url = str(head_attrs.get("url") or head_src.get("url") or "")
    if head_url.startswith("https://inbox.rewire.it/local/"):
        changes.append("local_url")
    return changes


def _list_tracked_archive_cache(root: Path, head_ref: str) -> list[str]:
    tracked: set[str] = set()
    if head_ref == "HEAD":
        res = subprocess.run(
            ["git", "ls-files", "-z", "--", "data/archive/cache"],
            cwd=root,
            check=False,
            capture_output=True,
        )
        if res.returncode == 0 and res.stdout:
            for item in res.stdout.decode("utf-8", errors="replace").split("\0"):
                if item:
                    tracked.add(item)
    tree = subprocess.run(
        ["git", "ls-tree", "-r", "-z", "--name-only", head_ref, "--", "data/archive/cache"],
        cwd=root,
        check=False,
        capture_output=True,
    )
    if tree.returncode == 0 and tree.stdout:
        for item in tree.stdout.decode("utf-8", errors="replace").split("\0"):
            if item:
                tracked.add(item)
    return sorted(tracked)


def _ingest_archive_manifest_text(text: str, out: dict[str, dict[str, Any]]) -> None:
    for line in text.splitlines():
        line = line.strip()
        if not line:
            continue
        row = json.loads(line)
        sha = str(row.get("sha256") or "")
        if sha:
            out[sha] = row


def _load_archive_objects_worktree(root: Path) -> tuple[bool, dict[str, dict[str, Any]]]:
    obj_dir = root / "data" / "archive" / "objects"
    if not obj_dir.exists():
        return False, {}
    rows: dict[str, dict[str, Any]] = {}
    for path in sorted(obj_dir.glob("*.jsonl")):
        _ingest_archive_manifest_text(path.read_text(encoding="utf-8"), rows)
    return True, rows


def _load_archive_objects_git(root: Path, ref: str) -> tuple[bool, dict[str, dict[str, Any]]]:
    ls = subprocess.run(
        ["git", "ls-tree", "-r", "--name-only", ref, "--", "data/archive/objects"],
        cwd=root,
        check=True,
        capture_output=True,
        text=True,
    )
    paths = sorted(p for p in ls.stdout.splitlines() if p.endswith(".jsonl"))
    rows: dict[str, dict[str, Any]] = {}
    if not paths:
        return False, rows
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
            _ingest_archive_manifest_text(data.decode("utf-8"), rows)
        rc = proc.wait()
        if rc != 0:
            raise subprocess.CalledProcessError(rc, ["git", "cat-file", "--batch"])
    return True, rows


class _VerdictContext:
    def __init__(
        self,
        *,
        root: Path,
        records_by_id: dict[str, dict[str, Any]],
        promoted_ids: set[str],
        head_pub: set[str],
        verdicts_by_path: dict[str, dict[str, Any]],
        base_records_by_id: dict[str, dict[str, Any]] | None = None,
        base_pub: set[str] | None = None,
        base_manifest: dict[str, dict[str, Any]] | None = None,
        has_base_manifest: bool = False,
        head_manifest: dict[str, dict[str, Any]] | None = None,
        has_head_manifest: bool = False,
        base_ref: str = "HEAD^1",
        tracked_archive_cache: tuple[str, ...] = (),
        trusted_source_hosts: set[str] | None = None,
        allowlist_changed: bool = False,
        require_archive_rids: set[str] | None = None,
        delegated_to_ci_job: bool = False,
        run_live_model: bool = False,
        model_id: str = verify.DEFAULT_MODEL,
        model_fn: Callable[..., dict[str, Any]] | None = None,
    ) -> None:
        self.root = root
        self.records_by_id = records_by_id
        self.promoted_ids = promoted_ids
        self.head_pub = head_pub
        self.verdicts_by_path = verdicts_by_path
        self.base_records_by_id = dict(base_records_by_id) if base_records_by_id is not None else {}
        self.base_pub = set(base_pub) if base_pub is not None else set()
        self.base_manifest = dict(base_manifest) if base_manifest is not None else {}
        self.has_base_manifest = has_base_manifest
        self.head_manifest = dict(head_manifest) if head_manifest is not None else {}
        self.has_head_manifest = has_head_manifest
        self.base_ref = base_ref
        self.tracked_archive_cache = tracked_archive_cache
        self.trusted_source_hosts = set(trusted_source_hosts) if trusted_source_hosts is not None else set()
        self.allowlist_changed = allowlist_changed
        self.require_archive_rids = set(require_archive_rids or ())
        self.delegated_to_ci_job = delegated_to_ci_job
        self.run_live_model = run_live_model
        self.model_id = model_id
        self.model_fn = model_fn
        _, self.expected_prompt_sha = verify._load_prompt_text_and_hash(root)
        self._result_cache: dict[str, bool] = {}
        self.result_reasons: dict[str, str] = {}
        self._table_recheck_cache: dict[tuple[str, bool, bool], tuple[bool, str]] = {}
        self.recomputed_tables: int = 0
        self.skipped_archive_recompute: int = 0
        self.live_model_calls: int = 0

        self.results_by_eval: dict[str, list[str]] = {}
        self.evals_by_target: dict[str, list[str]] = {}
        self.promoted_results_by_table: dict[tuple[str, int], set[str]] = {}
        for rec in records_by_id.values():
            rid = rec.get("id")
            if not rid:
                continue
            if rec.get("kind") == "result":
                for lnk in rec.get("links") or []:
                    if lnk.get("relation") == "evaluation":
                        self.results_by_eval.setdefault(lnk["target_id"], []).append(rid)
                if (rec.get("attributes") or {}).get("promoted_by") == PROMOTED_BY_VALUE:
                    tkey = verify._result_table_key_from_record(rec, records_by_id)
                    self.promoted_results_by_table.setdefault(tkey, set()).add(rid)
            elif rec.get("kind") == "evaluation":
                for lnk in rec.get("links") or []:
                    self.evals_by_target.setdefault(lnk["target_id"], []).append(rid)

    def _norm_rel(self, path_str: str) -> str:
        return (path_str or "").strip().lstrip("./")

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

    def _validate_live_model_metadata(self, vdoc: dict[str, Any], result_ids: list[str]) -> tuple[bool, str]:
        m_info = ((vdoc.get("readers") or {}).get("model") or {})
        m_mode = str(m_info.get("mode") or "")
        m_id = str(m_info.get("id") or "")
        req_id = str(m_info.get("request_id") or "").strip()
        p_sha = str(m_info.get("prompt_sha256") or "")
        raw_resp = m_info.get("raw_response")

        if m_mode != "live":
            return False, f"verdict model reader mode is {m_mode!r}, requires 'live'"
        if not m_id or m_id in {"unavailable", "not-called", "hand-written", "unknown"} or m_id.startswith("recorded:"):
            return False, f"verdict model id {m_id!r} is not a valid live model id"
        if not req_id:
            return False, "verdict is missing live model request_id"
        if not self.expected_prompt_sha or p_sha != self.expected_prompt_sha:
            return False, f"verdict prompt_sha256 {p_sha!r} does not match current prompt {self.expected_prompt_sha!r}"
        outcomes = verify._extract_outcomes_from_raw_response(raw_resp)
        if not outcomes:
            return False, "verdict is missing raw_response outcomes from live model call"
        by_id = {str(o.get("result_id") or ""): str(o.get("verdict") or "").lower() for o in outcomes if isinstance(o, dict)}
        for r_id in result_ids:
            if by_id.get(r_id) != "confirmed":
                return False, f"verdict raw_response did not confirm {r_id}"
        return True, ""

    def _verify_table_recheck(
        self,
        vpath: str,
        vdoc: dict[str, Any],
        actual_hash: str,
        *,
        need_archive: bool,
        need_live: bool,
    ) -> tuple[bool, str]:
        cache_key = (vpath, need_archive, need_live)
        if cache_key in self._table_recheck_cache:
            return self._table_recheck_cache[cache_key]

        source_id = str(vdoc.get("source_id") or "")
        src_rec = self.records_by_id.get(source_id)
        if not src_rec or src_rec.get("kind") != "source":
            res = (False, f"missing source record '{source_id}'")
            self._table_recheck_cache[cache_key] = res
            return res
        src_attrs = src_rec.get("attributes") or {}
        art_sha = str(src_attrs.get("artifact_sha256") or "")
        if not art_sha or art_sha != str(vdoc.get("artifact_sha256") or ""):
            res = (False, f"artifact_sha256 mismatch for source '{source_id}'")
            self._table_recheck_cache[cache_key] = res
            return res

        table_results = [self.records_by_id[r] for r in (vdoc.get("result_ids") or []) if r in self.records_by_id]
        recheck = verify.recheck_deterministic(
            root=self.root,
            source_id=source_id,
            artifact_sha256=art_sha,
            origin_url="",
            media_type=str(src_attrs.get("media_type") or "application/xml"),
            table_index=int(vdoc.get("table_index", 0)),
            table_label=str(vdoc.get("table_label") or ""),
            table_content_hash=actual_hash,
            results=table_results,
            records_by_id=self.records_by_id,
            public_ids=self.head_pub,
            base_records_by_id=self.base_records_by_id,
            base_public_ids=self.base_pub,
        )
        if not recheck.get("available"):
            if need_live or (need_archive and not self.delegated_to_ci_job):
                res = (False, f"archive object {art_sha} unavailable for {source_id} ({vdoc.get('table_label') or 'table'})")
                self._table_recheck_cache[cache_key] = res
                return res
            self.skipped_archive_recompute += 1
            res = (True, "")
            self._table_recheck_cache[cache_key] = res
            return res

        self.recomputed_tables += 1
        stored_digest = ((vdoc.get("readers") or {}).get("deterministic") or {}).get("digest")
        if recheck.get("digest") != stored_digest:
            res = (False, f"stale deterministic digest in {vpath} (expected {recheck.get('digest')}, found {stored_digest})")
            self._table_recheck_cache[cache_key] = res
            return res
        if recheck.get("grounding_failures"):
            _, g_err = recheck["grounding_failures"][0]
            res = (False, g_err or "configuration is not grounded")
            self._table_recheck_cache[cache_key] = res
            return res
        for rid_out, out in (recheck.get("outcomes") or {}).items():
            if out.get("verdict") != "confirmed":
                detail = "; ".join(out.get("reasons") or [])
                res = (False, f"deterministic re-check failed for {rid_out}: {detail}")
                self._table_recheck_cache[cache_key] = res
                return res

        if need_live:
            api_key = os.environ.get("ANTHROPIC_API_KEY", "").strip()
            if self.model_fn is None and not api_key:
                res = (False, "ANTHROPIC_API_KEY is required for live model re-verification of newly public promoted records")
                self._table_recheck_cache[cache_key] = res
                return res
            live_outcomes, live_meta = verify._run_model_reader_for_table(
                root=self.root,
                table=recheck.get("table"),
                claims=recheck.get("claims") or [],
                source_id=source_id,
                table_index=int(vdoc.get("table_index", 0)),
                table_label=str(vdoc.get("table_label") or ""),
                table_content_hash=actual_hash,
                model_id=self.model_id,
                replies=None,
                allow_live_model=True,
                model_fn=self.model_fn,
            )
            self.live_model_calls += 1
            if live_meta.get("mode") != "live":
                res = (False, f"live model re-check failed with mode {live_meta.get('mode')!r}")
                self._table_recheck_cache[cache_key] = res
                return res
            for rid_out, out in live_outcomes.items():
                if out.get("verdict") != "confirmed":
                    detail = "; ".join(out.get("reasons") or [])
                    res = (False, f"live model re-check returned {out.get('verdict')} for {rid_out}: {detail}")
                    self._table_recheck_cache[cache_key] = res
                    return res

        res = (True, "")
        self._table_recheck_cache[cache_key] = res
        return res

    def _fail(self, rid: str, reason: str) -> bool:
        self.result_reasons[rid] = reason
        self._result_cache[rid] = False
        return False

    def _is_cleared_result(self, rid: str) -> bool:
        if rid in self._result_cache:
            return self._result_cache[rid]
        rec = self.records_by_id.get(rid)
        if not rec or rec.get("kind") != "result":
            return self._fail(rid, "result record missing")
        attrs = rec.get("attributes") or {}
        if attrs.get("promoted_by") != PROMOTED_BY_VALUE or rec.get("status") != "source_checked":
            return self._fail(rid, "missing promoted_by marker or status != source_checked")
        review = attrs.get("review") or {}
        methods = review.get("method") or []
        reviewers = review.get("reviewer") or []
        if verify.VERIFY_REVIEW_METHOD not in methods or verify.VERIFY_REVIEW_AGENT not in reviewers:
            return self._fail(rid, "review metadata missing table-verifier method or agent")
        receipt = str(review.get("receipt") or "")
        vpath, vdoc = self._find_verdict_for_result(rid, receipt)
        if not vdoc or not vpath:
            return self._fail(rid, f"missing verdict file '{receipt or 'unlinked'}'")
        if vdoc.get("verdict") != "cleared" or vdoc.get("verifier_version") != verify.VERIFIER_VERSION:
            return self._fail(rid, f"verdict {vpath} is not cleared for verifier {verify.VERIFIER_VERSION}")
        result_ids = [str(r) for r in (vdoc.get("result_ids") or [])]
        if rid not in result_ids:
            return self._fail(rid, f"result '{rid}' omitted from verdict {vpath}")
        outcome = next((o for o in (vdoc.get("outcomes") or []) if o.get("result_id") == rid), None)
        if not outcome or outcome.get("verdict") != "cleared":
            return self._fail(rid, f"verdict outcome for '{rid}' is not cleared")
        if (outcome.get("deterministic") or {}).get("verdict") != "confirmed":
            return self._fail(rid, f"verdict deterministic reader did not confirm '{rid}'")
        if (outcome.get("model") or {}).get("verdict") != "confirmed":
            return self._fail(rid, f"verdict model reader did not confirm '{rid}'")
        if not (outcome.get("grounding") or {}).get("grounded"):
            return self._fail(rid, f"verdict grounding failed: {(outcome.get('grounding') or {}).get('reason') or 'configuration is not grounded'}")

        live_ok, live_err = self._validate_live_model_metadata(vdoc, result_ids)
        if not live_ok:
            return self._fail(rid, live_err)

        # Whole-table completeness: verdict must cover every promoted result in HEAD store for this table.
        source_id = str(vdoc.get("source_id") or "")
        table_index = int(vdoc.get("table_index", 0))
        table_results: list[dict[str, Any]] = []
        for trid in result_ids:
            trec = self.records_by_id.get(trid)
            if not trec or trec.get("kind") != "result" or (trec.get("attributes") or {}).get("promoted_by") != PROMOTED_BY_VALUE:
                return self._fail(rid, f"verdict table member '{trid}' missing or unpromoted in store")
            table_results.append(trec)

        store_table_rids = self.promoted_results_by_table.get((source_id, table_index), set())
        if set(result_ids) != store_table_rids:
            missing_from_verdict = sorted(store_table_rids - set(result_ids))
            extra_in_verdict = sorted(set(result_ids) - store_table_rids)
            return self._fail(
                rid,
                f"partial table verdict for {source_id} table {table_index}: missing={missing_from_verdict}, extra={extra_in_verdict}",
            )

        # Current grounding & parent-name matching across every result in the table.
        for trec in table_results:
            eval_id = next((l.get("target_id") for l in (trec.get("links") or []) if l.get("relation") == "evaluation"), "")
            ev = self.records_by_id.get(eval_id) or {}
            sys_id = next((l.get("target_id") for l in (ev.get("links") or []) if l.get("relation") == "system"), "")
            grounded, g_reason = verify.check_configuration_grounding(
                sys_id,
                self.records_by_id,
                public_ids=self.head_pub,
                base_records_by_id=self.base_records_by_id,
                base_public_ids=self.base_pub,
            )
            if not grounded:
                return self._fail(rid, g_reason or "configuration is not grounded")

        if self.tracked_archive_cache:
            return self._fail(
                rid,
                f"tracked file(s) under data/archive/cache/ are forbidden: {', '.join(self.tracked_archive_cache[:5])}",
            )
        src_rec = self.records_by_id.get(source_id)
        if not src_rec or src_rec.get("kind") != "source":
            return self._fail(rid, f"missing source '{source_id}'")
        src_attrs = src_rec.get("attributes") or {}
        art_sha = str(src_attrs.get("artifact_sha256") or "")
        if not verify.SHA256_RE.match(art_sha) or art_sha != str(vdoc.get("artifact_sha256") or ""):
            return self._fail(rid, f"artifact_sha256 mismatch for source '{source_id}'")

        actual_hash = verify.compute_table_content_hash(
            verifier_version=verify.VERIFIER_VERSION,
            source_id=source_id,
            artifact_sha256=art_sha,
            table_index=table_index,
            results=table_results,
            records_by_id=self.records_by_id,
        )
        if actual_hash != vdoc.get("table_content_hash") or Path(vpath).stem != actual_hash:
            return self._fail(
                rid,
                f"stale table_content_hash for {vpath}: expected {actual_hash}, verdict recorded {vdoc.get('table_content_hash')}",
            )

        base_src = self.base_records_by_id.get(source_id)
        src_changes = _source_provenance_changes(base_src, src_rec)
        if src_changes:
            return self._fail(
                rid,
                f"source '{source_id}' (archive object {art_sha}) was added or modified ({', '.join(src_changes)}) in the same PR as promoted records; ingest and archive must land first",
            )
        for dep_id in _related_dependency_ids(rid, self.records_by_id):
            dep_rec = self.records_by_id.get(dep_id)
            if dep_rec and dep_rec.get("kind") == "source":
                dep_sha = str((dep_rec.get("attributes") or {}).get("artifact_sha256") or "")
                dep_changes = _source_provenance_changes(self.base_records_by_id.get(dep_id), dep_rec)
                if dep_changes:
                    return self._fail(
                        rid,
                        f"cited source '{dep_id}' (archive object {dep_sha}) was added or modified ({', '.join(dep_changes)}) in the same PR as promoted records; ingest and archive must land first",
                    )

        base_row = self.base_manifest.get(art_sha)
        if base_row is None:
            return self._fail(
                rid,
                f"archive object {art_sha} for source '{source_id}' is not registered in data/archive/objects at {self.base_ref}; ingest and archive must land first",
            )
        if base_row.get("archive_tier") == "t5-no-store":
            return self._fail(rid, f"archive object {art_sha} has disallowed archive_tier 't5-no-store'")
        if base_row.get("layer") and base_row.get("layer") != "exact-bytes":
            return self._fail(rid, f"archive object {art_sha} has disallowed layer {base_row.get('layer')!r}")
        if self.has_head_manifest:
            head_row = self.head_manifest.get(art_sha)
            if head_row is None:
                return self._fail(rid, f"archive object {art_sha} was removed from data/archive/objects")
            if head_row.get("archive_tier") == "t5-no-store":
                return self._fail(rid, f"archive object {art_sha} is marked 't5-no-store'")
        if self.allowlist_changed:
            return self._fail(
                rid,
                f"allowlist file '{TRUSTED_SOURCE_HOSTS_REL}' cannot be changed in a pull request that publishes promoted records",
            )
        if (base_src or {}).get("status") != "source_checked":
            return self._fail(
                rid,
                f"cited source '{source_id}' has status {(base_src or {}).get('status')!r} at {self.base_ref}, requires 'source_checked'",
            )
        origin = str(base_row.get("origin") or base_row.get("origin_url") or "").strip()
        origin_host = (urllib.parse.urlparse(origin).hostname or "").strip().lower()
        if not origin_host:
            return self._fail(
                rid,
                f"archive object {art_sha} for source '{source_id}' is missing an allowlisted origin host (origin={origin!r})",
            )
        if not _origin_on_allowlist(origin, self.trusted_source_hosts):
            return self._fail(
                rid,
                f"archive object {art_sha} for source '{source_id}' has an origin that is not on the allowlist (host '{origin_host}', origin {origin!r})",
            )

        need_archive = bool(self.require_archive_rids & set(result_ids))
        need_live = bool(self.run_live_model and (self.require_archive_rids & set(result_ids)))
        ok, re_err = self._verify_table_recheck(vpath, vdoc, actual_hash, need_archive=need_archive, need_live=need_live)
        if not ok:
            return self._fail(rid, re_err)
        self._result_cache[rid] = True
        return True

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

        if not public_promoted_results:
            return False
        all_ok = True
        for r_id in public_promoted_results:
            if not self._is_cleared_result(r_id):
                all_ok = False
                if r_id in self.result_reasons and record_id not in self.result_reasons:
                    self.result_reasons[record_id] = self.result_reasons[r_id]
        return all_ok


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


def _related_dependency_ids(rid: str, records_by_id: dict[str, dict[str, Any]]) -> set[str]:
    deps: set[str] = {rid}
    rec = records_by_id.get(rid)
    if not rec:
        return deps
    kind = rec.get("kind")
    result_ids: list[str] = []
    if kind == "result":
        result_ids = [rid]
    elif kind == "evaluation":
        result_ids = [
            r_id for r_id, r in records_by_id.items()
            if r.get("kind") == "result" and any(l.get("relation") == "evaluation" and l.get("target_id") == rid for l in (r.get("links") or []))
        ]
    elif kind in {"configuration", "protocol", "dataset_subset"}:
        eval_ids = {
            e_id for e_id, e in records_by_id.items()
            if e.get("kind") == "evaluation" and any(l.get("target_id") == rid for l in (e.get("links") or []))
        }
        result_ids = [
            r_id for r_id, r in records_by_id.items()
            if r.get("kind") == "result" and any(l.get("relation") == "evaluation" and l.get("target_id") in eval_ids for l in (r.get("links") or []))
        ]

    for r_id in result_ids:
        deps.add(r_id)
        rrec = records_by_id.get(r_id) or {}
        for sid in rrec.get("source_ids") or []:
            deps.add(sid)
        eval_id = next((l.get("target_id") for l in (rrec.get("links") or []) if l.get("relation") == "evaluation"), "")
        if eval_id:
            deps.add(eval_id)
            ev = records_by_id.get(eval_id) or {}
            for sid in ev.get("source_ids") or []:
                deps.add(str(sid))
            for lnk in ev.get("links") or []:
                tid = str(lnk.get("target_id") or "")
                if not tid:
                    continue
                deps.add(tid)
                _, chain, _ = verify._follow_first_parent(tid, records_by_id)
                deps.update(chain)
                for cid in chain:
                    crec = records_by_id.get(cid) or {}
                    for sid in crec.get("source_ids") or []:
                        deps.add(str(sid))
                trec = records_by_id.get(tid) or {}
                for sid in trec.get("source_ids") or []:
                    deps.add(str(sid))
                for pl in trec.get("links") or []:
                    if pl.get("target_id"):
                        deps.add(str(pl["target_id"]))
    return deps


def _collect_archive_keys_for_rids(rids: set[str], records_by_id: dict[str, dict[str, Any]], verdicts: dict[str, dict[str, Any]]) -> list[str]:
    keys: set[str] = set()
    for rid in rids:
        for dep_id in _related_dependency_ids(rid, records_by_id):
            rec = records_by_id.get(dep_id)
            if rec and rec.get("kind") == "source":
                sha = str((rec.get("attributes") or {}).get("artifact_sha256") or "")
                if verify.SHA256_RE.match(sha):
                    keys.add(sha)
        rec = records_by_id.get(rid) or {}
        receipt = str(((rec.get("attributes") or {}).get("review") or {}).get("receipt") or "").strip().lstrip("./")
        vdoc = verdicts.get(receipt)
        if vdoc:
            sha = str(vdoc.get("artifact_sha256") or "")
            if verify.SHA256_RE.match(sha):
                keys.add(sha)
    return sorted(keys)


def check_pr_public_changes(
    root: Path,
    base_ref: str = "HEAD^1",
    head_ref: str = "HEAD",
    *,
    require_archive: bool = True,
    delegated_to_ci_job: bool = False,
    run_live_model: bool = False,
    model_id: str = verify.DEFAULT_MODEL,
    model_fn: Callable[..., dict[str, Any]] | None = None,
) -> PublicDiffReport:
    """Compare base and head public sets and report promoted vs non-promoted changes."""
    global _ACTIVE_VERDICT_CONTEXT
    base = load_git_snapshot(root, base_ref)
    head = load_store_snapshot(root) if head_ref == "HEAD" else load_git_snapshot(root, head_ref)
    base_pub = public_ids(base.rows, base.sources, base.links)
    head_pub = public_ids(head.rows, head.sources, head.links)

    promoted_ids = base.promoted_ids | head.promoted_ids
    became_public = sorted(head_pub - base_pub)
    stopped_public = sorted(base_pub - head_pub)

    # Identify all newly public promoted records or already-public promoted records with edited claims/parents/links.
    changed_promoted: set[str] = set()
    for rid in became_public:
        kind = head.kinds[rid]
        rec = head.records_by_id.get(rid) or {}
        methods = ((rec.get("attributes") or {}).get("review") or {}).get("method") or []
        if rid in promoted_ids or (kind == "result" and verify.VERIFY_REVIEW_METHOD in methods):
            changed_promoted.add(rid)

    for rid in sorted(head_pub & base_pub & promoted_ids):
        deps = _related_dependency_ids(rid, head.records_by_id) | _related_dependency_ids(rid, base.records_by_id)
        if any(head.record_hashes.get(d) != base.record_hashes.get(d) for d in deps):
            changed_promoted.add(rid)

    verdicts = _load_verdicts_worktree(root) if head_ref == "HEAD" else _load_verdicts_git(root, head_ref)
    archive_keys = _collect_archive_keys_for_rids(changed_promoted, head.records_by_id, verdicts)
    tracked_cache = tuple(_list_tracked_archive_cache(root, head_ref))
    has_base_manifest, base_manifest = _load_archive_objects_git(root, base_ref)
    if head_ref == "HEAD":
        has_head_manifest, head_manifest = _load_archive_objects_worktree(root)
    else:
        has_head_manifest, head_manifest = _load_archive_objects_git(root, head_ref)
    base_allowlist_text = _load_git_file_text(root, base_ref, TRUSTED_SOURCE_HOSTS_REL)
    if head_ref == "HEAD":
        head_allowlist_path = root / TRUSTED_SOURCE_HOSTS_REL
        head_allowlist_text = head_allowlist_path.read_text(encoding="utf-8") if head_allowlist_path.is_file() else None
    else:
        head_allowlist_text = _load_git_file_text(root, head_ref, TRUSTED_SOURCE_HOSTS_REL)
    allowlist_changed = base_allowlist_text != head_allowlist_text
    if base_allowlist_text is not None:
        trusted_hosts = _parse_host_allowlist(base_allowlist_text)
    elif head_allowlist_text is not None:
        trusted_hosts = _parse_host_allowlist(head_allowlist_text)
    else:
        fallback_allowlist = KB_DIR.parent / TRUSTED_SOURCE_HOSTS_REL
        trusted_hosts = _parse_host_allowlist(fallback_allowlist.read_text(encoding="utf-8")) if fallback_allowlist.is_file() else set()

    ctx = _VerdictContext(
        root=root,
        records_by_id=head.records_by_id,
        promoted_ids=promoted_ids,
        head_pub=head_pub,
        verdicts_by_path=verdicts,
        base_records_by_id=base.records_by_id,
        base_pub=base_pub,
        base_manifest=base_manifest,
        has_base_manifest=has_base_manifest,
        head_manifest=head_manifest,
        has_head_manifest=has_head_manifest,
        base_ref=base_ref,
        tracked_archive_cache=tracked_cache,
        trusted_source_hosts=trusted_hosts,
        allowlist_changed=allowlist_changed and bool(changed_promoted),
        require_archive_rids=changed_promoted if require_archive else set(),
        delegated_to_ci_job=delegated_to_ci_job,
        run_live_model=run_live_model,
        model_id=model_id,
        model_fn=model_fn,
    )

    def _source_error_for_rid(r_id: str) -> str:
        for dep_id in sorted(_related_dependency_ids(r_id, head.records_by_id)):
            dep_rec = head.records_by_id.get(dep_id)
            if dep_rec and dep_rec.get("kind") == "source":
                dep_sha = str((dep_rec.get("attributes") or {}).get("artifact_sha256") or "")
                changes = _source_provenance_changes(base.records_by_id.get(dep_id), dep_rec)
                if changes:
                    return (
                        f"source '{dep_id}' (archive object {dep_sha}) was added or modified ({', '.join(changes)}) "
                        "in the same PR as promoted records; ingest and archive must land first"
                    )
        return ""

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
                if tracked_cache:
                    ctx.result_reasons[rid] = f"tracked file(s) under data/archive/cache/ are forbidden: {', '.join(tracked_cache[:5])}"
                    failed_promoted.append((rid, kind))
                elif allowlist_changed and changed_promoted:
                    ctx.result_reasons[rid] = (
                        f"allowlist file '{TRUSTED_SOURCE_HOSTS_REL}' cannot be changed in a pull request that publishes promoted records"
                    )
                    failed_promoted.append((rid, kind))
                elif (src_err := _source_error_for_rid(rid)):
                    ctx.result_reasons[rid] = src_err
                    failed_promoted.append((rid, kind))
                elif not cleared_by_verdict(rid):
                    failed_promoted.append((rid, kind))
                else:
                    other_became_public.append((rid, kind))
            elif kind == "result" and verify.VERIFY_REVIEW_METHOD in methods:
                ctx.result_reasons[rid] = "spoofed table-verifier review method on non-promoted result"
                failed_promoted.append((rid, kind))
            else:
                other_became_public.append((rid, kind))

        # Check ALL remaining public promoted records AND any promoted results still marked checked/reproduced.
        already_checked = {rid for rid, _ in failed_promoted}
        existing_to_check: set[str] = set(head_pub & base_pub & promoted_ids)
        for rid in head.promoted_ids:
            if head.kinds.get(rid) == "result":
                status = str((head.records_by_id.get(rid) or {}).get("status") or "")
                if status in {"source_checked", "reproduced"}:
                    existing_to_check.add(rid)
        for rid in sorted(existing_to_check):
            if rid in already_checked:
                continue
            if rid in changed_promoted or rid not in became_public:
                if not cleared_by_verdict(rid):
                    failed_promoted.append((rid, head.kinds[rid]))

        # Fail any remaining non-promoted result carrying table-verifier claim in HEAD.
        for rid, rec in sorted(head.records_by_id.items()):
            if rid in already_checked or any(r == rid for r, _ in failed_promoted):
                continue
            if rec.get("kind") == "result" and rid not in head.promoted_ids:
                methods = ((rec.get("attributes") or {}).get("review") or {}).get("method") or []
                if verify.VERIFY_REVIEW_METHOD in methods:
                    ctx.result_reasons[rid] = "spoofed table-verifier review method on non-promoted result"
                    failed_promoted.append((rid, "result"))
    finally:
        _ACTIVE_VERDICT_CONTEXT = prev_ctx

    if tracked_cache and not ctx.result_reasons.get("data/archive/cache"):
        ctx.result_reasons["data/archive/cache"] = f"tracked file(s) under data/archive/cache/ are forbidden: {', '.join(tracked_cache[:5])}"

    stopped_items = [(rid, base.kinds[rid]) for rid in stopped_public]
    marker_removed = sorted(rid for rid in base.promoted_ids - head.promoted_ids if rid in head.kinds)
    unmarked = sorted(head.unmarked_ids - base.unmarked_ids)
    return PublicDiffReport(
        failed_promoted=failed_promoted,
        marker_removed=[(rid, head.kinds[rid]) for rid in marker_removed],
        unmarked=[(rid, head.kinds[rid]) for rid in unmarked],
        other_became_public=other_became_public,
        stopped_public=stopped_items,
        failure_reasons=dict(ctx.result_reasons),
        changed_promoted_results=tuple(sorted(changed_promoted)),
        archive_keys_needed=tuple(archive_keys),
        tracked_archive_cache=tracked_cache,
    )


def _format_summary(label: str, items: list[tuple[str, str]]) -> str:
    if not items:
        return f"{label}: 0"
    counts = Counter(kind for _, kind in items)
    by_kind = ", ".join(f"{kind}={counts[kind]}" for kind in sorted(counts))
    first_20 = ", ".join(rid for rid, _ in items[:20])
    suffix = f" (first 20 of {len(items)})" if len(items) > 20 else ""
    return f"{label}: {len(items)} ({by_kind}); ids{suffix}: {first_20}"


def _resolve_expected_head_sha(explicit_sha: str | None) -> str:
    if explicit_sha and explicit_sha.strip():
        return explicit_sha.strip()
    ev_path = os.environ.get("GITHUB_EVENT_PATH", "").strip()
    if ev_path and Path(ev_path).is_file():
        try:
            ev = json.loads(Path(ev_path).read_text(encoding="utf-8"))
            pr_sha = ((ev.get("pull_request") or {}).get("head") or {}).get("sha")
            if pr_sha:
                return str(pr_sha)
        except Exception:  # noqa: BLE001
            pass
    return os.environ.get("GITHUB_SHA", "").strip()


def _fetch_workflow_run_jobs(repo: str, run_id: str, token: str) -> list[dict[str, Any]]:
    jobs: list[dict[str, Any]] = []
    page = 1
    while True:
        url = f"https://api.github.com/repos/{repo}/actions/runs/{run_id}/jobs?per_page=100&page={page}"
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        batch = payload.get("jobs") or []
        jobs.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return jobs


def verify_ci_job_succeeded(
    job_name: str,
    *,
    expected_sha: str,
    timeout_seconds: int = 900,
    poll_interval: int = 5,
    fetch_jobs_fn: Callable[[str, str, str], list[dict[str, Any]]] | None = None,
) -> tuple[bool, str]:
    """Wait for `job_name` in the current workflow run and confirm it passed for `expected_sha`."""
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    run_id = os.environ.get("GITHUB_RUN_ID", "").strip()
    token = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
    if not repo or not run_id or not token:
        return False, (
            f"cannot check CI job '{job_name}': missing GITHUB_REPOSITORY, GITHUB_RUN_ID, or GITHUB_TOKEN"
        )
    if not expected_sha:
        return False, f"cannot check CI job '{job_name}': expected commit SHA is empty"

    fetcher = fetch_jobs_fn or _fetch_workflow_run_jobs
    deadline = time.monotonic() + timeout_seconds
    while True:
        try:
            jobs = fetcher(repo, run_id, token)
        except Exception as exc:  # noqa: BLE001
            return False, f"failed querying GitHub Actions jobs for run {run_id}: {exc}"

        matching = [j for j in jobs if j.get("name") == job_name]
        if matching:
            job = matching[0]
            j_sha = str(job.get("head_sha") or "")
            j_status = str(job.get("status") or "")
            j_concl = job.get("conclusion")
            if j_sha != expected_sha:
                return False, f"CI job '{job_name}' ran on commit {j_sha!r}, expected {expected_sha!r}"
            if j_status == "completed":
                if j_concl == "success":
                    return True, f"CI job '{job_name}' succeeded for {expected_sha}"
                return False, f"CI job '{job_name}' finished with conclusion {j_concl!r} on commit {expected_sha}"
        if time.monotonic() >= deadline:
            return False, f"timed out waiting for CI job '{job_name}' on commit {expected_sha}"
        time.sleep(poll_interval)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Fail if a promoted record enters or stays public without verified evidence.")
    parser.add_argument("base_ref", nargs="?", default="HEAD^1", help="Git base ref (default: HEAD^1)")
    parser.add_argument("head_ref", nargs="?", default="HEAD", help="Git head ref (default: HEAD)")
    parser.add_argument("--root", type=Path, default=Path("."), help="Repository root (default: .)")
    parser.add_argument("--live-model", action="store_true", help="Re-run the live Anthropic model reader on changed promoted tables")
    parser.add_argument("--model", default=verify.DEFAULT_MODEL, help="Model ID used when --live-model is set")
    parser.add_argument("--ci-verify-job", default=None, help="CI job name whose green status for the same commit proves archive+live verification when promoted records change")
    parser.add_argument("--expected-sha", default=None, help="Commit SHA expected on --ci-verify-job")
    parser.add_argument("--detect-promoted-json", action="store_true", help="Print JSON telling CI whether promoted records changed and which archive keys are needed")
    args = parser.parse_args(argv)

    if args.detect_promoted_json:
        report = check_pr_public_changes(args.root, args.base_ref, args.head_ref, require_archive=False)
        print(json.dumps({
            "needs_verify": bool(report.changed_promoted_results),
            "changed_promoted_ids": list(report.changed_promoted_results),
            "archive_keys": list(report.archive_keys_needed),
        }, sort_keys=True))
        return 0

    try:
        report = check_pr_public_changes(
            args.root,
            args.base_ref,
            args.head_ref,
            require_archive=True,
            delegated_to_ci_job=bool(args.ci_verify_job and not args.live_model),
            run_live_model=args.live_model,
            model_id=args.model,
        )
    except Exception as exc:  # noqa: BLE001
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(_format_summary("Other became public", report.other_became_public))
    print(_format_summary("Stopped being public", report.stopped_public))
    if report.tracked_archive_cache:
        print(
            f"Error: tracked file(s) under data/archive/cache/ are forbidden: {', '.join(report.tracked_archive_cache[:20])}",
            file=sys.stderr,
        )
        return 1
    if report.failed_promoted:
        formatted = ", ".join(f"{rid} ({kind})" for rid, kind in report.failed_promoted)
        print(
            f"Error: {len(report.failed_promoted)} promoted record(s) became public without a verdict: {formatted}",
            file=sys.stderr,
        )
        for rid, _ in report.failed_promoted[:20]:
            reason = report.failure_reasons.get(rid)
            if reason:
                print(f"  {rid}: {reason}", file=sys.stderr)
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
    if failed:
        return 1

    if args.ci_verify_job and not args.live_model and report.changed_promoted_results:
        expected_sha = _resolve_expected_head_sha(args.expected_sha)
        ok, msg = verify_ci_job_succeeded(args.ci_verify_job, expected_sha=expected_sha)
        if not ok:
            print(f"Error: {msg}", file=sys.stderr)
            return 1
        print(msg)

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

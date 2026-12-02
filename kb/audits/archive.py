"""Resolve archived benchmark files from the archive manifest and layer registry."""

from __future__ import annotations

import collections
import glob
import gzip
import hashlib
import io
import json
import os
import sqlite3
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ArchivedLayer:
    """One resolved archived file or container member for a benchmark."""

    benchmark_id: str
    benchmark_name: str
    source_id: str
    object_sha256: str
    layer_sha256: str
    container_path: str | None
    origin: str
    media_type: str
    visibility: str
    normaliser: str
    available_locally: bool
    local_source: str | None = None  # "archive-cache" or "review-artifact"
    local_path: Path | None = None


@dataclass
class ArchiveResolution:
    """Result of resolving archived files of a named kind across benchmarks."""

    kind: str
    manifest_present: bool
    registry_present: bool
    cache_present: bool
    by_benchmark: dict[str, list[ArchivedLayer]] = field(default_factory=dict)
    missing_reason: str | None = None


SPLIT_KEYWORDS = ("split", "fold", "train", "test", "val", "valid", "cv")
TABULAR_EXTS = (".csv", ".tsv", ".txt")


def _matches_kind(kind: str, origin: str, container_path: str | None, source_ids: list[str], media_type: str) -> bool:
    """Return True when a manifest/registry entry matches the named archived file kind."""
    target = (container_path or origin).lower()
    sids = " ".join(source_ids).lower()
    if kind == "split_files":
        is_tabular = target.endswith((".csv", ".tsv", ".csv.gz", ".tsv.gz")) or media_type in (
            "text/csv",
            "text/tab-separated-values",
        )
        if not is_tabular:
            return False
        return any(k in target for k in SPLIT_KEYWORDS) or any(k in sids for k in ("split", "fold"))
    if kind == "candidate_files":
        return any(k in target for k in ("candidate", "candidates", "decoy")) or any(
            k in sids for k in ("candidate", "candidates")
        )
    if kind == "benchmark_tables":
        return target.endswith(TABULAR_EXTS) or media_type in ("text/csv", "text/tab-separated-values")
    raise ValueError(f"Unknown archived file kind: {kind!r}")


def _benchmark_map(db: sqlite3.Connection) -> tuple[dict[str, str], dict[str, set[str]]]:
    """Return (benchmark_names, source_id -> set of benchmark_ids)."""
    bm_names = {
        rid: (name or rid)
        for rid, name in db.execute(
            "SELECT id, name FROM record WHERE kind = 'benchmark' AND status NOT IN ('excluded', 'superseded')"
        )
    }
    part_of = dict(db.execute("SELECT from_id, to_id FROM link WHERE relation = 'part_of'").fetchall())

    def top_benchmark(rid: str) -> str | None:
        seen = set()
        cur = rid
        while cur in part_of and cur not in seen:
            seen.add(cur)
            cur = part_of[cur]
        return cur if cur in bm_names else None

    src_bms: dict[str, set[str]] = collections.defaultdict(set)
    for rid, sid in db.execute(
        """
        SELECT r.id, rs.source_id
        FROM record r
        JOIN record_source rs ON rs.record_id = r.id
        WHERE r.kind IN ('benchmark', 'task', 'protocol', 'dataset', 'dataset_subset', 'evaluation')
          AND r.status NOT IN ('excluded', 'superseded')
        """
    ):
        bm = rid if rid in bm_names else top_benchmark(rid)
        if bm:
            src_bms[sid].add(bm)

    # Evaluations may sit under an assessment whose part_of reaches a benchmark.
    for eid, aid in db.execute("SELECT id, assessment_id FROM evaluation WHERE assessment_id IS NOT NULL"):
        bm = top_benchmark(aid)
        if bm:
            for (sid,) in db.execute("SELECT source_id FROM record_source WHERE record_id = ?", (eid,)):
                src_bms[sid].add(bm)

    if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='benchmark_task'").fetchone():
        for bmid, evidence in db.execute("SELECT benchmark_id, evidence FROM benchmark_task"):
            if bmid in bm_names and evidence and evidence.startswith("["):
                for sid in json.loads(evidence):
                    src_bms[sid].add(bmid)

    return bm_names, src_bms


def _load_manifest(root: Path) -> tuple[bool, dict[str, dict[str, Any]]]:
    files = sorted(glob.glob(str(root / "data" / "archive" / "objects" / "*.jsonl")))
    if not files:
        return False, {}
    rows: dict[str, dict[str, Any]] = {}
    for path in files:
        with open(path, encoding="utf-8") as handle:
            for line in handle:
                if line.strip():
                    entry = json.loads(line)
                    rows[entry["sha256"]] = entry
    return True, rows


def _load_registry(root: Path) -> tuple[bool, dict[str, list[dict[str, Any]]]]:
    path = root / "data" / "omics" / "layers" / "registry.jsonl"
    if not path.is_file():
        return False, {}
    by_obj: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    with open(path, encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                entry = json.loads(line)
                by_obj[entry["object_sha256"]].append(entry)
    return True, by_obj


def _review_artifacts(db: sqlite3.Connection, root: Path) -> dict[str, Path]:
    """Map source_id -> existing local review_artifact path when committed in the repo."""
    out: dict[str, Path] = {}
    for sid, extra_s in db.execute(
        "SELECT r.id, r.extra FROM record r WHERE r.kind = 'source' AND r.status NOT IN ('excluded', 'superseded')"
    ):
        ra = json.loads(extra_s).get("review_artifact")
        if isinstance(ra, str) and ra:
            candidate = Path(ra) if os.path.isabs(ra) else root / ra
            if candidate.is_file():
                out[sid] = candidate
    return out


def _cache_object_path(cache_dir: Path, sha256: str) -> Path:
    return cache_dir / sha256[:2] / f"{sha256}.gz"


def read_archived_bytes(layer: ArchivedLayer) -> bytes | None:
    """Read and hash-verify the layer's bytes from local disk without network calls."""
    if not layer.local_path or not layer.local_path.is_file():
        return None
    raw = layer.local_path.read_bytes()
    if layer.local_path.suffix == ".gz":
        raw = gzip.decompress(raw)
    if hashlib.sha256(raw).hexdigest() != layer.object_sha256:
        return None
    if layer.container_path:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            try:
                member = zf.read(layer.container_path)
            except KeyError:
                return None
            return member
    return raw


def resolve_benchmark_files(
    db: sqlite3.Connection,
    root: Path,
    kind: str,
    cache_dir: Path | None = None,
) -> ArchiveResolution:
    """Resolve archived files of `kind` per benchmark from manifest, registry and local cache."""
    manifest_present, manifest = _load_manifest(root)
    registry_present, registry = _load_registry(root)
    resolved_cache = cache_dir or Path(os.environ.get("ARCHIVE_CACHE") or root / "data" / "archive" / "cache")
    cache_present = resolved_cache.is_dir()

    if not manifest_present or not registry_present:
        missing = []
        if not manifest_present:
            missing.append("data/archive/objects/*.jsonl")
        if not registry_present:
            missing.append("data/omics/layers/registry.jsonl")
        return ArchiveResolution(
            kind=kind,
            manifest_present=manifest_present,
            registry_present=registry_present,
            cache_present=cache_present,
            missing_reason=f"missing {', '.join(missing)}",
        )

    bm_names, src_bms = _benchmark_map(db)
    review_files = _review_artifacts(db, root)
    by_bm: dict[str, list[ArchivedLayer]] = collections.defaultdict(list)
    seen_keys: set[tuple[str, str, str | None]] = set()

    for obj_sha, m in manifest.items():
        if m.get("archive_tier") == "t5-no-store":
            continue
        source_ids = list(m.get("source_ids") or [])
        origin = str(m.get("origin") or "")
        media_type = str(m.get("media_type") or "")
        regs = registry.get(obj_sha, [])
        candidates: list[dict[str, Any]] = regs if regs else [
            {
                "layer_sha256": obj_sha,
                "object_sha256": obj_sha,
                "container_path": None,
                "normaliser": "raw",
                "media_type": media_type,
                "source_ids": source_ids,
            }
        ]
        for reg in candidates:
            cpath = reg.get("container_path")
            reg_mt = str(reg.get("media_type") or media_type)
            reg_sids = list(reg.get("source_ids") or source_ids)
            if not _matches_kind(kind, origin, cpath, reg_sids, reg_mt):
                continue
            bms = sorted({(bm, sid) for sid in reg_sids for bm in src_bms.get(sid, ())})
            if not bms:
                continue
            cached = _cache_object_path(resolved_cache, obj_sha)
            for bm_id, sid in bms:
                dedup = (bm_id, obj_sha, cpath)
                if dedup in seen_keys:
                    continue
                seen_keys.add(dedup)
                local_source = None
                local_path = None
                if cached.is_file():
                    local_source = "archive-cache"
                    local_path = cached
                elif cpath is None and sid in review_files:
                    local_source = "review-artifact"
                    local_path = review_files[sid]
                by_bm[bm_id].append(
                    ArchivedLayer(
                        benchmark_id=bm_id,
                        benchmark_name=bm_names.get(bm_id, bm_id),
                        source_id=sid,
                        object_sha256=obj_sha,
                        layer_sha256=str(reg.get("layer_sha256") or obj_sha),
                        container_path=cpath,
                        origin=origin,
                        media_type=reg_mt,
                        visibility=str(m.get("visibility") or "restricted"),
                        normaliser=str(reg.get("normaliser") or ""),
                        available_locally=local_path is not None,
                        local_source=local_source,
                        local_path=local_path,
                    )
                )

    return ArchiveResolution(
        kind=kind,
        manifest_present=manifest_present,
        registry_present=registry_present,
        cache_present=cache_present,
        by_benchmark={k: v for k, v in sorted(by_bm.items())},
    )

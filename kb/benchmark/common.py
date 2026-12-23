"""The paper list, a snapshot of the record store, and archived bytes from the object cache or the
public release mirror. Kept from the removed intake benchmark for kb/gold, kb/works and kb/experiments."""
from __future__ import annotations

import collections
import glob
import gzip
import hashlib
import json
import os
import re
import urllib.parse
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]

PAPERS_PATH = Path(__file__).resolve().parent / "papers.jsonl"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def cache_root(root: Path = REPO_ROOT) -> Path:
    env_cache = os.environ.get("ARCHIVE_CACHE")
    if env_cache:
        return Path(env_cache)
    return root / "data/archive/cache"


def cached_object_path(archive_key: str, root: Path = REPO_ROOT) -> Path:
    if not re.fullmatch(r"[0-9a-f]{64}", archive_key):
        raise ValueError(f"Invalid archive SHA-256 key: {archive_key}")
    return cache_root(root) / archive_key[:2] / f"{archive_key}.gz"


def read_archive_bytes(archive_key: str, root: Path = REPO_ROOT) -> bytes | None:
    path = cached_object_path(archive_key, root)
    if not path.exists():
        return None
    raw = gzip.decompress(path.read_bytes())
    digest = sha256_bytes(raw)
    if digest != archive_key:
        raise ValueError(f"Archive object {path} SHA-256 mismatch: expected {archive_key}, got {digest}")
    return raw


def fetch_public_release_object(archive_key: str, root: Path = REPO_ROOT, timeout: int = 30) -> bool:
    """Download a public release asset into the local archive cache and verify SHA-256."""
    if read_archive_bytes(archive_key, root) is not None:
        return True
    url = (
        "https://github.com/rewire-bio/rewire-benchmark-data/releases/download/"
        f"archive/objects-{archive_key[0]}/{archive_key}.gz"
    )
    req = urllib.request.Request(url, headers={"User-Agent": "rewire-benchmark-data/1.0"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            gz_bytes = resp.read()
    except Exception:
        return False
    try:
        raw = gzip.decompress(gz_bytes)
    except Exception:
        return False
    if sha256_bytes(raw) != archive_key:
        return False
    dest = cached_object_path(archive_key, root)
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(f".{os.getpid()}.tmp")
    tmp.write_bytes(gzip.compress(raw, compresslevel=9))
    tmp.replace(dest)
    return True


def load_archive_index(root: Path = REPO_ROOT) -> tuple[dict[str, dict[str, Any]], dict[str, list[dict[str, Any]]]]:
    by_sha: dict[str, dict[str, Any]] = {}
    by_source: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
    for path in sorted((root / "data/archive/objects").glob("*.jsonl")):
        for line in path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            obj = json.loads(line)
            sha = obj.get("sha256")
            if sha:
                by_sha[sha] = obj
                for sid in obj.get("source_ids") or []:
                    by_source[sid].append(obj)
    return by_sha, by_source


@dataclass
class StoreSnapshot:
    records_by_id: dict[str, dict[str, Any]]
    sources_by_id: dict[str, dict[str, Any]]
    results_by_id: dict[str, dict[str, Any]]
    evals_by_id: dict[str, dict[str, Any]]
    systems_by_id: dict[str, dict[str, Any]]
    datasets_by_id: dict[str, dict[str, Any]]
    claims_by_id: dict[str, dict[str, Any]]
    results_by_source: dict[str, list[dict[str, Any]]]
    source_ids_by_doi: dict[str, set[str]]

    @classmethod
    def load(cls, root: Path = REPO_ROOT) -> "StoreSnapshot":
        records_by_id: dict[str, dict[str, Any]] = {}
        sources_by_id: dict[str, dict[str, Any]] = {}
        results_by_id: dict[str, dict[str, Any]] = {}
        evals_by_id: dict[str, dict[str, Any]] = {}
        systems_by_id: dict[str, dict[str, Any]] = {}
        datasets_by_id: dict[str, dict[str, Any]] = {}
        claims_by_id: dict[str, dict[str, Any]] = {}
        results_by_source: dict[str, list[dict[str, Any]]] = collections.defaultdict(list)
        source_ids_by_doi: dict[str, set[str]] = collections.defaultdict(set)

        files = sorted(glob.glob(str(root / "data/entities/*.jsonl"))) + sorted(
            glob.glob(str(root / "data/evidence/*/*.jsonl"))
        )
        for path in files:
            with open(path, encoding="utf-8") as fh:
                for line in fh:
                    if not line.strip():
                        continue
                    rec = json.loads(line)
                    rid = rec["id"]
                    kind = rec["kind"]
                    records_by_id[rid] = rec
                    if kind == "source":
                        sources_by_id[rid] = rec
                        doi = ((rec.get("attributes") or {}).get("doi") or "").strip().lower()
                        if doi:
                            source_ids_by_doi[doi].add(rid)
                    elif kind == "result":
                        results_by_id[rid] = rec
                        for sid in rec.get("source_ids") or []:
                            results_by_source[sid].append(rec)
                    elif kind == "evaluation":
                        evals_by_id[rid] = rec
                    elif kind == "claim":
                        claims_by_id[rid] = rec
                    elif kind in ("configuration", "model", "method", "pipeline", "service", "baseline"):
                        systems_by_id[rid] = rec
                    elif kind in ("dataset", "dataset_subset"):
                        datasets_by_id[rid] = rec

        return cls(
            records_by_id=records_by_id,
            sources_by_id=sources_by_id,
            results_by_id=results_by_id,
            evals_by_id=evals_by_id,
            systems_by_id=systems_by_id,
            datasets_by_id=datasets_by_id,
            claims_by_id=claims_by_id,
            results_by_source=results_by_source,
            source_ids_by_doi=source_ids_by_doi,
        )

    def study_companion_sources(self, source_ids: set[str]) -> set[str]:
        out = set(source_ids)
        for sid in list(source_ids):
            src = self.sources_by_id.get(sid)
            if not src:
                continue
            doi = ((src.get("attributes") or {}).get("doi") or "").strip().lower()
            if doi:
                out.update(self.source_ids_by_doi.get(doi, set()))
        return out



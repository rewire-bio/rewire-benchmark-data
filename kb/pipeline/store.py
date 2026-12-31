"""Where stage outputs live: `<root>/derived/<folder>/<version>/`, the same layout locally and in the bucket.

Each version folder holds:

    _version.json       what made this version: stage, code files with their sha256, settings,
                        output contract, git commit, created_at. Written once, never changed.
    _index.jsonl        one line per envelope written (work_id, file, sha256, status, created_at),
                        appended to, never rewritten.
    <paper>.json        one envelope per paper (contracts.Envelope)

A run can pull a version folder from the bucket, add to it and push it back.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any

from kb.pipeline.contracts import Envelope, RunReport

VERSION_FILE = "_version.json"
INDEX_FILE = "_index.jsonl"


def legacy_slug(work_id: str) -> str:
    """The file name kb/extractor/run.py gives a paper. Lossy: two ids can share it."""
    return re.sub(r"[^A-Za-z0-9._-]+", "_", work_id)


def slug(work_id: str) -> str:
    """A file name for a paper that no other work id shares.

    The id itself when it is already a safe name; otherwise the lossy name plus the first 8 hex of
    the sha256 of the id, so `doi:10.1/a_b` and `doi:10.1/a/b` stay apart.
    """
    name = legacy_slug(work_id)
    if name == work_id:
        return name
    return f"{name}-{hashlib.sha256(work_id.encode()).hexdigest()[:8]}"


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self._index_lock = threading.Lock()

    def folder(self, folder: str, version: str) -> Path:
        return self.root / "derived" / folder / version

    def path(self, folder: str, version: str, work_id: str) -> Path:
        return self.folder(folder, version) / f"{slug(work_id)}.json"

    def legacy_path(self, folder: str, version: str, work_id: str) -> Path:
        return self.folder(folder, version) / f"{legacy_slug(work_id)}.json"

    def read(self, folder: str, version: str, work_id: str) -> Envelope | None:
        path = self.path(folder, version, work_id)
        if not path.is_file():
            return None
        return Envelope.model_validate_json(path.read_text())

    def newest(self, folder: str, work_id: str) -> Envelope | None:
        """The most recently made output of a stage for a work that ended ok, whatever its version."""
        found: list[Envelope] = []
        base = self.root / "derived" / folder
        for path in sorted(base.glob(f"*/{slug(work_id)}.json")) if base.is_dir() else []:
            try:
                env = Envelope.model_validate_json(path.read_text())
            except ValueError:
                continue  # a file of another shape, or one cut short
            if env.status == "ok":
                found.append(env)
        return max(found, key=lambda e: e.created_at, default=None)

    def describe(self, folder: str, version: str, info: dict[str, Any]) -> Path:
        """Write the version folder's _version.json, once."""
        path = self.folder(folder, version) / VERSION_FILE
        if not path.is_file():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(info, indent=1, sort_keys=True) + "\n")
        return path

    def write(self, folder: str, env: Envelope) -> Path:
        path = self.path(folder, env.version, env.work_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        data = (env.model_dump_json() + "\n").encode()
        tmp = path.with_suffix(".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        row = {
            "work_id": env.work_id,
            "file": path.name,
            "sha256": hashlib.sha256(data).hexdigest(),
            "status": env.status,
            "created_at": env.created_at,
        }
        line = (json.dumps(row, sort_keys=True) + "\n").encode()
        with self._index_lock:
            fd = os.open(path.parent / INDEX_FILE, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            try:
                os.write(fd, line)
            finally:
                os.close(fd)
        return path

    def beside(self, folder: str, version: str, work_id: str, name: str) -> Path:
        """Where a file beside an envelope is kept: `<derived file name>.<name>` (rule P15)."""
        return self.folder(folder, version) / f"{slug(work_id)}.{name}"

    def write_beside(self, folder: str, version: str, work_id: str, name: str, data: bytes) -> Path:
        path = self.beside(folder, version, work_id, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_bytes(data)
        tmp.replace(path)
        return path

    def reindex(self, folder: str) -> tuple[int, list[str]]:
        """Write each version folder's index again from the outputs in it. For a folder filled from
        several machines, each of which kept its own index of what it wrote. Returns how many
        outputs were listed and the versions left alone because their files are gzipped."""
        listed, left = 0, []
        for version in sorted(p for p in (self.root / "derived" / folder).glob("*") if p.is_dir()):
            if any(version.glob("*.gz")):
                left.append(version.name)
                continue
            rows = []
            for path in sorted(version.glob("*.json")):
                if path.name.startswith("_"):
                    continue
                data = path.read_bytes()
                env = Envelope.model_validate_json(data)
                rows.append(
                    {
                        "work_id": env.work_id,
                        "file": path.name,
                        "sha256": hashlib.sha256(data).hexdigest(),
                        "status": env.status,
                        "created_at": env.created_at,
                    }
                )
            rows.sort(key=lambda r: (r["created_at"], r["work_id"]))
            with self._index_lock:
                tmp = version / (INDEX_FILE + ".tmp")
                tmp.write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in rows))
                tmp.replace(version / INDEX_FILE)
            listed += len(rows)
        return listed, left

    def write_report(self, report: RunReport) -> Path:
        path = self.root / "derived" / "runs" / f"{report.run_id}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(report.model_dump(), indent=1) + "\n")
        return path

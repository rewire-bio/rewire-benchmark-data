"""Move copies of source files out of the batch folders in data/omics, into the R2 archive.

Batch folders kept copies of the papers, supplements and repository files each extraction read.
The archive in R2 now keeps source bytes (docs/design/paper-archive.md): the flat store holds each
file as `<sha256>.gz`, keyed by the SHA-256 of its original bytes, and the archive build files
every flat object into a work. So a copy in git is a second copy that every clone pays for.

    python -m kb.format evict plan   [--root .] --out plan.jsonl
    python -m kb.format evict stage  [--root .] --plan plan.jsonl --objects <dir>
    python -m kb.format evict apply  [--root .] --plan plan.jsonl --present present.txt
    python -m kb.format evict restore [--root .] --objects <dir of <sha256>.gz> [path ...]

`plan` lists every file under data/omics whose bytes the archive index lists, and the binary copies (PDF, gzip, zip, spreadsheets, Word files, notebooks) under
`artifacts/` and `sources/` folders and the gzipped papers under `reviewed/`, leaving out files a
test reads and files a source record names in `review_artifact`. Each line has the archive key and
the digest of the bytes as committed, which review receipts (`review.json`) recorded.
The workflow `.github/workflows/omics-evict.yml` uploads any planned file the bucket lacks and
writes the keys it found to `present.txt`. `apply` then deletes only files whose key is present,
and records each in `data/omics/archived-copies.jsonl`. `restore` puts files back from objects
fetched from the bucket, checking both digests.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import re
import subprocess
from collections.abc import Iterable
from pathlib import Path

MANIFEST = Path("data/omics/archived-copies.jsonl")
BINARY = (".pdf", ".gz", ".zip", ".xlsx", ".xlsm", ".xls", ".docx", ".ipynb", ".tar")
# Tests that read committed files by path; their files stay.
TEST_GLOBS = ("tests/*.test.ts", "shared/**/*.test.ts", "kb/**/test_*.py")
OMICS_PATH = re.compile(r"data/omics/[^\"'\s)]+")


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def candidate(path: str) -> bool:
    """A source copy by its place and type."""
    if not path.endswith(BINARY):
        return False
    parts = path.split("/")
    return "artifacts" in parts or "sources" in parts or (len(parts) > 2 and parts[2] == "reviewed")


def kept(root: Path) -> set[str]:
    """Paths a test or a source record reads, which must stay in git."""
    keep: set[str] = set()
    for pattern in TEST_GLOBS:
        for test in root.glob(pattern):
            keep.update(OMICS_PATH.findall(test.read_text(encoding="utf-8", errors="ignore")))
    sources = root / "data" / "entities" / "sources.jsonl"
    if sources.is_file():
        for line in sources.read_text(encoding="utf-8").splitlines():
            if line.strip():
                artifact = json.loads(line).get("attributes", {}).get("review_artifact")
                if isinstance(artifact, str):
                    keep.add(artifact)
    return keep


def archived_keys(root: Path) -> set[str]:
    """SHA-256 keys the archive index in git lists (data/archive/objects/*.jsonl)."""
    keys: set[str] = set()
    for path in (root / "data" / "archive" / "objects").glob("*.jsonl"):
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                keys.add(json.loads(line)["sha256"])
    return keys


def entry(root: Path, path: str, archived: set[str]) -> dict:
    """The plan line of one file: the archive key is the digest of the original bytes."""
    stored = (root / path).read_bytes()
    stored_sha = sha256(stored)
    gzipped = False
    key = stored_sha
    if path.endswith(".gz") and stored_sha not in archived:
        try:
            original = gzip.decompress(stored)
        except (OSError, EOFError):
            original = None
        if original is not None:
            key, gzipped = sha256(original), True
    return {
        "path": path,
        "sha256": key,
        "stored_sha256": stored_sha,
        "bytes": len(stored),
        "gzip": gzipped,
        "in_index": key in archived,
    }


def tracked(root: Path) -> list[str]:
    out = subprocess.run(
        ["git", "ls-files", "-z", "data/omics"], cwd=root, check=True, capture_output=True
    ).stdout.decode()
    return sorted(p for p in out.split("\0") if p)


def plan(root: Path, paths: Iterable[str] | None = None) -> list[dict]:
    keep = kept(root)
    archived = archived_keys(root)
    lines = []
    for path in sorted(tracked(root) if paths is None else paths):
        if path in keep or not (root / path).is_file():
            continue
        line = entry(root, path, archived)
        if candidate(path) or line["in_index"]:
            lines.append(line)
    return lines


def apply(root: Path, lines: list[dict], present: set[str]) -> tuple[list[dict], list[dict]]:
    """Delete the planned files whose key the bucket holds, and add them to the manifest.

    Returns (moved, left). A file whose bytes changed since the plan is left in place.
    """
    manifest_path = root / MANIFEST
    manifest = {}
    if manifest_path.is_file():
        for line in manifest_path.read_text(encoding="utf-8").splitlines():
            if line.strip():
                row = json.loads(line)
                manifest[row["path"]] = row
    moved, left = [], []
    for line in lines:
        target = root / line["path"]
        if line["sha256"] not in present or not target.is_file() or sha256(target.read_bytes()) != line["stored_sha256"]:
            left.append(line)
            continue
        target.unlink()
        row = {k: line[k] for k in ("path", "sha256", "stored_sha256", "bytes", "gzip")}
        manifest[line["path"]] = row
        moved.append(row)
    if moved:
        manifest_path.parent.mkdir(parents=True, exist_ok=True)
        manifest_path.write_text(
            "".join(json.dumps(manifest[p], sort_keys=True) + "\n" for p in sorted(manifest)), encoding="utf-8"
        )
    return moved, left


def stage(root: Path, lines: list[dict], out: Path) -> list[Path]:
    """Write each planned file as the flat store keeps it, `<out>/<sha256>.gz` (gzip of the original)."""
    out.mkdir(parents=True, exist_ok=True)
    written = []
    for line in lines:
        stored = (root / line["path"]).read_bytes()
        data = stored if line["gzip"] else gzip.compress(stored, mtime=0)
        target = out / f"{line['sha256']}.gz"
        target.write_bytes(data)
        written.append(target)
    return written


def restore(root: Path, objects: Path, paths: Iterable[str] = ()) -> list[str]:
    """Put archived copies back from `<sha256>.gz` objects. Returns the paths written.

    A file committed as gzip is written back as gzip of the original bytes; its bytes can differ
    from the committed ones (gzip headers), so only the original digest is checked for it.
    """
    wanted = set(paths)
    written = []
    for line in (root / MANIFEST).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        row = json.loads(line)
        if wanted and row["path"] not in wanted:
            continue
        original = gzip.decompress((objects / f"{row['sha256']}.gz").read_bytes())
        if sha256(original) != row["sha256"]:
            raise ValueError(f"{row['path']}: object {row['sha256']} does not hash to its key")
        data = gzip.compress(original, mtime=0) if row["gzip"] else original
        if not row["gzip"] and sha256(data) != row["stored_sha256"]:
            raise ValueError(f"{row['path']}: restored bytes differ from the committed ones")
        target = root / row["path"]
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        written.append(row["path"])
    return written

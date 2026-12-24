"""Where the papers come from: the bucket's index, or the works list built in this repository.

The bucket is the one source the database is derived from. Its `index/` (kb/archive/migrate.py)
lists every archived work (`works.jsonl`) and every file with its place in the archive
(`files.jsonl`), including papers the archival agent added that this repository has no source record
for yet. `from_index` turns those two files into the pipeline's `Work` contract.

`data/archive/works.jsonl` (kb/works/build.py) is the older list, built from this repository's
source records; it carries source record ids, which the record writer cites. A run may use either.

Objects are read by sha256: first from a folder of downloaded archive files (`<dir>/<sha256>`,
filled by the workflow from the paths in `files.jsonl`), then from the object cache.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path

from kb.pipeline import legacy
from kb.pipeline.contracts import Work
from kb.pipeline.stage import ROOT, sha256

WORKS = ROOT / "data/archive/works.jsonl"


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def from_index(index: Path, known: list[Work] | None = None) -> list[Work]:
    """Works from the bucket index: works.jsonl joined with files.jsonl by work id.

    The index does not carry source record ids; a file this repository also lists (`known`, by
    sha256) takes its source ids from there, so the record writer can cite them. So does each
    member of a packed file the archive withdrew (`withdrawn.jsonl`), from the packed file.

    The archive version (`head`, `metadata`) is left out: a stage reruns when its input changes, and
    a new version that only rewrites the metadata changes nothing a stage reads.

    A file marked `second_copy` is left out when the work holds another file of its role (rule A39):
    it is the same full text from a second place, and read as well each of its tables would be
    stored twice. Left out here and not in a stage, the work a stage is given is the one it was
    given before the copy arrived, and its stored outputs stand. So is a file of role `preprint`:
    an earlier version of the paper held beside the article, whose tables are the article's again
    with other numbers.
    """
    sources = {f.sha256: f.source_ids for w in known or [] for f in w.files if f.source_ids}
    # A packed file the archive withdrew was what the source record cited; its members stand for it.
    # Without this a deposit that was one zip has no file with a source id, and nothing can be written.
    for packed, members in moved(index).items():
        for member in members.values():
            if packed in sources:
                sources.setdefault(member, sources[packed])
    files: dict[str, list[dict]] = {}
    for f in read_jsonl(index / "files.jsonl"):
        row = {k: v for k, v in f.items() if k != "work_id"}
        files.setdefault(f["work_id"], []).append({**row, "source_ids": sources.get(f["sha256"], [])})
    for work_id, rows in files.items():
        first = {r["role"] for r in rows if not r.get("second_copy")}
        rows = [r for r in rows if r["role"] != "preprint"]
        files[work_id] = [r for r in rows if not (r.get("second_copy") and r["role"] in first)]
    out = []
    for w in read_jsonl(index / "works.jsonl"):
        out.append(
            Work.model_validate(
                {
                    **{k: v for k, v in w.items() if k not in ("files", "head", "metadata")},
                    "title": w.get("title") or "",
                    "files": files.get(w["work_id"], []),
                }
            )
        )
    return out


def moved(index: Path) -> dict[str, dict[str, str]]:
    """For each packed file the archive withdrew: the sha256 of each member by its path. An address
    that names the packed file is followed with it (`kb.pipeline.structure.read.current`)."""
    path = index / "withdrawn.jsonl"
    rows = read_jsonl(path) if path.is_file() else []
    out: dict[str, dict[str, str]] = {}
    for row in rows:
        out.setdefault(row["sha256"], {}).update(row.get("members") or {})
    return {sha: members for sha, members in out.items() if members}


def from_repository(path: Path = WORKS) -> list[Work]:
    """Works from data/archive/works.jsonl, built first when it is the default and missing."""
    if not path.is_file():
        if path != WORKS:
            raise SystemExit(f"{path} does not exist")
        build = legacy.file("works/build.py", "kb_works_build")
        text, _ = build.render(ROOT)
        path.write_text(text)
    return [Work.model_validate(r) for r in read_jsonl(path)]


def object_reader(folder: Path | None, fallback: Callable[[str], bytes | None]) -> Callable[[str], bytes | None]:
    """Read an object by sha256 from `folder/<sha256>` (checked against its hash), else from `fallback`."""

    def read(sha: str) -> bytes | None:
        if folder is not None:
            path = folder / sha
            if path.is_file():
                data = path.read_bytes()
                if sha256(data) != sha:
                    raise ValueError(f"{path} does not match its sha256")
                return data
        return fallback(sha)

    return read

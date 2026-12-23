#!/usr/bin/env python3
"""Rebuild the dev papers' source folders and pre-pass from pinned hashes.

dev-sources.json lists, for each dev paper, every source object by sha256 with the path it has in
the folder. Objects come from the public release mirror (kb/benchmark/common.py) and are verified
against their hash. The pre-pass is kb/gold/grid.py; its grid hash must equal the pinned one, so an
experiment cannot run on sources or a parser that differ from the ones the gold was made with.

    python kb/experiments/sources.py --out <dir>     # writes <dir>/folders/<paper> and <dir>/prepass/<paper>
"""
from __future__ import annotations

import argparse
import io
import json
import sys
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
for p in (HERE.parent / "benchmark", HERE.parent / "gold"):
    if str(p) not in sys.path:  # pragma: no cover - depends on what was imported before
        sys.path.insert(0, str(p))

PINNED = HERE / "dev-sources.json"


def write_object(folder: Path, entry: dict, raw: bytes) -> list[str]:
    """Writes one object. Returns the member paths of an unpacked zip, else an empty list."""
    if not entry.get("unpacked_from_zip"):
        dest = folder / entry["path"]
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(raw)
        return []
    base = (folder / entry["path"]).resolve()
    members = []
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        for m in zf.infolist():
            dest = (base / m.filename).resolve()
            if m.is_dir() or m.filename.startswith("__MACOSX") or not dest.is_relative_to(base):
                continue
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(zf.read(m))
            members.append(entry["path"] + m.filename)
    return members


def build_folder(folder: Path, paper: dict, read_object) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for entry in paper["files"]:
        raw = read_object(entry["sha256"])
        if raw is None:
            raise SystemExit(f"source object {entry['sha256']} is not on the release mirror")
        members = write_object(folder, entry, raw)
        files.append({**entry, "members": members} if entry.get("unpacked_from_zip") else dict(entry))
    (folder / "manifest.json").write_text(json.dumps({"doi": paper["doi"], "files": files}, indent=1))


def build_prepass(folder: Path, out: Path, paper: dict) -> None:
    import grid
    summary, rows = grid.run(folder, paper["paper_key"])
    if summary["grid_sha256"] != paper["grid_sha256"]:
        raise SystemExit(f"{folder.name}: grid hash {summary['grid_sha256']} differs from the pinned {paper['grid_sha256']}")
    out.mkdir(parents=True, exist_ok=True)
    (out / "prepass.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n")
    with (out / "grid.jsonl").open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n")


def release_object(sha: str) -> bytes | None:
    import common
    common.fetch_public_release_object(sha)
    return common.read_archive_bytes(sha)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", required=True, type=Path)
    ap.add_argument("--paper", action="append", help="paper id; default all")
    args = ap.parse_args(argv)
    pinned = json.loads(PINNED.read_text())
    for paper_id in args.paper or sorted(pinned):
        folder = args.out / "folders" / paper_id
        build_folder(folder, pinned[paper_id], release_object)
        build_prepass(folder, args.out / "prepass" / paper_id, pinned[paper_id])
        print(paper_id, len(pinned[paper_id]["files"]), "files")
    return 0


if __name__ == "__main__":
    sys.exit(main())

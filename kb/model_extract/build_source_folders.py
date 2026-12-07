#!/usr/bin/env python3
"""Build the source folder for each paper: the boundary between collection and extraction.

Stands in for a perfect collection stage. For each benchmark paper it takes the paper's source
record and its companion sources (same DOI, or linked by companion_of), lists every archived
object of those sources, and copies each object available in the local archive cache into
<out>/<folder id>/, unpacking zip archives. The folder id is a hash of the paper's source_id
(harness_common.folder_id), and files keep the names they had at their origin, so no store
identifier reaches the extractor. It writes manifest.json with each file's path, role, SHA-256,
media type and origin, any GitHub repository the main article names (as a reference only, never
fetched), and the archived objects that could not be read here. The map from folder id to
source_id is written next to the output folder, never inside it.

Only source and archive metadata are read from the store. No result, evaluation or gold record
is read.

Usage:
    python kb/model_extract/build_source_folders.py --out <dir> [--set dev] [--paper sid ...]
"""
from __future__ import annotations

import argparse
import collections
import io
import json
import re
import shutil
import sys
import zipfile
from pathlib import Path

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from model_extract.harness_common import folder_id  # noqa: E402
from common import (  # noqa: E402
    PAPERS_PATH,
    REPO_ROOT,
    StoreSnapshot,
    cached_object_path,
    extension_for_object,
    fetch_public_release_object,
    load_archive_index,
    load_selected_papers,
    read_archive_bytes,
)

GITHUB_RE = re.compile(r"github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)")


def role_of(origin: str, media_type: str) -> str:
    o = (origin or "").lower().split("?", 1)[0]
    if "/content/pdf/" in o or o.endswith("_reference.pdf") or "fulltextxml" in o or "/articles/pmc" in o:
        return "main article"
    if "zenodo.org" in o or "github" in o or "figshare" in o:
        return "repository archive"
    if re.search(r"source[_ -]?data|sourcedata", o):
        return "source data"
    if re.search(r"supplementaryfiles|moesm|/esm/|additional[-_ ]file|/dc1/|media-\d|supplement", o):
        return "supplement"
    return "main article"


def _slug(text: str, n: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")
    return s[:n] or "file"


def companion_sources(snapshot: StoreSnapshot, sid: str) -> list[str]:
    linked: dict[str, set[str]] = collections.defaultdict(set)
    for other, src in snapshot.sources_by_id.items():
        for link in src.get("links") or []:
            if link.get("relation") == "companion_of":
                linked[link["target_id"]].add(other)
                linked[other].add(link["target_id"])
    return sorted(snapshot.study_companion_sources({sid}) | linked.get(sid, set()))


def build(out_root: Path, papers: list[dict], fetch_release: bool) -> list[dict]:
    snapshot = StoreSnapshot.load(REPO_ROOT)
    _by_sha, by_source = load_archive_index(REPO_ROOT)
    summary = []
    for p in papers:
        sid = p["source_id"]
        d = out_root / folder_id(sid)
        shutil.rmtree(d, ignore_errors=True)
        d.mkdir(parents=True)
        files, unavailable, names = [], [], set()
        sources = companion_sources(snapshot, sid)
        objs = {}
        for s in sources:
            for o in by_source.get(s, []):
                objs.setdefault(o["sha256"], (o, s))
        for sha, (o, s) in sorted(objs.items(), key=lambda kv: kv[1][1]):
            if not cached_object_path(sha).exists() and fetch_release and "github-release" in (o.get("mirrors") or []):
                fetch_public_release_object(sha, REPO_ROOT)
            if not cached_object_path(sha).exists():
                unavailable.append({"sha256": sha, "media_type": o.get("media_type"), "origin": o.get("origin"),
                                    "reason": "archived, but not in the local cache and not on the public release mirror"})
                continue
            raw = read_archive_bytes(sha, REPO_ROOT)
            ext = extension_for_object(o, raw)
            base = _slug(Path((o.get("origin") or "").split("?")[0]).name or sha[:12])
            base = re.sub(r"\.(pdf|xml|html|htm|xlsx|xls|zip|csv|tsv)$", "", base, flags=re.I)
            name = f"{base}{ext}"
            while name in names:
                name = f"{base}-{sha[:6]}{ext}"
            names.add(name)
            role = role_of(o.get("origin") or "", o.get("media_type") or "")
            entry = {"sha256": sha, "role": role, "media_type": o.get("media_type"), "origin": o.get("origin")}
            if raw[:2] == b"PK" and ext != ".xlsx":
                folder = re.sub(r"\.[^.]+$", "", name)
                members = []
                with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                    for m in zf.infolist():
                        if m.is_dir() or m.filename.startswith("__MACOSX"):
                            continue
                        dest = d / folder / m.filename
                        if not str(dest.resolve()).startswith(str((d / folder).resolve())):
                            continue
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(zf.read(m))
                        members.append(f"{folder}/{m.filename}")
                files.append({**entry, "path": f"{folder}/", "unpacked_from_zip": True, "members": members})
            else:
                (d / name).write_bytes(raw)
                files.append({**entry, "path": name})
        github = set()
        for f in files:
            if f["role"] == "main article" and not f.get("unpacked_from_zip"):
                text = (d / f["path"]).read_bytes().decode("utf-8", errors="ignore")
                for owner, repo in GITHUB_RE.findall(text):
                    github.add(f"https://github.com/{owner}/{re.sub(r'[.](git)?$', '', repo)}")
        manifest = {
            "doi": p.get("doi"),
            "files": files,
            "github_urls_named_in_article": sorted(github),
            "note": "GitHub URLs are listed for reference only. Nothing in this folder may be fetched or extended from the network.",
            "archived_but_unavailable": unavailable,
        }
        (d / "manifest.json").write_text(json.dumps(manifest, indent=1))
        summary.append({"source_id": sid, "folder": d.name, "files": len(files), "unavailable": len(unavailable), "github": len(github)})
        print(sid, len(files), "files,", len(unavailable), "unavailable,", len(github), "github URLs")
    return summary


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--set", dest="split", default="dev", choices=("dev",))
    ap.add_argument("--papers", type=Path, default=PAPERS_PATH)
    ap.add_argument("--paper", action="append")
    ap.add_argument("--fetch-release", action="store_true", help="Fetch objects missing locally from the public release mirror")
    args = ap.parse_args()
    papers = load_selected_papers(args.papers, split=args.split)
    if args.paper:
        papers = [p for p in papers if p["source_id"] in set(args.paper)]
    args.out.mkdir(parents=True, exist_ok=True)
    s = build(args.out, papers, args.fetch_release)
    ids = args.out.parent / f"{args.out.name}-ids.json"
    ids.write_text(json.dumps({r["folder"]: r["source_id"] for r in s}, indent=1))
    (args.out.parent / f"{args.out.name}-summary.json").write_text(json.dumps(s, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

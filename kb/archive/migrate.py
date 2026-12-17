#!/usr/bin/env python3
"""Build the archive (OCFL objects with RO-Crate metadata) and its index from the works.

Every work kb/works/build.py finds becomes one OCFL object under archive/, with its files named by
role and a ro-crate-metadata.json beside them. A work already in the archive gets a new version
only when its files or metadata changed; nothing already written is rewritten. The index (one line
per work, one per file, and a report) is rebuilt in full every run.

    python kb/archive/migrate.py --objects <dir of <sha256>.gz> --out <dir> \
        [--existing <copy of the bucket's archive/ inventories>] [--created 2026-12-17T16:00:00Z]

<out>/archive/ then holds only what must be uploaded (new objects, new versions, the root files on
a first run) and <out>/index/ the whole index. Upload both without --delete.
"""
from __future__ import annotations

import argparse
import collections
import datetime as dt
import gzip
import json
import re
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "kb" / "works"))
import build as works_build  # noqa: E402
import crate  # noqa: E402
import ocfl_store as ocfl  # noqa: E402

USER = {"name": "rewire-bio archive", "address": "https://github.com/rewire-bio/rewire-benchmark-data"}


def read_object(objects: Path, sha: str) -> bytes | None:
    """The original bytes of an object from a folder of <sha>.gz (flat or fanned out by two hex
    digits), checked against the key. None when it is not there."""
    for path in (objects / f"{sha}.gz", objects / sha[:2] / f"{sha}.gz", objects / sha):
        if path.is_file():
            raw = path.read_bytes()
            data = gzip.decompress(raw) if path.suffix == ".gz" else raw
            if ocfl.sha256(data) != sha:
                raise ValueError(f"{path} does not hash to its key")
            return data
    return None


SNIFF = [(b"%PDF", "application/pdf"), (b"age-encryption.org/", "application/age-encrypted"),
         (b"PK\x03\x04", "application/zip"), (b"\x1f\x8b", "application/gzip"), (b"<?xml", "application/xml"),
         (b"{", "application/json"), (b"[", "application/json")]


def sniff(data: bytes) -> str:
    head = data[:2048].lstrip()
    for magic, media in SNIFF:
        if head.startswith(magic):
            return media
    low = head[:512].lower()
    if b"<html" in low or b"<!doctype html" in low:
        return "text/html"
    try:
        data[:4096].decode("utf-8")
        return "text/plain"
    except UnicodeDecodeError:
        return "application/octet-stream"


def unindexed(objects: Path, indexed: set[str]) -> list[dict]:
    """Keys in the flat store that no work lists, with size and a media type read from the bytes."""
    keys = sorted({p.name.removesuffix(".gz") for p in objects.rglob("*.gz")})
    out = []
    for key in keys:
        if len(key) != 64 or key in indexed:
            continue
        data = read_object(objects, key)
        doi = re.search(rb"\b10\.\d{4,9}/[^\s\"'<>)\]]+", data[:200000]) if data else None
        out.append({"sha256": key, "bytes": len(data or b""), "media_type": sniff(data or b""),
                    "doi_seen": doi.group(0).decode("utf-8", "replace").rstrip(".,;") if doi else None})
    return out


def commit(root: Path) -> str:
    try:
        return subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True,
                              check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"


def migrate(works: list[dict], objects: Path, existing: Path | None, out: Path, created: str, message: str) -> dict:
    paths = {w["work_id"]: crate.object_path(w["work_id"], w["kind"]) for w in works}
    clash = [p for p, n in collections.Counter(p.lower() for p in paths.values()).items() if n > 1]
    if clash:
        raise ValueError(f"works share a folder: {clash[:5]}")
    archive, index = out / "archive", out / "index"
    first = not (existing and (existing / ocfl.ROOT_DECLARATION).is_file())
    if first:
        ocfl.init_root(archive, (HERE / "README.md").read_text())
    index.mkdir(parents=True, exist_ok=True)
    outcome = collections.Counter()
    missing: dict[str, list[str]] = {}
    work_rows, file_rows = [], []
    for w in works:
        names = crate.file_names(w["files"])
        state, absent = {}, []
        for f in w["files"]:
            data = read_object(objects, f["sha256"])
            if data is None:
                absent.append(f["sha256"])
            else:
                state[names[f["sha256"]]] = data
        if absent:
            missing[w["work_id"]] = absent
            outcome["skipped-missing-bytes"] += 1
            continue
        doc = crate.crate(w, names)
        state[crate.METADATA] = (json.dumps(doc, indent=1, ensure_ascii=False) + "\n").encode()
        previous = None
        inv_path = existing / paths[w["work_id"]] / "inventory.json" if existing else None
        if inv_path and inv_path.is_file():
            previous = json.loads(inv_path.read_text())
        plan = ocfl.plan_version(w["work_id"], state, previous, created, message, USER)
        if plan is None:
            inventory = previous
            outcome["unchanged"] += 1
        else:
            inventory, writes = plan
            ocfl.write_version(archive / paths[w["work_id"]], inventory, writes)
            outcome["new" if previous is None else "new-version"] += 1
        head = inventory["head"]
        base = f"archive/{paths[w['work_id']]}"
        licences = sorted({f.get("licence") or "" for f in w["files"]} - {""})
        work_rows.append({
            "work_id": w["work_id"], "kind": w["kind"], "title": w.get("title"), "year": w.get("year"),
            "path": base, "head": head, "metadata": f"{base}/{inventory['manifest'][ocfl.sha256(state[crate.METADATA])][0]}",
            "files": len(w["files"]), "roles": sorted({f["role"] for f in w["files"]}),
            "licences": licences, "tiers": sorted({f.get("tier") or "" for f in w["files"]} - {""}),
            "flags": w.get("flags") or [],
        })
        for f in w["files"]:
            file_rows.append({
                "sha256": f["sha256"], "work_id": w["work_id"], "name": names[f["sha256"]],
                "path": f"{base}/{inventory['manifest'][f['sha256']][0]}", "role": f["role"],
                "media_type": f["media_type"], "bytes": f["bytes"], "origin": f["origin"],
                "licence": f.get("licence"), "tier": f.get("tier"), "visibility": f.get("visibility"),
            })
    work_rows.sort(key=lambda r: r["work_id"])
    file_rows.sort(key=lambda r: (r["work_id"], r["name"]))
    (index / "works.jsonl").write_text("".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in work_rows))
    (index / "files.jsonl").write_text("".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in file_rows))
    report = {
        "built_at": created, "message": message, "first_run": first,
        "works": len(works), "indexed_works": len(work_rows), "outcome": dict(sorted(outcome.items())),
        "by_kind": dict(sorted(collections.Counter(r["kind"] for r in work_rows).items())),
        "files": len(file_rows), "distinct_files": len({r["sha256"] for r in file_rows}),
        "bytes": sum(r["bytes"] for r in {r["sha256"]: r for r in file_rows}.values()),
        "flags": dict(sorted(collections.Counter(f for r in work_rows for f in r["flags"]).items())),
        "missing_bytes": missing,
        "unindexed": unindexed(objects, {f["sha256"] for w in works for f in w["files"]}),
    }
    report["unindexed_by_type"] = dict(sorted(collections.Counter(r["media_type"] for r in report["unindexed"]).items()))
    (index / "unindexed.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in report["unindexed"]))
    (index / "report.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--objects", type=Path, required=True)
    ap.add_argument("--existing", type=Path)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--created", default=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    ap.add_argument("--message")
    ap.add_argument("--allow-missing", action="store_true", help="exit 0 even when some works' bytes are missing")
    args = ap.parse_args()
    works = works_build.build(*works_build.load(args.root))
    message = args.message or f"Built from the archive index at rewire-benchmark-data {commit(args.root)[:12]}"
    report = migrate(works, args.objects, args.existing, args.out, args.created, message)
    summary = {k: v for k, v in report.items() if k not in ("missing_bytes", "unindexed")}
    summary["works_missing_bytes"] = len(report["missing_bytes"])
    summary["unindexed"] = len(report["unindexed"])
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0 if args.allow_missing or not report["missing_bytes"] else 1


if __name__ == "__main__":
    sys.exit(main())

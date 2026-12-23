#!/usr/bin/env python3
"""File what is inside a packed file as files of its work (docs/spec/archive-and-data.md, section 4.6).

A zip, gzip or tar is stored as fetched, and what it holds is then invisible: no line of the index
names a member, and a reader has to open the packed file to learn what is there. This step opens
every packed file of a work, packed files inside it too, and files each member as a file of the same
work, with the packed file and the member's path recorded on it. The packed file stays.

Whether a file is packed is read from its bytes. Only files whose name or recorded type could be a
packed file are fetched and looked at (`suspect`); the answer is recorded on the file, so it is
looked at once. A spreadsheet or a Word file is a zip container and is not packed.

    python kb/archive/unpack.py --objects <dir> --existing <archive inventories and metadata> \
        --extras <extras.jsonl, appended to> --report <unpack.json>

Members are written to <objects>/<sha256>, where `migrate.py --objects` reads them.
"""
from __future__ import annotations

import argparse
import bz2
import gzip
import io
import json
import lzma
import mimetypes
import re
import sys
import tarfile
import zipfile
from collections.abc import Callable, Iterator
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import crate  # noqa: E402
import migrate  # noqa: E402
import ocfl_store as ocfl  # noqa: E402
import program_source  # noqa: E402

# The limits of rule A24. A packed file over any of them is left packed, and the index report says so.
MAX_MEMBERS = 5_000
MAX_MEMBER_BYTES = 200 * 1024 * 1024
MAX_TOTAL_BYTES = 2 * 1024 * 1024 * 1024
MAX_DEPTH = 5

NOT_PACKED = "none"
SUSPECT_TYPE = ("zip", "gzip", "x-tar", "compress", "octet-stream", "x-7z", "rar", "bzip", "x-xz", "zstd")
SUSPECT_NAME = re.compile(r"\.(zip|gz|tgz|tar|bz2|tbz2|xz|txz|7z|rar|zst)$", re.I)
PACKED_NAME = re.compile(r"\.(zip|gz|tgz|tar|bz2|tbz2|xz|txz)$", re.I)
# A zip that holds one of these is a document in a zip container (OOXML, OpenDocument, EPUB, Java), not a packed file.
CONTAINER = ("[Content_Types].xml", "mimetype", "META-INF/MANIFEST.MF")
JUNK = re.compile(r"(^|/)(__MACOSX/|\.DS_Store$|Thumbs\.db$|\._[^/]*$)")
REPOSITORY = re.compile(r"(^|/)(\.git/|\.github/|\.gitignore$)")
NO_READER = {"7z": "no reader for 7z", "rar": "no reader for rar", "zstd": "no reader for zstd"}
MEMBER_ROLES = ("supplement", "file", "other")
CARRIED = ("first_seen_at", "licence", "licence_evidence", "copies", "source_ids")


class Left(Exception):
    """Why a packed file is left packed."""


def suspect(file: dict, name: str) -> bool:
    """Whether a file could be packed going by its name or the type the host gave. Bytes decide."""
    media = (file.get("media_type") or "").lower()
    return bool(SUSPECT_NAME.search(name)) or any(t in media for t in SUSPECT_TYPE)


def packed_kind(data: bytes) -> str:
    """zip, gzip, tar, bzip2, xz, 7z, rar or zstd for a packed file, and "" for anything else."""
    if data[:4] == b"PK\x03\x04" and zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            return "" if any(n in CONTAINER for n in z.namelist()) else "zip"
    if data[257:262] == b"ustar":
        return "tar"
    for magic, kind in ((b"\x1f\x8b", "gzip"), (b"BZh", "bzip2"), (b"\xfd7zXZ\x00", "xz"),
                        (b"7z\xbc\xaf\x27\x1c", "7z"), (b"Rar!\x1a\x07", "rar"), (b"\x28\xb5\x2f\xfd", "zstd")):
        if data.startswith(magic):
            return kind
    return ""


class Budget:
    """Counts the members and bytes taken out of one packed file, and stops at the limits."""

    def __init__(self) -> None:
        self.members = self.bytes = 0

    def take(self, size: int) -> None:
        if size > MAX_MEMBER_BYTES:
            raise Left(f"a member is over {MAX_MEMBER_BYTES} bytes")
        self.members += 1
        self.bytes += size
        if self.members > MAX_MEMBERS:
            raise Left(f"over {MAX_MEMBERS} members")
        if self.bytes > MAX_TOTAL_BYTES:
            raise Left(f"over {MAX_TOTAL_BYTES} bytes unpacked")


def inflated(opened: io.BufferedIOBase) -> bytes:
    """What a compressed stream holds, read no further than the member limit."""
    data = opened.read(MAX_MEMBER_BYTES + 1)
    if len(data) > MAX_MEMBER_BYTES:
        raise Left(f"a member is over {MAX_MEMBER_BYTES} bytes")
    return data


def inner_name(name: str) -> str:
    """The name of the one file a gzip, bzip2 or xz holds: its own name without the last extension."""
    base = name.rsplit("/", 1)[-1]
    short = {".tgz": ".tar", ".tbz2": ".tar", ".txz": ".tar"}
    for ext, to in short.items():
        if base.lower().endswith(ext):
            return base[: -len(ext)] + to
    return re.sub(r"\.(gz|bz2|xz)$", "", base, flags=re.I) or "content"


def passed_over(path: str, size: int, skipped: list[tuple[str, str]] | None) -> bool:
    """Whether a member is not filed: operating system litter, or empty. `skipped` is told which."""
    why = "operating system litter" if JUNK.search(path) else "" if size else "empty"
    if why and skipped is not None:
        skipped.append((path, why))
    return bool(why)


def one_level(kind: str, data: bytes, name: str, budget: Budget,
              skipped: list[tuple[str, str]] | None = None) -> Iterator[tuple[str, bytes]]:
    """(member path, bytes) of each file directly inside a packed file. What is passed over is
    added to `skipped` as (path, why)."""
    if kind == "zip":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for info in sorted(z.infolist(), key=lambda i: i.filename):
                if info.is_dir() or passed_over(info.filename, info.file_size, skipped):
                    continue
                budget.take(info.file_size)
                yield info.filename, z.read(info)
    elif kind == "tar":
        with tarfile.open(fileobj=io.BytesIO(data)) as t:
            for info in sorted((i for i in t if i.isfile()), key=lambda i: i.name):
                if passed_over(info.name, info.size, skipped):
                    continue
                budget.take(info.size)
                yield info.name, t.extractfile(info).read()  # type: ignore[union-attr]
    elif kind in NO_READER:
        raise Left(NO_READER[kind])
    else:
        opener = {"gzip": lambda raw: gzip.GzipFile(fileobj=raw), "bzip2": bz2.BZ2File, "xz": lzma.LZMAFile}[kind]
        with opener(io.BytesIO(data)) as opened:
            inside = inflated(opened)
        budget.take(len(inside))
        yield inner_name(name), inside


def leaves(data: bytes, name: str, budget: Budget, depth: int = 1,
           skipped: list[tuple[str, str]] | None = None) -> Iterator[tuple[str, bytes]]:
    """(member path, bytes) of every file inside a packed file, packed members opened too. A file
    inside a packed member has the path `<member>!/<path inside it>`. A compressed tar counts as one
    packed file, so its files have plain paths."""
    kind = packed_kind(data)
    inner_skipped: list[tuple[str, str]] | None = None if skipped is None else []
    for member, inside in one_level(kind, data, name, budget, skipped):
        inner = packed_kind(inside)
        if not inner:
            yield member, inside
            continue
        if depth >= MAX_DEPTH:
            raise Left(f"packed files nested deeper than {MAX_DEPTH}")
        budget.members -= 1  # the packed member itself is not filed
        budget.bytes -= len(inside)
        flat = kind in ("gzip", "bzip2", "xz") and inner == "tar"
        for path, found in leaves(inside, member, budget, depth + 1, inner_skipped):
            yield (path if flat else f"{member}!/{path}"), found
        if skipped is not None and inner_skipped:
            skipped += [(p if flat else f"{member}!/{p}", why) for p, why in inner_skipped]
            inner_skipped.clear()


SNAPSHOT = "a snapshot fetched from a code host (rule A20)"


def members(data: bytes, name: str, origin: str | None,
            skipped: list[tuple[str, str]] | None = None) -> list[tuple[str, bytes]]:
    """Every file inside a packed file, or `Left` with the reason it stays packed."""
    if program_source.snapshot_of_a_repository(origin):
        raise Left(SNAPSHOT)
    try:
        found = list(leaves(data, name, Budget(), 1, skipped))
    except Left:
        raise
    except Exception as error:
        raise Left(f"unreadable: {type(error).__name__}") from error
    if not origin and any(REPOSITORY.search(path) for path, _ in found):
        raise Left("a repository snapshot of unknown origin (rule A20)")
    return found


def media_type(path: str, data: bytes) -> str:
    return mimetypes.guess_type(path.rsplit("!/", 1)[-1])[0] or migrate.sniff(data)


def folder_for(name: str, taken: set[str]) -> str:
    """The folder a packed file's members go in: its own name without the packed extension, kept
    clear of every name the work already uses."""
    base = name.split("/", 1)[1] if "/" in name else name
    stem = PACKED_NAME.sub("", base)
    stem = PACKED_NAME.sub("", stem) if stem.lower().endswith(".tar") else stem
    stem = stem if stem != base else f"{base}-unpacked"
    n, folder = 1, stem
    while any(t == folder.lower() or t.startswith(folder.lower() + "/") for t in taken):
        n += 1
        folder = f"{stem}-{n}"
    taken.add(folder.lower())
    return folder


def looked_at(file: dict) -> bool:
    """Whether a file's bytes have been looked at and the answer stands. A file left packed as a
    snapshot before release downloads were told apart from snapshots is looked at again."""
    again = file.get("not_unpacked") == SNAPSHOT and not program_source.snapshot_of_a_repository(file.get("origin"))
    return bool(file.get("packed_kind")) and not again


def unpack_work(work: dict, names: dict[str, str], read: Callable[[str], bytes | None],
                write: Callable[[str, bytes], None]) -> tuple[dict | None, list[dict]]:
    """Look at the files of one archived work that could be packed and have not been looked at.
    Returns the work with what was learned (None when nothing was), and one report line per packed
    file. `names` are the names its files have in the archive; members are handed to `write`."""
    held = {f["sha256"] for f in work["files"]}
    taken = {n.split("/", 1)[1].lower() if "/" in n else n.lower() for n in names.values()}
    files, added, lines, looked = [], [], [], False
    for f in sorted(work["files"], key=lambda f: names[f["sha256"]]):
        name = names[f["sha256"]]
        data = None if looked_at(f) or not suspect(f, name) else read(f["sha256"])
        if data is None:
            files.append(f)
            continue
        looked = True
        kind = packed_kind(data)
        f = {**f, "packed_kind": kind or NOT_PACKED, "not_unpacked": None}  # None: an earlier reason no longer holds
        files.append(f)
        if not kind:
            continue
        line = {"work_id": work["work_id"], "sha256": f["sha256"], "name": name, "kind": kind, "bytes": len(data)}
        try:
            found = members(data, name, f.get("origin"))
        except Left as why:
            f["not_unpacked"] = str(why)
            lines.append({**line, "not_unpacked": str(why)})
            continue
        folder, new = folder_for(name, taken), 0
        role = f["role"] if f["role"] in MEMBER_ROLES else "other"
        for path, inside in found:
            sha = ocfl.sha256(inside)
            if sha in held:
                continue
            held.add(sha)
            new += 1
            write(sha, inside)
            shown = "/".join(crate.slug(p) for p in re.split(r"!?/", path) if p not in ("", ".", ".."))
            added.append({"sha256": sha, "role": role, "media_type": media_type(path, inside), "bytes": len(inside),
                          "origin": None, "name_hint": f"{folder}/{shown}",
                          "unpacked_from": {"sha256": f["sha256"], "member": path},
                          **{k: f[k] for k in CARRIED if f.get(k) is not None}})
        lines.append({**line, "members": len(found), "filed": new})
    if not looked:
        return None, lines
    return {**work, "files": files + added}, lines


def run(archived: dict[str, dict], objects: Path) -> tuple[list[dict], list[dict]]:
    """Unpack across the archive: the works that changed, and the report lines."""
    def read(sha: str) -> bytes | None:
        return migrate.read_object(objects, sha)

    def write(sha: str, data: bytes) -> None:
        (objects / sha).write_bytes(data)

    works, lines = [], []
    for work_id in sorted(archived):
        work, said = unpack_work(archived[work_id]["work"], archived[work_id]["names"], read, write)
        works += [work] if work else []
        lines += said
    return works, lines


def suspects(archived: dict[str, dict]) -> list[tuple[str, str]]:
    """(bucket key, sha256) of every archived file that has to be fetched to be looked at."""
    out = {}
    for a in archived.values():
        for f in a["work"]["files"]:
            if not looked_at(f) and suspect(f, a["names"][f["sha256"]]):
                out[f["sha256"]] = f"archive/{a['path']}/{a['inventory']['manifest'][f['sha256']][0]}"
    return sorted((key, sha) for sha, key in out.items())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--objects", type=Path, required=True)
    ap.add_argument("--existing", type=Path, required=True)
    ap.add_argument("--extras", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True)
    args = ap.parse_args()
    works, lines = run(migrate.load_archive(args.existing), args.objects)
    with args.extras.open("a") as out:
        out.writelines(json.dumps(w, sort_keys=True, ensure_ascii=False) + "\n" for w in works)
    args.report.write_text(json.dumps(lines, indent=1, sort_keys=True) + "\n")
    left = [x for x in lines if "not_unpacked" in x]
    print(json.dumps({"packed_files": len(lines), "unpacked": len(lines) - len(left), "left_packed": len(left),
                      "members_filed": sum(x.get("filed", 0) for x in lines), "works_changed": len(works)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

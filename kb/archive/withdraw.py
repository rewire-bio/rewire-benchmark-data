#!/usr/bin/env python3
"""Withdraw files the archive should not hold (docs/spec/archive-and-data.md, section 4.8).

Two kinds of file go: a packed file once every file inside it is filed beside it, and program source
or a repository snapshot copied from a code host once the work records the commit it was read at. The
work keeps a record of each withdrawn file: its sha256, size, name, where it came from and why it
went, and for a packed file the sha256 of every member, so an address that names the packed file and
a member's path still leads to the member's bytes.

It is done in two steps, and only for the files a list Tim approved names:

    python kb/archive/withdraw.py plan --existing <inventories and metadata> --objects <dir> \
        [--approved <list>] --extras <extras.jsonl, appended to> --report <withdraw.json> --date <day>

checks every candidate (a packed file is opened again and each member's sha256 compared with a file
the work holds) and prints the list. With `--approved`, a `work id <tab> sha256` list, each approved
candidate that passed is recorded as withdrawn on its work, and the build that follows writes a
version without it. Nothing is deleted by that: the bytes stay in the earlier version.

    python kb/archive/withdraw.py purge --root <complete copy of archive/> --out <dir> --date <day>

then removes the bytes. For each object whose head metadata records a withdrawn file that an earlier
version still holds, it checks the copy again from the bytes, keeps every inventory as it was under
the object's `logs/withdrawal-<day>/` (`root.inventory.json`, `v1.inventory.json`, ...), and rewrites the inventories without the file. `--root` is
changed in place, so it can be validated before anything is uploaded; `--out` gets the files to
upload (`stage2/`, then `stage3/`) and `delete.txt`, the bucket keys to delete after them.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import crate  # noqa: E402
import migrate  # noqa: E402
import ocfl_store as ocfl  # noqa: E402
import program_source  # noqa: E402
import unpack  # noqa: E402

UNPACKED = "unpacked"
SOURCE = "code-host-source"
SNAPSHOT = "code-host-snapshot"
COMMIT = re.compile(r"\b[0-9a-f]{40}\b")
KEPT = ("sha256", "bytes", "media_type", "role", "origin", "first_seen_at", "source_ids", "licence", "packed_kind")


def reason_for(file: dict) -> str | None:
    """Why a file of a work is a candidate, or None when it stays."""
    origin = file.get("origin")
    if program_source.copied_from_a_code_host(origin):
        return SOURCE
    if file.get("packed_kind") not in (None, unpack.NOT_PACKED):
        if program_source.snapshot_of_a_repository(origin):
            return SNAPSHOT
        return None if file.get("not_unpacked") else UNPACKED
    return None


def candidates(archived: dict[str, dict]) -> list[dict]:
    """Every file the archive holds that could be withdrawn: the work, the file and why."""
    out = []
    for work_id in sorted(archived):
        a = archived[work_id]
        for f in sorted(a["work"]["files"], key=lambda f: a["names"][f["sha256"]]):
            reason = reason_for(f)
            if reason:
                out.append({"work_id": work_id, "file": f, "name": a["names"][f["sha256"]], "reason": reason})
    return out


def wanted(archived: dict[str, dict]) -> list[tuple[str, str]]:
    """(bucket key, sha256) of the packed files a plan has to open."""
    out = {}
    for c in candidates(archived):
        if c["reason"] == UNPACKED:
            a, sha = archived[c["work_id"]], c["file"]["sha256"]
            out[sha] = f"archive/{a['path']}/{a['inventory']['manifest'][sha][0]}"
    return sorted((key, sha) for sha, key in out.items())


def commit_of(work: dict, file: dict) -> str | None:
    """The commit a file copied from a code host was read at: in its address, or in the version of a
    source record of the work that the file belongs to."""
    found = COMMIT.search(file.get("origin") or "")
    if found:
        return found.group(0)
    for record in work.get("versions") or []:
        if record.get("source_id") in (file.get("source_ids") or []):
            found = COMMIT.search(f"{record.get('version') or ''} {record.get('url') or ''}")
            if found:
                return found.group(0)
    return None


def inside(data: bytes, name: str, origin: str | None) -> tuple[dict[str, str], collections.Counter]:
    """What a packed file holds, opened again: the sha256 of each member by its path, and how many
    members unpacking passes over, by why. Raises `unpack.Left` when it cannot be opened in full."""
    skipped: list[tuple[str, str]] = []
    found = unpack.members(data, name, origin, skipped)
    return {path: ocfl.sha256(member) for path, member in found}, collections.Counter(why for _, why in skipped)


def check(work: dict, held: set[str], c: dict, read) -> tuple[dict, str | None]:
    """One candidate checked: what is learned about it, and why it is held back (None when it may go)."""
    f = c["file"]
    if c["reason"] != UNPACKED:
        commit = commit_of(work, f)
        return ({"commit": commit} if commit else {}), None if commit else "no commit is recorded for it"
    data = read(f["sha256"])
    if data is None:
        return {}, "its bytes were not fetched"
    try:
        members, skipped = inside(data, c["name"], f.get("origin"))
    except unpack.Left as why:
        return {}, f"it cannot be opened again: {why}"
    if not members:
        return {}, "nothing inside it is filed"
    absent = sorted(path for path, sha in members.items() if sha not in held)
    filed = {(x["unpacked_from"]["member"], x["sha256"]) for x in work["files"]
             if (x.get("unpacked_from") or {}).get("sha256") == f["sha256"]}
    learned = {"members": members, "not_filed": dict(sorted(skipped.items())),
               "held_before": sum((path, sha) not in filed for path, sha in members.items())}
    return learned, f"{len(absent)} members are not held, the first {absent[0]}" if absent else None


def entry(c: dict, learned: dict, date: str) -> dict:
    """The record a work keeps of a withdrawn file."""
    f = c["file"]
    out = {k: f[k] for k in KEPT if f.get(k) not in (None, [], "")}
    out.update(name=c["name"], reason=c["reason"], withdrawn_at=date)
    if learned.get("members"):
        out["members"] = learned["members"]
    if learned.get("commit"):
        out["commit"] = learned["commit"]
    return out


def plan(archived: dict[str, dict], objects: Path, approved: set[tuple[str, str]] | None,
         date: str) -> tuple[list[dict], list[dict]]:
    """Check every candidate. Returns the works that record a withdrawal (only approved candidates
    that passed), and one report line per candidate."""
    def read(sha: str) -> bytes | None:
        return migrate.read_object(objects, sha)

    changed: dict[str, dict] = {}
    lines = []
    for c in candidates(archived):
        a = archived[c["work_id"]]
        learned, held_back = check(a["work"], set(a["inventory"]["manifest"]), c, read)
        f = c["file"]
        line = {"work_id": c["work_id"], "sha256": f["sha256"], "name": c["name"], "bytes": f["bytes"],
                "reason": c["reason"], "origin": f.get("origin"),
                **{k: v if k != "members" else len(v) for k, v in learned.items()}}
        if held_back:
            line["held_back"] = held_back
        elif approved is not None and (c["work_id"], f["sha256"]) in approved:
            work = changed.setdefault(c["work_id"], {**a["work"], "withdrawn": list(a["work"].get("withdrawn") or [])})
            work["withdrawn"].append(entry(c, learned, date))
            line["withdrawn"] = True
        lines.append(line)
    return [changed[k] for k in sorted(changed)], lines


def read_approved(path: Path) -> set[tuple[str, str]]:
    """The (work id, sha256) pairs of an approved list: one pair a line, tab between, `#` for a comment."""
    out = set()
    for line in path.read_text().splitlines():
        if line.strip() and not line.startswith("#"):
            work_id, sha = line.split("\t")[:2]
            out.add((work_id.strip(), sha.strip()))
    return out


# ---------------------------------------------------------------------------------------- the bytes


def object_roots(root: Path) -> list[Path]:
    return sorted(p.parent for p in root.rglob("inventory.json") if not migrate.VERSION_DIR.match(p.parent.name))


def head_work(obj: Path, inventory: dict) -> dict:
    state = inventory["versions"][inventory["head"]]["state"]
    digest = next(d for d, paths in state.items() if crate.METADATA in paths)
    return crate.files_from_crate(json.loads((obj / inventory["manifest"][digest][0]).read_text()))[0]


def sound(obj: Path, inventory: dict, gone: dict) -> str | None:
    """Why a withdrawn file's bytes must stay for now, read from the bytes in `obj`: None when every
    member of a packed file is a file the object holds with the same sha256."""
    if gone["sha256"] in inventory["versions"][inventory["head"]]["state"]:
        return "it is still a file of the head version"
    if gone["reason"] != UNPACKED:
        return None if gone.get("commit") else "no commit is recorded for it"
    packed = obj / inventory["manifest"][gone["sha256"]][0]
    if not packed.is_file():
        return "its bytes are not in the copy"
    try:
        members, _ = inside(packed.read_bytes(), gone["name"], gone.get("origin"))
    except unpack.Left as why:
        return f"it cannot be opened again: {why}"
    if members != gone.get("members"):
        return "its members are not the ones recorded"
    for path, sha in sorted(members.items()):
        kept = [obj / rel for rel in inventory["manifest"].get(sha, [])]
        if sha == gone["sha256"] or not kept or not kept[0].is_file() or ocfl.sha256(kept[0].read_bytes()) != sha:
            return f"member {path} is not held with its bytes"
    return None


def purge_object(obj: Path, rel: str, out: Path, date: str) -> tuple[list[dict], list[dict]]:
    """Remove the withdrawn files of one object from its inventories and from `obj`. Returns one line
    per file removed and one per file held back."""
    inventory = json.loads((obj / "inventory.json").read_text())
    recorded = [w for w in head_work(obj, inventory).get("withdrawn") or [] if w["sha256"] in inventory["manifest"]]
    removed, held_back = [], []
    for gone in recorded:
        why = sound(obj, inventory, gone)
        line = {"object": rel, "sha256": gone["sha256"], "name": gone["name"], "bytes": gone["bytes"],
                "reason": gone["reason"], "content": list(inventory["manifest"][gone["sha256"]])}
        (held_back if why else removed).append({**line, "held_back": why} if why else line)
    if not removed:
        return removed, held_back
    digests = {line["sha256"] for line in removed}
    n, logs = 1, f"logs/withdrawal-{date}"
    while (obj / logs).exists():
        n += 1
        logs = f"logs/withdrawal-{date}-{n}"
    written: dict[str, bytes] = {f"{logs}/withdrawn.json": (json.dumps(removed, indent=1, sort_keys=True) + "\n").encode(),
                                 f"{logs}/root.inventory.json": (obj / "inventory.json").read_bytes()}
    last: dict[str, bytes] = {}
    for version in sorted(inventory["versions"], key=lambda v: int(v[1:])):
        was = (obj / version / "inventory.json").read_bytes()
        written[f"{logs}/{version}.inventory.json"] = was
        body = ocfl.dump(ocfl.without(json.loads(was), digests))
        target = last if version == inventory["head"] else written
        written[f"{version}/inventory.json"] = body
        written[f"{version}/inventory.json.{ocfl.DIGEST}"] = f"{ocfl.sha256(body)} inventory.json\n".encode()
        if target is last:
            last["inventory.json"] = body
            last[f"inventory.json.{ocfl.DIGEST}"] = f"{ocfl.sha256(body)} inventory.json\n".encode()
    for stage, files in (("stage2", written), ("stage3", last)):
        for name, body in files.items():
            for path in (obj / name, out / stage / rel / name):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body)
    for line in removed:
        for content in line["content"]:
            path = obj / content
            path.unlink()
            while path.parent != obj and not any(path.parent.iterdir()):
                path = path.parent
                path.rmdir()
    return removed, held_back


def purge(root: Path, out: Path, date: str) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    removed, held_back = [], []
    for obj in object_roots(root):
        gone, kept = purge_object(obj, obj.relative_to(root).as_posix(), out, date)
        removed += gone
        held_back += kept
    keys = [f"archive/{line['object']}/{content}" for line in removed for content in line["content"]]
    (out / "delete.txt").write_text("".join(key + "\n" for key in keys))
    report = {"removed": removed, "held_back": held_back}
    (out / "purge.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    return report


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="step", required=True)
    p = sub.add_parser("plan")
    p.add_argument("--existing", type=Path, required=True)
    p.add_argument("--objects", type=Path, required=True)
    p.add_argument("--approved", type=Path)
    p.add_argument("--extras", type=Path, required=True)
    p.add_argument("--report", type=Path, required=True)
    p.add_argument("--date", required=True)
    q = sub.add_parser("purge")
    q.add_argument("--root", type=Path, required=True)
    q.add_argument("--out", type=Path, required=True)
    q.add_argument("--date", required=True)
    args = ap.parse_args()
    if args.step == "purge":
        report = purge(args.root, args.out, args.date)
        for line in report["held_back"]:
            print(f"held back\t{line['object']}\t{line['name']}\t{line['held_back']}")
        print(json.dumps({"files_removed": len(report["removed"]), "bytes_removed": sum(x["bytes"] for x in report["removed"]),
                          "objects_changed": len({x["object"] for x in report["removed"]}),
                          "held_back": len(report["held_back"])}, sort_keys=True))
        return 1 if report["held_back"] else 0
    approved = read_approved(args.approved) if args.approved else None
    works, lines = plan(migrate.load_archive(args.existing), args.objects, approved, args.date)
    with args.extras.open("a") as extras:
        extras.writelines(json.dumps(w, sort_keys=True, ensure_ascii=False) + "\n" for w in works)
    args.report.write_text(json.dumps(lines, indent=1, sort_keys=True) + "\n")
    # The list itself, one candidate a line: what a person approves.
    for x in lines:
        note = x.get("held_back") or (f"{x['members']} members, {x['held_before']} held before, not filed {x['not_filed']}"
                                      if "members" in x else x.get("commit", ""))
        print("\t".join([x["work_id"], x["sha256"], x["reason"], str(x["bytes"]), x["name"],
                         "HELD BACK" if "held_back" in x else "ok", note]))
    listed = {(x["work_id"], x["sha256"]) for x in lines}
    print(json.dumps({
        "candidates": dict(sorted(collections.Counter(x["reason"] for x in lines).items())),
        "bytes": sum(x["bytes"] for x in lines),
        "held_back": sum("held_back" in x for x in lines),
        "members_checked": sum(x.get("members", 0) for x in lines),
        "withdrawn_now": sum(bool(x.get("withdrawn")) for x in lines),
        "approved_and_not_a_candidate": len(approved - listed) if approved is not None else 0,
        "works_changed": len(works)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

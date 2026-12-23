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

    python kb/archive/withdraw.py purge --root <complete copy of archive/> --out <dir> \
        --approved <list> --date <day>

then removes the bytes. For each object whose head metadata records a withdrawn file that an earlier
version still holds, it checks the copy again from the bytes, keeps every inventory as it was under
the object's `logs/withdrawal-<day>/` (`root.inventory.json`, `v1.inventory.json`, ...), and rewrites the inventories without the file. `--root` is
changed in place, so it can be validated before anything is uploaded; `--out` gets the files to
upload (`stage1/` the logs, `stage2/` the version inventories, `stage3/` the root inventories, in
that order) and `delete.txt`, the bucket keys to delete after them. It stops before changing
anything when a file to delete is not on the approved list or is not content of a version.

    python kb/archive/withdraw.py resume --root <complete copy> --out <dir> --approved <list> --date <day>

finishes a purge that stopped part of the way: for each file a complete log says was removed and that
an inventory still lists or whose bytes are still there, it writes the same outputs. With nothing
left over it does nothing, so both steps can be run again safely.

    python kb/archive/withdraw.py proof --root <copy synced after the deletes> --purged <purge.json> --index <index>

shows, from the bucket as it is afterwards, that each changed object has its log and lost the bytes,
and that an address into each removed packed file leads to the member's file with the right sha256.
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


CONTENT = re.compile(r"^v[1-9]\d*/content/.+")
NEVER = re.compile(r"(^|/)(inventory\.json(\.sha256)?|ro-crate-metadata\.json)$")


def guard(work_id: str, lines: list[dict], approved: set[tuple[str, str]]) -> None:
    """Stop before anything changes unless every file to delete is content of a version, is not an
    inventory or a metadata file, and is on the approved list with its work."""
    for line in lines:
        if (work_id, line["sha256"]) not in approved:
            raise SystemExit(f"{line['object']}: {line['name']} is not on the approved list")
        for content in line["content"]:
            if not CONTENT.match(content) or NEVER.search(content) or ".." in content.split("/"):
                raise SystemExit(f"{line['object']}: {content} is not a file a withdrawal may delete")


def apply(obj: Path, rel: str, out: Path, lines: list[dict], logs: dict[str, bytes]) -> None:
    """Take files out of one object: `logs` and each version's inventory without them go to
    `stage1/` and `stage2/`, the root inventory to `stage3/`, and the same is done in `obj`, where
    the files' bytes are removed. An inventory that does not list them is left alone, so it can be
    run again after a run that stopped part of the way."""
    digests = {line["sha256"] for line in lines}
    inventory = json.loads((obj / "inventory.json").read_text())
    stages: dict[str, dict[str, bytes]] = {"stage1": dict(logs), "stage2": {}, "stage3": {}}
    for version in sorted(inventory["versions"], key=lambda v: int(v[1:])):
        was = json.loads((obj / version / "inventory.json").read_text())
        if digests & set(was["manifest"]):
            body = ocfl.dump(ocfl.without(was, digests))
            stages["stage2"][f"{version}/inventory.json"] = body
            stages["stage2"][f"{version}/inventory.json.{ocfl.DIGEST}"] = f"{ocfl.sha256(body)} inventory.json\n".encode()
    head = stages["stage2"].get(f"{inventory['head']}/inventory.json") or (obj / inventory["head"] / "inventory.json").read_bytes()
    if head != (obj / "inventory.json").read_bytes():
        stages["stage3"] = {"inventory.json": head, f"inventory.json.{ocfl.DIGEST}": f"{ocfl.sha256(head)} inventory.json\n".encode()}
    for stage, files in stages.items():
        for name, body in files.items():
            for path in (obj / name, out / stage / rel / name):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(body)
    for content in (c for line in lines for c in line["content"]):
        path = obj / content
        path.unlink(missing_ok=True)
        while path.parent != obj and not any(path.parent.iterdir()):
            path = path.parent
            path.rmdir()


def purge_object(obj: Path, rel: str, date: str, approved: set[tuple[str, str]]) -> tuple[list[dict], list[dict], dict[str, bytes]]:
    """What a purge does to one object, with nothing changed yet: one line per file to remove, one
    per file held back, and the log to keep (every inventory as it is, and the list of what goes)."""
    inventory = json.loads((obj / "inventory.json").read_text())
    recorded = [w for w in head_work(obj, inventory).get("withdrawn") or [] if w["sha256"] in inventory["manifest"]]
    removed, held_back = [], []
    for gone in recorded:
        why = sound(obj, inventory, gone)
        line = {"object": rel, "sha256": gone["sha256"], "name": gone["name"], "bytes": gone["bytes"],
                "reason": gone["reason"], "content": list(inventory["manifest"][gone["sha256"]])}
        (held_back if why else removed).append({**line, "held_back": why} if why else line)
    if not removed:
        return removed, held_back, {}
    guard(inventory["id"], removed, approved)
    n, logs = 1, f"logs/withdrawal-{date}"
    while (obj / logs).exists():
        n += 1
        logs = f"logs/withdrawal-{date}-{n}"
    # The log is uploaded whole before any inventory changes; `unfinished` reads only a whole one.
    kept = {f"{logs}/root.inventory.json": (obj / "inventory.json").read_bytes(),
            **{f"{logs}/{v}.inventory.json": (obj / v / "inventory.json").read_bytes() for v in inventory["versions"]},
            f"{logs}/withdrawn.json": (json.dumps(removed, indent=1, sort_keys=True) + "\n").encode()}
    return removed, held_back, kept


def unfinished(obj: Path) -> list[dict]:
    """The files a withdrawal log of this object says were removed that are still there: listed by
    an inventory, or present as bytes. Left by a run that stopped between its uploads and its deletes."""
    listed = set()
    for path in [obj / "inventory.json", *obj.glob("v*/inventory.json")]:
        listed |= set(json.loads(path.read_text())["manifest"])
    lines = []
    for log in sorted(obj.glob("logs/withdrawal-*/withdrawn.json")):
        root = log.with_name("root.inventory.json")
        # a log that lacks an old inventory was cut short before any inventory changed: purge starts it again
        if root.is_file() and all(log.with_name(f"{v}.inventory.json").is_file() for v in json.loads(root.read_text())["versions"]):
            lines += json.loads(log.read_text())
    return [line for line in lines if line["sha256"] in listed or any((obj / c).is_file() for c in line["content"])]


def run(root: Path, out: Path, date: str, approved: set[tuple[str, str]], resume: bool) -> dict:
    """`purge` over every object, or with `resume` only the finishing of withdrawals already logged.
    Every object is checked before the first one is changed."""
    out.mkdir(parents=True, exist_ok=True)
    removed, held_back, todo = [], [], []
    for obj in object_roots(root):
        rel = obj.relative_to(root).as_posix()
        if resume:
            lines, kept, logs = unfinished(obj), [], {}
            inventory = json.loads((obj / "inventory.json").read_text())
            if {line["sha256"] for line in lines} & set(inventory["versions"][inventory["head"]]["state"]):
                raise SystemExit(f"{rel}: a file its log says was withdrawn is a file of the head version")
            guard(inventory["id"], lines, approved)
        else:
            lines, kept, logs = purge_object(obj, rel, date, approved)
        if lines:
            todo.append((obj, rel, lines, logs))
        removed += lines
        held_back += kept
    for obj, rel, lines, logs in todo:
        apply(obj, rel, out, lines, logs)
    keys = [f"archive/{line['object']}/{content}" for line in removed for content in line["content"]]
    (out / "delete.txt").write_text("".join(key + "\n" for key in keys))
    report = {"removed": removed, "held_back": held_back}
    (out / "purge.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    return report


def proof(root: Path, purged: list[dict], index: Path) -> tuple[list[str], list[str]]:
    """What a copy of the archive shows after a withdrawal: lines to print, and what is wrong.

    For each object the purge changed: its files under `logs/withdrawal-*/`, which must hold the old
    root inventory and a `withdrawn.json` naming each removed file, whose bytes must be gone. For
    each removed packed file: every address `<its sha256> + <member path>` is followed through
    `index/withdrawn.jsonl` (as `kb.pipeline.structure.read.current` does) to the member's file in
    `index/files.jsonl`, and the bytes there must hash to the sha256 the member map gives."""
    said, wrong = [], []
    rows = [json.loads(x) for x in (index / "withdrawn.jsonl").read_text().splitlines()]
    moved = {(r["work_id"], r["sha256"]): r.get("members") or {} for r in rows}
    where = {(f["work_id"], f["sha256"]): f["path"] for f in map(json.loads, (index / "files.jsonl").read_text().splitlines())}
    by_object: dict[str, list[dict]] = {}
    for line in purged:
        by_object.setdefault(line["object"], []).append(line)
    for rel, lines in sorted(by_object.items()):
        obj = root / rel
        logs = sorted(p for p in obj.glob("logs/withdrawal-*/*") if p.is_file())
        logged = {x["sha256"] for p in logs if p.name == "withdrawn.json" for x in json.loads(p.read_text())}
        said.append(f"{rel}: {len(logs)} files under logs/")
        if not any(p.name == "root.inventory.json" for p in logs):
            wrong.append(f"{rel}: no old root inventory under logs/")
        work_id = json.loads((obj / "inventory.json").read_text())["id"]
        for line in lines:
            if line["sha256"] not in logged:
                wrong.append(f"{rel}: no withdrawn.json names {line['name']}")
            wrong += [f"{rel}: {content} is still there" for content in line["content"] if (obj / content).exists()]
            if (work_id, line["sha256"]) not in moved:
                wrong.append(f"{rel}: {line['name']} is not in index/withdrawn.jsonl")
                continue
            members, followed = moved[work_id, line["sha256"]], 0
            for path, sha in sorted(members.items()):
                target = where.get((work_id, sha))
                file = root / target.removeprefix("archive/") if target else None
                if file is None or not file.is_file() or ocfl.sha256(file.read_bytes()) != sha:
                    wrong.append(f"{rel}: {line['sha256'][:12]} + {path} does not lead to a file with sha256 {sha[:12]}")
                else:
                    followed += 1
            if members:
                first = sorted(members)[0]
                said.append(f"{rel}: {followed} of {len(members)} addresses into {line['name']} lead to the member's file, "
                            f"for one {line['sha256'][:12]} + {first} -> {where.get((work_id, members[first]), '?')}")
    return said, wrong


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
    for step in ("purge", "resume"):
        q = sub.add_parser(step)
        q.add_argument("--root", type=Path, required=True)
        q.add_argument("--out", type=Path, required=True)
        q.add_argument("--approved", type=Path, required=True)
        q.add_argument("--date", required=True)
    r = sub.add_parser("proof")
    r.add_argument("--root", type=Path, required=True)
    r.add_argument("--purged", type=Path, required=True, help="purge.json of the purge just carried out")
    r.add_argument("--index", type=Path, required=True)
    args = ap.parse_args()
    if args.step == "proof":
        said, wrong = proof(args.root, json.loads(args.purged.read_text())["removed"], args.index)
        print("\n".join([*said[:40], *(f"WRONG: {x}" for x in wrong)]))
        print(json.dumps({"objects_checked": sum(": " in x and x.endswith("under logs/") for x in said),
                          "packed_files_followed": sum("addresses into" in x for x in said), "wrong": len(wrong)}, sort_keys=True))
        return 1 if wrong else 0
    if args.step != "plan":
        report = run(args.root, args.out, args.date, read_approved(args.approved), args.step == "resume")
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

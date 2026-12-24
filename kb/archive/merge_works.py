#!/usr/bin/env python3
"""Merge a work into another and remove what is left of it (specification, section 4.9).

A paper filed under two ids, and an unidentified work whose file is a copy of a file a paper
already holds, are one work filed twice. A merge comes from a list Tim approved, one per line:

    <work that goes> TAB <work that stays> TAB <reason: same-paper or copy-of-a-file>

It is done in an order that can stop anywhere without losing a file:

1. `plan`, before the build, records the merge on the staying work. The build then writes a
   version of the staying work that holds every file of the going work, and from then on reads the
   going work's id as the staying work, whichever list names it.
2. `purge`, after that version is uploaded and the whole archive validated, checks in a copy of
   the bucket that the staying object holds every file of the going object with the same bytes. It
   then writes the going object's inventories and last metadata to the staying object's `logs/`
   and lists the going object's keys for deletion. `merge-upload.sh` uploads the log first and
   deletes after. Run again, it finishes what an earlier run left.
3. `proof` reads a fresh copy of the bucket and says what it shows.

    merge_works.py plan  --existing <archive> --approved <list> --extras <extras.jsonl> --date <YYYY-MM-DD>
    merge_works.py copies --existing <archive>      # unidentified works that are copies, as lines for a list
    merge_works.py purge --root <copy of archive/> --approved <list> --out <folder> --date <YYYY-MM-DD>
    merge_works.py proof --root <copy of archive/> --purged <purge.json>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import crate  # noqa: E402
import migrate  # noqa: E402
import ocfl_store as ocfl  # noqa: E402

REASONS = ("same-paper", "copy-of-a-file")
FOLDER = re.compile(r"^(papers|repositories|pages|unidentified)/[^/]+/[^/]+$")


def read_approved(path: Path) -> list[dict]:
    rows = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = [p.strip() for p in line.split("\t")]
        if len(parts) != 3:
            raise SystemExit(f"{path}:{n}: expected the work that goes, the work that stays and the reason, tab separated")
        rows.append(dict(zip(("goes", "stays", "reason"), parts)))
    return rows


def refuse(row: dict, archived: dict[str, dict], going: set[str]) -> str | None:
    """Why a merge is not allowed. `going` is every work the list sends away."""
    goes, stays = archived.get(row["goes"]), archived.get(row["stays"])
    if row["reason"] not in REASONS:
        return f"{row['reason']} is not one of {', '.join(REASONS)}"
    if goes is None or stays is None:
        return "the archive does not hold both works"
    if row["goes"] == row["stays"] or row["stays"] in going:
        return "the work that stays is itself on the list to go"
    here = {f["sha256"] for f in stays["work"]["files"]}
    if row["reason"] == "copy-of-a-file" and not {f["sha256"] for f in goes["work"]["files"]} <= here:
        return "it holds a file the staying work does not, so it is not a copy"
    if row["reason"] == "same-paper" and not goes["work"]["kind"] == stays["work"]["kind"] == "paper":
        return "both works must be papers"
    lost = sorted({w["sha256"] for w in goes["work"].get("withdrawn") or []} & here)
    if lost:
        return f"it withdrew {lost[0][:12]}, which the staying work holds as a file"
    back = sorted({w["sha256"] for w in stays["work"].get("withdrawn") or []} & {f["sha256"] for f in goes["work"]["files"]})
    if back:
        return f"it holds {back[0][:12]}, which the staying work withdrew: withdraw that file from it first (section 4.8)"
    return None


RANK = ("doi", "arxiv", "pmc")


def copies(archived: dict[str, dict]) -> tuple[list[dict], list[str]]:
    """Each unidentified work whose every file an identified work already holds, with that work:
    lines for a list, and the works left out because two works of the same standing hold the file."""
    holders: dict[str, set[str]] = {}
    for work_id, a in archived.items():
        if a["work"]["kind"] != "unidentified":
            for f in a["work"]["files"]:
                holders.setdefault(f["sha256"], set()).add(work_id)
    rows, unclear = [], []
    for work_id, a in sorted(archived.items()):
        files = [f["sha256"] for f in a["work"]["files"]]
        if a["work"]["kind"] != "unidentified" or not files:
            continue
        held_by = set.intersection(*(holders.get(sha, set()) for sha in files))
        ranked = sorted(held_by, key=lambda w: (RANK.index(w.split(":")[0]) if w.split(":")[0] in RANK else len(RANK), w))
        first = [w for w in ranked if w.split(":")[0] == ranked[0].split(":")[0]] if ranked else []
        if len(first) == 1:
            held = {f["sha256"]: f.get("role") or "" for f in archived[first[0]]["work"]["files"]}
            rows.append({"goes": work_id, "stays": first[0], "reason": "copy-of-a-file", "roles": ",".join(sorted({held[sha] for sha in files}))})
        elif first:
            unclear.append(f"{work_id}: held by {', '.join(first)}")
    return rows, unclear


def plan(archived: dict[str, dict], rows: list[dict], date: str) -> tuple[list[dict], dict]:
    """(works to hand the build, report). A merge the staying work already records is passed over:
    the build keeps it, and `purge` finishes it. One that is not allowed stops everything."""
    done = migrate.merged_into([a["work"] for a in archived.values()])
    rows = [r for r in rows if done.get(r["goes"]) != r["stays"]]
    going = {r["goes"] for r in rows}
    if len(going) != len(rows):
        raise SystemExit("a work is on the list twice")
    works: dict[str, dict] = {}
    merged = []
    for row in rows:
        why = refuse(row, archived, going)
        if why:
            raise SystemExit(f"{row['goes']} into {row['stays']}: {why}")
        goes, stays = archived[row["goes"]], archived[row["stays"]]["work"]
        stub = works.setdefault(row["stays"], {**{k: stays.get(k) for k in ("work_id", "kind", "title", "year")},
                                               "flags": [], "versions": [], "files": [], "merged_from": []})
        stub["merged_from"].append({"work_id": row["goes"], "reason": row["reason"], "merged_at": date,
                                    "versions": sorted(goes["inventory"]["versions"], key=lambda v: int(v[1:])),
                                    "files": sorted(f["sha256"] for f in goes["work"]["files"])})
        new = len({f["sha256"] for f in goes["work"]["files"]} - {f["sha256"] for f in stays["files"]})
        merged.append({"goes": row["goes"], "stays": row["stays"], "reason": row["reason"],
                       "files": len(goes["work"]["files"]), "files_the_staying_work_gains": new})
    return [works[k] for k in sorted(works)], {"merged": merged}


def wanted(archived: dict[str, dict], rows: list[dict]) -> list[tuple[str, str]]:
    """(bucket key, sha256) of the files a going work holds and its staying work lacks: the build
    reads them to write the staying work's new version."""
    out = []
    for row in rows:
        goes, stays = archived.get(row["goes"]), archived.get(row["stays"])
        if goes and stays:
            out += [(f"archive/{goes['path']}/{goes['inventory']['manifest'][f['sha256']][0]}", f["sha256"])
                    for f in goes["work"]["files"] if f["sha256"] not in stays["inventory"]["manifest"]]
    return out


def objects(root: Path) -> dict[str, Path]:
    """The folder of each object in a copy of the archive, by work id."""
    found = {}
    for inv in sorted(root.rglob("inventory.json")):
        if not migrate.VERSION_DIR.match(inv.parent.name) and "logs" not in inv.relative_to(root).parts:
            found[json.loads(inv.read_text())["id"]] = inv.parent
    return found


def content_of(inventory: dict) -> dict[str, list[str]]:
    """The content files of an object by sha256, its metadata files left out: those describe the
    object, and go to the log."""
    return {sha: paths for sha, paths in inventory["manifest"].items()
            if not all(p.endswith("/" + crate.METADATA) for p in paths)}


def unsound(goes: Path, stays: Path, work_id: str) -> str | None:
    """Why the going object must stay for now, read from the bytes of both: None when the staying
    object records the merge and holds every file of the going object with the same bytes."""
    inventory = json.loads((stays / "inventory.json").read_text())
    state = inventory["versions"][inventory["head"]]["state"]
    head = crate.files_from_crate(json.loads((stays / inventory["manifest"][
        next(d for d, paths in state.items() if crate.METADATA in paths)][0]).read_text()))[0]
    if work_id not in {m["work_id"] for m in head.get("merged_from") or []}:
        return "the staying work's metadata does not record the merge"
    for sha in sorted(content_of(json.loads((goes / "inventory.json").read_text()))):
        if sha not in state:
            return f"the staying work's head version does not hold {sha[:12]}"
        kept = stays / inventory["manifest"][sha][0]
        if not kept.is_file() or ocfl.sha256(kept.read_bytes()) != sha:
            return f"the staying object does not hold the bytes of {sha[:12]}"
    return None


def purge(root: Path, out: Path, rows: list[dict], date: str) -> dict:
    """Check every merge on the list whose going object is still there, then write the logs to
    `out/stage1` and the keys to delete to `out/delete.txt`, each under a folder named in
    `out/folders.txt`. Nothing is written when any check fails."""
    found = objects(root)
    todo, held_back, earlier = [], [], []
    for row in rows:
        goes, stays = found.get(row["goes"]), found.get(row["stays"])
        if goes is None:
            # removed by an earlier run: its log line is proved again with the rest
            logs = [json.loads(p.read_text()) for p in sorted(stays.glob("logs/merged-*/*/merged.json"))] if stays else []
            earlier += [{k: v for k, v in line.items() if k != "content"} for line in logs if line["goes"] == row["goes"]][-1:]
            continue
        why = "the archive does not hold the work that stays" if stays is None else unsound(goes, stays, row["goes"])
        if why:
            held_back.append({**row, "held_back": why})
            continue
        rel = goes.relative_to(root).as_posix()
        if not FOLDER.match(rel) or json.loads((goes / "inventory.json").read_text())["id"] != row["goes"]:
            raise SystemExit(f"{rel} is not the folder of {row['goes']}")
        todo.append((row, goes, stays, rel))
    out.mkdir(parents=True, exist_ok=True)
    removed, keys = [], []
    for row, goes, stays, rel in todo:
        inventory = json.loads((goes / "inventory.json").read_text())
        files = sorted(p.relative_to(goes).as_posix() for p in goes.rglob("*") if p.is_file())
        line = {**row, "object": rel, "into": stays.relative_to(root).as_posix(), "files": len(content_of(inventory)),
                "versions": sorted(inventory["versions"], key=lambda v: int(v[1:])), "keys": len(files)}
        log = out / "stage1" / line["into"] / "logs" / f"merged-{date}" / rel.replace("/", "_")
        log.mkdir(parents=True, exist_ok=True)
        for name in files:
            # every inventory the object had and the metadata of each version: its whole history
            if name.endswith(("inventory.json", "inventory.json." + ocfl.DIGEST, "/" + crate.METADATA)):
                # named so that no reader of the archive takes the log for an object
                (log / ("root." + name if "/" not in name else name.replace("/", "."))).write_bytes((goes / name).read_bytes())
        (log / "merged.json").write_text(json.dumps({**line, "content": content_of(inventory)}, indent=1, sort_keys=True) + "\n")
        removed.append(line)
        # the root inventory goes last: a run that stops part of the way leaves an object the next run finds
        keys += [f"archive/{rel}/{name}" for name in sorted(files, key=lambda name: ("/" not in name, name))]
    (out / "folders.txt").write_text("".join(f"archive/{line['object']}/\n" for line in removed))
    (out / "delete.txt").write_text("".join(key + "\n" for key in keys))
    report = {"removed": removed, "held_back": held_back, "earlier": earlier}
    (out / "purge.json").write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
    return report


def proof(root: Path, purged: list[dict]) -> tuple[list[str], list[str]]:
    """What a fresh copy of the archive shows after a merge: lines to print, and what is wrong."""
    lines, wrong = [], []
    for line in purged:
        left = [p for p in (root / line["object"]).rglob("*") if p.is_file()] if (root / line["object"]).exists() else []
        if left:
            wrong.append(f"{line['object']}: {len(left)} files are still there")
        stays = root / line["into"]
        log = sorted(stays.glob(f"logs/merged-*/{line['object'].replace('/', '_')}/merged.json"))
        if not log:
            wrong.append(f"{line['into']}: no log of {line['goes']}")
            continue
        inventory = json.loads((stays / "inventory.json").read_text())
        state = inventory["versions"][inventory["head"]]["state"]
        content = json.loads(log[-1].read_text())["content"]
        missing = [sha for sha in content if not (
            sha in state and (stays / inventory["manifest"][sha][0]).is_file()
            and ocfl.sha256((stays / inventory["manifest"][sha][0]).read_bytes()) == sha)]
        wrong += [f"{line['into']}: does not hold {sha[:12]} of {line['goes']}" for sha in missing]
        lines.append(f"{line['goes']} -> {line['stays']}: {len(content) - len(missing)} of {len(content)} files held with "
                     f"their bytes, {len(list(log[-1].parent.iterdir())) - 1} log files, folder {line['object']} gone")
    return lines, wrong


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("plan", "keys", "copies", "purge", "proof"))
    ap.add_argument("--existing", type=Path)
    ap.add_argument("--approved", type=Path)
    ap.add_argument("--extras", type=Path)
    ap.add_argument("--root", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--purged", type=Path)
    ap.add_argument("--date")
    a = ap.parse_args(argv)
    if a.command == "proof":
        purged = json.loads(a.purged.read_text())
        lines, wrong = proof(a.root, purged["removed"] + purged["earlier"])
        print("\n".join([*lines, *wrong, json.dumps({"merges_checked": len(lines), "wrong": len(wrong)}, sort_keys=True)]))
        return 1 if wrong else 0
    if a.command == "copies":
        rows, unclear = copies(migrate.load_archive(a.existing))
        print("\n".join([*("\t".join(("copy", r["goes"], r["stays"], r["reason"], r["roles"])) for r in rows), *(f"unclear: {u}" for u in unclear),
                         json.dumps({"copies": len(rows), "unclear": len(unclear)}, sort_keys=True)]))
        return 0
    rows = read_approved(a.approved)
    if a.command == "purge":
        report = purge(a.root, a.out, rows, a.date)
        for line in report["held_back"]:
            print(f"held back: {line['goes']} into {line['stays']}: {line['held_back']}")
        print(json.dumps({"works_removed": len(report["removed"]), "keys_to_delete": sum(r["keys"] for r in report["removed"]),
                          "held_back": len(report["held_back"]), "removed_earlier": len(report["earlier"])}, sort_keys=True))
        return 1 if report["held_back"] else 0
    archived = migrate.load_archive(a.existing)
    if a.command == "keys":
        for key, sha in wanted(archived, rows):
            print(f"{key}\t{sha}")
        return 0
    works, report = plan(archived, rows, a.date)
    with a.extras.open("a") as out:
        for w in works:
            out.write(json.dumps(w, sort_keys=True) + "\n")
    for m in report["merged"]:
        print("\t".join(str(m[k]) for k in ("goes", "stays", "reason", "files", "files_the_staying_work_gains")))
    print(json.dumps({"merges": len(report["merged"]), "staying_works": len(works),
                      "files_gained": sum(m["files_the_staying_work_gains"] for m in report["merged"])}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

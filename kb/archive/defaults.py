#!/usr/bin/env python3
"""Name by hand the default file of a full-text role in a work (specification, rule A40).

When a work holds several files of one full-text role, the build leaves one without `second_copy`
by a fixed order (rule A37). Where the files are not the same text and the order picks the poorer
one, an approved list in the repository names the default instead, one per line:

    <work id> TAB <role> TAB <sha256> TAB <reason>

The file keeps the reason (`rw:defaultBecause`), so a reader can tell a listed default from an
ordered one, and stays the default in later builds until another list names a different file, or
it is withdrawn or loses the role; the order then applies again. Nothing is added, moved or deleted.

    defaults.py apply --existing <archive> --approved <list> --extras <extras.jsonl>
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import migrate  # noqa: E402

# Why a file is the default although the order would take another.
REASONS = ("fuller-text", "later-version", "damaged-file")


def read_approved(path: Path) -> list[dict]:
    rows = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 4:
            raise SystemExit(f"{path}:{n}: expected work id, role, sha256 and reason, tab separated")
        rows.append(dict(zip(("work_id", "role", "sha256", "reason"), (p.strip() for p in parts))))
    return rows


def refuse(row: dict, archived: dict[str, dict]) -> str | None:
    """Why a row is not allowed."""
    if row["role"] not in migrate.FULL_TEXT:
        return f"{row['role']} is not a full-text role"
    if row["reason"] not in REASONS:
        return f"{row['reason']} is not one of {', '.join(REASONS)}"
    work = archived.get(row["work_id"])
    if work is None:
        return "the archive does not hold the work"
    file = next((f for f in work["work"]["files"] if f["sha256"] == row["sha256"]), None)
    if file is None or file["role"] != row["role"]:
        return f"{row['sha256'][:12]} is not a current {row['role']} file of the work"
    return None


def apply(archived: dict[str, dict], rows: list[dict]) -> tuple[list[dict], dict]:
    """(works to hand the build, report). Each work names every file of the role: the one chosen
    with its reason, the others with none, so an earlier choice in the same role is taken off."""
    works: dict[str, dict] = {}
    report = {"chosen": [], "already": 0}
    if len({(r["work_id"], r["role"]) for r in rows}) != len(rows):
        raise SystemExit("a work and role are on the list twice")
    for row in rows:
        why = refuse(row, archived)
        if why:
            raise SystemExit(f"{row['work_id']} {row['role']}: {why}")
        a = archived[row["work_id"]]["work"]
        group = [f for f in a["files"] if f["role"] == row["role"]]
        if all(f.get("default_because") == (row["reason"] if f["sha256"] == row["sha256"] else None) for f in group):
            report["already"] += 1
            continue
        stub = works.setdefault(row["work_id"], {**{k: a.get(k) for k in ("work_id", "kind", "title", "year")},
                                                 "flags": [], "versions": [], "files": []})
        stub["files"] += [{**f, "default_because": row["reason"] if f["sha256"] == row["sha256"] else None} for f in group]
        was = next((f["sha256"] for f in group if not f.get("second_copy")), None)
        report["chosen"].append({**row, "default_was": was or ""})
    return [works[k] for k in sorted(works)], report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("apply",))
    ap.add_argument("--existing", type=Path, required=True)
    ap.add_argument("--approved", type=Path, required=True)
    ap.add_argument("--extras", type=Path, required=True)
    a = ap.parse_args(argv)
    works, report = apply(migrate.load_archive(a.existing), read_approved(a.approved))
    with a.extras.open("a") as out:
        for w in works:
            out.write(json.dumps(w, sort_keys=True) + "\n")
    for row in report["chosen"]:
        print("\t".join(row[k] for k in ("work_id", "role", "sha256", "reason", "default_was")))
    print(json.dumps({"chosen": len(report["chosen"]), "already": report["already"], "works": len(works)}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

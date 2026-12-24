#!/usr/bin/env python3
"""Correct the role of files the archive holds under the wrong one (specification, section 4.2).

A file filed as the article that is a sign-in page, a landing page or markup with no body, or the
article's own PDF filed as `other`, gets the role it has. The bytes and the sha256 do not change:
the next build writes a version in which the file has its new role and name, and its metadata keeps
the role it had and the reason, so the change can be read and undone.

A correction comes from an approved list in the repository, one per line:

    <work id> TAB <sha256> TAB <new role> TAB <reason>

A file may lose an article role only for a reason in LOSES, and may gain one only when its bytes
pass the byte check (rule A9), which this script runs.

    roles.py keys  --existing <archive> --approved <list>                     # bucket keys of the bytes to check
    roles.py apply --existing <archive> --approved <list> --bytes <dir> --extras <extras.jsonl>
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import ingest  # noqa: E402
import migrate  # noqa: E402

ARTICLE = ("article-pdf", "article-xml", "article-html")
ROLES = (*ARTICLE, "preprint", "supplement", "landing-page", "abstract", "metadata", "other")
# Why a file is not the article it was filed as.
LOSES = ("not-the-papers-text", "no-body", "sign-in-or-consent-page", "landing-page")
# Why a file is the article after all: its bytes pass the byte check.
GAINS = "passes-the-byte-check"
REASONS = (*LOSES, GAINS)
MEDIA = {"article-pdf": "application/pdf", "article-xml": "application/xml", "article-html": "text/html"}


def read_approved(path: Path) -> list[dict]:
    rows = []
    for n, line in enumerate(path.read_text().splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) != 4:
            raise SystemExit(f"{path}:{n}: expected work id, sha256, role and reason, tab separated")
        rows.append(dict(zip(("work_id", "sha256", "role", "reason"), (p.strip() for p in parts))))
    return rows


def held(archived: dict[str, dict], row: dict) -> dict:
    """The file a correction names, as the archive holds it."""
    work = archived.get(row["work_id"])
    file = next((f for f in work["work"]["files"] if f["sha256"] == row["sha256"]), None) if work else None
    if file is None:
        raise SystemExit(f"{row['work_id']} holds no file {row['sha256'][:12]}")
    return file


def refuse(row: dict, file: dict) -> str | None:
    """Why a correction is not allowed, before any bytes are read."""
    if row["role"] not in ROLES:
        return f"{row['role']} is not a role a correction can give"
    if row["reason"] not in REASONS:
        return f"{row['reason']} is not one of {', '.join(REASONS)}"
    if file.get("unpacked_from") or file.get("packed_kind") not in (None, "none"):
        return "a packed file or a member keeps its role"
    was, now = file["role"] in ARTICLE, row["role"] in ARTICLE
    if now and row["reason"] != GAINS:
        return f"a file gains an article role only with the reason {GAINS}"
    if not now and not (was and row["reason"] in LOSES):
        return "a file loses an article role with a reason from the list; no other change is a correction"
    return None


def gaining(rows: list[dict]) -> list[dict]:
    return [r for r in rows if r["role"] in ARTICLE]


def keys(archived: dict[str, dict], rows: list[dict]) -> list[tuple[str, str]]:
    """(bucket key, sha256) of each file that would gain an article role: its bytes are checked."""
    out = []
    for row in gaining(rows):
        held(archived, row)
        a = archived[row["work_id"]]
        out.append((f"archive/{a['path']}/{a['inventory']['manifest'][row['sha256']][0]}", row["sha256"]))
    return out


def apply(archived: dict[str, dict], rows: list[dict], read) -> tuple[list[dict], dict]:
    """(works to hand the build, report). Each work names only its corrected files; the build puts
    the correction on the file it holds. A correction that is not allowed stops everything."""
    works: dict[str, dict] = {}
    report = {"corrected": [], "already": 0}
    for row in rows:
        file = held(archived, row)
        if file["role"] == row["role"]:
            report["already"] += 1
            continue
        why = refuse(row, file)
        check = None
        if not why and row["role"] in ARTICLE:
            data = read(row["sha256"])
            verdict, words = ("not-read", 0) if data is None else ingest.check(data, MEDIA[row["role"]])
            check = {"verdict": verdict, "words": words}
            why = None if verdict == "ok" else f"the bytes do not pass the byte check as {row['role']}: {verdict}, {words} words"
        if why:
            raise SystemExit(f"{row['work_id']} {row['sha256'][:12]}: {why}")
        # The first role a file had is the one kept, so a second correction does not hide it. A
        # correction back to that role undoes the first: the file then records no correction.
        first = file.get("role_was") or file["role"]
        undone = first == row["role"]
        changed = {**file, "role": row["role"], "role_was": None if undone else first,
                   "role_changed_because": None if undone else row["reason"], **({"check": check} if check else {})}
        a = archived[row["work_id"]]["work"]
        works.setdefault(row["work_id"], {**{k: a.get(k) for k in ("work_id", "kind", "title", "year")},
                                          "flags": [], "versions": [], "files": []})["files"].append(changed)
        report["corrected"].append({"work_id": row["work_id"], "sha256": row["sha256"], "was": file["role"],
                                    "role": row["role"], "reason": row["reason"]})
    return [works[k] for k in sorted(works)], report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("keys", "apply"))
    ap.add_argument("--existing", type=Path, required=True)
    ap.add_argument("--approved", type=Path, required=True)
    ap.add_argument("--bytes", type=Path, help="folder holding each file to check, named by its sha256")
    ap.add_argument("--extras", type=Path)
    a = ap.parse_args(argv)
    archived, rows = migrate.load_archive(a.existing), read_approved(a.approved)
    if a.command == "keys":
        for key, sha in keys(archived, rows):
            print(f"{key}\t{sha}")
        return 0
    if not (a.bytes and a.extras):
        ap.error("apply needs --bytes and --extras")
    works, report = apply(archived, rows, lambda sha: (a.bytes / sha).read_bytes() if (a.bytes / sha).is_file() else None)
    with a.extras.open("a") as out:
        for w in works:
            out.write(json.dumps(w, sort_keys=True) + "\n")
    for row in report["corrected"]:
        print("\t".join(row[k] for k in ("work_id", "sha256", "was", "role", "reason")))
    print(json.dumps({"corrected": len(report["corrected"]), "already": report["already"], "works": len(works)}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

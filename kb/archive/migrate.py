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
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "kb" / "works"))
import build as works_build  # noqa: E402
import crate  # noqa: E402
import ocfl_store as ocfl  # noqa: E402
import program_source  # noqa: E402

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
    # JATS as PMC's open-data bucket serves it: no XML declaration, the article element first.
    if re.match(rb"<!doctype\s+(article|pmc-articleset)\b|<(article|pmc-articleset)[\s>]", low):
        return "application/xml"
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


LEARNED = ("packed_kind", "not_unpacked", "unpacked_from", "default_because")
# A corrected role (section 4.2) travels as one: the role, the role the file had, the reason, and the check.
CORRECTED = ("role", "role_was", "role_changed_because", "check", "doi_seen", "media_type")
VERSION_DIR = re.compile(r"^v\d+$")


def load_archive(existing: Path | None) -> dict[str, dict]:
    """What the archive already holds, per work id: its folder, root inventory, and the work, files
    and file names read back from its head ro-crate-metadata.json. Needs the root inventories and
    the metadata files only, not the content."""
    found: dict[str, dict] = {}
    if not existing or not existing.is_dir():
        return found
    for inv_path in sorted(existing.rglob("inventory.json")):
        if VERSION_DIR.match(inv_path.parent.name):
            continue
        inventory = json.loads(inv_path.read_text())
        rel = inv_path.parent.relative_to(existing).as_posix()
        state = inventory["versions"][inventory["head"]]["state"]
        digest = next(d for d, ps in state.items() if crate.METADATA in ps)
        doc_path = inv_path.parent / inventory["manifest"][digest][0]
        if not doc_path.is_file():
            raise ValueError(f"{rel}: head metadata {inventory['manifest'][digest][0]} not downloaded")
        work, files, names = crate.files_from_crate(json.loads(doc_path.read_text()))
        found[inventory["id"]] = {"path": rel, "inventory": inventory, "work": work, "names": names}
    return found


def merge_repos(a: list[dict], b: list[dict]) -> list[dict]:
    """One entry per url; a repository marked own by either side stays own."""
    out: dict[str, dict] = {}
    for r in [*a, *b]:
        if r["url"] not in out or r.get("relation") == "own":
            out[r["url"]] = {"url": r["url"], "relation": r.get("relation", "mentioned")}
    return sorted(out.values(), key=lambda r: (r["relation"] != "own", r["url"]))


def merge(works: list[dict], extras: list[dict], archived: dict[str, dict]) -> list[dict]:
    """One list of works: the index's works, then files filed from the inbox or the flat store
    (extras), then everything the archive already holds. Nothing the archive holds is dropped."""
    merged: dict[str, dict] = {}
    # A work merged into another (section 4.9) is that other work from then on: whichever list still
    # names it, its files, records and withdrawals are the staying work's. The staying work's own
    # entries are read first, so its title, roles and names are the ones kept.
    held_works = [a["work"] for a in archived.values()]
    into = merged_into([*works, *extras, *held_works])

    def split(source: list[dict]) -> tuple[list[dict], list[dict]]:
        return ([w for w in source if w["work_id"] not in into],
                [{**w, "work_id": into[w["work_id"]]} for w in source if w["work_id"] in into])

    (works, works_in), (extras, extras_in), (held_works, held_in) = split(works), split(list(extras)), split(held_works)
    for w in works:
        merged[w["work_id"]] = {**w, "files": list(w["files"])}
    later: list[dict] = []
    settled: set[tuple[str, str]] = set()  # files whose role this build corrects
    for fresh, arrives, source in ((True, False, extras), (False, False, held_works),
                                   (False, True, works_in), (True, True, extras_in), (False, True, held_in)):
        for w in source:
            if not w["files"] and w.get("code_repositories"):
                later.append(w)  # repositories only: attached once every work holding files is in
                continue
            if w["work_id"] not in merged:
                merged[w["work_id"]] = {**w, "files": list(w["files"])}
                continue
            target = merged[w["work_id"]]
            have = {f["sha256"]: f for f in target["files"]}
            if arrives:
                # a file both works held keeps one entry, with the source records and copies of both
                for f in w["files"]:
                    if f["sha256"] in have:
                        for key in ("source_ids", "copies"):
                            have[f["sha256"]][key] = sorted({*(have[f["sha256"]].get(key) or []), *(f.get(key) or [])})
                known = {r["source_id"] for r in target.get("versions") or []}
                target["versions"] = [*(target.get("versions") or []), *(r for r in w.get("versions") or [] if r["source_id"] not in known)]
            if w.get("merged_from"):
                was = {m["work_id"]: m for m in [*w["merged_from"], *(target.get("merged_from") or [])]}
                target["merged_from"] = [was[k] for k in sorted(was)]
            # What was learned by opening a file is kept whichever list names it first, and what this
            # build learned (extras) replaces what an earlier one did.
            for f in w["files"]:
                if f["sha256"] in have:
                    have[f["sha256"]].update({k: f[k] for k in LEARNED if k in f and (fresh or k not in have[f["sha256"]])})
                    # A correction outranks the role a list gives the file, and this build's outranks an earlier one.
                    # One undone by this build stays undone.
                    if "role_was" in f and (w["work_id"], f["sha256"]) not in settled:
                        have[f["sha256"]].update({k: f[k] for k in CORRECTED if k in f})
                        if fresh:
                            settled.add((w["work_id"], f["sha256"]))
            target["files"] += [f for f in w["files"] if f["sha256"] not in have]
            target["flags"] = sorted(set(target.get("flags") or []) | set(w.get("flags") or []))
            described = w.get("described_from") and not target.get("described_from")
            for key in ("title", "year"):  # what the paper states itself outranks what a source record says
                target[key] = (w.get(key) or target.get(key)) if described else (target.get(key) or w.get(key))
            if described:
                target["described_from"] = w["described_from"]
            if w.get("code_repositories"):
                target["code_repositories"] = merge_repos(target.get("code_repositories") or [], w["code_repositories"])
    for w in later:
        if w["work_id"] in merged:
            target = merged[w["work_id"]]
            target["code_repositories"] = merge_repos(target.get("code_repositories") or [], w["code_repositories"])
    # A withdrawn file (section 4.8) is no file of its work, whichever list still names it.
    gone: dict[str, dict[str, dict]] = {}
    for w in [*works, *extras, *held_works, *works_in, *extras_in, *held_in]:
        for entry in w.get("withdrawn") or []:
            gone.setdefault(w["work_id"], {}).setdefault(entry["sha256"], entry)
    for work_id, entries in gone.items():
        target = merged[work_id]  # a work that records a withdrawal is one the archive holds
        target["files"] = [f for f in target["files"] if f["sha256"] not in entries]
        target["withdrawn"] = [entries[sha] for sha in sorted(entries)]
    return [merged[k] for k in sorted(merged)]


def merged_into(works: list[dict]) -> dict[str, str]:
    """The work each merged work id now leads to, followed to the end of a chain."""
    step = {m["work_id"]: w["work_id"] for w in works for m in w.get("merged_from") or []}
    out = {}
    for gone in step:
        stays, seen = step[gone], {gone}
        while stays in step and stays not in seen:
            seen.add(stays)
            stays = step[stays]
        out[gone] = stays
    return out


def withdrawn_shas(works: list[dict]) -> set[str]:
    return {entry["sha256"] for w in works for entry in w.get("withdrawn") or []}


FULL_TEXT = ("article-pdf", "article-xml", "article-html")
FROM_FILES = {  # the flags that follow from a work's files, set again in every build so none goes stale
    "no-full-text": lambda w: w["kind"] == "paper" and not any(f["role"] in FULL_TEXT for f in w["files"]),
    "landing-page-stored": lambda w: any(f["role"] == "landing-page" for f in w["files"]),
    "licence-missing": lambda w: any(not f.get("licence") for f in w["files"]),
    "single-copy": lambda w: any(len(f.get("copies") or []) < 2 for f in w["files"]),
}


def flagged(work: dict) -> dict:
    """The work with the flags its files call for, and the flags that say something else kept."""
    kept = [f for f in work.get("flags") or [] if f not in FROM_FILES]
    flags = sorted(kept + [f for f, holds in FROM_FILES.items() if holds(work)])
    return work if set(flags) == set(work.get("flags") or []) else {**work, "flags": flags}


# A file fetched from one of these is a repository's copy of an article, not the publisher's own.
REPOSITORY_COPY = ("europepmc.org", "ncbi.nlm.nih.gov", "pmc.ncbi.nlm.nih.gov", "ftp.ncbi.nlm.nih.gov")


def held_since(inventory: dict | None) -> dict[str, int]:
    """The first version of an object that held each file."""
    since: dict[str, int] = {}
    for v in sorted((inventory or {}).get("versions", {}), key=lambda v: int(v[1:])):
        for sha in inventory["versions"][v]["state"]:
            since.setdefault(sha, int(v[1:]))
    return since


# The version of the paper an address names: v2 at the end of an arXiv id, or of a bioRxiv or medRxiv DOI.
VERSION_NAMED = re.compile(
    r"arxiv\.org/(?:abs|pdf|html)/[^?#]*?\d[vV](\d+)(?:\.pdf)?/?(?:[?#]|$)"
    r"|(?:bio|med)rxiv\.org/[^?#]*?10\.\d{4,9}/[^/?#]*?\d[vV](\d+)(?:[./?#]|$)"
)
PREPRINT_HOSTS = frozenset({"arxiv.org", "biorxiv.org", "medrxiv.org"})


def version_named(origin: str | None) -> int | None:
    m = VERSION_NAMED.search(origin or "")
    return int(m.group(1) or m.group(2)) if m else None


def versions_apart(files: list[dict]) -> dict[str, float]:
    """sha256 -> how late a version of the paper each file of one role is, where any address names
    one. A preprint file whose address names none is older than every version fetched after it, and
    just later than the latest version fetched before it or with it; non-preprint hosts get 0."""
    named = {f["sha256"]: version_named(f.get("origin")) for f in files}
    if not any(named.values()):
        return {}
    out = {}
    for f in files:
        n, at = named[f["sha256"]], f.get("first_seen_at") or ""
        if n is None:
            host = (urlsplit(f.get("origin") or "").hostname or "").removeprefix("www.")
            if host in PREPRINT_HOSTS:
                before = [
                    named[g["sha256"]]
                    for g in files
                    if named[g["sha256"]] and at and (g.get("first_seen_at") or "9") <= at
                ]
                n = max(before) + 0.5 if before else 0
            else:
                n = 0
        out[f["sha256"]] = n
    return out


def one_default(work: dict, inventory: dict | None) -> dict:
    """The work with exactly one file of each full-text role left without `second_copy` (rule A37):
    the latest version of the paper, where the addresses name versions; then the one the work held
    first; of those, the publisher's before a repository's copy; then the one fetched first, by its
    recorded date; then the smaller sha256. The mark says only that a file is not the one a reader
    takes by default."""
    since = held_since(inventory)
    later = max(since.values(), default=0) + 1
    version: dict[str, float] = {}
    for role in FULL_TEXT:
        version.update(versions_apart([f for f in work["files"] if f["role"] == role]))

    def order(f: dict) -> tuple:
        host = (urlsplit(f.get("origin") or "").hostname or "").removeprefix("www.")
        fetched = f.get("first_seen_at")
        return (-version.get(f["sha256"], 0), since.get(f["sha256"], later), host in REPOSITORY_COPY,
                fetched is None, fetched or "", f["sha256"])  # fmt: skip

    # a default named by an approved list (rule A40) outranks the order, while the file has the role
    first = {}
    for f in sorted((f for f in work["files"] if f["role"] in FULL_TEXT), key=lambda f: (not f.get("default_because"), order(f))):
        first.setdefault(f["role"], f["sha256"])
    files = []
    for f in work["files"]:
        chosen = f.get("default_because") if first.get(f["role"]) == f["sha256"] else None
        rest = {k: v for k, v in f.items() if k not in ("second_copy", "default_because")} | ({"default_because": chosen} if chosen else {})
        files.append({**rest, "second_copy": True} if first.get(f["role"], f["sha256"]) != f["sha256"] else rest)
    return work if files == work["files"] else {**work, "files": files}


def fetched_before_default(work: dict, marked: dict) -> bool:
    """Whether a marked file was fetched before its work's default of that role."""
    default = next(f for f in work["files"] if f["role"] == marked["role"] and not f.get("second_copy"))
    return (marked.get("first_seen_at") or "9") < (default.get("first_seen_at") or "9")


def texts_apart(works: list[dict]) -> list[dict]:
    """Works where two full texts of one role, both counted, differ by more than a fifth in words:
    listed for a look, since one may be another version of the paper and not a second copy."""
    out = []
    for w in works:
        for role in FULL_TEXT:
            counted = [(f["check"]["words"], f["sha256"]) for f in w["files"] if f["role"] == role and (f.get("check") or {}).get("words")]
            if len(counted) > 1 and min(counted)[0] * 5 < max(counted)[0] * 4:
                out.append({"work_id": w["work_id"], "role": role, "words": {sha: n for n, sha in sorted(counted)}})
    return out


def without_new_code(works: list[dict], archived: dict[str, dict]) -> tuple[list[dict], list[dict]]:
    """The works without code copied from a code host that the archive does not hold yet, and what
    was left out. The archive records where that code is; what it already holds stays."""
    kept, refused = [], []
    for w in works:
        held = archived[w["work_id"]]["inventory"]["manifest"] if w["work_id"] in archived else {}
        code = [f for f in w["files"] if f["sha256"] not in held and program_source.copied_from_a_code_host(f.get("origin"))]
        refused += [{"work_id": w["work_id"], "sha256": f["sha256"], "origin": f["origin"]} for f in code]
        files = [f for f in w["files"] if f not in code]
        if files or not code or held or w.get("code_repositories"):
            kept.append({**w, "files": files})
    return kept, refused


def migrate(works: list[dict], objects: Path, existing: Path | None, out: Path, created: str, message: str,
            extras: list[dict] = ()) -> dict:
    archived = load_archive(existing)
    all_works, refused_code = without_new_code(merge(works, list(extras), archived), archived)
    all_works = [one_default(flagged(w), archived[w["work_id"]]["inventory"] if w["work_id"] in archived else None) for w in all_works]
    paths = {w["work_id"]: archived[w["work_id"]]["path"] if w["work_id"] in archived
             else crate.object_path(w["work_id"], w["kind"]) for w in all_works}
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
    work_rows, file_rows, gone_rows, merged_rows = [], [], [], []
    for w in all_works:
        held = archived.get(w["work_id"])
        previous = held["inventory"] if held else None
        # a withdrawn file's name stays taken, so no later file is mistaken for it
        was = {entry["sha256"]: entry["name"] for entry in w.get("withdrawn") or []}
        # a file whose role this build corrects is named again by its new role; every other name stays
        roles_held = {f["sha256"]: f["role"] for f in held["work"]["files"]} if held else {}
        renamed = {f["sha256"] for f in w["files"] if "role_was" in f and roles_held.get(f["sha256"], f["role"]) != f["role"]}
        kept = {sha: name for sha, name in (held["names"] if held else {}).items() if sha not in renamed}
        names = crate.file_names(w["files"], {**was, **kept})
        state, absent = {}, []
        for f in w["files"]:
            data = f["sha256"] if previous and f["sha256"] in previous["manifest"] else read_object(objects, f["sha256"])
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
            "licences": licences,
            "flags": w.get("flags") or [],
            **({"code_repositories": w["code_repositories"]} if w.get("code_repositories") else {}),
            **({"also_known_as": sorted(m["work_id"] for m in w["merged_from"])} if w.get("merged_from") else {}),
        })
        merged_rows += [{**m, "into": w["work_id"]} for m in w.get("merged_from") or []]
        gone_rows += [{"work_id": w["work_id"], **entry} for entry in w.get("withdrawn") or []]
        for f in w["files"]:
            file_rows.append({
                "sha256": f["sha256"], "work_id": w["work_id"], "name": names[f["sha256"]],
                "path": f"{base}/{inventory['manifest'][f['sha256']][0]}", "role": f["role"],
                "media_type": f["media_type"], "bytes": f["bytes"], "origin": f.get("origin"),
                "licence": f.get("licence"),
                **{k: f[k] for k in ("unpacked_from", "not_unpacked", "role_was", "second_copy", "default_because") if f.get(k)},
                **({"packed_kind": f["packed_kind"]} if f.get("packed_kind") not in (None, "none") else {}),
            })
    work_rows.sort(key=lambda r: r["work_id"])
    file_rows.sort(key=lambda r: (r["work_id"], r["name"]))
    (index / "works.jsonl").write_text("".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in work_rows))
    (index / "files.jsonl").write_text("".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in file_rows))
    gone_rows.sort(key=lambda r: (r["work_id"], r["name"]))
    (index / "withdrawn.jsonl").write_text("".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in gone_rows))
    merged_rows.sort(key=lambda r: r["work_id"])
    (index / "merged.jsonl").write_text("".join(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n" for r in merged_rows))
    several = {(r["work_id"], r["role"]) for r in file_rows if r.get("second_copy")}
    report = {
        "built_at": created, "message": message, "first_run": first,
        "works": len(all_works), "indexed_works": len(work_rows), "outcome": dict(sorted(outcome.items())),
        "by_kind": dict(sorted(collections.Counter(r["kind"] for r in work_rows).items())),
        "files": len(file_rows), "distinct_files": len({r["sha256"] for r in file_rows}),
        "bytes": sum(r["bytes"] for r in {r["sha256"]: r for r in file_rows}.values()),
        "flags": dict(sorted(collections.Counter(f for r in work_rows for f in r["flags"]).items())),
        "missing_bytes": missing,
        "program_source_refused": refused_code,
        "packed_files": sum(1 for r in file_rows if r.get("packed_kind")),
        "members_filed": sum(1 for r in file_rows if r.get("unpacked_from")),
        "left_packed": [{k: r[k] for k in ("work_id", "sha256", "name", "packed_kind", "not_unpacked")}
                        for r in file_rows if r.get("not_unpacked")],
        "withdrawn": dict(sorted(collections.Counter(r["reason"] for r in gone_rows).items())),
        "merged": dict(sorted(collections.Counter(r["reason"] for r in merged_rows).items())),
        "roles_corrected": sum(1 for r in file_rows if r.get("role_was")),
        # Rule A37: files that are not their work's default of a full-text role, and the works to look at.
        "second_copies": sum(1 for r in file_rows if r.get("second_copy")),
        "defaults": {f"{r['work_id']} {r['role']}": r["name"] for r in file_rows
                     if not r.get("second_copy") and (r["work_id"], r["role"]) in several},
        "defaults_not_fetched_first": sorted(f"{w['work_id']} {f['role']}" for w in all_works for f in w["files"]
                                             if f.get("second_copy") and fetched_before_default(w, f)),
        "texts_apart": texts_apart(all_works),
        "defaults_by_list": dict(sorted(collections.Counter(r["default_because"] for r in file_rows if r.get("default_because")).items())),
        # What the byte check said of each file held as an article (rule A33); "none" was never checked.
        "article_checks": dict(sorted(collections.Counter(
            (f.get("check") or {}).get("verdict") or "none"
            for w in all_works for f in w["files"] if f["role"].startswith("article-")).items())),
        "flags_before": dict(sorted(collections.Counter(f for a in archived.values() for f in a["work"]["flags"]).items())),
        "described_from": dict(sorted(collections.Counter(w.get("described_from") or "source record" for w in all_works
                                                           if w["kind"] == "paper").items())),
        "works_with_code_repositories": sum(1 for r in work_rows if r.get("code_repositories")),
        "unindexed": unindexed(objects, {f["sha256"] for w in all_works for f in w["files"]} | withdrawn_shas(all_works)),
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
    ap.add_argument("--extras", type=Path, help="works to file beside the index's (kb/archive/ingest.py)")
    ap.add_argument("--allow-missing", action="store_true", help="exit 0 even when some works' bytes are missing")
    args = ap.parse_args()
    works = works_build.build(*works_build.load(args.root))
    message = args.message or f"Built from the archive index at rewire-benchmark-data {commit(args.root)[:12]}"
    extras = [json.loads(x) for x in args.extras.read_text().splitlines() if x.strip()] if args.extras else []
    report = migrate(works, args.objects, args.existing, args.out, args.created, message, extras)
    summary = {k: v for k, v in report.items() if k not in ("missing_bytes", "unindexed")}
    summary["works_missing_bytes"] = len(report["missing_bytes"])
    summary["unindexed"] = len(report["unindexed"])
    print(json.dumps(summary, indent=1, sort_keys=True))
    return 0 if args.allow_missing or not report["missing_bytes"] else 1


if __name__ == "__main__":
    sys.exit(main())

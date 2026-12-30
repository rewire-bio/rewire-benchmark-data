#!/usr/bin/env python3
"""File what is waiting into the archive: inbox uploads, and flat-store objects no work describes.

Writes the works to add as JSON lines for `migrate.py --extras`, puts each inbox file's bytes in the
object folder migrate reads (as <sha256>.gz), and writes one ingest-report.json per upload, which
marks it done: an upload that has a report is not read again.

    python kb/archive/ingest.py --inbox <copy of the bucket's inbox/> --objects <flat store copy> \
        --existing <archive inventories and metadata> --extras <out.jsonl> --reports <dir>

An upload (docs/design/paper-archive.md, "Intake") is a folder with its files and an upload.json
written last. A file whose role_hint says it is the article must pass the byte check
(kb/works/check_bytes.py), or it is filed as a landing page or other file, never as the article.
An upload with no work id and no DOI in its article is refused and stays in the inbox.

Flat-store objects that no work lists are filed too: one whose first 4 KB name the DOI of a work
already known is added to that work as an `other` file; the rest become `unidentified` works
(`unidentified/sha256/<hex>`), with any DOI seen in them recorded, so nothing stored is left
outside the archive.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(ROOT / "kb" / "works"))
import build as works_build  # noqa: E402
import check_bytes  # noqa: E402
import migrate  # noqa: E402
import program_source  # noqa: E402

DOI = re.compile(rb"\b10\.\d{4,9}/[^\s\"'<>)\]\\},&]+")
ARTICLE_HINTS = {"article-pdf", "article-xml", "article-html", "preprint"}
PAPER_SCHEMES = {"doi", "arxiv", "pmc", "acl", "pmlr"}


def normalise(work_id: str) -> str:
    """A work id as kb/works/build.py writes it."""
    scheme, _, rest = work_id.strip().partition(":")
    scheme = scheme.lower()
    if scheme == "doi":
        return works_build.work_key({"doi": rest})[1]
    if scheme == "arxiv":
        return "arxiv:" + re.sub(r"v\d+$", "", rest)
    if scheme == "pmc":
        return "pmc:" + rest.upper()
    if scheme == "acl":
        return "acl:" + (rest.upper() if "-" in rest and "." not in rest else rest.lower())
    if scheme == "pmlr":
        return "pmlr:" + rest.lower()
    if scheme in ("github", "huggingface", "url"):
        return f"{scheme}:{rest.lower()}"  # one spelling, as works_build writes it: two would share a folder
    return f"{scheme}:{rest}"


def kind_of(work_id: str) -> str:
    scheme = work_id.split(":", 1)[0]
    return "paper" if scheme in PAPER_SCHEMES else "repository" if scheme in ("github", "huggingface") else "other"


def doi_in(data: bytes, limit: int) -> str | None:
    m = DOI.search(data[:limit])
    if not m:
        return None
    doi = m.group(0).decode("utf-8", "replace").rstrip(".,;:")
    return re.sub(r"(\.full\.pdf|\.full|\.pdf)$", "", doi, flags=re.I)


def check(data: bytes, media: str) -> tuple[str, int]:
    if media == "application/pdf":
        return check_bytes.check_pdf(data)
    if "xml" in media:
        return check_bytes.check_xml(data)
    if media == "text/html":
        return check_bytes.check_html(data)
    return "not-an-article", 0


def role_for(hint: str | None, media: str, verdict: str) -> str:
    if hint in ARTICLE_HINTS:
        if verdict == "ok":
            if hint == "preprint":
                return "preprint"
            return {"application/pdf": "article-pdf", "text/html": "article-html"}.get(
                media, "article-xml" if "xml" in media else "other")
        return "landing-page" if media == "text/html" else "other"
    return hint if hint in ("supplement", "metadata", "abstract", "landing-page") else "other"


def put_object(objects: Path, data: bytes) -> str:
    sha = migrate.ocfl.sha256(data)
    path = objects / f"{sha}.gz"
    if not path.exists():
        path.write_bytes(gzip.compress(data))
    return sha


NO_CODE = "code is not copied from a code host: name the repository in code_repositories"


def ingest_upload(folder: Path, rel: str, objects: Path, now: str) -> tuple[dict | None, dict]:
    """(work to add or None, report) for one inbox upload."""
    meta = json.loads((folder / "upload.json").read_text())
    files, refused, blobs = [], [], {}
    for entry in meta.get("files") or []:
        path = folder / entry["name"]
        if not path.is_file() or ".." in Path(entry["name"]).parts:
            refused.append({"name": entry["name"], "reason": "file not in the upload"})
            continue
        if program_source.copied_from_a_code_host(entry.get("url")):
            refused.append({"name": entry["name"], "reason": NO_CODE})
            continue
        data = path.read_bytes()
        media = migrate.sniff(data)
        verdict, words = check(data, media) if entry.get("role_hint") in ARTICLE_HINTS else ("not-checked", 0)
        sha = migrate.ocfl.sha256(data)
        blobs[sha] = data
        role = role_for(entry.get("role_hint"), media, verdict)
        name = Path(entry["name"]).name
        if role == "other" and (works_build.SUPPLEMENT.search(name) or works_build.DATA_EXT.search(name)):
            role = "supplement"
        files.append({"sha256": sha, "role": role, "media_type": media,
                      "bytes": len(data), "origin": entry.get("url"), "first_seen_at": entry.get("retrieved_at") or now,
                      "licence": entry.get("licence"), "licence_evidence": entry.get("licence_evidence"),
                      "copies": ["r2"], "source_ids": [], "identified_by": "inbox:" + rel,
                      "check": None if verdict == "not-checked" else {"verdict": verdict, "words": words},
                      "name_hint": re.sub(r"\.[^./]+$", "", Path(entry["name"]).name)})
    work_id = meta.get("work_id")
    if not work_id:
        for f in files:
            if f["role"].startswith("article") or f["role"] == "preprint":
                doi = doi_in(blobs[f["sha256"]], 20000)
                if doi:
                    work_id = "doi:" + doi
                    break
    report = {"upload": rel, "ingested_at": now, "files": [
        {k: f[k] for k in ("sha256", "role", "media_type", "bytes", "check")} for f in files], "refused_files": refused}
    repos = [{"url": r["url"], "relation": r.get("relation", "mentioned")} for r in meta.get("code_repositories") or []
             if isinstance(r, dict) and r.get("url")]
    if not work_id or not (files or repos):
        report.update(status="refused", reason="no work id and no DOI in an article file" if files else "no files")
        return None, report
    work_id = normalise(work_id)
    for data in blobs.values():
        put_object(objects, data)
    report.update(status="filed", work_id=work_id)
    work = {"work_id": work_id, "kind": kind_of(work_id), "title": meta.get("title"), "year": None,
            "flags": [], "versions": [], "files": files}
    if repos:
        work["code_repositories"] = repos
        report["code_repositories"] = len(repos)
    return work, report


def file_unindexed(objects: Path, indexed: set[str], known: set[str], now: str) -> list[dict]:
    """Works for the flat-store objects no work lists."""
    out: dict[str, dict] = {}
    for row in migrate.unindexed(objects, indexed):
        data = migrate.read_object(objects, row["sha256"]) or b""
        doi = doi_in(data, 4096)
        wid = normalise("doi:" + doi) if doi else None
        f = {"sha256": row["sha256"], "media_type": row["media_type"], "bytes": row["bytes"], "origin": None,
             "first_seen_at": now, "copies": ["r2"], "source_ids": [], "doi_seen": row["doi_seen"]}
        if wid in known:
            f.update(role="other", identified_by="doi-in-first-4kb")
            work = out.setdefault(wid, {"work_id": wid, "kind": kind_of(wid), "title": None, "year": None,
                                        "flags": [], "versions": [], "files": []})
        else:
            f.update(role="unidentified", identified_by="none")
            wid = "sha256:" + row["sha256"]
            work = out.setdefault(wid, {"work_id": wid, "kind": "unidentified", "title": f"Unidentified {row['media_type']} object",
                                        "year": None, "flags": ["origin-unknown"], "versions": [], "files": []})
        work["files"].append(f)
    return list(out.values())


def run(works: list[dict], inbox: Path | None, objects: Path, existing: Path | None, reports: Path, now: str) -> list[dict]:
    extras = []
    if inbox and inbox.is_dir():
        for upload in sorted(inbox.rglob("upload.json")):
            folder = upload.parent
            rel = "inbox/" + folder.relative_to(inbox).as_posix()
            if (folder / "ingest-report.json").exists():
                continue
            try:
                work, report = ingest_upload(folder, rel, objects, now)
            except (AttributeError, KeyError, TypeError, ValueError) as error:
                # One bad upload is refused with its reason; it must not stop the others.
                work, report = None, {"upload": rel, "ingested_at": now, "files": [], "refused_files": [], "status": "refused",
                                      "reason": f"upload.json does not follow the format: {type(error).__name__}: {error}"}
            target = reports / folder.relative_to(inbox) / "ingest-report.json"
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(json.dumps(report, indent=1, sort_keys=True) + "\n")
            if work:
                extras.append(work)
    archived = migrate.load_archive(existing)
    known = {w["work_id"] for w in works} | set(archived) | {w["work_id"] for w in extras}
    indexed = ({f["sha256"] for w in works for f in w["files"]} | {f["sha256"] for w in extras for f in w["files"]}
               | {f["sha256"] for a in archived.values() for f in a["work"]["files"]}
               | migrate.withdrawn_shas([a["work"] for a in archived.values()]))
    return extras + file_unindexed(objects, indexed, known, now)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--inbox", type=Path)
    ap.add_argument("--objects", type=Path, required=True)
    ap.add_argument("--existing", type=Path)
    ap.add_argument("--extras", type=Path, required=True)
    ap.add_argument("--reports", type=Path, required=True)
    ap.add_argument("--now", default=dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"))
    args = ap.parse_args()
    works = works_build.build(*works_build.load(args.root))
    extras = run(works, args.inbox, args.objects, args.existing, args.reports, args.now)
    args.extras.write_text("".join(json.dumps(w, sort_keys=True, ensure_ascii=False) + "\n" for w in extras))
    reports = [json.loads(p.read_text()) for p in args.reports.rglob("ingest-report.json")]
    print(json.dumps({"uploads_filed": sum(r["status"] == "filed" for r in reports),
                      "uploads_refused": sum(r["status"] == "refused" for r in reports),
                      "works_added_or_extended": len(extras),
                      "unidentified_works": sum(w["kind"] == "unidentified" for w in extras)}, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

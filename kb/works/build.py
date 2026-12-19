#!/usr/bin/env python3
"""One manifest per work, built from the source records and the archive index.

The archive stores exact bytes by sha256 (data/archive/objects) and links each object to source
records (data/entities/sources.jsonl). Nothing groups them by work. This groups every source record
into a work, lists the work's versions and files with their role, checksum, licence, retrieval date
and copies, and flags what an archive of primary sources should not have: no full text, a file that
looks like a landing page, no licence, a single copy, a source record with no stored file.

A paper is identified by DOI (preprint version suffix dropped), else arXiv id, else PMC id. A
repository is identified by host and owner/name. Anything else is its own work, keyed by URL.

    python kb/works/build.py            # writes data/archive/works.jsonl and works-report.json
    python kb/works/build.py --check    # fails if the committed report is out of date

works.jsonl is rebuilt on demand and not committed: it changes with every new source record. The
report is committed as the dated count; its inputs_sha256 says which store it was built from.
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SOURCES = "data/entities/sources.jsonl"
OBJECTS = "data/archive/objects"
WORKS = "data/archive/works.jsonl"
REPORT = "data/archive/works-report.json"

PREPRINT = ("10.1101/", "10.64898/", "10.21203/")
FULL_TEXT = {"article-xml", "article-pdf", "article-html"}
SUPPLEMENT = re.compile(r"supp|media-\d|moesm|_si_|appendix|additional[-_ ]file|data[-_ ]?files?[-_ ]?s?\d"
                        r"|[-_](?:s|table[-_ ]?s|fig(?:ure)?[-_ ]?s|movie[-_ ]?s)\d{1,3}(?=[-_.]|$)", re.I)
# Data files a paper carries are its supplements, whatever media type the host sent (S3 says octet-stream).
DATA_EXT = re.compile(r"\.(zip|xlsx|xlsm|xls|csv|tsv|docx?|pptx?|bed|vcf|ipynb|tar|tgz|gz|7z|rar|mp4|avi|mov)$", re.I)
PMC_ARTICLE = re.compile(r"pmc-oa-opendata\.s3\.amazonaws\.com/PMC\d+\.\d+/PMC\d+\.\d+\.(pdf|xml|txt)$")
LANDING = re.compile(r"arxiv\.org/abs/|doi\.org/|/content/[^?]*v\d+$|/content/[^?]*v\d+\?|pubmed\.ncbi", re.I)


def work_key(attrs: dict) -> tuple[str, str]:
    """(kind, id) of the work a source record belongs to."""
    blob = " ".join(str(attrs.get(k) or "") for k in ("doi", "url", "artifact_url"))
    doi = (attrs.get("doi") or "").strip().lower()
    doi = re.sub(r"^https?://(dx\.)?doi\.org/", "", doi)
    if not doi:
        m = re.search(r"(10\.(?:1101|64898)/[\d.]+\d)", blob)
        doi = m.group(1) if m else ""
    m = re.match(r"10\.48550/arxiv\.(\d{4}\.\d{4,5})", doi) or re.search(r"arxiv\.org/(?:abs|pdf|html)/(\d{4}\.\d{4,5})", blob)
    if m:
        return "paper", f"arxiv:{m.group(1)}"
    if doi:
        doi = re.sub(r"/?v\d+$", "", doi) if doi.startswith(PREPRINT) else doi
        return "paper", "doi:" + re.sub(r"^(10\.7554/elife\.\d+)\.\d+$", r"\1", doi)
    m = re.search(r"PMC\d+", blob)
    if m:
        return "paper", f"pmc:{m.group(0)}"
    url = attrs.get("url") or attrs.get("artifact_url") or ""
    m = re.match(r"https?://(?:raw\.)?(github|githubusercontent)\.com/([^/]+/[^/#?]+)", url)
    if m:
        return "repository", "github:" + m.group(2).removesuffix(".git").lower()
    m = re.match(r"https?://huggingface\.co/((?:datasets/|spaces/)?[^/]+/[^/#?]+)", url)
    if m:
        return "repository", "huggingface:" + m.group(1).lower()
    return "other", "url:" + re.sub(r"^https?://", "", url).rstrip("/").lower()


def file_role(obj: dict, kind: str) -> str:
    media, origin = obj["media_type"].lower(), obj["origin"]
    if kind != "paper":
        return "file"
    path = (origin or "").split("?", 1)[0].removesuffix("/content")
    name = path.rsplit("/", 1)[-1]
    if (SUPPLEMENT.search(name) or "/suppl" in path or DATA_EXT.search(name) or "zip" in media or "spreadsheet" in media
            or "csv" in media or "tab-separated" in media
            or ("pmc-oa-opendata" in path and not PMC_ARTICLE.search(path) and "/PMC" in path)):
        return "supplement"
    if "xml" in media and "atom" not in media:
        return "abstract" if "db=pubmed" in origin else "article-xml"
    if media == "application/pdf":
        return "article-pdf"
    if media == "text/html":
        return "landing-page" if LANDING.search(origin) else "article-html"
    return "metadata" if "json" in media or "atom" in media else "other"


def load(root: Path) -> tuple[list[dict], dict[str, dict]]:
    sources = [json.loads(x) for x in (root / SOURCES).read_text().splitlines() if x.strip()]
    objects = {}
    for path in sorted((root / OBJECTS).glob("*.jsonl")):
        for line in path.read_text().splitlines():
            if line.strip():
                obj = json.loads(line)
                objects[obj["sha256"]] = obj
    return sources, objects


def build(sources: list[dict], objects: dict[str, dict]) -> list[dict]:
    by_source = collections.defaultdict(list)
    for obj in objects.values():
        for sid in obj.get("source_ids") or []:
            by_source[sid].append(obj["sha256"])
    groups = collections.defaultdict(list)
    for rec in sources:
        groups[work_key(rec.get("attributes") or {})].append(rec)
    works = []
    for (kind, wid), recs in sorted(groups.items()):
        recs.sort(key=lambda r: r["id"])
        shas, unstored = set(), []
        for rec in recs:
            own = set(by_source.get(rec["id"], []))
            artifact = (rec.get("attributes") or {}).get("artifact_sha256")
            if artifact in objects:
                own.add(artifact)
            if not own:
                unstored.append(rec["id"])
            shas |= own
        files = []
        for sha in sorted(shas):
            o = objects[sha]
            files.append({
                "sha256": sha, "role": file_role(o, kind), "media_type": o["media_type"], "bytes": o["bytes"],
                "origin": o["origin"], "first_seen_at": o.get("first_seen_at"), "licence": o.get("observed_licence"),
                "tier": o.get("archive_tier"), "visibility": o.get("visibility"),
                "copies": [o.get("store"), *(o.get("mirrors") or [])],
                "source_ids": sorted(set(o.get("source_ids") or []) & {r["id"] for r in recs}),
            })
        roles = {f["role"] for f in files}
        flags = []
        if kind == "paper" and not roles & FULL_TEXT:
            flags.append("no-full-text")
        if "landing-page" in roles:
            flags.append("landing-page-stored")
        if unstored:
            flags.append("source-record-without-file")
        if any(not f["licence"] for f in files):
            flags.append("licence-missing")
        if any(len(f["copies"]) < 2 for f in files):
            flags.append("single-copy")
        works.append({
            "work_id": wid, "kind": kind,
            "title": next((r["name"] for r in recs if r.get("name")), None),
            "year": next((r["attributes"]["year"] for r in recs if (r.get("attributes") or {}).get("year")), None),
            "versions": [{
                "source_id": r["id"], "status": r.get("status"), "version": (r.get("attributes") or {}).get("version"),
                "publication_status": (r.get("attributes") or {}).get("publication_status"),
                "url": (r.get("attributes") or {}).get("url"), "doi": (r.get("attributes") or {}).get("doi"),
                "retrieved_at": (r.get("attributes") or {}).get("retrieved_at"),
                "licence": (r.get("attributes") or {}).get("licence"),
                "stored": r["id"] not in unstored,
            } for r in recs],
            "files": files, "flags": flags,
        })
    return works


def report(works: list[dict], inputs_sha256: str) -> dict:
    out = {"inputs_sha256": inputs_sha256, "works": len(works), "by_kind": {}}
    for kind in ("paper", "repository", "other"):
        ws = [w for w in works if w["kind"] == kind]
        out["by_kind"][kind] = {
            "works": len(ws), "source_records": sum(len(w["versions"]) for w in ws),
            "files": len({f["sha256"] for w in ws for f in w["files"]}),
            "flags": dict(sorted(collections.Counter(f for w in ws for f in w["flags"]).items())),
        }
    papers = [w for w in works if w["kind"] == "paper"]
    combos = collections.Counter("+".join(sorted({f["role"] for f in w["files"]} & FULL_TEXT)) or "none" for w in papers)
    out["paper_full_text"] = dict(sorted(combos.items()))
    out["papers_with_supplement"] = sum(1 for w in papers if any(f["role"] == "supplement" for f in w["files"]))
    out["papers_with_several_source_records"] = sum(1 for w in papers if len(w["versions"]) > 1)
    return out


def inputs_hash(root: Path) -> str:
    h = hashlib.sha256()
    for path in [root / SOURCES, *sorted((root / OBJECTS).glob("*.jsonl"))]:
        h.update(path.name.encode() + b"\0" + path.read_bytes())
    return h.hexdigest()


def render(root: Path) -> tuple[str, str]:
    works = build(*load(root))
    lines = "".join(json.dumps(w, sort_keys=True, ensure_ascii=False) + "\n" for w in works)
    return lines, json.dumps(report(works, inputs_hash(root)), indent=1, sort_keys=True) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", type=Path, default=ROOT)
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    works, rep = render(args.root)
    if args.check:
        if not (args.root / REPORT).is_file() or (args.root / REPORT).read_text() != rep:
            print(f"{REPORT} is out of date, run python kb/works/build.py")
            return 1
        return 0
    (args.root / WORKS).write_text(works)
    (args.root / REPORT).write_text(rep)
    print(rep)
    return 0


if __name__ == "__main__":
    sys.exit(main())

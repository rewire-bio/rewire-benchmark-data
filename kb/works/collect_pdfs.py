#!/usr/bin/env python3
"""Collect the PDF of every paper the archive holds only as Europe PMC or PMC XML.

A paper held as both XML and PDF tests a PDF reader for free: its XML tables are the truth for the
same tables in the PDF (kb/experiments/pdf_vs_xml.py). Most papers are held as XML only. This lists
them from data/archive/works.jsonl, downloads each PDF from the PMC Open Access bucket that NCBI
publishes on AWS (the Europe PMC render endpoint refuses scripted requests), checks that the bytes are a
PDF, and hands the file to `archive adopt`, which stores it under the paper's existing source
record with a fetch receipt. No source record is added and nothing already stored is changed.
It runs as a step of .github/workflows/archive-upload.yml, which then uploads and records the rows.

    python kb/works/build.py && python kb/works/collect_pdfs.py --list          # what would be fetched
    python kb/works/collect_pdfs.py --out <dir> --limit 5                       # fetch and adopt
"""
from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUCKET = "https://pmc-oa-opendata.s3.amazonaws.com"
USER_AGENT = "rewire-benchmark-data/1.0"


def pmcid_of(origin: str) -> str | None:
    m = re.search(r"/rest/(PMC\d+)/fullTextXML", origin) or re.search(r"(PMC\d+)", origin)
    if m:
        return m.group(1)
    m = re.search(r"efetch\.fcgi\?.*db=pmc.*[?&]id=(\d+)", origin)
    return f"PMC{m.group(1)}" if m else None


def candidates(works: list[dict]) -> list[dict]:
    """Papers with an article XML that names a PMC id and no article PDF, one entry each."""
    out = []
    for w in works:
        roles = {f["role"] for f in w["files"]}
        if w["kind"] != "paper" or "article-pdf" in roles:
            continue
        for f in sorted(w["files"], key=lambda f: f["sha256"]):
            pmcid = pmcid_of(f["origin"]) if f["role"] == "article-xml" else None
            if pmcid and f["source_ids"]:
                out.append({"work_id": w["work_id"], "pmcid": pmcid, "source_id": f["source_ids"][0]})
                break
    return out


def pdf_url(pmcid: str, fetch) -> str | None:
    """The article PDF of the paper's latest version in the bucket: <PMCID>.<n>/<PMCID>.<n>.pdf."""
    _, _, listing = fetch(f"{BUCKET}/?list-type=2&prefix={pmcid}.")
    versions = [int(n) for n in re.findall(rf"<Key>{pmcid}\.(\d+)/{pmcid}\.\1\.pdf</Key>", listing.decode("utf-8", "replace"))]
    return f"{BUCKET}/{pmcid}.{max(versions)}/{pmcid}.{max(versions)}.pdf" if versions else None


def download(url: str, timeout: int = 60) -> tuple[int | None, str | None, bytes]:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.headers.get("Content-Type"), resp.read()
    except Exception as exc:  # a paper with no PDF must not stop the rest
        return getattr(exc, "code", None), None, b""


def adopt(path: Path, paper: dict, status: int | None, root: Path) -> bool:
    cmd = ["npm", "run", "-s", "archive", "--", "adopt", "--file", str(path), "--source-id", paper["source_id"],
           "--origin", paper["url"], "--media-type", "application/pdf", "--receipt",
           "--http-status", str(status or 200), "--content-type", "application/pdf", "--route", "direct"]
    return subprocess.run(cmd, cwd=root, stdout=subprocess.DEVNULL).returncode == 0


def collect(papers: list[dict], out: Path, fetch=download, store=adopt, delay: float = 0.2, root: Path = ROOT) -> dict:
    out.mkdir(parents=True, exist_ok=True)
    counts = {"papers": len(papers), "stored": 0, "not_in_bucket": 0, "not_a_pdf": 0, "adopt_failed": 0}
    for i, paper in enumerate(papers):
        if i:
            time.sleep(delay)
        url = pdf_url(paper["pmcid"], fetch)
        if url is None:  # not in the open access subset
            counts["not_in_bucket"] += 1
            continue
        paper = {**paper, "url": url}
        status, _, raw = fetch(url)
        if not raw.startswith(b"%PDF"):
            counts["not_a_pdf"] += 1
            print(f"no PDF for {paper['work_id']} ({paper['pmcid']}): status {status}, {len(raw)} bytes")
            continue
        path = out / f"{paper['pmcid']}.pdf"
        path.write_bytes(raw)
        ok = store(path, paper, status, root)
        counts["stored" if ok else "adopt_failed"] += 1
    return counts


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--works", type=Path, default=ROOT / "data/archive/works.jsonl")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--limit", type=int)
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args(argv)
    works = [json.loads(x) for x in args.works.read_text().splitlines() if x.strip()]
    papers = candidates(works)[: args.limit]
    if args.list or not args.out:
        for p in papers:
            print(p["work_id"], p["pmcid"], p["source_id"], sep="\t")
        print(len(papers), "papers", file=sys.stderr)
        return 0
    counts = collect(papers, args.out)
    print(json.dumps(counts))
    return 1 if counts["adopt_failed"] else 0


if __name__ == "__main__":
    sys.exit(main())

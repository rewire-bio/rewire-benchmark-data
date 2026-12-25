#!/usr/bin/env python3
"""Build one paper's source folder (the extractor's layout) and its parser pre-pass.

    python kb/gold/v2/build_paper.py --work doi:10.1234/x --index <bucket index dir> \
        --objects <object cache> --out <work dir>

Reads the work from the bucket index and each file from <objects>/<sha[:2]>/<sha>.gz, one at a time.
Writes <out>/folders/<paper_id>/ and <out>/prepass/<paper_id>/{prepass.json, grid.jsonl}.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import sys
import zipfile
from pathlib import Path

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO))
sys.path.insert(0, str(REPO / "kb/gold"))

import grid  # noqa: E402
from kb.pipeline import works  # noqa: E402
from kb.pipeline.stages.extract import extractor  # noqa: E402


def paper_id(work_id: str) -> tuple[str, str]:
    doi = work_id.split(":", 1)[1].lower()
    if work_id.startswith("arxiv:"):
        doi = "10.48550/arxiv." + doi
    return "p" + hashlib.sha256(doi.encode()).hexdigest()[:12], doi


def office_extension(raw: bytes) -> str:
    """The index types some workbooks and documents as zip; name them by what they hold."""
    names = zipfile.ZipFile(io.BytesIO(raw)).namelist()
    if "xl/workbook.xml" in names:
        return "xlsx"
    if "word/document.xml" in names:
        return "docx"
    raise SystemExit("a zip that is neither a workbook nor a document")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--work", required=True)
    ap.add_argument("--index", required=True, type=Path)
    ap.add_argument("--objects", required=True, type=Path)
    ap.add_argument("--out", required=True, type=Path)
    a = ap.parse_args()

    known = works.from_repository()
    work = {w.work_id: w for w in works.from_index(a.index, known)}[a.work].model_dump()
    pid, doi = paper_id(a.work)
    folder = a.out / "folders" / pid
    folder.mkdir(parents=True, exist_ok=True)
    files = []
    for e in extractor().paper_files(work):
        raw = gzip.open(a.objects / e["sha256"][:2] / (e["sha256"] + ".gz")).read()
        path = e["path"]
        if e.get("unpacked_from_zip"):
            path = path.rstrip("/") + "." + office_extension(raw)
        (folder / path).parent.mkdir(parents=True, exist_ok=True)
        (folder / path).write_bytes(raw)
        source = next(f for f in work["files"] if f["sha256"] == e["sha256"])
        files.append({"sha256": e["sha256"], "role": e["role"], "media_type": e["media_type"],
                      "origin": source.get("origin"), "path": path})
    (folder / "manifest.json").write_text(json.dumps({"doi": doi, "files": files}, indent=1))

    summary, rows = grid.run(folder, doi)
    out = a.out / "prepass" / pid
    out.mkdir(parents=True, exist_ok=True)
    (out / "prepass.json").write_text(json.dumps(summary, indent=1, ensure_ascii=False) + "\n")
    with (out / "grid.jsonl").open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n")
    print(json.dumps({"paper_id": pid, "work_id": a.work, "doi": doi, "files": files,
                      "grid_sha256": summary["grid_sha256"], "grid_cells": len(rows)}))


if __name__ == "__main__":
    main()

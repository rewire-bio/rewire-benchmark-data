#!/usr/bin/env python3
"""Which archived article files are not the article, read from the archive's index and bytes.

Three faults, found by the pipeline's random batches (24 December 2026):

- `consent-page`: an article-html that is a publisher's cookie or consent page. check_bytes.py counts
  words, and such a page has enough of them; here the page fails when consent wording is dense. Such a
  page can name the paper (its address holds the DOI), so naming it does not clear the page. An
  article under a cookie banner has a few such words among thousands.
- `thin`: an article in markup with too few words to be the article (check_bytes.py's rule).
- `article-as-other`: a PDF filed under the role `other` whose first pages name the work's DOI or
  title, so it is the article and is read a second time.
- `preprint-as-article`: where a paper holds several article PDFs, one whose first pages print the
  DOI of a preprint and not the paper's own. It is the preprint, held as the article (rule A33,
  reason `preprint-of-the-paper`).

A paper whose every markup file fails and that holds an article PDF is listed as `read-the-pdf`: a
reader that prefers markup gets nothing from it. Reads only, and changes nothing.

    python kb/works/article_scan.py --index <dir> --keys             # the bucket keys to read
    python kb/works/article_scan.py --index <dir> --archive <dir>    # the faults, one line each, then counts
"""
from __future__ import annotations

import argparse
import io
import json
import logging
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import check_bytes  # noqa: E402

MARKUP = ("article-xml", "article-html")
CONSENT = re.compile(r"cookies?\b|consent|privacy (policy|preferences|choices)|accept all|manage preferences|"
                     r"personali[sz]ed (ads|advertising|content)|legitimate interest|our partners", re.I)
# Consent wording per thousand words from which a page is a consent page.
CONSENT_PER_THOUSAND = 4.0


# DOI prefixes of preprint servers: bioRxiv and medRxiv (old and new), arXiv, Research Square, ChemRxiv, Preprints.org, SSRN.
PREPRINT_PREFIXES = ("10.1101/", "10.64898/", "10.48550/", "10.21203/", "10.26434/", "10.20944/", "10.2139/")
DOI = re.compile(r"\b10\.\d{4,9}/[^\s\"'<>)\]]+")


def preprint_doi(text: str, work_id: str) -> str | None:
    """The first DOI of a preprint server the text prints that is not the work's own."""
    own = work_id.removeprefix("doi:").lower()
    for found in DOI.findall(text):
        doi = found.rstrip(".,;").lower()
        if doi.startswith(PREPRINT_PREFIXES) and doi != own and not own.startswith(doi) and not doi.startswith(own):
            return doi
    return None


def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def is_pdf(f: dict) -> bool:
    return "pdf" in (f.get("media_type") or "") or f["name"].lower().endswith(".pdf")


def to_read(works: list[dict], files: list[dict]) -> dict[str, list[dict]]:
    """work id -> the files to read: a paper's articles in markup, its PDFs filed as `other`, and
    its article PDFs when it holds several."""
    papers = {w["work_id"] for w in works if w["kind"] == "paper"}
    pdfs: dict[str, int] = {}
    for f in files:
        pdfs[f["work_id"]] = pdfs.get(f["work_id"], 0) + (f["role"] == "article-pdf")
    out: dict[str, list[dict]] = {}
    for f in files:
        several = f["role"] == "article-pdf" and pdfs[f["work_id"]] > 1
        if f["work_id"] in papers and (f["role"] in MARKUP or (f["role"] == "other" and is_pdf(f)) or several):
            out.setdefault(f["work_id"], []).append(f)
    return out


def text_of_html(raw: bytes) -> str:
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", raw.decode("utf-8", "replace"), flags=re.S | re.I)
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))


def first_pages(raw: bytes, pages: int = 2) -> str:  # pragma: no cover - reads a real PDF
    import pdfplumber

    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    try:
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            return " ".join(p.extract_text() or "" for p in pdf.pages[:pages])
    except Exception:
        return ""


def squeezed(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", text.lower())


def names_the_work(work: dict, text: str) -> bool:
    """The text holds the work's DOI, or its whole title of five words or more."""
    doi = work["work_id"].removeprefix("doi:") if work["work_id"].startswith("doi:") else None
    title = work.get("title") or ""
    return bool(doi and doi.lower() in text.lower()) or (len(title.split()) >= 5 and squeezed(title) in squeezed(text))


def check_html(raw: bytes) -> tuple[str, dict]:
    text = text_of_html(raw)
    n = len(text.split())
    density = 1000 * len(CONSENT.findall(text)) / max(n, 1)
    detail = {"words": n, "consent_per_thousand": round(density, 1)}
    if density >= CONSENT_PER_THOUSAND:
        return "consent-page", detail
    return ("ok" if n >= check_bytes.MIN_WORDS else "thin"), detail


def check(work: dict, f: dict, raw: bytes, pdf_text=first_pages) -> tuple[str, dict]:
    if f["role"] == "article-html":
        return check_html(raw)
    if f["role"] == "article-xml":
        verdict, n = check_bytes.check_xml(raw)
        return verdict, {"words": n}
    if f["role"] == "article-pdf":
        seen = preprint_doi(pdf_text(raw), work["work_id"])
        return ("preprint-as-article", {"doi_seen": seen}) if seen else ("ok", {})
    return ("article-as-other" if names_the_work(work, pdf_text(raw)) else "ok"), {}


def scan(index: Path, archive: Path, pdf_text=first_pages) -> dict:
    works, files = rows(index / "works.jsonl"), rows(index / "files.jsonl")
    has_pdf = {f["work_id"] for f in files if f["role"] == "article-pdf"}
    by_id = {w["work_id"]: w for w in works}
    report = {"files_read": 0, "not_read": 0, "faults": [], "read_the_pdf": []}
    for work_id, wanted in sorted(to_read(works, files).items()):
        verdicts = []
        for f in wanted:
            path = archive / f["path"]
            if not path.is_file():
                report["not_read"] += 1
                continue
            report["files_read"] += 1
            verdict, detail = check(by_id[work_id], f, path.read_bytes(), pdf_text)
            if f["role"] in MARKUP:
                verdicts.append(verdict)
            if verdict != "ok":
                report["faults"].append({"work_id": work_id, "verdict": verdict, "role": f["role"], "name": f["name"],
                                         "sha256": f["sha256"], "bytes": f["bytes"], "origin": f.get("origin"), **detail})
        if verdicts and "ok" not in verdicts and work_id in has_pdf:
            report["read_the_pdf"].append(work_id)
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--index", required=True, type=Path)
    ap.add_argument("--archive", type=Path, help="the folder that holds archive/")
    ap.add_argument("--keys", action="store_true", help="only print the bucket keys of the files to read")
    a = ap.parse_args(argv)
    if a.keys:
        wanted = to_read(rows(a.index / "works.jsonl"), rows(a.index / "files.jsonl"))
        print("\n".join(sorted(f["path"] for fs in wanted.values() for f in fs)))
        return 0
    if not a.archive:
        ap.error("--archive is needed unless --keys is given")
    report = scan(a.index, a.archive)
    for row in report["faults"]:
        print("\t".join(str(row.get(k, "")) for k in ("verdict", "work_id", "role", "name", "sha256", "bytes", "words",
                                                      "consent_per_thousand", "origin", "doi_seen")))
    for work_id in report["read_the_pdf"]:
        print("read-the-pdf\t" + work_id)
    counts: dict[str, int] = {}
    for row in report["faults"]:
        counts[row["verdict"]] = counts.get(row["verdict"], 0) + 1
    print(json.dumps({"files_read": report["files_read"], "not_read": report["not_read"], **counts,
                      "read-the-pdf": len(report["read_the_pdf"])}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

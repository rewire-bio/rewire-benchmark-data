#!/usr/bin/env python3
"""Is each stored "article" file an article? Reads the bytes, which build.py does not.

A PDF passes with at least 3 pages and 300 words of text layer on its first three. A JATS XML passes
with 1,500 words inside <body>. An HTML page passes with 1,500 words outside scripts and styles.
Anything else is `thin`: a landing page, an abstract, a cookie wall, or a PDF whose text layer this
reader cannot get. Only files in the object cache are checked; the rest are counted as
`not-available`. The cache is filled from the bucket (.github/workflows/archive-check-bytes.yml).

    python kb/works/build.py && python kb/works/check_bytes.py     # prints counts and the thin files
    python kb/works/check_bytes.py --list-keys                      # the files it would read
"""
from __future__ import annotations

import collections
import io
import json
import logging
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "kb/benchmark"))

MIN_WORDS, MIN_PDF_WORDS, MIN_PDF_PAGES = 1500, 300, 3


def words(markup: str) -> int:
    return len(re.sub(r"<[^>]+>", " ", markup).split())


def check_xml(raw: bytes) -> tuple[str, int]:
    body = re.search(r"<body[\s>].*</body>", raw.decode("utf-8", "replace"), re.S)
    n = words(body.group(0)) if body else 0
    return ("ok" if n >= MIN_WORDS else "thin"), n


def check_html(raw: bytes) -> tuple[str, int]:
    text = re.sub(r"<(script|style)\b.*?</\1>", " ", raw.decode("utf-8", "replace"), flags=re.S | re.I)
    n = words(text)
    return ("ok" if n >= MIN_WORDS else "thin"), n


def check_pdf(raw: bytes) -> tuple[str, int]:
    if not raw.startswith(b"%PDF"):
        return "not-a-pdf", 0
    import pdfplumber
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    try:
        with pdfplumber.open(io.BytesIO(raw)) as pdf:
            pages = len(pdf.pages)
            n = sum(len((p.extract_text() or "").split()) for p in pdf.pages[:3])
    except Exception:
        return "unreadable", 0
    return ("ok" if pages >= MIN_PDF_PAGES and n >= MIN_PDF_WORDS else "thin"), n


CHECKS = {"article-xml": check_xml, "article-html": check_html, "article-pdf": check_pdf}


def run(works: list[dict], read_object) -> dict:
    counts, problems = collections.Counter(), []
    for w in works:
        for f in w["files"]:
            if w["kind"] != "paper" or f["role"] not in CHECKS:
                continue
            raw = read_object(f)
            verdict, n = ("not-available", 0) if raw is None else CHECKS[f["role"]](raw)
            counts[f"{f['role']} {verdict}"] += 1
            if verdict not in ("ok", "not-available"):
                problems.append({"work_id": w["work_id"], "sha256": f["sha256"], "role": f["role"],
                                 "verdict": verdict, "words": n, "origin": f["origin"]})
    return {"counts": dict(sorted(counts.items())), "problems": problems}


def cached(f: dict) -> bytes | None:
    import common
    return common.read_archive_bytes(f["sha256"])


def main() -> int:
    works = [json.loads(x) for x in (ROOT / "data/archive/works.jsonl").read_text().splitlines() if x.strip()]
    if "--list-keys" in sys.argv[1:]:
        print("\n".join(sorted({f["sha256"] for w in works if w["kind"] == "paper" for f in w["files"] if f["role"] in CHECKS})))
        return 0
    print(json.dumps(run(works, cached), indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

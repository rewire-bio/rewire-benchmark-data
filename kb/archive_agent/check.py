"""Is a download what it claims to be? The same thresholds as the archive's own check
(kb/works/check_bytes.py), so the ingest job will not refuse what the agent accepts.
"""
from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "works"))
import check_bytes  # noqa: E402

ARTICLE_ROLES = {"article-pdf", "article-xml", "article-html", "preprint"}


def sniff(raw: bytes) -> str:
    head = raw[:2048].lstrip().lower()
    if raw.startswith(b"%PDF"):
        return "pdf"
    if raw.startswith(b"PK\x03\x04"):
        return "zip"
    if head.startswith(b"<!doctype html") or b"<html" in head:
        return "html"
    if head.startswith(b"<?xml") or head.startswith(b"<article") or b"<!doctype article" in head:
        return "xml"
    return "other"


def verdict(raw: bytes, role_hint: str) -> tuple[bool, str, str]:
    """(passes, role to record, why). A landing page or a bot check never passes as an article."""
    if not raw:
        return False, role_hint, "empty"
    kind = sniff(raw)
    if role_hint in ARTICLE_ROLES:
        if kind == "pdf":
            v, n = check_bytes.check_pdf(raw)
            role = "preprint" if role_hint == "preprint" else "article-pdf"
        elif kind == "xml":
            v, n = check_bytes.check_xml(raw)
            role = "article-xml"
        elif kind == "html":
            v, n = check_bytes.check_html(raw)
            role = "article-html"
        else:
            return False, role_hint, f"not an article ({kind})"
        return v == "ok", role, f"{kind} {v}, {n} words"
    if role_hint == "supplement":
        if kind in ("html", "xml") and len(raw) < 20000:
            return False, role_hint, f"small {kind} page ({len(raw)} bytes), not a supplement"
        return True, role_hint, f"{kind}, {len(raw)} bytes"
    if kind == "html" and re.search(rb"captcha|cf-chl|just a moment|access denied", raw[:20000], re.I):
        return False, role_hint, "bot check page"
    return True, role_hint, f"{kind}, {len(raw)} bytes"


EXT = {"pdf": ".pdf", "xml": ".xml", "html": ".html", "zip": ".zip"}


def file_name(raw: bytes, role: str, url: str, taken: set[str]) -> str:
    """A name for the inbox: the role plus the right extension, numbered if taken."""
    ext = EXT.get(sniff(raw))
    if not ext:
        m = re.search(r"(\.[A-Za-z0-9]{1,5})(?:[?#]|$)", url.rsplit("/", 1)[-1])
        ext = m.group(1).lower() if m else ".bin"
    base = {"article-pdf": "article", "article-xml": "article", "article-html": "article",
            "preprint": "preprint", "supplement": "supplement"}.get(role, "file")
    name, n = f"{base}{ext}", 2
    while name in taken:
        name, n = f"{base}-{n}{ext}", n + 1
    taken.add(name)
    return name


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()

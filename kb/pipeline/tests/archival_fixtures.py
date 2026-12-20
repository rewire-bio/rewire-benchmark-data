"""Small fixtures for the archival agent's tests: a real PDF, JATS XML, publisher pages, a fake web."""

from __future__ import annotations

import json
from collections.abc import Callable

FILLER = "The model was trained on many genomes and scored on held out data with care. " * 8


def make_pdf(pages: list[str]) -> bytes:
    """A valid PDF whose pages carry the given text (one line per 90 characters), Helvetica 10 pt."""
    objs: list[bytes] = []
    n = len(pages)
    page_ids = [4 + 2 * i for i in range(n)]
    objs.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    kids = " ".join(f"{p} 0 R" for p in page_ids).encode()
    objs.append(b"<< /Type /Pages /Kids [" + kids + b"] /Count " + str(n).encode() + b" >>")
    objs.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    for i, text in enumerate(pages):
        lines = [text[j : j + 90] for j in range(0, len(text), 90)] or [""]
        ops = ["BT /F1 10 Tf 40 800 Td 12 TL"]
        for line in lines[:60]:
            safe = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append(f"({safe}) Tj T*")
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1", "replace")
        objs.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents "
            + str(page_ids[i] + 1).encode()
            + b" 0 R >>"
        )
        objs.append(b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream")
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for k, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{k} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    for off in offsets:
        out += f"{off:010d} 00000 n \n".encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return bytes(out)


def article_pdf(title: str, doi: str | None) -> bytes:
    head = f"{title}. " + (f"https://doi.org/{doi} " if doi else "") + "Abstract. "
    return make_pdf([head + FILLER * 2, FILLER * 3, FILLER * 3])


def jats(title: str, doi: str) -> bytes:
    body = "<p>" + ("word " * 1700) + "</p>"
    return (
        f'<?xml version="1.0"?><article><front><article-meta><article-id pub-id-type="doi">{doi}</article-id>'
        f"<title-group><article-title>{title}</article-title></title-group></article-meta></front>"
        f"<body>{body}</body></article>"
    ).encode()


def landing_page(title: str, doi: str, pdf_url: str, extra_links: str = "") -> bytes:
    return (
        f"<html><head><title>{title} | Journal</title>"
        f'<meta name="citation_title" content="{title}"><meta name="citation_doi" content="{doi}">'
        f'<meta name="citation_pdf_url" content="{pdf_url}"><script>var x = 1;</script></head>'
        f"<body><h1>{title}</h1><p>Abstract text.</p>"
        f'<a href="{pdf_url}">Download PDF</a>{extra_links}<a href="/about">About</a></body></html>'
    ).encode()


BOT_PAGE = b"<html><head><title>Just a moment...</title></head><body>Verify you are human.</body></html>"


def fake_fetch(routes: dict[str, tuple[int, bytes]]) -> Callable[..., tuple[int | None, str | None, bytes, str]]:
    """A live fetch that answers from `routes` (url -> (status, body)); anything else is 404."""

    def get(url: str, accept: str = "*/*", **_: object) -> tuple[int | None, str | None, bytes, str]:
        if url in routes:
            status, body = routes[url]
            return status, "application/octet-stream", body, url
        return 404, "text/html", b"", url

    return get


def as_json(value: object) -> tuple[int, bytes]:
    return 200, json.dumps(value).encode()

"""Small fixtures for the archival agent's tests: a real PDF with chosen text, and fake HTTP."""
import json


def make_pdf(lines: list[str], pages: int = 1) -> bytes:
    """A minimal PDF whose pages each show the given lines in Helvetica, readable by pdfplumber."""
    objs = ["<< /Type /Catalog /Pages 2 0 R >>", None, "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for _ in range(pages):
        text = "BT /F1 9 Tf 20 800 Td 11 TL " + " ".join(
            "(" + ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") '" for ln in lines) + " ET"
        stream = text.encode("latin-1")
        objs.append(f"<< /Length {len(stream)} >>\nstream\n{text}\nendstream")
        content = len(objs)
        objs.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Contents {content} 0 R "
                    "/Resources << /Font << /F1 3 0 R >> >> >>")
        kids.append(len(objs))
    objs[1] = f"<< /Type /Pages /Kids [{' '.join(f'{k} 0 R' for k in kids)}] /Count {len(kids)} >>"
    out, offsets = b"%PDF-1.4\n", []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += f"{i} 0 obj\n{body}\nendobj\n".encode("latin-1")
    xref = len(out)
    out += f"xref\n0 {len(objs) + 1}\n0000000000 65535 f \n".encode()
    out += "".join(f"{o:010d} 00000 n \n" for o in offsets).encode()
    out += f"trailer\n<< /Size {len(objs) + 1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode()
    return out


def article_pdf(first_line: str, pages: int = 4, words: int = 120) -> bytes:
    """A PDF that passes the byte check (enough pages and words) with first_line at the top."""
    body = [first_line] + [" ".join(f"word{i}{j}" for j in range(10)) for i in range(words // 10)]
    return make_pdf(body, pages=pages)


class FakeWeb:
    """get and get_json over a dict of url -> bytes or JSON-able value; everything else is a 404."""

    def __init__(self, routes: dict):
        self.routes, self.asked = routes, []

    def get(self, url, **kw):
        self.asked.append(url)
        v = self.routes.get(url)
        if v is None:
            return 404, None, b"", url
        if isinstance(v, tuple):
            status, ctype, raw = v
            return status, ctype, raw, url
        raw = v if isinstance(v, bytes) else json.dumps(v).encode()
        return 200, "application/octet-stream", raw, url

    def get_json(self, url, **kw):
        self.asked.append(url)
        v = self.routes.get(url)
        if v is None or isinstance(v, bytes):
            return None
        return v

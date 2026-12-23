"""Table captions of a source folder, so each table value can carry the caption of its table.

No model is called. A PDF caption is its "Table N:" line and the line after it; an XML caption is
the table-wrap's label, title and caption.
"""
from __future__ import annotations

import re
from pathlib import Path

CAPTION = re.compile(r"(?:^|\s)((?:Supplementary\s+|Extended\s+Data\s+)?Table\s*S?\d+[A-Za-z]?)\s*[:.|]\s*(.+)$", re.I)


class Captions:
    """Table captions of a source folder, read from the files on first use. A PDF caption is its
    "Table N:" line and the line after it; an XML caption is the table-wrap's label, title and caption."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)
        self.files: dict[str, dict[str, str]] = {}

    def _read(self, name: str) -> dict[str, str]:
        path = self.folder / name
        out: dict[str, str] = {}
        if not path.is_file():
            return out
        if path.suffix.lower() == ".pdf":
            import pdfplumber
            with pdfplumber.open(path) as pdf:
                for page in pdf.pages:
                    lines = (page.extract_text(x_tolerance=1.5) or "").splitlines()
                    for i, line in enumerate(lines):
                        m = CAPTION.search(line)
                        if m:
                            key = re.sub(r"\s+", "", m.group(1)).casefold()
                            nxt = lines[i + 1] if i + 1 < len(lines) else ""
                            out.setdefault(key, f"{m.group(2)} {nxt}")
        elif path.suffix.lower() in (".xml", ".nxml"):
            text = path.read_text("utf-8", errors="replace")
            for m in re.finditer(r"<table-wrap\b([^>]*)>(.*?)</table-wrap>", text, re.S):
                ident = re.search(r'\bid="([^"]+)"', m.group(1))
                head = m.group(2).split("<table", 1)[0]
                caption = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", head)).strip()
                if ident:
                    out[ident.group(1)] = caption
                label = re.match(r"(?:Supplementary |Extended Data )?Table\s+S?\d+[A-Za-z]?", caption, re.I)
                if label:
                    out.setdefault(re.sub(r"\s+", "", label.group(0)).casefold(), caption)
        return out

    def __call__(self, pred: dict) -> str:
        if pred.get("kind") != "table":
            return ""
        name = pred["file"]
        if name not in self.files:
            try:
                self.files[name] = self._read(name)
            except Exception:  # a file the reader cannot open has no captions
                self.files[name] = {}
        index = self.files[name]
        ref = (pred.get("table_ref") or "").split("#", 1)[-1]
        ctx = re.sub(r"\s+", "", pred.get("context") or "").casefold()
        # A markup table's reference ends in the part of the table read ("tbl1#0").
        return index.get(ref) or index.get(ref.split("#", 1)[0]) or index.get(ctx) or ""

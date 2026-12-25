"""PDF pages for the model arms: which pages to send, their image and their text layer."""
from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import re
import threading
from pathlib import Path

from arms import pdf_rules

FIGURE_CAPTION = re.compile(r"^(Supplementary |Extended Data |Supp\. )?(Figure|Fig\.?):?\s*S?\d+", re.I)
FIGURE_FILE = re.compile(r"fig", re.I)


def squash(s: str) -> str:
    return re.sub(r"\s+", "", str(s)).replace("−", "-")


def has_table(lines: list[dict], min_rows: int) -> bool:
    """A table caption, or at least `min_rows` lines that are mostly numbers with two or more of them.
    On the dev gold this selects 67 of 180 pages and every page that holds a gold table cell."""
    if any(pdf_rules.CAPTION.match(l["text"]) for l in lines):
        return True
    return sum(1 for l in lines if len(l["numeric"]) >= 2 and pdf_rules.is_data(l)) >= min_rows


def has_figure(lines: list[dict], path: Path, page_count: int) -> bool:
    """A figure caption on the page, or a one-page PDF that is itself a figure file."""
    if any(FIGURE_CAPTION.match(l["text"]) for l in lines):
        return True
    return page_count == 1 and bool(FIGURE_FILE.search(path.name))


def pdfium_lock():
    """The one lock every use of the PDF renderer in this process takes. PDFium is not safe to call
    from two threads at once (a run of several papers crashed in FPDF_LoadPage), and the code that
    renders pages is loaded under more than one module name, so the lock is kept on the library."""
    import pypdfium2

    return vars(pypdfium2).setdefault("_one_at_a_time", threading.RLock())


def png(page, dpi: int) -> bytes:
    buf = io.BytesIO()
    with pdfium_lock():
        page.to_image(resolution=dpi).original.convert("RGB").save(buf, format="PNG")
    return buf.getvalue()


def image_block(data: bytes) -> dict:
    return {"type": "image", "source": {"type": "base64", "media_type": "image/png",
                                        "data": base64.b64encode(data).decode()}}


_FILE_SHA: dict[Path, str] = {}


def file_sha(path: Path) -> str:
    if path not in _FILE_SHA:
        _FILE_SHA[path] = hashlib.sha256(path.read_bytes()).hexdigest()
    return _FILE_SHA[path]


def earlier_names(folder: Path) -> dict[str, str]:
    """Path in the source folder to the path the same file had in earlier layouts, from the manifest."""
    manifest = folder / "manifest.json"
    files = json.loads(manifest.read_text()).get("files", []) if manifest.is_file() else []
    return {f["path"]: f["earlier_path"] for f in files if f.get("earlier_path")}


def earlier_name(names: dict[str, str], rel: str) -> str | None:
    for now, before in names.items():
        if rel == now or (now.endswith("/") and rel.startswith(now)):
            return before + rel[len(now):]
    return None


def page_image(path: Path, number: int, page, dpi: int) -> dict:
    """The page as an image block, registered so its answer is cached by file, page and resolution."""
    import llm
    file_sha(path)
    block = image_block(png(page, dpi))
    data = block["source"]["data"]
    llm.IMAGE_IDS[hashlib.sha256(data.encode()).hexdigest()] = f"pdf-page:{_FILE_SHA[path]}:{number}:{dpi}"
    return block


FIGURES_ONLY = "article figures"  # manifest role of a PDF kept beside the article's markup
# ... and of one whose markup holds a table as a picture: its table pages are read too
FIGURES_AND_TABLES = "article figures and tables"


def table_name(text: str) -> str:
    """A table's name as its caption or label starts with it, to compare a PDF page's caption with
    the markup's label: "Extended Data Table 1 | Statistics" and "EXTENDED DATA TABLE 1." are both
    "extendeddatatable1". "" where the text does not start as a table's name."""
    found = pdf_rules.CAPTION.match(text.strip())
    return re.sub(r"[^a-z0-9]", "", found.group(0).lower()) if found else ""


def only_tables(folder: Path) -> dict[str, set[str]]:
    """For PDFs read for some tables alone (those the markup holds as pictures), their names."""
    manifest = folder / "manifest.json"
    files = json.loads(manifest.read_text()).get("files", []) if manifest.is_file() else []
    return {f["path"]: {table_name(t) for t in f["tables"]} for f in files if f.get("role") == FIGURES_AND_TABLES and f.get("tables")}


def figures_only(folder: Path) -> set[str]:
    """PDFs read for their figures alone, because the article's text and tables come from markup."""
    manifest = folder / "manifest.json"
    files = json.loads(manifest.read_text()).get("files", []) if manifest.is_file() else []
    return {f["path"] for f in files if f.get("role") == FIGURES_ONLY}


def walk(folder: Path, x_tolerance: float, line_slack: float, skip: set[str] = frozenset()):
    """Yields (relative file name, page number from 1, page count, pdfplumber page, words, lines)."""
    import pdfplumber
    logging.getLogger("pdfminer").setLevel(logging.ERROR)
    for path in sorted(folder.rglob("*.pdf")):
        rel = path.relative_to(folder).as_posix()
        if rel in skip:
            continue
        with pdfplumber.open(path) as pdf:
            for number, page in enumerate(pdf.pages, 1):
                words = page.extract_words(x_tolerance=x_tolerance)
                yield path, rel, number, len(pdf.pages), page, words, pdf_rules.lines_of(words, line_slack)

"""Score readers of PDF tables against the gold cells, each through the normalised store.

A reader proposes the grid of each table on a page (kb/pipeline/structure/pdf.py); the store keeps
only cells it can place in the text layer. The arms:

    rules   pdfplumber's ruling lines and word positions; free
    docling Docling's layout and table-structure models; free, run on this machine
    page    a model shown the page as an image, and the page's text layer
    image   the image alone
    text    the text layer alone
    pdf     the page as a PDF file, for models that take files
    crop    each band of the page that holds a table as an image at a higher resolution, and the text layer

A gold cell is `found` when the store holds a cell with the same text at the same place on the same
page, and `labelled` when the cell's context from the store (`Index.context`: headings above, labels
to the left, caption) holds every row label and column heading the gold gives it (labels that are numbers aside). Scores
are over gold cells on pages a reader answered; the rest were stopped by the spend cap.

    uv run python -m kb.pipeline.agent.table_reader keys --index <dir>
    uv run python -m kb.pipeline.agent.table_reader run --index <dir> --objects <dir> --arms rules,page --cap-usd 2
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import os
import tempfile
import threading
import urllib.error
import urllib.request
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from kb.pipeline.agent import paper as paper_mod
from kb.pipeline.structure import pdf, store

ARMS = ("rules", "page", "image", "text", "pdf", "crop")
MAX_TOKENS = 16_000
IMAGE_TOKENS = 3_000
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
# US dollars per million tokens (input, output), OpenRouter list prices read 22 Dec 2026.
PRICES: dict[str, tuple[float, float]] = {
    "google/gemini-3.8-flash": (0.825, 4.125),
    "anthropic/claude-sonnet-5.5": (2.0, 10.0),
    "anthropic/claude-haiku-5.5": (0.1, 0.5),
    "openai/gpt-5.6-luna": (0.2, 1.2),
    "qwen/qwen3.8-flash": (0.15, 0.47),
    "deepseek/deepseek-v4.1-flash": (0.13, 0.59),
    "mistralai/mistral-5-flash": (0.084, 0.24),
}
PROMPT = """You are shown a page, or part of a page, of a scientific paper as an image, followed by the text layer of
the whole page. Transcribe every table in the image. Reply with JSON only:

{"tables": [{"label": "Table 2", "header_rows": 2, "rows": [["", "F1", "F1"], ["Model", "SNV", "indel"]]}]}

- rows: every row of the table from its first heading row to its last data row, top to bottom. Every row has the
  same number of cells. Copy each cell character for character as printed; use the text layer for the exact characters.
- An empty cell is "". A cell that spans several columns or several rows is repeated in every place it covers.
- header_rows: how many rows at the top are column headings.
- label: the table's number as printed ("Table 2", "Supplementary Table 4"), or "" when none is printed.
- Leave out captions, footnotes and anything that is a figure, a chart or running text.
- No table in the image: {"tables": []}."""
SHOWN = PROMPT.split(" Transcribe")[0]
EXACT = "; use the text layer for the exact characters"
# What each arm puts in front of the model. `page` keeps the first run's prompt, so its stored answers replay.
PROMPTS = {
    "page": PROMPT,
    "crop": PROMPT,
    "image": PROMPT.replace(SHOWN, "You are shown a page of a scientific paper as an image.").replace(EXACT, ""),
    "text": PROMPT.replace(SHOWN, "You are shown the text layer of a page of a scientific paper, line by line.")
    .replace(EXACT, "").replace("in the image", "on the page"),
    "pdf": PROMPT.replace(SHOWN, "You are shown a page of a scientific paper as a PDF file.")
    .replace(EXACT, "").replace("in the image", "on the page"),
}  # fmt: skip
RENDER = paper_mod.pdfium_lock()


def http_post(payload: dict) -> dict:  # pragma: no cover - network
    request = urllib.request.Request(
        ENDPOINT,
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Authorization": f"Bearer {os.environ.get('OPENROUTER_API_KEY', '')}",
            "Content-Type": "application/json",
            "User-Agent": "rewire-benchmark-data/1.0",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=300) as response:
            return json.loads(response.read())
    except urllib.error.HTTPError as error:
        detail = error.read().decode("utf-8", "replace")[:400]
        raise urllib.error.HTTPError(error.url, error.code, f"{error.msg}: {detail}", error.hdrs, None) from error


PLAN = "subscription:"  # Claude through this machine's Claude Code sign-in (kb/experiments/llm.py): no key, no charge
TABLES_SCHEMA = {"type": "object", "required": ["tables"], "properties": {"tables": {"type": "array"}}}


def plan_content(payload: dict) -> list[dict]:
    """The request's content as the blocks the sign-in route takes: an image sent as a data URL
    becomes an image block."""
    out = []
    for part in payload["messages"][0]["content"]:
        if part["type"] == "image_url":
            media, data = part["image_url"]["url"].removeprefix("data:").split(";base64,", 1)
            out.append({"type": "image", "source": {"type": "base64", "media_type": media, "data": data}})
        elif part["type"] == "text":
            out.append(part)
    return out


def plan_post(payload: dict, chat: Any = None) -> dict:
    """The reader's request answered through the sign-in, in the shape `Reader.ask` reads."""
    from kb.pipeline import legacy

    chat = chat or legacy.module("llm").subscription_chat
    record = chat(payload["model"].removeprefix(PLAN), "", plan_content(payload), TABLES_SCHEMA, MAX_TOKENS)
    return {"choices": [{"message": {"content": json.dumps(record["data"]) if record["data"] else ""}}], "usage": {}}


def priced(model: str) -> bool:
    return model in PRICES or model.startswith(PLAN)


class Reader:
    """A `pdf.Transcribe` that asks one model, with stored answers and a spend cap. The arm is what
    the model is shown: the page image and its text layer (`page`), the image alone (`image`), the
    text layer alone (`text`), the page as a PDF file (`pdf`), or cropped bands with the text layer (`crop`)."""

    def __init__(self, cache: Path, cap_usd: float, model: str, arm: str = "page", post: Any = None):
        if not priced(model) or arm not in PROMPTS:
            raise ValueError(f"no pinned price for {model}, or no arm {arm}")
        self.cache, self.cap_usd, self.model, self.arm = cache, cap_usd, model, arm
        self.post = post or (plan_post if model.startswith(PLAN) else http_post)
        self.spent = 0.0
        self.lock = threading.Lock()
        self.counts = {"stored": 0, "paid": 0, "over the cap": 0, "no answer": 0}

    def __call__(self, data: bytes, number: int, lines: list[list[pdf.Word]]) -> list[dict] | None:
        text = "Text layer of the page, one line per printed line:\n" + "\n".join(map(pdf.line_text, lines))
        with RENDER:  # the PDF renderer is not safe to use from two threads at once
            if self.arm == "text":
                shown: list[tuple[str, bytes, str]] = [("", b"", "text")]
            elif self.arm == "pdf":
                # the one-page file differs each time it is written, so the answer is kept by file and page
                shown = [
                    ("application/pdf", pdf.page_pdf(data, number), f"{hashlib.sha256(data).hexdigest()}:{number}")
                ]
            else:
                bands = pdf.crops(lines) if self.arm == "crop" else []
                images = [pdf.png(data, number, 200, band) for band in bands] or [pdf.png(data, number, 150)]
                shown = [("image/png", image, hashlib.sha256(image).hexdigest()) for image in images]
        tables: list[dict] = []
        for media, blob, name in shown:
            answer = self.ask(media, blob, "" if self.arm in ("image", "pdf") else text, name)
            if answer is None:
                return None
            tables += answer
        return tables

    def ask(self, media: str, blob: bytes, text: str, name: str) -> list[dict] | None:
        prompt = PROMPTS[self.arm]
        key = hashlib.sha256(json.dumps([self.model, name, prompt, text]).encode()).hexdigest()
        path = self.cache / "llm" / f"tables-{key}.json"
        if path.exists():
            with self.lock:
                self.counts["stored"] += 1
            return json.loads(path.read_text())["tables"]
        price_in, price_out = PRICES.get(self.model, (0.0, 0.0))  # the sign-in is not charged by the call
        worst = ((IMAGE_TOKENS + len(text) / 2.5) * price_in + MAX_TOKENS * price_out) / 1_000_000
        with self.lock:
            if self.spent + worst > self.cap_usd:
                self.counts["over the cap"] += 1
                return None
            self.spent += worst  # held until the real cost is known
        url = f"data:{media};base64," + base64.b64encode(blob).decode()
        part = {"type": "file", "file": {"filename": "page.pdf", "file_data": url}} if media == "application/pdf" else \
            {"type": "image_url", "image_url": {"url": url}}  # fmt: skip
        content = [
            {"type": "text", "text": prompt},
            *([part] if media else []),
            *([{"type": "text", "text": text}] if text else []),
        ]
        payload = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": MAX_TOKENS,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": content}],
        }
        if media == "application/pdf":
            payload["plugins"] = [{"id": "file-parser", "pdf": {"engine": "native"}}]
        cost = 0.0
        try:
            reply = self.post(payload)
            usage = reply.get("usage") or {}
            cost = (
                usage.get("prompt_tokens", 0) * price_in + usage.get("completion_tokens", 0) * price_out
            ) / 1_000_000
            tables = parse(reply["choices"][0]["message"]["content"] or "")
        except Exception as error:
            from kb.pipeline.stage import Stop, out_of_credit

            with self.lock:
                self.spent += cost - worst
                self.counts["no answer"] += 1
            if out_of_credit(error):
                raise Stop(f"the API account has no credit left: {error}") from error
            return None
        with self.lock:
            self.spent += cost - worst
            self.counts["paid"] += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"model": self.model, "tables": tables, "cost_usd": cost}))
        return tables


def grids_of(tables: list[Any], number: int) -> list[dict]:
    """Docling's tables on one page as grids, a spanning cell repeated in every place it covers."""
    out = []
    for table in tables:
        if not table.prov or table.prov[0].page_no != number:
            continue
        data = table.data
        rows = [[""] * data.num_cols for _ in range(data.num_rows)]
        heads = [True] * data.num_rows
        for cell in data.table_cells:
            for r in range(cell.start_row_offset_idx, min(cell.end_row_offset_idx, data.num_rows)):
                heads[r] = heads[r] and bool(cell.column_header)
                for c in range(cell.start_col_offset_idx, min(cell.end_col_offset_idx, data.num_cols)):
                    rows[r][c] = cell.text
        out.append(
            {"label": "", "header_rows": next((n for n, h in enumerate(heads) if not h), len(heads)), "rows": rows}
        )
    return out


class Docling:
    """A `pdf.Transcribe` from Docling's layout and table-structure models (TableFormer). Free; it
    runs on this machine and converts each PDF once. Docling is not a dependency of this repository:
    the workflow installs it for this arm."""

    def __init__(self, convert: Any = None):
        self.convert, self.held = convert or self.converter(), {}

    @staticmethod
    def converter() -> Any:  # pragma: no cover - needs docling and its models
        from docling.datamodel.base_models import DocumentStream, InputFormat
        from docling.datamodel.pipeline_options import PdfPipelineOptions
        from docling.document_converter import DocumentConverter, PdfFormatOption

        options = PdfPipelineOptions(do_ocr=False, do_table_structure=True)
        made = DocumentConverter(format_options={InputFormat.PDF: PdfFormatOption(pipeline_options=options)})
        return lambda data: made.convert(DocumentStream(name="paper.pdf", stream=io.BytesIO(data))).document.tables

    def __call__(self, data: bytes, number: int, lines: list[list[pdf.Word]]) -> list[dict] | None:
        key = hashlib.sha256(data).hexdigest()
        if key not in self.held:
            try:
                self.held[key] = list(self.convert(data))
            except Exception:
                self.held[key] = None
        return None if self.held[key] is None else grids_of(self.held[key], number)


def warm(reader: Reader, files: list[tuple[str, str, str, bytes]], workers: int = 8) -> int:
    """Ask for every page that seems to hold a table, several at a time, so the build that follows
    replays stored answers. Returns the pages asked."""
    asks = [page for _, _, _, data in files for page in pages(data) if pdf.has_table(page[2])]
    with ThreadPoolExecutor(
        1 if str(getattr(reader, "model", "")).startswith(PLAN) else workers
    ) as pool:  # a sign-in is one person's plan
        list(pool.map(lambda page: reader(*page), asks))
    return len(asks)


def parse(answer: str) -> list[dict]:
    """The tables of a reply, with any code fence around the JSON removed. Raises on anything else."""
    body = answer.strip().removeprefix("```json").removeprefix("```").removesuffix("```")
    tables = json.loads(body)["tables"]
    return [{"label": str(t.get("label") or ""), "header_rows": int(t.get("header_rows") or 0),
             "rows": [[str(c) for c in row] for row in t["rows"]]} for t in tables]  # fmt: skip


# ---------------------------------------------------------------------------------------------- score


def gold_cells(gold: Path) -> dict[str, list[dict]]:
    """{source id: the gold PDF table cells that have a place on a page}."""
    out: dict[str, list[dict]] = {}
    for folder in sorted(p for p in gold.iterdir() if p.is_dir()):
        rows = [json.loads(x) for x in (folder / "gold.jsonl").read_text().splitlines() if x.strip()]
        cells = [
            {"page": r["locator"]["page"], "box": r["locator"]["bbox_pt"], "text": str(r["printed_value"]),
             "labels": [*(r.get("row_labels") or []), *(r.get("column_headers") or [])]}
            for r in rows if r.get("kind") == "pdf_table" and (r.get("locator") or {}).get("bbox_pt")
        ]  # fmt: skip
        if cells:
            out[json.loads((folder / "metadata.json").read_text())["source_id"]] = cells
    return out


def low(text: str) -> str:
    return pdf.squash(text).lower()


def score(doc: Any, index: store.Index, gold: list[dict], answered: set[int], tall: dict[int, set],
          misses: list[dict] | None = None) -> dict[str, int]:  # fmt: skip
    """Counts over one paper's gold cells: on answered pages, found, labelled; and the store's cells.
    The gold measures a box from the bottom of the page, the store from the top; `tall` is each page's height."""
    held: dict[int, list[tuple[Any, Any, tuple]]] = {}
    for table in doc.tables:
        for cell in table.cells:
            found = pdf.RECT.fullmatch(cell.address.value) if cell.address.kind == "pdf-rect" else None
            if found:
                left, top, wide, high = (float(x) for x in found.groups()[1:])
                held.setdefault(int(found.group(1)), []).append((table, cell, (left, top, left + wide, top + high)))
    out = {"gold": len(gold), "answered": 0, "found": 0, "labelled": 0, "stored": sum(map(len, held.values()))}
    for g in gold:
        if g["page"] not in answered:
            continue
        out["answered"] += 1
        x, up = (g["box"][0] + g["box"][2]) / 2, (g["box"][1] + g["box"][3]) / 2
        match = next(((t, c) for t, c, b in held.get(g["page"], []) if low(c.text) == low(g["text"])
                      and b[0] - 2 <= x <= b[2] + 2
                      and any(b[1] - 2 <= h - up <= b[3] + 2 for h in tall.get(g["page"], ()))), None)  # fmt: skip
        if match is None:
            continue
        out["found"] += 1
        seen = index.context(match[0].id, match[1].row, match[1].col)
        around = low(" ".join([*seen["columns"], *seen["rows"], seen["caption"]]))
        lost = [label for label in g["labels"] if not pdf.NUMERIC.match(low(label)) and low(label) not in around]
        out["labelled"] += not lost
        if lost and misses is not None:
            misses.append({"page": g["page"], "text": g["text"], "lost": lost, "gold": g["labels"],
                           "columns": seen["columns"], "rows": seen["rows"]})  # fmt: skip
    return out


def run_paper(files: list[tuple[str, str, str, bytes]], gold: list[dict], reader: Any, by: str,
              misses: list[dict] | None = None) -> dict[str, int]:  # fmt: skip
    """Build one paper's store with a reader, save it (which checks every address) and score it."""
    answered: set[int] = set()

    def watched(data: bytes, number: int, lines: list[list[pdf.Word]]) -> list[dict] | None:
        tables = reader(data, number, lines)
        if tables is not None:
            answered.add(number)
        return tables

    doc = store.build("paper", files, watched, by)
    held = {sha: data for sha, _, _, data in files}
    tall: dict[int, set] = {}
    for data in held.values():
        for one in heights(data):
            for number, high in enumerate(one, 1):
                tall.setdefault(number, set()).add(high)
    with tempfile.TemporaryDirectory() as folder:
        index = store.Index(store.save(doc, Path(folder), held.get))
        counts = score(doc, index, gold, answered, tall, misses)
        index.db.close()
    counts["not placed"] = sum(int(v.split(" of ")[0]) for v in doc.unread.values() if "cells not placed" in v)
    return counts


def pdfs(data: bytes) -> list[bytes]:
    """The PDF itself, or the PDFs inside a zip deposit."""
    if data[:5] == b"%PDF-":
        return [data]
    if data[:4] != b"PK\x03\x04" or not zipfile.is_zipfile(io.BytesIO(data)):
        return []
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        return [
            d for d in (z.read(i) for i in z.infolist() if i.filename.lower().endswith(".pdf")) if d[:5] == b"%PDF-"
        ]


def heights(data: bytes) -> list[list[float]]:
    """Page heights of each PDF in a file; a PDF that cannot be opened has none."""
    out = []
    for one in pdfs(data):
        try:
            out.append(pdf.heights(one))
        except Exception:
            continue
    return out


def pages(data: bytes) -> list[tuple[bytes, int, list[list[pdf.Word]]]]:
    """(PDF, page number, lines) of every page of every PDF in a file that can be opened."""
    out = []
    for one in pdfs(data):
        try:
            out += [(one, n, lines) for n, lines in enumerate(pdf.pages_of(one), 1)]
        except Exception:
            continue
    return out


def summary(per_paper: dict[str, dict[str, int]]) -> dict[str, Any]:
    total = {k: sum(p[k] for p in per_paper.values()) for k in ("gold", "answered", "found", "labelled", "stored")}
    scored = [p for p in per_paper.values() if p["answered"]]
    mean = {k: round(sum(p[k] / p["answered"] for p in scored) / len(scored), 4) if scored else None
            for k in ("found", "labelled")}  # fmt: skip
    return {**total, "papers": len(scored), "found_mean": mean["found"], "labelled_mean": mean["labelled"]}


def main(argv: list[str] | None = None) -> int:  # pragma: no cover - reads the store, the bucket and a paid model
    from kb.pipeline import legacy
    from kb.pipeline import works as works_mod
    from kb.pipeline.agent import cli
    from kb.pipeline.agent.context_probe import paper_files
    from kb.pipeline.stages.extract import GOLD

    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("command", choices=("keys", "run"))
    ap.add_argument("--index", type=Path)
    ap.add_argument("--objects", type=Path)
    ap.add_argument("--arms", default="rules")
    ap.add_argument("--model", default="google/gemini-3.8-flash")
    ap.add_argument("--cap-usd", type=float, default=0.0)
    ap.add_argument("--show", type=int, default=12, help="label misses to print per paper")
    ap.add_argument("--cache", type=Path, default=legacy.KB / "linking/.cache")
    args = ap.parse_args(argv)
    links = legacy.module("link_store").Store()
    gold = {links.paper_of.get(s, s): cells for s, cells in gold_cells(GOLD).items()}
    works = works_mod.from_repository()
    if args.index:
        works = works_mod.from_index(args.index, works)
    files = paper_files(links, works, set(gold), also=lambda f: "pdf" in f.media_type)
    if args.command == "keys":
        paths = cli.index_paths(args.index)
        for f in (f for fs in files.values() for f in fs if f.sha256 in paths):
            print(f.sha256, paths[f.sha256])
        return 0
    read = works_mod.object_reader(args.objects, lambda sha: None)
    for arm in args.arms.split(","):
        free = {"rules": (pdf.ruled, "ruling lines"), "docling": (None, "docling")}
        reader = (free[arm][0] or Docling()) if arm in free else Reader(args.cache, args.cap_usd, args.model, arm)
        by = free[arm][1] if arm in free else f"{args.model} ({arm})"
        per_paper = {}
        for paper, cells in sorted(gold.items()):
            held = [(f.sha256, f.role, f.sha256[:12], data) for f in files.get(paper, [])
                    if (data := read(f.sha256)) is not None and data[:4] in (b"%PDF", b"PK\x03\x04")]  # fmt: skip
            if arm not in free:
                warm(reader, held)
            misses: list[dict] = []
            per_paper[paper] = run_paper(held, cells, reader, by, misses)
            for miss in misses[:: max(1, len(misses) // args.show)][: args.show] if args.show else []:
                print("MISS " + json.dumps(miss, ensure_ascii=False)[:600], flush=True)
            print(f"PAPER {arm} {paper} files={len(held)} {json.dumps(per_paper[paper])}", flush=True)
        entry = {"task": "pdf-tables", "arm": arm, "reader": by, **summary(per_paper), "per_paper": per_paper}
        if arm not in free:
            entry.update(spent_usd=round(reader.spent, 4), calls=reader.counts)
        print("LEDGER " + json.dumps(entry, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

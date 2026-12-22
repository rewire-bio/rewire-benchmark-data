"""Score readers of PDF tables against the gold cells, each through the normalised store.

A reader proposes the grid of each table on a page (kb/pipeline/structure/pdf.py); the store keeps
only cells it can place in the text layer. The arms:

    rules   pdfplumber's ruling lines and word positions; free
    page    an image model shown the whole page and its text layer
    crop    the same model shown each band of the page that holds a table, at a higher resolution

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
import json
import tempfile
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from kb.pipeline.agent.paper import VISION_PRICES, Vision
from kb.pipeline.structure import pdf, store

ARMS = ("rules", "page", "crop")
MAX_TOKENS = 16_000
IMAGE_TOKENS = 3_000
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


RENDER = threading.Lock()


class Reader:
    """A `pdf.Transcribe` that asks one image model, with stored answers and a spend cap."""

    def __init__(self, cache: Path, cap_usd: float, model: str, arm: str = "page", post: Any = None):
        self.vision = Vision(cache, cap_usd, model, post)
        self.cache, self.model, self.arm = cache, model, arm
        self.counts = {"stored": 0, "paid": 0, "over the cap": 0, "no answer": 0}

    @property
    def spent(self) -> float:
        return self.vision.spent

    def __call__(self, data: bytes, number: int, lines: list[list[pdf.Word]]) -> list[dict] | None:
        bands = pdf.crops(lines) if self.arm == "crop" else []
        with RENDER:  # the PDF renderer is not safe to use from two threads at once
            images = [pdf.png(data, number, 200, band) for band in bands] or [pdf.png(data, number, 150)]
        text = "Text layer of the page, one line per printed line:\n" + "\n".join(map(pdf.line_text, lines))
        tables: list[dict] = []
        for image in images:
            answer = self.ask(image, text)
            if answer is None:
                return None
            tables += answer
        return tables

    def ask(self, image: bytes, text: str) -> list[dict] | None:
        key = hashlib.sha256(json.dumps([self.model, hashlib.sha256(image).hexdigest(), PROMPT, text]).encode())
        path = self.cache / "llm" / f"tables-{key.hexdigest()}.json"
        if path.exists():
            self.counts["stored"] += 1
            return json.loads(path.read_text())["tables"]
        price_in, price_out = VISION_PRICES[self.model]
        worst = ((IMAGE_TOKENS + len(text) / 2.5) * price_in + MAX_TOKENS * price_out) / 1_000_000
        if self.vision.spent + worst > self.vision.cap_usd:
            self.counts["over the cap"] += 1
            return None
        url = "data:image/png;base64," + base64.b64encode(image).decode()
        content = [{"type": "text", "text": PROMPT}, {"type": "image_url", "image_url": {"url": url}},
                   {"type": "text", "text": text}]  # fmt: skip
        payload = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": MAX_TOKENS,
            "response_format": {"type": "json_object"},
            "messages": [{"role": "user", "content": content}],
        }
        try:
            reply = self.vision.post(payload)
            usage = reply.get("usage") or {}
            cost = (
                usage.get("prompt_tokens", 0) * price_in + usage.get("completion_tokens", 0) * price_out
            ) / 1_000_000
            self.vision.spent += cost
            tables = parse(reply["choices"][0]["message"]["content"] or "")
        except Exception:
            self.counts["no answer"] += 1
            return None
        self.counts["paid"] += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"model": self.model, "tables": tables, "cost_usd": cost}))
        return tables


def warm(reader: Reader, files: list[tuple[str, str, str, bytes]], workers: int = 8) -> int:
    """Ask for every page that seems to hold a table, several at a time, so the build that follows
    replays stored answers. Returns the pages asked."""
    asks = [(data, n, lines) for _, _, _, data in files
             for n, lines in enumerate(pages(data), 1) if pdf.has_table(lines)]  # fmt: skip
    with ThreadPoolExecutor(workers) as pool:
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
        for number, high in enumerate(heights(data), 1):
            tall.setdefault(number, set()).add(high)
    with tempfile.TemporaryDirectory() as folder:
        index = store.Index(store.save(doc, Path(folder), held.get))
        counts = score(doc, index, gold, answered, tall, misses)
        index.db.close()
    counts["not placed"] = sum(int(v.split(" of ")[0]) for v in doc.unread.values() if "cells not placed" in v)
    return counts


def heights(data: bytes) -> list[float]:
    """Page heights of a PDF; nothing for any other file or a PDF that cannot be opened."""
    try:
        return pdf.heights(data) if data[:5] == b"%PDF-" else []
    except Exception:
        return []


def pages(data: bytes) -> list[list[list[pdf.Word]]]:
    try:
        return pdf.pages_of(data) if data[:5] == b"%PDF-" else []
    except Exception:
        return []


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
        reader = pdf.ruled if arm == "rules" else Reader(args.cache, args.cap_usd, args.model, arm)
        by = "ruling lines" if arm == "rules" else f"{args.model} ({arm})"
        per_paper = {}
        for paper, cells in sorted(gold.items()):
            held = [(f.sha256, f.role, f.sha256[:12], data) for f in files.get(paper, [])
                    if (data := read(f.sha256)) is not None and data[:4] in (b"%PDF", b"PK\x03\x04")]  # fmt: skip
            if arm != "rules":
                warm(reader, held)
            misses: list[dict] = []
            per_paper[paper] = run_paper(held, cells, reader, by, misses)
            for miss in misses[:: max(1, len(misses) // args.show)][: args.show] if args.show else []:
                print("MISS " + json.dumps(miss, ensure_ascii=False)[:600], flush=True)
            print(f"PAPER {arm} {paper} files={len(held)} {json.dumps(per_paper[paper])}", flush=True)
        entry = {"task": "pdf-tables", "arm": arm, "reader": by, **summary(per_paper), "per_paper": per_paper}
        if arm != "rules":
            entry.update(spent_usd=round(reader.spent, 4), calls=reader.counts)
        print("LEDGER " + json.dumps(entry, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

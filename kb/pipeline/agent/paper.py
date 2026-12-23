"""What an agent can read of one paper: sections, figure and table captions, and PDF pages as images.

`Paper.from_files` takes the paper's article files [(role, bytes)]. From JATS XML or HTML it reads
the sections (heading and text) and the figures and tables (label and caption); from the PDF it reads
the text of each page, finds the captions there ("Table 2.", "Figure 3:"), and renders a page as a
PNG image. A paper with both uses the markup for text and captions and the PDF for pages.

`Vision` asks a multimodal model a question about one page image, through OpenRouter's
OpenAI-format endpoint (OPENROUTER_API_KEY). Every answer is stored under
`<cache>/llm/vision-<key>.json`, keyed by the model, the image's sha256 and the question, so a rerun
costs nothing. A call is refused once the spend so far plus the call's worst case would pass the cap.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import threading
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SECTION_CHARS = 4000
CAPTION = re.compile(r"^\s*((?:Supplementary\s+)?(?:Table|Fig(?:ure)?\.?)\s*S?\d+[A-Za-z]?)[.:|]?\s+(.{10,})", re.I)
ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
# US dollars per million tokens (input, output), OpenRouter list prices read 19 Dec 2026.
VISION_PRICES: dict[str, tuple[float, float]] = {
    "google/gemini-3.8-flash": (0.825, 4.125),
    "qwen/qwen3.8-flash": (0.15, 0.47),
    "mistralai/mistral-5-flash": (0.084, 0.24),
}
IMAGE_TOKENS = 2_000  # worst-case input tokens of one page image
VISION_MAX_TOKENS = 1_500


def pdfium_lock() -> Any:
    """The one lock every use of the PDF renderer in this process takes: PDFium is not safe to call
    from two threads at once (a run of several papers crashed in FPDF_LoadPage). It is kept on the
    library, where the extractor's page images (kb/experiments/arms/pages.py) find the same one."""
    import pypdfium2

    return vars(pypdfium2).setdefault("_one_at_a_time", threading.RLock())


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _kind(label: str) -> str:
    return "table" if "tab" in label.lower() else "figure"


@dataclass
class Paper:
    sections: list[tuple[str, str]] = field(default_factory=list)  # (heading, text)
    items: list[dict] = field(default_factory=list)  # {"id", "kind", "caption", "page"}
    pages: list[str] = field(default_factory=list)  # PDF text per page
    pdf: bytes | None = None

    @classmethod
    def from_files(cls, files: list[tuple[str, bytes]]) -> Paper:
        paper = cls()
        for role, data in files:
            try:
                if role in ("article-xml", "article-html") and not paper.sections:
                    paper._markup(data, html=role == "article-html")
                elif role == "article-pdf" and paper.pdf is None:
                    paper._pdf(data)
            except Exception:  # an unreadable file: the others may still be read
                continue
        paper._place_items()
        return paper

    def _markup(self, data: bytes, html: bool) -> None:
        from lxml import etree
        from lxml import html as lxml_html

        tree = lxml_html.fromstring(data) if html else etree.fromstring(data)

        def tag(el: Any) -> str:
            return el.tag.split("}")[-1] if isinstance(el.tag, str) else ""

        for el in tree.iter():
            name = tag(el)
            if name in ("fig", "table-wrap", "figure", "table"):
                label = next((_clean("".join(c.itertext())) for c in el if tag(c) == "label"), "")
                caption = next((_clean("".join(c.itertext())) for c in el if tag(c) in ("caption", "figcaption")), "")
                if caption:
                    found = CAPTION.match(caption)
                    label = label or (found.group(1) if found else f"{'Table' if 'tab' in name else 'Figure'}")
                    self.items.append(
                        {"id": _clean(label), "kind": _kind(label or name), "caption": caption, "page": None}
                    )
            if name in ("sec", "section") or (html and name in ("h1", "h2", "h3")):
                if name in ("sec", "section"):
                    title = next(
                        (_clean("".join(c.itertext())) for c in el if tag(c) in ("title", "h1", "h2", "h3")), ""
                    )
                    paras = [_clean("".join(p.itertext())) for p in el if tag(p) == "p"]
                else:
                    title, paras = _clean("".join(el.itertext())), []
                    for sib in el.itersiblings():
                        if tag(sib) in ("h1", "h2", "h3"):
                            break
                        if tag(sib) == "p":
                            paras.append(_clean("".join(sib.itertext())))
                if title and any(paras):
                    self.sections.append((title, "\n".join(p for p in paras if p)))

    def _pdf(self, data: bytes) -> None:
        import pdfplumber

        with pdfplumber.open(io.BytesIO(data)) as pdf:
            self.pages = [page.extract_text(x_tolerance=1.5) or "" for page in pdf.pages]
        self.pdf = data

    def _place_items(self) -> None:
        """Give each caption the PDF page it is printed on; add the PDF's captions where there is no markup."""
        seen = {item["id"].lower() for item in self.items}
        for number, text in enumerate(self.pages, 1):
            for line in text.splitlines():
                found = CAPTION.match(line)
                if not found:
                    continue
                label = _clean(found.group(1))
                match = next((i for i in self.items if i["id"].lower() == label.lower() and i["page"] is None), None)
                if match:
                    match["page"] = number
                elif label.lower() not in seen:
                    seen.add(label.lower())
                    self.items.append({"id": label, "kind": _kind(label), "caption": _clean(line), "page": number})

    def section(self, heading: str) -> tuple[str, str] | None:
        want = heading.strip().lower()
        return next((s for s in self.sections if want and want in s[0].lower()), None)

    def find_page(self, phrase: str) -> int | None:
        want = phrase.strip().lower()
        return next((n for n, text in enumerate(self.pages, 1) if want and want in text.lower()), None)

    def page_png(self, number: int, scale: float = 1.5) -> bytes:
        """The page as a PNG image (pages count from 1)."""
        import pdfplumber

        if self.pdf is None or not 1 <= number <= len(self.pages):
            raise ValueError(f"no page {number}")
        with pdfium_lock(), pdfplumber.open(io.BytesIO(self.pdf)) as pdf:
            image = pdf.pages[number - 1].to_image(resolution=int(72 * scale)).original
        out = io.BytesIO()
        image.save(out, format="PNG")
        return out.getvalue()


Post = Callable[[dict], dict]


class Vision:
    """Questions about page images to one multimodal model, with a cache and a spend cap."""

    def __init__(self, cache: Path, cap_usd: float, model: str = "google/gemini-3.8-flash", post: Post | None = None):
        if model not in VISION_PRICES:
            raise ValueError(f"vision model {model} has no pinned price; add it to VISION_PRICES")
        self.cache, self.cap_usd, self.model, self.post = cache, cap_usd, model, post or self._http_post
        self.spent = 0.0
        self.counts = {"cached": 0, "paid": 0, "refused": 0}
        self.lock = threading.Lock()

    def worst(self, question: str) -> float:
        price_in, price_out = VISION_PRICES[self.model]
        return ((IMAGE_TOKENS + len(question) / 2.5) * price_in + VISION_MAX_TOKENS * price_out) / 1_000_000

    def ask(self, png: bytes, question: str) -> tuple[str, float]:
        """The model's answer and what it cost now (0 when it came from the cache)."""
        key = hashlib.sha256(
            json.dumps([self.model, hashlib.sha256(png).hexdigest(), question], ensure_ascii=False).encode()
        ).hexdigest()
        path = self.cache / "llm" / f"vision-{key}.json"
        if path.exists():
            with self.lock:
                self.counts["cached"] += 1
            return json.loads(path.read_text())["answer"], 0.0
        with self.lock:
            if self.spent + self.worst(question) > self.cap_usd:
                self.counts["refused"] += 1
                return "The image model is not available in this run (spend cap reached).", 0.0
            self.spent += self.worst(question)  # held until the real cost is known
        image = "data:image/png;base64," + base64.b64encode(png).decode()
        payload = {
            "model": self.model,
            "temperature": 0,
            "max_tokens": VISION_MAX_TOKENS,
            "messages": [
                {
                    "role": "user",
                    "content": [{"type": "text", "text": question}, {"type": "image_url", "image_url": {"url": image}}],
                }
            ],
        }
        try:
            reply = self.post(payload)
            answer = reply["choices"][0]["message"]["content"] or ""
        except Exception as error:
            with self.lock:
                self.spent -= self.worst(question)
            return f"The image model gave no answer ({str(error)[:120]}).", 0.0
        usage = reply.get("usage") or {}
        price_in, price_out = VISION_PRICES[self.model]
        cost = (usage.get("prompt_tokens", 0) * price_in + usage.get("completion_tokens", 0) * price_out) / 1_000_000
        with self.lock:
            self.spent += cost - self.worst(question)
            self.counts["paid"] += 1
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"model": self.model, "question": question, "answer": answer, "cost_usd": cost}))
        return answer, cost

    def _http_post(self, payload: dict) -> dict:  # pragma: no cover - network
        request = urllib.request.Request(
            ENDPOINT,
            data=json.dumps(payload).encode(),
            method="POST",
            headers={
                "Authorization": f"Bearer {os.environ.get('OPENROUTER_API_KEY', '')}",
                "Content-Type": "application/json",
                "X-Title": "rewire pipeline agent",
            },
        )
        with urllib.request.urlopen(request, timeout=120) as response:
            return json.loads(response.read())


READING_NOTE = """
You can also look at the paper beyond its text. list_figures_tables gives each figure and table with
its caption and PDF page; read_section gives the text of a section by its heading (Methods, a
supplementary note); ask_image asks an image model a question about one PDF page, for what only the
picture shows: a figure's axis title or legend, or a table whose headings the text layer garbles.
{view}Read a caption before you look at a page, and look at a page only when the text does not settle
the answer: each look costs more than a search.
"""
VIEW_NOTE = "view_page shows you a PDF page as an image. "


def reading_tools(paper: Paper, vision: Vision | None, side_cost: list[float], images: bool = False) -> list[Any]:
    """Tools to read `paper` beyond a text search. `side_cost` collects what the image model cost."""
    from claude_agent_sdk import tool

    def reply(lines: list[str]) -> dict:
        return {"content": [{"type": "text", "text": "\n".join(lines)}]}

    def page_of(args: dict) -> int | None:
        try:
            number = int(args.get("page"))
        except (TypeError, ValueError):
            return None
        return number if paper.pdf is not None and 1 <= number <= len(paper.pages) else None

    @tool("list_figures_tables", "Every figure and table of the paper: its label, caption and PDF page.", {})
    async def list_figures_tables(args: dict) -> dict:
        lines = [f"{i['id']} ({i['kind']}, page {i['page'] or '?'}): {i['caption'][:400]}" for i in paper.items]
        return reply(lines or ["No figure or table captions were found."])

    @tool("read_section", "The text of the paper's section whose heading contains the words given.", {"heading": str})
    async def read_section(args: dict) -> dict:
        found = paper.section(str(args.get("heading", "")))
        if found is None:
            headings = [h for h, _ in paper.sections][:60]
            return reply(["No section has that heading. Headings:", *headings] if headings else ["No sections."])
        return reply([found[0], found[1][:SECTION_CHARS]])

    @tool(
        "ask_image",
        "Ask an image model a question about one PDF page (pages count from 1); it sees only that page.",
        {"page": int, "question": str},
    )
    async def ask_image(args: dict) -> dict:
        number = page_of(args)
        if vision is None or number is None:
            return reply(["No such page, or no image model in this run."])
        answer, cost = vision.ask(paper.page_png(number), str(args.get("question", "")))
        side_cost.append(cost)
        return reply([answer])

    @tool("view_page", "Show one PDF page as an image (pages count from 1).", {"page": int})
    async def view_page(args: dict) -> dict:
        number = page_of(args)
        if number is None:
            return reply(["No such page."])
        data = base64.b64encode(paper.page_png(number)).decode()
        return {"content": [{"type": "image", "data": data, "mimeType": "image/png"}]}

    out = [list_figures_tables, read_section]
    if paper.pdf is not None:
        out += [ask_image] + ([view_page] if images else [])
    return out

"""Arm: results stated in running text, read by a model and checked against the text.

One call per article. The model returns each result with the sentence that states it. An entry is
kept only if its sentence is in the article (whitespace ignored) and its value is in the sentence;
the rest are dropped and counted, so the arm cannot emit a number the article does not print.

The article is the JATS or HTML file when there is one, otherwise the PDF text layer.
"""
from __future__ import annotations

import json
import re
import unicodedata
from pathlib import Path

NAME = "text-results"
MODELS = ["claude-opus-5-5"]
PROMPT = "prompts/text_results.md"
HERE = Path(__file__).resolve().parents[1]

SCHEMA = {
    "type": "object",
    "properties": {"results": {"type": "array", "items": {
        "type": "object",
        "properties": {k: {"type": "string"} for k in ("value", "sentence", "system", "metric", "dataset", "unit")},
        "required": ["value", "sentence", "system", "metric", "dataset", "unit"],
        "additionalProperties": False}}},
    "required": ["results"],
    "additionalProperties": False,
}


def squash(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").replace("−", "-").replace("­", "")
    return re.sub(r"\s+", "", s)


def article_files(folder: Path) -> list[Path]:
    """Main article files, markup before PDF; a PDF is used only when there is no markup article."""
    manifest = json.loads((folder / "manifest.json").read_text())
    main = [folder / f["path"] for f in manifest["files"] if f.get("role") == "main article"]
    markup = [p for p in main if p.suffix.lower() in (".xml", ".html", ".htm")]
    return markup or [p for p in main if p.suffix.lower() == ".pdf"]


def article_text(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            return "\n\n".join(p.extract_text() or "" for p in pdf.pages)
    from lxml import etree, html
    raw = path.read_bytes()
    tree = html.fromstring(raw) if path.suffix.lower() in (".html", ".htm") else etree.fromstring(raw)
    for el in tree.iter():
        if isinstance(el.tag, str) and el.tag.split("}")[-1] in ("script", "style", "ref-list", "table-wrap", "table"):
            el.clear(keep_tail=True)
    blocks = []
    for el in tree.iter():
        if isinstance(el.tag, str) and el.tag.split("}")[-1] in ("p", "title", "article-title", "h1", "h2", "h3", "li"):
            text = re.sub(r"\s+", " ", "".join(el.itertext())).strip()
            if text:
                blocks.append(text)
    return "\n\n".join(blocks)


def grounded(results: list[dict], text: str) -> tuple[list[dict], int]:
    doc, kept, dropped = squash(text), [], 0
    for r in results:
        sentence, value = squash(r["sentence"]), squash(r["value"])
        if value and value in sentence and sentence in doc:
            kept.append(r)
        else:
            dropped += 1
    return kept, dropped


def extract(folder: Path, prepass_dir: Path, config: dict, session, repeat: int) -> list[dict]:
    model = (config.get("models") or MODELS)[0]
    system = (HERE / PROMPT).read_text()
    preds = []
    for path in article_files(folder):
        text = article_text(path)
        if not text.strip():
            continue
        answer = session.ask(model, system, [{"type": "text", "text": text}], SCHEMA, repeat,
                             effort=config.get("effort", "high"))
        results = (answer["data"] or {}).get("results", [])
        kept, _ = grounded(results, text)
        rel = path.relative_to(folder).as_posix()
        for r in kept:
            preds.append({
                "pred_id": f"t{len(preds):06d}", "kind": "text", "file": rel, "table_ref": None, "address": None,
                "value": r["value"], "labels": [x for x in (r["system"], r["metric"], r["dataset"]) if x],
                "context": r["sentence"], "figure_id": None, "panel": None,
                "metric": r["metric"] or None, "system": r["system"] or None, "unit": r["unit"] or None,
                "metric_concept": None,
            })
    return preds

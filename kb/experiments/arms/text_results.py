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

X_TOLERANCE = 1.5


def squash(text: str) -> str:
    s = unicodedata.normalize("NFKC", text or "").replace("−", "-").replace("­", "")
    return re.sub(r"\s+", "", s)


def article_files(folder: Path) -> list[Path]:
    """Main article files, markup before PDF; a PDF is used only when there is no markup article."""
    manifest = json.loads((folder / "manifest.json").read_text())
    main = [folder / f["path"] for f in manifest["files"] if f.get("role") == "main article"]
    markup = [p for p in main if p.suffix.lower() in (".xml", ".html", ".htm")]
    return markup or [p for p in main if p.suffix.lower() == ".pdf"]


# Left out of an article's running text: what is no prose, tables (read by their own step), and a
# formula's TeX source, which stands beside its printed form ("±" would read "±\pm").
DROPPED = ("script", "style", "ref-list", "table-wrap", "table", "annotation", "annotation-xml")


# Journal XML gives one formula in several forms side by side (<alternatives>): one is read, the
# text form before MathML, never the TeX or the picture ("-0.016" would read "-0.016-0.016").
SEVERAL_FORMS = "alternatives"
READ_FIRST = ("textual-form", "math")
NOT_PRINTED = ("tex-math", "inline-graphic", "graphic")


def further_forms(el) -> list:
    """The forms of a formula not to read: all but its text form, else its MathML, else the first
    that is neither TeX nor a picture."""
    forms = [c for c in el if isinstance(c.tag, str)]
    name = lambda c: c.tag.split("}")[-1]  # noqa: E731
    kept = next((c for want in READ_FIRST for c in forms if name(c) == want), None)
    if kept is None:
        kept = next((c for c in forms if name(c) not in NOT_PRINTED), None)
    return [c for c in forms if c is not kept]


def article_text(path: Path) -> str:
    if path.suffix.lower() == ".pdf":
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            # The default tolerance joins the words of tightly set PDFs into one run of letters.
            return "\n\n".join(p.extract_text(x_tolerance=X_TOLERANCE) or "" for p in pdf.pages)
    from lxml import etree, html
    raw = path.read_bytes()
    tree = html.fromstring(raw) if path.suffix.lower() in (".html", ".htm") else etree.fromstring(raw)
    for el in tree.iter():
        if isinstance(el.tag, str) and el.tag.split("}")[-1] in DROPPED:
            el.clear(keep_tail=True)
    for el in list(tree.iter()):
        if isinstance(el.tag, str) and el.tag.split("}")[-1] == SEVERAL_FORMS:
            for extra in further_forms(el):
                extra.clear(keep_tail=False)
    blocks = []
    for el in tree.iter():
        if isinstance(el.tag, str) and el.tag.split("}")[-1] in ("p", "title", "article-title", "h1", "h2", "h3", "li"):
            text = re.sub(r"\s+", " ", "".join(el.itertext())).strip()
            if text:
                blocks.append(text)
    return "\n\n".join(blocks)


def words(text: str) -> list[str]:
    s = unicodedata.normalize("NFKC", text or "").replace("−", "-").replace("­", "").lower()
    return re.findall(r"[a-z0-9]+", s)


def pairs(tokens: list[str]) -> set[tuple[str, str]]:
    return set(zip(tokens, tokens[1:]))


def grounded(results: list[dict], text: str, min_pairs: float | None = None) -> tuple[list[dict], int]:
    """Kept: the value is in the sentence and the sentence is in the article. With `min_pairs`, a
    sentence not found whole still counts when that share of its consecutive word pairs is in the
    article and the value is too: a two-column PDF's text layer interleaves the columns line by
    line, so a sentence the model rebuilt across a line break is never found whole."""
    doc, kept, dropped = squash(text), [], 0
    doc_pairs = pairs(words(text)) if min_pairs is not None else set()
    for r in results:
        sentence, value = squash(r["sentence"]), squash(r["value"])
        ok = bool(value) and value in sentence and sentence in doc
        if not ok and min_pairs is not None and value and value in sentence and value in doc:
            sp = pairs(words(r["sentence"]))
            ok = bool(sp) and len(sp & doc_pairs) / len(sp) >= min_pairs
        if ok:
            kept.append(r)
        else:
            dropped += 1
    return kept, dropped


PLAIN = r"[-+]?\d+(?:[.,]\d+)*\s?%?"
TWO = re.compile(rf"^\s*({PLAIN})\s+(?:versus|vs\.?|and)\s+({PLAIN})\s*$", re.I)


JOINED = re.compile(r"^(.+?)\s+(?:versus|vs\.?|and)\s+(.+)$", re.I)


def one_number(results: list[dict]) -> list[dict]:
    """Each entry with one number as its value, as the prompt asks. A value that carries its unit
    ("18.42 s" with unit "s") loses it, since the unit has a field of its own; a percent sign stays,
    being part of the printed number, and so does a unit whose removal leaves letters ("1.1X–1.3X").
    A value that joins two plain numbers ("0.27 versus 0.81", "0.86 and 0.93") becomes two entries
    of the same sentence; where the system, the metric or the dataset is joined the same way ("low-depth
    versus high-depth cohort"), the first part goes with the first number and the second with the second.
    An interval or an error printed with a number ("0.85 ± 0.02", "0.99 (0.97-1.00)") is one value
    and is left whole."""
    out = []
    for r in results:
        value, unit = (r.get("value") or "").strip(), (r.get("unit") or "").strip()
        bare = value[: -len(unit)].strip() if unit and unit != "%" and value.endswith(unit) else ""
        if TWO.match(bare) or (re.search(r"\d$", bare) and not re.search(r"[^\W\d_]", bare)):
            value = bare
        both = TWO.match(value)
        if not both:
            out.append({**r, "value": value})
            continue
        # a list ("CLARK, Kraken and Kaiju") is one label of both numbers, not a pair
        parts = {k: JOINED.match(x) for k in ("system", "metric", "dataset") if "," not in (x := r.get(k) or "")}
        for at, number in enumerate(both.groups()):
            own = {k: m.group(at + 1).strip() for k, m in parts.items() if m}
            out.append({**r, **own, "value": number.strip()})
    return out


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
        kept, _ = grounded(results, text, config.get("min_pairs", 0.8))
        kept = one_number(kept)
        rel = path.relative_to(folder).as_posix()
        for r in kept:
            preds.append({
                "pred_id": f"t{len(preds):06d}", "kind": "text", "file": rel, "table_ref": None, "address": None,
                "value": r["value"], "labels": [x for x in (r["system"], r["metric"], r["dataset"]) if x],
                "row_labels": [], "column_labels": [], "dataset": r["dataset"] or None,
                "context": r["sentence"], "figure_id": None, "panel": None,
                "metric": r["metric"] or None, "system": r["system"] or None, "unit": r["unit"] or None,
                "metric_concept": None,
            })
    return preds

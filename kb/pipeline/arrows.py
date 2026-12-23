"""The direction a paper prints for a measure, carried to the tables that print none.

A paper says which way is better with an arrow beside a heading: "SF (%)(↓)" in Table 1. A second
table may print the same measure with no arrow ("Shortfall (%)" in a supplementary table), and the
paper ties the two names itself where it gives the short form: "... shortfall (SF)" in a caption.
`tied` gives each value whose own heading has no arrow the direction the paper prints for the same
heading elsewhere, or for the short form the paper gives that heading. The value's labels are not
changed; the direction goes in `printed_direction`, which the writer uses only when the metric's
concept has no direction of its own.
"""

from __future__ import annotations

import re

from kb.pipeline.contracts import ExtractedValue, Extraction
from kb.pipeline.structure.model import Document

UP, DOWN = "↑⬆", "↓⬇"
SHORT = re.compile(r"\(\s*([A-Za-z][\w.\-]{0,9})\s*[;,)]")
MIN_NAME = 3  # a shorter name is too little to tie through the paper's words


def arrow(text: str) -> str | None:
    up, down = any(c in text for c in UP), any(c in text for c in DOWN)
    return None if up == down else ("higher" if up else "lower")


def name(label: str) -> str:
    """A heading without its arrow and its bracketed unit: "SF (%)(↓)" and "SF (%)" are both "sf"."""
    text = re.sub(f"[{UP}{DOWN}]", " ", label)
    text = re.sub(r"\([^()]*\)", " ", text)
    return " ".join(re.sub(r"[^\w%]+", " ", text.casefold()).split())


def heading(record: ExtractedValue) -> str:
    columns = (record.model_extra or {}).get("column_labels")
    last = columns[-1] if isinstance(columns, list) and columns else None
    return str(last or record.metric or "")


def printed(doc: Extraction) -> dict[str, str]:
    """The direction of each heading printed with an arrow; a heading printed both ways has none."""
    seen: dict[str, set[str]] = {}
    for record in doc.records:
        text = heading(record)
        way = arrow(text)
        if way and name(text):
            seen.setdefault(name(text), set()).add(way)
    return {k: next(iter(v)) for k, v in seen.items() if len(v) == 1}


def short_forms(texts: list[str], known: dict[str, str]) -> list[tuple[str, str]]:
    """(the words before a bracketed short form, the short form's direction) for each short form
    that a heading with an arrow prints."""
    found = []
    for text in texts:
        for m in SHORT.finditer(text):
            way = known.get(name(m.group(1)))
            if way:
                found.append((" ".join(re.sub(r"[^\w%]+", " ", text[: m.start()].casefold()).split()), way))
    return found


def tied(doc: Extraction, document: Document) -> Extraction:
    known = printed(doc)
    if not known:
        return doc
    texts = [t.caption for t in document.tables if t.caption] + [p.text for p in document.passages]
    forms = short_forms(texts, known)
    changed: dict[str, ExtractedValue] = {}
    for record in doc.records:
        text = heading(record)
        key = name(text)
        if arrow(text) or not key:
            continue
        ways = {known[key]} if key in known else set()
        if not ways and len(key) >= MIN_NAME:
            ways = {way for before, way in forms if before == key or before.endswith(" " + key)}
        if len(ways) == 1:
            changed[record.pred_id] = record.model_copy(update={"printed_direction": next(iter(ways))})
    if not changed:
        return doc
    return doc.model_copy(update={"records": [changed.get(r.pred_id, r) for r in doc.records]})

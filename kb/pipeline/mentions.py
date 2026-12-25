"""Names a paper prints, found without a model: record names, abbreviations and reference lists.

A mention says where a name is printed in the source store: the passage or table (`place`, the
store's own id), the cell when it is a table label, and the character span in that text. Nothing
here decides what a paper evaluated; the output is a list of hints for stages that do.

    names(records, metric_labels)   the record names a paper may print, by squashed spelling
    match(text, names)              the longest record names printed in a text
    abbreviations(text)             "long form (SF)" pairs, Schwartz and Hearst (2003)
    reference_like(text)            whether a passage is reference-list text
    places(document)                every text a mention may be printed in
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Iterator
from typing import Any

from kb.pipeline.contracts import Mention
from kb.pipeline.structure.model import Document

SYSTEM = {"model", "method", "baseline", "pipeline"}
KINDS = ("system", "dataset", "benchmark", "metric", "task")
MAX_WORDS = 6  # a record name longer than this is a description, which no paper prints
LABEL_CHARS = 80  # a longer header or first-column cell is prose, not a label
CHUNK_WORDS = 180
# A tagger's memory grows with the square of a piece's length in its own tokens, and a sequence or
# an encoded file printed in a paper is one "word" of thousands of them. Prose stays far inside both.
CHUNK_CHARS = 2000
WORD_CHARS = 40
# A paper with a supplement of thousands of files has prose for hours of tagging. The pieces are in
# reading order, the article first, so the limit leaves out the end of the supplement.
TAG_PIECES = 1500

TOKEN = re.compile("[^\\s()\\[\\],;:'\"\u201c\u201d\u2018\u2019]+")
YEAR = re.compile(r"(?<!\d)(?:19|20)\d\d[a-z]?(?!\d)")
LOCATOR = re.compile(
    r"\b\d+\s*[:(]\s*\w?\d+|\b\d{1,5}\s*[\u2013-]\s*\d{1,5}\b|\bdoi\b|arXiv|bioRxiv|\bpp?\.\s*\d|\bvol\.", re.I
)
AUTHORS = re.compile(r"\b[A-Z][a-zà-ÿ'-]+,? (?:[A-Z]\.? ?){1,3}[,;&]|\bet al\b")
SHORT_FORM = re.compile(r"\(([A-Za-z][\w.+-]{1,11})\)")
REFERENCES = re.compile(r"referenc|bibliograph|works cited", re.I)

Names = dict[str, dict[tuple[str, str], str]]  # squashed spelling -> {(record id, kind): name as written}
# A tagger takes texts and returns, for each, (start, end, kind, score) spans; kind is one of KINDS.
Tagger = Callable[[list[str]], list[list[tuple[int, int, str, float]]]]


def squash(text: str) -> str:
    """A spelling with case, spaces and punctuation removed."""
    return re.sub(r"[\W_]", "", text.lower())


def _letters(text: str) -> str:
    return re.sub(r"[\W_]", "", text)


def names(records: Iterable[dict[str, Any]], metric_labels: Iterable[tuple[str, str]] = ()) -> Names:
    """The names a paper may print: each record's `name` and `reported_name`, and each metric label
    as (term, label). Excluded records, numbers and names of more than MAX_WORDS words are left out."""
    out: Names = {}

    def add(name: str | None, record: str, kind: str) -> None:
        name = (name or "").strip()
        key = squash(name)
        if len(key) < 2 or key.isdigit() or len(name.split()) > MAX_WORDS:
            return
        out.setdefault(key, {})[(record, kind)] = name

    for r in records:
        if r.get("status") == "excluded":
            continue
        kind = "system" if r.get("kind") in SYSTEM else str(r.get("kind"))
        add(r.get("name"), r["id"], kind)
        add((r.get("attributes") or {}).get("reported_name"), r["id"], kind)
    for term, label in metric_labels:
        add(label, f"metric:{term}", "metric")
    return out


def metric_labels(turtle: str) -> list[tuple[str, str]]:
    """(term, label) for each English preferred or alternative label of a SKOS concept."""
    out, term = [], None
    for line in turtle.splitlines():
        if m := re.match(r"^:(\S+) a skos:Concept", line):
            term = m.group(1)
        if (m := re.search(r'skos:(?:pref|alt)Label "(.*)"@en', line)) and term:
            out.append((term, m.group(1)))
    return out


def doubled(found: Names) -> list[dict[str, Any]]:
    """Spellings held by two or more records of one kind: where a name alone cannot pick a record."""
    out = []
    for key in sorted(found):
        by_kind: dict[str, list[str]] = {}
        for (record, kind), _ in sorted(found[key].items()):
            by_kind.setdefault(kind, []).append(record)
        for kind, records in by_kind.items():
            if len(records) > 1:
                name = next(n for (r, k), n in found[key].items() if r == records[0] and k == kind)
                out.append({"name": name, "kind": kind, "records": records})
    return out


def match(text: str, found: Names) -> list[tuple[int, int, str, dict[tuple[str, str], str]]]:
    """The longest record names printed in the text, as (start, end, printed, records). A one-word
    name must be printed in the record's own capitals ("Evo", not "evo"); a longer one may differ
    in case."""
    tokens = [(m.start(), m.end()) for m in TOKEN.finditer(text)]
    out, i = [], 0
    while i < len(tokens):
        step = 1
        for n in range(min(MAX_WORDS, len(tokens) - i), 0, -1):
            start = tokens[i][0]
            printed = text[start : tokens[i + n - 1][1]].rstrip(".")
            held = found.get(squash(printed)) or {}
            ok = {k: v for k, v in held.items() if len(v.split()) > 1 or _letters(v) == _letters(printed)}
            if ok:
                out.append((start, start + len(printed), printed, ok))
                step = n
                break
        i += step
    return out


def abbreviations(text: str) -> list[tuple[str, str]]:
    """(short form, long form) pairs a text defines as "long form (SF)". Each character of the short
    form is matched right to left in the words before the bracket, and its first character must
    begin a word."""
    out = []
    for m in SHORT_FORM.finditer(text):
        short = m.group(1)
        if short.lower() == short:
            continue
        words = text[: m.start()].split()[-min(len(short) + 5, len(short) * 2) :]
        before = " ".join(words)
        s, at = len(short) - 1, len(before) - 1
        while s >= 0:
            c = short[s].lower()
            if not c.isalnum():
                s -= 1
                continue
            while at >= 0 and (before[at].lower() != c or (s == 0 and at > 0 and before[at - 1].isalnum())):
                at -= 1
            if at < 0:
                break
            s -= 1
            at -= 1
        if s < 0:
            long = before[at + 1 :].strip()
            if len(long) > len(short) and len(long.split()) <= len(short) * 2 + 2 and squash(long) != squash(short):
                out.append((short, long))
    return out


def reference_like(text: str) -> bool:
    """Whether a passage is reference-list text, judged from the text alone because a PDF carries no
    section names. A reference entry has a year, a volume, page or DOI, and an author list, and
    body prose rarely has all three this densely."""
    words = len(text.split())
    if words < 8:
        return False
    years, locators, authors = len(YEAR.findall(text)), len(LOCATOR.findall(text)), len(AUTHORS.findall(text))
    return bool(years and locators and authors) and (years + locators + authors) * 100 / words >= 12


def places(doc: Document) -> Iterator[tuple[str, int, int, str, str]]:
    """(place, row, col, role, text) of every text a mention may be printed in. Row and column are 0
    unless the text is a table's header or first-column cell (role `label`). A table's caption is
    given once: as its passage when the reader made one, else under the table."""
    for p in doc.passages:
        refs = REFERENCES.search(p.section) or reference_like(p.text)
        yield p.id, 0, 0, "references" if refs else "body", p.text
    prose = {p.text for p in doc.passages}  # a markup reader gives a caption as a passage too
    for t in doc.tables:
        if t.caption and t.caption not in prose:
            yield t.id, 0, 0, "caption", t.caption
        for c in t.cells:
            if (c.header or c.col == 1) and re.search(r"[A-Za-z]{2}", c.text) and len(c.text) < LABEL_CHARS:
                yield t.id, c.row, c.col, "label", c.text


def chunks(
    text: str, size: int = CHUNK_WORDS, chars: int = CHUNK_CHARS, word: int = WORD_CHARS
) -> Iterator[tuple[int, str]]:
    """(offset, text) pieces of at most `size` words and `chars` characters, for a tagger with a
    short window. A run of characters longer than `word` is not a word of prose: it ends the piece
    and is in none."""
    first = last = None
    count = 0
    for m in re.finditer(r"\S+", text):
        long = m.end() - m.start() > word
        if first is not None and (long or count == size or m.end() - first > chars):
            yield first, text[first:last]
            first, count = None, 0
        if long:
            continue
        if first is None:
            first = m.start()
        last, count = m.end(), count + 1
    if first is not None:
        yield first, text[first:last]


def untagged(doc: Document, most: int = TAG_PIECES) -> int:
    """How many pieces of a document's prose are past the limit `find` gives a tagger."""
    pieces = sum(1 for _, _, _, role, text in places(doc) if role in ("body", "caption") for _ in chunks(text))
    return max(0, pieces - most)


def find(
    doc: Document, found: Names, tagger: Tagger | None = None, batch: int = 8, most: int = TAG_PIECES
) -> list[Mention]:
    """Every mention in a document: record names everywhere, abbreviations and tagged spans in
    prose and captions. Reference lists are searched for record names only. A tagger is given the
    first `most` pieces of prose."""
    out: list[Mention] = []
    to_tag: list[tuple[str, str, int, str]] = []
    for place, row, col, role, text in places(doc):
        at = {"place": place, "row": row, "col": col, "role": role}
        for start, end, printed, records in match(text, found):
            kinds = {kind for _, kind in records}
            kind = kinds.pop() if len(kinds) == 1 else ""  # records of two kinds hold the name: undecided
            held = sorted(r for r, _ in records)
            out.append(Mention(by="record", start=start, end=end, text=printed, kind=kind, records=held, **at))
        if role in ("body", "caption"):
            out += [Mention(by="abbreviation", text=short, long=long, **at) for short, long in abbreviations(text)]
            to_tag += [(place, role, offset, piece) for offset, piece in chunks(text)]
    if tagger:
        to_tag = to_tag[:most]
        for i in range(0, len(to_tag), batch):
            group = to_tag[i : i + batch]
            for (place, role, offset, piece), spans in zip(group, tagger([g[3] for g in group]), strict=True):
                for start, end, kind, score in spans:
                    out.append(
                        Mention(
                            by="tagger",
                            place=place,
                            role=role,
                            start=offset + start,
                            end=offset + end,
                            text=piece[start:end],
                            kind=kind,
                            score=round(score, 3),
                        )
                    )
    return out

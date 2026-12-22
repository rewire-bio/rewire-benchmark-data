"""What the paper says around a table, for a step that must decide what its rows and columns are.

A value reaches the link stage as its row and column labels. Often they do not name the system on
their own: "HS" is a mode named in the caption, "- hit labels" is the row above without something,
"TF" is defined in the methods. `packet` gathers, for one table, figure or passage, the places in
the paper where that is said. It uses the workspace (workspace.py), so every piece has a locator,
and calls no model:

    title      the paper's title
    caption    the caption of the table or figure, with its footnotes
    grid       the table as printed: its header rows and the rows that hold the labels asked about
    mentions   sentences that refer to the table or figure by its number
    defined    for each label, the sentences that hold it, one that introduces it first

Each piece is cut to a fixed number of characters, so a packet's size does not grow with the paper.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from kb.pipeline.agent.workspace import Doc, Workspace, render_grid

CAPTION_CHARS, GRID_CHARS, SENTENCE_CHARS = 1200, 5000, 420
MENTIONS, SENTENCES_PER_LABEL, LABELS = 4, 3, 40
SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z(\[])")
NUMBERED = re.compile(r"((?:supplementary|extended data)\s+)?(table|fig(?:ure)?\.?)\s*:?\s*(s?\d+)", re.I)
INTRODUCES = r"(?:\({0}\)|(?:called|termed|named|denoted|referred to as|defined as|abbreviated)\W+(?:\w+\W+){{0,3}}{0})"
WORDLESS = re.compile(r"[\W\d_]*$")


@dataclass
class Packet:
    title: str = ""
    caption: str = ""
    grid: str = ""
    mentions: list[tuple[str, str]] = field(default_factory=list)  # (locator, sentence)
    defined: dict[str, list[tuple[str, str]]] = field(default_factory=dict)  # label -> the same

    def render(self) -> str:
        parts = [f"Caption: {self.caption}"] if self.caption else []
        if self.grid:
            parts.append(f"As printed:\n{self.grid}")
        if self.mentions:
            parts.append("The paper on this table or figure:\n" + "\n".join(f"- [{w}] {s}" for w, s in self.mentions))
        for label, held in self.defined.items():
            parts.append(f"The paper on {label!r}:\n" + "\n".join(f"- [{w}] {s}" for w, s in held))
        return "\n\n".join(parts)

    def text(self) -> str:
        """The words a candidate search may read: the caption and every sentence."""
        held = [s for found in self.defined.values() for _, s in found]
        return "\n".join([self.caption, *(s for _, s in self.mentions), *held])


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def number_of(name: str) -> str:
    """Such as "table 3" or "supplementary table 4" in a table reference, caption or locator; "" if it has none."""
    found = NUMBERED.search(name or "")
    if not found:
        return ""
    kind = "table" if found.group(2).lower().startswith("t") else "figure"
    return f"{'supplementary ' if found.group(1) else ''}{kind} {found.group(3).lower()}"


def prose(space: Workspace) -> list[tuple[str, str]]:
    """Every sentence of the article, or of a deposit's text files, with its locator."""
    kind = "section" if any(d.kind == "section" for d in space.docs) else "page"
    docs = [d for d in space.docs if d.kind == kind or d.kind == "caption" or d.locator.startswith("text:")]
    return [(d.locator, clean(s)) for d in docs for s in SENTENCE.split(clean(d.text)) if s.strip()]


def table_doc(space: Workspace, ref: str, caption: str, labels: list[str]) -> Doc | None:
    """The table a reference points to: by its number, else the grid or page that holds most of the
    labels asked about. Of several sheets or tables with the same share, the one the reference names."""
    want = number_of(caption) or number_of(ref)
    for d in space.docs:
        if want and d.kind == "table" and number_of(d.title) == want:
            return d
    tail = re.split(r"[!#/]", ref)[-1].lower()

    def rank(d: Doc) -> tuple:
        low = d.text.lower()
        held = sum(x.lower() in low for x in labels)
        return bool(want) and want in low, held, bool(tail) and tail in d.locator.lower()

    pool = [d for d in space.docs if d.kind in ("table", "data", "page")]
    best = max(pool, key=rank, default=None)
    return best if best is not None and rank(best)[1] else None


def grid_of(doc: Doc | None, labels: list[str]) -> str:
    """The table as printed, long ones cut to the header and the rows that hold a label, each with
    the row above it. A page of a PDF is given as its text from the first label or caption on."""
    if doc is None:
        return ""
    if doc.rows is None:
        lines = doc.text.splitlines()
        hits = [n for n, line in enumerate(lines) if any(x.lower() in line.lower() for x in labels)]
        return "\n".join(lines[max(0, hits[0] - 12) :])[:GRID_CHARS] if hits else ""
    keep = {0, 1, 2}
    for n, row in enumerate(doc.rows):
        if any(x.strip().lower() == str(c).strip().lower() for x in labels for c in row):
            keep |= {n - 1, n}
    return render_grid([doc.rows[n] for n in sorted(keep) if 0 <= n < len(doc.rows)])[:GRID_CHARS]


def holding(label: str, sentences: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """The sentences that hold a label as whole words, one that introduces it first. A short label is
    matched with its case, since "HS" and "hs" are different things."""
    bare = clean(re.sub(r"^[+\u2212\u2013-]\s*|^w/o\s+", "", label))
    if len(bare) < 2 or WORDLESS.match(bare):
        return []
    flags = re.I if len(bare) > 5 else 0
    whole = re.compile(rf"(?<![\w]){re.escape(bare)}(?![\w])", flags)
    intro = re.compile(INTRODUCES.format(re.escape(bare)), re.I if flags else 0)
    held = [(w, s) for w, s in sentences if whole.search(s)]
    # One that introduces the label first, then those that say most about it.
    held.sort(key=lambda x: (not intro.search(x[1]), -len(whole.findall(x[1]))))
    out: dict[str, str] = {}
    for where, sentence in held:
        at = whole.search(sentence)
        start = max(0, (at.start() if at else 0) - SENTENCE_CHARS // 2)
        out.setdefault(sentence[start : start + SENTENCE_CHARS], where)
    return [(where, text) for text, where in out.items()][:SENTENCES_PER_LABEL]


def packet(space: Workspace, title: str, ref: str, caption: str, labels: list[str]) -> Packet:
    """What the paper says around one table, figure or passage. `labels` are the labels to explain."""
    labels = list(dict.fromkeys(clean(x) for x in labels if clean(x)))
    doc = table_doc(space, ref, caption, labels)
    want = number_of(caption) or number_of(ref)
    printed = [d.text for d in space.docs if d.kind == "caption" and want and number_of(d.locator) == want]
    full = max([caption or "", *(printed or [""])], key=len)
    if doc is not None and doc.kind == "table" and len(doc.text.split("\n", 1)[0]) > len(full):
        full = doc.text.split("\n", 1)[0]
    sentences = prose(space)
    mentions = [(w, s[:SENTENCE_CHARS]) for w, s in sentences if want and number_of(s) == want][:MENTIONS]
    seen = {s for _, s in mentions}
    defined = {}
    for label in labels[:LABELS]:
        held = [(w, s) for w, s in holding(label, sentences) if s not in seen]
        if held:
            defined[label] = held
            seen |= {s for _, s in held}
    return Packet(clean(title), clean(full)[:CAPTION_CHARS], grid_of(doc, labels), mentions, defined)

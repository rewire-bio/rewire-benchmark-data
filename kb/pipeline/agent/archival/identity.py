"""Is this file the paper asked for? Checked by code on every file the agent keeps, on every path.

A DOI decides: the paper's own DOI passes, its preprint's DOI passes as a preprint, any other DOI
fails (a lab page often hosts a later review). With no DOI, most long words of the title must be on
the first pages, and a title of under four long words is too common to tell papers apart.
A supplement is checked for the byte rules only: supplements rarely carry the paper's DOI.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

DOI = re.compile(r"\b(10\.\d{4,9}/[^\s\"<>]+)", re.I)
PREPRINT_DOI = ("10.1101/", "10.64898/", "10.21203/", "10.26434/", "10.48550/", "10.20944/", "10.31219/")
SUPPLEMENT_HEAD = re.compile(
    r"^\W*supplementa|supplementary (?:information|materials?|data|text|figures|methods)"
    r"|supporting information|in the format provided by the authors",
    re.I,
)
TITLE_SHARE = 0.8
MIN_TITLE_WORDS = 4


@dataclass
class Paper:
    title: str
    doi: str | None = None
    aliases: list[str] = field(default_factory=list)  # other DOIs of the same work (preprint, versions)

    def dois(self) -> set[str]:
        out = {d.lower() for d in [self.doi or "", *self.aliases] if d}
        return {unversioned(d) for d in out}


def is_preprint(paper: Paper) -> bool:
    return bool(paper.doi) and unversioned(paper.doi).startswith(PREPRINT_DOI)


def unversioned(doi: str) -> str:
    """Research Square and ChemRxiv show a versioned DOI (…/v1, -v2); the record keeps it bare."""
    doi = doi.lower().rstrip(".,;)]")
    return re.sub(r"(/v\d+|-v\d+)$", "", doi)


def front_text(raw: bytes, kind: str) -> str:
    """The text where a paper names itself: PDF pages 1 and 2, JATS front matter, HTML head and top."""
    if kind == "pdf":
        try:
            import pdfplumber

            with pdfplumber.open(io.BytesIO(raw)) as pdf:
                return "\n".join((p.extract_text() or "") for p in pdf.pages[:2])
        except Exception:
            return ""
    text = raw[:200_000].decode("utf-8", "ignore")
    if kind == "xml":
        front = re.search(r"<front>.*?</front>", text, re.S)
        text = front.group(0) if front else text[:20_000]
    else:
        text = text[:40_000]
    text = re.sub(r"<meta[^>]+?(?:citation_doi|dc\.identifier)[^>]+?content=\"([^\"]+)\"", r" \1 ", text, flags=re.I)
    return re.sub(r"<[^>]+>", " ", text)


def check(text: str, paper: Paper, first_part: int = 300) -> tuple[bool, str | None, str]:
    """(is this paper, role override or None, why) from the front text of a file."""
    if not text.strip():
        return False, None, "no readable text"
    if SUPPLEMENT_HEAD.search(text[:first_part]):
        return False, None, "a supplement, not the article"
    ids = paper.dois()
    # A PDF line break often falls inside the DOI ("https://doi.org/10.\n1016/..."): join it.
    head = text[:6000]
    joined = re.sub(r"(?<=[./_-])\s*\n\s*", "", head)
    found = {unversioned(d) for d in DOI.findall(head) + DOI.findall(joined)}
    found = {d.removeprefix("https://doi.org/") for d in found}
    if found & ids:
        doi = sorted(found & ids)[0]
        own = unversioned(paper.doi or "")
        role = "preprint" if doi.startswith(PREPRINT_DOI) and doi != own else None
        return True, role, f"names {doi}"
    words = [w for w in re.findall(r"[a-z0-9]+", paper.title.lower()) if len(w) > 3]
    have = set(re.findall(r"[a-z0-9]+", text.lower()))
    hit = sum(w in have for w in words) / len(words) if words else 0.0
    if found and hit < 1.0:
        return False, None, f"names another DOI ({sorted(found)[0]})"
    if len(words) < MIN_TITLE_WORDS:
        return False, None, "title too short to match without the DOI"
    return hit >= TITLE_SHARE, None, f"title words {hit:.0%}"

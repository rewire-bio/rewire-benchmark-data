"""A web page as the agent reads it: what the page says it is, its links by number, its text in parts.

Publishers and repositories describe an article in `citation_*` meta tags (the Highwire tags Google
Scholar, Zotero and Unpaywall read): `citation_pdf_url` is the PDF on nearly every site. Those come
first, so the agent rarely has to hunt through links.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from html.parser import HTMLParser
from urllib.parse import urljoin

# The tags that say what the page is and where its files are. Not citation_reference or
# citation_author_institution: a page can carry hundreds, and a small model reads every token.
META_KEEP = re.compile(
    r"^(citation_(title|doi|pdf_url|xml_url|full_html_url|fulltext_html_url|publisher|journal_title|date"
    r"|publication_date|online_date|firstpage|abstract_html_url|supplementary_material|dataset)|dc\.identifier"
    r"|dc\.type|og:title|og:type)$",
    re.I,
)
PART = 1500  # characters of text in one part: small models pay for every token
FILE_LINK = re.compile(r"\.(?:pdf|xml|docx?|xlsx?|zip|csv|tsv|pptx?|gz|tar|txt)(?:[?#]|$)|/pdf\b|download", re.I)
SUPP_WORDS = re.compile(
    r"supplement|supporting|additional file|extended data|source data|\bdataset\b|\bmmc\d|/esm/|moesm|media-\d"
    r"|\b(?:table|data|figure|fig|movie|video|file|appendix|text|note)\s*S\d+\b",
    re.I,
)
BOT_CHECK = re.compile(r"captcha|cf-chl|just a moment|verify you are human|access denied|are you a robot", re.I)
SKIP_TAGS = {"script", "style", "noscript", "svg", "template"}


@dataclass
class Link:
    ref: int
    href: str
    text: str


@dataclass
class Page:
    url: str
    title: str = ""
    meta: dict[str, list[str]] = field(default_factory=dict)
    links: list[Link] = field(default_factory=list)
    headings: list[str] = field(default_factory=list)
    text: str = ""

    @property
    def bot_check(self) -> bool:
        return bool(BOT_CHECK.search(self.title)) or (len(self.text) < 3000 and bool(BOT_CHECK.search(self.text)))

    def parts(self) -> int:
        return max(1, -(-len(self.text) // PART))

    def part(self, n: int) -> str:
        return self.text[(n - 1) * PART : n * PART]

    def file_links(self) -> list[Link]:
        return [ln for ln in self.links if FILE_LINK.search(ln.href) or supplement_like(ln)]

    def link(self, ref: int) -> Link | None:
        return next((ln for ln in self.links if ln.ref == ref), None)

    def summary(self, part: int = 1, max_links: int = 30) -> str:
        """What the agent sees when it opens or reads a page."""
        lines = [f"URL: {self.url}", f"Title: {self.title}"]
        if self.bot_check:
            lines.append("NOTE: this page is a bot check or an access block; a script cannot get past it.")
        for name in sorted(self.meta):
            for value in self.meta[name][:3]:
                lines.append(f"meta {name}: {value[:200]}")
        if self.headings:
            lines.append("Headings: " + " | ".join(h[:60] for h in self.headings[:15]))
        files = self.file_links()
        if files:
            lines.append("File and supplement links:")
            lines += [f"  [{ln.ref}] {ln.text[:80]} -> {ln.href[:200]}" for ln in files[:max_links]]
        others = [ln for ln in self.links if ln not in files]
        lines.append(f"Other links: {len(others)} (read_page shows them)")
        lines.append(f"Text, part {part} of {self.parts()}:")
        lines.append(self.part(part))
        return "\n".join(lines)

    def all_links(self, start: int = 0, count: int = 40) -> str:
        chosen = self.links[start : start + count]
        out = [f"Links {start + 1} to {start + len(chosen)} of {len(self.links)}:"]
        out += [f"  [{ln.ref}] {ln.text[:80]} -> {ln.href[:200]}" for ln in chosen]
        return "\n".join(out)


def supplement_like(link: Link) -> bool:
    return bool(SUPP_WORDS.search(link.text) or SUPP_WORDS.search(link.href))


class _Parser(HTMLParser):
    def __init__(self, base: str):
        super().__init__(convert_charrefs=True)
        self.base = base
        self.page = Page(url=base)
        self.skip = 0
        self.in_title = False
        self.heading: list[str] | None = None
        self.anchor: dict | None = None
        self.text: list[str] = []
        self.seen: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        a = {k.lower(): (v or "") for k, v in attrs}
        if tag in SKIP_TAGS:
            self.skip += 1
        elif tag == "title":
            self.in_title = True
        elif tag == "meta":
            name = a.get("name") or a.get("property") or ""
            if META_KEEP.search(name) and a.get("content"):
                self.page.meta.setdefault(name.lower(), []).append(html.unescape(a["content"]).strip())
        elif tag in ("h1", "h2", "h3"):
            self.heading = []
        elif tag == "a" and a.get("href"):
            self.anchor = {"href": urljoin(self.base, a["href"].strip()), "text": [], "title": a.get("title", "")}
        elif tag in ("p", "div", "br", "li", "tr", "section"):
            self.text.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag in SKIP_TAGS and self.skip:
            self.skip -= 1
        elif tag == "title":
            self.in_title = False
        elif tag in ("h1", "h2", "h3") and self.heading is not None:
            words = " ".join("".join(self.heading).split())
            if words:
                self.page.headings.append(words)
            self.heading = None
        elif tag == "a" and self.anchor is not None:
            href = self.anchor["href"].split("#", 1)[0]
            # A link to a place on this same page (#SD2, #ref1) is not another page or file.
            if href.startswith("http") and href not in self.seen and href != self.base.split("#", 1)[0]:
                self.seen.add(href)
                words = " ".join("".join(self.anchor["text"]).split()) or self.anchor["title"]
                self.page.links.append(Link(len(self.page.links) + 1, href, words))
            self.anchor = None

    def handle_data(self, data: str) -> None:
        if self.skip:
            return
        if self.in_title:
            self.page.title += data
            return
        if self.heading is not None:
            self.heading.append(data)
        if self.anchor is not None:
            self.anchor["text"].append(data)
        self.text.append(data)


def parse(body: bytes, url: str) -> Page:
    p = _Parser(url)
    p.feed(body.decode("utf-8", "ignore"))
    page = p.page
    page.title = " ".join(page.title.split())
    page.text = re.sub(r"[ \t\r\f\v]+", " ", "".join(p.text))
    page.text = re.sub(r"\s*\n\s*", "\n", page.text).strip()
    return page

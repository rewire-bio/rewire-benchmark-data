"""Everything an agent may read about one paper, each piece with a locator it can cite.

`Workspace.build(files, get)` takes the paper's archived files [(role, name, bytes)] and, through
`get` (a GET returning bytes or None), the GitHub repositories the paper links. It holds:

    section:<heading>        a section of the article markup
    caption:<label>          a figure or table caption
    table:<label>            a table of the article markup, as a grid with its footnotes
    page:<n>                 the text of PDF page n
    data:<file>[#<sheet>]    a CSV, TSV or Excel file: a supplement, or a table in a repository
    code:<owner>/<repo>/<path>   a text file of a linked repository

`find` ranks them all with BM25; `open` returns one (and remembers that the run opened it);
`check(locator, quote)` is the evidence rule: an answer counts only if its quote is printed at its
locator and the run opened that locator. Nothing here calls a model.
"""

from __future__ import annotations

import csv
import io
import json
import math
import re
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from kb.pipeline import legacy
from kb.pipeline.agent.paper import Paper

Get = Callable[[str], "bytes | None"]

GITHUB = re.compile(r"github\.com/([\w.-]+)/([\w.-]+?)(?:\.git)?(?=[/#?\s)\],;\"'<]|\.?\s|\.?$)", re.I)
ZENODO = re.compile(r"(?:zenodo\.org/records?/|10\.5281/zenodo\.)(\d+)", re.I)
FIGSHARE = re.compile(r"(?:figshare\.com/articles/(?:[^/\s]+/)*|10\.6084/m9\.figshare\.)(\d+)", re.I)
DRYAD = re.compile(r"10\.5061/dryad\.([a-z0-9]+)", re.I)
NOT_REPOS = {"orgs", "features", "about", "topics", "collections", "sponsors", "marketplace"}
DATA_SUFFIX = (".csv", ".tsv", ".xlsx", ".xlsm")
TEXT_SUFFIX = (".md", ".txt", ".py", ".r", ".ipynb", ".json", ".yaml", ".yml", ".toml", ".cfg", ".sh", ".rst", ".tex")
MAX_TEXT_BYTES = 300_000
MAX_INDEXED = 60  # repository files read when the workspace is built
SIDE_BY_SIDE = 8  # files of one repository fetched at a time
MAX_GRID_ROWS = 60
# A paper's own words outrank its PDF pages (which repeat them) and its code, when no kind is asked for.
KIND_WEIGHT = {"section": 1.0, "table": 1.0, "caption": 1.0, "data": 0.9, "page": 0.8, "code": 0.6}
WORD = re.compile(r"[a-z0-9]+(?:[.%][a-z0-9]+)*%?")


def links(text: str) -> dict[str, list[str]]:
    """Code and data the paper points to: GitHub repositories and Zenodo, figshare and Dryad ids."""
    repos = {
        f"https://github.com/{owner}/{name}"
        for owner, name in GITHUB.findall(text or "")
        if owner.lower() not in NOT_REPOS
    }
    return {
        "github": sorted(repos),
        "zenodo": sorted(set(ZENODO.findall(text or ""))),
        "figshare": sorted(set(FIGSHARE.findall(text or ""))),
        "dryad": sorted(set(DRYAD.findall(text or ""))),
    }


def _clean(text: str) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def _tag(el: Any) -> str:
    return el.tag.split("}")[-1].lower() if isinstance(el.tag, str) else ""


def markup_tables(data: bytes) -> list[dict]:
    """[{"id", "caption", "rows", "foot"}] of the tables in JATS XML or HTML."""
    from lxml import etree
    from lxml import html as lxml_html

    try:
        tree = etree.fromstring(data)
    except etree.XMLSyntaxError:
        try:
            tree = lxml_html.fromstring(data)
        except Exception:
            return []
    out = []
    for wrap in tree.iter():
        if _tag(wrap) not in ("table-wrap", "figure") or not any(_tag(t) == "table" for t in wrap.iter()):
            continue
        label = next((_clean("".join(c.itertext())) for c in wrap if _tag(c) == "label"), "")
        caption = next((_clean("".join(c.itertext())) for c in wrap if _tag(c) in ("caption", "figcaption")), "")
        foot = " ".join(_clean("".join(c.itertext())) for c in wrap if _tag(c) == "table-wrap-foot")
        table = next(t for t in wrap.iter() if _tag(t) == "table")
        rows = [
            [_clean("".join(c.itertext())) for c in tr if _tag(c) in ("td", "th")]
            for tr in table.iter()
            if _tag(tr) == "tr"
        ]
        out.append(
            {"id": label or f"Table {len(out) + 1}", "caption": caption, "rows": [r for r in rows if r], "foot": foot}
        )
    return out


def column_name(i: int) -> str:
    name = ""
    i += 1
    while i:
        i, rest = divmod(i - 1, 26)
        name = chr(65 + rest) + name
    return name


def render_grid(rows: list[list[str]], max_rows: int = MAX_GRID_ROWS) -> str:
    """A grid as a markdown table with numbered rows and lettered columns, so a cell can be cited."""
    if not rows:
        return "(empty table)"
    width = max(len(r) for r in rows)
    lines = ["| row | " + " | ".join(column_name(i) for i in range(width)) + " |", "|" + " --- |" * (width + 1)]
    for n, row in enumerate(rows[:max_rows]):
        cells = [str(c).replace("|", "/").replace("\n", " ") for c in row] + [""] * (width - len(row))
        lines.append(f"| {n} | " + " | ".join(cells) + " |")
    if len(rows) > max_rows:
        lines.append(f"({len(rows) - max_rows} more rows)")
    return "\n".join(lines)


def data_grids(name: str, data: bytes) -> dict[str, list[list[str]]]:
    """{locator name: rows} of a CSV, TSV or Excel file; {} for anything else or an unreadable file."""
    lower = name.lower()
    if lower.endswith((".csv", ".tsv")):
        text = data.decode("utf-8-sig", "replace").replace("\x00", "")
        delim = "\t" if lower.endswith(".tsv") else ","
        try:
            return {name: list(csv.reader(io.StringIO(text, newline=""), delimiter=delim))}
        except csv.Error:  # a field over the csv module's limit (a sequence in one cell): not a table to read
            return {}
    if lower.endswith((".xlsx", ".xlsm")):
        import openpyxl

        try:
            book = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except Exception:
            return {}
        out = {}
        for sheet in book.worksheets:
            rows = [["" if v is None else str(v) for v in row] for row in sheet.iter_rows(values_only=True)]
            rows = [r for r in rows if any(r)]
            if rows:
                out[f"{name}#{sheet.title}"] = rows
        return out
    return {}


class Repo:
    """One GitHub repository at a pinned commit: its file tree, read lazily."""

    def __init__(self, owner: str, name: str, commit: str, tree: list[tuple[str, int]], get: Get):
        self.owner, self.name, self.commit, self.tree, self.get = owner, name, commit, tree, get
        self._text: dict[str, str | None] = {}
        self._raw: dict[str, bytes | None] = {}

    @classmethod
    def open(cls, url: str, get: Get) -> Repo | None:
        repo = legacy.file("extractor/repo.py", "extractor_repo")
        parsed = repo.parse(url)
        if not parsed:
            return None
        owner, name = parsed
        head = get(f"https://api.github.com/repos/{owner}/{name}/commits/HEAD")
        if head is None:
            return None
        sha = json.loads(head)["sha"]
        listing = get(f"https://api.github.com/repos/{owner}/{name}/git/trees/{sha}?recursive=1")
        if listing is None:
            return None
        entries = json.loads(listing).get("tree", [])
        tree = sorted((e["path"], e.get("size") or 0) for e in entries if e.get("type") == "blob")
        return cls(owner, name, sha, tree, get)

    @property
    def slug(self) -> str:
        return f"{self.owner}/{self.name}"

    def fetch(self, paths: list[str]) -> None:
        """Read these files side by side and keep them for `raw`. One at a time, a repository of 900
        small files took four minutes of a five-minute stage, nearly all of it waiting on the network."""
        from concurrent.futures import ThreadPoolExecutor

        wanted = [p for p in dict.fromkeys(paths) if p not in self._raw]
        with ThreadPoolExecutor(max_workers=SIDE_BY_SIDE) as pool:
            self._raw.update(zip(wanted, pool.map(self._get, wanted), strict=True))

    def raw(self, path: str) -> bytes | None:
        if path not in self._raw:
            self._raw[path] = self._get(path)
        return self._raw[path]

    def _get(self, path: str) -> bytes | None:
        import urllib.parse

        size = dict(self.tree).get(path)
        if size is None or size > MAX_TEXT_BYTES * 10:
            return None
        try:
            return self.get(f"https://raw.githubusercontent.com/{self.slug}/{self.commit}/{urllib.parse.quote(path)}")
        except Exception:  # one unreadable file does not stop the others
            return None

    def reads(self, path: str) -> bool:
        """A text file small enough to read."""
        return path.lower().endswith(TEXT_SUFFIX) and dict(self.tree).get(path, MAX_TEXT_BYTES + 1) <= MAX_TEXT_BYTES

    def read(self, path: str) -> str | None:
        """The text of a text file, or None (missing, binary or too large)."""
        if path not in self._text:
            data = self.raw(path) if self.reads(path) else None
            self._text[path] = data.decode("utf-8", "replace") if data is not None else None
        return self._text[path]

    def ranked(self) -> list[str]:
        """Paths most likely to hold results first (the extractor's ranking)."""
        repo = legacy.file("extractor/repo.py", "extractor_repo")
        return sorted((p for p, _ in self.tree), key=repo.rank)

    def grep(self, pattern: str, limit: int = 40) -> list[str]:
        """'<path>:<line>: <text>' for lines matching `pattern` (case-insensitive) in the text files read so far
        and in the most likely ones."""
        try:
            rx = re.compile(pattern, re.I)
        except re.error:
            rx = re.compile(re.escape(pattern), re.I)
        hits = []
        for path in self.ranked()[:MAX_INDEXED]:
            text = self.read(path)
            for n, line in enumerate((text or "").splitlines(), 1):
                if rx.search(line):
                    hits.append(f"{path}:{n}: {line.strip()[:200]}")
                    if len(hits) >= limit:
                        return hits
        return hits


@dataclass
class Doc:
    locator: str
    kind: str  # section | caption | table | page | data | code
    title: str
    text: str
    rows: list[list[str]] | None = None


@dataclass
class Workspace:
    docs: list[Doc] = field(default_factory=list)
    repos: list[Repo] = field(default_factory=list)
    links: dict[str, list[str]] = field(default_factory=dict)
    paper: Paper | None = None
    opened: set[str] = field(default_factory=set)
    notes: list[str] = field(default_factory=list)  # what could not be read, e.g. a repository GitHub refused

    @classmethod
    def build(
        cls, files: list[tuple[str, str, bytes]], get: Get | None = None, repositories: tuple[str, ...] = ()
    ) -> Workspace:
        """`repositories` are GitHub addresses recorded for the work (its metadata); they are read
        before the ones the paper's text links, and need `get` like them."""
        article = [(role, data) for role, _, data in files if role.startswith("article-")]
        paper = Paper.from_files(article) if article else None
        space = cls(paper=paper)
        if paper is not None:
            for heading, text in paper.sections:
                space.add(Doc(f"section:{heading}", "section", heading, text))
            for item in paper.items:
                space.add(Doc(f"caption:{item['id']}", "caption", item["id"], item["caption"]))
            for n, text in enumerate(paper.pages, 1):
                space.add(Doc(f"page:{n}", "page", f"page {n}", text))
        for role, _, data in files:
            if role in ("article-xml", "article-html"):
                for t in markup_tables(data):
                    body = "\n".join(filter(None, [t["caption"], render_grid(t["rows"]), t["foot"]]))
                    space.add(Doc(f"table:{t['id']}", "table", t["id"], body, t["rows"]))
                break
        for role, name, data in files:
            if not role.startswith("article-"):
                for key, rows in data_grids(name, data).items():
                    space.add(Doc(f"data:{key}", "data", key, render_grid(rows), rows))
        text = " ".join(d.text for d in space.docs if d.kind in ("section", "page"))
        space.links = links(text)
        recorded = links(" ".join(repositories))["github"]
        space.links["github"] = list(dict.fromkeys([*recorded, *space.links["github"]]))
        for url in space.links["github"] if get else []:
            try:
                repo = Repo.open(url, get)
            except Exception as error:  # rate limit, outage, a host the network refuses: the rest still reads
                space.notes.append(f"{url}: {str(error)[:160]}")
                continue
            if repo is None:
                space.notes.append(f"{url}: not found")
            else:
                space.repos.append(repo)
                space._add_repo(repo)
        return space

    def _add_repo(self, repo: Repo) -> None:
        paths = repo.ranked()[:MAX_INDEXED]
        repo.fetch([p for p in paths if p.lower().endswith(DATA_SUFFIX) or repo.reads(p)])
        for path in paths:
            if path.lower().endswith(DATA_SUFFIX):
                data = repo.raw(path)
                for key, rows in data_grids(path, data or b"").items():
                    self.add(Doc(f"data:{repo.slug}/{key}", "data", key, render_grid(rows), rows))
                continue
            text = repo.read(path)
            if text is not None:
                self.add(Doc(f"code:{repo.slug}/{path}", "code", path, text))

    def add(self, doc: Doc) -> None:
        if doc.text.strip() and all(d.locator != doc.locator for d in self.docs):
            self.docs.append(doc)

    def key(self) -> str:
        """A fingerprint of what the workspace holds: a stored answer is reused only for the same content."""
        import hashlib

        body = json.dumps(sorted((d.locator, d.text) for d in self.docs), ensure_ascii=False)
        return hashlib.sha256(body.encode()).hexdigest()

    @staticmethod
    def bare(locator: str) -> str:
        """The locator itself, when a whole find line ("locator :: snippet") was passed."""
        return locator.split(" :: ", 1)[0].strip()

    def doc(self, locator: str) -> Doc | None:
        locator = self.bare(locator)
        return next((d for d in self.docs if d.locator == locator), None)

    def find(self, query: str, kind: str | None = None, k: int = 8) -> list[Doc]:
        """The docs that best match `query` (BM25 over words), best first."""
        terms = WORD.findall(query.lower())
        pool = [d for d in self.docs if kind is None or d.kind == kind]
        if not terms or not pool:
            return []
        bags = [Counter(WORD.findall((d.title + " " + d.text).lower())) for d in pool]
        mean = sum(sum(b.values()) for b in bags) / len(bags) or 1.0
        df = Counter(t for b in bags for t in set(b))
        scored = []
        for d, bag in zip(pool, bags, strict=True):
            length, score = sum(bag.values()), 0.0
            for t in terms:
                if bag[t]:
                    idf = math.log(1 + (len(pool) - df[t] + 0.5) / (df[t] + 0.5))
                    score += idf * bag[t] * 2.2 / (bag[t] + 1.2 * (0.25 + 0.75 * length / mean))
            if score > 0:
                scored.append((score * (KIND_WEIGHT.get(d.kind, 1.0) if kind is None else 1.0), d))
        return [d for _, d in sorted(scored, key=lambda x: -x[0])[:k]]

    def open(self, locator: str, start: int = 0, lines: int = 200) -> str:
        """The content at `locator`, from line `start` (0-based); code is numbered from 1."""
        doc = self.doc(locator)
        if doc is None:
            return f"No such locator: {locator}. Call contents to list them."
        self.opened.add(doc.locator)
        if doc.kind == "code":
            chosen = doc.text.splitlines()[start : start + lines]
            return "\n".join(f"{n}: {line}" for n, line in enumerate(chosen, start + 1))
        return "\n".join(doc.text.splitlines()[start : start + lines])

    def where(self, quote: str) -> list[str]:
        """The locators whose text holds `quote` (spacing and case aside), opened ones first."""
        want = _clean(quote).lower()
        found = [d.locator for d in self.docs if want and want in _clean(d.text).lower()]
        return sorted(found, key=lambda loc: loc not in self.opened)

    def check(self, locator: str, quote: str) -> tuple[bool, str]:
        """Is `quote` printed at `locator`, and did the run open it? (True, "") or (False, reason)."""
        doc = self.doc(locator)
        if doc is None:
            return False, f"no such locator: {locator}"
        if doc.locator not in self.opened:
            return False, f"{doc.locator} was never opened"
        if _clean(quote).lower() not in _clean(doc.text).lower():
            return False, f"the quote is not in {doc.locator}"
        return True, ""

"""One paper's workspace: what the agent has found, tried and kept, and the rules it cannot break.

The agent acts only through these methods (tools.py serves them to the model). Each returns the text
the model reads. Code does every download and every check:

- a file is kept only if it passes the archive's byte check (kb/works/check_bytes.py) and, for an
  article, the identity check (identity.py) against the chosen paper;
- `submit` is refused without a kept full text;
- `give_up` as closed is refused while a listed copy is still untried, so the agent cannot stop early;
- after `max_actions` actions every tool but submit and give_up answers that the limit is reached.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin

from kb.pipeline.agent.archival import copies as copy_sources
from kb.pipeline.agent.archival import identity, pages
from kb.pipeline.agent.archival.web import Response, Web

FULL_TEXT = ("article-pdf", "article-xml", "article-html", "preprint")
ROLES = (*FULL_TEXT, "supplement")
VERDICTS = ("closed", "not_a_paper", "not_found")
MAX_CANDIDATES = 8
PREPRINT_HOST = re.compile(
    r"^https?://(?:www\.)?(?:biorxiv\.org|medrxiv\.org|arxiv\.org|export\.arxiv\.org|researchsquare\.com"
    r"|chemrxiv\.org|preprints\.org|ssrn\.com|osf\.io)/",
    re.I,
)
MAX_SUPPLEMENTS = 40
MAX_SEARCHES = 3
FULL_PAGE_WORDS = 2500  # a page this long is likely the article's full text
MAX_READS = 3  # text parts read per page: the text is not the file, and reading a whole page costs minutes
HAVE_FULL = "You keep a full text already: fetch supplement files if the page lists them, then submit."


def byte_check(raw: bytes, role: str) -> tuple[bool, str, str]:
    from kb.archive_agent.check import verdict

    return verdict(raw, role)


def kind_of(raw: bytes) -> str:
    from kb.archive_agent.check import sniff

    return sniff(raw)


@dataclass
class Kept:
    raw: bytes
    role: str
    url: str
    final_url: str
    why: str
    licence: str | None = None

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.raw).hexdigest()


@dataclass
class Workspace:
    request: str
    web: Web
    max_actions: int = 40
    rec: dict[str, Any] | None = None
    candidates: list[dict[str, Any]] = field(default_factory=list)
    copies: list[copy_sources.Copy] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    tried: dict[str, str] = field(default_factory=dict)  # url -> outcome
    done: set[tuple[str, str]] = field(default_factory=set)  # (fetch | open, url) already done
    searches: int = 0
    kept: list[Kept] = field(default_factory=list)
    page: pages.Page | None = None
    _known: set[str] = field(default_factory=set)
    actions: int = 0
    outcome: dict[str, Any] | None = None
    steps: list[dict[str, Any]] = field(default_factory=list)  # each model tool call and its reply's first line
    reads: dict[str, int] = field(default_factory=dict)  # page url -> text parts read
    last_search: str = ""  # a search code ran before handing the request to the agent
    find_copies: Any = copy_sources.find
    records_for: Any = copy_sources.records_for

    # --- helpers -------------------------------------------------------------------------------

    def call(self, tool: str, args: dict[str, Any], run: Callable[[], str]) -> str:
        """Run one model tool call and log it; once the agent has finished, every call is refused."""
        if self.outcome is not None:
            text = f"Finished already ({self.outcome['status']}). Stop now: make no more calls."
        else:
            text = run()
        self.steps.append({"tool": tool, "input": args, "reply": (text.splitlines() or [""])[0][:200]})
        return text

    def _full(self) -> bool:
        return bool(set(self.have()) & set(FULL_TEXT))

    def _full_hint(self) -> str:
        return f"\n{HAVE_FULL}" if self._full() else ""

    def _all_tried(self) -> str:
        if self.untried():
            return ""
        return " Every listed copy has been tried: submit if a full text is kept, else give_up."

    def _act(self) -> str | None:
        self.actions += 1
        if self.actions > self.max_actions:
            return f"Action limit ({self.max_actions}) reached. Call submit if you have the full text, else give_up."
        return None

    def paper(self) -> identity.Paper:
        rec = self.rec or {}
        aliases = [a.removeprefix("doi:") for a in rec.get("aliases") or [] if a.startswith("doi:")]
        return identity.Paper(title=rec.get("title") or self.request, doi=rec.get("doi"), aliases=aliases)

    def _resolve(self, target: str) -> tuple[str | None, str]:
        """A copy ref (c3), a link ref on the open page (L12) or a URL -> (url, how)."""
        t = target.strip()
        if re.fullmatch(r"[cC]\d+", t):
            n = int(t[1:])
            if 1 <= n <= len(self.copies):
                return self.copies[n - 1].url, f"copy {t}"
            return None, f"there is no copy {t}; list_copies shows c1 to c{len(self.copies)}"
        if re.fullmatch(r"[lL]?\d+", t):
            if self.page is None:
                return None, "no page is open; open_page first"
            link = self.page.link(int(t.lstrip("lL")))
            if link is None:
                return None, f"the open page has no link {t}"
            return link.href, f"link {t} on {self.page.url}"
        if t.startswith(("http://", "https://")):
            return t, "URL"
        return None, f"cannot read {target!r}: give a copy ref like c3, a link ref like L12, or a URL"

    def known(self, url: str) -> bool:
        """URLs the tools have shown: copies, links and meta values of opened pages, final URLs."""
        return url in self._known or any(c.url == url for c in self.copies)

    def _learn(self, page: pages.Page) -> None:
        self._known.update(ln.href for ln in page.links)
        for values in page.meta.values():
            self._known.update(urljoin(page.url, v) for v in values if v.startswith(("http", "/")))
        self._known.add(page.url)

    def _locked_to(self) -> str | None:
        """The work an id request names, once a record for it is chosen: the agent may not swap it for
        another work (a deposit for its paper, a journal version for a preprint record)."""
        req = copy_sources.request_id(self.request)
        return req if req and self.rec is not None and req in self._ids(self.rec) else None

    @staticmethod
    def _ids(rec: dict[str, Any]) -> set[str]:
        return {(rec.get("work_id") or "").lower(), *(a.lower() for a in rec.get("aliases") or [])}

    def have(self) -> list[str]:
        return sorted({k.role for k in self.kept})

    def untried(self) -> list[tuple[int, copy_sources.Copy]]:
        return [(i, c) for i, c in enumerate(self.copies, 1) if c.url not in self.tried]

    # --- tools ---------------------------------------------------------------------------------

    def find_paper(self, query: str, author: str = "", year: int = 0) -> str:
        if stop := self._act():
            return stop
        if self.searches >= MAX_SEARCHES:
            if self.rec is not None:
                return (
                    f"Search limit ({MAX_SEARCHES}) reached, and {self.rec.get('work_id')} is chosen: searching "
                    "again finds no new copies. Try the untried copies, then submit or give_up with closed."
                )
            return (
                f"Search limit ({MAX_SEARCHES}) reached. Choose from the records listed (p1 to "
                f"p{len(self.candidates)}), or give_up with not_found."
            )
        self.searches += 1
        return self.search(query, author, year)

    def search(self, query: str, author: str = "", year: int = 0) -> str:
        """List the records a search finds as p1, p2, ... after those already listed (no limit: code's own
        searches use it directly)."""
        if author or year:
            found = self.records_for(query, self.web, author=author, year=year)[:MAX_CANDIDATES]
        else:
            found = self.records_for(query, self.web)[:MAX_CANDIDATES]
        if not found:
            return (
                "No records found. Try fewer words, the title without punctuation, a first author and year, or a DOI."
            )
        start = len(self.candidates)
        self.candidates += found
        what = " ".join(x for x in (query, f"author {author}" if author else "", f"year {year}" if year else "") if x)
        lines = [f"{len(found)} records for {what} (choose one with choose_paper):"]
        for i, r in enumerate(found, start + 1):
            authors = ", ".join(a for a in (r.get("authors") or [])[:3] if a)
            lines.append(
                f"[p{i}] {r.get('title')} | {authors} | {r.get('year')} | {r.get('venue') or ''} | "
                f"{r.get('type') or ''} | {r.get('work_id')} | aliases {', '.join(r.get('aliases') or []) or 'none'}"
            )
        return "\n".join(lines)

    def choose_paper(self, ref: str) -> str:
        if stop := self._act():
            return stop
        m = re.fullmatch(r"[pP]?(\d+)", ref.strip())
        if not m or not 1 <= int(m.group(1)) <= len(self.candidates):
            return f"No record {ref}; find_paper lists records p1 to p{len(self.candidates)}."
        chosen = self.candidates[int(m.group(1)) - 1]
        locked = self._locked_to()
        if locked and locked not in self._ids(chosen):
            if copy_sources.same_title(chosen.get("title") or "", (self.rec or {}).get("title") or ""):
                return self._add_version(chosen)
            return (
                f"The request names {locked}; stay on that work. {chosen.get('work_id')} is a different work "
                "(a related paper or dataset is not this request)."
            )
        self.rec = dict(chosen)
        return self._load_copies()

    def _add_version(self, other: dict[str, Any]) -> str:
        """Another version of the requested work (its preprint): its copies join this paper's list, and
        what they give is kept as a preprint of this paper."""
        found, _ = self.find_copies(dict(other), self.web)
        have = {c.url for c in self.copies}
        added = [c for c in found if c.url not in have]
        self.copies += added
        assert self.rec is not None
        self.rec.setdefault("aliases", [])
        for wid in [other.get("work_id"), *(other.get("aliases") or [])]:
            if wid and wid.startswith("doi:") and wid not in self.rec["aliases"]:
                self.rec["aliases"].append(wid)
        return (
            f"{other.get('work_id')} is another version of the requested work: its {len(added)} copies are added "
            "to this paper's list (fetch them as preprint).\n" + self.list_copies(count=False)
        )

    def set_record(self, rec: dict[str, Any]) -> None:
        self.rec = dict(rec)
        self._load_copies()

    def _load_copies(self) -> str:
        assert self.rec is not None
        self.copies, self.notes = self.find_copies(self.rec, self.web)
        return f"Chose {self.rec.get('work_id')}: {self.rec.get('title')}\n" + self.list_copies(count=False)

    def list_copies(self, count: bool = True) -> str:
        if count and (stop := self._act()):
            return stop
        if self.rec is None:
            return "Choose the paper first (find_paper, then choose_paper)."
        lines = [f"{len(self.copies)} copies known for {self.rec.get('work_id')}:"]
        for i, c in enumerate(self.copies, 1):
            done = self.tried.get(c.url)
            lines.append(c.line(i) + (f"  -> tried: {done}" if done else ""))
        lines += [f"note: {n}" for n in self.notes]
        lines.append(f"Kept so far: {', '.join(self.have()) or 'nothing'}.")
        return "\n".join(lines)

    def open_page(self, target: str, part: int = 1) -> str:
        if stop := self._act():
            return stop
        url, how = self._resolve(target)
        if url is None:
            return how
        if ("open", url) in self.done:
            return (
                f"Already opened {url} ({self.tried.get(url)}). Use read_page, or try another copy." + self._all_tried()
            )
        if not self.known(url):
            return f"{url} is not a URL the tools have shown. Use a copy ref (c3), a link ref (L5) or a URL listed."
        self.done.add(("open", url))
        r = self.web.get(url, accept="text/html,application/xhtml+xml,*/*")
        if not r.ok:
            self.tried.setdefault(url, f"page did not open ({r.status or r.note or 'no answer'})")
            return f"The page did not open: status {r.status}, {r.note or 'no body'}."
        if kind_of(r.body) == "pdf":
            return f"{url} is a PDF, not a page: use fetch on it."
        self.page = pages.parse(r.body, r.url)
        self._learn(self.page)
        self.tried.setdefault(url, "page opened")
        words = len(self.page.text.split())
        hint = (
            f"\nThis page holds {words} words of text. If it is the article itself (a PMC or journal full-text "
            f"page), keep it: fetch {self.page.url} as article-html."
            if words >= FULL_PAGE_WORDS and not self.page.bot_check and not self._full()
            else ""
        )
        return self.page.summary(part) + hint + self._full_hint()

    def read_page(self, part: int = 0, links_from: int = 0) -> str:
        if stop := self._act():
            return stop
        if self.page is None:
            return "No page is open; open_page first."
        if links_from:
            return self.page.all_links(links_from - 1)
        url = self.page.url
        if self.reads.get(url, 0) >= MAX_READS:
            return (
                f"Read limit reached for this page ({MAX_READS} parts). The text is not the file: fetch a file "
                "link (L5), fetch the page itself as article-html if it is the full text, or "
                + ("submit." if self._full() else "try another copy.")
            )
        self.reads[url] = self.reads.get(url, 0) + 1
        n = max(1, min(part or 2, self.page.parts()))
        return f"Text, part {n} of {self.page.parts()}:\n{self.page.part(n)}" + self._full_hint()

    def fetch(self, target: str, role: str) -> str:
        if stop := self._act():
            return stop
        if self.rec is None:
            return "Choose the paper first (find_paper, then choose_paper)."
        if role not in ROLES:
            return f"role must be one of {', '.join(ROLES)}"
        if role == "supplement" and sum(k.role == "supplement" for k in self.kept) >= MAX_SUPPLEMENTS:
            return f"Already {MAX_SUPPLEMENTS} supplements kept; that is the limit."
        url, how = self._resolve(target)
        if url is None:
            return how
        if ("fetch", url) in self.done:
            return f"Already tried {url}: {self.tried.get(url)}. Try another copy." + self._all_tried()
        if not self.known(url):
            return f"{url} is not a URL the tools have shown. Use a copy ref (c3), a link ref (L5) or a URL listed."
        self.done.add(("fetch", url))
        r = self.web.get(url)
        outcome, text = self._judge(r, role)
        self.tried[url] = outcome
        return text

    def _judge(self, r: Response, role: str) -> tuple[str, str]:
        if not r.ok:
            why = f"no file (status {r.status}{', ' + r.note if r.note else ''})"
            return why, f"Not kept: {why}."
        ok, got_role, why = byte_check(r.body, role)
        if ok and role == "supplement" and kind_of(r.body) == "html":
            ok, why = False, "a web page, not a supplementary file"
        if not ok:
            hint = " It looks like a web page: open_page it to find the file." if kind_of(r.body) == "html" else ""
            return f"failed byte check: {why}", f"Not kept: failed the byte check ({why}).{hint}"
        if role != "supplement":
            front = identity.front_text(r.body, kind_of(r.body))
            same, as_role, who = identity.check(front, self.paper())
            if not same:
                return f"not this paper: {who}", f"Not kept: not this paper ({who})."
            got_role = as_role or got_role
            if got_role != "preprint" and PREPRINT_HOST.search(r.url) and not identity.is_preprint(self.paper()):
                got_role, why = "preprint", f"{why}; on a preprint server"
            why = f"{why}; {who}"
        sha = hashlib.sha256(r.body).hexdigest()
        if any(k.sha256 == sha for k in self.kept):
            return "duplicate", "Not kept: the same bytes are already kept."
        self.kept.append(Kept(r.body, got_role, r.url, r.url, why))
        return f"kept as {got_role}", f"Kept as {got_role} ({why}). Kept so far: {', '.join(self.have())}." + (
            f" {HAVE_FULL}" if got_role != "supplement" else ""
        )

    def submit(self, note: str = "") -> str:
        if self.rec is None:
            return "Refused: no paper chosen."
        if not set(self.have()) & set(FULL_TEXT):
            return "Refused: no full text is kept yet. Fetch an article PDF, XML or full-text page, or give_up."
        self.outcome = {"status": "archived", "note": note}
        return f"Accepted: {len(self.kept)} files ({', '.join(self.have())}). Stop now."

    def give_up(self, verdict: str, reason: str) -> str:
        if verdict not in VERDICTS:
            return f"verdict must be one of {', '.join(VERDICTS)}"
        if verdict == "closed" and self.rec is not None and self.actions < self.max_actions:
            left = self.untried()
            if left:
                lines = [f"Refused: {len(left)} copies are untried. Try them (fetch a file, open_page a page):"]
                lines += [c.line(i) for i, c in left[:10]]
                return "\n".join(lines)
        if verdict == "not_found" and self.rec is not None:
            return (
                f"Refused: {self.rec.get('work_id')} is chosen, so the paper was found. If no copy gave a full "
                "text, give_up with closed."
            )
        if verdict == "not_a_paper" and self.rec is not None:
            kind = (self.rec.get("type") or "").lower()
            if not (copy_sources.is_deposit(self.rec) or "other" in kind):
                return f"Refused: {self.rec.get('work_id')} is recorded as {kind or 'an article'}, not a deposit."
        self.outcome = {"status": verdict, "note": reason}
        return "Accepted. Stop now."

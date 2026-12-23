"""Tier 3: a model drives a headless browser to find the files no open API lists.

The model sees the page as text plus a numbered list of links, and answers with one action. The
harness does every click and every download, in a real Chromium with normal headers, and checks the
bytes. The model may not type into forms, sign in or get past a captcha: it has no action for that.
"""
from __future__ import annotations

import json
import os
import re
import time

from .check import verdict
from .llm import ModelUnavailable, SpendCapReached

KEYWORDS = re.compile(r"pdf|download|full.?text|supplement|supporting|additional|appendix|data|xml|view|article", re.I)
MAX_LINKS, MAX_TEXT = 60, 3500
# Links that are a paper's supplementary files on the usual publisher pages: Springer Nature ESM,
# Elsevier mmcN, bioRxiv media-N, Atypon /doi/suppl/ (ACS, Wiley, T&F), Oxford DownloadFile, and
# plain data files. These are taken by code on every page the browser opens, without asking the model.
SUPP_HREF = re.compile(r"static-content\.springer\.com/esm/|/doi/suppl/|[/_-]mmc\d+\.|/media-\d+\.|DownloadFile"
                       r"|type=supplementary|downloadSupplement"
                       r"|/suppl(?:ementary)?[_/-]|\.(?:docx?|xlsx?|zip|csv|tsv|pptx?|gz|tar)(?:[?#]|$)", re.I)
SUPP_TEXT = re.compile(r"supplement|supporting|additional file|extended data|source data|\bdataset\b", re.I)
FILE_HREF = re.compile(r"\.(?:pdf|docx?|xlsx?|zip|csv|tsv|pptx?|gz|tar|txt|mp4)(?:[?#]|$)", re.I)
MAX_SUPPLEMENTS = 20
PREPRINT_PAGE = re.compile(r"^(https://www\.(?:bio|med)rxiv\.org/content/[^?#]+?v\d+)(?:\.full|\.abstract)?(?:[?#].*)?$")


def supplement_pages(page_url: str) -> list[str]:
    """Pages a publisher keeps supplements on, apart from the article page."""
    m = PREPRINT_PAGE.match(page_url or "")
    return [m.group(1) + ".supplementary-material"] if m else []


def supplement_links(links: list[dict]) -> list[str]:
    out = []
    for ln in links:
        href, text = ln.get("href") or "", ln.get("text") or ""
        if not href.startswith("http") or href in out:
            continue
        if SUPP_HREF.search(href) or (SUPP_TEXT.search(text) and FILE_HREF.search(href)):
            out.append(href)
    return out


def harvest(page: dict, browser, tried: set[str], files: list[dict], log: list[dict], have: set[str], step: int) -> None:
    """Download every supplement link on the page that has not been tried yet; keep what passes the check."""
    for href in supplement_links(page.get("links") or []):
        if href in tried or sum(f["role"] == "supplement" for f in files) >= MAX_SUPPLEMENTS:
            continue
        tried.add(href)
        status, _, raw = browser.fetch(href)
        ok, role, why = verdict(raw, "supplement")
        log.append({"step": step, "action": "harvest", "url": href, "status": status, "role": role, "ok": ok, "check": why})
        if ok:
            files.append({"raw": raw, "role": role, "url": href, "why": "supplement link on the page"})
            have.add(role)

SYSTEM = """You help archive one scientific paper. You see one web page at a time: its text and a numbered
list of its links. Get the paper's full text (PDF preferred, also XML or a full-text HTML page) and its
supplementary files. Reply with exactly one JSON object, one of:
{"action": "follow", "link": <n>, "why": "..."}                       open link n
{"action": "download", "link": <n>, "role": "<role>", "why": "..."}   save the file behind link n
{"action": "save_page", "role": "article-html", "why": "..."}          save this page: it is the full text
{"action": "done", "why": "..."}                                      nothing more to get, or blocked
role is one of article-pdf, article-xml, article-html, supplement.
Only take files of this paper, not of related or cited papers. If the page is a bot check, a login
or a paywall with no free copy, answer done. Do not repeat an action that already failed."""


def ranked_links(links: list[dict]) -> list[dict]:
    seen, out = set(), []
    for ln in sorted(links, key=lambda ln: 0 if KEYWORDS.search(f"{ln['text']} {ln['href']}") else 1):
        if ln["href"].startswith("http") and ln["href"] not in seen:
            seen.add(ln["href"])
            out.append(ln)
    return out[:MAX_LINKS]


def describe(page: dict, rec: dict, have: set[str], history: list[str]) -> tuple[str, list[dict]]:
    links = ranked_links(page.get("links") or [])
    need = [r for r in ("article-pdf", "article-xml", "supplement") if r not in have]
    lines = [f"Paper: {rec.get('title') or '(title unknown)'} | DOI {rec.get('doi')} | {rec.get('work_id')}",
             f"Already have: {', '.join(sorted(have)) or 'nothing'}. Still useful: {', '.join(need)}.",
             f"Page: {page.get('url')} | {page.get('title', '')}",
             "Text:", (page.get("text") or "")[:MAX_TEXT], "Links:"]
    lines += [f"[{i}] {ln['text'][:80]} -> {ln['href'][:160]}" for i, ln in enumerate(links)]
    if history:
        lines += ["Steps so far:", *history[-12:]]
    return "\n".join(lines), links


def open_page(browser, url: str, log: list[dict], tries: int = 2) -> dict:
    """Open a page, once more if the first try fails to load at all (a dropped connection, a slow redirect)."""
    for i in range(tries):
        page = browser.open(url)
        log.append({"step": 0, "action": "open", "url": url, "status": page.get("status")})
        if page.get("status") is not None:
            break
    return page


def preprint_aliases(rec: dict) -> list[str]:
    return [a.removeprefix("doi:") for a in rec.get("aliases") or []
            if a.startswith(("doi:10.1101/", "doi:10.64898/")) and a != rec.get("work_id")]


RATE_LIMIT_WAIT_S = 30
MAX_IDLE_STEPS = 3


def run(rec: dict, start_url: str, have: set[str], llm, browser, max_steps: int = 25,
        cap_usd: float = 0.10, sleep=time.sleep) -> tuple[list[dict], list[dict]]:
    """(files, log). files: {raw, role, url, why}. Stops at max_steps, at done, or when this
    paper's spend reaches cap_usd."""
    files, log, history, tried = [], [], [], set()
    spent_at_start = llm.spent_usd
    page = open_page(browser, start_url, log)
    harvest(page, browser, tried, files, log, have, 0)
    for extra in supplement_pages(page.get("url")):
        harvest(open_page(browser, extra, log), browser, tried, files, log, have, 0)
    # The bioRxiv or medRxiv copy of the paper keeps its supplements on a page of their own.
    for alias in preprint_aliases(rec):
        if any(f["role"] == "supplement" for f in files):
            break
        p2 = open_page(browser, f"https://doi.org/{alias}", log)
        harvest(p2, browser, tried, files, log, have, 0)
        for extra in supplement_pages(p2.get("url")):
            harvest(open_page(browser, extra, log), browser, tried, files, log, have, 0)
    idle = 0
    for step in range(1, max_steps + 1):
        if idle >= MAX_IDLE_STEPS:
            log.append({"step": step, "action": "stop", "why": f"{idle} steps in a row changed nothing"})
            break
        if llm.spent_usd - spent_at_start >= cap_usd:
            log.append({"step": step, "action": "stop", "why": "paper spend cap"})
            break
        prompt, links = describe(page, rec, have, history)
        try:
            act = llm.ask_json(SYSTEM, prompt)
        except (SpendCapReached, ModelUnavailable) as exc:
            log.append({"step": step, "action": "stop", "why": str(exc)})
            break
        kind = act.get("action")
        entry = {"step": step, "action": kind, "why": str(act.get("why", ""))[:200]}
        n = act.get("link")
        link = links[n] if isinstance(n, int) and 0 <= n < len(links) else None
        if kind == "done":
            log.append(entry)
            break
        if kind == "follow" and link:
            idle = 0
            page = browser.open(link["href"])
            entry |= {"url": link["href"], "status": page.get("status")}
            history.append(f"{step}. opened {link['href']} (status {page.get('status')})")
            before = len(files)
            harvest(page, browser, tried, files, log, have, step)
            if len(files) > before:
                history.append(f"{step}. took {len(files) - before} supplement file(s) linked on that page")
        elif kind == "download" and link and link["href"] in tried:
            idle += 1
            entry |= {"url": link["href"], "error": "already downloaded"}
            history.append(f"{step}. {link['href']} was already downloaded")
        elif kind == "download" and link:
            idle = 0
            role = act.get("role") if act.get("role") in ("article-pdf", "article-xml", "article-html", "supplement") else "supplement"
            tried.add(link["href"])
            status, _, raw = browser.fetch(link["href"])
            if status == 429:
                # The site asked us to slow down: wait once, then ask again.
                sleep(RATE_LIMIT_WAIT_S)
                status, _, raw = browser.fetch(link["href"])
            ok, role, why = verdict(raw, role)
            entry |= {"url": link["href"], "status": status, "role": role, "ok": ok, "check": why}
            history.append(f"{step}. download {link['href']} as {role}: {'kept' if ok else 'refused'} ({why})")
            if ok:
                files.append({"raw": raw, "role": role, "url": link["href"], "why": entry["why"]})
                have.add("article-pdf" if role == "preprint" else role)
        elif kind == "save_page":
            raw = (page.get("html") or "").encode()
            ok, role, why = verdict(raw, "article-html")
            entry |= {"url": page.get("url"), "role": role, "ok": ok, "check": why}
            history.append(f"{step}. saved page as article-html: {'kept' if ok else 'refused'} ({why})")
            if ok:
                files.append({"raw": raw, "role": role, "url": page.get("url"), "why": entry["why"]})
                have.add(role)
        else:
            idle += 1
            entry["error"] = "unknown action or link"
            history.append(f"{step}. invalid reply {json.dumps(act)[:120]}")
        log.append(entry)
    return files, log


class PlaywrightBrowser:
    """Headless Chromium. Downloads go through the browser context, so they carry its cookies."""

    def __init__(self, timeout_ms: int = 45000):
        self.timeout_ms = timeout_ms

    def __enter__(self):
        from playwright.sync_api import sync_playwright
        self._pw = sync_playwright().start()
        # ARCHIVE_AGENT_CHROMIUM points at a Chromium already on the machine (local runs).
        self._browser = self._pw.chromium.launch(executable_path=os.environ.get("ARCHIVE_AGENT_CHROMIUM") or None)
        self._ctx = self._browser.new_context(accept_downloads=True, locale="en-GB")
        self._page = self._ctx.new_page()
        return self

    def __exit__(self, *exc):
        self._browser.close()
        self._pw.stop()

    def new_paper(self) -> None:
        """A fresh context per paper, so one paper's cookies do not follow the next."""
        self._ctx.close()
        self._ctx = self._browser.new_context(accept_downloads=True, locale="en-GB")
        self._page = self._ctx.new_page()

    def open(self, url: str) -> dict:
        try:
            resp = self._page.goto(url, timeout=self.timeout_ms, wait_until="domcontentloaded")
            self._page.wait_for_timeout(2500)
        except Exception as exc:  # a PDF link starts a download instead of a page
            return {"url": url, "status": None, "title": "", "text": f"(could not open as a page: {str(exc)[:200]}; "
                    "it may be a file: try downloading it)", "links": [{"text": "this file", "href": url}], "html": ""}
        links = self._page.eval_on_selector_all(
            "a[href]", "els => els.map(e => ({text: (e.innerText || e.title || '').trim().slice(0, 120), href: e.href}))")
        return {"url": self._page.url, "status": resp.status if resp else None, "title": self._page.title(),
                "text": self._page.inner_text("body")[:20000] if self._page.query_selector("body") else "",
                "links": links, "html": self._page.content()}

    def fetch(self, url: str) -> tuple[int | None, str | None, bytes]:
        try:
            resp = self._ctx.request.get(url, timeout=self.timeout_ms)
            return resp.status, resp.headers.get("content-type"), resp.body()
        except Exception:
            return None, None, b""


class SharedBrowser:
    """One Chromium for the whole run. Playwright's sync API cannot be started twice in a process,
    so each paper gets a new context in the same browser, not a new browser."""

    def __init__(self, factory=PlaywrightBrowser):
        self._factory, self._browser = factory, None

    def __call__(self):
        return self

    def __enter__(self):
        if self._browser is None:
            self._browser = self._factory().__enter__()
        else:
            self._browser.new_paper()
        return self._browser

    def __exit__(self, *exc):
        return False

    def close(self):
        if self._browser is not None:
            self._browser.__exit__(None, None, None)
            self._browser = None

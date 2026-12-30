#!/usr/bin/env python3
"""Result files of a paper's own code repository, read from GitHub at a pinned commit.

A repository is the most reliable place a paper's numbers are printed: the files the tables were
made from. Nothing is archived, because GitHub keeps them. The commit SHA is resolved once and
recorded, so the same bytes can be read again.

    plan(url, get)         the commit and the files worth reading
    files(plan, get)       their bytes, with markdown tables split out as CSV

`get(url)` returns the body of a GET as bytes, or None. Only api.github.com and
raw.githubusercontent.com are asked.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import http.client
import urllib.error
import urllib.parse
import urllib.request
from typing import Callable

Get = Callable[[str], "bytes | None"]

REPO = re.compile(r"github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?(?:[/#?].*)?$", re.I)
TABLES = (".csv", ".tsv")
MARKDOWN = (".md", ".markdown")
# Paths that hold what a repository reports, before paths that hold its inputs.
LIKELY = re.compile(r"(result|benchmark|eval|metric|score|performance|leaderboard|table|summary|readme)", re.I)
UNLIKELY = re.compile(r"(^|/)(data|datasets?|raw|inputs?|fixtures?|tests?|examples?|vendor|third_party|node_modules)(/|$)", re.I)
MAX_BYTES = 2_000_000
MAX_FILES = 40
# A table with more cells than this holds per-item data (one row per read, variant or sample), not results.
MAX_CELLS = 2_000


def parse(url: str) -> tuple[str, str] | None:
    """Owner and name of a GitHub repository URL."""
    m = REPO.search(url.strip())
    return (m.group(1), m.group(2)) if m else None


def rank(path: str) -> tuple:
    """Lower sorts first: a README, then result-like paths, then other tables; shallow before deep."""
    name = path.rsplit("/", 1)[-1].lower()
    readme = name.startswith("readme") and "/" not in path
    return (not readme, UNLIKELY.search(path) is not None, LIKELY.search(path) is None, path.count("/"), path)


def wanted(entry: dict) -> bool:
    path = entry.get("path", "").lower()
    if entry.get("type") != "blob" or (entry.get("size") or 0) > MAX_BYTES:
        return False
    if path.endswith(TABLES):
        return True
    return path.endswith(MARKDOWN) and LIKELY.search(path) is not None


def plan(url: str, get: Get, commit: str | None = None) -> dict | None:
    """{"repository", "commit", "paths", "truncated"} for a repository URL, or None when it does not
    exist. `commit` reads the repository as it was at that commit; without it the head is pinned."""
    parsed = parse(url)
    if not parsed:
        return None
    owner, name = parsed
    sha = commit
    if not sha:
        head = get(f"https://api.github.com/repos/{owner}/{name}/commits/HEAD")
        if head is None:
            return None
        sha = json.loads(head)["sha"]
    listing = get(f"https://api.github.com/repos/{owner}/{name}/git/trees/{sha}?recursive=1")
    if listing is None:
        return None
    tree = json.loads(listing)
    paths = sorted((e["path"] for e in tree.get("tree", []) if wanted(e)), key=rank)
    return {"repository": f"https://github.com/{owner}/{name}", "commit": sha, "paths": paths[:MAX_FILES],
            "truncated": bool(tree.get("truncated")) or len(paths) > MAX_FILES}


def markdown_tables(text: str) -> list[list[list[str]]]:
    """Pipe tables of a markdown file, each as rows of cells. Tables inside code fences are left out."""
    tables, rows, fenced = [], [], False
    for line in text.splitlines() + [""]:
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
        stripped = line.strip()
        if not fenced and stripped.startswith("|") and stripped.count("|") >= 2:
            rows.append([cell(c) for c in re.split(r"(?<!\\)\|", stripped.strip("|"))])
            continue
        if len(rows) >= 3 and all(re.fullmatch(r":?-{1,}:?", c.replace(" ", "")) for c in rows[1]):
            tables.append([rows[0]] + rows[2:])
        rows = []
    return tables


def cell(text: str) -> str:
    """A table cell as printed: emphasis marks, code ticks and link targets dropped."""
    text = re.sub(r"!?\[([^\]]*)\]\([^)]*\)", r"\1", text.strip())
    text = re.sub(r"</?[a-zA-Z][^>]*>", "", text)
    return re.sub(r"(\*\*|__|`|(?<!\w)[*_]|[*_](?!\w))", "", text).replace("\\|", "|").strip()


def as_csv(rows: list[list[str]]) -> bytes:
    out = io.StringIO()
    csv.writer(out, lineterminator="\n").writerows(rows)
    return out.getvalue().encode()


def cells(raw: bytes, tab: bool) -> int:
    text = raw.decode("utf-8", "replace").replace("\x00", "")
    try:
        rows = list(csv.reader(io.StringIO(text, newline=""), delimiter="\t" if tab else ","))
    except csv.Error:
        return MAX_CELLS + 1
    return sum(len(r) for r in rows)


def files(planned: dict, get: Get) -> list[dict]:
    """[{"path", "origin", "bytes"}]: tables as they are, and each markdown table as its own CSV.
    `origin` is the file's address at the pinned commit. Tables over MAX_CELLS are left out."""
    owner, name = parse(planned["repository"])
    out = []
    for path in planned["paths"]:
        origin = f"https://raw.githubusercontent.com/{owner}/{name}/{planned['commit']}/{urllib.parse.quote(path)}"
        raw = get(origin)
        if raw is None:
            continue
        if path.lower().endswith(TABLES):
            if cells(raw, path.lower().endswith(".tsv")) <= MAX_CELLS:
                out.append({"path": path, "origin": origin, "bytes": raw})
            continue
        for i, rows in enumerate(markdown_tables(raw.decode("utf-8", "replace")), 1):
            out.append({"path": f"{path}.table-{i}.csv", "origin": origin, "bytes": as_csv(rows)})
    return out


HOSTS = ("https://api.github.com/", "https://raw.githubusercontent.com/")


class Unavailable(RuntimeError):
    """GitHub did not answer (rate limit, outage). The paper is not extracted without its repository."""


def github_get(url: str, timeout: int = 30) -> bytes | None:
    """GET from GitHub's API or raw file host: None when the address does not exist, Unavailable for
    any other failure. A GITHUB_TOKEN in the environment raises the hourly limit."""
    if not url.startswith(HOSTS):
        return None
    headers = {"User-Agent": "python-urllib", "Accept": "application/vnd.github+json"}
    if os.environ.get("GITHUB_TOKEN") and url.startswith(HOSTS[0]):
        headers["Authorization"] = f"Bearer {os.environ['GITHUB_TOKEN']}"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        if error.code in (404, 409, 451):  # gone, empty repository, taken down
            return None
        raise Unavailable(f"{error.code} from {url}") from error
    except (urllib.error.URLError, http.client.HTTPException, TimeoutError) as error:
        raise Unavailable(f"{error} from {url}") from error

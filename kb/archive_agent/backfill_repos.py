"""Repository links for papers already in the archive, read from their archived full text.

For every paper in index/works.jsonl with an article file, the repository finder (repos.py) reads the
archived article and names the code repositories in it. A link the work's metadata does not record yet
goes into an inbox upload that holds no files, only `code_repositories`; the next archive build adds it
to the work (specification, section 4.5). Nothing is fetched from a code host but the page that shows
the repository exists, and nothing a work already records is changed or removed.

Without a model the relation is the finder's rule: a repository named in an availability statement or
after "our code" is the paper's own, any other is mentioned.

    python -m kb.archive_agent.backfill_repos --index <dir> --archive <dir holding archive/> --out <dir>
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
from pathlib import Path

from . import net, repos


def rows(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def papers(works: list[dict], files: list[dict]) -> list[tuple[dict, list[dict]]]:
    """(work, the article files to read) for each paper that has one."""
    by_work: dict[str, list[dict]] = {}
    for f in files:
        if f["role"] in repos.ARTICLE_ROLES:
            by_work.setdefault(f["work_id"], []).append(f)
    return [(w, marked_up(by_work[w["work_id"]])) for w in works if w["kind"] == "paper" and w["work_id"] in by_work]


def marked_up(files: list[dict]) -> list[dict]:
    """The article in markup when the work has one, else its PDFs: the markup holds the whole text and
    its links, and reading a PDF's pages takes a hundred times as long."""
    return [f for f in files if f["role"] in ("article-xml", "article-html")] or files


def wanted(works: list[dict], files: list[dict]) -> list[str]:
    """The bucket keys of the article files to read."""
    return sorted({f["path"] for _, fs in papers(works, files) for f in fs})


def recorded(work: dict) -> set[str]:
    return {r["url"].lower().rstrip("/") for r in work.get("code_repositories") or []}


def once(get):
    """get that asks for each address one time: many papers name the same repositories."""
    seen: dict[str, tuple] = {}

    def asked(url, **kw):
        if url not in seen:
            seen[url] = get(url, **kw)
        return seen[url]

    return asked


def new_links(work: dict, raws: list[dict], get) -> list[dict]:
    """The links the article names and the work does not record yet. A recorded link keeps its relation,
    so it is not looked up again."""
    have = recorded(work)
    cands = repos.checked({u: c for u, c in repos.gather(raws).items() if u not in have}, get)
    own, _ = repos.vote(work.get("title") or "", cands, None)
    return sorted(({"url": u, "relation": "own" if u in own else "mentioned"} for u in cands if u not in have),
                  key=lambda r: (r["relation"] != "own", r["url"]))


def run(index: Path, archive: Path, out: Path, day: str, get=net.get, limit: int | None = None, say=print) -> dict:
    """Write one upload per paper with a new link under out/inbox/<day>/; return the report. Each paper
    with a new link is said as it is found, so a run that is cut short still shows its work."""
    works, files = rows(index / "works.jsonl"), rows(index / "files.jsonl")
    report = {"papers_read": 0, "papers_with_new_links": 0, "own": 0, "mentioned": 0, "not_read": [], "added": []}
    get = once(get)
    for work, article_files in papers(works, files)[:limit]:
        raws = [{"role": f["role"], "raw": (archive / f["path"]).read_bytes()} for f in article_files
                if (archive / f["path"]).is_file()]
        if not raws:
            report["not_read"].append(work["work_id"])
            continue
        report["papers_read"] += 1
        new = new_links(work, raws, get)
        if not new:
            continue
        report["papers_with_new_links"] += 1
        report["own"] += sum(r["relation"] == "own" for r in new)
        report["mentioned"] += sum(r["relation"] == "mentioned" for r in new)
        report["added"].append({"work_id": work["work_id"], "links": new})
        say(work["work_id"] + "\t" + " ".join(f"{r['relation']}:{r['url']}" for r in new), flush=True)
        d = out / "inbox" / day / f"repo-links-{report['papers_with_new_links']:04d}"
        d.mkdir(parents=True, exist_ok=True)
        # No files: the upload only names the work and its links, and the title stays as the index has it.
        (d / "upload.json").write_text(json.dumps({
            "work_id": work["work_id"], "title": work.get("title"), "requested_by": "repository links from the archived full text",
            "notify_url": None, "files": [], "code_repositories": new}, indent=1) + "\n")
    return report


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--index", required=True, type=Path)
    ap.add_argument("--archive", type=Path, help="the folder that holds archive/")
    ap.add_argument("--out", type=Path)
    ap.add_argument("--keys", action="store_true", help="only print the bucket keys of the article files to read")
    ap.add_argument("--limit", type=int)
    a = ap.parse_args(argv)
    if a.keys:
        print("\n".join(wanted(rows(a.index / "works.jsonl"), rows(a.index / "files.jsonl"))))
        return 0
    if not (a.archive and a.out):
        ap.error("--archive and --out are needed unless --keys is given")
    report = run(a.index, a.archive, a.out, dt.date.today().isoformat(), limit=a.limit)
    a.out.mkdir(parents=True, exist_ok=True)
    (a.out / "repo-links.json").write_text(json.dumps(report, indent=1) + "\n")
    print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in report.items()}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

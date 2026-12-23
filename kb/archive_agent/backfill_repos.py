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
    """(work, its article files) for each paper that has one."""
    by_work: dict[str, list[dict]] = {}
    for f in files:
        if f["role"] in repos.ARTICLE_ROLES:
            by_work.setdefault(f["work_id"], []).append(f)
    return [(w, by_work[w["work_id"]]) for w in works if w["kind"] == "paper" and w["work_id"] in by_work]


def wanted(works: list[dict], files: list[dict]) -> list[str]:
    """The bucket keys of the article files to read."""
    return sorted({f["path"] for _, fs in papers(works, files) for f in fs})


def missing(work: dict, found: list[dict]) -> list[dict]:
    """The found links the work does not record yet. A recorded link keeps its relation."""
    have = {r["url"].lower().rstrip("/") for r in work.get("code_repositories") or []}
    return [{"url": r["url"], "relation": r["relation"]} for r in found if r["url"].lower().rstrip("/") not in have]


def run(index: Path, archive: Path, out: Path, day: str, get=net.get, limit: int | None = None) -> dict:
    """Write one upload per paper with a new link under out/inbox/<day>/; return the report."""
    works, files = rows(index / "works.jsonl"), rows(index / "files.jsonl")
    report = {"papers_read": 0, "papers_with_new_links": 0, "own": 0, "mentioned": 0, "not_read": [], "added": []}
    for work, article_files in papers(works, files)[:limit]:
        raws = [{"role": f["role"], "raw": (archive / f["path"]).read_bytes()} for f in article_files
                if (archive / f["path"]).is_file()]
        if not raws:
            report["not_read"].append(work["work_id"])
            continue
        report["papers_read"] += 1
        new = missing(work, repos.find(raws, work.get("title") or "", None, get))
        if not new:
            continue
        report["papers_with_new_links"] += 1
        report["own"] += sum(r["relation"] == "own" for r in new)
        report["mentioned"] += sum(r["relation"] == "mentioned" for r in new)
        report["added"].append({"work_id": work["work_id"], "links": new})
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
    for row in report["added"]:
        print(row["work_id"] + "\t" + " ".join(f"{r['relation']}:{r['url']}" for r in row["links"]))
    print(json.dumps({k: (len(v) if isinstance(v, list) else v) for k, v in report.items()}, sort_keys=True))
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

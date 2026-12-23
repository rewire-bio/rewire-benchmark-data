#!/usr/bin/env python3
"""Give a paper the title and year its own article states (docs/spec/archive-and-data.md, section 4.7).

A work's title and year first come from the source record that led to it, which often describes the
stored file ("arXiv 2502.09571v2 full text, text layer") and often has no year. The paper says both
itself: a JATS article has an article title and publication dates, an HTML article page has
`citation_title` and `citation_publication_date`, and an arXiv id or a bioRxiv DOI carries its date.
This step reads them once for every paper and records where they came from, so that a later build
keeps them over the source record's.

    python kb/archive/describe.py --objects <dir> --existing <archive inventories and metadata> \
        --extras <extras.jsonl, appended to> --report <describe.json>
"""
from __future__ import annotations

import argparse
import html
import json
import re
import sys
from collections.abc import Callable
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import migrate  # noqa: E402

ARTICLE, IDENTIFIER, NOTHING = "article", "identifier", "none"
# The files a paper states its title and date in, best first. A second copy of the text filed as
# `other` (a bioRxiv source.xml, a PMC XML) is read when no article markup is held.
ROLES = ("article-xml", "article-html", "other")
MARKUP = ("xml", "html")
FIRST_YEAR = 1900
TAG = re.compile(r"<[^>]+>")
JATS_TITLE = re.compile(r"<article-title[^>]*>(.*?)</article-title>", re.S | re.I)
JATS_DATE = re.compile(r"<pub-date[^>]*>(.*?)</pub-date>", re.S | re.I)
JATS_YEAR = re.compile(r"<year[^>]*>\s*(\d{4})\s*</year>", re.I)
META = re.compile(r"<meta\b[^>]*>", re.I)
ATTR = re.compile(r"""\b(name|property|content)\s*=\s*(?:"([^"]*)"|'([^']*)')""", re.I)
HTML_TITLE = ("citation_title", "dc.title")
HTML_DATE = ("citation_publication_date", "citation_online_date", "citation_date", "dc.date")
JATS_ID = re.compile(r"""<article-id[^>]*pub-id-type\s*=\s*["'](doi|pmc|pmcid|arxiv)["'][^>]*>\s*([^<\s]+)\s*</article-id>""", re.I)
HTML_ID = {"citation_doi": "doi", "citation_arxiv_id": "arxiv", "citation_pmcid": "pmc"}
ARXIV = re.compile(r"^arxiv:(\d{2})(\d{2})\.\d{4,5}$")
DATED_DOI = re.compile(r"^doi:10\.(?:1101|64898)/((?:19|20)\d{2})\.\d{2}\.\d{2}\.")


def clean(text: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(TAG.sub("", text))).strip()


def year_in(text: str, latest: int) -> int | None:
    found = re.match(r"\s*(\d{4})", text)
    return int(found.group(1)) if found and FIRST_YEAR <= int(found.group(1)) <= latest else None


def work_id_of(scheme: str, value: str) -> str:
    """An id as markup writes it, in the spelling of a work id."""
    scheme, value = scheme.lower().replace("pmcid", "pmc"), re.sub(r"^https?://(dx\.)?doi\.org/", "", value.strip(), flags=re.I)
    if scheme == "pmc":
        return "pmc:PMC" + re.sub(r"^pmc", "", value, flags=re.I)
    # a version at the end of an arXiv id or of a DOI (10.21203/rs.3.rs-4181617/v1) names the same work
    return f"{scheme}:{re.sub(r'/?v[0-9]+$', '', value.lower())}"


def from_markup(data: bytes, latest: int) -> tuple[str | None, int | None, set[str]]:
    """The title and the year of first publication an article's markup states, each None when it
    states none, and the ids it gives itself. Only the part before the body is read, so a cited
    paper's title is never taken."""
    text = data.decode("utf-8", "replace")
    front = re.split(r"<body\b", text, maxsplit=1, flags=re.I)[0]
    titles = [clean(t) for t in JATS_TITLE.findall(front)]
    years = [y for d in JATS_DATE.findall(front) for m in JATS_YEAR.findall(d) if (y := year_in(m, latest))]
    ids = {work_id_of(scheme, value) for scheme, value in JATS_ID.findall(front)}
    for tag in META.findall(front):
        said = {k.lower(): a or b for k, a, b in ATTR.findall(tag)}
        name, content = (said.get("name") or said.get("property") or "").lower(), said.get("content") or ""
        if name in HTML_TITLE:
            titles.append(clean(content))
        if name in HTML_DATE and (year := year_in(content, latest)):
            years.append(year)
        if name in HTML_ID and content.strip():
            ids.add(work_id_of(HTML_ID[name], content))
    title = next((t for t in titles if 5 <= len(t) <= 500), None)
    return title, min(years) if years else None, ids


def is_this_work(work_id: str, role: str, ids: set[str]) -> bool:
    """Whether markup that gives itself these ids is the work's own. An id of the work's kind that
    is another work's rules it out. Markup filed as `other` must also name the work."""
    scheme = work_id.split(":", 1)[0]
    same = {i for i in ids if i.startswith(scheme + ":")}
    return work_id.lower() in {i.lower() for i in same} if same or role == "other" else True


def from_identifier(work_id: str, latest: int) -> int | None:
    """The year an arXiv id (from April 2007) or a dated preprint DOI carries."""
    if found := ARXIV.match(work_id):
        year = 2000 + int(found.group(1))
        return year if 1 <= int(found.group(2)) <= 12 and 2007 <= year <= latest else None
    found = DATED_DOI.match(work_id)
    return year_in(found.group(1), latest) if found else None


def stated_in(work: dict) -> list[dict]:
    """The files of a paper that could state its title and date, best first."""
    marked = [f for f in work["files"] if f["role"] in ROLES and not f.get("unpacked_from")
              and any(m in (f.get("media_type") or "") for m in (MARKUP if f["role"] != "other" else MARKUP[:1]))]  # fmt: skip
    return sorted(marked, key=lambda f: (ROLES.index(f["role"]), "xml" not in f["media_type"], f["sha256"]))


def waiting(work: dict) -> bool:
    return work["kind"] == "paper" and not work.get("described_from")


def describe_work(work: dict, read: Callable[[str], bytes | None], latest: int) -> tuple[dict | None, dict | None]:
    """A paper nobody has described yet, with the title and year it states and where they were read
    (None when a file it would be read from is not there), and one report line."""
    if not waiting(work):
        return None, None
    title = year = None
    another = []
    for f in stated_in(work):
        data = read(f["sha256"])
        if data is None:
            return None, None
        found = from_markup(data, latest)
        if not is_this_work(work["work_id"], f["role"], found[2]):
            another.append({"sha256": f["sha256"], "role": f["role"], "names": sorted(found[2])})
            continue
        title, year = title or found[0], year or found[1]
        if title and year:
            break
    source = ARTICLE if title or year else NOTHING
    if not year and (year := from_identifier(work["work_id"], latest)):
        source = IDENTIFIER if source == NOTHING else source
    if title and title.casefold() == (work.get("title") or "").casefold():
        title = work["title"]  # the same words: the capitals of the title already held are kept
    said = {"work_id": work["work_id"], "described_from": source, "title_was": work.get("title"),
            "title": title or work.get("title"), "year_was": work.get("year"), "year": work.get("year") or year,
            **({"markup_of_another_work": another} if another else {})}
    return {**work, "title": said["title"], "year": said["year"], "described_from": source}, said


def run(archived: dict[str, dict], objects: Path, latest: int) -> tuple[list[dict], list[dict]]:
    works, lines = [], []
    for work_id in sorted(archived):
        work, said = describe_work(archived[work_id]["work"], lambda sha: migrate.read_object(objects, sha), latest)
        if work and said:
            works.append(work)
            lines.append(said)
    return works, lines


def wanted(archived: dict[str, dict]) -> list[tuple[str, str]]:
    """(bucket key, sha256) of every file that has to be fetched to describe a paper."""
    out = {}
    for a in archived.values():
        if waiting(a["work"]):
            for f in stated_in(a["work"]):
                out[f["sha256"]] = f"archive/{a['path']}/{a['inventory']['manifest'][f['sha256']][0]}"
    return sorted((key, sha) for sha, key in out.items())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--objects", type=Path, required=True)
    ap.add_argument("--existing", type=Path, required=True)
    ap.add_argument("--extras", type=Path, required=True)
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--latest", type=int, required=True, help="the latest year a paper can state: this year")
    args = ap.parse_args()
    works, lines = run(migrate.load_archive(args.existing), args.objects, args.latest)
    with args.extras.open("a") as out:
        out.writelines(json.dumps(w, sort_keys=True, ensure_ascii=False) + "\n" for w in works)
    args.report.write_text(json.dumps(lines, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
    retitled = [x for x in lines if x["title"] != x["title_was"]]
    for x in retitled[:: max(1, len(retitled) // 20)][:20]:  # a sample to read before a real build
        print(f"title  {x['work_id']}: {x['title_was']!r} -> {x['title']!r}")
    for x in lines:
        if x["year"] and not x["year_was"] and not 1950 <= int(x["year"]) <= args.latest:
            print(f"year   {x['work_id']}: {x['year']}")
        for other in x.get("markup_of_another_work", []):
            print(f"other  {x['work_id']}: {other['role']} {other['sha256'][:12]} names {other['names']}")
    print(json.dumps({"papers_described": len(lines),
                      "markup_of_another_work": sum(len(x.get("markup_of_another_work", [])) for x in lines),
                      "from": {k: sum(x["described_from"] == k for x in lines) for k in (ARTICLE, IDENTIFIER, NOTHING)},
                      "titles_changed": sum(x["title"] != x["title_was"] for x in lines),
                      "years_added": sum(bool(x["year"]) and not x["year_was"] for x in lines)}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())

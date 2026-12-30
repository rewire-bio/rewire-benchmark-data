#!/usr/bin/env python3
"""The extractor: one paper in, its results out, stamped with the extractor's version.

A paper is a work manifest (kb/works/build.py): its identifiers and its stored files. For each
paper this builds a source folder from the archive objects, runs the deterministic pre-pass and the
four model steps of kb/experiments/arms/pipeline.py, and writes one JSON document:

    {work_id, extractor_version, models, sources: [sha256...], cost_usd, model_calls, records: [...]}

The extractor version is the hash of every file, prompt and setting that shapes the output (the
ledger's fingerprint of the pipeline arm). Two papers extracted under the same version were read by
the same code, prompts and model, which is what makes their records comparable. A change to any of
them is a new version, and the bucket runner then redoes every paper.

    python kb/works/build.py
    python kb/extractor/run.py --out <dir> --limit 5 --cap-usd 5            # papers not in <dir> yet
    python kb/extractor/run.py --out <dir> --work doi:10.1038/s41467-025-64972-0 --cap-usd 2
    python kb/extractor/run.py --version                                    # print the version
    python kb/extractor/run.py --manifests <dir>                            # one manifest per paper

In the bucket (.github/workflows/extract-bucket.yml):

    archive/, index/                                the papers and their files (docs/design/paper-archive.md)
    derived/extractions/<version>/<paper>.json      what this extractor version read from the paper
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
import re
import sys
import zipfile
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlparse

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for p in (HERE, HERE.parent / "experiments", HERE.parent / "gold", HERE.parent / "benchmark"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import ledger  # noqa: E402
import llm  # noqa: E402
import sources  # noqa: E402
import repo  # noqa: E402
from arms import pipeline  # noqa: E402

# Tables up to this many data cells are read whole; larger ones (raw per-item data) by the grid's sample.
CONFIG: dict = {"max_table_cells": 10_000}
READ_ROLES = ("article-xml", "article-pdf", "article-html", "supplement")
EXTENSIONS = {"application/pdf": "pdf", "application/xml": "xml", "text/xml": "xml", "text/html": "html",
              "application/zip": "zip", "text/csv": "csv", "text/tab-separated-values": "tsv",
              "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
              "application/vnd.ms-excel": "xls"}
SUPPLEMENT_ROLES = ("supplement", "other")  # "other" is a data file attached to the paper
ORIGIN_EXTENSIONS = {"xlsx": "xlsx", "xlsm": "xlsx", "xls": "xls", "csv": "csv", "tsv": "tsv", "pdf": "pdf", "zip": "zip"}


def chosen_model() -> str | None:
    """Optional override for extraction model (PIPELINE_EXTRACT_MODEL)."""
    name = (os.environ.get("PIPELINE_EXTRACT_MODEL") or "").strip()
    return name or None


def version() -> str:
    """First 12 hex digits of the pipeline arm's fingerprint: code, parts, prompts and config."""
    prompts = [pipeline.HERE / p for p in pipeline.PROMPTS]
    parts = (*(Path(m.__file__) for m in pipeline.PARTS), Path(repo.__file__))
    model = chosen_model()
    cfg = {**CONFIG, "models": [model]} if model else CONFIG
    return ledger.fingerprint(Path(pipeline.__file__), cfg, prompts, parts)["arm_sha256"][:12]


def slug(work_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", work_id)


# A markup copy smaller than this is usually an abstract or a sign-in page, not the article.
MARKUP_MIN_BYTES = 40_000


def article_forms(files: list[dict]) -> list[dict]:
    """The one form of the article read for text and tables: its XML, else its HTML, else its PDFs.
    Markup has the tables as tables; reading the PDF's text and tables as well pays twice and
    reports every table value twice."""
    for role in ("article-xml", "article-html"):
        forms = [f for f in files if f["role"] == role and (f.get("bytes") or MARKUP_MIN_BYTES) >= MARKUP_MIN_BYTES]
        if forms:
            return [max(forms, key=lambda f: (f.get("bytes") or 0, f["sha256"]))]
    return [f for f in files if f["role"] == "article-pdf"] or [f for f in files if f["role"].startswith("article")]


def extension(f: dict) -> str:
    """From the media type, else from the name in the file's origin when the type says nothing."""
    ext = EXTENSIONS.get(f["media_type"].split(";")[0].split(",")[0].strip().lower())
    if ext:
        return ext
    name = PurePosixPath(unquote(urlparse(f.get("origin") or "").path)).suffix.lower().lstrip(".")
    return ORIGIN_EXTENSIONS.get(name, "bin")


def paper_files(work: dict) -> list[dict]:
    """The files of a work the extractor reads, with the path each gets in the source folder."""
    out = []
    forms = article_forms(work["files"])
    # Figures exist only as page images, so beside markup the PDF is kept for the figure step alone.
    figures = [f for f in work["files"] if f["role"] == "article-pdf" and f not in forms]
    # A file the archive took out of a packed file the work still holds is left out: the packed file is
    # read here and opened, so the same files are read, under the same names, as before they were filed.
    chosen = forms + figures + [f for f in work["files"] if f["role"] in SUPPLEMENT_ROLES and not read_packed(work, f)]
    # The members of a packed file the archive withdrew keep the place the packed file gave them: one
    # folder, each member at its path there ("supplement-0/figures/Figure4.pdf"). A file's name and
    # folder say what it is (a figure file, a file of the authors' deposit), and the answers stored
    # while the packed file was held were given under those names.
    packs = withdrawn_packs(chosen)
    chosen = [f for f in chosen if not member_of(f, packs)] + [
        {"sha256": sha, "role": members[0]["role"], "members": members} for sha, members in packs.items()
    ]
    before = earlier_paths(work)
    for i, f in enumerate(sorted(chosen, key=lambda f: (f["role"], f["sha256"]))):
        stem = f"{f['role']}-{i}"
        for member in f.get("members") or []:
            inside = member["unpacked_from"]["member"]
            out.append({"sha256": member["sha256"], "role": "supplement", "media_type": member["media_type"],
                        "stem": stem, "path": f"{stem}/{inside}"})
        if "members" in f:
            continue
        role = "main article" if f in forms else pipeline.pages.FIGURES_ONLY if f in figures else "supplement"
        entry = {"sha256": f["sha256"], "role": role, "media_type": f["media_type"], "stem": stem}
        if f["sha256"] in before:
            entry["earlier_path"] = before[f["sha256"]]
        out.append(placed(entry, extension(f)))
    return out


def withdrawn_packs(files: list[dict]) -> dict[str, list[dict]]:
    """The files read as members of a packed file the work no longer holds, by the packed file's
    sha256, in member path order. A member whose path would leave the folder is read on its own."""
    packs: dict[str, list[dict]] = {}
    for f in files:
        inside = (f.get("unpacked_from") or {}).get("member") or ""
        path = PurePosixPath(inside)
        if inside and not path.is_absolute() and ".." not in path.parts:
            packs.setdefault(f["unpacked_from"]["sha256"], []).append(f)
    return {sha: sorted(members, key=lambda m: m["unpacked_from"]["member"]) for sha, members in packs.items()}


def member_of(file: dict, packs: dict[str, list[dict]]) -> bool:
    return any(file is member for members in packs.values() for member in members)


def read_packed(work: dict, file: dict) -> bool:
    """Whether a file is read inside its packed file: it was taken out of one the work still holds.
    Once the packed file is withdrawn (specification, section 4.8) its members are read as files."""
    packed = (file.get("unpacked_from") or {}).get("sha256")
    return bool(packed) and any(f["sha256"] == packed for f in work["files"])


def earlier_paths(work: dict) -> dict[str, str]:
    """sha256 to the path a file had when every article form was read and types came from the
    media type alone. Answers cached under those names are found through it."""
    out = {}
    read = sorted((f for f in work["files"] if f["role"] in READ_ROLES and not read_packed(work, f)),
                  key=lambda f: (f["role"], f["sha256"]))
    for i, f in enumerate(read):
        ext = EXTENSIONS.get(f["media_type"].split(";")[0].strip().lower())
        if ext:
            out[f["sha256"]] = f"{f['role']}-{i}/" if ext == "zip" else f"{f['role']}-{i}.{ext}"
    return out


def placed(entry: dict, ext: str) -> dict:
    stem = entry["stem"]
    if ext == "zip":
        return {**entry, "path": f"{stem}/", "unpacked_from_zip": True}
    return {**entry, "path": f"{stem}.{ext}"}


def sniffed(raw: bytes) -> str | None:
    """The type of a file whose record gave none, from its first bytes."""
    if raw.startswith(b"%PDF"):
        return "pdf"
    if raw.startswith(b"PK"):
        try:
            names = zipfile.ZipFile(io.BytesIO(raw)).namelist()
        except zipfile.BadZipFile:
            return None
        return "xlsx" if "xl/workbook.xml" in names else "zip"
    return None


def typed(file: dict, read_object) -> dict:
    """A file placed by what it holds where its record does not say: a file with no type, and a file
    recorded as a zip that is a workbook (an .xlsx is a zip container, and some sites serve it as
    application/zip). Opened as an archive, a workbook is a folder of XML parts and no table is read."""
    if file["path"].endswith(".bin"):
        return placed(file, sniffed(read_object(file["sha256"])) or "bin")
    if file.get("unpacked_from_zip") and sniffed(read_object(file["sha256"])) == "xlsx":
        return placed({k: v for k, v in file.items() if k != "unpacked_from_zip"}, "xlsx")
    return file


TABLE_WRAP = re.compile(rb"<table-wrap[\s>].*?</table-wrap>", re.S)


LABEL = re.compile(rb"<label[^>]*>(.*?)</label>", re.S)


def pictured_tables(raw: bytes) -> list[str]:
    """The labels ("Table 2") of the tables an article's markup holds as pictures: a table-wrap with
    no row in it. Such a table's numbers are nowhere in the markup, only on the PDF's page. A
    pictured table with no label is listed as ""."""
    found = []
    for wrap in TABLE_WRAP.findall(raw):
        if b"<tr" not in wrap:
            label = LABEL.search(wrap)
            name = re.sub(r"\s+", " ", re.sub(rb"<[^>]+>", b"", label.group(1)).decode("utf-8", "replace")).strip() if label else ""
            found.append(f"Table {name}" if re.fullmatch(r"S?\d+\.?", name) else name)  # a table's label can be its number alone
    return found


def with_table_pages(files: list[dict], read_object) -> list[dict]:
    """The PDF kept beside markup for its figures is also read for the tables the markup holds as
    pictures, and for those alone: the tables the markup holds with their rows are read there, and
    read again from the PDF they would be written twice. `tables` names them by label; where one
    cannot be told by its label, every table of the PDF is read."""
    kept = [f for f in files if f.get("role") == pipeline.pages.FIGURES_ONLY]
    markup = [f for f in files if f.get("role") == "main article" and f["path"].endswith(".xml")]
    pictured = [label for f in markup for label in pictured_tables(read_object(f["sha256"]))] if kept else []
    if not pictured:
        return files
    told = all(pipeline.pages.table_name(label) for label in pictured)
    read = {"role": pipeline.pages.FIGURES_AND_TABLES, **({"tables": sorted(set(pictured))} if told else {})}
    return [{**f, **read} if f in kept else f for f in files]


def own_repositories(work: dict) -> list[tuple[str, str | None]]:
    """The paper's own repositories as (URL, commit to read or None for the head), in URL order."""
    own = {r["url"]: r.get("commit") for r in work.get("code_repositories") or [] if r.get("relation") == "own"}
    return sorted(own.items())


def repositories_read(doc: dict, work: dict) -> bool:
    """Whether a stored extraction read the repositories the work lists as its own today."""
    return sorted(r.get("url") or r["repository"] for r in doc.get("repositories") or []) == [u for u, _ in own_repositories(work)]


def repository_files(work: dict, get) -> tuple[list[dict], list[dict], dict[str, bytes]]:
    """Result files of the paper's own repositories, read from GitHub at a pinned commit: the
    folder entries, what was read of each repository, and the bytes by sha256."""
    entries, read, blobs = [], [], {}
    for i, (url, commit) in enumerate(own_repositories(work)):
        planned = repo.plan(url, get, commit)
        if planned is None:
            read.append({"url": url, "repository": url, "commit": None, "files": 0})
            continue
        got = repo.files(planned, get)
        for f in got:
            if PurePosixPath(f["path"]).is_absolute() or ".." in PurePosixPath(f["path"]).parts:
                continue
            sha = hashlib.sha256(f["bytes"]).hexdigest()
            blobs[sha] = f["bytes"]
            entries.append({"sha256": sha, "role": "repository", "media_type": "text/csv", "stem": f"repository-{i}",
                            "path": f"repository-{i}/{f['path']}", "origin": f["origin"]})
        read.append({"url": url, "repository": planned["repository"], "commit": planned["commit"], "files": len(got),
                     "truncated": planned["truncated"]})
    return entries, read, blobs


# A sheet is read up to this many cells, the size at which the structure stage cuts a table too
# (kb/pipeline/structure/read.py, MAX_TABLE_CELLS): values past it would have no address to cite.
MAX_SHEET_CELLS = 20_000


def extract(work: dict, workdir: Path, session, read_object=sources.release_object, get=None) -> dict | None:
    """Returns the extraction document, or None when a file of the paper is not in the object cache.
    With `get` (a GET by URL returning bytes or None), result files of the paper's own code
    repositories are read from GitHub and extracted beside the paper's files."""
    import grid
    files = paper_files(work)
    if not files or any(read_object(f["sha256"]) is None for f in files):
        return None
    files = [typed(f, read_object) for f in files]
    files = with_table_pages(files, read_object)
    from_repos, repositories, blobs = repository_files(work, get) if get else ([], [], {})
    if blobs:
        files, stored = files + from_repos, read_object
        read_object = lambda sha: blobs[sha] if sha in blobs else stored(sha)  # noqa: E731
    folder = workdir / slug(work["work_id"])
    key = work["work_id"].split(":", 1)[1]
    sources.build_folder(folder, {"doi": key, "files": files}, read_object)
    summary, rows = grid.run(folder, key, MAX_SHEET_CELLS)
    prepass = folder.parent / (folder.name + ".prepass")
    prepass.mkdir(parents=True, exist_ok=True)
    (prepass / "prepass.json").write_text(json.dumps(summary, ensure_ascii=False))
    with (prepass / "grid.jsonl").open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n")
    before = (session.answers_cost, dict(session.calls))
    model = chosen_model()
    cfg = {**CONFIG, "models": [model]} if model else CONFIG
    models = [model] if model else list(pipeline.MODELS)
    records = pipeline.extract(folder, prepass, cfg, session, 0)
    return {
        "work_id": work["work_id"], "extractor_version": version(), "models": models,
        "sources": [f["sha256"] for f in files if "origin" not in f],  # the paper's own files
        "files": [{"sha256": f["sha256"], "path": f["path"], **({"origin": f["origin"]} if "origin" in f else {})} for f in files],
        "repositories": repositories,
        "cost_usd": round(session.answers_cost - before[0], 4),
        "model_calls": {k: session.calls[k] - before[1][k] for k in session.calls}, "records": records,
    }


def pending(works: list[dict], done: set[str], only: list[str] | None = None) -> list[dict]:
    """Papers with a full text and no extraction at this version, in work id order."""
    out = []
    for w in sorted(works, key=lambda w: w["work_id"]):
        if w["kind"] != "paper" or slug(w["work_id"]) in done or (only and w["work_id"] not in only):
            continue
        if any(f["role"].startswith("article") for f in w["files"]):
            out.append(w)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--version", action="store_true")
    ap.add_argument("--works", type=Path, default=ROOT / "data/archive/works.jsonl")
    ap.add_argument("--out", type=Path, help="extractions are written to <out>/<version>/<work>.json")
    ap.add_argument("--done", type=Path, help="file listing work slugs already extracted at this version")
    ap.add_argument("--work", action="append")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--cap-usd", type=float, default=0.0)
    ap.add_argument("--cache", type=Path, default=HERE.parent / "experiments/.cache")
    ap.add_argument("--list-sources", type=Path, help="write the source ids of the chosen papers and stop")
    ap.add_argument("--manifests", type=Path, help="write one <work>/manifest.json per paper here and stop")
    args = ap.parse_args(argv)
    if args.version:
        print(version())
        return 0
    if args.manifests:
        papers = [json.loads(x) for x in args.works.read_text().splitlines() if x.strip()]
        papers = [w for w in papers if w["kind"] == "paper"]
        for w in papers:
            path = args.manifests / slug(w["work_id"]) / "manifest.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(w, indent=1, sort_keys=True, ensure_ascii=False) + "\n")
        print(len(papers), "manifests")
        return 0
    out = args.out / version()
    out.mkdir(parents=True, exist_ok=True)
    done = {p.stem for p in out.glob("*.json")}
    if args.done and args.done.is_file():
        done |= {x.strip() for x in args.done.read_text().splitlines() if x.strip()}
    works = [json.loads(x) for x in args.works.read_text().splitlines() if x.strip()]
    chosen = pending(works, done, args.work)[: args.limit]
    if args.list_sources:
        ids = sorted({s for w in chosen for f in w["files"] if f["role"] in READ_ROLES for s in f["source_ids"]})
        args.list_sources.write_text("".join(f"{s}\n" for s in ids))
        print(len(chosen), "papers")
        return 0
    session = llm.Session(args.cache, args.cap_usd, fallback=llm.FALLBACK)
    counts = {"extracted": 0, "files_missing": 0, "stopped_at_cap": 0}
    for work in chosen:
        try:
            doc = extract(work, args.out / "work", session, get=repo.github_get)
        except llm.BudgetExceeded as stop:
            counts["stopped_at_cap"] = 1
            print(stop)
            break
        if doc is None:
            counts["files_missing"] += 1
            continue
        (out / f"{slug(work['work_id'])}.json").write_text(json.dumps(doc, ensure_ascii=False) + "\n")
        counts["extracted"] += 1
        print(work["work_id"], len(doc["records"]), "records", f"${doc['cost_usd']:.2f}")
    print(json.dumps({"extractor_version": version(), **counts, "spent_usd": round(session.spent, 2)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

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

    objects by sha256                       the exact bytes of every stored file (scripts/archive)
    works/<paper>/manifest.json             the paper: identifiers, versions, files with role, sha256, licence
    extractions/<version>/<paper>.json      what this extractor version read from the paper
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
for p in (HERE.parent / "experiments", HERE.parent / "gold", HERE.parent / "benchmark"):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

import ledger  # noqa: E402
import llm  # noqa: E402
import sources  # noqa: E402
from arms import pipeline  # noqa: E402

CONFIG: dict = {}
READ_ROLES = ("article-xml", "article-pdf", "article-html", "supplement")
EXTENSIONS = {"application/pdf": "pdf", "application/xml": "xml", "text/xml": "xml", "text/html": "html",
              "application/zip": "zip", "text/csv": "csv", "text/tab-separated-values": "tsv",
              "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
              "application/vnd.ms-excel": "xls"}


def version() -> str:
    """First 12 hex digits of the pipeline arm's fingerprint: code, parts, prompts and config."""
    prompts = [pipeline.HERE / p for p in pipeline.PROMPTS]
    parts = tuple(Path(m.__file__) for m in pipeline.PARTS)
    return ledger.fingerprint(Path(pipeline.__file__), CONFIG, prompts, parts)["arm_sha256"][:12]


def slug(work_id: str) -> str:
    return re.sub(r"[^A-Za-z0-9._-]+", "_", work_id)


def paper_files(work: dict) -> list[dict]:
    """The files of a work the extractor reads, with the path each gets in the source folder."""
    out = []
    for i, f in enumerate(sorted((f for f in work["files"] if f["role"] in READ_ROLES), key=lambda f: (f["role"], f["sha256"]))):
        ext = EXTENSIONS.get(f["media_type"].split(";")[0].strip().lower(), "bin")
        entry = {"sha256": f["sha256"], "role": "main article" if f["role"].startswith("article") else "supplement",
                 "media_type": f["media_type"], "path": f"{f['role']}-{i}.{ext}"}
        if ext == "zip":
            entry.update(path=f"{f['role']}-{i}/", unpacked_from_zip=True)
        out.append(entry)
    return out


def extract(work: dict, workdir: Path, session, read_object=sources.release_object) -> dict | None:
    """Returns the extraction document, or None when a file of the paper is not in the object cache."""
    import grid
    files = paper_files(work)
    if not files or any(read_object(f["sha256"]) is None for f in files):
        return None
    folder = workdir / slug(work["work_id"])
    key = work["work_id"].split(":", 1)[1]
    sources.build_folder(folder, {"doi": key, "files": files}, read_object)
    summary, rows = grid.run(folder, key)
    prepass = folder.parent / (folder.name + ".prepass")
    prepass.mkdir(parents=True, exist_ok=True)
    (prepass / "prepass.json").write_text(json.dumps(summary, ensure_ascii=False))
    with (prepass / "grid.jsonl").open("w") as fh:
        for r in rows:
            fh.write(json.dumps(r, sort_keys=True, ensure_ascii=False) + "\n")
    before = (session.answers_cost, dict(session.calls))
    records = pipeline.extract(folder, prepass, CONFIG, session, 0)
    return {
        "work_id": work["work_id"], "extractor_version": version(), "models": list(pipeline.MODELS),
        "sources": [f["sha256"] for f in files], "cost_usd": round(session.answers_cost - before[0], 4),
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
    session = llm.Session(args.cache, args.cap_usd)
    counts = {"extracted": 0, "files_missing": 0, "stopped_at_cap": 0}
    for work in chosen:
        try:
            doc = extract(work, args.out / "work", session)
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

#!/usr/bin/env python3
"""The intake task for one paper: extract its results, write them as records, list unknown systems.

Each paper gets one batch folder:

    <out>/<work>/batch.jsonl            needs_review records (kb/intake/records.py)
    <out>/<work>/entity-requests.json   systems the matcher could not place, for agents/intake.md
    <out>/<work>/receipt.json           work id, extractor version, cost, counts, metric names not in the vocabulary

The extraction is read from a stored document when there is one at the current extractor version
(the bucket runner writes them to derived/extractions/<version>/), and made otherwise, which costs
model calls up to --cap-usd.

    python kb/intake/run.py --works data/archive/works.jsonl --extractions <dir> --out <dir>
    python kb/intake/run.py --works data/archive/works.jsonl --work doi:10.1/x --out <dir> --cap-usd 2
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
KB = HERE.parent
ROOT = KB.parent
if str(HERE) not in sys.path:  # pragma: no cover - only when run as a script
    sys.path.insert(0, str(HERE))

import importlib.util  # noqa: E402

import records  # noqa: E402
import systems  # noqa: E402

_spec = importlib.util.spec_from_file_location("extractor_run", KB / "extractor/run.py")
extractor = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(extractor)


def paper_source(work: dict) -> str | None:
    """The source record of the paper's main article, which the batch cites."""
    for role in ("article-xml", "article-pdf", "article-html"):
        for f in work["files"]:
            if f["role"] == role and f.get("source_ids"):
                return sorted(f["source_ids"])[0]
    return None


def source_folder(work: dict, workdir: Path) -> Path | None:
    """The paper's files laid out as the extractor read them, for captions; None when a file is not cached."""
    files = extractor.paper_files(work)
    if not files or any(extractor.sources.release_object(f["sha256"]) is None for f in files):
        return None
    folder = workdir / extractor.slug(work["work_id"])
    if not folder.is_dir():
        extractor.sources.build_folder(folder, {"doi": work["work_id"].split(":", 1)[1], "files": files}, extractor.sources.release_object)
    return folder


def write(folder: Path, result: dict, cost_usd: float) -> None:
    folder.mkdir(parents=True, exist_ok=True)
    with (folder / "batch.jsonl").open("w") as fh:
        for rec in result["records"]:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    (folder / "entity-requests.json").write_text(json.dumps(result["entity_requests"], indent=1, ensure_ascii=False) + "\n")
    receipt = {"work_id": result["work_id"], "extractor_version": result["extractor_version"],
               "cost_usd": cost_usd, "counts": result["counts"], "metric_requests": result["metric_requests"]}
    (folder / "receipt.json").write_text(json.dumps(receipt, indent=1) + "\n")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--works", type=Path, default=ROOT / "data/archive/works.jsonl")
    ap.add_argument("--work", action="append", help="only these work ids")
    ap.add_argument("--extractions", type=Path, help="stored extraction documents, <dir>/<work>.json")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--cap-usd", type=float, default=0.0, help="spend allowed on papers with no stored extraction")
    ap.add_argument("--cache", type=Path, default=KB / "experiments/.cache")
    ap.add_argument("--matcher", default="ranked")
    args = ap.parse_args(argv)

    version = extractor.version()
    works = [json.loads(x) for x in args.works.read_text().splitlines() if x.strip()]
    chosen = extractor.pending(works, set(), args.work)
    catalogue, matcher = records.catalogue_and_matcher(args.matcher)
    titles = {i: r.get("name", "") for i, r in catalogue.store.records.items()}
    vocab = records.Vocab()
    session = None
    counts = {"written": 0, "stored_extraction": 0, "extracted": 0, "no_source": 0, "files_missing": 0, "stopped_at_cap": 0}
    for work in chosen:
        source_id = paper_source(work)
        if not source_id:
            counts["no_source"] += 1
            continue
        stored = args.extractions / f"{extractor.slug(work['work_id'])}.json" if args.extractions else None
        if stored and stored.is_file() and json.loads(stored.read_text()).get("extractor_version") == version:
            doc = json.loads(stored.read_text())
            counts["stored_extraction"] += 1
        else:
            if session is None:
                session = extractor.llm.Session(args.cache, args.cap_usd, fallback=extractor.llm.FALLBACK)
            try:
                doc = extractor.extract(work, args.out / ".work", session, get=extractor.repo.github_get)
            except extractor.llm.BudgetExceeded as stop:
                counts["stopped_at_cap"] = 1
                print(stop)
                break
            if doc is None:
                counts["files_missing"] += 1
                continue
            counts["extracted"] += 1
        folder = source_folder(work, args.out / ".work")
        captions = records.Captions(folder) if folder else None
        if session is None:
            session = extractor.llm.Session(args.cache, args.cap_usd, fallback=extractor.llm.FALLBACK)
        try:
            result = records.build(doc, source_id, titles.get(source_id, ""), catalogue, matcher, vocab, captions,
                                   decide=getattr(catalogue, "decide", None),
                                   systems=lambda candidates, title: systems.judge(candidates, title, session))
        except extractor.llm.BudgetExceeded as stop:
            counts["stopped_at_cap"] = 1
            print(stop)
            break
        write(args.out / extractor.slug(work["work_id"]), result, doc.get("cost_usd", 0.0))
        counts["written"] += 1
        print(work["work_id"], json.dumps(result["counts"]))
    spent = round(session.spent, 2) if session else 0.0
    print(json.dumps({"extractor_version": version, **counts, "spent_usd": spent}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

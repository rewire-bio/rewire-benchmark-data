#!/usr/bin/env python3
"""Linking benchmark v2: what the link stage really receives, with the store's answer.

Benchmark v1 questions are curators' locators, which often name no system. The link stage will
receive extractor records: a printed value with the row labels, column headers and file it was
read from. This joins each paper's extractor records to the store results of the same paper by
printed value, and writes one item per distinct (labels, answer) with the same fields as v1, so
every matcher and the scorer read it unchanged.

A value printed in several places is joined to the record whose labels appear most in the
result's locator, and left out on a tie or when no label appears. The paper title is the store's.

    python kb/linking/link_items.py --extractions <dir of extraction JSON> --out v2.jsonl.gz

An extraction is {work_id, extractor_version, records: [...]}. A record has `value` and either
`labels` (rows then columns in one list) or `row_labels` and `column_labels`, and may have
`caption`, `context` (a table name), `table_ref`, `file` and `kind`.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import link_benchmark  # noqa: E402
from link_store import SLOTS, Store  # noqa: E402


def sources_of(store: Store, work_id: str) -> set[str]:
    """Source records of one archived work: the record with that id, or with its DOI or arXiv id."""
    wanted = work_id.split(":", 1)[-1].lower()
    out = set()
    for rec in store.records.values():
        if rec.get("kind") != "source":
            continue
        a = rec.get("attributes") or {}
        if rec["id"] == work_id or str(a.get("doi") or "").lower() == wanted or wanted in str(a.get("url") or "").lower():
            out.add(rec["id"])
    return out


def labels_of(record: dict) -> list[str]:
    split = list(record.get("row_labels") or []) + list(record.get("column_labels") or [])
    return [str(l) for l in (split or record.get("labels") or []) if l and len(str(l)) > 1]


def squash(value: str) -> str:
    return "".join(str(value).split())


def items_of(store: Store, extraction: dict, support: dict[str, set[str]], dev_papers: set[str] = frozenset()) -> tuple[list[dict], Counter]:
    """The items of one paper and what happened to each of its stored results."""
    counts: Counter = Counter()
    papers = {store.paper_of.get(s, s) for s in sources_of(store, extraction["work_id"])}
    if not papers:
        counts["paper not in store"] += 1
        return [], counts
    by_value: dict[str, list[dict]] = defaultdict(list)
    for record in extraction.get("records") or []:
        by_value[squash(record.get("value") or "")].append(record)
    items, seen = [], set()
    for result in sorted((r for r in store.results if store.paper(r) in papers), key=lambda r: r["id"]):
        a = result.get("attributes") or {}
        options = by_value.get(squash(a.get("printed_value") or ""), [])
        if not options:
            counts["value not extracted"] += 1
            continue
        locator = (a.get("source_locator") or "").lower()
        ranked = sorted(((sum(l.lower() in locator for l in labels_of(o)), -i) for i, o in enumerate(options)), reverse=True)
        if ranked[0][0] == 0 or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
            counts["place not certain"] += 1
            continue
        record = options[-ranked[0][1]]
        truth = store.truth(result)
        if not any(truth.values()):
            counts["no answer in store"] += 1
            continue
        paper = store.paper(result)
        found = labels_of(record)
        key = (paper, tuple(found), tuple(truth[s] for s in SLOTS))
        counts["joined"] += 1
        if key in seen:
            continue
        seen.add(key)
        items.append({
            "id": "X" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:12], "paper": paper,
            "split": link_benchmark.split_of(paper, set(dev_papers), store.parts(paper)), "paper_title": link_benchmark.title(store, paper),
            "locator": str(record.get("caption") or record.get("context") or record.get("table_ref") or record.get("file") or ""),
            "labels": found, "kind": record.get("kind"), "truth": truth,
            "status": {s: link_benchmark.status(truth[s], paper, support) for s in SLOTS},
        })
    return items, counts


def build(store: Store, extractions: list[dict]) -> tuple[list[dict], dict]:
    support = link_benchmark.known_elsewhere(store, store.reach())
    items, total, versions = [], Counter(), Counter()
    by_id: dict[str, dict] = {}
    for extraction in extractions:
        found, counts = items_of(store, extraction, support)
        total.update(counts)
        versions[extraction.get("extractor_version") or "unknown"] += 1
        for item in found:
            by_id.setdefault(item["id"], item)
    items = sorted(by_id.values(), key=lambda i: i["id"])
    stats = {"extractions": len(extractions), "versions": dict(versions), "papers": len({i["paper"] for i in items}),
             "items": len(items), "results": dict(total),
             "splits": dict(Counter(i["split"] for i in items)),
             "system_status": dict(Counter(i["status"]["system"] for i in items))}
    return items, stats


def read(folder: Path) -> list[dict]:
    """Every extraction under a folder, newest version last so a paper read twice keeps both."""
    out = []
    for path in sorted(folder.rglob("*.json")):
        doc = json.loads(path.read_text())
        if isinstance(doc, dict) and "work_id" in doc and isinstance(doc.get("records"), list):
            out.append(doc)
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--extractions", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args(argv)
    items, stats = build(Store(), read(args.extractions))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_bytes(link_benchmark.dump(items))
    print("ITEMS " + json.dumps(stats, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""What one run wrote for a paper, heading by heading: the metric and the system each table
heading got, counted. Reads the pipeline's stored outputs for the paper (derived/extract and
derived/records), so a low end-to-end score can be traced to labels without opening the bucket.

    python kb/linking/link_trace.py <extract.json> <records.json> [--show 40]
"""

from __future__ import annotations

import argparse
import json
from collections import Counter
from pathlib import Path
from typing import Any


def body(doc: dict) -> dict:
    """The stage's document, with or without the pipeline's envelope round it."""
    inner = next((doc[k] for k in ("payload", "output") if isinstance(doc.get(k), dict)), None)
    return inner if "records" not in doc and inner is not None else doc


def trace(extraction: dict, batch: dict) -> dict[str, Any]:
    """Counts of (nearest label, caption, metric written) and of (labels, system linked)."""
    values = {v["pred_id"]: v for v in body(extraction)["records"]}
    records = {r["id"]: r for r in body(batch)["records"]}

    def target(rec: dict | None, relation: str) -> str | None:
        return next((l["target_id"] for l in (rec or {}).get("links") or [] if l["relation"] == relation), None)

    metrics: Counter = Counter()
    systems: Counter = Counter()
    written = set()
    for rec in records.values():
        if rec["kind"] != "result":
            continue
        value = values.get(rec["attributes"].get("extraction_id")) or {}
        written.add(value.get("pred_id"))
        labels = [x for x in value.get("labels") or [] if x]
        metrics[((labels or [""])[-1][:50], (value.get("caption") or value.get("context") or "")[:70],
                 rec["attributes"].get("metric"), rec["attributes"].get("metric_direction"))] += 1
        system = target(records.get(target(rec, "evaluation")), "system")
        parent = target(records.get(system), "configuration_of") if system in records else None
        systems[(" | ".join(x[:30] for x in labels[:-1])[:90], (records.get(system) or {}).get("name", system), parent)] += 1
    unwritten = Counter((v.get("labels") or [""])[-1][:50] for k, v in values.items() if k not in written)
    return {"values": len(values), "results": sum(metrics.values()), "metrics": metrics, "systems": systems,
            "unwritten": unwritten, "requests": body(batch).get("metric_requests") or []}


def unnamed(extraction: dict, writer: Any, vocab: Any, paper: str) -> list[dict]:
    """The headings the record writer sends to the metric step: those of numeric values its
    rules cannot name, each with the paper's sentences that hold its label (records.build)."""
    values = body(extraction)["records"]
    out: dict[str, dict] = {}
    for value in values:
        caption = value.get("caption") or ""
        if writer.numeric(value["value"].strip())[0] is not None and not writer.spread_of(value) and not vocab.metric(value, caption)[0]:
            heading = writer.heading_of(value, caption, paper)
            out.setdefault(heading["id"], heading)
    sentences = list(dict.fromkeys(v["context"] for v in values if v["kind"] == "text" and v.get("context")))
    for heading in out.values():
        heading["context"] = writer.defining_text(heading, sentences)
    return list(out.values())


def answers(extraction: dict, title: str, cache: Path, cap_usd: float) -> None:  # pragma: no cover - the paid client
    """Print what the metric step's model says of each unnamed label of the paper. Answers a
    pipeline run already paid for are replayed from the cache."""
    import link_metric
    import link_model
    vocab = link_metric.writer_vocab()
    import records
    asked = unnamed(extraction, records, vocab, "paper")
    session = link_model.llm.Session(cache, cap_usd)
    ask = session.ask

    def shown(*args: Any, **kwargs: Any) -> dict:
        answer = ask(*args, **kwargs)
        print(f"raw answer ({answer.get('stop_reason')}): {json.dumps(answer.get('data'))[:1500]}")
        return answer

    session.ask = shown  # type: ignore[method-assign]
    print(f"-- model: {len(asked)} unnamed headings")
    for caption in sorted({h["caption"] for h in asked} - {""})[:20]:
        print(f"caption: {caption[:400]}")
    for text in list(dict.fromkeys(t for h in asked for t in h["context"]))[:40]:
        print(f"sentence: {text}")
    named = link_metric.name_labels(title, asked, vocab, session) or {}
    for label in link_metric.paper_labels(asked):
        print(f"label {label!r}: {named.get(label, 'not answered')}")
    print(f"spent ${session.spent:.4f}")


def pins(batch: dict, work_id: str, show: int) -> None:  # pragma: no cover - reads the whole store
    """Why the paper's pinned results were not found among its rebuilt ones (kb/compare)."""
    import copy
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "compare"))
    import compare
    old = compare.Store(compare.ROOT)
    pinned = compare.pinned_evaluations(compare.ROOT)
    records = body(batch)["records"]
    papers = {old.paper_of.get(s, s) for s in compare.sources_of(old, work_id)}
    view = copy.copy(old)
    view.records = {**old.records, **{r["id"]: r for r in records if r["kind"] != "result"}}
    new = [r for r in records if r["kind"] == "result"]
    keys: Counter = Counter((view.paper(r), compare.system_of(view, r)) for r in new)
    print(f"-- pins: papers of the work {sorted(papers)}; new results by paper {dict(Counter(k[0] for k in keys.elements()))}")
    print(f"new results by source {dict(Counter((r.get('source_ids') or [None])[0] for r in new))}")
    print(f"compare: {compare.compare_paper(work_id, records, old, pinned)['pinned']}")
    why: Counter = Counter()
    for r in old.results:
        if old.paper(r) not in papers or compare.evaluation_of(r) not in pinned or r.get("status") not in compare.REVIEWED:
            continue
        system = compare.system_of(old, r)
        name = (old.records.get(system) or {}).get("name") if system else None
        value = (r.get("attributes") or {}).get("printed_value")
        there = [n for n in new if compare.same_value(value, (n.get("attributes") or {}).get("printed_value"))]
        if (old.paper(r), system) not in keys:
            names = compare.names_of(old, r)
            under = sorted({str((view.records.get(compare.system_of(view, n) or "") or {}).get("name")) for n in there
                            if compare.same_name(names, compare.names_of(view, n))})[:2]
            why[("found by name" if under else "no new result for this system", name, tuple(under) or bool(there))] += 1
        elif not any(compare.system_of(view, n) == system for n in there):
            systems = sorted({str((view.records.get(compare.system_of(view, n) or "") or {}).get("name")) for n in there})[:3]
            why[("value under other systems" if there else "value not among new results", name, tuple(systems))] += 1
        else:
            why[("found", name, True)] += 1
    for key, n in why.most_common(show):
        print(f"x{n} {key!r}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("extraction", type=Path)
    ap.add_argument("records", type=Path)
    ap.add_argument("--show", type=int, default=40)
    ap.add_argument("--ask", action="store_true", help="also print the metric step's answer for each unnamed label")
    ap.add_argument("--pins", default="", help="a work id: also say why its pinned results were not found")
    ap.add_argument("--title", default="")
    ap.add_argument("--cache", type=Path, default=Path(__file__).resolve().parent / ".cache")
    ap.add_argument("--cap-usd", type=float, default=0.0)
    args = ap.parse_args(argv)
    got = trace(json.loads(args.extraction.read_text()), json.loads(args.records.read_text()))
    print(f"TRACE {args.records.stem}: {got['values']} values, {got['results']} results")
    for name in ("metrics", "systems", "unwritten"):
        print(f"-- {name}")
        for key, n in got[name].most_common(args.show):
            print(f"x{n} {key!r}")
    print(f"-- counts {json.dumps(body(json.loads(args.records.read_text())).get('counts') or {})}")
    print("-- metric requests")
    for request in got["requests"][: args.show]:
        print(json.dumps(request)[:300])
    if args.pins:  # pragma: no cover - reads the whole store
        pins(json.loads(args.records.read_text()), args.pins, args.show)
    if args.ask:  # pragma: no cover - the paid client
        answers(json.loads(args.extraction.read_text()), args.title, args.cache, args.cap_usd)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

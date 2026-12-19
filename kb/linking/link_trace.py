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


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("extraction", type=Path)
    ap.add_argument("records", type=Path)
    ap.add_argument("--show", type=int, default=40)
    args = ap.parse_args(argv)
    got = trace(json.loads(args.extraction.read_text()), json.loads(args.records.read_text()))
    print(f"TRACE {args.records.stem}: {got['values']} values, {got['results']} results")
    for name in ("metrics", "systems", "unwritten"):
        print(f"-- {name}")
        for key, n in got[name].most_common(args.show):
            print(f"x{n} {key!r}")
    print("-- metric requests")
    for request in got["requests"][: args.show]:
        print(json.dumps(request)[:300])
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

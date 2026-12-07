#!/usr/bin/env python3
"""Draw a fixed random sample of promoted results that match no store result, with source context.

Usage:
    python kb/model_extract/sample.py --extract <run dir> --score <score dir> --n 40 --seed 1 --out <file.jsonl>

Each row carries the source text around the value (the page or table text the location names,
or the sheet row) so it can be labelled by hand against the source.
"""
from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from common import read_archive_bytes  # noqa: E402
from model_extract.convert import _locator  # noqa: E402
from model_extract.expand import squash  # noqa: E402
from model_extract.inputs import units_for_bytes  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--extract", type=Path, required=True)
    ap.add_argument("--score", type=Path, required=True)
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--scratch", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()

    import gzip

    pp = args.score / "promoted_pool.jsonl"
    text = pp.read_text() if pp.is_file() else gzip.open(pp.with_suffix(".jsonl.gz"), "rt").read()
    pool = [json.loads(l) for l in text.splitlines() if l.strip()]
    pool = [r for r in pool if not r["matched_to_gold"]]
    pool.sort(key=lambda r: r["result_id"])
    picks = random.Random(args.seed).sample(pool, min(args.n, len(pool)))
    unit_cache: dict[str, dict] = {}
    rows = []
    for r in picks:
        sid = r["source_id"]
        doc = json.loads((args.extract / "papers" / f"{sid}.json").read_text())
        res = next(x for x in doc["records"] if x["id"] == r["result_id"])
        cid = res["attributes"]["candidate_id"]
        cand = next(c for c in doc["candidates"] if c["candidate_id"] == cid)
        kept = next(k for k in doc["results"] if k["value"] == cand["printed_value"] and _locator(k, sid) == cand["source_locator"])
        if sid not in unit_cache:
            raw = read_archive_bytes(doc["paper"]["archive_key"])
            unit_cache[sid] = {u.unit_id: u for u in units_for_bytes(raw, sid, doc["paper"]["archive_key"], sid, args.scratch)}
        unit = unit_cache[sid].get(kept["unit_id"])
        context = ""
        if unit is not None and unit.kind == "grid":
            rown = re.sub(r"[A-Z]+", "", kept["cell"])
            coln = re.sub(r"\d+", "", kept["cell"])
            head = [f"{coln}{i}={unit.cells.get(f'{coln}{i}', '')}" for i in range(1, 5)]
            lab = [f"{c}{rown}={unit.cells.get(f'{c}{rown}', '')}" for c in ("A", "B", "C")]
            context = f"column cells: {' | '.join(head)}; row label cells: {' | '.join(lab)}; value {kept['cell']}={unit.cells.get(kept['cell'])}"
        elif unit is not None:
            text = unit.check_texts.get(str(kept.get("page")), "") if "" not in unit.check_texts else unit.check_texts[""]
            flat = re.sub(r"\s+", " ", text)
            idx = flat.replace(" ", "").find(squash(kept["value"]))
            # Map the squashed index back roughly by searching the plain value first.
            pos = flat.find(kept["value"])
            if pos < 0 and idx >= 0:
                pos = min(len(flat) - 1, idx)
            context = flat[max(0, pos - 700): pos + 300] if pos >= 0 else ""
        rows.append({
            "source_id": sid,
            "result_id": r["result_id"],
            "value": cand["printed_value"],
            "system": kept.get("system"),
            "metric_printed": kept.get("metric"),
            "metric": res["attributes"]["metric"],
            "unit": res["attributes"]["unit"],
            "locator": cand["source_locator"],
            "dataset": kept.get("dataset"),
            "conditions": kept.get("conditions"),
            "context": context,
            "label": None,
        })
    args.out.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n")
    print(f"wrote {len(rows)} rows from a pool of {len(pool)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

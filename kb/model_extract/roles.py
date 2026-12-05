#!/usr/bin/env python3
"""Label each extracted system as proposed, baseline, variant or other (the MetaLead roles).

One call per paper with the paper's opening text, its table captions and the distinct system
names an arm extracted. The same labeller model runs for every arm, so role labels do not differ
between arms because of the harness. Labels are written into the arm's paper files.

Usage:
    python kb/model_extract/roles.py --run <run dir> --store <dir> --scratch <dir> [--model gemini-3.8-flash]
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import sys
from pathlib import Path

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from common import read_archive_bytes  # noqa: E402
from model_extract.client import Extractor, cost_usd  # noqa: E402
from model_extract.inputs import units_for_bytes  # noqa: E402

ROLE_SYSTEM_PROMPT = """\
You classify the systems compared in one scientific paper.

For each system name in the list, give its role in this paper:
- proposed: the method, model or tool the paper introduces as its contribution.
- variant: a version of the proposed system (an ablation, a configuration, a size, a training
  set, a fine-tuned form of it).
- baseline: an existing method the paper compares against.
- other: not a system (a data set, a sample, a metric or a condition misread as a system), or
  the paper is a benchmark of others' tools with no system of its own (then use baseline for
  the compared tools).
Use only the text given. Return every name exactly as listed.
"""

ROLE_SCHEMA = {
    "type": "object",
    "properties": {
        "reasoning": {"type": "string"},
        "systems": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "name": {"type": "string"},
                    "role": {"type": "string", "enum": ["proposed", "variant", "baseline", "other"]},
                },
                "required": ["name", "role"],
            },
        },
    },
    "required": ["reasoning", "systems"],
}

MAX_SYSTEMS = 400


def paper_context(doc: dict, scratch: Path) -> str:
    raw = read_archive_bytes(doc["paper"]["archive_key"])
    sid = doc["paper"]["source_id"]
    units = units_for_bytes(raw, sid, doc["paper"]["archive_key"], sid, scratch) if raw else []
    opening = ""
    for u in units:
        if u.images:
            opening = next(iter(u.check_texts.values()))[:4000]
            break
        if "/prose" in u.unit_id:
            opening = u.check_texts[""][:4000]
            break
    captions = sorted({r.get("caption") or r.get("table_label") or "" for r in doc["results"]} - {""})
    return f"Opening text:\n{opening or '(none: this file is a supplement)'}\n\nTable captions or sheet names:\n" + "\n".join(f"- {c[:300]}" for c in captions[:60])


async def label_run(run: Path, ex: Extractor, scratch: Path) -> dict:
    totals: collections.Counter[str] = collections.Counter()
    usd = 0.0
    for path in sorted((run / "papers").glob("*.json")):
        doc = json.loads(path.read_text())
        names = sorted({str(r.get("system") or "").strip() for r in doc["results"]} - {""})
        if not names:
            continue
        roles: dict[str, str] = {}
        for i in range(0, len(names), MAX_SYSTEMS):
            batch = names[i : i + MAX_SYSTEMS]
            text = paper_context(doc, scratch) + "\n\nSystem names:\n" + "\n".join(f"- {n}" for n in batch)
            res = await ex.call("roles", text, [], f"roles:{doc['paper']['source_id']}", system=ROLE_SYSTEM_PROMPT, schema=ROLE_SCHEMA)
            usd += cost_usd(ex.model, res.usage)
            for s in res.answer.get("systems") or []:
                if s.get("name") in batch:
                    roles[s["name"]] = s.get("role") or "other"
        for r in doc["results"]:
            name = str(r.get("system") or "").strip()
            r["role"] = roles.get(name, "unlabelled") if name else "no_system"
            totals[r["role"]] += 1
        by_cid = {}
        for c in doc["candidates"]:
            c["role"] = roles.get(str((c.get("model") or {}).get("printed") or "").strip(), "unlabelled")
            by_cid[c["candidate_id"]] = c["role"]
        for rec in doc["records"]:
            if rec["kind"] == "result":
                rec["attributes"]["role"] = by_cid.get(rec["attributes"]["candidate_id"], "unlabelled")
        path.write_text(json.dumps(doc, ensure_ascii=False))
    return {"roles": dict(totals), "usd_labeller": round(usd, 4)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--run", type=Path, required=True)
    ap.add_argument("--store", type=Path, required=True)
    ap.add_argument("--scratch", type=Path, required=True)
    ap.add_argument("--model", default="gemini-3.8-flash")
    args = ap.parse_args()
    ex = Extractor(args.model, args.store, concurrency=4)
    out = asyncio.run(label_run(args.run, ex, args.scratch))
    (args.run / "roles-summary.json").write_text(json.dumps(out, indent=2))
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

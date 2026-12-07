#!/usr/bin/env python3
"""Assemble one paper's gold in the scorer's input shape (SCORER.md section 1).

Writes <out>/<variant>/<paper>/gold.jsonl and items.json for the variants:
- final: agreed cells, deterministic settlements and model rulings; disputes the two adjudicators
  did not agree on are kept with status unresolved;
- opus-only and sonnet-only: one annotator's expanded records, unadjudicated (bias check).

Usage:
    python kb/gold/assemble.py --merge <merge dir> --sealed <dir> --opus <file> --sonnet <file> --paper <name> --out <dir>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "annotate"))
import validate  # noqa: E402
from adapters import _label_key  # noqa: E402
from adjudicate import dispute_id  # noqa: E402

KIND = {"spreadsheet": "spreadsheet", "markup_table": "markup_table", "pdf_table": "pdf_table", "figure": "figure", "text": "text"}


def item_key(c: dict, pre: validate.Prepass, inv: dict) -> str:
    loc = c["locator"]
    if c.get("grid_source") == "parser":
        hit = pre.by_loc.get(json.dumps(loc, sort_keys=True))
        return pre.floor[hit[0]]["table_locator"] if hit else f"{loc.get('file')}#?"
    it = inv.get(c.get("item_id")) or {}
    label = it.get("label_printed") or (loc.get("figure_id") if loc["kind"] == "figure" else None)
    if loc["kind"] == "text":
        return f"{loc.get('file')}#text"
    return f"{loc.get('file')}#{_label_key(label) if label else 'item ' + str(c.get('item_id'))}"


def gold_record(c: dict, pre, inv: dict, who: str, status: str, cid: str) -> dict:
    v, m = validate.value_of(c, pre)
    loc = c["locator"]
    rec = {"cell_id": cid, "item": item_key(c, pre, inv), "kind": KIND[loc["kind"]], "address": validate.address(loc),
           "locator": loc, "printed_value": v, "marker": m, "category": c.get("category"), "semantic": c.get("semantic") or {},
           "group_id": f"{who}:{c['group_id']}" if c.get("group_id") else None, "unresolved": status == "unresolved",
           "status": status, "source": who}
    if c.get("grid_source") == "parser":
        hit = pre.by_loc.get(json.dumps(loc, sort_keys=True))
        pc = hit[1] if hit else {}
        rec.update(row_labels=pc.get("row_labels"), column_headers=pc.get("column_headers"), stored=pc.get("stored"),
                   caption=pre.floor[hit[0]].get("label") if hit else None, address=(f"{loc['cell']}" if loc["kind"] == "spreadsheet" else f"r{loc['row']}c{loc['col']}"))
    else:
        raw = c.get("raw") or {}
        rec.update(row_labels=raw.get("row_labels"), column_headers=raw.get("column_headers"), context=raw.get("context"),
                   figure_id=loc.get("figure_id"), panel=loc.get("panel"), caption=(inv.get(c.get("item_id")) or {}).get("label_printed"))
    return rec


def items_json(records: list[dict], pre: validate.Prepass, invs: list[dict]) -> dict:
    out = {}
    for fid, fl in pre.floor.items():
        if fl.get("kind") in ("sheet", "markup_table") and fid in pre.cells:
            sampled = fl.get("sampled_addresses")
            grid = [{"address": (c["locator"]["cell"] if c["locator"]["kind"] == "spreadsheet" else f"r{c['locator']['row']}c{c['locator']['col']}"),
                     "value": c["value"], "marker": c["marker"], "stored": c.get("stored"),
                     "row_labels": c["row_labels"], "column_headers": c["column_headers"]}
                    for c in pre.cells[fid] if c["role"] == "data"] if sampled else []
            if sampled:
                sampled = [a.split("!", 1)[-1] for a in sampled]
            out[fl["table_locator"]] = {"kind": "spreadsheet" if fl["kind"] == "sheet" else "markup_table",
                                        "status": "transcribed-sampled" if sampled else "transcribed",
                                        "sampled": sampled, "fraction": fl.get("sampling_fraction", 1.0), "grid": grid}
    for r in records:
        out.setdefault(r["item"], {"kind": r["kind"], "status": "transcribed", "sampled": None, "fraction": 1.0, "grid": []})
    return out


def write(out: Path, records: list[dict], items: dict) -> None:
    out.mkdir(parents=True, exist_ok=True)
    (out / "gold.jsonl").write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in records))
    (out / "items.json").write_text(json.dumps(items, ensure_ascii=False, indent=1))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--merge", type=Path, required=True)
    ap.add_argument("--sealed", type=Path, required=True)
    ap.add_argument("--opus", type=Path, required=True)
    ap.add_argument("--sonnet", type=Path, required=True)
    ap.add_argument("--paper", required=True)
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    pre = validate.Prepass(args.sealed / "grid")
    invs = {w: {r["item_id"]: r for r in validate.load(p) if r.get("record_type") == "inventory_item"} for w, p in (("opus", args.opus), ("sonnet", args.sonnet))}

    rulings = {}
    rp = args.merge / "rulings.jsonl"
    if rp.is_file():
        rulings = {json.loads(x)["id"]: json.loads(x) for x in rp.read_text().splitlines() if x.strip()}
    final = []
    n = 0
    for x in (json.loads(l) for l in (args.merge / "gold.jsonl").read_text().splitlines() if l.strip()):
        who = x.get("ruling") or "opus"
        c = x.get(who) or x.get("opus") or x.get("sonnet")
        who = who if x.get(who) else ("opus" if x.get("opus") else "sonnet")
        n += 1
        final.append(gold_record(c, pre, invs[who], who, x["status"], f"c{n:05d}"))
    for d in (json.loads(l) for l in (args.merge / "disputes.jsonl").read_text().splitlines() if l.strip()):
        r = rulings.get(dispute_id(d), {})
        who = r.get("ruling")
        n += 1
        if who in ("opus", "sonnet"):
            if d.get(who) is None:
                continue  # ruled not a cell
            final.append(gold_record(d[who], pre, invs[who], who, "ruled", f"c{n:05d}"))
        else:
            c = d.get("opus") or d.get("sonnet")
            final.append(gold_record(c, pre, invs["opus" if d.get("opus") else "sonnet"], "opus" if d.get("opus") else "sonnet", "unresolved", f"c{n:05d}"))
    write(args.out / "final" / args.paper, final, items_json(final, pre, list(invs.values())))
    for who, path in (("opus", args.opus), ("sonnet", args.sonnet)):
        exp = validate.check(validate.load(path), pre)["expanded"]
        recs = [gold_record(c, pre, invs[who], who, "single", f"{who[0]}{i:05d}") for i, c in enumerate(exp)]
        write(args.out / f"{who}-only" / args.paper, recs, items_json(recs, pre, []))
    print(json.dumps({"final": len(final), "unresolved": sum(r["unresolved"] for r in final)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

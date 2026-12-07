#!/usr/bin/env python3
"""Collect per-arm and per-paper figures for the model extraction report.

Usage:
    python kb/model_extract/analyze.py --out-dir <model-extract-out> --arm name=run[,scores] ... --pair a,b --json <file>

For each arm: the main and agent-stage scorer figures, field agreement, value-check drops,
tokens, cost, time, failures, tables left out, and roles. For each pair of arms: how many
promoted results the two agree on exactly (paper, value, row, column, metric) and the store
match rate of agreed and disagreed results.
"""
from __future__ import annotations

import argparse
import collections
import json
import re
import sys
from pathlib import Path

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))


def _load(p: Path):
    return json.loads(p.read_text()) if p.is_file() else None


def _norm(s) -> str:
    return re.sub(r"\s+", " ", str(s or "")).strip().lower()


def units_index(out_dir: Path) -> dict[str, dict[str, str]]:
    """Unit id to unit type (markup_table, sheet, pdf_pages, running_text) for every dev paper."""
    path = out_dir / "units-index.json"
    if path.is_file():
        return json.loads(path.read_text())
    from common import PAPERS_PATH, detect_fetch_refused, load_selected_papers, read_archive_bytes
    from model_extract.inputs import units_for_bytes

    idx: dict[str, dict[str, str]] = {}
    for p in load_selected_papers(PAPERS_PATH, split="dev"):
        raw = read_archive_bytes(p["archive_key"])
        if raw is None or detect_fetch_refused({"media_type": p.get("media_type", ""), "origin": p.get("origin", "")}, raw):
            idx[p["source_id"]] = {}
            continue
        us = units_for_bytes(raw, p["source_id"], p["archive_key"], p["source_id"], out_dir)
        idx[p["source_id"]] = {
            u.unit_id: ("sheet" if u.kind == "grid" else "pdf_pages" if u.images else "running_text" if "/prose" in u.unit_id else "markup_table")
            for u in us
        }
    path.write_text(json.dumps(idx))
    return idx


def arm_figures(out_dir: Path, name: str, run: str) -> dict:
    run_dir = out_dir / "runs" / run
    summ = _load(run_dir / "extract-summary.json") or {}
    fig: dict = {"arm": name, "run": run}
    for sc in ("main", "agent"):
        s = _load(out_dir / "scores" / f"{run}-{sc}" / "score.json")
        if s:
            fig[sc] = {k: s.get(k) for k in ("found_at_right_cell", "matched_and_promoted", "promoted_results",
                                             "candidates", "same_row_value_col_differs", "value_found_row_lost", "ambiguous")}
            fig[sc]["fields"] = {f: {"agree": v["agree"], "compared": v["agree"] + v["disagree"] + v["both_missing"]} for f, v in s["fields"].items()}
            fig[sc]["per_paper"] = {p["source_id"]: {k: p[k] for k in ("gold", "found", "matched_and_promoted", "promoted", "candidates")} for p in s["per_paper"]}
    papers = summ.get("papers") or []
    drops: collections.Counter[str] = collections.Counter()
    for p in papers:
        drops.update(p.get("drops") or {})
    fig["returned"] = sum(p.get("returned", 0) for p in papers)
    fig["kept"] = sum(p.get("kept", 0) for p in papers)
    fig["drops"] = dict(drops)
    fig["usd"] = summ.get("usd")
    fig["wall_seconds"] = summ.get("wall_seconds")
    for k in ("input_tokens", "output_tokens", "thought_tokens", "cached_tokens"):
        fig[k] = summ.get(k, sum(p.get(k, 0) for p in papers))
    fig["calls"] = summ.get("live_calls", 0) + summ.get("replayed_calls", 0) if "live_calls" in summ else summ.get("llm_calls")
    fig["failures"] = {p["source_id"]: p["failures"] for p in papers if p.get("failures")}
    fig["per_paper_cost"] = {p["source_id"]: {"usd": p.get("usd"), "seconds": p.get("model_seconds")} for p in papers}
    roles: collections.Counter[str] = collections.Counter()
    omitted = collections.Counter()
    for f in sorted((run_dir / "papers").glob("*.json")):
        d = json.loads(f.read_text())
        for r in d["results"]:
            roles[r.get("role", "unlabelled")] += 1
        st = d.get("stats") or {}
        if "tables_transcribed" in st:
            omitted["pdf_and_markup_tables_transcribed"] += st.get("tables_transcribed", 0)
            omitted["transcribed_tables_without_results"] += st.get("tables_without_results", 0)
        units_with = {r.get("unit_id") for r in d["results"]}
        for uid, kind in units_index(out_dir).get(d["paper"]["source_id"], {}).items():
            omitted[f"{kind}_units"] += 1
            if uid not in units_with:
                omitted[f"{kind}_units_without_results"] += 1
    fig["roles"] = dict(roles)
    fig["tables_omitted"] = dict(omitted)
    return fig


def pair_agreement(out_dir: Path, run_a: str, run_b: str) -> dict:
    def promoted_keys(run: str) -> dict[tuple, bool]:
        pool = {}
        import gzip

        pp = out_dir / "scores" / f"{run}-main" / "promoted_pool.jsonl"
        for l in (pp.read_text() if pp.is_file() else gzip.open(pp.with_suffix(".jsonl.gz"), "rt").read()).splitlines():
            r = json.loads(l)
            pool[r["result_id"]] = r["matched_to_gold"]
        keys: dict[tuple, bool] = {}
        for f in sorted((out_dir / "runs" / run / "papers").glob("*.json")):
            d = json.loads(f.read_text())
            cands = {c["candidate_id"]: c for c in d["candidates"]}
            for rec in d["records"]:
                if rec["kind"] != "result":
                    continue
                c = cands[rec["attributes"]["candidate_id"]]
                k = (d["paper"]["source_id"], _norm(c["printed_value"]), _norm(c["row_label"]),
                     _norm(" | ".join(c["column_header"])), rec["attributes"]["metric"], _norm(c.get("position", {}).get("cell")))
                keys[k] = keys.get(k, False) or pool.get(rec["id"], False)
        return keys

    a, b = promoted_keys(run_a), promoted_keys(run_b)
    both = set(a) & set(b)
    only_a, only_b = set(a) - both, set(b) - both

    def rate(keys, src):
        return (sum(1 for k in keys if src[k]), len(keys))

    m_both = sum(1 for k in both if a[k] or b[k])
    return {
        "agreed": len(both), "only_a": len(only_a), "only_b": len(only_b),
        "store_match_agreed": [m_both, len(both)],
        "store_match_only_a": list(rate(only_a, a)), "store_match_only_b": list(rate(only_b, b)),
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--arm", action="append", required=True, help="name=run")
    ap.add_argument("--pair", action="append", default=[], help="runA,runB")
    ap.add_argument("--json", type=Path, required=True)
    args = ap.parse_args()
    arms = [arm_figures(args.out_dir, *a.split("=", 1)) for a in args.arm]
    pairs = {p: pair_agreement(args.out_dir, *p.split(",")) for p in args.pair}
    args.json.write_text(json.dumps({"arms": arms, "pairs": pairs}, indent=1))
    for a in arms:
        m, g = a.get("main", {}), a.get("agent", {})
        print(f"{a['arm']:28s} found {m.get('found_at_right_cell')} m&p {m.get('matched_and_promoted')} prom {m.get('promoted_results')} | agent found {g.get('found_at_right_cell')} m&p {g.get('matched_and_promoted')} | usd {a['usd']} | drops {sum(a['drops'].values())}")
    for p, v in pairs.items():
        print(p, v)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

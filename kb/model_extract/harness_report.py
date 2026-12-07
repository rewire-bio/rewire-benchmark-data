#!/usr/bin/env python3
"""Figures for the harness arms on three paper subsets, from the scores of both scorers.

Usage:
    python kb/model_extract/harness_report.py --out-dir <model-extract-out> --run name=rundir ... --json <file>

Subsets:
- all: the 20 development papers.
- claude14: the 14 papers whose gold Claude agents produced in Claude Code.
- other6: the 6 papers whose gold was not produced by Claude agents.
- agy_valid: the 16 papers on which the round 2 agy session stayed inside its folder.
- in_folder: gold whose file is in the paper's source folder. The gold of gfm2 (Supplementary
  Tables 4 and 5), csendes (Supplementary Table 2) and franzoso (Table S2) comes from files the
  archive does not hold; those 544 results are collection gaps, not extraction misses.
"""
from __future__ import annotations

import argparse
import collections
import json
from pathlib import Path

CLAUDE14 = {
    "lit-cells-networks-20261011-perturbench-v4-source-wu2025", "dna-pathogen-20261012-metagenn-source",
    "lit-interactions-20261011-ppiemb-source-bbag313", "somatic-20261009-source-guille2025",
    "ctdnalit-20261011-helzer2025-source-article", "model-execution-20261009-source-franzoso2025",
    "gfm2-20261011-you2026-source", "model-execution-20261009-source-oconnell2023",
    "perturbation-response-20261009-source-csendes2025-supp", "somatic-neusomatic-20261010-source-sahraeian2022-additional-file-2",
    "brca-20261009-source-cubuk2021-supplementary-tables", "gfm-guides-20261014-kedzierska2025-source-additional-file-1",
    "rna-pathogen-20261009-source-devries2021-supp", "somatic-hg008-20261011-source-hasan2026-zenodo",
}
COLLECTION_GAPS = {
    "gfm2-20261011-you2026-source": "Supplementary Tables 4 and 5 are in MOESM1_ESM.pdf, which the archive does not hold",
    "perturbation-response-20261009-source-csendes2025-supp": "Supplementary Table 2 is in MOESM4_ESM.xlsx, which the archive does not hold",
    "model-execution-20261009-source-franzoso2025": "Table S2 is in the s002 xlsx, which the archive does not hold",
}

AGY_R2_INVALID = {
    "2ome-lm-2025": "listed other papers' sealed folders",
    "lit-interactions-20261011-ppiemb-source-bbag313": "read the scratchpad root",
    "somatic-20261009-source-guille2025": "read the home folder",
    "ctdnalit-20261011-helzer2025-source-article": "read its own ~/.gemini conversation store",
}


def subset_figures(score: dict, disagreements: list[dict], papers: set[str]) -> dict:
    pp = [p for p in score["per_paper"] if p["source_id"] in papers]
    mp = sum(p["matched_and_promoted"] for p in pp)
    dis = collections.Counter(r["field"] for r in disagreements if r["source_id"] in papers)
    return {
        "papers": len(pp),
        "gold": sum(p["gold"] for p in pp),
        "found": sum(p["found"] for p in pp),
        "found_and_promoted": mp,
        "promoted": sum(p["promoted"] for p in pp),
        "agreement": {f: (round((mp - dis.get(f, 0)) / mp, 3) if mp else None) for f in ("reported_name", "metric", "direction", "unit")},
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out-dir", type=Path, required=True)
    ap.add_argument("--run", action="append", required=True, help="name=run directory under runs/ and scores/")
    ap.add_argument("--json", type=Path, required=True)
    args = ap.parse_args()
    out = {}
    for spec in args.run:
        name, run = spec.split("=", 1)
        arm: dict = {"run": run}
        for sc in ("main", "agent"):
            sdir = args.out_dir / "scores" / f"{run}-{sc}"
            if not (sdir / "score.json").is_file():
                continue
            score = json.loads((sdir / "score.json").read_text())
            dis = [json.loads(l) for l in (sdir / "disagreements.jsonl").read_text().splitlines() if l.strip()]
            all_ids = {p["source_id"] for p in score["per_paper"]}
            arm[sc] = {
                "all": subset_figures(score, dis, all_ids),
                "claude14": subset_figures(score, dis, all_ids & CLAUDE14),
                "other6": subset_figures(score, dis, all_ids - CLAUDE14),
                "agy_valid": subset_figures(score, dis, all_ids - set(AGY_R2_INVALID)),
                "in_folder": subset_figures(score, dis, all_ids - set(COLLECTION_GAPS)),
                "per_paper": {p["source_id"]: {k: p[k] for k in ("gold", "found", "matched_and_promoted", "promoted", "candidates")} for p in score["per_paper"]},
            }
        summ = args.out_dir / "runs" / run / "extract-summary.json"
        if summ.is_file():
            rows = json.loads(summ.read_text())["papers"]
            arm["papers"] = {r["source_id"]: {k: r.get(k) for k in ("status", "returned", "kept", "drops", "promoted", "excluded", "meta", "audit")} for r in rows}
        out[name] = arm
    args.json.write_text(json.dumps({"collection_gaps": COLLECTION_GAPS, "agy_r2_invalid": AGY_R2_INVALID, "arms": out}, indent=1, default=str))
    for name, arm in out.items():
        for sc in ("main", "agent"):
            if sc in arm:
                print(name, sc, {k: (v["found"], v["found_and_promoted"], v["promoted"], v["gold"]) for k, v in arm[sc].items() if k != "per_paper"})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Set the scorer's label threshold TAU on a synthetic set only (SCORER.md section 11).

The synthetic tables repeat values across rows and columns so that a value alone cannot pair a
prediction with its cell. Correct predictions carry the cell's labels perturbed the ways extractors
differ; decoys carry a value read from one cell with the labels of a different cell. For
each TAU the scorer pairs predictions with cells; a pairing is correct when a correct prediction
lands on its own cell. TAU maximises pairing F1, ties to the higher TAU.

Usage:
    python kb/gold/calibrate.py [--write]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import score  # noqa: E402

SEED = 20261207
SYSTEMS = ["BERT-base", "RoBERTa large", "Our model (full)", "Our model w/o pretraining", "Logistic regression",
           "Random forest", "CNN", "Transformer-XL", "GPT-2 small", "XGBoost"]
DATASETS = ["Set-1", "Set-2", "External cohort", "Held-out test", "CASP14", "ClinVar 2023"]
METRICS = ["AUROC", "Accuracy (%)", "F1 score", "Spearman ρ", "MAE", "Recall@10"]
BLOCKS = ["Zero-shot", "Fine-tuned", "Ablations", "Baselines"]
ABBREV = {"accuracy": "acc.", "auroc": "auc", "spearman": "spearman's", "random": "rand.", "regression": "reg.",
          "external": "ext.", "transformer-xl": "txl", "pretraining": "pre-training"}


def perturb(labels: list[str], rng: random.Random, kind: str) -> list[str]:
    toks = [t for l in labels for t in l.split()]
    if kind == "same":
        return list(labels)
    if kind == "reorder":
        return list(reversed(labels))
    if kind == "drop_block":
        return labels[1:]
    if kind == "extra_context":
        return labels + ["Table 2", "test split", "mean of 3 runs"]
    if kind == "merged":
        return [" / ".join(labels)]
    if kind == "abbrev":
        return [" ".join(ABBREV.get(w.lower(), w) for w in l.split()) for l in labels]
    if kind == "typo":
        i = rng.randrange(len(toks))
        w = toks[i]
        toks[i] = w[:-1] if len(w) > 3 else w + "x"
        return [" ".join(toks)]
    if kind == "store_style":
        return [f"row {rng.randint(1, 9)} ({labels[1] if len(labels) > 1 else labels[0]}, ...)", f"block '{labels[0]}'"] + labels[2:]
    raise ValueError(kind)


KINDS = ["same", "reorder", "drop_block", "extra_context", "merged", "abbrev", "typo", "store_style"]


def build(seed: int = SEED):
    rng = random.Random(seed)
    papers = []
    for p in range(40):
        gold, preds, truth = [], [], {}
        item = f"t{p}"
        blocks = rng.sample(BLOCKS, 2)
        systems = rng.sample(SYSTEMS, 6)
        cols = rng.sample(DATASETS, 3)
        metric = rng.choice(METRICS)
        pool = [f"0.{rng.randint(70, 79)}" for _ in range(6)]  # few distinct values: heavy repetition
        r = 0
        for b in blocks:
            for s in systems[:3] if b == blocks[0] else systems[3:]:
                for ci, c in enumerate(cols):
                    r += 1
                    cid = f"{item}:r{r}c{ci}"
                    v = rng.choice(pool)
                    gold.append({"cell_id": cid, "item": item, "kind": "markup_table", "address": f"r{r}c{ci}",
                                 "printed_value": v, "row_labels": [b, s], "column_headers": [metric, c],
                                 "category": "result", "semantic": {}})
        for g in gold:
            if rng.random() < 0.8:
                kind = rng.choice(KINDS)
                pid = f"p:{g['cell_id']}"
                labels = perturb(g["row_labels"] + g["column_headers"], rng, kind)
                preds.append({"pred_id": pid, "kind": "table", "table_ref": item if rng.random() < 0.7 else None,
                              "value": g["printed_value"], "labels": labels, "_kind": kind})
                truth[pid] = g["cell_id"]
        # Decoys: a value read from one cell with the labels of a different cell (an off-by-one row
        # or column), perturbed like the correct predictions. They must not pair with anything.
        for g in rng.sample(gold, 10):
            others = [o for o in gold if o["printed_value"] != g["printed_value"]]
            if others:
                o = rng.choice(others)
                kind = rng.choice(KINDS)
                preds.append({"pred_id": f"d:{g['cell_id']}", "kind": "table", "table_ref": item if rng.random() < 0.7 else None,
                              "value": g["printed_value"], "labels": perturb(o["row_labels"] + o["column_headers"], rng, kind)})
        papers.append((gold, {item: score.Item(item, "markup_table", "transcribed", None, 1.0)}, preds, truth))
    return papers


def evaluate(papers, tau: float) -> dict:
    tp = fp = fn = 0
    for gold, items, preds, truth in papers:
        cells = [score.gold_cell(g) for g in gold]
        taken: set = set()
        got = []
        remaining = list(preds)
        a = score.assign([p for p in remaining if p.get("table_ref")], cells, taken, tau, "table", items)
        got += a
        used = {id(m[0]) for m in a}
        remaining = [p for p in remaining if id(p) not in used]
        got += score.assign(remaining, cells, taken, tau, "table", items)
        paired = {m[0]["pred_id"]: m[1].cell_id for m in got}
        for pid, cid in paired.items():
            if truth.get(pid) == cid:
                tp += 1
            else:
                fp += 1
        fn += sum(1 for pid in truth if paired.get(pid) != truth[pid])
    prec = tp / (tp + fp) if tp + fp else 0.0
    rec = tp / (tp + fn) if tp + fn else 0.0
    return {"tau": tau, "tp": tp, "fp": fp, "fn": fn, "precision": round(prec, 4), "recall": round(rec, 4),
            "f1": round(2 * prec * rec / (prec + rec), 4) if prec + rec else 0.0}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    papers = build()
    digest = hashlib.sha256(json.dumps([(g, p, t) for g, _, p, t in papers], sort_keys=True).encode()).hexdigest()
    grid = [evaluate(papers, round(0.30 + 0.05 * i, 2)) for i in range(13)]
    best = max(grid, key=lambda r: (r["f1"], r["tau"]))
    for r in grid:
        print(r)
    print("chosen", best["tau"])
    if args.write:
        (HERE / "scorer-threshold.json").write_text(json.dumps(
            {"tau": best["tau"], "seed": SEED, "synthetic_sha256": digest, "grid": grid,
             "rule": "highest pairing F1 on the synthetic set, ties to the higher TAU (SCORER.md section 11)"}, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

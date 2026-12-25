#!/usr/bin/env python3
"""Score an extraction arm against the gold standard. Rules: kb/gold/SCORER.md (version 4).

Library use: `score_paper(gold, preds, tau)` returns per-paper counts; `aggregate(papers)` turns
them into the reported measures. Command line:

    python kb/gold/score.py --gold <dir> --preds <dir> --out <file> [--tau X] [--heldback]

<gold>/<paper>/gold.jsonl holds expanded gold cells, <gold>/<paper>/items.json the items with
sampling; <preds>/<paper>.jsonl holds adapter output. Paper directories are matched by name.
"""
from __future__ import annotations

import argparse
import gzip
import json
import re
import sys
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:  # pragma: no cover - only when run as a script
    sys.path.insert(0, str(HERE))
from equivalence import canonical  # noqa: E402

SPEC_VERSION = 4
PRIMARY = {"result", "rank", "change-or-difference", "derived-aggregate", "qualitative-result"}
MARKERS = "*†‡§¶#"
ITEM_ORDER = {"spreadsheet": 0, "markup_table": 1, "pdf_table": 2, "figure": 3, "text": 4}
HELDBACK_MIN = 5


# ----------------------------------------------------------------------------------- labels

def norm(s) -> list[str]:
    if s is None:
        return []
    if isinstance(s, (list, tuple)):
        return [t for x in s for t in norm(x)]
    s = unicodedata.normalize("NFKC", str(s)).lower().replace("−", "-")
    s = re.sub(r"[\^_]\{([^}]*)\}", r" \1 ", s)
    s = s.translate({ord(c): " " for c in MARKERS})
    s = re.sub(r"[^\w.%-]+|_", " ", s)
    return [t.strip(".-") for t in s.split() if t.strip(".-")]


def label_sim(gold_tokens: set[str], pred_tokens: set[str]) -> tuple[float, float]:
    if not gold_tokens:
        return 1.0, 1.0 if not pred_tokens else 0.0
    inter = len(gold_tokens & pred_tokens)
    return inter / len(gold_tokens), 2 * inter / (len(gold_tokens) + len(pred_tokens) or 1)


def fig_key(s) -> str | None:
    if not s:
        return None
    t = " ".join(norm(s))
    m = re.search(r"(supplementary |supp\.? |extended data )?(?:fig|figure)\.? ?(s?)(\d+)", t)
    if not m:
        return t
    series = "e" if (m.group(1) or "").startswith("extended") else "s" if m.group(1) or m.group(2) else ""
    return f"figure {series}{m.group(3)}"


# ------------------------------------------------------------------------------ data classes

@dataclass
class GoldCell:
    cell_id: str
    item: str
    kind: str                  # spreadsheet | markup_table | pdf_table | figure | text
    address: str | None
    slots: dict                # component -> canonical string
    marker: str | None
    row_labels: list
    column_headers: list
    context: str | None
    figure_id: str | None
    panel: str | None
    category: str
    group_id: str | None
    unresolved: bool
    semantic: dict
    caption: str | None = None
    tokens: set = field(default_factory=set)


@dataclass
class Item:
    item: str
    kind: str
    status: str
    sampled: set | None        # sampled addresses, or None
    fraction: float
    grid: list = field(default_factory=list)   # full parser data cells for out-of-sample checks


def gold_cell(rec: dict) -> GoldCell:
    v = canonical(rec.get("printed_value"), rec.get("marker"))
    slots = {k: x for k, x in v.as_dict().items() if x is not None}
    if rec.get("stored") is not None:
        slots["stored"] = rec["stored"]
    g = GoldCell(rec["cell_id"], rec["item"], rec["kind"], rec.get("address"), slots, rec.get("marker"),
                 rec.get("row_labels") or [], rec.get("column_headers") or [], rec.get("context"),
                 rec.get("figure_id"), rec.get("panel"), rec["category"], rec.get("group_id"),
                 bool(rec.get("unresolved")), rec.get("semantic") or {}, rec.get("caption"))
    g.tokens = set(norm(g.row_labels) + norm(g.column_headers))
    return g


def pred_value(p: dict, marker: str | None) -> str | None:
    raw = (p.get("value") or "").strip()
    if marker:
        for m in marker.split(","):
            if m and raw.endswith(m) and len(raw) > len(m):
                return canonical(raw[: -len(m)]).point
    return canonical(raw).point


def value_slots(p: dict, g: GoldCell) -> list[str]:
    pv = pred_value(p, g.marker)
    if pv is None:
        return []
    out = [k for k, x in g.slots.items() if k != "stored" and x == pv]
    if "point" not in out and "stored" in g.slots and stored_equal((p.get("value") or "").strip(), g.slots["stored"]):
        out.append("stored")
    return out


PLAIN_DECIMAL = re.compile(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?")


def stored_equal(raw: str, stored: str | None) -> bool:
    """A prediction equals a spreadsheet cell's stored value when it is that string, or when both
    are plain decimals that parse to the same binary float (0.91574818871483499 and the shortest
    repr 0.915748188714835 are one float). Spec version 2; this is not a rounding rule."""
    if stored is None or not raw:
        return False
    if raw == stored:
        return True
    if PLAIN_DECIMAL.fullmatch(raw) and PLAIN_DECIMAL.fullmatch(stored):
        return float(raw) == float(stored)
    return False


def pred_tokens(p: dict) -> set[str]:
    return set(norm(p.get("labels") or []) + norm(p.get("metric")) + norm(p.get("system")) + norm(p.get("context")))


# ------------------------------------------------------------------------------- assignment

def assign(preds: list[dict], cells: list[GoldCell], taken: set, tau: float, mode: str, items: dict) -> list[tuple]:
    """Hungarian assignment of predictions to free (cell, slot) pairs. Returns (pred, cell, slot, sim, how)."""
    slots = [(c, s) for c in cells for s in c.slots if (c.cell_id, s) not in taken and not (s == "stored" and (c.cell_id, "point") in taken)]
    if not preds or not slots:
        return []
    by_val = defaultdict(list)
    by_stored_str = defaultdict(list)
    by_stored_float = defaultdict(list)
    all_markers = set()
    for j, (c, s) in enumerate(slots):
        if c.marker:
            for m in c.marker.split(","):
                if m:
                    all_markers.add(m)
        if s == "stored":
            st = c.slots["stored"]
            by_stored_str[st].append(j)
            if PLAIN_DECIMAL.fullmatch(st):
                by_stored_float[float(st)].append(j)
        else:
            by_val[c.slots[s]].append(j)

    edges = {}
    for i, p in enumerate(preds):
        raw = (p.get("value") or "").strip()
        pvs = set()
        p0 = canonical(raw).point
        if p0 is not None:
            pvs.add(p0)
        for m in all_markers:
            if raw.endswith(m) and len(raw) > len(m):
                pm = canonical(raw[:-len(m)]).point
                if pm is not None:
                    pvs.add(pm)
        cand_js = set()
        for pv in pvs:
            cand_js.update(by_val.get(pv, ()))
        if raw:
            cand_js.update(by_stored_str.get(raw, ()))
            if PLAIN_DECIMAL.fullmatch(raw):
                cand_js.update(by_stored_float.get(float(raw), ()))
        if not cand_js:
            continue

        pt = pred_tokens(p)
        ctx = set(norm(p.get("context") or p.get("labels") or []))
        for j in sorted(cand_js):
            c, s = slots[j]
            if s not in value_slots(p, c):
                continue
            if mode == "table":
                loc = (p.get("address") and p.get("table_ref") == c.item and p.get("address") == c.address)
                if loc:
                    sim, dice, kind = 1.0, 1.0, "locator"
                else:
                    sim, dice = label_sim(c.tokens, pt)
                    kind = "exact" if c.tokens == set(norm(p.get("labels") or [])) else "fuzzy"
                if sim < tau:
                    continue
            elif mode == "text":
                gt = set(norm(c.context))
                if not gt or not ctx:
                    continue
                cov = max(len(gt & ctx) / len(gt), len(gt & ctx) / len(ctx))
                if cov < tau:
                    continue
                sim, dice, kind = cov, cov, "text"
            else:  # figure
                if fig_key(p.get("figure_id")) != fig_key(c.figure_id):
                    continue
                if p.get("panel") and c.panel and str(p["panel"]).strip().lower() != str(c.panel).strip().lower():
                    continue
                sim, dice = label_sim(c.tokens, pt)
                sim, kind = max(sim, 0.5), "figure"
            # Higher similarity first, then Dice, then gold order, then pred order (deterministic).
            edges[(i, j)] = (-(sim * 1e4 + dice * 10) + j * 1e-7 + i * 1e-9, kind)

    if not edges:
        return []
    big = 1e6
    out = []
    if len(preds) * len(slots) <= 500_000:
        cost = np.full((len(preds), len(slots)), big)
        for (i, j), (w, _) in edges.items():
            cost[i, j] = w
        rows, cols = linear_sum_assignment(cost)
        for i, j in zip(rows, cols):
            if cost[i, j] >= big:
                continue
            c, s = slots[j]
            out.append((preds[i], c, s, -cost[i, j], edges[(i, j)][1]))
            taken.add((c.cell_id, s))
        return out
    active_rows = sorted({i for i, _ in edges})
    active_cols = sorted({j for _, j in edges})
    r_idx = {i: r for r, i in enumerate(active_rows)}
    c_idx = {j: col for col, j in enumerate(active_cols)}
    cost = np.full((len(active_rows), len(active_cols)), big)
    for (i, j), (w, _) in edges.items():
        cost[r_idx[i], c_idx[j]] = w
    rows, cols = linear_sum_assignment(cost)
    for r, col in zip(rows, cols):
        if cost[r, col] >= big:
            continue
        i, j = active_rows[r], active_cols[col]
        c, s = slots[j]
        out.append((preds[i], c, s, -cost[r, col], edges[(i, j)][1]))
        taken.add((c.cell_id, s))
    return out


def _oos_index(item: Item):
    idx = getattr(item, "_oos_index", None)
    if idx is not None:
        return idx
    by_point = defaultdict(list)
    by_stored_str = defaultdict(list)
    by_stored_float = defaultdict(list)
    sampled = item.sampled or set()
    for g in item.grid:
        if g["address"] in sampled:
            continue
        gt = set(norm(g["row_labels"]) + norm(g["column_headers"]))
        gv = canonical(g["value"], g.get("marker")).point
        if gv is not None:
            by_point[gv].append(gt)
        st = g.get("stored")
        if st is not None:
            by_stored_str[st].append(gt)
            if PLAIN_DECIMAL.fullmatch(st):
                by_stored_float[float(st)].append(gt)
    idx = (by_point, by_stored_str, by_stored_float)
    item._oos_index = idx
    return idx


def out_of_sample(p: dict, item: Item, tau: float) -> bool:
    if not item.sampled:
        return False
    pv = canonical(p.get("value") or "").point
    if pv is None:
        return False
    pt = pred_tokens(p)
    by_point, by_stored_str, by_stored_float = _oos_index(item)
    raw = (p.get("value") or "").strip()
    cands = list(by_point.get(pv, ()))
    if raw:
        cands.extend(by_stored_str.get(raw, ()))
        if PLAIN_DECIMAL.fullmatch(raw):
            cands.extend(by_stored_float.get(float(raw), ()))
    for gt in cands:
        if label_sim(gt, pt)[0] >= tau:
            return True
    return False


def score_paper(gold: list[dict], items: dict[str, Item], preds: list[dict], tau: float) -> dict:
    cells = [gold_cell(r) for r in gold]
    table_cells = [c for c in cells if c.kind in ("spreadsheet", "markup_table", "pdf_table")]
    by_item = defaultdict(list)
    for c in table_cells:
        by_item[c.item].append(c)
    taken: set = set()
    matches = []
    remaining = list(preds)
    # Stage A
    for it, cs in sorted(by_item.items()):
        ps = [p for p in remaining if p.get("table_ref") == it]
        got = assign(ps, cs, taken, tau, "table", items)
        matches += got
        used = {id(m[0]) for m in got}
        remaining = [p for p in remaining if id(p) not in used]
    # A value read from a figure goes to that figure's own cell before a table or a sentence that
    # prints the same number can take it: the table's own value cannot pair with a figure cell, so
    # otherwise one of the two gold cells is left with nothing though both were read.
    for unresolved in (False, True):
        pool = [c for c in cells if c.kind == "figure" and bool(c.unresolved) == unresolved]
        got = assign([p for p in remaining if p.get("kind") == "figure"], pool, taken, tau, "figure", items)
        matches += got
        used = {id(m[0]) for m in got}
        remaining = [p for p in remaining if id(p) not in used]
    # Stage B
    got = assign(remaining, table_cells, taken, tau, "table", items)
    matches += got
    used = {id(m[0]) for m in got}
    remaining = [p for p in remaining if id(p) not in used]
    # Stage C
    # A figure the gold holds twice, once resolved and once not, shares one figure key: resolved
    # cells take their predictions first, so a value read once counts.
    for mode, kind, groups in (("text", "text", (None,)), ("figure", "figure", (False, True))):
        for unresolved in groups:
            pool = [c for c in cells if c.kind == kind and (unresolved is None or bool(c.unresolved) == unresolved)]
            got = assign(remaining, pool, taken, tau, mode, items)
            matches += got
            used = {id(m[0]) for m in got}
            remaining = [p for p in remaining if id(p) not in used]

    excluded = Counter()
    scored_matches = []
    for p, c, s, sim, how in matches:
        if c.unresolved:
            excluded["unresolved"] += 1
        else:
            scored_matches.append((p, c, s, sim, how))
    fp = 0
    for p in remaining:
        it = items.get(p.get("table_ref") or "")
        if it and out_of_sample(p, it, tau):
            excluded["out_of_sample"] += 1
        else:
            fp += 1

    hit_cells = {c.cell_id for _, c, s, _, _ in scored_matches if s in ("point", "stored")}
    # Units: groups and ungrouped cells, resolved only.
    units = {}
    for c in cells:
        if c.unresolved:
            continue
        key = f"g:{c.group_id}" if c.group_id else f"c:{c.cell_id}"
        units.setdefault(key, []).append(c)
    unit_rows = []
    nonprimary_group_hits = 0
    for key, members in units.items():
        primary = min(members, key=lambda m: (ITEM_ORDER.get(m.kind, 9), m.item, m.cell_id))
        it = items.get(primary.item)
        sampled_member = [m for m in members if items.get(m.item) and items[m.item].sampled]
        weight = 1.0 if len(sampled_member) < len(members) else 1.0 / (items[primary.item].fraction or 1.0)
        hit = any(m.cell_id in hit_cells for m in members)
        if hit and key.startswith("g:") and primary.cell_id not in hit_cells:
            nonprimary_group_hits += 1
        unit_rows.append({"category": primary.category, "weight": weight, "sampled": weight != 1.0 or bool(it and it.sampled),
                          "hit": hit})

    matched_cats = Counter(c.category for _, c, _, _, _ in scored_matches)
    field = Counter()
    for p, c, s, _, _ in scored_matches:
        if s not in ("point", "stored"):
            continue
        field["n"] += 1
        gl = set(norm(c.row_labels) + norm(c.column_headers) + norm(c.semantic.get("metric_printed")) + norm(c.caption))
        mt = set(norm(p.get("metric")))
        field["metric_ok"] += bool(mt) and mt <= gl
        sl = set(norm(c.row_labels) + norm(c.column_headers) + norm(c.semantic.get("system_printed")))
        st = set(norm(p.get("system")))
        field["system_ok"] += bool(st) and st <= sl
        gu = c.semantic.get("unit")
        pu = p.get("unit")
        if gu in (None, "", "unreported"):
            field["unit_ok"] += pu in (None, "", "unreported")
        else:
            field["unit_ok"] += norm(pu) == norm(gu)
        if c.semantic.get("metric_concept"):
            field["concept_n"] += 1
            field["concept_ok"] += p.get("metric_concept") == c.semantic["metric_concept"]

    inv_items = {k for k, it in items.items() if it.status in ("transcribed", "transcribed-sampled")}
    found = {c.item for _, c, _, _, _ in scored_matches}
    return {
        "predictions": len(preds),
        "matched": len(scored_matches),
        "matched_primary": sum(1 for _, c, _, _, _ in scored_matches if c.category in PRIMARY),
        "false_positives": fp,
        "excluded": dict(excluded),
        "matched_categories": dict(matched_cats),
        "match_kinds": dict(Counter(h for *_, h in scored_matches)),
        "stored_matches": sum(1 for _, _, s, _, _ in scored_matches if s == "stored"),
        "component_matches": sum(1 for _, _, s, _, _ in scored_matches if s not in ("point", "stored")),
        "nonprimary_group_hits": nonprimary_group_hits,
        "units": unit_rows,
        "inventory": {"items": len(inv_items), "found": len(inv_items & found)},
        "field": dict(field),
        # Which prediction matched which gold cell, for tracing a cell through later stages (kb/pipeline/e2e.py).
        "matches": [{"pred_id": p.get("pred_id"), "cell_id": c.cell_id, "slot": s} for p, c, s, _, _ in scored_matches],
    }


# -------------------------------------------------------------------------------- aggregate

def _recall(units, cats, mode):
    sel = [u for u in units if cats is None or u["category"] in cats]
    if mode == "micro_unsampled":
        sel = [u for u in sel if not u["sampled"]]
        return (sum(u["hit"] for u in sel) / len(sel)) if sel else None, len(sel)
    w = sum(u["weight"] for u in sel)
    return (sum(u["weight"] for u in sel if u["hit"]) / w) if w else None, len(sel)


def aggregate(papers: dict[str, dict]) -> dict:
    out = {"spec_version": SPEC_VERSION, "papers": len(papers)}
    all_units = [u for p in papers.values() for u in p["units"]]
    for name, cats in (("primary", PRIMARY), ("result", {"result"}), ("qualitative", {"qualitative-result"}), ("all", None)):
        r = {}
        r["micro_unsampled"], r["units_unsampled"] = _recall(all_units, cats, "micro_unsampled")
        r["weighted"], r["units"] = _recall(all_units, cats, "weighted")
        per = [_recall(p["units"], cats, "weighted")[0] for p in papers.values()]
        per = [x for x in per if x is not None]
        r["macro"] = sum(per) / len(per) if per else None
        out[f"recall_{name}"] = r
    scored = sum(p["matched"] + p["false_positives"] for p in papers.values())
    out["precision_primary"] = sum(p["matched_primary"] for p in papers.values()) / scored if scored else None
    out["precision_all"] = sum(p["matched"] for p in papers.values()) / scored if scored else None
    per_prec = []
    per_f1 = []
    for p in papers.values():
        s = p["matched"] + p["false_positives"]
        pr = p["matched_primary"] / s if s else None
        rc = _recall(p["units"], PRIMARY, "weighted")[0]
        if pr is not None:
            per_prec.append(pr)
        if rc is not None:
            per_f1.append(0.0 if not pr or not rc else 2 * pr * rc / (pr + rc))
    out["precision_primary_macro"] = sum(per_prec) / len(per_prec) if per_prec else None
    out["f1_primary_macro"] = sum(per_f1) / len(per_f1) if per_f1 else None
    tot = Counter()
    for p in papers.values():
        for k in ("predictions", "matched", "false_positives", "stored_matches", "component_matches", "nonprimary_group_hits"):
            tot[k] += p[k]
        for k, v in p["excluded"].items():
            tot[f"excluded_{k}"] += v
        for k, v in p["match_kinds"].items():
            tot[f"match_{k}"] += v
        for k, v in p["matched_categories"].items():
            if k not in PRIMARY:
                tot[f"matched_nonprimary_{k}"] += v
        for k, v in p["field"].items():
            tot[f"field_{k}"] += v
        tot["inventory_items"] += p["inventory"]["items"]
        tot["inventory_found"] += p["inventory"]["found"]
    out["counts"] = dict(sorted(tot.items()))
    out["inventory_recall"] = tot["inventory_found"] / tot["inventory_items"] if tot["inventory_items"] else None
    n = tot["field_n"]
    out["field_accuracy"] = {k: (tot[f"field_{k}_ok"] / n if n else None) for k in ("metric", "system", "unit")}
    out["field_accuracy"]["concept"] = tot["field_concept_ok"] / tot["field_concept_n"] if tot["field_concept_n"] else None
    return out


def bootstrap_diff(a: dict[str, float], b: dict[str, float], n: int = 10000, seed: int = 20261207) -> tuple[float, float]:
    keys = sorted(set(a) & set(b))
    d = np.array([a[k] - b[k] for k in keys])
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(d), size=(n, len(d)))
    means = d[idx].mean(axis=1)
    return float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def heldback_guard(aggregates: list[tuple[str, int]]) -> None:
    """Refuse any held-back aggregate under 5 papers or within 5 papers of another."""
    for name, n in aggregates:
        if n < HELDBACK_MIN:
            raise SystemExit(f"refused: held-back aggregate {name} covers {n} papers (< {HELDBACK_MIN})")
    for i, (a, na) in enumerate(aggregates):
        for b, nb in aggregates[i + 1:]:
            if na != nb and abs(na - nb) < HELDBACK_MIN:
                raise SystemExit(f"refused: held-back aggregates {a} and {b} differ by {abs(na - nb)} papers")


# ------------------------------------------------------------------------------------- I/O

def load_items(path: Path) -> dict[str, Item]:
    if path.is_file():
        raw = json.loads(path.read_text())
    else:
        gz = path.with_suffix(".json.gz")
        with gzip.open(gz, "rt", encoding="utf-8") as fh:
            raw = json.load(fh)
    return {k: Item(k, v["kind"], v["status"], set(v["sampled"]) if v.get("sampled") else None,
                    v.get("fraction", 1.0), v.get("grid") or []) for k, v in raw.items()}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--gold", type=Path, required=True)
    ap.add_argument("--preds", type=Path, required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--tau", type=float)
    ap.add_argument("--heldback", action="store_true")
    args = ap.parse_args()
    tau = args.tau if args.tau is not None else json.loads((HERE / "scorer-threshold.json").read_text())["tau"]
    papers = {}
    for d in sorted(p for p in args.gold.iterdir() if p.is_dir()):
        gold = [json.loads(x) for x in (d / "gold.jsonl").read_text().splitlines() if x.strip()]
        items = load_items(d / "items.json")
        pf = args.preds / f"{d.name}.jsonl"
        preds = [json.loads(x) for x in pf.read_text().splitlines() if x.strip()] if pf.exists() else []
        papers[d.name] = score_paper(gold, items, preds, tau)
    report = {"tau": tau, "sensitivity": {}}
    if args.heldback:
        heldback_guard([("all", len(papers))])
        report["heldback_total"] = aggregate(papers)
    else:
        report["aggregate"] = aggregate(papers)
        report["per_paper"] = {k: {kk: vv for kk, vv in v.items() if kk != "units"} for k, v in papers.items()}
    for t in (round(tau - 0.1, 2), round(tau + 0.1, 2)):
        ps = {}
        for d in sorted(p for p in args.gold.iterdir() if p.is_dir()):
            gold = [json.loads(x) for x in (d / "gold.jsonl").read_text().splitlines() if x.strip()]
            pf = args.preds / f"{d.name}.jsonl"
            preds = [json.loads(x) for x in pf.read_text().splitlines() if x.strip()] if pf.exists() else []
            ps[d.name] = score_paper(gold, load_items(d / "items.json"), preds, t)
        agg = aggregate(ps)
        report["sensitivity"][str(t)] = {k: agg[k] for k in ("recall_primary", "precision_primary", "f1_primary_macro")}
    args.out.write_text(json.dumps(report, indent=1) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

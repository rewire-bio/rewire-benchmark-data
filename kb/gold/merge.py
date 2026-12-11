#!/usr/bin/env python3
"""Compare the two annotators' outputs for one paper and settle what can be settled without a model.

Steps (gold brief, "Adjudication"):
1. Expand both annotation files (protocol 10.4) and align their cells: parser cells by locator;
   PDF table cells by bounding-box overlap on the same page; text cells by block, offsets, value and
   sentence; figure cells by figure, panel and value.
2. Agreement, raw and semantic layers, per category and per file type.
3. Deterministic settlement of value and presence disputes:
   - parser cells: the parser's cell at the locator decides the value;
   - PDF table cells: settled only when the pdfplumber characters inside the cell box (an independent
     reading of the page) give the same value as the annotator's text-layer string, and the value
     occurs once in the table region or a word-position grid reconstruction gives the same row and
     column; text-layer and image disagreements go to the spot-check pool;
   - figures and text are never settled deterministically.
4. PDF token sweep: every numeric token in an inventoried table region that no annotator placed.
5. Everything else becomes a dispute for the blind two-family model ruling (adjudicate.py).

Merging is by majority: a cell enters the gold when more than half of the annotators (2 of 3,
3 of 4) agree on its value and
position, and each semantic field takes the reading at least 2 annotators agree on. Fields with no
majority, and cells only one annotator has that the source check cannot settle, go to the blind
adjudication.

Usage:
    python kb/gold/merge.py --sealed <dir> --annotation opus=<file> --annotation carbon=<file> --annotation neon=<file> --out <dir>
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np
from scipy.optimize import linear_sum_assignment

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "annotate"))
import validate  # noqa: E402
from equivalence import canonical  # noqa: E402
from score import norm  # noqa: E402

SEM_FIELDS = ("category", "metric_printed", "unit", "system_printed", "dataset_printed")
# Printed-text fields agree when one reading's tokens contain the other's (gold README, "Agreement").
NESTED_FIELDS = ("metric_printed", "system_printed", "dataset_printed")


def nested(a, b) -> bool:
    if isinstance(a, list) or isinstance(b, list):
        ta, tb = set(" ".join(a or []).split()), set(" ".join(b or []).split())
    else:
        ta, tb = set((a or "").split()), set((b or "").split())
    return ta <= tb or tb <= ta
NUM_TOKEN = re.compile(r"[-−+]?\d[\d,]*(?:\.\d+)?(?:[eE][-−+]?\d+)?%?")


def iou(a, b) -> float:
    if not a or not b or len(a) != 4 or len(b) != 4:
        return 0.0
    x0, y0 = max(a[0], b[0]), max(a[1], b[1])
    x1, y1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, x1 - x0) * max(0.0, y1 - y0)
    ua = (a[2] - a[0]) * (a[3] - a[1]) + (b[2] - b[0]) * (b[3] - b[1]) - inter
    return inter / ua if ua > 0 else 0.0


value_of = validate.value_of


def point(c, pre):
    v, m = value_of(c, pre)
    return canonical(v, m).point


def tokens(s) -> set:
    return set(norm(s))


def align(a: list[dict], b: list[dict], pre: validate.Prepass) -> tuple[list, list, list]:
    pairs, ua, ub = [], [], []
    def bucket(c):
        loc = c["locator"]
        k = loc["kind"]
        if k in ("spreadsheet", "markup_table"):
            return ("grid", json.dumps(loc, sort_keys=True), int(c.get("sub_index") or 0))
        if k == "pdf_table":
            return ("pdf", loc.get("file"), loc.get("page"))
        if k == "figure":
            return ("fig", loc.get("file"), " ".join(norm(loc.get("figure_id"))), str(loc.get("panel") or "").lower())
        return ("text", loc.get("file"))
    ba, bb = defaultdict(list), defaultdict(list)
    for c in a:
        ba[bucket(c)].append(c)
    for c in b:
        bb[bucket(c)].append(c)
    for key in set(ba) | set(bb):
        xa, xb = ba.get(key, []), bb.get(key, [])
        if key[0] == "grid":
            if xa and xb:
                pairs.append((xa[0], xb[0]))
            else:
                ua += xa
                ub += xb
            continue
        if not xa or not xb:
            ua += xa
            ub += xb
            continue
        sim = np.zeros((len(xa), len(xb)))
        for i, ca in enumerate(xa):
            pa = point(ca, pre)
            for j, cb in enumerate(xb):
                same_val = pa is not None and pa == point(cb, pre)
                la, lb = ca["locator"], cb["locator"]
                if key[0] == "pdf":
                    s = iou(la.get("bbox_pt"), lb.get("bbox_pt"))
                    if s < 0.3 and not (same_val and la.get("row") == lb.get("row") and la.get("col") == lb.get("col")):
                        continue
                    sim[i, j] = s + (0.5 if same_val else 0)
                elif key[0] == "fig":
                    if not same_val:
                        continue
                    sim[i, j] = 1 + iou(la.get("bbox_px"), lb.get("bbox_px"))
                else:
                    ra, rb = ca.get("raw") or {}, cb.get("raw") or {}
                    ta, tb = tokens(ra.get("context")), tokens(rb.get("context"))
                    jac = len(ta & tb) / len(ta | tb) if ta | tb else 0
                    same_block = la.get("block_id") == lb.get("block_id")
                    overlap = same_block and min(la.get("char_end") or 0, lb.get("char_end") or 0) > max(la.get("char_start") or 0, lb.get("char_start") or 0)
                    if not same_val or not (overlap or jac >= 0.5):
                        continue
                    sim[i, j] = (2 if overlap else 0) + jac
        rows, cols = linear_sum_assignment(-sim)
        used_a, used_b = set(), set()
        for i, j in zip(rows, cols):
            if sim[i, j] > 0:
                pairs.append((xa[i], xb[j]))
                used_a.add(i)
                used_b.add(j)
        ua += [c for i, c in enumerate(xa) if i not in used_a]
        ub += [c for j, c in enumerate(xb) if j not in used_b]
    return pairs, ua, ub


def sem(c: dict) -> dict:
    s = c.get("semantic") or {}
    return {"category": c.get("category"), "metric_printed": " ".join(norm(s.get("metric_printed"))),
            "unit": " ".join(norm(s.get("unit"))), "system_printed": " ".join(norm(s.get("system_printed"))),
            "dataset_printed": " ".join(norm(s.get("dataset_printed")))}


def raw_layer(c: dict, pre) -> dict:
    v, m = value_of(c, pre)
    r = c.get("raw") or {}
    return {"value": canonical(v, m).as_dict(), "marker": m or None,
            "row_labels": [" ".join(norm(x)) for x in r.get("row_labels") or []] if c.get("grid_source") != "parser" else None,
            "column_headers": [" ".join(norm(x)) for x in r.get("column_headers") or []] if c.get("grid_source") != "parser" else None}


def ftype(c: dict) -> str:
    k = c["locator"]["kind"]
    if k == "spreadsheet":
        return "spreadsheet"
    if k == "markup_table":
        f = c["locator"]["file"].lower()
        return "html" if f.endswith((".html", ".htm")) else "jats"
    return {"pdf_table": "pdf", "figure": "figure", "text": "text"}[k]


# ------------------------------------------------------------------------- deterministic PDF

class PdfReader:
    """pdfplumber characters, an independent reading of the PDF from the annotators' pdftotext."""

    def __init__(self, folder: Path):
        self.folder = folder
        self.cache = {}

    def page(self, file: str, page: int):
        key = (file, page)
        if key not in self.cache:
            import pdfplumber
            try:
                with pdfplumber.open(str(self.folder / file)) as pdf:
                    p = pdf.pages[int(page) - 1]
                    h = float(p.height)
                    words = p.extract_words(keep_blank_chars=False, use_text_flow=False, extra_attrs=["size"])
                    self.cache[key] = (h, [{"text": w["text"], "x0": w["x0"], "x1": w["x1"], "y0": h - w["bottom"], "y1": h - w["top"]} for w in words])
            except Exception:
                self.cache[key] = (0, [])
        return self.cache[key]

    def text_in(self, file, page, bbox) -> str:
        h, words = self.page(file, page)
        if not bbox or len(bbox) != 4:
            return ""
        x0, y0, x1, y1 = bbox
        inside = [w for w in words if w["x0"] >= x0 - 1.5 and w["x1"] <= x1 + 1.5 and w["y0"] >= y0 - 1.5 and w["y1"] <= y1 + 1.5]
        inside.sort(key=lambda w: (-round(w["y1"]), w["x0"]))
        return " ".join(w["text"] for w in inside)

    def tokens_in(self, file, page, bbox) -> list[dict]:
        h, words = self.page(file, page)
        if not bbox or len(bbox) != 4:
            return []
        x0, y0, x1, y1 = bbox
        out = []
        for w in words:
            if w["x0"] >= x0 - 1.5 and w["x1"] <= x1 + 1.5 and w["y0"] >= y0 - 1.5 and w["y1"] <= y1 + 1.5:
                t = w["text"].strip("()[],;:*†‡§¶#")
                if NUM_TOKEN.fullmatch(t):
                    out.append({**w, "token": t})
        return out


def grid_position(tokens: list[dict], target: dict) -> tuple[int, int] | None:
    """Row and column of a token after clustering token centres into rows and columns."""
    if not tokens:
        return None
    ys = sorted({round((t["y0"] + t["y1"]) / 2, 0) for t in tokens}, reverse=True)
    rows, cur = [], None
    for y in ys:
        if cur is None or cur - y > 3:
            rows.append(y)
        cur = y
    xs = sorted({round(t["x0"], 0) for t in tokens})
    cols, cur = [], None
    for x in xs:
        if cur is None or x - cur > 8:
            cols.append(x)
        cur = x
    ty = (target["y0"] + target["y1"]) / 2
    r = min(range(len(rows)), key=lambda i: abs(rows[i] - ty))
    c = max([i for i, x in enumerate(cols) if x <= target["x0"] + 0.5] or [0])
    return r, c


def pdf_settle(c: dict, reader: PdfReader, region: list | None, region_tokens: list[dict]) -> tuple[bool, str]:
    loc = c["locator"]
    raw = c.get("raw") or {}
    independent = reader.text_in(loc["file"], loc["page"], loc.get("bbox_pt"))
    claimed = loc.get("text_layer_string") or ""
    pv = canonical(raw.get("printed_value"), raw.get("footnote_marker")).point
    ind = canonical(re.sub(r"\s+", " ", independent).strip(), raw.get("footnote_marker")).point
    if not independent or ind != pv:
        return False, "independent reading differs from the value" if independent else "no characters in the box"
    if canonical(claimed, raw.get("footnote_marker")).point != pv:
        return False, "text-layer and glyph readings differ"
    if pv and not re.search(r"\d", pv):
        h, words = reader.page(loc["file"], loc["page"])
        box = region or [0, 0, 1e9, 1e9]
        text = "".join(w["text"] for w in words if w["x0"] >= box[0] - 2 and w["x1"] <= box[2] + 2 and w["y0"] >= box[1] - 2 and w["y1"] <= box[3] + 2)
        if text.count(pv) == 1:
            return True, "unique text in table region"
        return False, "text repeats in region"
    same = [t for t in region_tokens if canonical(t["token"]).point == pv]
    if len(same) == 1:
        return True, "unique in table region"
    if same:
        target = next((t for t in same if iou([t["x0"], t["y0"], t["x1"], t["y1"]], loc.get("bbox_pt")) > 0.2), None)
        if target is not None:
            pos = grid_position(region_tokens, target)
            others = [grid_position(region_tokens, t) for t in same if t is not target]
            if pos and pos not in others:
                return True, "grid reconstruction places it uniquely"
    return False, "value repeats in region and position not unique"


# --------------------------------------------------------------------------------- merge

def field_value(c: dict, f: str, pre) -> object:
    """Comparable reading of one field of a cell."""
    if f == "value":
        r = raw_layer(c, pre)
        return json.dumps([r["value"], r["marker"]], sort_keys=True)
    if f == "labels":
        r = raw_layer(c, pre)
        return (r["row_labels"], r["column_headers"])
    return sem(c)[f]


def same(f: str, a, b) -> bool:
    if f == "labels":
        if a[0] is None and b[0] is None:
            return True
        return nested(a[0] or [], b[0] or []) and nested(a[1] or [], b[1] or [])
    if f in NESTED_FIELDS:
        return a == b or nested(a, b)
    return a == b


FIELDS = ("value", "labels") + SEM_FIELDS
FAMILY = {"opus": "claude", "fable": "claude", "sonnet": "claude", "carbon": "gemini", "neon": "gemini", "gemini": "gemini", "astra": "openai"}


def family_split(agree: list[str], present: list[str]) -> bool:
    """The majority is one model family and a present annotator of another family dissents."""
    fams = {FAMILY.get(n, n) for n in agree}
    return len(fams) == 1 and any(FAMILY.get(n, n) not in fams for n in present if n not in agree)


def majority(f: str, readings: dict, n_annotators: int) -> tuple[str | None, list[str]]:
    """The reading of field f that more than half of all annotators share (2 of 3, 3 of 4), and who shares it."""
    need = max(2, n_annotators // 2 + 1)
    best, best_agree = None, []
    for name, v in readings.items():
        agree = [m for m, w in readings.items() if same(f, v, w)]
        if len(agree) >= need and len(agree) > len(best_agree):
            best, best_agree = name, agree
    return best, best_agree


def cluster(expanded: dict[str, list[dict]], pre) -> list[dict[str, dict]]:
    """Group the annotators' cells that are the same printed cell."""
    names = list(expanded)
    clusters: list[dict[str, dict]] = []
    for name in names:
        reps = [next(iter(c.values())) for c in clusters]
        pairs, _, unmatched = align(reps, expanded[name], pre)
        rep_index = {id(r): i for i, r in enumerate(reps)}
        for r, c in pairs:
            i = rep_index[id(r)]
            if name not in clusters[i]:
                clusters[i][name] = c
            else:
                unmatched.append(c)
        for c in unmatched:
            clusters.append({name: c})
    return clusters


def merge(sealed: Path, paths: dict[str, Path]) -> dict:
    """Majority merge over the annotators (at least 2 of 3 agree, field by field)."""
    pre = validate.Prepass(sealed / "grid")
    loaded = {n: validate.load(p) for n, p in paths.items()}
    expanded = {n: validate.check(recs, pre)["expanded"] for n, recs in loaded.items()}
    inv = {n: [r for r in recs if r.get("record_type") == "inventory_item"] for n, recs in loaded.items()}
    names = list(paths)
    reader = PdfReader(sealed / "paper")
    clusters = cluster(expanded, pre)

    stats = defaultdict(Counter)
    gold, disputes, spot = [], [], []
    for cl in clusters:
        rep = next(iter(cl.values()))
        ft = ftype(rep)
        present = sorted(cl)
        stats["presence"][len(present)] += 1
        for n in names:
            stats[f"presence_with_majority|{n}"]["n"] += 1
            stats[f"presence_with_majority|{n}"]["agree"] += (n in cl) == (len(cl) >= max(2, len(names) // 2 + 1))
        if len(cl) < max(2, len(names) // 2 + 1):
            who, c = next(iter(cl.items()))
            if len(cl) > 1:
                disputes.append({"readings": cl, "absent": [n for n in names if n not in cl], "fields": ["presence"], "ftype": ft})
                continue
            if ft == "pdf":
                ok, why = pdf_settle(c, reader, _region(c, inv[who]), reader.tokens_in(c["locator"]["file"], c["locator"]["page"], _region(c, inv[who])))
                if ok:
                    gold.append({"cell": c, "source": who, "status": "settled", "method": f"deterministic: only {who}; {why}", "ftype": ft, "fields_from": {}})
                    continue
            disputes.append({"readings": {who: c}, "absent": [n for n in names if n != who], "fields": ["presence"], "ftype": ft})
            continue
        disputed, fields_from, split_fields = [], {}, []
        for f in FIELDS:
            readings = {n: field_value(c, f, pre) for n, c in cl.items()}
            winner, agree = majority(f, readings, len(names))
            for n in cl:
                key = f"field|{ft}|{f}"
                stats[key + f"|with_majority|{n}"]["n"] += winner is not None
                stats[key + f"|with_majority|{n}"]["agree"] += n in agree
            for i, a in enumerate(names):
                for b in names[i + 1:]:
                    if a in cl and b in cl:
                        stats[f"pair|{a}|{b}|{ft}|{f}"]["n"] += 1
                        stats[f"pair|{a}|{b}|{ft}|{f}"]["agree"] += same(f, readings[a], readings[b])
            if len(cl) == len(names):
                stats[f"all|{ft}|{f}"]["n"] += 1
                stats[f"all|{ft}|{f}"]["agree"] += all(same(f, readings[names[0]], readings[n]) for n in names[1:])
            if winner is None:
                disputed.append(f)
            else:
                fields_from[f] = winner
                if family_split(agree, list(cl)):
                    split_fields.append(f)
                    stats[f"family_split|{ft}|{f}"]["n"] += 1
        base = max(cl, key=lambda n: sum(1 for w in fields_from.values() if w == n))
        cell = merged_cell(cl, base, fields_from)
        if not disputed:
            gold.append({"cell": cell, "source": base, "status": "majority", "method": "majority", "ftype": ft, "fields_from": fields_from,
                         "annotators": present, "family_split": split_fields})
            continue
        if disputed == ["value"] and ft == "pdf":
            for who, c in cl.items():
                ok, why = pdf_settle(c, reader, _region(c, inv[who]), reader.tokens_in(c["locator"]["file"], c["locator"]["page"], _region(c, inv[who])))
                if ok:
                    cell = merged_cell(cl, who, {**fields_from, "value": who})
                    gold.append({"cell": cell, "source": who, "status": "settled", "method": f"deterministic: {why}", "ftype": ft,
                                 "fields_from": {**fields_from, "value": who}, "annotators": present})
                    break
            else:
                spot.append({"readings": cl, "reason": "PDF value with no majority, not settled by the independent reading"})
                disputes.append({"readings": cl, "absent": [n for n in names if n not in cl], "fields": disputed, "ftype": ft,
                                 "fields_from": fields_from})
            continue
        disputes.append({"readings": cl, "absent": [n for n in names if n not in cl], "fields": disputed, "ftype": ft, "fields_from": fields_from})

    sweep = token_sweep([c for v in expanded.values() for c in v], inv, reader)
    agreement = {k: dict(v) for k, v in sorted(stats.items())}
    counts = {"clusters": len(clusters), "majority": sum(1 for g in gold if g["status"] == "majority"),
              "settled_deterministic": sum(1 for g in gold if g["status"] == "settled"), "disputes": len(disputes),
              "presence": dict(stats["presence"]), "sweep_tokens": len(sweep),
              "family_split_category": sum(1 for g in gold if "category" in (g.get("family_split") or []))}
    return {"pre": pre, "gold": gold, "disputes": disputes, "spot": spot, "sweep": sweep, "agreement": agreement, "counts": counts}


def merged_cell(cl: dict, base: str, fields_from: dict) -> dict:
    """The base annotator's cell, with each agreed field taken from the majority reading."""
    cell = json.loads(json.dumps(cl[base]))
    for f, who in fields_from.items():
        src = cl[who]
        if f == "value" and src.get("raw") and cell.get("raw") is not None:
            for k in ("printed_value", "footnote_marker", "glyph_reading"):
                cell["raw"][k] = (src.get("raw") or {}).get(k)
        elif f == "labels" and src.get("raw") and cell.get("raw") is not None:
            for k in ("row_labels", "column_headers"):
                cell["raw"][k] = (src.get("raw") or {}).get(k)
        elif f == "category":
            cell["category"] = src.get("category")
            cell.setdefault("semantic", {})["is_result"] = (src.get("semantic") or {}).get("is_result")
        elif f in SEM_FIELDS:
            cell.setdefault("semantic", {})[f] = (src.get("semantic") or {}).get(f)
    return cell


def _region(c: dict, inventory: list[dict]) -> list | None:
    item = next((r for r in inventory if r.get("item_id") == c.get("item_id")), None)
    for p in ((item or {}).get("locator") or {}).get("pages") or []:
        if p.get("page") == c["locator"].get("page"):
            return p.get("bbox_pt")
    return None


def token_sweep(cells: list[dict], inv: dict, reader: PdfReader) -> list[dict]:
    """Numeric tokens inside an inventoried PDF table region that no annotator placed."""
    placed = defaultdict(list)
    label_tokens = defaultdict(set)
    for c in cells:
        loc = c["locator"]
        if loc["kind"] == "pdf_table" and loc.get("bbox_pt"):
            placed[(loc["file"], loc["page"])].append(loc["bbox_pt"])
            raw = c.get("raw") or {}
            for lab in (raw.get("row_labels") or []) + (raw.get("column_headers") or []):
                label_tokens[(loc["file"], loc["page"])].update(re.findall(r"[-−+]?\d[\d,]*(?:\.\d+)?%?", lab))
    out = []
    seen = set()
    for who, items in inv.items():
        for it in items:
            loc = it.get("locator") or {}
            if it.get("kind") != "pdf_table" or it.get("status") not in ("transcribed", "transcribed-sampled"):
                continue
            for p in loc.get("pages") or []:
                for t in reader.tokens_in(loc.get("file"), p.get("page"), p.get("bbox_pt")):
                    box = [t["x0"], t["y0"], t["x1"], t["y1"]]
                    key = (loc.get("file"), p.get("page"), round(t["x0"]), round(t["y0"]))
                    if key in seen:
                        continue
                    seen.add(key)
                    if t["token"] in label_tokens[(loc.get("file"), p.get("page"))]:
                        continue
                    if not any(b[0] - 2 <= box[0] and box[2] <= b[2] + 2 and b[1] - 2 <= box[1] and box[3] <= b[3] + 2 for b in placed[(loc.get("file"), p.get("page"))]):
                        out.append({"file": loc.get("file"), "page": p.get("page"), "token": t["token"], "bbox_pt": [round(x, 1) for x in box], "region_from": who})
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--sealed", type=Path, required=True, help="one sealed folder of the paper (inputs only)")
    ap.add_argument("--annotation", action="append", required=True, help="name=path, once per annotator")
    ap.add_argument("--out", type=Path, required=True)
    args = ap.parse_args()
    paths = {a.split("=", 1)[0]: Path(a.split("=", 1)[1]) for a in args.annotation}
    r = merge(args.sealed, paths)
    args.out.mkdir(parents=True, exist_ok=True)
    for name in ("gold", "disputes", "spot", "sweep"):
        with open(args.out / f"{name}.jsonl", "w") as fh:
            for x in r[name]:
                fh.write(json.dumps(x, ensure_ascii=False, default=str) + "\n")
    (args.out / "agreement.json").write_text(json.dumps({"annotators": list(paths), "counts": r["counts"], "agreement": r["agreement"]}, indent=1))
    print(json.dumps(r["counts"]))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

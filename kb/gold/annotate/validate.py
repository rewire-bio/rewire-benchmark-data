"""Check an annotation file against the protocol and expand it (protocol 10.3, 10.4 and 11).

Used three ways: as a tool inside both annotator sessions (the same checks for both families), by
the merge step, and by tests. It needs the parser pre-pass (prepass.json, grid.jsonl) of the paper.
"""
from __future__ import annotations

import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
if str(HERE.parent) not in sys.path:  # pragma: no cover - only when run as a script
    sys.path.insert(0, str(HERE.parent))
from equivalence import canonical  # noqa: E402

PROTOCOL_VERSION = "1.2"
CATEGORIES = {"result", "derived-aggregate", "rank", "change-or-difference", "baseline-or-placeholder",
              "empty-or-na", "count-or-descriptive", "parameter-or-setting", "qualitative-result", "other"}
RESULTISH = {"result", "derived-aggregate", "change-or-difference", "qualitative-result"}
ITEM_KINDS = {"file", "sheet", "markup_table", "pdf_table", "figure", "text_block", "supplementary_entry"}
STATUSES = {"transcribed", "transcribed-sampled", "container", "not-transcribed"}
REASONS = {"duplicate-of-item", "caption-reference-only", "no-numeric-content", "empty", "file-unreadable",
           "not-in-collected-files", "out-of-scope-content"}
FLAGS = {"value-illegible", "value-reading-conflict", "marker-ambiguous", "label-ambiguous", "category-ambiguous",
         "metric-ambiguous", "unit-ambiguous", "system-ambiguous", "dataset-ambiguous", "group-ambiguous",
         "locator-approximate", "parser-grid-error"}
CELL_LOC = {"spreadsheet": ("file", "sheet", "cell"), "markup_table": ("file", "table_id", "row", "col"),
            "pdf_table": ("file", "page", "bbox_pt", "row", "col", "text_layer_string"),
            "figure": ("file", "figure_id", "panel", "page", "bbox_px", "image_width", "image_height"),
            "text": ("file", "block_id", "page", "char_start", "char_end")}
SEMANTIC = ("is_result", "metric_printed", "metric_concept", "unit", "system_printed", "dataset_printed")


def col_num(letters: str) -> int:
    n = 0
    for ch in letters.upper():
        n = n * 26 + ord(ch) - 64
    return n


def split_a1(a1: str) -> tuple[int, int]:
    m = re.fullmatch(r"([A-Z]{1,3})(\d+)", a1)
    if not m:
        raise ValueError(a1)
    return int(m.group(2)), col_num(m.group(1))


def native(cell: dict) -> tuple[int, int]:
    loc = cell["locator"]
    return split_a1(loc["cell"]) if loc["kind"] == "spreadsheet" else (int(loc["row"]), int(loc["col"]))


def address(loc: dict) -> str:
    if loc["kind"] == "spreadsheet":
        return f"{loc.get('sheet')}!{loc.get('cell')}"
    if loc["kind"] == "markup_table":
        return f"r{loc.get('row')}c{loc.get('col')}"
    if loc["kind"] == "pdf_table":
        return f"p{loc.get('page')}r{loc.get('row')}c{loc.get('col')}"
    if loc["kind"] == "figure":
        return f"{loc.get('figure_id')}|{loc.get('panel')}|{loc.get('bbox_px')}"
    return f"{loc.get('block_id')}@{loc.get('char_start')}-{loc.get('char_end')}"


class Prepass:
    def __init__(self, grid_dir: Path):
        self.summary = json.loads((grid_dir / "prepass.json").read_text())
        self.floor = {f["floor_id"]: f for f in self.summary["floor"]}
        self.cells = defaultdict(list)
        for line in (grid_dir / "grid.jsonl").read_text().splitlines():
            if line.strip():
                r = json.loads(line)
                self.cells[r["floor_id"]].append(r)
        self.by_loc = {}
        for fid, cs in self.cells.items():
            for c in cs:
                self.by_loc[json.dumps(c["locator"], sort_keys=True)] = (fid, c)

    def table_floor(self, fid: str) -> bool:
        return self.floor.get(fid, {}).get("kind") in ("sheet", "markup_table") and fid in self.cells

    def sampled(self, fid: str) -> set[str] | None:
        s = self.floor.get(fid, {}).get("sampled_addresses")
        return set(s) if s is not None else None


def _sample_key(cell: dict) -> str:
    loc = cell["locator"]
    return f"{loc['sheet']}!{loc['cell']}" if loc["kind"] == "spreadsheet" else f"r{loc['row']}c{loc['col']}"


def resolve_ref(v, cell: dict):
    if isinstance(v, dict) and v.get("from") in ("row_label", "column_header"):
        arr = cell["row_labels"] if v["from"] == "row_label" else cell["column_headers"]
        i = v.get("index")
        return arr[i] if isinstance(i, int) and -len(arr) <= i < len(arr) else None
    return v


def check(records: list[dict], pre: Prepass, paper_id: str | None = None) -> dict:
    """Validate and expand. Returns {"problems": [...], "expanded": [...], "counts": {...}}."""
    problems: list[str] = []
    P = problems.append
    inv = [r for r in records if r.get("record_type") == "inventory_item"]
    blocks = [r for r in records if r.get("record_type") == "block"]
    cells = [r for r in records if r.get("record_type") == "cell"]
    for i, r in enumerate(records):
        if r.get("record_type") not in ("inventory_item", "block", "cell"):
            P(f"line {i + 1}: unknown record_type {r.get('record_type')!r}")
        elif r.get("protocol_version") != PROTOCOL_VERSION:
            P(f"line {i + 1}: protocol_version must be {PROTOCOL_VERSION}")
    order = [r.get("record_type") for r in records]
    rank = {"inventory_item": 0, "block": 1, "cell": 2}
    if any(rank.get(a, 9) > rank.get(b, 9) for a, b in zip(order, order[1:])):
        P("records are not in the order inventory, block, cell")

    items = {}
    floor_seen = Counter()
    for r in inv:
        iid = r.get("item_id")
        if not iid or iid in items:
            P(f"inventory: missing or duplicate item_id {iid!r}")
            continue
        items[iid] = r
        if r.get("kind") not in ITEM_KINDS:
            P(f"{iid}: kind {r.get('kind')!r} is not an item kind")
        if r.get("status") not in STATUSES:
            P(f"{iid}: status {r.get('status')!r}")
        if r.get("status") == "not-transcribed" and r.get("not_transcribed_reason") not in REASONS:
            P(f"{iid}: not-transcribed needs a reason from 2.4")
        if r.get("not_transcribed_reason") == "no-numeric-content" and r.get("kind") in ("sheet", "markup_table", "pdf_table"):
            P(f"{iid}: no-numeric-content is not allowed for tables (protocol 1.2, 2.4); transcribe every data cell")
        if r.get("floor_id"):
            if r["floor_id"] not in pre.floor:
                P(f"{iid}: floor_id {r['floor_id']} is not in the parser floor")
            floor_seen[r["floor_id"]] += 1
    for fid in pre.floor:
        if floor_seen[fid] == 0:
            P(f"floor item {fid} ({pre.floor[fid].get('kind')} {pre.floor[fid].get('label') or pre.floor[fid].get('sheet') or pre.floor[fid].get('file')}) has no inventory record")
        elif floor_seen[fid] > 1:
            P(f"floor item {fid} maps to {floor_seen[fid]} inventory records")

    item_floor = {iid: r.get("floor_id") for iid, r in items.items()}
    expanded: dict[tuple, dict] = {}

    def base(rec):
        return {k: rec.get(k) for k in ("paper_id", "annotator_id", "protocol_version", "item_id")}

    def check_sem(tag, rec, cell=None):
        sem = rec.get("semantic") or {}
        for k in SEMANTIC:
            if k not in sem:
                P(f"{tag}: semantic.{k} missing")
        if rec.get("category") not in CATEGORIES:
            P(f"{tag}: category {rec.get('category')!r}")
        elif sem.get("is_result") is not (rec["category"] in RESULTISH):
            P(f"{tag}: is_result does not match category {rec['category']}")
        for f in rec.get("uncertainty") or []:
            if f not in FLAGS:
                P(f"{tag}: unknown flag {f}")

    for b in blocks:
        tag = f"block {b.get('block_ref')}"
        iid = b.get("item_id")
        fid = item_floor.get(iid)
        if iid not in items:
            P(f"{tag}: unknown item {iid}")
            continue
        if not fid or not pre.table_floor(fid):
            P(f"{tag}: blocks are allowed only on parser grids")
            continue
        if items[iid].get("status") != "transcribed" or pre.sampled(fid) is not None:
            P(f"{tag}: blocks are not allowed on sampled or non-transcribed items")
            continue
        check_sem(tag, b)
        rg = b.get("range") or {}
        try:
            sheet = pre.floor[fid].get("kind") == "sheet"
            r0, r1 = int(rg["first_row"]), int(rg["last_row"])
            c0 = col_num(rg["first_col"]) if sheet else int(rg["first_col"])
            c1 = col_num(rg["last_col"]) if sheet else int(rg["last_col"])
        except Exception:
            P(f"{tag}: bad range {rg}")
            continue
        if r0 > r1 or c0 > c1:
            P(f"{tag}: first greater than last")
            continue
        hit = 0
        for c in pre.cells[fid]:
            if c["role"] != "data":
                continue
            r, cc = native(c)
            if r0 <= r <= r1 and c0 <= cc <= c1:
                key = (fid, json.dumps(c["locator"], sort_keys=True), 0)
                if key in expanded:
                    P(f"{tag}: overlaps another block at {address(c['locator'])}")
                sem = {k: resolve_ref(v, c) for k, v in (b.get("semantic") or {}).items()}
                expanded[key] = {"record_type": "cell", **base(b), "grid_source": "parser", "locator": c["locator"],
                                 "sub_index": 0, "raw": None, "semantic": sem, "category": b.get("category"),
                                 "category_alternative": b.get("category_alternative"), "group_id": None,
                                 "uncertainty": b.get("uncertainty") or [], "uncertainty_note": b.get("uncertainty_note"),
                                 "_from_block": b.get("block_ref")}
                hit += 1
        if not hit:
            P(f"{tag}: range holds no parser data cell")

    for i, c in enumerate(cells):
        loc = c.get("locator") or {}
        tag = f"cell {c.get('item_id')}:{address(loc) if loc.get('kind') in CELL_LOC else '?'}"
        if c.get("item_id") not in items:
            P(f"{tag}: unknown item")
        if loc.get("kind") not in CELL_LOC:
            P(f"{tag}: locator kind {loc.get('kind')!r}")
            continue
        missing = [k for k in CELL_LOC[loc["kind"]] if k not in loc]
        if missing:
            P(f"{tag}: locator missing {missing}")
            continue
        check_sem(tag, c)
        if c.get("grid_source") == "parser":
            hit = pre.by_loc.get(json.dumps(loc, sort_keys=True))
            if not hit:
                P(f"{tag}: no parser cell at this locator")
                continue
            fid, pc = hit
            if pc["role"] != "data" and "parser-grid-error" not in (c.get("uncertainty") or []):
                P(f"{tag}: parser role is {pc['role']}; label only data cells, or flag parser-grid-error")
            key = (fid, json.dumps(loc, sort_keys=True), int(c.get("sub_index") or 0))
        else:
            raw = c.get("raw") or {}
            if "printed_value" not in raw:
                P(f"{tag}: raw.printed_value missing")
            key = (item_floor.get(c.get("item_id")) or c.get("item_id"), json.dumps(loc, sort_keys=True), int(c.get("sub_index") or 0))
        # A cell record overrides block records at the same locator, every sub_index (10.4 step 2).
        for k in [k for k in expanded if k[0] == key[0] and k[1] == key[1] and expanded[k].get("_from_block")]:
            del expanded[k]
        if key in expanded and not expanded[key].get("_from_block"):
            P(f"{tag}: duplicate locator and sub_index")
        expanded[key] = {**c}

    # Coverage of parser items.
    for iid, it in items.items():
        fid = it.get("floor_id")
        if not fid or not pre.table_floor(fid) or it.get("status") not in ("transcribed", "transcribed-sampled"):
            continue
        sample = pre.sampled(fid)
        data = [c for c in pre.cells[fid] if c["role"] == "data"]
        want = {json.dumps(c["locator"], sort_keys=True) for c in data if sample is None or _sample_key(c) in sample}
        have = {k[1] for k in expanded if k[0] == fid}
        if sample is not None and it.get("status") != "transcribed-sampled":
            P(f"{iid}: the parser sampled this table; status must be transcribed-sampled")
        miss = want - have
        extra = have - want - {json.dumps(c["locator"], sort_keys=True) for c in pre.cells[fid] if c["role"] != "data"}
        if miss:
            ex = sorted(miss)[:3]
            P(f"{iid}: {len(miss)} parser data cells have no record, e.g. {[address(json.loads(x)) for x in ex]}")
        if extra and sample is not None:
            P(f"{iid}: {len(extra)} records outside the sample list")

    out = []
    for v in expanded.values():
        v = {k: x for k, x in v.items() if not k.startswith("_")}
        out.append(v)
    counts = {"inventory": len(inv), "blocks": len(blocks), "cell_records": len(cells), "expanded_cells": len(out),
              "by_category": dict(Counter(v.get("category") for v in out)),
              "by_locator_kind": dict(Counter((v.get("locator") or {}).get("kind") for v in out))}
    return {"problems": problems, "expanded": out, "counts": counts}


def propose_groups(expanded: list[dict], pre: Prepass) -> list[list[dict]]:
    """Deterministic same-result proposals: equal canonical point value, in different items, with
    at least one shared label token (row labels, column headers, metric, system, dataset)."""
    def labels(c):
        if c.get("grid_source") == "parser":
            hit = pre.by_loc.get(json.dumps(c["locator"], sort_keys=True))
            pc = hit[1] if hit else {}
            lab = (pc.get("row_labels") or []) + (pc.get("column_headers") or [])
            val = pc.get("value")
            marker = pc.get("marker")
        else:
            raw = c.get("raw") or {}
            lab = (raw.get("row_labels") or []) + (raw.get("column_headers") or []) + [raw.get("context") or ""]
            val, marker = raw.get("printed_value"), raw.get("footnote_marker")
        sem = c.get("semantic") or {}
        lab = lab + [str(sem.get(k) or "") for k in ("metric_printed", "system_printed", "dataset_printed")]
        toks = {t for t in re.findall(r"[a-z0-9]+", " ".join(lab).lower()) if len(t) > 1 and not t.isdigit()}
        return canonical(val, marker).point, toks

    by_val = defaultdict(list)
    for c in expanded:
        if c.get("category") in ("empty-or-na", "other"):
            continue
        v, toks = labels(c)
        if v and re.search(r"\d", v):
            by_val[v].append((c, toks))
    groups = []
    for v, members in by_val.items():
        if len(members) < 2:
            continue
        # Link members from different items that share a label token; components become groups.
        n = len(members)
        parent = list(range(n))

        def find(x):
            while parent[x] != x:
                parent[x] = parent[parent[x]]
                x = parent[x]
            return x
        for i in range(n):
            for j in range(i + 1, n):
                if members[i][0].get("item_id") != members[j][0].get("item_id") and members[i][1] & members[j][1]:
                    parent[find(i)] = find(j)
        comp = defaultdict(list)
        for i in range(n):
            comp[find(i)].append(members[i][0])
        groups += [g for g in comp.values() if len(g) > 1 and len({m.get("item_id") for m in g}) > 1]
    return groups


def value_of(c: dict, pre: Prepass) -> tuple[str | None, str | None]:
    """(printed value, marker) of a cell: the parser's for parser cells, the annotator's otherwise."""
    if c.get("grid_source") == "parser":
        hit = pre.by_loc.get(json.dumps(c["locator"], sort_keys=True))
        return (hit[1]["value"], hit[1]["marker"]) if hit else (None, None)
    raw = c.get("raw") or {}
    return raw.get("printed_value"), raw.get("footnote_marker")


def load(path: Path) -> list[dict]:
    out = []
    for i, line in enumerate(path.read_text().splitlines()):
        if line.strip():
            try:
                out.append(json.loads(line))
            except json.JSONDecodeError as e:
                out.append({"record_type": f"unparseable line {i + 1}: {e}"})
    return out

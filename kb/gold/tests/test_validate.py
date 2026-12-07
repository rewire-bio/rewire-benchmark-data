"""Annotation checks and block expansion (protocol 10.3, 10.4) on a synthetic paper."""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "annotate"))
import grid  # noqa: E402
import validate  # noqa: E402
from test_grid import folder  # noqa: E402,F401

SEM = {"is_result": True, "metric_printed": "Accuracy (%)", "metric_concept": "accuracy", "unit": "%",
       "system_printed": {"from": "row_label", "index": -1}, "dataset_printed": {"from": "column_header", "index": -1}}


def prepass(folder, tmp_path):
    summary, rows = grid.run(folder, "10.0000/test")
    out = tmp_path / "grid"
    out.mkdir()
    (out / "prepass.json").write_text(json.dumps(summary))
    (out / "grid.jsonl").write_text("\n".join(json.dumps(r) for r in rows))
    return validate.Prepass(out)


def inventory(pre):
    recs = []
    for i, (fid, f) in enumerate(pre.floor.items()):
        kind = {"pdf_caption": "pdf_table"}.get(f["kind"], f["kind"])
        status = "transcribed" if pre.table_floor(fid) else "container" if kind == "file" else "not-transcribed"
        recs.append({"record_type": "inventory_item", "protocol_version": "1.1", "item_id": f"I{i}", "floor_id": fid,
                     "kind": kind, "status": status,
                     "not_transcribed_reason": "no-numeric-content" if status == "not-transcribed" else None})
    return recs


def block(item, r0, r1, c0, c1, cat="result", sem=SEM):
    return {"record_type": "block", "protocol_version": "1.1", "item_id": item, "block_ref": f"B{item}{r0}{c0}",
            "range": {"first_row": r0, "last_row": r1, "first_col": c0, "last_col": c1}, "semantic": sem,
            "category": cat, "category_alternative": None, "uncertainty": [], "uncertainty_note": None}


def test_blocks_cover_and_expand(folder, tmp_path):
    pre = prepass(folder, tmp_path)
    inv = inventory(pre)
    items = {r["floor_id"]: r["item_id"] for r in inv}
    recs = list(inv)
    for fid in pre.cells:
        data = [c for c in pre.cells[fid] if c["role"] == "data"]
        if not data:
            continue
        rs = [validate.native(c) for c in data]
        sheet = pre.floor[fid]["kind"] == "sheet"
        lo_c, hi_c = min(c for _, c in rs), max(c for _, c in rs)
        recs.append(block(items[fid], min(r for r, _ in rs), max(r for r, _ in rs),
                          grid.col_letter(lo_c) if sheet else lo_c, grid.col_letter(hi_c) if sheet else hi_c))
    r = validate.check(recs, pre)
    assert r["problems"] == [], r["problems"][:5]
    total = sum(1 for cs in pre.cells.values() for c in cs if c["role"] == "data")
    assert r["counts"]["expanded_cells"] == total
    one = next(c for c in r["expanded"] if c["locator"].get("table_id") == "t1" and c["locator"]["row"] == 3 and c["locator"]["col"] == 2)
    assert one["semantic"]["system_printed"] == "Base" and one["semantic"]["dataset_printed"] == "Set-2"


def test_missing_coverage_and_bad_is_result(folder, tmp_path):
    pre = prepass(folder, tmp_path)
    inv = inventory(pre)
    t1 = next(r["item_id"] for r in inv if pre.floor[r["floor_id"]].get("table_id") == "t1")
    bad = block(t1, 2, 3, 1, 2, cat="rank")
    r = validate.check(inv + [bad], pre)
    assert any("is_result does not match" in p for p in r["problems"])
    assert any("parser data cells have no record" in p for p in r["problems"])


def test_cell_overrides_block(folder, tmp_path):
    pre = prepass(folder, tmp_path)
    inv = inventory(pre)
    t1 = next(r["item_id"] for r in inv if pre.floor[r["floor_id"]].get("table_id") == "t1")
    b = block(t1, 0, 99, 0, 99)
    loc = next(c["locator"] for c in pre.cells[pre.floor and next(f for f in pre.floor if pre.floor[f].get("table_id") == "t1")] if c["role"] == "data")
    cell = {"record_type": "cell", "protocol_version": "1.1", "item_id": t1, "grid_source": "parser", "locator": loc, "sub_index": 0,
            "raw": None, "semantic": {**SEM, "system_printed": "X", "dataset_printed": None}, "category": "result",
            "category_alternative": None, "group_id": "G1", "uncertainty": [], "uncertainty_note": None}
    r = validate.check(inv + [b, cell], pre)
    got = [c for c in r["expanded"] if c["locator"] == loc]
    assert len(got) == 1 and got[0]["group_id"] == "G1"


def test_floor_coverage(folder, tmp_path):
    pre = prepass(folder, tmp_path)
    inv = inventory(pre)[1:]
    r = validate.check(inv, pre)
    assert any("has no inventory record" in p for p in r["problems"])

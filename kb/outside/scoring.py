"""Score rows a method wrote for a paper against an outside answer key, step by step.

A prediction is one JSON line per row:
    {"table": str, "fields": {name: printed text}, "source": {name: cell address},      (a method's row)
     "stage": "written" | "extracted", "labels": str, "raw": str, "context": str, "kind": str}   (optional)
"stage" is "written" unless given: "extracted" marks a value a pipeline read and then dropped.
"labels" is free text printed around the value, used where a name field is not given.

Each gold target is one number with the names that belong to it. Steps, per target:
    extracted   a predicted value has the number (each predicted value is used once)
    recorded    that value is on a written row
    <check>     the row names what the key names (one step per name check of the set)
    all         every name check
Precision is taken over written rows that carry a number; where the key cites tables, also over
written rows of those tables.
"""

import collections


def text_for(mod, row, check):
    """The text a name check reads: the row's own field for that name where it has one, else every
    other field and the labels printed around the value."""
    field = mod.FIELD_OF.get(check)
    if field and row["fields"].get(field) is not None:
        return " ; ".join(t for t in (row["fields"][field], row.get("labels")) if t)
    return " ; ".join(t for t in (*(str(v) for k, v in row["fields"].items() if k != "value"), row.get("labels")) if t)


def named(mod, row, field, check, g):
    """Whether the row names what the key names. A row that gives the value under the key's own
    field name passes a check that asks which field it is."""
    if check == "effect" and row["fields"].get("effect_size"):
        return mod.named(check, g["names"][check], row["fields"]["effect_size"])
    if mod.FIELD_OF.get(check, "") is None and field == g["field"] != "value":
        return True
    return mod.named(check, g["names"][check], text_for(mod, row, check))


def score_paper(mod, targets, rows):
    cells = []  # (row index, field, number)
    for ri, row in enumerate(rows):
        for field, num in mod.cells(row):
            cells.append((ri, field, num))
    written = [rows[ri].get("stage", "written") == "written" for ri, _, _ in cells]
    pairs = []
    for gi, g in enumerate(targets):
        for ci, (ri, field, num) in enumerate(cells):
            matched = (
                mod.match(field, num, g["number"], rows[ri]) if hasattr(mod, "match") else mod.same(num, g["number"])
            )
            if not matched:
                continue
            row = rows[ri]
            raw = row.get("raw") or ""
            rank = (
                written[ci]
                + sum(written[ci] and named(mod, row, field, c, g) for c in g["names"])
                + 0.5 * sum(mod.named(c, g["names"][c], raw) for c in g["names"])
                + 0.25 * (g.get("table") is not None and g["table"] == mod.table_no(row.get("context")))
                + 0.1 * (row.get("kind", "table") == "table")
                + 0.3 * (field != "value" and field == g["field"])
            )
            pairs.append((rank, gi, ci))
    pairs.sort(key=lambda p: (-p[0], p[1], p[2]))
    got, used = {}, set()
    for _, gi, ci in pairs:
        if gi not in got and ci not in used:
            got[gi] = ci
            used.add(ci)
    c = collections.Counter(gold=len(targets))
    detail = []
    for gi, g in enumerate(targets):
        hit = {"extracted": gi in got, "recorded": False, **{k: False for k in g["names"]}}
        if gi in got:
            ci = got[gi]
            row = rows[cells[ci][0]]
            hit["fate"] = row.get("fate")
            if written[ci]:
                hit["recorded"] = True
                for k in g["names"]:
                    hit[k] = bool(named(mod, row, cells[ci][1], k, g))
        hit["all"] = hit["recorded"] and all(hit[k] for k in g["names"])
        for k in ("extracted", "recorded", *mod.CHECKS, "all"):
            c[k] += bool(hit.get(k))
            c["in_files_" + k] += bool(hit.get(k)) and bool(g.get("in_files"))
        c["in_files"] += bool(g.get("in_files"))
        detail.append((g, hit))
    cited = {g.get("table") for g in targets} - {None}
    for ci, (ri, _field, num) in enumerate(cells):
        row = rows[ri]
        counted = row["fate"] == "written" if "fate" in row else written[ci]
        if not counted or num is None:
            continue
        c["written"] += 1
        c["written_matched"] += ci in used
        if mod.table_no(row.get("context")) in cited and row.get("kind", "table") == "table":
            c["written_cited"] += 1
            c["written_cited_matched"] += ci in used
    c["values"] = len(cells)
    return c, detail

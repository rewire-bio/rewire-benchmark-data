"""Turn a pipeline root's outputs for one set into prediction rows.

usage: adapt_pipeline.py <set name> <pipeline root> <predictions dir>
One row per extracted value, in extraction order, marked "written" when the records stage wrote a
result for it. Works for any set: the value goes in fields.value and the printed labels in "labels".
"""

import glob
import json
import pathlib
import sys


def load(root, stage, name):
    files = sorted(glob.glob(f"{root}/derived/{stage}/*/{name}-*.json"), key=lambda f: pathlib.Path(f).stat().st_mtime)
    for f in reversed(files):
        env = json.loads(pathlib.Path(f).read_text())
        if env["status"] == "ok":
            return env["payload"]
    return None


def rows(root, set_name, paper):
    name = f"{set_name}_{paper}"
    ext, rec = load(root, "extract", name), load(root, "records", name)
    if ext is None:
        return None
    fates = {f["pred_id"]: f for f in (rec or {}).get("fates", [])}
    records = {r["id"]: r for r in (rec or {}).get("records", [])}
    out = []
    for v in ext["records"]:
        fate = fates.get(v["pred_id"]) or {}
        res = records.get(fate.get("result") or "")
        row = {
            "table": "results",
            "fields": {"value": v["value"]},
            "stage": "extracted",
            "fate": fate.get("fate", "no records stage"),
            "raw": " ; ".join([*v.get("labels", []), v.get("metric") or "", v.get("dataset") or ""]),
            "context": v.get("context"),
            "kind": v["kind"],
            "caption": v.get("caption"),
        }
        if res:
            a = res["attributes"]
            loc = a.get("locator") or {}
            labels = " ; ".join([*(loc.get("row_labels") or []), *(loc.get("column_labels") or [])])
            ev = records.get(fate.get("evaluation") or "") or {}
            linked = [records.get(link["target_id"], {}).get("name", "") for link in ev.get("links", [])]
            row["stage"] = "written"
            row["fields"]["metric"] = " ; ".join(
                x for x in (a.get("metric") or "", a.get("metric_qualifier") or "", fate.get("metric_label") or "") if x
            )
            row["fields"]["test_dataset"] = " ; ".join(
                x for x in (a.get("metric_qualifier") or "", labels, ev.get("name", ""), *linked) if x
            )
            row["labels"] = ""
        out.append(row)
    return out


def main(argv=None):
    set_name, root, dest = (argv or sys.argv[1:])[:3]
    dest = pathlib.Path(dest, set_name)
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    found = glob.glob(f"{root}/derived/extract/*/{set_name}_*.json")
    for paper in sorted({pathlib.Path(f).name[len(set_name) + 1 :].rsplit("-", 1)[0] for f in found}):
        r = rows(root, set_name, paper)
        if r is not None:
            (dest / f"{paper}.jsonl").write_text("".join(json.dumps(x, ensure_ascii=False) + "\n" for x in r))
            n += 1
    print(n, "papers written to", dest)


if __name__ == "__main__":
    main()

"""Command-line form of the check_annotations and propose_groups tools, for agy sessions.

Copied into the sealed folder's tools/ with validate.py and equivalence.py, so agy runs the same
checks the Agent SDK sessions get as tools.

    python3 tools/check_cli.py check
    python3 tools/check_cli.py groups
"""
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import validate  # noqa: E402

d = HERE.parent
f = d / "annotations.jsonl"
if not f.is_file():
    print(json.dumps({"error": "annotations.jsonl does not exist yet"}))
    raise SystemExit(0)
pre = validate.Prepass(d / "grid")
r = validate.check(validate.load(f), pre)
if sys.argv[1:] == ["groups"]:
    groups = validate.propose_groups(r["expanded"], pre)
    out = [{"proposed_id": f"PG{i + 1:03d}", "members": [{"item_id": m.get("item_id"), "locator": m.get("locator"), "category": m.get("category"),
            "system_printed": (m.get("semantic") or {}).get("system_printed")} for m in g]} for i, g in enumerate(groups[:300])]
    print(json.dumps({"proposals": out, "total": len(groups), "note": "Members inside blocks need their own cell records to carry a group_id."})[:60000])
else:
    print(json.dumps({"problems": r["problems"][:60], "problem_count": len(r["problems"]), "counts": r["counts"]}))

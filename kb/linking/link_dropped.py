"""Were the links the record writer dropped false matches?

The writer names a value's system by the label the extractor gave it (`written_label`). Where the
link stage reached its record through another label of the same value (`link_label`), the writer
drops the link. Each dropped link is put in one of three classes by asking what the written label
alone names in the catalogue:

    same    the written label names the same record: the link was right and is lost
    other   the written label names a different record: the link was a false match
    none    the written label names no record: the link rests on the other label only (often a
            group heading or the table's subject), so it is unconfirmed

    python kb/linking/link_dropped.py dropped-links-dev.jsonl [--show 15]
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from link_catalogue import Catalogue  # noqa: E402
from link_match import candidates  # noqa: E402
from link_store import Store  # noqa: E402

CLASSES = ("same", "other", "none")


def judge(rows: list[dict], catalogue: Catalogue, store: Store) -> dict:
    counts: Counter = Counter()
    examples: dict[str, list[dict]] = {c: [] for c in CLASSES}
    for row in rows:
        paper = store.paper_of.get(row.get("source_id"), row.get("source_id"))
        item = {"labels": [row.get("written_label") or ""], "locator": "", "paper": paper, "paper_title": ""}
        found = [entity for rank, entity, _ in candidates(item, catalogue, "system") if rank[0] >= 1][:1]
        linked = store.system(store.records.get(row.get("system"))) or row.get("system")
        kind = "none" if not found else "same" if found[0] == linked else "other"
        counts[kind] += 1
        examples[kind].append({
            "written_label": row.get("written_label"), "link_label": row.get("link_label"),
            "linked": (store.records.get(linked) or {}).get("name"),
            "written_names": (store.records.get(found[0]) or {}).get("name") if found else None,
        })
    return {"links": len(rows), **{c: counts[c] for c in CLASSES}, "examples": examples}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("file", type=Path)
    ap.add_argument("--show", type=int, default=15)
    args = ap.parse_args(argv)
    rows = [json.loads(line) for line in args.file.read_text().splitlines() if line.strip()]
    store = Store()
    report = judge(rows, Catalogue(store, store.reach()), store)
    print("DROPPED " + json.dumps({k: v for k, v in report.items() if k != "examples"}, sort_keys=True))
    for kind in CLASSES:
        seen: Counter = Counter(json.dumps(e, sort_keys=True) for e in report["examples"][kind])
        for text, n in seen.most_common(args.show):
            print(f"{kind} x{n} {text}")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

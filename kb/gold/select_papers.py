#!/usr/bin/env python3
"""Select the gold papers by rule (gold brief, "Paper selection"). No hand picks.

Reads kb/benchmark/papers.jsonl, the source records, the archive index and the per-paper source
folders (built by the frozen build_source_folders.py, the same folders the arms receive). Writes
kb/gold/selection.json with the rules, every ordered candidate list, every skip and its reason,
the picks with their cohort and file manifest, and the open share per stratum and per publisher.

Sets:
- dev_selection: up to 12 eligible cohort v2 dev papers; the method is chosen on these and on
  dev_gold.
- dev_gold: open clean held-back papers in the spreadsheet and html strata (up to 3 and 2, first in
  hash order), moved to their own split before any arm runs on them.
- seen_in_development: up to 2 eligible v1 dev spreadsheet papers and every eligible v1 dev html
  paper, by hash order; reported in its own column, never used to choose.
- heldback: 12 from the clean held-back papers (not seen_in_development, not dev_gold).

Usage:
    python kb/gold/select_papers.py --sources-dir <folders> --ids <folders-ids.json> [--write]
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.path.insert(0, str(REPO / "kb" / "benchmark"))
sys.path.insert(0, str(REPO / "kb"))
from common import PAPERS_PATH, StoreSnapshot, load_archive_index  # noqa: E402

OPEN_PREFIXES = ("creativecommons.org/licenses/by/", "creativecommons.org/licenses/by-sa/",
                 "creativecommons.org/publicdomain/zero/")
# Free-text licence values found on benchmark source records, mapped to a licence URL. Any value
# not listed, and any value containing "nc" or "nd" as a licence element, fails.
FREE_TEXT = {
    "CC-BY-4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC BY 4.0": "https://creativecommons.org/licenses/by/4.0/",
    "CC BY 4.0 (article licence; the workbook carries no separate licence)": "https://creativecommons.org/licenses/by/4.0/",
    "CC-BY-SA-4.0": "https://creativecommons.org/licenses/by-sa/4.0/",
    "CC BY-SA 4.0": "https://creativecommons.org/licenses/by-sa/4.0/",
    "CC0-1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
    "CC0 1.0": "https://creativecommons.org/publicdomain/zero/1.0/",
}
SEATS = {"dev_selection": 12, "heldback": 12}
DEV_GOLD_CAPS = {"spreadsheet_or_csv": 3, "html": 2}
SEEN_SHEET_CAP = 2


def stratum(p: dict) -> str:
    return "html" if p["stratum"] == "html_403" else p["stratum"]


def doi_hash(p: dict) -> str:
    return hashlib.sha256(p["doi"].lower().encode()).hexdigest()


def licence_url(value: str | None) -> str | None:
    if not value:
        return None
    return FREE_TEXT.get(value.strip(), value.strip())


def licence_open(value: str | None) -> tuple[bool, str]:
    url = licence_url(value)
    if not url:
        return False, "no licence stated"
    low = url.lower()
    for token in ("-nc", "-nd", "/by-nc", "/by-nd", " nc", " nd"):
        if token in low:
            return False, f"non-commercial or no-derivatives: {value}"
    bare = low.split("://", 1)[-1].removeprefix("www.")
    if bare.startswith(OPEN_PREFIXES):
        return True, url
    return False, f"not an open licence URL: {value}"


def companions(snapshot: StoreSnapshot, sid: str) -> list[str]:
    linked: dict[str, set[str]] = collections.defaultdict(set)
    for other, src in snapshot.sources_by_id.items():
        for link in src.get("links") or []:
            if link.get("relation") == "companion_of":
                linked[link["target_id"]].add(other)
                linked[other].add(link["target_id"])
    return sorted(snapshot.study_companion_sources({sid}) | linked.get(sid, set()))


def manifest_check(p: dict, snapshot, by_source, folders: Path, ids: dict) -> tuple[bool, str, list[dict]]:
    """Every object the arms' folder is built from must be readable here and openly licensed."""
    folder = next((f for f, s in ids.items() if s == p["source_id"]), None)
    if not folder or not (folders / folder / "manifest.json").exists():
        return False, "no source folder", []
    man = json.loads((folders / folder / "manifest.json").read_text())
    if man.get("archived_but_unavailable"):
        return False, f"{len(man['archived_but_unavailable'])} archived objects not readable on this machine", []
    holder = {}
    for s in companions(snapshot, p["source_id"]):
        for o in by_source.get(s, []):
            holder.setdefault(o["sha256"], s)
    files = []
    for f in man["files"]:
        src = holder.get(f["sha256"])
        if src is None:
            return False, f"file {f['path']} has no source record", []
        ok, why = licence_open(snapshot.sources_by_id[src]["attributes"].get("licence"))
        if not ok:
            return False, f"file {f['path']}: {why}", []
        files.append({"path": f["path"], "sha256": f["sha256"], "media_type": f.get("media_type"),
                      "role": f.get("role"), "licence_url": why, "licence_source": "attributes.licence",
                      "members": f.get("members")})
    return True, "ok", files


def largest_remainder(pool: dict[str, int], seats: int) -> tuple[dict[str, int], dict[str, float]]:
    total = sum(pool.values())
    quotas = {k: seats * v / total for k, v in pool.items()}
    alloc = {k: int(q) for k, q in quotas.items()}
    rema = {k: quotas[k] - alloc[k] for k in pool}
    for k in sorted(pool, key=lambda k: (-rema[k], k))[: seats - sum(alloc.values())]:
        alloc[k] += 1
    return alloc, rema


def allocate(name: str, pool: list[dict], eligible: dict[str, dict], seats: int, log: list) -> list[dict]:
    by_s = collections.defaultdict(list)
    for p in pool:
        by_s[stratum(p)].append(p)
    alloc, rema = largest_remainder({k: len(v) for k, v in by_s.items()}, seats)
    picks: dict[str, list] = {k: [] for k in by_s}
    for k in by_s:
        for p in sorted(by_s[k], key=doi_hash):
            if len(picks[k]) >= alloc[k]:
                break
            if p["source_id"] in eligible:
                picks[k].append(p)
    short = sum(alloc[k] - len(picks[k]) for k in by_s)
    while short:
        movable = [k for k in sorted(by_s, key=lambda k: (-rema[k], k))
                   if any(p["source_id"] in eligible and p not in picks[k] for p in by_s[k])]
        if not movable:
            log.append({"set": name, "event": f"{short} seats unfilled: no stratum has another eligible paper"})
            break
        k = movable[0]
        nxt = next(p for p in sorted(by_s[k], key=doi_hash) if p["source_id"] in eligible and p not in picks[k])
        picks[k].append(nxt)
        log.append({"set": name, "event": f"seat moved to {k} (remainder {rema[k]:.3f}); took {nxt['doi']}"})
        short -= 1
    return [{"stratum": k, "seats": alloc[k], "remainder": round(rema[k], 4), "pool": len(by_s[k])} for k in sorted(by_s)], \
        [p for k in sorted(picks) for p in picks[k]]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--papers", type=Path, default=PAPERS_PATH)
    ap.add_argument("--sources-dir", type=Path, required=True)
    ap.add_argument("--ids", type=Path, required=True)
    ap.add_argument("--out", type=Path, default=HERE / "selection.json")
    ap.add_argument("--write", action="store_true")
    args = ap.parse_args()
    papers = [json.loads(x) for x in args.papers.read_text().splitlines() if x.strip()]
    snapshot = StoreSnapshot.load(REPO)
    _, by_source = load_archive_index(REPO)
    ids = json.loads(args.ids.read_text())

    candidates, eligible, skips = [], {}, []
    for p in sorted(papers, key=doi_hash):
        lic_ok, lic = licence_open(snapshot.sources_by_id.get(p["source_id"], {}).get("attributes", {}).get("licence"))
        man_ok, why, files = manifest_check(p, snapshot, by_source, args.sources_dir, ids)
        row = {"doi": p["doi"], "source_id": p["source_id"], "split": p["split"], "cohort": p.get("cohort"),
               "stratum": stratum(p), "seen_in_development": bool(p.get("seen_in_development")),
               "doi_sha256": doi_hash(p), "licence": lic if lic_ok else None}
        candidates.append(row)
        if not lic_ok:
            skips.append({**row, "reason": f"licence: {lic}"})
        elif not man_ok:
            skips.append({**row, "reason": f"manifest: {why}"})
        else:
            eligible[p["source_id"]] = {**row, "files": files}

    log: list = []
    dev_v2 = [p for p in papers if p["split"] == "dev" and p.get("cohort") == "v2"]
    alloc_dev, dev_sel = allocate("dev_selection", dev_v2, eligible, SEATS["dev_selection"], log)

    clean_test = [p for p in papers if p["split"] in ("test", "dev-gold") and not p.get("seen_in_development")]
    dev_gold = []
    for s, cap in DEV_GOLD_CAPS.items():
        dev_gold += [p for p in sorted(clean_test, key=doi_hash) if stratum(p) == s and p["source_id"] in eligible][:cap]
    dg_ids = {p["source_id"] for p in dev_gold}

    dev_v1 = [p for p in papers if p["split"] == "dev" and p.get("cohort") == "v1"]
    seen = [p for p in sorted(dev_v1, key=doi_hash) if stratum(p) == "spreadsheet_or_csv" and p["source_id"] in eligible][:SEEN_SHEET_CAP]
    seen += [p for p in sorted(dev_v1, key=doi_hash) if stratum(p) == "html" and p["source_id"] in eligible]

    held_pool = [p for p in clean_test if p["source_id"] not in dg_ids]
    alloc_held, held = allocate("heldback", held_pool, eligible, SEATS["heldback"], log)

    def pick(p, set_name):
        e = eligible[p["source_id"]]
        return {**{k: e[k] for k in ("doi", "source_id", "split", "cohort", "stratum", "licence")}, "set": set_name, "files": e["files"]}

    def share(pool):
        out = collections.defaultdict(lambda: [0, 0])
        for p in pool:
            out[stratum(p)][1] += 1
            out[stratum(p)][0] += p["source_id"] in eligible
        return {k: {"open": v[0], "of": v[1]} for k, v in sorted(out.items())}

    def publisher_share(pool):
        out = collections.defaultdict(lambda: [0, 0])
        for p in pool:
            pre = p["doi"].split("/", 1)[0]
            out[pre][1] += 1
            out[pre][0] += p["source_id"] in eligible
        return {k: {"open": v[0], "of": v[1]} for k, v in sorted(out.items())}

    selection = {
        "rules": {
            "licence": "open if the record's licence URL, after the free-text table, starts with one of "
                       f"{list(OPEN_PREFIXES)} (any version, http or https); nc or nd fails; arXiv perpetual fails",
            "free_text_table": FREE_TEXT,
            "manifest": "every object of the paper's source folder (frozen build_source_folders.py) is readable on this machine and its source record passes the licence test",
            "order": "sha256 of the lowercase DOI, ascending",
            "allocation": "largest remainder over the full pool of the set (html_403 folded into html); an exhausted stratum's seat goes to the stratum with the next-largest remainder that still has eligible papers",
            "seats": SEATS, "dev_gold_caps": DEV_GOLD_CAPS, "seen_in_development_sheet_cap": SEEN_SHEET_CAP,
        },
        "papers_sha256": hashlib.sha256(args.papers.read_bytes()).hexdigest(),
        "candidates": candidates,
        "skips": skips,
        "allocation": {"dev_selection": alloc_dev, "heldback": alloc_held},
        "allocation_log": log,
        "open_share": {"dev": share([p for p in papers if p["split"] == "dev"]),
                       "dev_v2": share(dev_v2), "heldback_clean": share(clean_test)},
        "open_share_by_publisher_prefix": {"dev": publisher_share([p for p in papers if p["split"] == "dev"]),
                                           "heldback_clean": publisher_share(clean_test)},
        "picks": {"dev_selection": [pick(p, "dev_selection") for p in dev_sel],
                  "dev_gold": [pick(p, "dev_gold") for p in dev_gold],
                  "seen_in_development": [pick(p, "seen_in_development") for p in seen],
                  "heldback": [{k: v for k, v in pick(p, "heldback").items() if k != "files"} for p in held]},
    }
    summary = {k: [f"{x['stratum']}:{x['doi']}" for x in v] for k, v in selection["picks"].items()}
    print(json.dumps({"allocation": selection["allocation"], "log": log, "picks": summary,
                      "open_share": selection["open_share"]}, indent=1))
    if args.write:
        args.out.write_text(json.dumps(selection, indent=1, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

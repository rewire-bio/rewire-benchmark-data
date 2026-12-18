"""Scores a matcher on the linking benchmark.

For each slot and paper:
  found      of mentions whose record exists outside the paper, the share linked to that record
  wrong      of those, the share linked to a different record
  related    the part of "wrong" where the record chosen is another version of the right one
             (family and checkpoint, or one name beginning with the other)
  duplicate  of those, the share left unlinked (a second record would be made)
  merged     of mentions whose record exists only through this paper, the share linked to some
             other record (two different things merged into one)
The figure reported is the mean over papers, with a 95% interval from resampling papers.
"merged" is trusted for systems only: the store seldom links one benchmark or dataset across
papers, so a link the store lacks may be right.

    python3 kb/linking/link_score.py --matcher phrase --set dev
    python3 kb/linking/link_score.py --matcher phrase --set test --record "note"   # appends to ledger.jsonl
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import sys
from collections import defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import link_benchmark as benchmark  # noqa: E402
from link_catalogue import Catalogue  # noqa: E402
from link_match import MATCHERS  # noqa: E402
from link_store import SLOTS, Store  # noqa: E402

HERE = Path(__file__).resolve().parent
LEDGER = HERE / "ledger.jsonl"
MEASURES = ("found", "wrong", "related", "duplicate", "merged")


def outcome(status: str, truth: str | None, predicted: str | None) -> str | None:
    if status == "existing":
        return "found" if predicted == truth else ("duplicate" if predicted is None else "wrong")
    if status == "new":
        return "merged" if predicted is not None else "kept_new"
    return None


def per_paper(items: list[dict], predictions: dict[str, dict], related=None) -> dict[str, dict[str, dict[str, float]]]:
    """slot -> paper -> measure -> share. `related(a, b)` says two records are versions of one thing."""
    counts: dict = {s: defaultdict(lambda: defaultdict(int)) for s in SLOTS}
    for item in items:
        for slot in SLOTS:
            result = outcome(item["status"][slot], item["truth"][slot], predictions[item["id"]].get(slot))
            if result:
                counts[slot][item["paper"]][result] += 1
            if result == "wrong" and related and related(item["truth"][slot], predictions[item["id"]][slot]):
                counts[slot][item["paper"]]["related"] += 1
    out: dict = {s: {} for s in SLOTS}
    for slot in SLOTS:
        for paper, c in counts[slot].items():
            existing = c["found"] + c["wrong"] + c["duplicate"]
            new = c["merged"] + c["kept_new"]
            row = {m: c[m] / existing for m in ("found", "wrong", "related", "duplicate")} if existing else {}
            if new:
                row["merged"] = c["merged"] / new
            out[slot][paper] = row
    return out


def interval(values: list[float], rng: random.Random, rounds: int = 2000) -> tuple[float, float, float]:
    if not values:
        return (float("nan"),) * 3
    means = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(rounds))
    return sum(values) / len(values), means[int(0.025 * rounds)], means[int(0.975 * rounds) - 1]


def summarise(papers: dict[str, dict[str, dict[str, float]]], seed: int = 0) -> dict:
    out = {}
    for slot in SLOTS:
        out[slot] = {}
        for measure in MEASURES:
            values = [row[measure] for _, row in sorted(papers[slot].items()) if measure in row]
            mean, low, high = interval(values, random.Random(seed))
            out[slot][measure] = {"mean": round(mean, 4), "low": round(low, 4), "high": round(high, 4), "papers": len(values)}
    return out


def run(matcher: str, items: list[dict], catalogue: Catalogue, related=None) -> dict:
    fn = MATCHERS[matcher]
    predictions = {i["id"]: fn({k: v for k, v in i.items() if k not in ("truth", "status")}, catalogue) for i in items}
    return summarise(per_paper(items, predictions, related))


def code_version() -> str:
    h = hashlib.sha256()
    for name in ("link_match.py", "link_catalogue.py", "link_store.py"):
        h.update((HERE / name).read_bytes())
    return h.hexdigest()[:12]


def table(summary: dict) -> str:
    lines = []
    for slot in SLOTS:
        cells = [f"{m} {v['mean']:.3f} [{v['low']:.3f}, {v['high']:.3f}] n={v['papers']}" for m, v in summary[slot].items()]
        lines.append(f"{slot:<10}" + "  ".join(cells))
    return "\n".join(lines)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--matcher", choices=sorted(MATCHERS), required=True)
    ap.add_argument("--set", choices=("dev", "test", "gold"), default="dev")
    ap.add_argument("--record", metavar="NOTE", help="append the score to ledger.jsonl with this note")
    args = ap.parse_args(argv)
    store = Store()
    summary = run(args.matcher, benchmark.load(args.set), Catalogue(store, store.reach()), store.related)
    print(table(summary))
    if args.record:
        manifest = json.loads((benchmark.OUT / "manifest.json").read_text())[args.set]
        entry = {"matcher": args.matcher, "code": code_version(), "set": args.set, "set_sha256": manifest["sha256"],
                 "note": args.record, "summary": summary}
        with LEDGER.open("a") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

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
    python3 kb/linking/link_score.py --matcher model --set dev --papers 80 --cap-usd 5

The "model" matcher (link_model.py) makes paid calls up to --cap-usd; answers are cached, so a
rerun of the same questions is free. --papers N takes the first N papers in a fixed order.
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


def blind(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in ("truth", "status")}


def predict(matcher: str, items: list[dict], catalogue: Catalogue, store=None, session=None) -> dict[str, dict]:
    if matcher == "model":
        import link_model
        return link_model.match_all([blind(i) for i in items], catalogue, store.records, session)
    if matcher == "ceiling":
        return ceiling(items, catalogue)
    return {i["id"]: MATCHERS[matcher](blind(i), catalogue) for i in items}


def ceiling(items: list[dict], catalogue: Catalogue) -> dict[str, dict]:
    """What a reader that never erred would score on the candidates the model step is shown: the
    true system when it is among them, otherwise a new record. It reads the answer key, so it is a
    bound on the model step and a measure of the candidate search, never a matcher to use."""
    import link_model
    by_paper = defaultdict(list)
    for item in items:
        by_paper[item["paper"]].append(item)
    out = {}
    for group in by_paper.values():
        shown = link_model.offered([blind(i) for i in group], catalogue)
        for item in group:
            truth = item["truth"]["system"]
            out[item["id"]] = {**MATCHERS["ranked"](blind(item), catalogue),
                               "system": truth if truth in {e for e, _, _ in shown[item["id"]]} else None}
    return out


def run(matcher: str, items: list[dict], catalogue: Catalogue, related=None) -> dict:
    return summarise(per_paper(items, predict(matcher, items, catalogue), related))


def first_papers(items: list[dict], count: int | None) -> list[dict]:
    """The items of the first `count` papers, in the fixed order of the hash of the paper id."""
    if not count:
        return items
    order = sorted({i["paper"] for i in items}, key=lambda p: hashlib.sha256(p.encode()).hexdigest())
    keep = set(order[:count])
    return [i for i in items if i["paper"] in keep]


def errors(items: list[dict], predictions: dict[str, dict], records: dict, slot: str, limit: int) -> list[str]:
    """One line per kind of mistake, most frequent first, for reading by hand."""
    seen: dict[tuple, int] = defaultdict(int)
    name = lambda e: records[e]["name"] if e in records else "(none)"  # noqa: E731
    for item in items:
        predicted = predictions[item["id"]].get(slot)
        result = outcome(item["status"][slot], item["truth"][slot], predicted)
        if result in ("wrong", "duplicate", "merged"):
            shown = " | ".join(item["labels"])[:90] if item["labels"] else item["locator"][:90]
            seen[(result, item["paper"][:40], shown, name(item["truth"][slot]), name(predicted))] += 1
    rows = sorted(seen.items(), key=lambda kv: (-kv[1], kv[0]))
    picked = [r for kind in ("wrong", "merged", "duplicate") for r in [x for x in rows if x[0][0] == kind][:limit]]
    return [f"{k[0]:<9} {k[2]!r} truth={k[3]!r} predicted={k[4]!r} paper={k[1]}" for k, _ in picked]


def code_version() -> str:
    h = hashlib.sha256()
    for name in ("link_match.py", "link_catalogue.py", "link_store.py", "link_model.py", "prompts/pick_system.md"):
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
    ap.add_argument("--matcher", choices=sorted(MATCHERS) + ["model", "ceiling"], required=True)
    ap.add_argument("--papers", type=int, help="score only the first N papers of the set")
    ap.add_argument("--cap-usd", type=float, default=0.0, help="hard stop for paid calls of the model matcher")
    ap.add_argument("--cache", type=Path, default=HERE / ".cache")
    ap.add_argument("--show-errors", type=int, default=0, metavar="N", help="print up to N mistakes of each kind")
    ap.add_argument("--set", choices=("dev", "test", "gold"), default="dev")
    ap.add_argument("--items", type=Path, help="score this items file (link_items.py) instead of a committed set")
    ap.add_argument("--record", metavar="NOTE", help="append the score to ledger.jsonl with this note")
    args = ap.parse_args(argv)
    store = Store()
    loaded = benchmark.load(args.items.name.removesuffix(".jsonl.gz"), args.items.parent) if args.items else benchmark.load(args.set)
    if args.items:
        loaded = [i for i in loaded if i["split"] == args.set] if args.set != "gold" else loaded
    items = first_papers(loaded, args.papers)
    catalogue = Catalogue(store, store.reach())
    session = None
    if args.matcher == "model":
        import link_model
        session = link_model.llm.Session(args.cache, args.cap_usd, fallback=link_model.llm.FALLBACK)
    try:
        predictions = predict(args.matcher, items, catalogue, store, session)
    finally:
        if session:
            print(f"spend: paid ${session.spent:.2f} this run, answers worth ${session.answers_cost:.2f}, calls {session.calls}")
    asked = len({i["paper"] for i in items})
    items = [i for i in items if i["id"] in predictions]  # a model run stopped at its cap answers only some papers
    summary = summarise(per_paper(items, predictions, store.related))
    print(table(summary))
    if args.show_errors:
        print("\n".join(errors(items, predictions, store.records, "system", args.show_errors)))
    if args.record:
        digest = (hashlib.sha256(args.items.read_bytes()).hexdigest() if args.items
                  else json.loads((benchmark.OUT / "manifest.json").read_text())[args.set]["sha256"])
        entry = {"matcher": args.matcher, "code": code_version(), "set": ("v2-" if args.items else "") + args.set, "set_sha256": digest,
                 "note": args.record, "summary": summary, "papers": len({i["paper"] for i in items}), "papers_asked": asked}
        if session:
            entry.update(cost_usd=round(session.answers_cost, 4), calls=session.calls)
        print("LEDGER " + json.dumps(entry, sort_keys=True))
        with LEDGER.open("a") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

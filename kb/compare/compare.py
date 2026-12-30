#!/usr/bin/env python3
"""Stage 5 eval: does a rebuilt record store still support what the current one serves?

Use-case pages, boards and discrepancy rules read results through their evaluation. A reviewed
relevance judgement pins the evaluations it rests on and their results, and a release refuses to
drop a judgement it served (docs/use-cases.md). So before a rebuilt store replaces the current
one, this compares the two and reports, per paper and in total:

    pinned     every result on an evaluation a reviewed judgement pins: reproduced (same evaluation
               id, metric, qualifier and printed value), moved (the paper's rebuilt results hold
               the same value for the same system under another evaluation id, so the pin can be
               moved there; `repin` lists old evaluation -> new evaluation), changed (same
               evaluation and metric, another value) or missing
    ready      share of the rebuilt store's results that a comparison can use: metric, a known
               direction, unit, a system that resolves to a model, method, pipeline or service,
               assessment and data links, and an origin on the evaluation

    python kb/compare/compare.py --new <root of rebuilt store> [--old <root>] [--json out.json]

Compared with itself the current store reproduces every pinned result; `ready` is then the bar
the rebuild has to reach. A stage function for the pipeline: compare(old_root, new_root) -> dict.
"""
from __future__ import annotations

import argparse
import copy
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(HERE.parent / "linking"))
from link_benchmark import system_names  # noqa: E402
from link_items import sources_of  # noqa: E402
from link_store import Store, read_jsonl  # noqa: E402

REVIEWED = {"source_checked", "reproduced"}
READY_FIELDS = ("metric", "direction", "unit", "system", "assessment", "data", "origin")
# Measures with no direction by design (data/vocab/metric.ttl): never comparable, so not counted as lacking one.
BY_DESIGN = ("source-defined-measure", "count")


def pinned_evaluations(root: Path) -> set[str]:
    """Evaluations that a reviewed relevance judgement lists as reviewed."""
    out: set[str] = set()
    for rec in read_jsonl((root / "data/evidence/claims").glob("*.jsonl")):
        attrs = rec.get("attributes") or {}
        if (rec.get("kind") == "claim" and rec.get("status") in REVIEWED
                and str(attrs.get("field", "")).startswith("links:assessed_by:")):
            out.update(attrs.get("reviewed_evaluations") or [])
    return out


def evaluation_of(result: dict) -> str | None:
    return next((x["target_id"] for x in result.get("links", []) if x["relation"] == "evaluation"), None)


def key(result: dict) -> tuple:
    a = result.get("attributes") or {}
    return evaluation_of(result), a.get("metric"), a.get("metric_qualifier")


def same_value(a: str | None, b: str | None) -> bool:
    """Printed values that are the same number: equal text, or equal once read as numbers."""
    if a is None or b is None:
        return False
    if a.strip() == b.strip():
        return True
    try:
        return float(a.replace(",", "").rstrip("%")) == float(b.replace(",", "").rstrip("%")) and a.strip().endswith("%") == b.strip().endswith("%")
    except ValueError:
        return False


def system_of(store: Store, result: dict) -> str | None:
    evaluation = store.records.get(evaluation_of(result) or "")
    return store.system(store.link(evaluation, "system")) if evaluation else None


def names_of(store: Store, result: dict) -> set[str]:
    """Every name the system of a result goes by (its configuration, the record above it, aliases)."""
    evaluation = store.records.get(evaluation_of(result) or "")
    return system_names(store, store.link(evaluation, "system") if evaluation else None)


def same_name(a: set[str], b: set[str]) -> bool:
    return any(x in y or y in x for x in a for y in b)


TIE = ""  # a value found under several new evaluations with nothing to choose between them
STATES = ("reproduced", "moved", "changed", "missing")


def pinned(old: Store, new: Store, pins: set[str]) -> dict:
    """Each pinned result of the old store, looked up in the new one.

    reproduced  same evaluation id, metric and qualifier, same printed value: the pin holds as it is
    moved       not under its old evaluation id, but the same paper's rebuilt results hold the same
                printed value for the same system, or for a system of the same name, under another
                evaluation: the value is there and the pin can be moved to that evaluation (`repin`)
    changed     same evaluation id and metric, another value
    missing     none of these

    `repin` maps an old pinned evaluation to the one new evaluation that all of its results moved to.
    `moved_to` lists, for each old pinned evaluation, the new results its moved results were found as.
    Where a value is found under several new evaluations, the one that holds most of the old
    evaluation's results is taken, counting results found with their metric before those found by
    their number alone. A pin does not move where that choice is a tie, where a number found
    alone lies away from the results found with their metric (it is then left out), or where
    it was found by numbers alone and another pinned evaluation leads to the same new one.
    """
    have: dict[tuple, set[str]] = defaultdict(set)
    by_content: dict[tuple, list[dict]] = defaultdict(list)
    by_paper: dict[str | None, list[dict]] = defaultdict(list)
    for r in new.results:
        have[key(r)].add((r.get("attributes") or {}).get("printed_value"))
        by_content[(new.paper(r), system_of(new, r))].append(r)
        by_paper[new.paper(r)].append(r)
    total: Counter = Counter()
    papers: dict[str, Counter] = defaultdict(Counter)
    went: dict[str, list[str | None]] = defaultdict(list)
    candidates: dict[str, list] = defaultdict(list)
    moved_to: dict[str, list[str]] = defaultdict(list)
    unsure: set[str] = set()  # pinned evaluations none of whose results was found with its metric
    by_number: set[str] = set()  # rebuilt results an old one was matched to on its number alone
    for r in old.results:
        if evaluation_of(r) not in pins or r.get("status") not in REVIEWED:
            continue
        value = (r.get("attributes") or {}).get("printed_value")
        values = have.get(key(r))
        if values and value in values:
            state, target = "reproduced", evaluation_of(r)
        else:
            system = system_of(old, r)
            metric = (r.get("attributes") or {}).get("metric")
            found = [n for n in by_content.get((old.paper(r), system), []) if system
                     and same_value(value, (n.get("attributes") or {}).get("printed_value"))]
            if not found and system:
                # A rebuild gives a paper's own systems new records: the same value under a
                # system of the same name is the same result.
                names = names_of(old, r)
                found = [n for n in by_paper.get(old.paper(r), []) if same_value(value, (n.get("attributes") or {}).get("printed_value"))
                         and same_name(names, names_of(new, n))]
            found.sort(key=lambda n: ((n.get("attributes") or {}).get("metric") != metric, n["id"]))  # same metric first
            # The same number under another metric shows the value is there, and little more: a
            # bare 0 or 1 is printed all over a paper. Such a match weighs less than one on the metric too.
            by_number.update(n["id"] for n in found if (n.get("attributes") or {}).get("metric") != metric)
            state = "moved" if found else "changed" if values else "missing"
            target = found or None
        candidates[evaluation_of(r)].append(target)
        total[state] += 1
        papers[old.paper(r) or "unknown"][state] += 1
    for e, targets in candidates.items():
        # A number the paper prints twice is found under two rebuilt evaluations. The results of
        # one old evaluation belong together, so each takes the candidate under the evaluation
        # that most of them can be found under (the first found, where that says nothing).
        found = [t for t in targets if isinstance(t, list)]
        votes: dict[str, list[int]] = defaultdict(lambda: [0, 0])  # per evaluation: found with the metric, by number alone
        for t in found:
            for x in dict.fromkeys(evaluation_of(n) for n in t if n["id"] not in by_number):
                votes[x][0] += 1
            for x in dict.fromkeys(evaluation_of(n) for n in t):
                votes[x][1] += 1
        with_metric = any(n["id"] not in by_number for t in found for n in t)
        for t in targets:
            if isinstance(t, list):
                best = max(tuple(votes[evaluation_of(n)]) for n in t)
                among = list(dict.fromkeys(evaluation_of(n) for n in t if tuple(votes[evaluation_of(n)]) == best))
                chosen = next(n for n in t if evaluation_of(n) == among[0])  # the first of the best, in the order found
                if with_metric and all(n["id"] in by_number for n in t) and best[0] == 0:
                    continue  # a bare number found away from where the results with their metric are: says nothing
                if len(among) == 1:
                    moved_to[e].append(chosen["id"])
                    t = evaluation_of(chosen)
                else:
                    t = TIE
            went[e].append(t)
        if not with_metric:
            unsure.add(e)
    repin = {e: targets[0] for e, targets in sorted(went.items())
             if targets and targets[0] and targets[0] not in (e, TIE) and len(set(targets)) == 1}
    # A rebuilt evaluation can hold what the store keeps as two (it does not divide by variant type,
    # say), and both pins then move to it. But where pins found by their numbers alone lead to one
    # evaluation that another pin also leads to, the numbers are the kind printed everywhere: those stay.
    taken = Counter(repin.values())
    repin = {e: target for e, target in repin.items() if taken[target] == 1 or e not in unsure}
    return {"evaluations": len(pins), "results": sum(total.values()), **{s: total[s] for s in STATES},
            "papers": {p: dict(c) for p, c in sorted(papers.items())}, "repin": repin, "moved_to": dict(sorted(moved_to.items()))}


def ready(store: Store, results: list[dict] | None = None) -> dict:
    """Share of comparable results a comparison can use, and what the others lack.

    A result whose measure has no direction by design (BY_DESIGN: a count, or a measure only its
    source defines) can never be compared; it is counted as `not_comparable` and left out of the
    share. `share_of_all` is the share over every result.
    """
    lacks: Counter = Counter()
    n = usable = apart = 0
    for r in store.results if results is None else results:
        n += 1
        a = r.get("attributes") or {}
        by_design = a.get("metric") in BY_DESIGN and a.get("metric_direction") not in ("higher", "lower")
        evaluation = store.records.get(evaluation_of(r) or "")
        system = store.system(store.link(evaluation, "system")) if evaluation else None
        checks = {
            "metric": bool(a.get("metric")),
            "direction": a.get("metric_direction") in ("higher", "lower"),
            "unit": bool(a.get("unit")),
            "system": bool(system),
            "assessment": bool(evaluation and store.link(evaluation, "assessment")),
            "data": bool(evaluation and store.link(evaluation, "data")),
            "origin": bool(evaluation and (evaluation.get("attributes") or {}).get("origin") not in (None, "unreported")),
        }
        missing = [f for f in READY_FIELDS if not checks[f] and not (by_design and f == "direction")]
        lacks.update(missing)
        if by_design:
            apart += 1
            continue
        usable += not missing
    comparable = n - apart
    return {"results": n, "comparable": comparable, "not_comparable": apart, "ready": usable,
            "share": round(usable / comparable, 4) if comparable else None,
            "share_of_all": round(usable / n, 4) if n else None,
            "lacking": {f: lacks[f] for f in READY_FIELDS}}


def compare_paper(work_id: str, records: list[dict], old: Store | None = None, pins: set[str] | None = None) -> dict:
    """One paper's rebuilt records against what the current store pins for that paper.

    `records` are the records written for the paper, of any kind. Links from them to records
    that are not among them are followed into the current store.
    """
    old = old or Store(ROOT)
    pins = pinned_evaluations(ROOT) if pins is None else pins
    papers = {old.paper_of.get(s, s) for s in sources_of(old, work_id)}
    view = copy.copy(old)
    view.records = {**old.records, **{r["id"]: r for r in records if r.get("kind") != "result"}}
    view.results = [r for r in records if r.get("kind") == "result"]
    mine = copy.copy(old)
    mine.results = [r for r in old.results if old.paper(r) in papers]
    p = pinned(mine, view, pins)
    r = ready(view)
    return {"work_id": work_id, "pinned": {k: p[k] for k in STATES}, "repin": p["repin"], "moved_to": p["moved_to"],
            "comparison_ready": r["share"], "results": r["results"], "not_comparable": r["not_comparable"],
            "lacking": r["lacking"]}


def compare(old_root: Path, new_root: Path) -> dict:
    old = Store(old_root)
    new = old if new_root.resolve() == old_root.resolve() else Store(new_root)
    return {"pinned": pinned(old, new, pinned_evaluations(old_root)), "ready_old": ready(old), "ready_new": ready(new)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--old", type=Path, default=ROOT)
    ap.add_argument("--new", type=Path, default=ROOT)
    ap.add_argument("--json", type=Path)
    args = ap.parse_args()
    report = compare(args.old, args.new)
    if args.json:
        args.json.write_text(json.dumps(report, indent=1, sort_keys=True))
    p = report["pinned"]
    print(f"pinned: {p['evaluations']} evaluations, {p['results']} results: "
          f"{p['reproduced']} reproduced, {p['moved']} moved ({len(p['repin'])} evaluations to repin), "
          f"{p['changed']} changed, {p['missing']} missing")
    for name in ("ready_old", "ready_new"):
        r = report[name]
        print(f"{name}: {r['ready']} of {r['results']} results ({r['share']}); lacking {r['lacking']}")
    return 0 if p["changed"] == p["missing"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())

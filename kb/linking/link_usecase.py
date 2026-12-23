#!/usr/bin/env python3
"""Which use cases does a protocol bear on? Benchmark, matchers and score.

A use-case page shows a result only when a reviewed relevance judgement ties the result's protocol
to the use case (docs/use-cases.md). A new paper's tables become new protocols, so the pipeline
has to draft those judgements. This measures how well a method drafts them.

    item        one protocol or task that has results: its name, description, benchmark, task,
                datasets and metrics, with the use cases of this paper hidden
    truth       the use cases a reviewed judgement ties it to, each `direct` or `proxy`; a judgement
                reviewed as `outside_scope` or later excluded is a recorded "no"
    measures    per paper, then the mean over papers with a 95% bootstrap interval:
                recall (true ties proposed), precision (proposed ties that are true), precision_judged (the same,
                counting only protocols a reviewer judged, since the rest have no answer), grade
                (right ties given the right grade), refused (recorded "no"s that were proposed)

Every protocol without a judgement counts as tied to nothing, which is not always true: nobody
has read most of them against every use case. Precision is therefore a floor.

    python kb/linking/link_usecase.py --matcher siblings --set dev
    python kb/linking/link_usecase.py --matcher model --set dev --papers 40 --cap-usd 4 --record "note"
"""
from __future__ import annotations

import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import link_benchmark  # noqa: E402
import link_model  # noqa: E402
import link_score  # noqa: E402
from link_store import ROOT, Store, read_jsonl  # noqa: E402

LEDGER = HERE / "ledger-usecase.jsonl"
PROMPT = HERE / "prompts/tie_use_cases.md"
HINTS = HERE / "prompts/tie_use_cases_hints.md"
REVIEWED = {"source_checked", "reproduced"}
GRADES = ("direct", "proxy")
GROUPING = ("part_of", "evaluates_task")
MODEL = "claude-opus-5-5"
EFFORT = "medium"
# Opus 5.5 refused about four in five of these calls (safety category "bio", 18 Dec ledger), and
# a refusal is billed. So this step asks Sonnet 5.5 first and Opus 5.5 only when Sonnet refuses.
MODEL = link_model.llm.FALLBACK
MAX_TOKENS = 16000
MAX_FAILED = 3  # answers lost in a row before the run gives up, so a broken setting cannot spend the cap
PROTOCOLS_PER_CALL = 8
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answers"],
    "properties": {"answers": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["protocol", "ties"],
        "properties": {"protocol": {"type": "integer"}, "ties": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["use_case", "relevance"],
            "properties": {"use_case": {"type": "string"}, "relevance": {"type": "string", "enum": list(GRADES)}}}}}}}},
}


def judgements(root: Path = ROOT) -> tuple[dict[str, dict[str, str]], dict[str, set[str]]]:
    """Reviewed ties {protocol: {use case: grade}} and recorded refusals {protocol: {use case}}."""
    ties: dict[str, dict[str, str]] = defaultdict(dict)
    refused: dict[str, set[str]] = defaultdict(set)
    for claim in read_jsonl((root / "data/evidence/claims").glob("*.jsonl")):
        a = claim.get("attributes") or {}
        if not str(a.get("field", "")).startswith("links:assessed_by:"):
            continue
        use_case = next((l["target_id"] for l in claim.get("links", []) if l["relation"] == "subject"), None)
        if not use_case or not a.get("value"):
            continue
        if claim.get("status") in REVIEWED and a.get("relevance") in GRADES:
            ties[a["value"]][use_case] = a["relevance"]
        elif claim.get("status") == "excluded" or a.get("relevance") == "outside_scope":
            refused[a["value"]].add(use_case)
    return dict(ties), dict(refused)


def build(store: Store, root: Path = ROOT, dev_papers: frozenset = frozenset()) -> list[dict]:
    ties, refused = judgements(root)
    seen: dict[str, dict] = {}
    for result in store.results:
        evaluation = store.records.get(next((l["target_id"] for l in result.get("links", []) if l["relation"] == "evaluation"), ""))
        protocol = store.link(evaluation, "assessment") if evaluation else None
        if not protocol or protocol["kind"] not in ("protocol", "task"):
            continue
        paper = store.paper(result) or "unknown"
        item = seen.get(protocol["id"])
        if item is None:
            names = lambda relation: sorted({store.records[l["target_id"]]["name"] for l in protocol.get("links", [])  # noqa: E731
                                             if l["relation"] == relation and l["target_id"] in store.records})
            item = seen[protocol["id"]] = {
                "id": protocol["id"], "paper": paper, "split": link_benchmark.split_of(paper, set(dev_papers), store.parts(paper)),
                "name": protocol.get("name") or "", "description": (protocol.get("description") or "")[:600],
                "benchmarks": names("part_of"), "tasks": names("evaluates_task"), "datasets": names("uses_data"),
                "groups": sorted(f"{l['relation']}:{l['target_id']}" for l in protocol.get("links", []) if l["relation"] in GROUPING),
                "metrics": Counter(), "truth": ties.get(protocol["id"], {}), "refused": sorted(refused.get(protocol["id"], ())),
            }
        item["metrics"][(result.get("attributes") or {}).get("metric") or "unknown"] += 1
    for item in seen.values():
        item["metrics"] = [m for m, _ in item["metrics"].most_common(6)]
    return sorted(seen.values(), key=lambda i: i["id"])


def blind(item: dict) -> dict:
    return {k: v for k, v in item.items() if k not in ("truth", "refused")}


def nothing(items: list[dict], known: list[dict]) -> dict[str, dict[str, str]]:
    return {i["id"]: {} for i in items}


def votes(items: list[dict], known: list[dict]) -> dict[str, dict[str, Counter]]:
    """For each item, the reviewed ties of protocols from other papers under the same benchmark or
    task: {use case: how many carry each grade}."""
    by_group: dict[str, list[dict]] = defaultdict(list)
    for k in known:
        for g in k["groups"]:
            by_group[g].append(k)
    out = {}
    for item in items:
        tally: dict[str, Counter] = defaultdict(Counter)
        for g in item["groups"]:
            for other in by_group[g]:
                if other["paper"] != item["paper"]:
                    for use_case, grade in other["truth"].items():
                        tally[use_case][grade] += 1
        out[item["id"]] = dict(tally)
    return out


def siblings(items: list[dict], known: list[dict]) -> dict[str, dict[str, str]]:
    """The use cases of protocols from other papers under the same benchmark or task, with the
    grade most of them carry."""
    return {key: {u: c.most_common(1)[0][0] for u, c in tally.items()} for key, tally in votes(items, known).items()}


def use_case_catalogue(store: Store) -> list[dict]:
    rows = []
    for rec in store.records.values():
        if rec.get("kind") == "use_case" and rec.get("status") not in ("excluded", "superseded"):
            a = rec.get("attributes") or {}
            rows.append({"id": rec["id"], "name": rec.get("name") or "", "question": a.get("question") or "",
                         "setting": a.get("setting") or "", "exclusions": a.get("exclusions") or []})
    return sorted(rows, key=lambda r: r["id"])


def render_catalogue(catalogue: list[dict]) -> str:
    lines = ["Use cases:"]
    for n, u in enumerate(catalogue, 1):
        lines.append(f"u{n}: {u['name']}. Question: {u['question']} Setting: {u['setting']}")
        if u["exclusions"]:
            lines.append("    Not covered: " + " ".join(str(x) for x in u["exclusions"])[:400])
    return "\n".join(lines)


def render_protocols(title: str, batch: list[tuple[int, dict]], hints: dict | None = None, numbers: dict | None = None) -> str:
    """`hints` adds to each protocol what reviewers decided for its neighbours (see `votes`)."""
    lines = [f"Paper: {title}", ""]
    for number, item in batch:
        lines.append(f"Protocol {number}: {item['name']}")
        if item["description"]:
            lines.append(f"  description: {item['description']}")
        for key in ("benchmarks", "tasks", "datasets", "metrics"):
            if item[key]:
                lines.append(f"  {key}: {'; '.join(item[key][:6])}")
        if hints is not None:
            seen = [f"{numbers[u]} {grade} ({n})" for u, c in sorted(hints.get(item["id"], {}).items()) if u in numbers
                    for grade, n in c.most_common()]
            lines.append("  reviewed ties of other papers' protocols under the same benchmark or task: " + ("; ".join(seen) or "none"))
    return "\n".join(lines)


def why_refused(session, system: str, content: list[dict]) -> str:
    """Asks once more, outside the ledger, to read the category the API gives for a refusal. The
    stored answers do not keep it. About five cents; called for the first refusal of a run only."""
    try:
        message = session._client().messages.create(
            model=MODEL, max_tokens=1000, system=system, messages=[{"role": "user", "content": content}],
            output_config={"effort": "low"})
        return f"{message.stop_reason} {getattr(message, 'stop_details', None)}"
    except Exception as error:
        return f"could not ask ({type(error).__name__})"


def model(items: list[dict], known: list[dict], store: Store, session, hinted: bool = False) -> dict[str, dict[str, str]]:
    """A pinned model reads each protocol against every use case. One call holds the protocols of
    one paper, at most PROTOCOLS_PER_CALL; the use-case list is the same text in every call.
    `hinted` also shows it the reviewed ties of neighbouring protocols from other papers."""
    catalogue = use_case_catalogue(store)
    system = PROMPT.read_text() + ("\n\n" + HINTS.read_text() if hinted else "") + "\n\n" + render_catalogue(catalogue)
    hints = votes(items, known) if hinted else None
    numbers = {u["id"]: f"u{n}" for n, u in enumerate(catalogue, 1)}
    by_paper: dict[str, list[dict]] = defaultdict(list)
    for item in items:
        by_paper[item["paper"]].append(item)
    out: dict[str, dict[str, str]] = {}
    lost = 0
    for paper in sorted(by_paper):
        rows = by_paper[paper]
        drafted = {i["id"]: {} for i in rows}
        title = (store.records.get(paper) or {}).get("name") or ""
        for start in range(0, len(rows), PROTOCOLS_PER_CALL):
            batch = list(enumerate(rows[start:start + PROTOCOLS_PER_CALL], 1))
            content = [{"type": "text", "text": render_protocols(title, batch, hints, numbers)}]
            try:
                answer = link_model.ask_patiently(session, system, content, schema=SCHEMA, max_tokens=MAX_TOKENS, model=MODEL)
            except link_model.llm.BudgetExceeded as stop:  # keep the papers finished so far; the order is by id
                print(f"stopped at the spend cap after {len({i['paper'] for i in items if i['id'] in out})} of {len(by_paper)} papers: {stop}")
                return out
            if answer["data"] is None:  # cut off or refused: this paper has no answer, which is not "no ties"
                lost += 0 if answer.get("cached") else 1  # a stored loss costs nothing to read again
                print(f"lost answer ({answer['stop_reason']}{', stored' if answer.get('cached') else ''}): {title[:70]} | {batch[0][1]['name'][:60]}")
                if lost == 1 and answer["stop_reason"] == "refusal" and not answer.get("cached"):
                    print("why refused: " + why_refused(session, system, content))
                if lost >= MAX_FAILED:
                    raise RuntimeError(f"{lost} answers in a row were cut off or refused ({answer['stop_reason']}); stopping")
                drafted = None
                break
            lost = 0
            numbered = dict(batch)
            for a in (answer["data"] or {}).get("answers", []):
                item = numbered.get(a["protocol"])
                for tie in a["ties"] if item else []:
                    key = tie["use_case"].strip().lower()
                    if key.startswith("u") and key[1:].isdigit() and 1 <= int(key[1:]) <= len(catalogue):
                        drafted[item["id"]][catalogue[int(key[1:]) - 1]["id"]] = tie["relevance"]
        if drafted is not None:
            out.update(drafted)
    return out


MATCHERS = {"nothing": nothing, "siblings": siblings}


def per_paper(items: list[dict], predictions: dict[str, dict[str, str]]) -> dict[str, dict[str, float]]:
    counts: dict[str, Counter] = defaultdict(Counter)
    for item in items:
        c, truth, said = counts[item["paper"]], item["truth"], predictions.get(item["id"], {})
        c["true"] += len(truth)
        c["said"] += len(said)
        c["hit"] += len(set(truth) & set(said))
        c["graded"] += sum(1 for u in truth if said.get(u) == truth[u])
        if truth or item["refused"]:  # a reviewer looked at this protocol, so a tie they did not record is a real miss
            c["said_judged"] += len(said)
            c["hit_judged"] += len(set(truth) & set(said))
        c["no"] += len(item["refused"])
        c["no_said"] += len(set(item["refused"]) & set(said))
    rows = {}
    for paper, c in counts.items():
        row = {}
        if c["true"]:
            row["recall"] = c["hit"] / c["true"]
        if c["said"]:
            row["precision"] = c["hit"] / c["said"]
        if c["said_judged"]:
            row["precision_judged"] = c["hit_judged"] / c["said_judged"]
        if c["hit"]:
            row["grade"] = c["graded"] / c["hit"]
        if c["no"]:
            row["refused"] = c["no_said"] / c["no"]
        rows[paper] = row
    return rows


def summarise(rows: dict[str, dict[str, float]], seed: int = 0) -> dict:
    out = {}
    for measure in ("recall", "precision", "precision_judged", "grade", "refused"):
        values = [row[measure] for _, row in sorted(rows.items()) if measure in row]
        mean, low, high = link_score.interval(values, random.Random(seed))
        out[measure] = {"mean": round(mean, 4), "low": round(low, 4), "high": round(high, 4), "papers": len(values)}
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--matcher", choices=sorted(MATCHERS) + ["model", "model-hints"], required=True)
    ap.add_argument("--set", choices=("dev", "test"), default="dev")
    ap.add_argument("--papers", type=int, help="score only the first N papers of the set")
    ap.add_argument("--cap-usd", type=float, default=0.0)
    ap.add_argument("--cache", type=Path, default=HERE / ".cache")
    ap.add_argument("--record", metavar="NOTE")
    args = ap.parse_args(argv)
    store = Store()
    everything = build(store)
    items = link_score.first_papers([i for i in everything if i["split"] == args.set], args.papers)
    session = None
    if args.matcher.startswith("model"):
        session = link_model.llm.Session(args.cache, args.cap_usd, fallback=link_model.MODEL)
        try:
            predictions = model([blind(i) for i in items], everything, store, session, hinted=args.matcher == "model-hints")
        finally:
            print(f"spend: paid ${session.spent:.2f} this run, answers worth ${session.answers_cost:.2f}, calls {session.calls}")
    else:
        predictions = MATCHERS[args.matcher]([blind(i) for i in items], everything)
    asked = len({i["paper"] for i in items})
    items = [i for i in items if i["id"] in predictions]  # a model run stopped at its cap answers only some papers
    summary = summarise(per_paper(items, predictions))
    print("  ".join(f"{m} {v['mean']:.3f} [{v['low']:.3f}, {v['high']:.3f}] n={v['papers']}" for m, v in summary.items()))
    if args.record:
        entry = {"matcher": args.matcher, "set": args.set, "note": args.record, "summary": summary,
                 "protocols": len(items), "papers": len({i["paper"] for i in items}), "papers_asked": asked,
                 "ties": sum(len(i["truth"]) for i in items)}
        if session:
            entry.update(cost_usd=round(session.answers_cost, 4), calls=session.calls)
        print("LEDGER " + json.dumps(entry, sort_keys=True))
        with LEDGER.open("a") as fh:
            fh.write(json.dumps(entry, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

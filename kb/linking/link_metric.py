"""Which metric a value measures: the step that names it, and its eval.

A table seldom names its metric in the heading above a value. It prints "median" under a table
of "Mean Nanometer Loss", or a short form the paper defines in its text ("EF", "nAUC (%)"). This
step decides the metric once per heading of a paper and gives the record writer the vocabulary
concept (data/vocab/metric.ttl), its direction and its unit.

Interface for the record writer:

    decide(headings, matcher, vocab) -> {heading id: {"metric", "direction", "by"}}

where a heading is {"id", "labels", "caption", "paper"} and, optionally, "context": the labels
that locate a value with its system left out where known, the caption of its table, and
sentences of the paper's text that use one of the labels (a string or a list; the first 300
characters of at most 40 are shown to the model, since a paper defines its short forms there). `metric` is None when the step does
not know; the writer then keeps the measure as source-defined, as it does now.

Eval: `items` builds one question per paper, labels and stored metric from the store's curated
results (the labels quoted in each locator), split into dev and test as the linking benchmark is.
`gold_items` asks the same of the dev gold cells, which also carry captions (set `gold`).
A matcher is scored per paper: `found` (the stored concept), `wrong` (another concept) and `none`,
with a 95% bootstrap interval over papers, and `direction` (found, and the direction is the
store's). Entries go to ledger-metric.jsonl and are never rewritten.

    python kb/linking/link_metric.py --matcher writer --set dev [--record "note"]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
from collections import defaultdict
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from link_benchmark import GOLD, cell_labels, cell_truth, close_metrics, known_elsewhere, labels, split_of  # noqa: E402
from link_score import code_version, interval  # noqa: E402
from link_store import Store  # noqa: E402

LEDGER = HERE / "ledger-metric.jsonl"
MEASURES = ("found", "wrong", "none", "direction")
NOT_A_METRIC = ("source-defined-measure",)
PROMPT = HERE / "prompts/name_metrics.md"
MODEL = "claude-sonnet-5-5"  # kb/experiments/llm.py PRICES; one reading per paper
MAX_TOKENS = 16000
MAX_LABELS = 400
MAX_CONTEXT = 40
CONTEXT_CHARS = 300
LABELS_PER_CALL = 100  # 200 labels of one paper once ran past the answer limit
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answers"],
    "properties": {"answers": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["label", "concept"],
        "properties": {"label": {"type": "integer"}, "concept": {"type": "string"}}}}},
}


def items(store: Store, valid: set[str], dev_papers: set[str]) -> list[dict]:
    """One question for each paper, set of labels and stored metric. Only metrics the vocabulary
    holds are asked about: a source-defined measure has no concept to find."""
    seen: set[tuple] = set()
    out = []
    for result in sorted(store.results, key=lambda r: r["id"]):
        a = result.get("attributes") or {}
        paper, locator, metric = store.paper(result), a.get("source_locator") or "", a.get("metric")
        found = labels(locator)
        if not paper or not found or metric not in valid or metric in NOT_A_METRIC:
            continue
        key = (paper, tuple(found), metric)
        if key in seen:
            continue
        seen.add(key)
        out.append({
            "id": "M" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:12], "paper": paper,
            "split": split_of(paper, dev_papers, store.parts(paper)), "labels": found, "caption": "",
            "truth": {"metric": metric, "direction": a.get("metric_direction"), "unit": a.get("unit")},
        })
    return out


def gold_items(store: Store, valid: set[str], gold_dir: Path = GOLD, named: Callable[[str], str | None] | None = None) -> list[dict]:
    """The same questions from the dev gold cells, which carry what an extraction does: row and
    column labels and the table's caption. The metric is the store's for the cell
    (link_benchmark.cell_truth); the label that names the system is left out, as the writer does.
    Two cells of a row often print the same value under different metrics, and the join by value
    can then give one the other's metric. Where the gold's own printed metric plainly names a
    different concept (`named`), the cell is not asked about."""
    support = known_elsewhere(store, store.reach())
    seen: set[tuple] = set()
    out = []
    for folder in sorted(p for p in gold_dir.iterdir() if p.is_dir()) if gold_dir.is_dir() else []:
        source = json.loads((folder / "metadata.json").read_text())["source_id"]
        paper = store.paper_of.get(source, source)
        cells = [json.loads(line) for line in (folder / "gold.jsonl").read_text().splitlines() if line.strip()]
        truths = cell_truth(store, cells, paper, support)
        for cell in cells:
            truth = truths.get(cell["cell_id"]) or {}
            system = ((cell.get("semantic") or {}).get("system_printed") or "").strip()
            found = [l for l in cell_labels(cell) if l.strip() != system]
            if truth.get("metric") not in valid or truth["metric"] in NOT_A_METRIC or not found:
                continue
            printed = named((cell.get("semantic") or {}).get("metric_printed") or "") if named else None
            if printed and printed != truth["metric"]:
                continue
            key = (paper, tuple(found), cell.get("caption") or "", truth["metric"])
            if key in seen:
                continue
            seen.add(key)
            out.append({
                "id": "N" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:12], "paper": paper, "split": "gold",
                "labels": found, "caption": cell.get("caption") or "",
                "truth": {"metric": truth["metric"], "direction": truth.get("direction"), "unit": truth.get("unit")},
            })
    return out


def blind(item: dict) -> dict:
    return {k: v for k, v in item.items() if k != "truth"}


def writer(heading: dict, vocab: Any) -> dict:
    """What the record writer does now: the nearest label that names a metric, then the caption."""
    metric, read_from, _ = vocab.metric({"labels": heading["labels"]}, heading.get("caption") or "")
    return {"metric": metric, "by": read_from or None}


def none(heading: dict, vocab: Any) -> dict:
    return {"metric": None, "by": None}


MATCHERS: dict[str, Callable[[dict, Any], dict]] = {"writer": writer, "none": none}


def render_vocabulary(vocab: Any) -> tuple[str, list[str]]:
    """The vocabulary as the model reads it, and the concepts in the order of their numbers."""
    names: dict[str, list[str]] = defaultdict(list)
    for label, concepts in sorted(vocab.metrics.items()):
        for concept in concepts:
            names[concept].append(label)
    concepts = sorted(c for c in vocab.valid if c not in NOT_A_METRIC)
    lines = [f"k{n} | {c} | {'; '.join(names[c][:6])} | {vocab.directions.get(c) or 'none'}" for n, c in enumerate(concepts, 1)]
    return "\n".join(lines), concepts


def paper_labels(headings: list[dict]) -> list[str]:
    """Each label of a paper once, most used first; a label of over 80 characters is a sentence.
    A label of one character is a row or panel mark ("A", "1"), unless it is a letter in the place
    nearest the value, where a table prints its measure ("r", "F")."""
    counts: dict[str, int] = defaultdict(int)
    for heading in headings:
        last = len(heading["labels"]) - 1
        for place, label in enumerate(heading["labels"]):
            text = label.strip()
            if 1 < len(text) <= 80 or (place == last and len(text) == 1 and text.isalpha()):
                counts[text] += 1
    return sorted(counts, key=lambda label: (-counts[label], label))[:MAX_LABELS]


def chosen_model() -> str:
    return (os.environ.get("PIPELINE_METRIC_MODEL") or "").strip() or MODEL


def name_labels(
    title: str, headings: list[dict], vocab: Any, session: Any, model_name: str | None = None
) -> dict[str, str | None] | None:
    """Ask the model which labels of one paper name a metric: {label: concept, or None where no
    concept fits}. None when an answer was cut off or refused, so the paper is left undecided."""
    import link_model
    listing, concepts = render_vocabulary(vocab)
    system = PROMPT.read_text() + "\n" + listing
    captions = sorted({h.get("caption") or "" for h in headings} - {""})[:20]
    said: list[str] = []
    for h in headings:
        given = h.get("context") or []
        for text in [given] if isinstance(given, str) else given:
            if text.strip() and text.strip()[:CONTEXT_CHARS] not in said:
                said.append(text.strip()[:CONTEXT_CHARS])
    context = ["Sentences of the paper that use these labels (a short form is often defined here):",
               *(f"- {t}" for t in said[:MAX_CONTEXT]), ""] if said else []
    asked = paper_labels(headings)
    out: dict[str, str | None] = {}
    for start in range(0, len(asked), LABELS_PER_CALL):
        batch = asked[start:start + LABELS_PER_CALL]
        text = "\n".join([f"Paper: {title}", *(f"Caption: {c[:400]}" for c in captions), "", *context, "Labels:",
                          *(f"{n}. {label}" for n, label in enumerate(batch, 1))])
        answer = link_model.ask_patiently(session, system, [{"type": "text", "text": text}], schema=SCHEMA,
                                          max_tokens=MAX_TOKENS, model=model_name or chosen_model())
        if answer["data"] is None:
            print(f"lost answer ({answer['stop_reason']}): {title[:70]}")
            return None
        for a in answer["data"].get("answers", []):
            key = a["concept"].strip().lower()
            if 1 <= a["label"] <= len(batch):
                # The model answers by number ("k12") or, as often, with the concept's own name.
                number = int(key[1:]) if key.startswith("k") and key[1:].isdigit() else 0
                out[batch[a["label"] - 1]] = concepts[number - 1] if 1 <= number <= len(concepts) else key if key in concepts else None
    return out


def model(headings: list[dict], vocab: Any, session: Any, titles: dict[str, str] | None = None) -> dict[str, dict]:
    """One reading of each paper's labels by a pinned model, then each heading takes the metric of
    its nearest label that names one. Where the model names none, the writer's rules decide. A
    run stopped at its spend cap returns the papers it finished, and raises when it finished none."""
    import link_model
    by_paper: dict[str, list[dict]] = defaultdict(list)
    for heading in headings:
        by_paper[heading["paper"]].append(heading)
    out: dict[str, dict] = {}
    for paper in sorted(by_paper):
        try:
            named = name_labels((titles or {}).get(paper, ""), by_paper[paper], vocab, session)
        except link_model.llm.BudgetExceeded as stop:
            if not out:
                raise  # nothing was named: the caller must hear of it, not write every heading unnamed
            print(f"stopped at the spend cap after {len({h['paper'] for h in headings if h['id'] in out})} of {len(by_paper)} papers: {stop}")
            break
        for heading in by_paper[paper] if named is not None else []:
            # The nearest label the model gave a concept: under ["test_f1", "mean"] the statistic
            # is nearest and names none, and the metric is the label before it.
            hit = next((l.strip() for l in reversed(heading["labels"]) if named.get(l.strip())), None)
            out[heading["id"]] = {"metric": named[hit], "by": "model"} if hit else writer(heading, vocab)
    return out


def decide(headings: list[dict], matcher: str, vocab: Any, session: Any = None, titles: dict[str, str] | None = None) -> dict[str, dict]:
    """The metric of each heading, with the vocabulary's direction for it. With the model
    matcher, a heading of a paper the run did not finish is left out."""
    drafted = model(headings, vocab, session, titles) if matcher == "model" else None
    out = {}
    for heading in headings:
        if drafted is not None and heading["id"] not in drafted:
            continue
        got = drafted[heading["id"]] if drafted is not None else MATCHERS[matcher](heading, vocab)
        direction = vocab.directions.get(got["metric"]) if got["metric"] else None
        out[heading["id"]] = {**got, "direction": direction if direction in ("higher", "lower") else None}
    return out


def per_paper(questions: list[dict], decisions: dict[str, dict], close: dict[str, set[str]] | None = None) -> dict[str, dict[str, float]]:
    """`close`: concepts the vocabulary calls close to one another count as the stored one."""
    close = close_metrics() if close is None else close
    counts: dict[str, dict[str, int]] = defaultdict(lambda: dict.fromkeys(("n", *MEASURES), 0))
    for item in questions:
        row, got, truth = counts[item["paper"]], decisions.get(item["id"]) or {}, item["truth"]
        row["n"] += 1
        state = "none" if not got.get("metric") else "found" if got["metric"] == truth["metric"] or got["metric"] in close.get(truth["metric"], ()) else "wrong"
        row[state] += 1
        row["direction"] += state == "found" and got.get("direction") == truth.get("direction")
    return {paper: {m: row[m] / row["n"] for m in MEASURES} for paper, row in counts.items()}


def summarise(papers: dict[str, dict[str, float]], seed: int = 0) -> dict:
    out = {}
    for measure in MEASURES:
        mean, low, high = interval([row[measure] for _, row in sorted(papers.items())], random.Random(seed))
        out[measure] = {"mean": round(mean, 4), "low": round(low, 4), "high": round(high, 4), "papers": len(papers)}
    return out


def dev_gold_papers(store: Store, gold_dir: Path = GOLD) -> set[str]:
    out = set()
    for meta in sorted(gold_dir.glob("*/metadata.json")) if gold_dir.is_dir() else []:
        source = json.loads(meta.read_text())["source_id"]
        out.add(store.paper_of.get(source, source))
    return out


def writer_vocab() -> Any:  # pragma: no cover - loads the vocabulary and the record writer
    sys.path.insert(0, str(HERE.parent / "intake"))
    import records
    return records.Vocab()


def main(argv: list[str] | None = None, store: Store | None = None, vocab: Any = None, session: Any = None,
         gold_dir: Path = GOLD) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--matcher", choices=sorted([*MATCHERS, "model"]), default="writer")
    ap.add_argument("--papers", type=int, default=0, help="only the first N papers by id; 0 is all")
    ap.add_argument("--cap-usd", type=float, default=0.0)
    ap.add_argument("--cache", type=Path, default=HERE / ".cache")
    ap.add_argument("--set", choices=("dev", "test", "gold"), default="dev")
    ap.add_argument("--show-errors", type=int, default=0)
    ap.add_argument("--record", help="add the entry to the ledger with this note")
    ap.add_argument("--ledger", type=Path, default=LEDGER)
    args = ap.parse_args(argv)
    store = store or Store()
    vocab = vocab or writer_vocab()
    if args.set == "gold":
        questions = gold_items(store, set(vocab.valid), gold_dir, vocab.heading)
    else:
        questions = [i for i in items(store, set(vocab.valid), dev_gold_papers(store, gold_dir)) if i["split"] == args.set]
    if args.papers:
        kept = set(sorted({i["paper"] for i in questions})[: args.papers])
        questions = [i for i in questions if i["paper"] in kept]
    if args.matcher == "model" and session is None:  # pragma: no cover - the paid client
        import link_model
        session = link_model.llm.Session(args.cache, args.cap_usd)
    titles = {p: (store.records.get(p) or {}).get("name") or "" for p in {i["paper"] for i in questions}}
    decisions = decide([blind(i) for i in questions], args.matcher, vocab, session, titles)
    asked = len({i["paper"] for i in questions})
    questions = [i for i in questions if i["id"] in decisions]  # the papers a capped run finished
    summary = summarise(per_paper(questions, decisions))
    for measure in MEASURES:
        s = summary[measure]
        print(f"{measure:9} {s['mean']:.3f} [{s['low']:.3f}, {s['high']:.3f}] papers={s['papers']}")
    wrong: dict[tuple, int] = defaultdict(int)
    for item in questions:
        got = decisions[item["id"]]["metric"]
        if got != item["truth"]["metric"]:
            wrong[(item["labels"][-1], got, item["truth"]["metric"])] += 1
    for (label, got, truth), n in sorted(wrong.items(), key=lambda kv: -kv[1])[: args.show_errors]:
        print(f"x{n} {label!r} decided={got} stored={truth}")
    entry = {"matcher": args.matcher, "set": args.set, "questions": len(questions), "papers_asked": asked,
             "code": code_version(), "note": args.record or "", "metric": summary}
    if session is not None:
        entry["cost_usd"], entry["calls"] = round(session.answers_cost, 4), dict(session.calls)
        print(f"spend: paid ${session.spent:.2f} this run, answers worth ${session.answers_cost:.2f}, calls {dict(session.calls)}")
    print("LEDGER " + json.dumps(entry, sort_keys=True))
    if args.record:
        with args.ledger.open("a") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

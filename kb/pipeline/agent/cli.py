"""Score the metric agent against the fixed-prompt metric step on the same questions.

    python -m kb.pipeline.agent.cli keys --set gold --index <bucket index dir>
        '<sha256> <archive path>' of the article files of the set's papers, to download
    python -m kb.pipeline.agent.cli metric --set gold --provider openrouter \\
        --model deepseek/deepseek-v4-pro --cap-usd 1 --objects <downloaded files> [--record "note"]

The questions are link_metric's (`items` for dev and test, `gold_items` for gold). On the same
papers it also scores the writer's rules (free) and the fixed-prompt `model` matcher from stored
answers only (cap 0: papers with no stored answer are left out of that comparison). Prints one
LEDGER line; with --record it is added to kb/pipeline/agent/ledger.jsonl.
"""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from kb.pipeline import legacy
from kb.pipeline import works as works_mod
from kb.pipeline.agent import metric
from kb.pipeline.agent.harness import PROVIDERS, Runner

HERE = Path(__file__).resolve().parent
LEDGER = HERE / "ledger.jsonl"
CACHE = legacy.KB / "linking/.cache"


def questions(store: Any, vocab: Any, which: str, papers: int) -> list[dict]:
    lm = legacy.module("link_metric")
    if which == "gold":
        out = lm.gold_items(store, set(vocab.valid), lm.GOLD, vocab.heading)
    else:
        out = [i for i in lm.items(store, set(vocab.valid), lm.dev_gold_papers(store)) if i["split"] == which]
    if papers:
        kept = set(sorted({i["paper"] for i in out})[:papers])
        out = [i for i in out if i["paper"] in kept]
    return out


def article_files(store: Any, works: list[Any], papers: set[str]) -> dict[str, list[tuple[str, str]]]:
    """{paper: [(role, sha256)]} of the article files whose source records belong to each paper."""
    out: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for work in works:
        for f in work.files:
            if f.role not in metric.ARTICLE_SUFFIX:
                continue
            for source in f.source_ids:
                paper = store.paper_of.get(source, source)
                if paper in papers:
                    out[paper].add((f.role, f.sha256))
    return {p: sorted(files) for p, files in out.items()}


def index_paths(index: Path) -> dict[str, str]:
    return {f["sha256"]: f["path"] for f in works_mod.read_jsonl(index / "files.jsonl") if f.get("path")}


def texts(files: dict[str, list[tuple[str, str]]], objects: Path | None) -> dict[str, str]:
    read = works_mod.object_reader(objects, lambda sha: None)
    out = {}
    for paper, found in files.items():
        loaded = [(role, data) for role, sha in found if (data := read(sha)) is not None]
        out[paper] = metric.article_text(loaded)
    return out


def summary_line(name: str, summary: dict) -> str:
    f, w, n = summary["found"], summary["wrong"], summary["none"]
    found = f"found {f['mean']:.3f} [{f['low']:.3f}, {f['high']:.3f}]"
    return f"{name:8} {found} wrong {w['mean']:.3f} none {n['mean']:.3f} papers={f['papers']}"


def baseline(lm: Any, blind: list[dict], vocab: Any, cache: Path, titles: dict[str, str]) -> dict[str, dict]:
    """The fixed-prompt step from stored answers only, paper by paper."""
    llm = legacy.module("link_model").llm
    session = llm.Session(cache, 0.0)
    by_paper: dict[str, list[dict]] = defaultdict(list)
    for heading in blind:
        by_paper[heading["paper"]].append(heading)
    out: dict[str, dict] = {}
    for paper in sorted(by_paper):
        try:
            out.update(lm.decide(by_paper[paper], "model", vocab, session, titles))
        except llm.BudgetExceeded:  # no stored answer for this paper
            continue
    return out


def run_metric(args: argparse.Namespace, store: Any, vocab: Any, runner: Runner, works: list[Any]) -> dict:
    lm = legacy.module("link_metric")
    asked = questions(store, vocab, args.set, args.papers)
    papers = {i["paper"] for i in asked}
    titles = {p: (store.records.get(p) or {}).get("name") or "" for p in papers}
    paper_texts = texts(article_files(store, works, papers), args.objects)
    print(f"{len(asked)} questions, {len(papers)} papers, full text for {sum(bool(t) for t in paper_texts.values())}")
    blind = [lm.blind(i) for i in asked]
    decided, records = metric.decide(blind, vocab, runner, paper_texts, titles)
    scored = [i for i in asked if i["id"] in decided]
    done = {i["paper"] for i in scored}
    results = {"agent": lm.summarise(lm.per_paper(scored, decided))}
    rules = lm.decide(blind, "writer", vocab)
    results["writer"] = lm.summarise(lm.per_paper(scored, rules))
    if not args.no_baseline:
        fixed = baseline(lm, [h for h in blind if h["paper"] in done], vocab, args.cache, titles)
        both = [i for i in scored if i["id"] in fixed]
        results["model"] = lm.summarise(lm.per_paper(both, fixed))
        results["agent_on_model_papers"] = lm.summarise(lm.per_paper(both, decided))
    for name, summary in results.items():
        print(summary_line(name, summary))
    wrong: dict[tuple, int] = defaultdict(int)
    for item in scored:
        got = decided[item["id"]]["metric"]
        if got != item["truth"]["metric"]:
            wrong[(item["labels"][-1], got, item["truth"]["metric"])] += 1
    for (label, got, truth), n in sorted(wrong.items(), key=lambda kv: -kv[1])[: args.show_errors]:
        print(f"x{n} {label!r} decided={got} stored={truth}")
    for r in records:
        print("PAPER " + json.dumps(r, sort_keys=True))
    cost = sum(r["cost_usd"] for r in records)
    entry = {
        "task": "metric",
        "harness": "claude-agent-sdk",
        "provider": runner.provider,
        "model": runner.model,
        "effort": runner.effort,
        "max_turns": runner.max_turns,
        "set": args.set,
        "questions": len(scored),
        "papers_asked": len(papers),
        "papers_answered": len(done),
        "papers_with_text": sum(bool(paper_texts.get(p)) for p in done),
        "answers_cost_usd": round(cost, 4),
        "cost_per_paper_usd": round(cost / len(records), 4) if records else 0.0,
        "paid_usd": round(runner.spent, 4),
        "counts": runner.counts,
        "mean_turns": round(sum(r["turns"] or 0 for r in records) / len(records), 2) if records else 0.0,
        "mean_searches": round(sum(r["searches"] for r in records) / len(records), 2) if records else 0.0,
        "note": args.record or "",
        "scores": results,
    }
    print(f"spend: paid ${runner.spent:.2f} this run, answers worth ${cost:.2f}, {runner.counts}")
    print("LEDGER " + json.dumps(entry, sort_keys=True))
    if args.record:
        with args.ledger.open("a") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
    return entry


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    for name in ("keys", "metric"):
        p = sub.add_parser(name)
        p.add_argument("--set", choices=("dev", "test", "gold"), default="gold")
        p.add_argument("--papers", type=int, default=0, help="only the first N papers by id; 0 is all")
        p.add_argument("--index", type=Path, help="bucket index folder (works.jsonl, files.jsonl)")
    m = sub.choices["metric"]
    m.add_argument("--provider", choices=PROVIDERS, default="openrouter")
    m.add_argument("--model", default="deepseek/deepseek-v4-pro")
    m.add_argument("--effort", default="medium")
    m.add_argument("--max-turns", type=int, default=30)
    m.add_argument("--cap-usd", type=float, default=0.0)
    m.add_argument("--cache", type=Path, default=CACHE)
    m.add_argument("--objects", type=Path, help="folder of downloaded archive files named by sha256")
    m.add_argument("--no-baseline", action="store_true")
    m.add_argument("--show-errors", type=int, default=30)
    m.add_argument("--record", help="add the entry to the ledger with this note")
    m.add_argument("--ledger", type=Path, default=LEDGER)
    return ap


def main(
    argv: list[str] | None = None,
    store: Any = None,
    vocab: Any = None,
    works: list[Any] | None = None,
    runner: Runner | None = None,
) -> int:
    args = parser().parse_args(argv)
    store = store or legacy.module("link_store").Store()
    vocab = vocab or legacy.module("link_metric").writer_vocab()
    # Source record ids, which tie a file to a paper, come from the works built in this repository.
    works = works_mod.from_repository() if works is None else works
    if args.command == "keys":
        papers = {i["paper"] for i in questions(store, vocab, args.set, args.papers)}
        paths = index_paths(args.index) if args.index else {}
        rows = sorted(
            {
                (sha, paths[sha])
                for found in article_files(store, works, papers).values()
                for _, sha in found
                if sha in paths
            }
        )
        print("".join(f"{sha} {path}\n" for sha, path in rows), end="")
        return 0
    runner = runner or Runner(args.cache, args.cap_usd, args.provider, args.model, args.effort, args.max_turns)
    run_metric(args, store, vocab, runner, works)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

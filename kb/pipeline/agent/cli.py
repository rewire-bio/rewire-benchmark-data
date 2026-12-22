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
import os
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from kb.pipeline import legacy
from kb.pipeline import works as works_mod
from kb.pipeline.agent import harness, metric, store_space, table_reader
from kb.pipeline.agent.harness import PROVIDERS, Runner
from kb.pipeline.agent.paper import VISION_PRICES, Paper, Vision
from kb.pipeline.agent.step import DATA_MEDIA
from kb.pipeline.agent.workspace import Workspace

HERE = Path(__file__).resolve().parent
LEDGER = HERE / "ledger.jsonl"
CACHE = legacy.KB / "linking/.cache"


LOCAL_TURNS = 15  # every turn re-reads the conversation: a small local context fills by then
HARD = HERE / "hard-cases.jsonl"


def hard_cases(store: Any, vocab: Any, per_label: int = 1) -> list[dict]:
    """Gold questions the writer's rules get wrong, one per paper, last label and stored metric: the
    suite every candidate agent must keep passing. `why` is filled in by hand as failures are read."""
    lm = legacy.module("link_metric")
    gold = lm.gold_items(store, set(vocab.valid), lm.GOLD, vocab.heading)
    rules = lm.decide([lm.blind(i) for i in gold], "writer", vocab)
    seen: Counter = Counter()
    out = []
    for item in sorted(gold, key=lambda i: (i["paper"], i["labels"][-1], i["id"])):
        key = (item["paper"], item["labels"][-1].strip().lower(), item["truth"]["metric"])
        if rules[item["id"]]["metric"] == item["truth"]["metric"] or seen[key] >= per_label:
            continue
        seen[key] += 1
        out.append({**item, "split": "hard", "rules": rules[item["id"]]["metric"], "why": ""})
    return out


def questions(store: Any, vocab: Any, which: str, papers: int) -> list[dict]:
    lm = legacy.module("link_metric")
    if which == "hard":
        out = [json.loads(line) for line in HARD.read_text().splitlines() if line.strip()]
    elif which == "gold":
        out = lm.gold_items(store, set(vocab.valid), lm.GOLD, vocab.heading)
    else:
        out = [i for i in lm.items(store, set(vocab.valid), lm.dev_gold_papers(store)) if i["split"] == which]
    if papers:
        kept = set(sorted({i["paper"] for i in out})[:papers])
        out = [i for i in out if i["paper"] in kept]
    return out


def github_get() -> Any:  # pragma: no cover - network
    return legacy.file("extractor/repo.py", "extractor_repo").github_get


def file_names(works: list[Any]) -> dict[str, str]:
    """{sha256: a name with the extension its media type implies}, for the workspace's data files."""
    return {f.sha256: f.sha256[:12] + DATA_MEDIA.get(f.media_type, "") for w in works for f in w.files}


def article_files(
    store: Any, works: list[Any], papers: set[str], data: bool = False
) -> dict[str, list[tuple[str, str]]]:
    """{paper: [(role, sha256)]} of the article files whose source records belong to each paper; with
    `data`, also its CSV, TSV and Excel files (supplements and deposits)."""
    out: dict[str, set[tuple[str, str]]] = defaultdict(set)
    for work in works:
        for f in work.files:
            if f.role not in metric.ARTICLE_SUFFIX and not (data and f.media_type in DATA_MEDIA):
                continue
            for source in f.source_ids:
                paper = store.paper_of.get(source, source)
                if paper in papers:
                    out[paper].add((f.role, f.sha256))
    return {p: sorted(files) for p, files in out.items()}


def index_paths(index: Path) -> dict[str, str]:
    return {f["sha256"]: f["path"] for f in works_mod.read_jsonl(index / "files.jsonl") if f.get("path")}


def loaded(
    files: dict[str, list[tuple[str, str]]], objects: Path | None, names: dict[str, str] | None = None
) -> dict[str, list[tuple[str, str, bytes]]]:
    """{paper: [(role, name, bytes)]} of the files found in `objects`."""
    read = works_mod.object_reader(objects, lambda sha: None)
    return {
        paper: [(role, (names or {}).get(sha, sha), data) for role, sha in found if (data := read(sha)) is not None]
        for paper, found in files.items()
    }


def articles(files: dict[str, list[tuple[str, str, bytes]]]) -> dict[str, list[tuple[str, bytes]]]:
    return {p: [(role, data) for role, _, data in found if role in metric.ARTICLE_SUFFIX] for p, found in files.items()}


def texts(files: dict[str, list[tuple[str, bytes]]]) -> dict[str, str]:
    return {paper: metric.article_text(found) for paper, found in files.items()}


def spaces(
    args: argparse.Namespace, files: dict[str, list[tuple[str, str, bytes]]], get: Any = None
) -> tuple[dict[str, Workspace], Vision | None]:
    """The workspace of each paper (--toolset workspace): its files and, through `get`, its GitHub repositories."""
    if args.toolset != "workspace":
        return {}, None
    vision = Vision(args.cache, args.vision_cap_usd, args.vision_model) if args.vision_cap_usd > 0 else None
    return {paper: Workspace.build(found, get=get) for paper, found in files.items() if found}, vision


def store_spaces(
    args: argparse.Namespace, listed: dict[str, list[tuple[str, str]]]
) -> tuple[dict[str, Workspace], Any]:
    """The workspace of each paper over its normalised store (--toolset store), and the PDF table
    reader that was paid for it (--table-reader, inside --cap-usd), if any."""
    if args.toolset != "store":
        return {}, None
    read = works_mod.object_reader(args.objects, lambda sha: None)
    reader = table_reader.Reader(args.cache, args.cap_usd, args.table_reader) if args.table_reader else None
    out = {}
    for paper, found in sorted(listed.items()):
        files = [(sha, role, data) for role, sha in found if (data := read(sha)) is not None]
        if files:
            if reader is not None:
                table_reader.warm(reader, [(sha, role, sha[:12], data) for sha, role, data in files])
            doc = store_space.document(paper, files, reader, args.table_reader or "")
            out[paper] = store_space.space(doc, [(r, d) for _, r, d in files if r in metric.ARTICLE_SUFFIX])
    return out, reader


def readings(args: argparse.Namespace, files: dict[str, list[tuple[str, bytes]]]) -> tuple[dict, Vision | None]:
    """The reading tools of each paper (--toolset paper), with one image model shared by all."""
    if args.toolset != "paper":
        return {}, None
    vision = Vision(args.cache, args.vision_cap_usd, args.vision_model) if args.vision_cap_usd > 0 else None
    out = {
        paper: metric.Reading(Paper.from_files(found), vision, args.images) for paper, found in files.items() if found
    }
    return out, vision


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


def writer_for(args: argparse.Namespace, asked: list[dict], vocab: Any) -> Any:
    """With --transcripts, a callback that appends each paper's transcript, PAPER line and wrong answers
    the moment the paper finishes, so a run that is stopped keeps every finished paper."""
    if not args.transcripts:
        return None
    lm = legacy.module("link_metric")
    args.transcripts.parent.mkdir(parents=True, exist_ok=True)
    args.transcripts.write_text("")
    by_paper: dict[str, list[dict]] = defaultdict(list)
    for item in asked:
        by_paper[item["paper"]].append(item)

    def write(record: dict) -> None:
        items = by_paper[record["paper"]]
        rules = lm.decide([lm.blind(i) for i in items], "writer", vocab)
        row = {
            "paper": record["paper"],
            "record": {k: v for k, v in record.items() if k != "transcript"},
            "questions": [
                {
                    "labels": i["labels"],
                    "caption": i.get("caption", ""),
                    "stored": i["truth"]["metric"],
                    "rules": rules[i["id"]]["metric"],
                }
                for i in items
            ],
            "transcript": record.get("transcript") or [],
        }
        with args.transcripts.open("a") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
        print(f"paper done: {record['paper']} turns={record.get('turns')} tools={record.get('tools')}", flush=True)

    return write


def run_metric(args: argparse.Namespace, store: Any, vocab: Any, runner: Runner, works: list[Any]) -> dict:
    lm = legacy.module("link_metric")
    asked = questions(store, vocab, args.set, args.papers)
    papers = {i["paper"] for i in asked}
    titles = {p: (store.records.get(p) or {}).get("name") or "" for p in papers}
    workspace = args.toolset in ("workspace", "store")
    listed = article_files(store, works, papers, data=workspace)
    files = loaded(listed, args.objects, file_names(works))
    paper_texts = texts(articles(files))
    reading, vision = readings(args, articles(files))
    spaced, space_vision = spaces(
        args, files, github_get() if args.toolset == "workspace" and not args.offline else None
    )
    stored, reader = store_spaces(args, listed)
    spaced = spaced or stored
    if reader is not None:
        print(f"PDF tables read by {reader.model}: ${reader.spent:.4f} {reader.counts}")
    vision = vision or space_vision
    print(f"{len(asked)} questions, {len(papers)} papers, full text for {sum(bool(t) for t in paper_texts.values())}")
    blind = [lm.blind(i) for i in asked]
    tweaks = frozenset(t for t in (args.tweaks or "").split(",") if t)
    on_paper = writer_for(args, asked, vocab)
    decided, records = metric.decide(
        blind,
        vocab,
        runner,
        paper_texts,
        titles,
        reading,
        spaced,
        space_vision,
        on_paper=on_paper,
        tweaks=tweaks,
        votes=args.votes,
    )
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
        r.pop("transcript", None)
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
        "toolset": args.toolset,
        "refused": sum(r.get("refused") or 0 for r in records),
        "vision_model": vision.model if vision else None,
        "vision": {"paid_usd": round(vision.spent, 4), **vision.counts} if vision else None,
        "images": bool(args.images and reading),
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
        "tool_calls": dict(sum((Counter(r.get("tools") or {}) for r in records), Counter())),
        "note": args.record or "",
        "tweaks": sorted(tweaks),
        "votes": args.votes,
        "context": runner.context,
        "repeat": runner.repeat,
        "scores": results,
        "outcomes": {i["id"]: [decided[i["id"]]["metric"], i["truth"]["metric"]] for i in scored},
    }
    print(f"spend: paid ${runner.spent:.2f} this run, answers worth ${cost:.2f}, {runner.counts}")
    print("LEDGER " + json.dumps(entry, sort_keys=True))
    if args.record:
        with args.ledger.open("a") as f:
            f.write(json.dumps(entry, sort_keys=True) + "\n")
    return entry


def sign_test(wins: int, losses: int) -> float:
    """Two-sided exact sign test p-value for `wins` against `losses` (ties left out)."""
    from math import comb

    n, k = wins + losses, min(wins, losses)
    if n == 0:
        return 1.0
    return min(1.0, 2 * sum(comb(n, i) for i in range(k + 1)) / 2**n)


def compare(ledger: Path, before: str, after: str) -> dict:
    """The two latest ledger entries with these notes, question by question on the questions both
    answered: how many only `after` gets right (wins), only `before` (losses), and the sign test."""
    entries = [json.loads(line) for line in ledger.read_text().splitlines() if line.strip()]
    picked = []
    for note in (before, after):
        found = [e for e in entries if e.get("note") == note and e.get("outcomes")]
        if not found:
            raise SystemExit(f"no ledger entry with note {note!r} and per-question outcomes")
        picked.append(found[-1]["outcomes"])
    a, b = picked
    shared = sorted(set(a) & set(b))
    right_a = {q for q in shared if a[q][0] == a[q][1]}
    right_b = {q for q in shared if b[q][0] == b[q][1]}
    wins, losses = len(right_b - right_a), len(right_a - right_b)
    wrong_a = sum(a[q][0] is not None and a[q][0] != a[q][1] for q in shared)
    wrong_b = sum(b[q][0] is not None and b[q][0] != b[q][1] for q in shared)
    return {
        "before_wrong": wrong_a,
        "after_wrong": wrong_b,
        "questions": len(shared),
        "before_right": len(right_a),
        "after_right": len(right_b),
        "wins": wins,
        "losses": losses,
        "p": round(sign_test(wins, losses), 4),
    }


def parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="command", required=True)
    hard = sub.add_parser("hard-cases", help="write the hard-case suite (gold questions the rules miss)")
    hard.add_argument("--out", type=Path, default=HARD)
    cmp = sub.add_parser("compare", help="paired comparison of two ledger entries, by note")
    cmp.add_argument("before")
    cmp.add_argument("after")
    cmp.add_argument("--ledger", type=Path, default=LEDGER)
    for name in ("keys", "metric"):
        p = sub.add_parser(name)
        p.add_argument("--data", action="store_true", help="keys: also the papers' CSV, TSV and Excel files")
        p.add_argument("--set", choices=("dev", "test", "gold", "hard"), default="gold")
        p.add_argument("--papers", type=int, default=0, help="only the first N papers by id; 0 is all")
        p.add_argument("--index", type=Path, help="bucket index folder (works.jsonl, files.jsonl)")
    m = sub.choices["metric"]
    m.add_argument("--provider", choices=PROVIDERS, default="openrouter")
    m.add_argument("--model", default="deepseek/deepseek-v4-pro")
    m.add_argument("--effort", default="medium")
    m.add_argument("--max-turns", type=int, default=None, help="default 30, or 15 for a local model")
    m.add_argument("--cap-usd", type=float, default=0.0)
    m.add_argument("--cache", type=Path, default=CACHE)
    m.add_argument("--objects", type=Path, help="folder of downloaded archive files named by sha256")
    m.add_argument(
        "--toolset",
        choices=("text", "paper", "workspace", "store"),
        default="text",
        help="paper adds figures, sections, pages; workspace is the cited-evidence design (tables, data, code); "
        "store is the workspace tools over the paper's normalised store",
    )
    m.add_argument("--table-reader", help="model that reads PDF tables for --toolset store (table_reader.PRICES)")
    m.add_argument("--allow-short-context", action="store_true", help="run a local model under MIN_CONTEXT tokens")
    m.add_argument("--offline", action="store_true", help="workspace without GitHub repositories")
    m.add_argument("--transcripts", type=Path, help="write each paper's tool calls and outputs here (JSONL)")
    m.add_argument("--vision-model", choices=sorted(VISION_PRICES), default="google/gemini-3.8-flash")
    m.add_argument("--vision-cap-usd", type=float, default=0.0, help="0 gives no image model")
    m.add_argument("--images", action="store_true", help="the agent model itself sees page images")
    m.add_argument("--no-baseline", action="store_true")
    m.add_argument("--show-errors", type=int, default=30)
    m.add_argument("--record", help="add the entry to the ledger with this note")
    m.add_argument("--votes", type=int, default=1, help="runs per session, majority answer kept (workspace)")
    m.add_argument("--repeat", type=int, default=0, help="ask again instead of replaying (run-to-run noise)")
    m.add_argument("--tweaks", default="", help="comma list of changes under trial: " + ", ".join(metric.TWEAKS))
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
    unknown = {t for t in (getattr(args, "tweaks", "") or "").split(",") if t} - set(metric.TWEAKS)
    if unknown:
        raise SystemExit(f"unknown tweaks {sorted(unknown)}; known: {', '.join(metric.TWEAKS)}")
    if args.command == "compare":
        print("COMPARE " + json.dumps(compare(args.ledger, args.before, args.after), sort_keys=True))
        return 0
    if args.command == "hard-cases":
        cases = hard_cases(store, vocab)
        args.out.write_text("".join(json.dumps(c, sort_keys=True, ensure_ascii=False) + "\n" for c in cases))
        print(f"{len(cases)} hard cases from {len({c['paper'] for c in cases})} papers -> {args.out}")
        return 0
    if args.command == "keys":
        papers = {i["paper"] for i in questions(store, vocab, args.set, args.papers)}
        paths = index_paths(args.index) if args.index else {}
        rows = sorted(
            {
                (sha, paths[sha])
                for found in article_files(store, works, papers, data=args.data).values()
                for _, sha in found
                if sha in paths
            }
        )
        print("".join(f"{sha} {path}\n" for sha, path in rows), end="")
        return 0
    context = None
    if args.provider == "local" and runner is None:
        context = harness.local_context(args.model, os.environ.get("LOCAL_MODEL_URL", harness.LOCAL))
        if context is not None and context < harness.MIN_CONTEXT and not args.allow_short_context:
            print(
                f"refused: the local server gives {args.model} a {context}-token context, under {harness.MIN_CONTEXT}. "
                "Restart it with OLLAMA_CONTEXT_LENGTH=32768, or pass --allow-short-context."
            )
            return 2
        print(f"local model {args.model}: context {context if context is not None else 'unknown'}")
    if args.max_turns is None:
        args.max_turns = LOCAL_TURNS if args.provider == "local" else 30
    runner = runner or Runner(
        args.cache,
        args.cap_usd,
        args.provider,
        args.model,
        args.effort,
        args.max_turns,
        context=context,
        repeat=args.repeat,
    )
    run_metric(args, store, vocab, runner, works)
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())

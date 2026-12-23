"""`pipeline`: run the paper-to-database pipeline, or part of it, and score every stage.

    uv run pipeline stages                                   # each stage, its version, and whether it is ready
    uv run pipeline run --paper doi:10.1126/sciadv.ady9432   # one paper through every stage
    uv run pipeline run --gold                               # the dev gold papers, scored at each stage
    uv run pipeline run --all --limit 25 --cap-usd 5         # papers with a full text, paid calls capped
    uv run pipeline run --all --from link                    # reuse stored archive and extract outputs
    uv run pipeline run --paper X --to extract               # stop after extraction
    uv run pipeline sources --gold > sources.txt             # source ids to pull from the bucket first
    uv run pipeline run --index index/ --objects objects/ --paper X   # papers and files from the bucket
    uv run pipeline sources --index index/ --keys --paper X  # '<sha256> <archive path>' of the files to download
    uv run pipeline schema --out schemas/                    # JSON Schema of every contract
    uv run pipeline status                                   # what the latest run has done and is doing now

Outputs go to <root>/derived/<stage>/<version>/<paper>.json and the run report to
<root>/derived/runs/<run>.json. A run writes what it is doing, as it does it, to the log and to
<root>/derived/runs/<run>.events.jsonl (events.py). Paid calls are refused once the run has spent --cap-usd (default 0,
which replays stored answers only).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from kb.pipeline import e2e, events, legacy, runner, trace
from kb.pipeline import works as works_mod
from kb.pipeline.agent import paper, step, table_reader
from kb.pipeline.contracts import MODELS, RunReport, Work
from kb.pipeline.stage import ROOT, Budget, Context
from kb.pipeline.stages import default, resolve
from kb.pipeline.stages import structure as structure_stage
from kb.pipeline.stages.archive import release_object
from kb.pipeline.stages.extract import gold_papers
from kb.pipeline.store import Store

ARTICLE = ("article-xml", "article-pdf", "article-html")
# Every file the archive check or the extractor reads: each article form, and what the extractor
# takes as a supplement ("other" is a data file attached to the paper).
NEEDED = (*ARTICLE, "supplement", "other")


def choose(works: list[Work], papers: list[str] | None, all_: bool, gold: bool, limit: int | None) -> list[Work]:
    by_id = {w.work_id.lower(): w for w in works}
    if papers:
        missing = [p for p in papers if p.lower() not in by_id]
        if missing:
            raise SystemExit(f"not in the works list: {', '.join(missing)}")
        chosen = [by_id[p.lower()] for p in papers]
    elif gold:
        chosen = [by_id[w] for w in sorted(gold_papers()) if w in by_id]
    elif all_:
        chosen = sorted(
            (w for w in works if w.kind == "paper" and any(f.role in ARTICLE for f in w.files)), key=lambda w: w.work_id
        )
    else:
        raise SystemExit("name papers with --paper, or use --gold or --all")
    return chosen[:limit] if limit else chosen


def observed(trail: events.Trail, settings: dict[str, Any]) -> dict[str, Any]:
    """The makers of what a stage pays for (the model session, the agent runner, the PDF table
    reader), as the stages make them, each watched by the trail."""

    def session(cap: float) -> Any:
        llm = legacy.module("llm")
        cache = settings.get("cache", legacy.KB / "experiments/.cache")
        return events.watch_session(llm.Session(cache, cap, fallback=llm.FALLBACK), trail)

    def agent_runner(*args: Any) -> Any:
        return events.watch_runner(step.runner(*args), trail)

    def reader(cap: float) -> Any:
        made = table_reader.Reader(structure_stage.CACHE, cap, structure_stage.chosen_reader())
        return events.watch_reader(made, trail, table_reader.PRICES)

    return {"session": session, "agent_runner": agent_runner, "table_reader": reader}


def end_to_end(works: list[Work], stages: list, report: RunReport, store: Store) -> dict | None:
    """The end-to-end score, when the compare check exists to say what is comparison-ready."""
    if not legacy.exists("compare/compare.py") or "records" not in report.summary:
        return None
    by_name = {s.name: s for s in stages}

    def output(name: str, work: Work):
        stage = by_name[name]
        env = store.read(stage.folder, report.versions[name], work.work_id)
        return stage.output.model_validate(env.payload) if env and env.status == "ok" else None

    return e2e.score(works, output)


def table(report: RunReport) -> str:
    lines = [
        f"run {report.run_id}: {len(report.papers)} papers, {report.start} to {report.stop}, "
        f"spent ${report.spent_usd:.2f} of ${report.cap_usd:.2f}",
        "",
    ]
    lines.append("| Stage | Version | Runs | Reused | Eval | Mean metrics |")
    lines.append("|---|---|---|---|---|---|")
    for name, s in report.summary.items():
        runs = ", ".join(f"{k} {v}" for k, v in sorted(s["runs"].items()))
        evals = ", ".join(f"{k} {v}" for k, v in sorted(s["eval"]["status"].items())) or "none"
        means = ", ".join(f"{k} {v}" for k, v in s["eval"]["mean"].items() if not k.startswith("values_")) or ""
        lines.append(f"| {name} | `{report.versions[name]}` | {runs} | {s['reused']} | {evals} | {means} |")
    counts: dict[str, int] = {}
    for p in report.papers:
        for r in p.stages:
            if (
                r.status in ("stub", "error", "skipped")
                and r.reason
                and not r.reason.endswith(("stub", "skipped", "failed"))
            ):
                key = f"{r.stage} {r.status}: {r.reason}"
                counts[key] = counts.get(key, 0) + 1
    reasons = [f"{k} ({n} papers)" if n > 1 else k for k, n in sorted(counts.items())]
    if report.e2e:
        e = report.e2e
        lines += [
            "",
            f"End to end on {e['papers']} dev gold papers: e2e {e['e2e']} over the {e['cells']} result cells "
            f"the store gives a system and a metric direction for (extracted {e['extracted_share']}, "
            f"recorded {e['recorded_share']}, linked {e['linked_share']}, metric {e.get('metric_share')}, "
            f"ready {e['ready_share']}). Of all {e['all_cells']} cells, extracted {e['all_extracted_share']}, "
            f"recorded {e['all_recorded_share']}; {e['not_in_store']} are not in the store and "
            f"{e.get('undirected', 0)} have no direction there.",
        ]
    if reasons:
        lines += ["", *(f"- {x}" for x in reasons)]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pipeline", description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="command", required=True)
    sub.add_parser("stages", help="each stage, its version and whether it is ready")
    schema = sub.add_parser("schema", help="write the JSON Schema of every contract")
    schema.add_argument("--out", type=Path, required=True)
    for name in ("run", "sources"):
        p = sub.add_parser(name)
        p.add_argument("--paper", action="append", help="a work id; repeat for more")
        p.add_argument("--all", action="store_true", help="every paper with a full text")
        p.add_argument("--gold", action="store_true", help="the dev gold papers")
        p.add_argument("--limit", type=int)
        p.add_argument("--works", type=Path, default=works_mod.WORKS, help="works list built in this repository")
        p.add_argument("--index", type=Path, help="the bucket's index/ folder; used instead of --works")
    status = sub.add_parser("status", help="what a run has done and is doing now, from its events")
    status.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    status.add_argument("--run", help="a run id; the run that wrote last when not given")
    traced = sub.add_parser("trace", help="one paper's questions, answers and agent sessions, in order")
    traced.add_argument("--paper", required=True, help="a work id")
    traced.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    traced.add_argument("--run", help="a run id; the run that wrote last when not given")
    traced.add_argument("--stage", help="only this stage")
    traced.add_argument("--full", action="store_true", help="print long texts whole, not their first lines")
    run = sub.choices["run"]
    run.add_argument("--from", dest="start", default=None, help="first stage to run; earlier outputs are reused")
    run.add_argument("--to", dest="stop", default=None, help="last stage to run")
    run.add_argument("--cap-usd", type=float, default=0.0, help="spend cap for paid model calls in this run")
    run.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    run.add_argument("--force", action="store_true", help="rerun stages from --from even when current")
    run.add_argument("--workers", type=int, default=6, help="papers run at once; each is offered its share of the cap")
    run.add_argument("--beat", type=float, default=60.0, help="seconds between heartbeat lines in the log; 0 for none")
    run.add_argument("--no-trace", action="store_true", help="do not keep the questions and answers of the run")
    run.add_argument("--strict", action="store_true", help="exit 1 when any eval fails, not only on errors")
    run.add_argument("--objects", type=Path, help="folder of downloaded archive files named by sha256")
    sub.choices["sources"].add_argument(
        "--keys", action="store_true", help="print '<sha256> <archive path>' of each file (with --index)"
    )
    run.add_argument("--summary", type=Path, help="also write the report table as Markdown here")
    args = ap.parse_args(argv)

    # Papers run in threads, and the PDF renderer cannot be used from two at once: the table reader's
    # lock becomes the one the other renderers take (set here, so the structure stage's files and
    # with them its stored outputs stay as they are).
    table_reader.RENDER = paper.pdfium_lock()
    stages = default()
    if args.command == "stages":
        for s in stages:
            reason = s.ready()
            print(f"{s.name:8} {'stub' if reason else s.version():12} {reason or 'ready'}")
        return 0
    if args.command == "schema":
        args.out.mkdir(parents=True, exist_ok=True)
        for model in MODELS:
            (args.out / f"{model.__name__}.json").write_text(json.dumps(model.model_json_schema(), indent=1) + "\n")
        print(len(MODELS), "schemas")
        return 0
    if args.command == "status":
        runs = args.root / "derived" / "runs"
        path = runs / f"{args.run}{events.SUFFIX}" if args.run else events.latest(args.root)
        if path is None or not path.is_file():
            print(f"no run events under {runs}", file=sys.stderr)
            return 1
        print(events.status(events.read(path)))
        return 0
    if args.command == "trace":
        runs = args.root / "derived" / "runs"
        path = runs / f"{args.run}{trace.SUFFIX}" if args.run else trace.latest(args.root)
        if path is None or not path.is_file():
            print(f"no run trace under {runs}", file=sys.stderr)
            return 1
        print(trace.render(trace.read(path), args.paper, args.stage, args.full))
        return 0
    repository = works_mod.from_repository(args.works)
    listed = works_mod.from_index(args.index, repository) if args.index else repository
    works = choose(listed, args.paper, args.all, args.gold, args.limit)
    if args.command == "sources":
        if args.keys:
            rows = sorted(
                {(f.sha256, f.path) for w in works for f in w.files if f.role in NEEDED and getattr(f, "path", None)}
            )
            sys.stdout.write("".join(f"{sha} {path}\n" for sha, path in rows))
        else:
            ids = sorted({s for w in works for f in w.files if f.role in NEEDED for s in f.source_ids})
            sys.stdout.write("".join(f"{s}\n" for s in ids))
        return 0
    start = resolve(args.start, stages) if args.start else 0
    stop = resolve(args.stop, stages) if args.stop else len(stages) - 1
    ctx = Context(
        workdir=args.root / "work",
        budget=Budget(cap_usd=args.cap_usd),
        settings={
            "read_object": works_mod.object_reader(args.objects, release_object),
            # where an address into a packed file the archive withdrew leads now (specification, rule A31)
            "moved": works_mod.moved(args.index) if args.index else {},
        },
    )
    store = Store(args.root)
    run_id = runner.now().replace(":", "").replace("-", "")
    runs = args.root / "derived" / "runs"
    kept = None if args.no_trace else trace.Trace(runs / f"{run_id}{trace.SUFFIX}", events.now)
    trail = events.Trail(runs / f"{run_id}{events.SUFFIX}", beat=args.beat, trace=kept)
    ctx.settings.update(observed(trail, ctx.settings))
    report = runner.run(works, stages, store, ctx, start, stop, args.force, run_id, args.workers, trail)
    print(f"{runner.now()} stages done; scoring end to end", file=sys.stderr, flush=True)
    report.e2e = end_to_end(works, stages, report, store)
    path = store.write_report(report)
    text = table(report)
    print(text)
    print(f"\nreport: {path}", flush=True)
    if args.summary:
        args.summary.write_text(text + "\n")
    errors = any(r.status == "error" for p in report.papers for r in p.stages)
    failed = any(r.eval and r.eval.status == "fail" for p in report.papers for r in p.stages)
    return 1 if errors or (args.strict and failed) else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

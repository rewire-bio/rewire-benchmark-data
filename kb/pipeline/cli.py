"""`pipeline`: run the paper-to-database pipeline, or part of it, and score every stage.

    uv run pipeline stages                                   # each stage, its version, and whether it is ready
    uv run pipeline run --paper doi:10.1126/sciadv.ady9432   # one paper through every stage
    uv run pipeline run --gold                               # the dev gold papers, scored at each stage
    uv run pipeline run --all --limit 25 --cap-usd 5         # papers with a full text, paid calls capped
    uv run pipeline run --all --from link                    # reuse stored archive and extract outputs
    uv run pipeline run --paper X --to extract               # stop after extraction
    uv run pipeline sources --gold > sources.txt             # source ids to pull from the bucket first
    uv run pipeline schema --out schemas/                    # JSON Schema of every contract

Outputs go to <root>/derived/<stage>/<version>/<paper>.json and the run report to
<root>/derived/runs/<run>.json. Paid calls are refused once the run has spent --cap-usd (default 0,
which replays stored answers only).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from kb.pipeline import legacy, runner
from kb.pipeline.contracts import MODELS, RunReport, Work
from kb.pipeline.stage import ROOT, Budget, Context
from kb.pipeline.stages import default, resolve
from kb.pipeline.stages.extract import gold_papers
from kb.pipeline.store import Store

WORKS = ROOT / "data/archive/works.jsonl"
ARTICLE = ("article-xml", "article-pdf", "article-html")


def load_works(path: Path) -> list[Work]:
    if not path.is_file():
        if path != WORKS:
            raise SystemExit(f"{path} does not exist")
        build = legacy.file("works/build.py", "kb_works_build")
        works, _ = build.render(ROOT)
        path.write_text(works)
    return [Work.model_validate_json(x) for x in path.read_text().splitlines() if x.strip()]


def choose(works: list[Work], papers: list[str] | None, all_: bool, gold: bool, limit: int | None) -> list[Work]:
    by_id = {w.work_id.lower(): w for w in works}
    if papers:
        missing = [p for p in papers if p.lower() not in by_id]
        if missing:
            raise SystemExit(f"not in the works list: {', '.join(missing)}")
        chosen = [by_id[p.lower()] for p in papers]
    elif gold:
        chosen = [by_id[f"doi:{d}"] for d in sorted(gold_papers()) if f"doi:{d}" in by_id]
    elif all_:
        chosen = sorted(
            (w for w in works if w.kind == "paper" and any(f.role in ARTICLE for f in w.files)), key=lambda w: w.work_id
        )
    else:
        raise SystemExit("name papers with --paper, or use --gold or --all")
    return chosen[:limit] if limit else chosen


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
        p.add_argument("--works", type=Path, default=WORKS)
    run = sub.choices["run"]
    run.add_argument("--from", dest="start", default=None, help="first stage to run; earlier outputs are reused")
    run.add_argument("--to", dest="stop", default=None, help="last stage to run")
    run.add_argument("--cap-usd", type=float, default=0.0, help="spend cap for paid model calls in this run")
    run.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    run.add_argument("--force", action="store_true", help="rerun stages from --from even when current")
    run.add_argument("--strict", action="store_true", help="exit 1 when any eval fails, not only on errors")
    run.add_argument("--summary", type=Path, help="also write the report table as Markdown here")
    args = ap.parse_args(argv)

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
    works = choose(load_works(args.works), args.paper, args.all, args.gold, args.limit)
    if args.command == "sources":
        ids = sorted({s for w in works for f in w.files if f.role in (*ARTICLE, "supplement") for s in f.source_ids})
        sys.stdout.write("".join(f"{s}\n" for s in ids))
        return 0
    start = resolve(args.start, stages) if args.start else 0
    stop = resolve(args.stop, stages) if args.stop else len(stages) - 1
    ctx = Context(workdir=args.root / "work", budget=Budget(cap_usd=args.cap_usd))
    store = Store(args.root)
    report = runner.run(works, stages, store, ctx, start, stop, args.force)
    path = store.write_report(report)
    text = table(report)
    print(text)
    print(f"\nreport: {path}")
    if args.summary:
        args.summary.write_text(text + "\n")
    errors = any(r.status == "error" for p in report.papers for r in p.stages)
    failed = any(r.eval and r.eval.status == "fail" for p in report.papers for r in p.stages)
    return 1 if errors or (args.strict and failed) else 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

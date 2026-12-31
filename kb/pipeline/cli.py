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
    uv run pipeline run --all --to mentions                  # where every paper prints names, then:
    uv run pipeline entities --out entities/                 # the names the archive prints most, by record or none
    uv run pipeline entities --out entities/ --top 450 --curator subscription:claude-sonnet-5-5
                                                             # and an agent's verdict on those without
    uv run pipeline run --all --schema my-schema.json        # also the `rows` stage: tables as rows of that schema
    uv run pipeline database --schema my-schema.json --out papers.sqlite   # those rows as one database
    uv run pipeline curate --papers ids.txt --schema my-schema.json --out out/   # papers to a database in one go
    uv run pipeline serve --root .pipeline                   # every stored output, over MCP (serve.py)
    uv run pipeline export --root .pipeline --out extracted.sqlite --index index/
                                                             # the extracted data as one file to publish (export.py)

Outputs go to <root>/derived/<stage>/<version>/<paper>.json and the run report to
<root>/derived/runs/<run>.json. A run writes what it is doing, as it does it, to the log and to
<root>/derived/runs/<run>.events.jsonl (events.py). Paid calls are refused once the run has spent --cap-usd (default 0,
which replays stored answers only).
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kb.pipeline import corpus, corpus_pass, curate, database, e2e, events, legacy, runner, trace
from kb.pipeline import export as export_mod
from kb.pipeline import mentions as mentions_mod
from kb.pipeline import schema as schema_mod
from kb.pipeline import serve as serve_mod
from kb.pipeline import works as works_mod
from kb.pipeline.agent import harness, paper, step, table_reader
from kb.pipeline.contracts import MODELS, Mentions, RunReport, Work
from kb.pipeline.stage import ROOT, Budget, Context
from kb.pipeline.stages import default, passes, resolve
from kb.pipeline.stages import mentions as mentions_stage
from kb.pipeline.stages import structure as structure_stage
from kb.pipeline.stages.archive import release_object
from kb.pipeline.stages.extract import gold_papers
from kb.pipeline.stages.rows import RowsStage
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


def part_of(works: list[Work], part: str | None) -> list[Work]:
    """Every Nth work, for "K/N": part K of N that together hold each work once. Runs that each take
    one part can go at the same time."""
    if not part:
        return works
    k, _, n = part.partition("/")
    if not (k.isdigit() and n.isdigit() and 1 <= int(k) <= int(n)):
        raise SystemExit(f"--part must be K/N with K from 1 to N, not {part}")
    return works[int(k) - 1 :: int(n)]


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
    order = [s.name for s in stages]
    start_at = order.index(report.start) if getattr(report, "start", "") in order else 0

    def output(name: str, work: Work):
        stage = by_name[name]
        env = store.read(stage.folder, report.versions[name], work.work_id)
        if env is None and (name not in report.summary or order.index(name) < start_at):
            # a stage before the one the run started from was not run: the run used its newest
            # stored output, whatever code made it, and that is the output to score
            env = store.newest(stage.folder, work.work_id)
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


def stored_mentions(root: Path) -> list[tuple[str, Mentions]]:
    """Each work's newest stored mentions that ended ok, whatever the stage version."""
    return [(env.work_id, Mentions.model_validate(env.payload)) for env in corpus_pass.newest_mentions(root)]


def entities(
    root: Path,
    out: Path,
    top: int = 0,
    curator: str = "",
    cap_usd: float = 0.0,
    names: Callable[[], mentions_mod.Names] = mentions_stage.record_names,
    runner: Callable[..., Any] = harness.Runner,
) -> dict[str, Any]:
    """Count the stored mentions of every paper and write the tables to `out`. With `top` and a
    curator, an agent also judges the most frequent names that no record holds."""
    found = names()
    counted = corpus.count(stored_mentions(root), found)
    out.mkdir(parents=True, exist_ok=True)

    def lines(name: str, rows: list[dict[str, Any]]) -> None:
        (out / name).write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows))

    lines("records.jsonl", counted["records"])
    lines("names.jsonl", counted["names"])
    lines("doubled.jsonl", mentions_mod.doubled(found))
    summary = dict(counted["summary"])
    if top and curator:
        provider, _, model = curator.partition(":")
        store = Store(root)

        def passage(work_id: str, place: str) -> str | None:
            env = store.newest("structure", work_id)
            texts = {p["id"]: p["text"] for p in env.payload["document"]["passages"]} if env else {}
            return texts.get(place)

        asking = runner(legacy.KB / "experiments/.cache/agent", cap_usd, provider, model, max_turns=6)
        judged = corpus.curate(corpus.candidates(counted, found, top, passage), asking)
        lines("curation.jsonl", judged)
        verdicts = [j["verdict"] or "unanswered" for j in judged]
        summary["curated"] = {v: verdicts.count(v) for v in sorted(set(verdicts))}
        summary["curation_cost_usd"] = round(asking.spent, 4)
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    return summary


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="pipeline", description=__doc__.split("\n")[0])
    ap.add_argument(
        "--passes",
        action="store_true",
        help="the corpus and the passes over it in place of the stages that make records",
    )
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
        p.add_argument("--part", help="K/N: only every Nth of the chosen papers, starting at the Kth")
        p.add_argument("--works", type=Path, default=works_mod.WORKS, help="works list built in this repository")
        p.add_argument("--index", type=Path, help="the bucket's index/ folder; used instead of --works")
        p.add_argument("--without", help="only papers with no stored output of this stage at its current version")
        p.add_argument("--any-version", action="store_true", help="with --without: an output of any version counts")
    again = sub.add_parser("reindex", help="write a stage's indexes again from the outputs stored under the root")
    again.add_argument("stage")
    again.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    status = sub.add_parser("status", help="what a run has done and is doing now, from its events")
    status.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    status.add_argument("--run", help="a run id; the run that wrote last when not given")
    traced = sub.add_parser("trace", help="one paper's questions, answers and agent sessions, in order")
    traced.add_argument("--paper", required=True, help="a work id")
    traced.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    traced.add_argument("--run", help="a run id; the run that wrote last when not given")
    traced.add_argument("--stage", help="only this stage")
    traced.add_argument("--full", action="store_true", help="print long texts whole, not their first lines")
    whole = sub.add_parser("corpus", help="build a whole-corpus pass from the stored outputs of every paper")
    whole.add_argument("name", choices=[corpus_pass.NAMES, corpus_pass.GROUPS, corpus_pass.SAME])
    whole.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    ents = sub.add_parser("entities", help="the names the stored mentions print across all papers")
    ents.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    ents.add_argument("--out", type=Path, required=True, help="folder for records, names, doubled names and summary")
    ents.add_argument("--top", type=int, default=0, help="judge this many of the most frequent names with no record")
    ents.add_argument("--curator", default="", help="<provider>:<model> of the agent that judges them")
    ents.add_argument("--cap-usd", type=float, default=0.0, help="spend cap for the curation sessions")
    cur = sub.add_parser("curate", help="a list of papers and a schema file in, one database and a report out")
    cur.add_argument("--papers", type=Path, required=True, help="a file with a DOI, PMC id or arXiv id per line")
    cur.add_argument(
        "--schema",
        type=Path,
        help="the schema file whose tables are filled; without it one is proposed from the papers, written to "
        "<out>/schema.json and filled (edit that file and run again to change it)",
    )
    cur.add_argument("--want", default="", help="with no --schema: what you want from the papers, in a sentence")
    cur.add_argument("--out", type=Path, required=True, help="folder for the files, the database and the report")
    cur.add_argument(
        "--model",
        default="subscription:claude-sonnet-5-5",
        help="the reader of tables, as <provider>:<model>, unless PIPELINE_ROWS is set",
    )
    cur.add_argument("--cap-usd", type=float, default=5.0, help="spend cap for paid model calls")
    cur.add_argument("--workers", type=int, default=1)
    cur.add_argument(
        "--supplements",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="also read each paper's supplementary files (spreadsheets, delimited and text files, PDFs); "
        "--no-supplements reads the article alone",
    )
    cur.add_argument(
        "--supplement-rows",
        type=int,
        default=curate.SUPPLEMENT_ROWS,
        help="a supplementary table that gives more rows than this is left out of the database; 0 keeps all",
    )
    cur.add_argument(
        "--figures",
        action="store_true",
        help="also read the values each paper's figures print and fit them to the schema (about 90 s a paper)",
    )
    cur.add_argument(
        "--knowledge",
        default="",
        help="a knowledge base of papers already read, which the session that joins names may ask: the address "
        "of a server that offers the read API (https://.../), or a pipeline root on this machine",
    )
    cur.add_argument("--index", type=Path, help="with --knowledge <root>: the bucket's index/ folder")
    base = sub.add_parser("database", help="the stored rows of a schema as one SQLite file")
    base.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    base.add_argument("--schema", type=Path, required=True, help="the schema file the rows were made with")
    base.add_argument("--out", type=Path, required=True, help="the SQLite file to write")
    base.add_argument("--rows", type=Path, help="also write one JSONL file of rows per paper to this folder")
    base.add_argument("--same", type=Path, help="a file of names that are one entity (curate's same-names.json)")
    run = sub.choices["run"]
    run.add_argument("--schema", type=Path, help="a schema file: adds the rows stage, which fills its tables")
    run.add_argument(
        "--text",
        action="store_true",
        help="with --schema: read a paper whose tables gave no row for the records its running text states",
    )
    run.add_argument(
        "--schema-only",
        action="store_true",
        help="with --schema: run only the rows stage and the stages it reads (archive, structure)",
    )
    run.add_argument(
        "--figures",
        action="store_true",
        help="with --schema: also fit the values the extraction read from figures and from tables with no stored cells",
    )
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
    sub.choices["sources"].add_argument("--root", type=Path, default=ROOT / ".pipeline")
    sub.choices["sources"].add_argument(
        "--keys", action="store_true", help="print '<sha256> <archive path>' of each file (with --index)"
    )
    run.add_argument("--summary", type=Path, help="also write the report table as Markdown here")
    tabled = sub.add_parser("tables", help="write each stored output's Parquet tables beside its envelope")
    tabled.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    tabled.add_argument("--again", action="store_true", help="build every table anew, not only the missing ones")
    tabled.add_argument("--check", action="store_true", help="make the rows again and compare; writes nothing")
    tabled.add_argument("--sample", type=int, default=0, help="with --check, only this many outputs a folder")
    served = sub.add_parser("serve", help="serve every stored stage output over the Model Context Protocol")
    served.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    served.add_argument("--transport", choices=["stdio", "streamable-http"], default="stdio")
    served.add_argument(
        "--host", default="127.0.0.1", help="on a host other machines reach, the text of archived files is left out"
    )
    served.add_argument("--port", type=int, default=8765)
    served.add_argument("--index", type=Path, help="the bucket's index/ folder, for the operations over the archive")
    exported = sub.add_parser("export", help="write the extracted data of a root as one SQLite file to publish")
    exported.add_argument("--root", type=Path, default=ROOT / ".pipeline")
    exported.add_argument("--out", type=Path, required=True)
    exported.add_argument("--index", type=Path, help="the bucket index folder; only the works it lists are exported")
    args = ap.parse_args(argv)
    if args.command == "export":
        print(json.dumps(export_mod.export(args.root, args.out, runner.commit(), args.index, runner.now()), indent=1))
        return 0
    if args.command == "tables":
        from kb.pipeline import tables as tables_mod

        if args.check:
            seen = tables_mod.check(args.root, args.sample)
            print(json.dumps(seen, indent=1))
            return 1 if seen["wrong"] else 0
        print(json.dumps(tables_mod.build(args.root, args.again), indent=1))
        return 0
    if args.command == "serve":
        return serve_mod.serve(args.root, args.transport, args.host, args.port, args.index)

    # Papers run in threads, and the PDF renderer cannot be used from two at once: the table reader's
    # lock becomes the one the other renderers take (set here, so the structure stage's files and
    # with them its stored outputs stay as they are).
    table_reader.RENDER = paper.pdfium_lock()
    stages = passes() if args.passes else default()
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
    if args.command == "reindex":
        listed, left = Store(args.root).reindex(stages[resolve(args.stage, stages)].folder)
        print(f"{listed} outputs listed" + (f"; left alone, gzipped: {', '.join(left)}" if left else ""))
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
    if args.command == "curate":
        prior_rows = os.environ.get("PIPELINE_ROWS")
        prior_provider = os.environ.get("LLM_PROVIDER")
        os.environ.setdefault("PIPELINE_ROWS", args.model)
        provider_prefix = args.model.split(":", 1)[0] if ":" in args.model else ""
        if args.figures and provider_prefix in ("", "subscription"):
            os.environ.setdefault("LLM_PROVIDER", "subscription")
        try:
            done = curate.curate(
                args.papers, args.schema, args.out, main, cap_usd=args.cap_usd, workers=args.workers, wanted=args.want,
                supplements=args.supplements, supplement_rows=args.supplement_rows, figures=args.figures,
                knowledge=args.knowledge, index=args.index,
            )  # fmt: skip
        finally:
            if prior_rows is None:
                os.environ.pop("PIPELINE_ROWS", None)
            else:
                os.environ["PIPELINE_ROWS"] = prior_rows
            if prior_provider is None:
                os.environ.pop("LLM_PROVIDER", None)
            else:
                os.environ["LLM_PROVIDER"] = prior_provider
        print(json.dumps(done, indent=1))
        print((args.out / "report.md").read_text())
        return 0 if done["rows"] else 1
    if args.command == "database":
        schema, sha = schema_mod.load(args.schema)
        papers = database.stored_rows(args.root, sha)
        same = json.loads(args.same.read_text()) if args.same else []
        held = database.write(schema, papers, args.out, same)
        if args.rows:
            database.export(papers, args.rows)
        print(json.dumps(held))
        return 0
    if args.command == "corpus":
        if args.name == corpus_pass.GROUPS:
            print(json.dumps(corpus_pass.groups(args.root), indent=1))
            return 0
        if args.name == corpus_pass.SAME:
            from kb.pipeline.stages import embed as embed_stage

            picked = embed_stage.chosen()
            if picked is None:
                raise SystemExit("set PIPELINE_EMBEDDER=fastembed:<model> to build the corpus same pass")
            fn, name = embed_stage.fastembed(picked[1])
            print(json.dumps(corpus_pass.same(args.root, fn, name), indent=1))
            return 0
        print(json.dumps(corpus_pass.names(args.root, mentions_stage.record_names), indent=1))
        return 0
    if args.command == "entities":
        print(json.dumps(entities(args.root, args.out, args.top, args.curator, args.cap_usd), indent=1))
        return 0
    repository = works_mod.from_repository(args.works)
    listed = works_mod.from_index(args.index, repository) if args.index else repository
    works = part_of(choose(listed, args.paper, args.all, args.gold, args.limit), args.part)
    if args.without:
        # After the part is taken, so a run that continues an earlier one keeps that run's parts.
        done = stages[resolve(args.without, stages)]
        held = Store(args.root)
        versions = [done.version()]
        if args.any_version:
            versions = sorted(p.name for p in (args.root / "derived" / done.folder).glob("*") if p.is_dir())
        works = [w for w in works if not any(held.path(done.folder, v, w.work_id).is_file() for v in versions)]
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
    if args.schema:
        stages.append(RowsStage(args.schema, figures=args.figures, text=args.text))
        if args.start == "rows" or args.schema_only:
            # a run of the rows stage alone needs only the stages it reads, and theirs
            needed = {"rows"}
            for stage in reversed(stages):
                if stage.name in needed:
                    needed.update(stage.needs)
            stages = [s for s in stages if s.name in needed]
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

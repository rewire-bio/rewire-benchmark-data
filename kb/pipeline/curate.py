"""A list of papers and a schema file in, one database out (`pipeline curate`).

The steps, each of which exists on its own and is only joined here:

1. collect  each paper's files, by the archive agent's open sources (`kb/archive_agent`), with no
            model and no upload: a DOI, PMC id or arXiv id per line of the list
2. run      the stages `archive`, `structure` and `rows` over those papers, under `<out>/root`
3. write    the rows as one SQLite file and one JSONL file per paper, and a report of what each
            paper gave and what failed

With no schema file, step 2 first proposes one from the tables the papers print
(`kb/pipeline/agent/propose.py`) and writes it to `<out>/schema.json`; edit that file and run again
to fill the edited schema.

Everything is kept under `<out>`, and a second run takes up where the first stopped: a paper
collected before is not fetched again (one not found before is asked for again), and a stage
output already stored is reused.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kb.pipeline import database, export
from kb.pipeline import schema as schema_mod
from kb.pipeline.agent import table_reader
from kb.pipeline.contracts import Rows

ARTICLE = ("article-xml", "article-html", "article-pdf")
SUPPLEMENT = "supplement"
FIGURE = "figure"  # the origin of a value the extraction read from a figure
READ = (
    ".xlsx",
    ".xls",
    ".csv",
    ".tsv",
    ".txt",
    ".zip",
    ".docx",
    ".xml",
    ".html",
    ".pdf",
)  # a PDF needs the table reader
SUPPLEMENT_ROWS = 200  # a supplementary table that gives more rows is a full listing, left out of the database
SUPPLEMENT_BYTES = 25_000_000  # a larger supplement is a data release, not a table of the paper
COLUMNS = ("paper", "collected", "tables", "tables with records", "rows", "rows lacking a required field")

Archive = Callable[[str, Path], dict[str, Any]]
Run = Callable[[list[str]], int]
Propose = Callable[[list[tuple[str, Any]], str, float], schema_mod.Schema | None]
Same = Callable[[dict[str, list[dict[str, Any]]], list[tuple[str, str]], float], list[dict[str, Any]]]


def requests(path: Path) -> list[str]:
    """The papers of a list file: one id per line; blank lines and lines starting with # are left out."""
    lines = [line.strip() for line in Path(path).read_text().splitlines()]
    return list(dict.fromkeys(line for line in lines if line and not line.startswith("#")))


def from_open_sources(request: str, out: Path) -> dict[str, Any]:
    """The archive agent's first stage for one paper, with no model, browser or upload: its manifest."""
    from kb.archive_agent import agent

    asked = argparse.Namespace(paper=request, out=str(out), works=None, cap_usd=0.0, no_browser=True, no_repos=True,
                               upload=False, upload_id="curate", requested_by="pipeline curate")  # fmt: skip
    agent.cmd_stage(asked)
    return json.loads((out / "manifest.json").read_text())


def wanted_file(role: str, name: str, size: int, supplements: bool) -> bool:
    """Whether a fetched file is handed to the pipeline: the article always; with `supplements`, a
    supplementary file of a kind the pipeline reads, up to SUPPLEMENT_BYTES."""
    if role in ARTICLE:
        return True
    return supplements and role == SUPPLEMENT and name.lower().endswith(READ) and size <= SUPPLEMENT_BYTES


def collect(papers: list[str], out: Path, archive: Archive, supplements: bool = False) -> list[dict[str, Any]]:
    """Fetch each paper not fetched before. Writes `works.jsonl` and `objects/<sha256>` under `out`
    and returns one line per paper: {request, status, work_id, title, reason}."""
    objects = out / "objects"
    objects.mkdir(parents=True, exist_ok=True)
    found, works = [], []
    for request in papers:
        folder = out / "collect" / re.sub(r"[^A-Za-z0-9._-]+", "_", request)
        stored = folder / "manifest.json"
        kept = json.loads(stored.read_text()) if stored.is_file() else {}
        try:
            # a paper not found the last time is asked for again: the failure may have been the network's
            manifest = kept if kept.get("status") == "archived" else archive(request, folder)
        except Exception as error:  # one paper's failure must not stop the others
            manifest = {"status": "error", "reason": f"{type(error).__name__}: {error}"}
        files = []
        for f in manifest.get("files") or []:
            source = folder / f["key"]
            if not wanted_file(f["role"], source.name, f["bytes"], supplements) or not source.is_file():
                continue
            if not (objects / f["sha256"]).is_file():
                shutil.copyfile(source, objects / f["sha256"])
            media = mimetypes.guess_type(source.name)[0] or "application/octet-stream"
            files.append({"sha256": f["sha256"], "role": f["role"], "media_type": media, "bytes": f["bytes"],
                          "source_ids": []})  # fmt: skip
        status = manifest.get("status", "error")
        if status == "archived" and not files:
            status, manifest["reason"] = "not_found", "no article file among the files fetched"
        line = {"request": request, "status": status, "work_id": manifest.get("work_id"),
                "title": manifest.get("title") or "", "reason": manifest.get("reason") or ""}  # fmt: skip
        found.append(line)
        if status == "archived" and line["work_id"] not in {w["work_id"] for w in works}:
            works.append({"work_id": line["work_id"], "kind": "paper", "title": line["title"], "files": files})
    (out / "works.jsonl").write_text("".join(json.dumps(w) + "\n" for w in works))
    return found


def without_listings(rows: list[Any], out: Path, most: int) -> tuple[list[Any], list[tuple[str, str, int]]]:
    """The rows without those of each supplementary table that gave more than `most` rows, and the
    tables left out as (paper, table, rows). An article prints what it found; a supplement often
    lists everything that was tested, thousands of rows to a table. `most` 0 keeps every row."""
    works = [json.loads(line) for line in (out / "works.jsonl").read_text().splitlines()]
    extra = {f["sha256"] for w in works for f in w["files"] if f["role"] == SUPPLEMENT}
    kept, left = [], []
    for paper in rows:
        by_table: dict[str, list[Any]] = {}
        for row in paper.rows:
            by_table.setdefault(row.source_table, []).append(row)
        dropped = set()
        for table, held in by_table.items():
            files = {a.file for row in held for value in row.fields.values() for a in value.printed_at}
            if most and len(held) > most and files and files <= extra:
                dropped.add(table)
                left.append((paper.work_id, table, len(held)))
        keep = [row for row in paper.rows if row.source_table not in dropped]
        kept.append(paper.model_copy(update={"rows": keep}) if dropped else paper)
    return kept, left


def latest_report(root: Path) -> dict[str, Any]:
    reports = sorted(p for p in (root / "derived" / "runs").glob("*.json") if p.name.count(".") == 1)
    return json.loads(reports[-1].read_text()) if reports else {"papers": []}


def report(collected: list[dict[str, Any]], run: dict[str, Any], held: dict[str, int], out: Path) -> str:
    """The report as Markdown: totals, one line per paper, and each failure with its reason."""
    by_work = {p["work_id"]: {s["stage"]: s for s in p["stages"]} for p in run.get("papers", [])}
    lines, failures = [], []
    for paper in collected:
        stages = by_work.get(paper["work_id"] or "", {})
        name = paper["work_id"] or paper["request"]
        tables, *rest = (
            ((stages.get(stage, {}).get("eval") or {}).get("metrics") or {}).get(metric, "")
            for stage, metric in (("structure", "tables"), ("rows", "tables_with_records"), ("rows", "rows"),
                                  ("rows", "rows_without_a_required_field"))
        )  # fmt: skip
        lines.append([name, paper["status"], tables, *rest])
        if paper["status"] != "archived":
            failures.append(f"- {name}: not collected ({paper['status']}). {paper['reason']}".rstrip())
        for stage in stages.values():
            if stage["status"] != "ok":
                failures.append(
                    f"- {name}: stage {stage['stage']} {stage['status']}. {stage.get('reason', '')}".rstrip()
                )
        if paper["status"] == "archived" and stages and not rest[1]:
            why = "prints no table in the files collected" if tables == 0 else "has no table that holds a record"
            failures.append(f"- {name}: {why}, and no record was read from its text, so it gave no rows.")
    got = sum(1 for line in lines if line[4])
    text = [
        f"# Curation report: {out.name}",
        "",
        f"{len(collected)} papers asked for, {sum(p['status'] == 'archived' for p in collected)} collected, "
        f"{got} gave rows. The database holds {held.get('rows', 0)} rows and {held.get('entities', 0)} entities.",
        "",
        "| " + " | ".join(COLUMNS) + " |",
        "|" + "---|" * len(COLUMNS),
        *("| " + " | ".join(str(cell) for cell in line) + " |" for line in lines),
    ]
    if failures:
        text += ["", "## What failed or gave nothing", "", *failures]
    return "\n".join(text) + "\n"


def by_the_reader(papers: list[tuple[str, Any]], wanted: str, cap_usd: float) -> schema_mod.Schema | None:
    """A schema proposed by the agent that reads tables (PIPELINE_ROWS)."""
    from kb.pipeline import legacy
    from kb.pipeline.agent import propose, step
    from kb.pipeline.stages import rows

    agent = rows.chosen()
    if agent is None:
        return None
    return propose.propose(papers, step.runner(*agent, legacy.KB / "experiments/.cache/agent", cap_usd), wanted)


def said_by_the_reader(
    kinds: dict[str, list[dict[str, Any]]], defined: list[tuple[str, str]], cap_usd: float, knowledge: Any = None
) -> list[dict[str, Any]]:
    """The names that denote one thing, said by the agent that reads tables (PIPELINE_ROWS)."""
    from kb.pipeline import legacy
    from kb.pipeline.agent import same, step
    from kb.pipeline.stages import rows

    agent = rows.chosen()
    if agent is None:
        return []
    runner = step.runner(*agent, legacy.KB / "experiments/.cache/agent", cap_usd)
    return same.groups(kinds, defined, runner, knowledge)


def defined_in(
    root: Path, collected: list[dict[str, Any]], kinds: dict[str, list[dict[str, Any]]]
) -> list[tuple[str, str]]:
    """The short forms the collected papers spell out, kept when the short or the long form is a name."""
    from kb.pipeline.agent.blocks import squash
    from kb.pipeline.mentions import abbreviations
    from kb.pipeline.store import Store

    held = {squash(n["name"]) for names in kinds.values() for n in names}
    stored, found = Store(root), set()
    for paper in collected:
        env = stored.newest("structure", paper["work_id"]) if paper["status"] == "archived" else None
        for passage in env.payload["document"]["passages"] if env is not None and env.status == "ok" else []:
            found |= {p for p in abbreviations(passage["text"]) if squash(p[0]) in held or squash(p[1]) in held}
    return sorted(found)


def same_names(
    out: Path, schema: schema_mod.Schema, rows: list[Any], collected: list[dict[str, Any]], same: Same, cap_usd: float
) -> list[dict[str, Any]]:
    """The groups of names that are one entity: `<out>/same-names.json`, kept when it is there and
    every current entity key was already seen (a person may have edited it), else extended or
    rebuilt over the names the rows hold."""
    from kb.pipeline.agent.blocks import squash

    path = out / "same-names.json"
    seen_path = out / "same-names.seen.json"
    kinds = database.names(schema, rows)
    current = sorted(
        {f"{kind}:{squash(n['name'])}" for kind, listed in kinds.items() for n in listed if squash(n["name"])}
    )
    if path.is_file():
        if not seen_path.is_file():
            return json.loads(path.read_text())
        prior = set(json.loads(seen_path.read_text()))
        if set(current) <= prior:
            return json.loads(path.read_text())
    groups = same(kinds, defined_in(out / "root", collected, kinds), cap_usd) if kinds else []
    path.write_text(json.dumps(groups, indent=1, ensure_ascii=False) + "\n")
    seen_path.write_text(json.dumps(current, indent=1, ensure_ascii=False) + "\n")
    return groups


def table_reader_model(spec: str) -> str:
    """Translate PIPELINE_ROWS provider format into a table_reader model id."""
    if spec.startswith("openrouter:"):
        return spec.removeprefix("openrouter:")
    if spec.startswith("anthropic:"):
        rest = spec.removeprefix("anthropic:")
        for candidate in (f"anthropic/{rest}", f"anthropic/{rest.replace('-5-5', '-5.5')}"):
            if candidate in table_reader.PRICES:
                return candidate
        return f"anthropic/{rest}"
    return spec


def proposed(
    out: Path, collected: list[dict[str, Any]], run: Run, wanted: str, propose: Propose, cap_usd: float
) -> Path:
    """The schema file of a run given none: `<out>/schema.json`, kept when it is there (a person may
    have edited it), else proposed from the tables the collected papers print."""
    path = out / "schema.json"
    if path.is_file():
        return path
    from kb.pipeline.contracts import Structured
    from kb.pipeline.store import Store

    struct_cap = str(cap_usd) if table_reader.priced(os.environ.get("PIPELINE_TABLE_READER", "")) else "0"
    run(["run", "--works", str(out / "works.jsonl"), "--objects", str(out / "objects"), "--root", str(out / "root"),
         "--all", "--to", "structure", "--cap-usd", struct_cap])  # fmt: skip
    stored = Store(out / "root")
    papers = []
    for paper in collected:
        env = stored.newest("structure", paper["work_id"]) if paper["status"] == "archived" else None
        if env is not None and env.status == "ok":
            papers.append((paper["title"] or paper["work_id"], Structured.model_validate(env.payload).document))
    schema = propose(papers, wanted, cap_usd) if any(d.tables for _, d in papers) else None
    if schema is None:
        raise SystemExit("no schema could be proposed: no collected paper prints a table, or no reader is set")
    path.write_text(json.dumps(schema.model_dump(exclude_defaults=True), indent=1) + "\n")
    return path


def graphed(out: Path, schema: schema_mod.Schema, rows: list[Rows], groups: list[dict[str, Any]]) -> str:
    """Write the run's knowledge graph tables to `<out>/graph` and return the report's lines on them."""
    from kb.pipeline import graph

    listed = out / "works.jsonl"
    works = [json.loads(line) for line in listed.read_text().splitlines()] if listed.is_file() else []

    def original(sha256: str) -> bytes | None:
        path = out / "objects" / sha256
        return path.read_bytes() if path.is_file() else None

    try:
        tables = graph.build(schema, rows, works, groups)
        held = graph.write(tables, out / "graph", schema)
        loose, checked = graph.loose(tables), graph.check(tables, original)
    except Exception as error:  # the database is written: a graph that fails must not cost the report
        return f"\nThe knowledge graph was not written ({type(error).__name__}: {error}).\n"
    statements = sum(n for name, n in held.items() if name.startswith(graph.STATEMENT))
    text = (
        f"\nThe knowledge graph is in graph/, one Parquet file for each table: {held['work']} works, "
        f"{held['entity']} entities, {statements} statements, {held['evidence']} lines of evidence and "
        f"{held['mapping']} mappings. {checked['resolve']} of {checked['addresses']} addresses print in the archived "
        f"file what the evidence holds; {checked['without_address']} lines of evidence have no address "
        "(a value the reader gave from a caption or the text, or one only a figure shows).\n"
    )
    if loose:
        text += f"\n{len(loose)} ids in the graph point at no row (the first of them):\n\n"
        text += "".join(f"- {line}\n" for line in loose[:20])
    if checked["wrong"]:
        text += "\nAddresses that do not print what the evidence holds (the first of them):\n\n"
        text += "".join(f"- {statement}, {field}: {reason}\n" for statement, field, reason in checked["wrong"])
    return text


def curate(papers: Path, schema_file: Path | None, out: Path, run: Run, archive: Archive = from_open_sources,
           cap_usd: float = 5.0, workers: int = 1, wanted: str = "",
           propose: Propose = by_the_reader, same: Same = said_by_the_reader,
           supplements: bool = True, supplement_rows: int = SUPPLEMENT_ROWS,
           figures: bool = False, knowledge: str = "", index: Path | None = None) -> dict[str, Any]:  # fmt: skip
    """The whole path. `run` is the pipeline's own command line (`kb.pipeline.cli.main`). With no
    schema file, one is proposed from the papers and written to `<out>/schema.json` first."""
    out.mkdir(parents=True, exist_ok=True)
    prior_reader = os.environ.get("PIPELINE_TABLE_READER")
    translated = table_reader_model(os.environ.get("PIPELINE_ROWS", ""))
    if prior_reader is None and table_reader.priced(translated):
        # a PDF's tables are read by the reader of tables, or a PDF gives none
        os.environ["PIPELINE_TABLE_READER"] = translated
    try:
        return _curate_inner(
            papers, schema_file, out, run, archive, cap_usd, workers, wanted,
            propose, same, supplements, supplement_rows, figures, knowledge, index,
        )  # fmt: skip
    finally:
        if prior_reader is None:
            os.environ.pop("PIPELINE_TABLE_READER", None)
        else:
            os.environ["PIPELINE_TABLE_READER"] = prior_reader


def _spent_since(root: Path, prior_runs: set[str]) -> float:
    """Sum spent USD reported by any run reports written under `root` after `prior_runs`."""
    runs_dir = root / "derived" / "runs"
    if not runs_dir.is_dir():
        return 0.0
    total = 0.0
    for path in runs_dir.glob("*.json"):
        if path.name.count(".") != 1 or path.name in prior_runs:
            continue
        data = json.loads(path.read_text())
        total += float(data.get("spent_usd") or 0.0)
    return total


def _curate_inner(
    papers: Path, schema_file: Path | None, out: Path, run: Run, archive: Archive,
    cap_usd: float, workers: int, wanted: str, propose: Propose, same: Same,
    supplements: bool, supplement_rows: int, figures: bool, knowledge: str, index: Path | None,
) -> dict[str, Any]:  # fmt: skip
    collected = collect(requests(papers), out, archive, supplements)
    root = out / "root"
    runs_dir = root / "derived" / "runs"
    prior_runs = {p.name for p in runs_dir.glob("*.json")} if runs_dir.is_dir() else set()
    remaining = max(0.0, cap_usd)
    if schema_file is None:
        schema_file = proposed(out, collected, run, wanted, propose, remaining)
        remaining = max(0.0, cap_usd - _spent_since(root, prior_runs))
    schema, sha = schema_mod.load(schema_file)
    if any(p["status"] == "archived" for p in collected):
        run(["run", "--works", str(out / "works.jsonl"), "--objects", str(out / "objects"), "--root", str(root),
             "--all", "--schema", str(schema_file), "--schema-only", "--text", "--workers", str(workers),
             "--cap-usd", str(remaining), *(["--figures"] if figures else [])])  # fmt: skip
        remaining = max(0.0, cap_usd - _spent_since(root, prior_runs))
    rows, left = without_listings(database.stored_rows(root, sha), out, supplement_rows)
    if knowledge:  # the session that joins names may ask a knowledge base of papers already read
        from kb.pipeline.agent import knowledge as knowledge_mod

        asked, alone = knowledge_mod.opened(knowledge, index), same
        same = lambda kinds, defined, cap: alone(kinds, defined, cap, asked)  # type: ignore[call-arg]  # noqa: E731
    try:
        groups, unjoined = same_names(out, schema, rows, collected, same, remaining), ""
    except Exception as error:  # the rows are read: a naming session that fails must not cost the database
        groups, unjoined = [], f"{type(error).__name__}: {error}"
    held = database.write(schema, rows, out / f"{schema.name}.sqlite", groups)
    stored = root / "derived" / export.SAME / f"{schema.name}.json"  # where `pipeline export` reads the groups
    stored.parent.mkdir(parents=True, exist_ok=True)
    stored.write_text(json.dumps(groups, indent=1, ensure_ascii=False) + "\n")
    database.export(rows, out / "rows")
    text = report(collected, latest_report(root), held, out) + graphed(out, schema, rows, groups)
    if unjoined:
        text += f"\nNames that denote one thing were not joined: the session failed ({unjoined}). Run again to retry.\n"
    if groups:
        joined = sum(len(g["names"]) for g in groups)
        text += f"\n{joined} names were joined into {len(groups)} entities (same-names.json, which you can edit):\n\n"
        text += "".join(f"- {g['kind']}: {' = '.join(g['names'])}. {g.get('why', '')}".rstrip() + "\n" for g in groups)
    drawn = sum(any(v.origin == FIGURE for v in row.fields.values()) for paper in rows for row in paper.rows)
    if drawn:
        text += (
            f"\n{drawn} rows hold a value read from a figure, which no table or sentence prints: `origin` is "
            f"`{FIGURE}` for those values in the `source` table. Check them against the figure.\n"
        )
    if left:
        text += (
            f"\n{len(left)} supplementary tables gave more than {supplement_rows} rows each and were left out of "
            f"the database as full listings ({sum(n for _, _, n in left)} rows; --supplement-rows 0 keeps them):\n\n"
        )
        text += "".join(f"- {work_id}: table {table}, {n} rows\n" for work_id, table, n in left)
    (out / "report.md").write_text(text)
    return {"database": str(out / f"{schema.name}.sqlite"), "report": str(out / "report.md"),
            "schema": str(schema_file), **held,
            "collected": sum(p["status"] == "archived" for p in collected), "asked": len(collected)}  # fmt: skip

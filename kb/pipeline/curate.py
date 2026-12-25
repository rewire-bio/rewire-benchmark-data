"""A list of papers and a schema file in, one database out (`pipeline curate`).

The steps, each of which exists on its own and is only joined here:

1. collect  each paper's files, by the archive agent's open sources (`kb/archive_agent`), with no
            model and no upload: a DOI, PMC id or arXiv id per line of the list
2. run      the stages `archive`, `structure` and `rows` over those papers, under `<out>/root`
3. write    the rows as one SQLite file and one JSONL file per paper, and a report of what each
            paper gave and what failed

Everything is kept under `<out>`, and a second run takes up where the first stopped: a paper
already collected is not fetched again, and a stage output already stored is reused.
"""

from __future__ import annotations

import argparse
import json
import mimetypes
import re
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kb.pipeline import database
from kb.pipeline import schema as schema_mod

ARTICLE = ("article-xml", "article-html", "article-pdf")
COLUMNS = ("paper", "collected", "tables", "tables with records", "rows", "rows lacking a required field")

Archive = Callable[[str, Path], dict[str, Any]]
Run = Callable[[list[str]], int]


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


def collect(papers: list[str], out: Path, archive: Archive) -> list[dict[str, Any]]:
    """Fetch each paper not fetched before. Writes `works.jsonl` and `objects/<sha256>` under `out`
    and returns one line per paper: {request, status, work_id, title, reason}."""
    objects = out / "objects"
    objects.mkdir(parents=True, exist_ok=True)
    found, works = [], []
    for request in papers:
        folder = out / "collect" / re.sub(r"[^A-Za-z0-9._-]+", "_", request)
        stored = folder / "manifest.json"
        try:
            manifest = json.loads(stored.read_text()) if stored.is_file() else archive(request, folder)
        except Exception as error:  # one paper's failure must not stop the others
            manifest = {"status": "error", "reason": f"{type(error).__name__}: {error}"}
        files = []
        for f in manifest.get("files") or []:
            source = folder / f["key"]
            if f["role"] not in ARTICLE or not source.is_file():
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
        if tables == 0:
            failures.append(f"- {name}: prints no table in the files collected, so it gave no rows.")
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


def curate(papers: Path, schema_file: Path, out: Path, run: Run, archive: Archive = from_open_sources,
           cap_usd: float = 5.0, workers: int = 1) -> dict[str, Any]:  # fmt: skip
    """The whole path. `run` is the pipeline's own command line (`kb.pipeline.cli.main`)."""
    schema, sha = schema_mod.load(schema_file)
    out.mkdir(parents=True, exist_ok=True)
    collected = collect(requests(papers), out, archive)
    root = out / "root"
    if any(p["status"] == "archived" for p in collected):
        run(["run", "--works", str(out / "works.jsonl"), "--objects", str(out / "objects"), "--root", str(root),
             "--all", "--schema", str(schema_file), "--schema-only", "--workers", str(workers),
             "--cap-usd", str(cap_usd)])  # fmt: skip
    rows = database.stored_rows(root, sha)
    held = database.write(schema, rows, out / f"{schema.name}.sqlite")
    database.export(rows, out / "rows")
    text = report(collected, latest_report(root), held, out)
    (out / "report.md").write_text(text)
    return {"database": str(out / f"{schema.name}.sqlite"), "report": str(out / "report.md"), **held,
            "collected": sum(p["status"] == "archived" for p in collected), "asked": len(collected)}  # fmt: skip

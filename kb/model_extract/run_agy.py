#!/usr/bin/env python3
"""Run the Antigravity CLI (agy, headless) as a coding agent on each paper.

Each paper's archived files are copied into an empty scratch directory with the answer schema;
agy is asked to write results.json. The answer is then checked, converted and scored exactly as
the other arms. agy runs on the Gemini API key (`modelProvider: gemini`), so its usage is billed
to the same key and priced from the usage agy reports.

Usage:
    python kb/model_extract/run_agy.py --model gemini-3.8-flash --out <dir> --store <dir> --scratch <dir>
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import hashlib
import io
import json
import os
import shutil
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from common import PAPERS_PATH, detect_fetch_refused, load_selected_papers, read_archive_bytes  # noqa: E402
from model_extract import prompts  # noqa: E402
from model_extract.client import PRICES, cost_usd, read_api_key  # noqa: E402
from model_extract.convert import build_outputs  # noqa: E402
from model_extract.expand import expand_and_check  # noqa: E402
from model_extract.inputs import Unit, units_for_bytes  # noqa: E402

AGY_VERSION = "agy-v1"
PAPER_TIMEOUT_S = 1800

ANSWER_SCHEMA = {
    "type": "object",
    "properties": {
        "tables": prompts.TABLE_SCHEMA["properties"]["tables"],
        "text_results": prompts.TABLE_SCHEMA["properties"]["text_results"],
        "sheets": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {"file": {"type": "string"}, "sheet": {"type": "string"}, **prompts.GRID_SCHEMA["properties"]},
                "required": ["file", "sheet", "blocks"],
            },
        },
    },
    "required": ["tables", "text_results", "sheets"],
}

TASK = f"""\
This directory holds the archived files of one scientific paper (in `paper/`) and
`answer_schema.json`. Extract every reported result and write them to `results.json` in this
directory, following answer_schema.json exactly.

{prompts._RESULT_RULES}
Tables in PDF or markup files go in "tables". {prompts.TABLE_SYSTEM_PROMPT.split('How to answer:', 1)[1]}
Spreadsheets and delimited files (.xlsx, .csv, .tsv) go in "sheets": one entry per sheet with
the file path relative to `paper/`, the sheet name (for a .csv or .tsv, the file name) and the
blocks of results by cell address. {prompts.GRID_SYSTEM_PROMPT.split('How to answer, per block of results in the sheet (most sheets have one block; a sheet with', 1)[1]}
Use the file paths relative to `paper/` in every "file" field, and PDF page numbers counted
from 1. A program checks every value against the page or table it names, so copy values exactly.
You may write and run scripts to read the files. Do not use the network. When results.json is
written, reply DONE.
"""


def _ext(raw: bytes, media_type: str) -> str:
    if raw[:5] == b"%PDF-":
        return ".pdf"
    if raw[:2] == b"PK":
        return ".xlsx" if b"xl/" in raw[:4000] or "spreadsheet" in media_type else ".zip"
    if "xml" in media_type:
        return ".xml"
    return ".html"


def _units_by_file(raw: bytes, sid: str, key: str, fname: str, scratch: Path) -> list[Unit]:
    return units_for_bytes(raw, fname, key, sid, scratch)


def _check_answer(units: list[Unit], ans: dict[str, Any]) -> tuple[list[dict], collections.Counter, int]:
    """Route an agy answer to the same check as the other arms, unit by unit."""
    drops: collections.Counter[str] = collections.Counter()
    kept: list[dict] = []
    returned = 0
    by_file: dict[str, list[Unit]] = collections.defaultdict(list)
    for u in units:
        by_file[u.file].append(u)

    def norm(f: str) -> str:
        return str(f or "").replace("paper/", "", 1).lstrip("./")

    # Tables and text: one merged unit per file, holding every page's text (PDF) or the whole
    # markup text, so the check searches the page or document the answer names.
    merged: dict[str, Unit] = {}
    for f, us in by_file.items():
        tus = [u for u in us if u.kind == "table"]
        if not tus:
            continue
        texts: dict[str, str] = {}
        for u in tus:
            for k, v in u.check_texts.items():
                texts[k] = texts.get(k, "") + "\n" + v if k == "" else v
        merged[f] = Unit(kind="table", unit_id=f"{tus[0].unit_id.split('/')[0]}/{f}", file=f, text="", check_texts=texts, layer=tus[0].layer)
    groups: dict[str, dict[str, Any]] = collections.defaultdict(lambda: {"tables": [], "text_results": []})
    for t in ans.get("tables") or []:
        groups[norm(t.get("file"))]["tables"].append(t)
    for t in ans.get("text_results") or []:
        groups[norm(t.get("file"))]["text_results"].append(t)
    for f, g in groups.items():
        u = merged.get(f) or (next(iter(merged.values())) if len(merged) == 1 else None)
        if u is None:
            n = sum(len(t.get("cells") or []) for t in g["tables"]) + len(g["text_results"])
            drops["file_not_in_input"] += n
            returned += n
            continue
        k, d, n = expand_and_check(u, g)
        kept += k
        drops.update(d)
        returned += n
    for s in ans.get("sheets") or []:
        f = norm(s.get("file"))
        cands = [u for u in by_file.get(f, []) if u.kind == "grid"] or [u for u in units if u.kind == "grid"]
        u = next((x for x in cands if x.sheet == s.get("sheet")), None)
        if u is None:
            drops["sheet_not_in_input"] += 1
            continue
        k, d, n = expand_and_check(u, {"blocks": s.get("blocks") or []})
        kept += k
        drops.update(d)
        returned += n
    return kept, drops, returned


async def run_paper(paper: dict, args: argparse.Namespace, sem: asyncio.Semaphore) -> dict[str, Any]:
    sid = paper["source_id"]
    stats: dict[str, Any] = {"source_id": sid, "failures": [], "refused": None, "replayed": False}
    raw = read_archive_bytes(paper["archive_key"])
    units: list[Unit] = []
    ans: dict[str, Any] | None = None
    usage: dict[str, int] = {}
    seconds = 0.0
    if raw is None:
        stats["refused"] = "cache_missing"
    elif detect_fetch_refused({"media_type": paper.get("media_type", ""), "origin": paper.get("origin", "")}, raw):
        stats["refused"] = "fetch_refused"
    else:
        ext = _ext(raw, paper.get("media_type", ""))
        fname = f"{sid}{ext}"
        if ext == ".zip":
            units = []
            zf = zipfile.ZipFile(io.BytesIO(raw))
            for m_i, name in enumerate(sorted(zf.namelist())):
                if not name.endswith("/"):
                    units += units_for_bytes(zf.read(name), name, paper["archive_key"], f"{sid}/m{m_i}", args.scratch)
        else:
            units = units_for_bytes(raw, fname, paper["archive_key"], sid, args.scratch)
        key = hashlib.sha256(json.dumps({"agy": AGY_VERSION, "model": args.model, "task": TASK, "schema": ANSWER_SCHEMA}, sort_keys=True).encode() + raw).hexdigest()
        stored_p = args.store / "agy-answers" / f"{key}.json"
        if stored_p.is_file():
            doc = json.loads(stored_p.read_text())
            ans, usage, seconds = doc["answer"], doc["usage"], doc["seconds"]
            stats["replayed"] = True
        else:
            async with sem:
                work = args.scratch / f"agy-{sid}"
                shutil.rmtree(work, ignore_errors=True)
                (work / "paper").mkdir(parents=True)
                if ext == ".zip":
                    zipfile.ZipFile(io.BytesIO(raw)).extractall(work / "paper")
                else:
                    (work / "paper" / fname).write_bytes(raw)
                (work / "answer_schema.json").write_text(json.dumps(ANSWER_SCHEMA, indent=1))
                env = dict(os.environ, GEMINI_API_KEY=read_api_key())
                t0 = time.perf_counter()
                proc = await asyncio.create_subprocess_exec(
                    "agy", "-p", TASK, "--settings", json.dumps({"modelProvider": "gemini"}), "--model", args.model,
                    "--mode", "auto", "--output-format", "json", "--print-timeout", f"{PAPER_TIMEOUT_S}s",
                    cwd=str(work), env=env, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
                )
                out, err = await proc.communicate()
                seconds = round(time.perf_counter() - t0, 1)
                try:
                    meta = json.loads(out.decode() or "{}")
                except json.JSONDecodeError:
                    meta = {}
                    stats["failures"].append(f"agy output not JSON: {out.decode()[:200]} {err.decode()[-300:]}")
                u = meta.get("usage") or {}
                usage = {"input": int(u.get("input_tokens", 0)) + int(u.get("cache_read_tokens", 0)),
                         "cached": int(u.get("cache_read_tokens", 0)),
                         "output": int(u.get("output_tokens", 0)), "thoughts": int(u.get("thinking_tokens", 0))}
                with open(args.store / "spend.jsonl", "a") as fh:
                    fh.write(json.dumps({"model": args.model, "label": f"agy:{sid}", "key": key, "usd": cost_usd(args.model, usage), **usage}) + "\n")
                if meta.get("status") not in (None, "SUCCESS"):
                    stats["failures"].append(f"agy status {meta.get('status')}: {str(meta.get('response'))[:200]}")
                res_p = work / "results.json"
                if res_p.is_file():
                    try:
                        ans = json.loads(res_p.read_text())
                    except json.JSONDecodeError as exc:
                        stats["failures"].append(f"results.json invalid: {exc}")
                else:
                    stats["failures"].append("no results.json written")
                stats["agy_turns"] = meta.get("num_turns")
                if ans is not None:
                    stored_p.parent.mkdir(parents=True, exist_ok=True)
                    stored_p.write_text(json.dumps({"answer": ans, "usage": usage, "seconds": seconds, "meta": meta}))
                shutil.rmtree(work, ignore_errors=True)
    kept, drops, returned = _check_answer(units, ans or {}) if units else ([], collections.Counter(), 0)
    out_docs = build_outputs(sid, kept)
    stats.update(units=len(units), returned=returned, kept=len(kept), drops=dict(drops), candidates=len(out_docs["candidates"]),
                 promoted=sum(len(t["kept_cells"]) for t in out_docs["promote_json"]["tables"]),
                 input_tokens=usage.get("input", 0), cached_tokens=usage.get("cached", 0), output_tokens=usage.get("output", 0),
                 thought_tokens=usage.get("thoughts", 0), model_seconds=seconds, usd=round(cost_usd(args.model, usage), 4))
    path = args.out / "papers" / f"{sid}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"paper": paper, "stats": stats, "results": kept, **out_docs}, ensure_ascii=False))
    print(f"{sid}: kept {len(kept)} of {returned} promoted {stats['promoted']} usd {stats['usd']} s {seconds} fail {stats['failures']}", flush=True)
    return stats


async def main_async(args: argparse.Namespace) -> list[dict]:
    papers = load_selected_papers(args.papers, split="dev")
    if args.paper:
        papers = [p for p in papers if p["source_id"] in set(args.paper)]
    sem = asyncio.Semaphore(args.concurrency)
    return await asyncio.gather(*(run_paper(p, args, sem) for p in papers))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--model", required=True, choices=sorted(PRICES))
    ap.add_argument("--papers", type=Path, default=PAPERS_PATH)
    ap.add_argument("--paper", action="append")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--store", type=Path, required=True)
    ap.add_argument("--scratch", type=Path, required=True)
    ap.add_argument("--concurrency", type=int, default=4)
    args = ap.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    args.scratch.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    rows = asyncio.run(main_async(args))
    summary = {
        "harness": "agy", "model": args.model, "wall_seconds": round(time.perf_counter() - t0, 1),
        "usd": round(sum(r.get("usd", 0) for r in rows), 4),
        **{k: sum(r.get(k, 0) for r in rows) for k in ("input_tokens", "cached_tokens", "output_tokens", "thought_tokens", "kept", "returned", "promoted")},
        "papers": rows,
    }
    (args.out / "extract-summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: v for k, v in summary.items() if k != "papers"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

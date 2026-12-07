#!/usr/bin/env python3
"""agy (Antigravity CLI) with the extract-results skill: a reference arm only.

agy runs as a CLI subprocess. It cannot take in-process hooks or tools, and its terminal sandbox
neither blocks the network nor stops a rerun outside the sandbox. So this arm is sealed only by
instructions and checked afterwards by the transcript audit. The skill is placed where agy discovers
skills (.agents/skills) and named in the prompt. The pipeline tools are not available here, so the
prompt says to write candidates.jsonl directly.

Usage:
    python kb/model_extract/agy_reference.py prepare --sealed-root <dir> --sources <dir>
    python kb/model_extract/agy_reference.py run --sealed-root <dir> --store <dir> [--parallel 3] [--cap 150]
    python kb/model_extract/agy_reference.py convert --sealed-root <dir> --store <dir> --out <dir> --scratch <dir>
"""
from __future__ import annotations

import argparse
import concurrent.futures
import json
import sys
from pathlib import Path

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from model_extract import harness_common as hc  # noqa: E402

ARM = "agy-flash-skill"
MODEL = "gemini-3.8-flash"
PROMPT = """Use the extract-results skill in .agents/skills/extract-results/SKILL.md to extract every reported result from the paper in this folder. Follow the skill exactly.
In this harness the pipeline tools render_page, check_value and write_candidates are not available. Use the images in pages/ or run pdftoppm into work/ to see a page, check values against pdftotext output yourself, and write the rows to candidates.jsonl in this folder, one JSON object per line, following candidates.schema.json. Do not use the network or read anything outside this folder."""


def key_for(d: Path) -> str:
    return hc.replay_key(ARM, MODEL, d, PROMPT)


def _spent(store: Path) -> float:
    led = store / "spend.jsonl"
    return sum(json.loads(l)["usd"] for l in led.read_text().splitlines() if l.strip()) if led.is_file() else 0.0


def run_one(sid: str, args) -> dict:
    from model_extract.harness import run_agy

    d = hc.sealed_dir(args.sealed_root, sid)
    key = key_for(d)
    stored = args.store / "harness2" / key
    if (stored / "meta.json").is_file():
        return {"sid": sid, "replayed": True, **json.loads((stored / "meta.json").read_text())}
    spent = _spent(args.store)
    if spent >= args.cap:
        return {"sid": sid, "skipped": f"Gemini spend {spent:.2f} reached the cap {args.cap}"}
    hc.reset_outputs(d)
    tpath = args.store / "harness2-tmp" / f"{ARM}-{sid}.jsonl"
    tpath.parent.mkdir(parents=True, exist_ok=True)
    meta = run_agy(d, MODEL, PROMPT, tpath)
    with open(args.store / "spend.jsonl", "a") as fh:
        fh.write(json.dumps({"model": MODEL, "label": f"{ARM}:{sid}", "key": key, "usd": meta["usd"], **meta["usage"]}) + "\n")
    meta.update(arm=ARM, sid=sid, route="agy CLI subprocess (reference arm)", have_candidates=(d / "candidates.jsonl").is_file())
    events = [json.loads(l) for l in tpath.read_text(errors="replace").splitlines() if l.strip().startswith("{")]
    hc.store_session(args.store, key, d, events, [], meta)
    tpath.unlink(missing_ok=True)
    hc.reset_outputs(d)
    return {"sid": sid, **meta}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("prepare")
    pp.add_argument("--sources", type=Path, required=True)
    pr = sub.add_parser("run")
    pc = sub.add_parser("convert")
    for x in (pp, pr, pc):
        x.add_argument("--sealed-root", type=Path, required=True)
        x.add_argument("--paper", action="append")
    for x in (pr, pc):
        x.add_argument("--store", type=Path, required=True)
    pr.add_argument("--parallel", type=int, default=3)
    pr.add_argument("--cap", type=float, default=150.0)
    pc.add_argument("--out", type=Path, required=True)
    pc.add_argument("--scratch", type=Path, required=True)
    pc.add_argument("--stored-version", help="Find sessions by arm, paper and this tool version instead of by key (for runs made before a key input changed)")
    args = ap.parse_args()
    from common import PAPERS_PATH, load_selected_papers

    papers = load_selected_papers(PAPERS_PATH, split="dev")
    if args.paper:
        papers = [p for p in papers if p["source_id"] in set(args.paper)]
    if args.cmd == "prepare":
        for p in papers:
            hc.prepare_sealed(args.sealed_root, args.sources, p["source_id"], (".agents/skills",))
        return 0
    if args.cmd == "run":
        with concurrent.futures.ThreadPoolExecutor(max_workers=args.parallel) as ex:
            for f in concurrent.futures.as_completed([ex.submit(run_one, p["source_id"], args) for p in papers]):
                r = f.result()
                print(json.dumps({k: r.get(k) for k in ("sid", "replayed", "returncode", "wall_seconds", "usd", "have_candidates", "skipped")}), flush=True)
        return 0
    from model_extract.harness import audit_agy, convert_stored, write_summary
    summary = []
    for p in papers:
        d = hc.sealed_dir(args.sealed_root, p["source_id"])
        stored = hc.find_stored(args.store, ARM, p["source_id"], args.stored_version) if args.stored_version else args.store / "harness2" / key_for(d)
        summary.append(convert_stored(p, d, stored, audit_agy, args.out, args.scratch))
    write_summary(args.out, ARM, summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

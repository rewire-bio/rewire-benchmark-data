#!/usr/bin/env python3
"""Benchmark the archival agent on papers the archive already holds.

For each sampled paper the agent gets the title only, never the id. Its answer is compared with the
archive: did it find the same work, did it get a full text, which of the archive's file roles did it
get, and are any of its files byte-identical to the archived ones. Nothing is written to the bucket.

    python kb/works/build.py > /dev/null
    python kb/archive_agent/bench.py --works data/archive/works.jsonl --sample 30 --out <dir> [--cap-usd 1]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

if __package__ in (None, ""):  # pragma: no cover - only when run as a script
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "kb.archive_agent"

from . import agent, net, resolve  # noqa: E402
from .browser import SharedBrowser  # noqa: E402
from .check import sha256  # noqa: E402
from .ids import parse_request  # noqa: E402
from .llm import LLM  # noqa: E402

FULL = {"article-pdf", "article-xml", "article-html"}


def has_supplement(w: dict) -> bool:
    return any(f["role"] == "supplement" for f in w["files"])


def sample(works: list[dict], n: int, seed: str = "bench-1", with_supplements: float = 0.5) -> list[dict]:
    """Papers with a full text, in a fixed pseudo-random order. About with_supplements of them are
    papers the archive holds supplements for, so the benchmark scores supplements as well."""
    papers = [w for w in works if w["kind"] == "paper" and {f["role"] for f in w["files"]} & FULL]
    order = sorted(papers, key=lambda w: hashlib.sha256(f"{seed}:{w['work_id']}".encode()).hexdigest())
    supp = [w for w in order if has_supplement(w)][: round(n * with_supplements)]
    rest = [w for w in order if not has_supplement(w)][: n - len(supp)]
    return supp + rest


def true_title(work: dict, get_json=net.get_json) -> str:
    """The paper's published title, from Crossref or Europe PMC: the archive's names are descriptions."""
    kind, value = work["work_id"].split(":", 1)
    if kind == "doi":
        msg = (get_json(f"https://api.crossref.org/works/{resolve.Q(value, safe='/')}") or {}).get("message") or {}
        if msg.get("title"):
            return " ".join(msg["title"])
    return resolve.lookup_ids(parse_request(work["work_id"].split(":", 1)[1]), get_json).get("title") or ""


def score(work: dict, result: dict) -> dict:
    archive_roles = {"article-pdf" if f["role"] == "preprint" else f["role"] for f in work["files"]}
    archive_sha = {f["sha256"] for f in work["files"]}
    files = result.get("files") or []
    got_roles = {"article-pdf" if f["role"] == "preprint" else f["role"] for f in files}
    got_sha = {sha256(f["raw"]) for f in files}
    found = (result.get("rec") or {}).get("work_id")
    rec = result.get("rec") or {}
    strict = found == work["work_id"] or any(
        work["work_id"] == f"{k}:{rec.get(v)}" for k, v in (("pmc", "pmcid"), ("arxiv", "arxiv")) if rec.get(v))
    # The archive may hold the preprint where the agent took the journal version, or the other way round.
    same = strict or work["work_id"] in (rec.get("aliases") or [])
    arch_supp = {f["sha256"] for f in work["files"] if f["role"] == "supplement"}
    got_supp = [f for f in files if f["role"] == "supplement"]
    return {"work_id": work["work_id"], "found_work_id": found,
            "archive_supplements": len(arch_supp), "agent_supplements": len(got_supp),
            "identical_supplements": len(arch_supp & {sha256(f["raw"]) for f in got_supp}),
            "agent_supplement_files": [{"sha256": sha256(f["raw"]), "url": f.get("final_url") or f.get("url")}
                                       for f in got_supp], "same_work": same, "same_id": strict, "status": result["status"],
            "reason": result.get("reason"), "resolved_by": result.get("resolved_by"),
            "archive_roles": sorted(archive_roles & (FULL | {"supplement"})), "agent_roles": sorted(got_roles),
            "full_text": bool(got_roles & FULL), "roles_matched": sorted(archive_roles & got_roles & (FULL | {"supplement"})),
            "identical_files": len(archive_sha & got_sha), "agent_files": len(files),
            "steps": [{k: v for k, v in s.items() if k != "raw"} for s in result.get("log") or []]}


def summarise(rows: list[dict], llm) -> str:
    n = len(rows) or 1
    same = sum(r["same_work"] for r in rows)
    ft = sum(r["full_text"] and r["same_work"] for r in rows)
    role_have, role_got = Counter(), Counter()
    for r in rows:
        if r["same_work"]:
            role_have.update(r["archive_roles"])
            role_got.update(r["roles_matched"])
    lines = [f"## Archival agent benchmark: {len(rows)} archived papers, title only", "",
             f"- Found the same paper: {same} of {len(rows)} ({same / n:.0%})",
             f"- Got a full text of it: {ft} of {len(rows)} ({ft / n:.0%})",
             f"- Byte-identical to an archived file: {sum(r['identical_files'] > 0 for r in rows)} papers",
             f"- Supplements: the archive holds {sum(r['archive_supplements'] for r in rows)} files for "
             f"{sum(r['archive_supplements'] > 0 for r in rows)} of these papers; the agent got supplements for "
             f"{sum(r['archive_supplements'] > 0 and r['agent_supplements'] > 0 for r in rows)} of them "
             f"({sum(r['agent_supplements'] for r in rows if r['archive_supplements'])} files, "
             f"{sum(r['identical_supplements'] for r in rows)} byte-identical to the archive's), and for "
             f"{sum(not r['archive_supplements'] and r['agent_supplements'] > 0 for r in rows)} papers the archive holds none for",
             f"- Model calls {llm.calls}, spend {llm.spent_usd:.4f} USD", "",
             "| Archive role | Papers that have it | Agent got it |", "| --- | ---: | ---: |"]
    lines += [f"| {k} | {role_have[k]} | {role_got[k]} |" for k in sorted(role_have)]
    lines += ["", "| Work | Found | Archive | Agent | Supplements archive / agent / identical | Detail |",
              "| --- | --- | --- | --- | --- | --- |"]
    for r in rows:
        lines.append(f"| {r['work_id']} | {'same' if r['same_work'] else (r['found_work_id'] or 'none')} | "
                     f"{', '.join(r['archive_roles'])} | {', '.join(r['agent_roles'])} | "
                     f"{r['archive_supplements']} / {r['agent_supplements']} / {r['identical_supplements']} | {(r['reason'] or r['resolved_by'] or '')[:90]} |")
    return "\n".join(lines) + "\n"


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--works", required=True)
    p.add_argument("--sample", type=int, default=30)
    p.add_argument("--out", required=True)
    p.add_argument("--cap-usd", type=float, default=1.0)
    p.add_argument("--paper-cap-usd", type=float, default=0.10)
    p.add_argument("--no-browser", action="store_true")
    a = p.parse_args(argv)
    works = [json.loads(x) for x in Path(a.works).read_text().splitlines() if x.strip()]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    llm = LLM(cap_usd=a.cap_usd)
    rows = []
    shared = None if a.no_browser else SharedBrowser()
    with open(out / "bench.jsonl", "w") as fh:
        for w in sample(works, a.sample):
            title = true_title(w)
            if not title:
                print(f"- no title found for {w['work_id']}, left out")
                continue
            result = agent.archive_one(title, llm=llm, archived=set(), use_browser=not a.no_browser,
                                       paper_cap=a.paper_cap_usd,
                                       browser_factory=shared)
            row = {"title": title, **score(w, result)}
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            rows.append(row)
            print(f"- {'same' if row['same_work'] else 'DIFF':4} {w['work_id']:42} archive {row['archive_roles']} agent {row['agent_roles']}")
    if shared is not None:
        shared.close()
    text = summarise(rows, llm)
    (out / "summary.md").write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())

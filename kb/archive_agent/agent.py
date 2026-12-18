#!/usr/bin/env python3
"""The archival agent: paper titles or ids in, the papers' files in the bucket's inbox out.

    python kb/archive_agent/agent.py fetch --papers papers.txt --out <dir> [--works data/archive/works.jsonl]
    python kb/archive_agent/agent.py notify --results <dir>/results.jsonl [--notify-url URL]

fetch writes <dir>/inbox/<yyyy-mm-dd>/<upload-id>/ for every paper it finds: the files as downloaded,
agent-log.json, and upload.json last (the inbox contract in kb/archive_agent/README.md). The workflow
copies that tree to the bucket, upload.json of each upload last. It also writes results.jsonl (one
line per request) and summary.md. Nothing is written to the bucket from here.

Three tiers, each only for what the one before did not get: resolve the paper (code; the model
breaks ties), open sources (code), a browser driven by the model (OpenRouter, DeepSeek by default).
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import urllib.request
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "kb.archive_agent"

from . import browser as browser_tier  # noqa: E402
from . import deepdyve, net, resolve, sources  # noqa: E402
from .check import file_name, sha256, verdict  # noqa: E402
from .llm import LLM  # noqa: E402

AGENT_VERSION = "1"
FULL_TEXT = {"article-pdf", "article-xml", "article-html"}


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def archived_with_full_text(works_path: Path | None) -> set[str]:
    if not works_path or not works_path.exists():
        return set()
    out = set()
    for line in works_path.read_text().splitlines():
        if line.strip():
            w = json.loads(line)
            if {f["role"] for f in w.get("files", [])} & FULL_TEXT:
                out.add(w["work_id"])
    return out


def start_url(rec: dict) -> str | None:
    if rec.get("doi") and not rec["doi"].startswith("10.48550/"):
        return f"https://doi.org/{rec['doi']}"
    if rec.get("arxiv"):
        return f"https://arxiv.org/abs/{rec['arxiv']}"
    if rec.get("pmcid"):
        return f"https://pmc.ncbi.nlm.nih.gov/articles/{rec['pmcid']}/"
    return None


def open_sources(rec: dict, get=net.get, get_json=net.get_json) -> tuple[list[dict], list[dict]]:
    """(files, log) from the open APIs. One full text per kind; every supplement that passes."""
    files, log, have = [], [], set()
    for c in sources.candidates(rec, get_json=get_json):
        role = c["role_hint"]
        if role in have and role != "supplement" and role != "other":
            continue
        # Europe PMC's zip bundles the same files the PMC bucket gave one by one.
        if c["via"] == "europepmc" and role == "supplement" and any(f["via"] == "pmc-oa" and f["role"] == "supplement" for f in files):
            continue
        status, _, raw, final = get(c["url"])
        ok, role, why = verdict(raw, role)
        log.append({"tier": 2, "via": c["via"], "url": c["url"], "status": status, "role": role, "ok": ok, "check": why})
        if ok and sha256(raw) not in {sha256(f["raw"]) for f in files}:
            files.append({**c, "raw": raw, "role": role, "url": c["url"], "final_url": final, "retrieved_at": now()})
            have.add(role)
            if role == "article-xml" and c["via"] in ("biorxiv", "medrxiv"):
                _preprint_supplements(raw, c, files, log, have, get)
    # The bioRxiv or medRxiv copy lists every supplement in its JATS XML; PMC's copy of a preprint often
    # lacks some, and a journal or Research Square version may have none.
    done = {c["url"] for c in files if c["via"] in ("biorxiv", "medrxiv")}
    for alias in [a for a in [rec.get("work_id") or "", *(rec.get("aliases") or [])]
                  if a.startswith(("doi:10.1101/", "doi:10.64898/"))]:
        for c in sources.biorxiv({"doi": alias.removeprefix("doi:")}, get_json=get_json):
            if c["url"] in done:
                continue
            if c["role_hint"] == "article-xml":
                status, _, raw, _ = get(c["url"])
                ok, _, why = verdict(raw, "article-xml")
                log.append({"tier": 2, "via": c["via"], "url": c["url"], "status": status, "role": "alias-xml",
                            "ok": ok, "check": why})
                if ok:
                    _preprint_supplements(raw, c, files, log, have, get)
    return files, log


def _preprint_supplements(xml: bytes, c: dict, files: list, log: list, have: set, get) -> None:
    for s in sources.preprint_supplements(xml, c["url"], c.get("licence")):
        status, _, raw, final = get(s["url"])
        ok, role, why = verdict(raw, "supplement")
        log.append({"tier": 2, "via": s["via"], "url": s["url"], "status": status, "role": role, "ok": ok, "check": why})
        if ok and sha256(raw) not in {sha256(f["raw"]) for f in files}:
            files.append({**s, "raw": raw, "role": role, "final_url": final, "retrieved_at": now()})
            have.add(role)


def write_upload(out: Path, day: str, upload_id: str, rec: dict, request: str, files: list[dict], log: list[dict],
                 requested_by: str, notify_url: str | None, resolved_by: str) -> Path:
    d = out / "inbox" / day / upload_id
    d.mkdir(parents=True, exist_ok=True)
    taken, entries, detail = set(), [], []
    for f in files:
        name = file_name(f["raw"], f["role"], f["url"], taken)
        (d / name).write_bytes(f["raw"])
        entries.append({"name": name, "url": f["url"], "retrieved_at": f.get("retrieved_at") or now(),
                        "role_hint": f["role"], "licence": f.get("licence"),
                        "licence_evidence": f.get("licence_evidence")})
        detail.append({"name": name, "sha256": sha256(f["raw"]), "bytes": len(f["raw"]), "via": f.get("via")})
    (d / "agent-log.json").write_text(json.dumps({
        "agent_version": AGENT_VERSION, "request": request, "resolved_by": resolved_by, "record": rec,
        "files": detail, "steps": log}, indent=1) + "\n")
    # Last: its presence marks the upload complete.
    (d / "upload.json").write_text(json.dumps({
        "work_id": rec.get("work_id"), "title": rec.get("title") or request, "requested_by": requested_by,
        "notify_url": notify_url, "files": entries}, indent=1) + "\n")
    return d


def archive_one(request: str, *, llm: LLM, archived: set[str], use_browser: bool, paper_cap: float,
                browser_factory=None, get=net.get, get_json=net.get_json, lookup_closed: bool = False) -> dict:
    """Everything for one request except writing: {status, rec, files, log, resolved_by, reason}."""
    try:
        rec, how = resolve.resolve(request, llm=llm, get_json=get_json, get=get)
    except Exception as exc:
        return {"status": "error", "reason": f"resolve failed: {type(exc).__name__}: {exc}"[:300]}
    if not rec:
        return {"status": "not_found", "reason": how}
    if {rec["work_id"], *(rec.get("aliases") or [])} & archived:
        return {"status": "skipped", "rec": rec, "reason": "already archived with a full text"}
    # Benchmarks only: leave the open sources out so the browser tier, and so the model, does all the work.
    if os.environ.get("ARCHIVE_AGENT_BROWSER_ONLY"):
        files, log = [], []
    else:
        files, log = open_sources(rec, get=get, get_json=get_json)
    have = {f["role"] for f in files}
    url = start_url(rec)
    # The browser looks for what the open sources did not give: the article PDF or any supplement. With
    # both in hand it still takes the supplement links on the publisher's page, by code and without the
    # model: an author manuscript in PMC often carries fewer supplements than the journal.
    complete = {"article-pdf", "supplement"} <= have
    if use_browser and url and browser_factory and (complete or llm.available):
        try:
            with browser_factory() as b:
                more, blog = browser_tier.run(rec, url, set(have), llm, b, cap_usd=paper_cap,
                                              max_steps=0 if complete else 25)
            seen = {sha256(f["raw"]) for f in files}
            more = [f for f in more if sha256(f["raw"]) not in seen]
            for f in more:
                f.update({"retrieved_at": now(), "via": "browser", "licence": None,
                          "licence_evidence": f"found by the browser agent from {url}"})
            files += more
            log += [{"tier": 3, **e} for e in blog]
        except Exception as exc:
            log.append({"tier": 3, "error": f"{type(exc).__name__}: {exc}"[:300]})
    roles = {f["role"] for f in files}
    if not roles & (FULL_TEXT | {"preprint"}):
        # No open copy: where a subscriber can read it, for a person to open in their own browser.
        closed = deepdyve.lookup(rec.get("doi")) if lookup_closed else None
        return {"status": "not_found", "rec": rec, "log": log, "resolved_by": how, "deepdyve": closed,
                "reason": "no full text passed the byte check" + ("; on DeepDyve" if closed else "")}
    return {"status": "archived", "rec": rec, "files": files, "log": log, "resolved_by": how}


def cmd_fetch(a) -> int:
    lines = [ln.strip() for ln in Path(a.papers).read_text().splitlines() if ln.strip() and not ln.startswith("#")]
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    llm = LLM(cap_usd=a.cap_usd)
    archived = archived_with_full_text(Path(a.works) if a.works else None)
    day = dt.date.today().isoformat()
    factory = None if a.no_browser else browser_tier.SharedBrowser()
    print(f"{len(lines)} requests; model {llm.model if llm.available else 'none (no OPENROUTER_API_KEY)'}; "
          f"cap {a.cap_usd} USD per run, {a.paper_cap_usd} per paper; {len(archived)} works already archived")
    results, n = [], 0
    with open(out / "results.jsonl", "w") as res:
        for request in lines[: a.limit or None]:
            r = archive_one(request, llm=llm, archived=archived, use_browser=not a.no_browser, lookup_closed=True,
                            paper_cap=a.paper_cap_usd, browser_factory=factory)
            row = {"request": request, "status": r["status"], "work_id": (r.get("rec") or {}).get("work_id"),
                   "reason": r.get("reason"), "resolved_by": r.get("resolved_by")}
            if r.get("deepdyve"):
                row["deepdyve"] = r["deepdyve"]
            if r["status"] == "not_found" and blocked_links(r.get("log") or []):
                row["blocked"] = blocked_links(r["log"])
            if r["status"] == "archived":
                n += 1
                uid = f"{a.upload_prefix}-{n}"
                d = write_upload(out, day, uid, r["rec"], request, r["files"], r["log"], a.requested_by,
                                 a.notify_url, r["resolved_by"])
                row |= {"upload": f"inbox/{day}/{uid}/", "files": len(r["files"]),
                        "roles": sorted({f["role"] for f in r["files"]})}
                archived.add(r["rec"]["work_id"])
            elif r.get("log"):
                d = out / "not-found" / f"{len(results) + 1:03d}.json"
                d.parent.mkdir(exist_ok=True)
                d.write_text(json.dumps({"request": request, "record": r.get("rec"), "steps": r["log"]}, indent=1))
            res.write(json.dumps(row) + "\n")
            res.flush()
            results.append(row)
            print(f"- {row['status']:9} {row['work_id'] or '':40} {request[:70]}  {row.get('roles') or row.get('reason') or ''}")
    if factory is not None:
        factory.close()
    if llm.disabled_reason:
        print(f"::warning::{llm.disabled_reason}; titles were matched without the model and the browser tier did not run")
    summary = summarise(results, llm)
    (out / "summary.md").write_text(summary)
    closed = [r for r in results if r.get("deepdyve") or r.get("blocked")]
    if closed:
        (out / "for-you-to-download.md").write_text(download_list(closed))
    print(summary)
    return 0


BLOCKED = (401, 403, 429)


def blocked_links(log: list[dict]) -> list[str]:
    """Copies the open sources named that refused a script: a person's browser often gets them."""
    seen = []
    for s in log:
        url = s.get("url") or ""
        if s.get("tier") == 2 and s.get("status") in BLOCKED and "/webservices/" not in url and url not in seen:
            seen.append(url)
    return seen


def download_list(rows: list[dict]) -> str:
    out = ["# Papers for you to download", "",
           "The agent found no copy it could fetch. Links under a paper are copies that refused a script",
           "and often open in your own browser; DeepDyve needs you signed in.", ""]
    for r in rows:
        dd = r.get("deepdyve") or {}
        out.append(f"- {dd.get('title') or r['work_id']} ({r['work_id']})")
        out += [f"  - {u}" for u in r.get("blocked") or []]
        if dd.get("url"):
            out.append(f"  - DeepDyve: {dd['url']}")
    return "\n".join(out) + "\n"


def summarise(results: list[dict], llm: LLM) -> str:
    from collections import Counter
    c = Counter(r["status"] for r in results)
    lines = [f"## Archival agent: {len(results)} requests", "",
             f"archived {c['archived']}, skipped {c['skipped']}, not found {c['not_found']}, errors {c['error']}; "
             f"model calls {llm.calls}, spend {llm.spent_usd:.4f} USD"
             + (f"; model off: {llm.disabled_reason}" if llm.disabled_reason else ""), "",
             "| Status | Work | Request | Detail |", "| --- | --- | --- | --- |"]
    for r in results:
        detail = ", ".join(r.get("roles") or []) or (r.get("reason") or "")
        lines.append(f"| {r['status']} | {r.get('work_id') or ''} | {r['request'][:80].replace('|', '/')} | {detail[:120].replace('|', '/')} |")
    return "\n".join(lines) + "\n"


def post_json(url: str, payload: dict, headers: dict) -> int:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), method="POST",
                                 headers={"Content-Type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status


def cmd_notify(a, post=post_json) -> int:
    rows = [json.loads(x) for x in Path(a.results).read_text().splitlines() if x.strip()]
    uploads = [r["upload"] for r in rows if r.get("upload")]
    payload = {"run_id": os.environ.get("GITHUB_RUN_ID"), "run_url": a.run_url, "results": rows,
               "spend_usd": a.spend_usd}
    failures = 0
    if a.notify_url:
        token = os.environ.get("ARCHIVE_NOTIFY_TOKEN")
        for attempt in range(3):
            try:
                print(f"callback {a.notify_url}: HTTP {post(a.notify_url, payload, {'Authorization': f'Bearer {token}'} if token else {})}")
                break
            except Exception as exc:
                print(f"callback attempt {attempt + 1} failed: {type(exc).__name__}")
        else:
            failures += 1
    gh_token, repo = os.environ.get("GITHUB_TOKEN"), os.environ.get("GITHUB_REPOSITORY")
    if uploads and gh_token and repo and a.dispatch:
        try:
            post(f"https://api.github.com/repos/{repo}/dispatches",
                 {"event_type": a.dispatch, "client_payload": {"uploads": uploads[:100]}},
                 {"Authorization": f"Bearer {gh_token}", "Accept": "application/vnd.github+json"})
            print(f"sent repository_dispatch {a.dispatch} for {len(uploads)} uploads")
        except Exception as exc:
            print(f"repository_dispatch failed: {type(exc).__name__}: {exc}")
            failures += 1
    return 1 if failures else 0


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("fetch")
    f.add_argument("--papers", required=True, help="file with one title, DOI, arXiv id or PMC id per line")
    f.add_argument("--out", required=True)
    f.add_argument("--works", help="data/archive/works.jsonl: skip works already archived with a full text")
    f.add_argument("--cap-usd", type=float, default=1.0)
    f.add_argument("--paper-cap-usd", type=float, default=0.10)
    f.add_argument("--limit", type=int, default=0)
    f.add_argument("--no-browser", action="store_true")
    f.add_argument("--requested-by", default="manual")
    f.add_argument("--notify-url")
    f.add_argument("--upload-prefix", default=f"gha-{os.environ.get('GITHUB_RUN_ID', 'local')}")
    n = sub.add_parser("notify")
    n.add_argument("--results", required=True)
    n.add_argument("--notify-url")
    n.add_argument("--run-url")
    n.add_argument("--spend-usd", type=float)
    n.add_argument("--dispatch", default="archive-inbox", help="repository_dispatch type to send; empty sends none")
    a = p.parse_args(argv)
    return cmd_fetch(a) if a.cmd == "fetch" else cmd_notify(a)


if __name__ == "__main__":
    sys.exit(main())

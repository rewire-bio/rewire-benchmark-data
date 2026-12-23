#!/usr/bin/env python3
"""The archival agent's eval: a frozen set of archived papers, scored per agent version.

The set (eval-set/papers.jsonl) is frozen once from the archive: each paper's published title, the
roles and sha256 of its archived files, and a split. "dev" papers are the ones to improve the agent
against; "test" papers are held out and only checked after a change is made, so a gain that holds
only on dev shows up as one.

The agent gets each title only. Results are kept per agent version (a hash of the agent's code, not
of this file or the benchmark), so a run only fetches papers not yet scored at that version, and an
unchanged agent is never run twice on the same paper.

    python kb/archive_agent/eval.py freeze --works data/archive/works.jsonl --exclude thin.txt
    python kb/archive_agent/eval.py run --split dev --limit 30 --results results.jsonl --out <dir>
    python kb/archive_agent/eval.py compare --results new.jsonl --baseline old.jsonl
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

if __package__ in (None, ""):  # pragma: no cover - only when run as a script
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
    __package__ = "kb.archive_agent"

from . import agent, bench, supplement_truth  # noqa: E402
from .browser import SharedBrowser  # noqa: E402
from .llm import LLM  # noqa: E402

HERE = Path(__file__).resolve().parent
PAPERS = HERE / "eval-set" / "papers.jsonl"
REPOS = HERE / "eval-set" / "repos.jsonl"
AGENT_CODE = ("agent.py", "browser.py", "check.py", "deepdyve.py", "ids.py", "llm.py", "net.py", "repos.py", "resolve.py", "sources.py")


def agent_version(root: Path = HERE) -> str:
    """12 hex of the agent's code; the eval and benchmark code are left out."""
    h = hashlib.sha256()
    for name in AGENT_CODE:
        h.update(name.encode() + b"\0" + (root / name).read_bytes() + b"\0")
    return h.hexdigest()[:12]


def _key(seed: str, work_id: str) -> str:
    return hashlib.sha256(f"{seed}:{work_id}".encode()).hexdigest()


def freeze(works: list[dict], exclude: set[str], n_plain: int, title_for=bench.true_title,
           seed: str = "eval-1") -> list[dict]:
    """Every archived paper with a full text and supplements, plus n_plain without, each with its true
    title. One in three of each kind is held out as test."""
    papers = [w for w in works if w["kind"] == "paper" and w["work_id"] not in exclude
              and {f["role"] for f in w["files"]} & bench.FULL]
    order = sorted(papers, key=lambda w: _key(seed, w["work_id"]))
    supp = [w for w in order if bench.has_supplement(w)]
    plain = [w for w in order if not bench.has_supplement(w)][:n_plain]
    out = []
    for group in (supp, plain):
        for i, w in enumerate(group):
            title = title_for(w)
            if not title:
                continue
            out.append({"work_id": w["work_id"], "title": title, "split": "test" if i % 3 == 2 else "dev",
                        "files": [{"role": f["role"], "sha256": f["sha256"]} for f in w["files"]]})
    return sorted(out, key=lambda p: _key(seed, p["work_id"]))


def load(path: Path) -> list[dict]:
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()] if path.exists() else []


def todo(papers: list[dict], done: list[dict], split: str, limit: int, shard: tuple[int, int] = (0, 1)) -> list[dict]:
    seen = {r["work_id"] for r in done}
    left = [p for p in papers if (split == "all" or p["split"] == split) and p["work_id"] not in seen][:limit]
    return left[shard[0]::shard[1]]


def metrics(rows: list[dict]) -> dict:
    """Paper-level rates. Supplements: of papers the archive holds supplements for, how many the agent
    got any for, and the share of archived supplement files matched by count."""
    n = len(rows)
    supp = [r for r in rows if r["archive_supplements"]]
    vsupp = [r for r in rows if r.get("verified_supplements")]
    reps = [r for r in rows if "repo_own_gold" in r]
    rate = lambda k, rs: round(sum(bool(k(r)) for r in rs) / len(rs), 3) if rs else None
    return {"papers": n,
            "same_work": rate(lambda r: r["same_work"], rows),
            "same_id": rate(lambda r: r.get("same_id", r["same_work"]), rows),
            "full_text": rate(lambda r: r["same_work"] and r["full_text"], rows),
            "pdf": rate(lambda r: "article-pdf" in r["roles_matched"], [r for r in rows if "article-pdf" in r["archive_roles"]]),
            "xml": rate(lambda r: "article-xml" in r["roles_matched"], [r for r in rows if "article-xml" in r["archive_roles"]]),
            "supplement_papers": rate(lambda r: r["agent_supplements"], supp),
            "supplement_files": round(sum(min(r["agent_supplements"], r["archive_supplements"]) for r in supp)
                                      / max(1, sum(r["archive_supplements"] for r in supp)), 3) if supp else None,
            # Against the verified reference (eval-set/supplements.jsonl): every supplement the publisher
            # or PMC offers, not only what the archive happens to hold. Rows scored before it have no value.
            "supplement_papers_verified": rate(lambda r: r["verified_matched"] == r["verified_supplements"], vsupp),
            "supplement_files_verified": round(sum(r["verified_matched"] for r in vsupp)
                                               / sum(r["verified_supplements"] for r in vsupp), 3) if vsupp else None,
            "supplement_extra_files": sum(r.get("verified_extra", 0) for r in rows),
            "supplement_identical": round(sum(r["identical_supplements"] for r in supp)
                                          / max(1, sum(r["archive_supplements"] for r in supp)), 3) if supp else None,
            # Against eval-set/repos.jsonl: the repositories that are the paper's own, by a three-model vote.
            "repo_own_recall": round(sum(r["repo_own_found"] for r in reps) / max(1, sum(r["repo_own_gold"] for r in reps)), 3)
            if reps else None,
            "repo_own_precision": round(sum(r["repo_own_found"] for r in reps) / max(1, sum(r["repo_own_agent"] for r in reps)), 3)
            if reps else None,
            "repo_papers_exact": rate(lambda r: r["repo_own_found"] == r["repo_own_gold"] == r["repo_own_agent"], reps),
            "spend_usd": round(sum(r.get("spend_usd", 0) for r in rows), 4)}


def repo_score(gold: dict | None, found: list[dict]) -> dict:
    """Own repositories the agent marked, against the reference. No reference row: nothing to score."""
    if gold is None:
        return {}
    want, got = set(gold["own"]), {r["url"] for r in found if r["relation"] == "own"}
    return {"repo_own_gold": len(want), "repo_own_agent": len(got), "repo_own_found": len(want & got),
            "repo_missed": sorted(want - got), "repo_extra": sorted(got - want)}


def by_split(rows: list[dict]) -> dict:
    return {s: metrics([r for r in rows if r.get("split") == s]) for s in ("dev", "test")}


def compare(new: list[dict], old: list[dict]) -> str:
    """Metrics on the papers both versions have scored, and the papers whose result changed."""
    olds = {r["work_id"]: r for r in old}
    both = [r for r in new if r["work_id"] in olds]
    if not both:
        return "No papers in common with the baseline yet.\n"
    a, b = metrics([olds[r["work_id"]] for r in both]), metrics(both)
    lines = [f"Same {len(both)} papers, baseline -> this version:", "", "| Metric | Baseline | This version |",
             "| --- | ---: | ---: |"]
    lines += [f"| {k} | {a[k]} | {b[k]} |" for k in a if k != "papers"]
    changed = []
    for r in both:
        o = olds[r["work_id"]]
        if (o["full_text"], o["agent_supplements"], sorted(o["roles_matched"])) != (
                r["full_text"], r["agent_supplements"], sorted(r["roles_matched"])):
            changed.append(f"- {r['work_id']}: {', '.join(o['roles_matched']) or 'nothing'} ({o['agent_supplements']} supp) -> "
                           f"{', '.join(r['roles_matched']) or 'nothing'} ({r['agent_supplements']} supp)")
    return "\n".join(lines + ["", f"{len(changed)} papers changed:", *changed]) + "\n"


def report(rows: list[dict], version: str, total: dict) -> str:
    lines = [f"## Archival agent eval, version {version}", ""]
    for split, m in by_split(rows).items():
        lines.append(f"- **{split}**: {m['papers']} of {total.get(split, 0)} papers scored; same paper {m['same_work']}, "
                     f"full text {m['full_text']}, PDF {m['pdf']}, XML {m['xml']}, supplements (papers) "
                     f"{m['supplement_papers']}, supplements (files) {m['supplement_files']}, verified supplements (papers complete) "
                     f"{m['supplement_papers_verified']}, (files) {m['supplement_files_verified']}, own code repositories "
                     f"recall {m['repo_own_recall']} precision {m['repo_own_precision']}, spend {m['spend_usd']} USD")
    misses = [r for r in rows if not (r["same_work"] and r["full_text"])
              or (r["archive_supplements"] and not r["agent_supplements"])]
    lines += ["", f"### Misses ({len(misses)})", "", "| Work | Split | Archive | Agent | Supp archive / agent | Detail |",
              "| --- | --- | --- | --- | --- | --- |"]
    lines += [f"| {r['work_id']} | {r.get('split')} | {', '.join(r['archive_roles'])} | {', '.join(r['agent_roles'])} | "
              f"{r['archive_supplements']} / {r['agent_supplements']} | {(r.get('reason') or r.get('resolved_by') or '')[:80]} |"
              for r in misses]
    return "\n".join(lines) + "\n"


def run(papers: list[dict], results: Path, split: str, limit: int, cap_usd: float, paper_cap: float,
        use_browser: bool, archive_one=agent.archive_one, browser_factory=None, shard=(0, 1),
        out: Path | None = None) -> list[dict]:
    """Score papers not yet in results. With a shard (i, n) this process takes every n-th of them and
    appends to out (its own file), so n processes can run side by side."""
    done = load(results)
    batch = todo(papers, done, split, limit, shard)
    results = out or results
    reference = supplement_truth.load_reference()
    repo_ref = {x["work_id"]: x for x in load(REPOS)}
    llm = LLM(cap_usd=cap_usd)
    shared = browser_factory if browser_factory is not None else (SharedBrowser() if use_browser else None)
    with open(results, "a") as fh:
        for p in batch:
            spent = llm.spent_usd
            result = archive_one(p["title"], llm=llm, archived=set(), use_browser=use_browser,
                                 paper_cap=paper_cap, browser_factory=shared)
            row = {"title": p["title"], "split": p["split"], **bench.score(p, result),
                   "spend_usd": round(llm.spent_usd - spent, 5)}
            row |= supplement_truth.score(reference.get(p["work_id"]), row["agent_supplement_files"])
            row |= repo_score(repo_ref.get(p["work_id"]), result.get("code_repositories") or [])
            fh.write(json.dumps(row) + "\n")
            fh.flush()
            done.append(row)
            print(f"- {p['split']:4} {p['work_id']:42} full text {row['full_text']} supp "
                  f"{row['archive_supplements']}/{row['agent_supplements']}", flush=True)
            if not (row["same_work"] and row["full_text"]) or (row["archive_supplements"] and not row["agent_supplements"]):
                for st in row["steps"]:  # a miss's steps go in the log, to find its cause
                    print("    " + " ".join(f"{k}={str(v)[:110]}" for k, v in st.items() if k not in ("why",)), flush=True)
    if shared is not None and hasattr(shared, "close"):
        shared.close()
    return done


FULL_ROLES = {"article-pdf", "article-xml", "article-html", "preprint"}


def role_check(works: list[dict], reference: dict[str, dict], papers: list[dict] = ()) -> dict:
    """Every verified supplement the archive index holds must carry the role supplement, and every eval
    paper must hold a full text, not only a landing page: extraction reads only those roles. Also lists
    every paper in the index that holds a landing page and no full text, for the agent to fetch."""
    # The bucket's index/works.jsonl gives a count and the roles, not each file.
    listed = [w for w in works if isinstance(w.get("files"), list)]
    roles = {(w["work_id"], f["sha256"]): f["role"] for w in listed for f in w["files"]}
    held = {f["sha256"]: f["role"] for w in listed for f in w["files"]}
    checked, wrong = 0, []
    for wid, ref in reference.items():
        for s in ref.get("supplements") or []:
            role = roles.get((wid, s.get("sha256"))) or held.get(s.get("sha256"))
            if role is None:
                continue
            checked += 1
            if role != "supplement":
                wrong.append({"work_id": wid, "name": s["name"], "role": role})
    by_id = {w["work_id"]: {f["role"] for f in w["files"]} if isinstance(w.get("files"), list) else set(w.get("roles") or [])
             for w in works}
    landing_only = sorted(w for w, r in by_id.items() if "landing-page" in r and not r & FULL_ROLES)
    no_full = [p["work_id"] for p in papers if p["work_id"] in by_id and not by_id[p["work_id"]] & FULL_ROLES]
    return {"supplements_in_index": checked, "mislabelled": wrong,
            "labelled_as_supplement": round(1 - len(wrong) / checked, 3) if checked else None,
            "eval_papers_without_full_text": no_full, "landing_page_only": landing_only}


def index_works(root: Path) -> list[dict]:
    sys.path.insert(0, str(root / "kb" / "works"))
    import build as works_build
    return works_build.build(*works_build.load(root))


def run_shards(a, argv) -> None:
    """Start a.workers copies of this command, each on its own shard, then add their rows to results."""
    import subprocess
    args = list(argv if argv is not None else sys.argv[1:])
    procs = [subprocess.Popen([sys.executable, __file__, *args, "--shard", f"{i}/{a.workers}"])
             for i in range(a.workers)]
    for p in procs:
        p.wait()
    with open(a.results, "a") as fh:
        for i in range(a.workers):
            part = Path(f"{a.results}.shard{i}")
            if part.exists():
                fh.write(part.read_text())
                part.unlink()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    f = sub.add_parser("freeze")
    f.add_argument("--works", required=True)
    f.add_argument("--exclude", help="file of work ids to leave out (thin archived files)")
    f.add_argument("--plain", type=int, default=66)
    f.add_argument("--out", default=str(PAPERS))
    sub.add_parser("version")
    r = sub.add_parser("run")
    r.add_argument("--papers", default=str(PAPERS))
    r.add_argument("--split", choices=("dev", "test", "all"), default="dev")
    r.add_argument("--limit", type=int, default=30)
    r.add_argument("--results", required=True, help="this version's results.jsonl; appended to")
    r.add_argument("--out", required=True, help="folder for summary.md and metrics.json")
    r.add_argument("--cap-usd", type=float, default=1.0)
    r.add_argument("--paper-cap-usd", type=float, default=0.10)
    r.add_argument("--no-browser", action="store_true")
    r.add_argument("--browser-only", action="store_true", help="skip the open sources: scores the browser tier and its model")
    r.add_argument("--workers", type=int, default=1, help="papers fetched side by side, one process each")
    r.add_argument("--shard", help=argparse.SUPPRESS)
    rc = sub.add_parser("roles", help="check every verified supplement in the archive index is labelled one")
    rc.add_argument("--root", default=str(HERE.parents[1]))
    rc.add_argument("--works", help="a works.jsonl to check instead of building the index from --root")
    c = sub.add_parser("compare")
    c.add_argument("--results", required=True)
    c.add_argument("--baseline", required=True)
    a = p.parse_args(argv)
    if a.cmd == "version":
        print(agent_version())
    elif a.cmd == "freeze":
        works = load(Path(a.works))
        exclude = set(Path(a.exclude).read_text().split()) if a.exclude else set()
        rows = freeze(works, exclude, a.plain)
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        Path(a.out).write_text("".join(json.dumps(x) + "\n" for x in rows))
        print(f"{len(rows)} papers: {sum(x['split'] == 'dev' for x in rows)} dev, {sum(x['split'] == 'test' for x in rows)} test")
    elif a.cmd == "run":
        if a.browser_only:
            os.environ["ARCHIVE_AGENT_BROWSER_ONLY"] = "1"
        papers = load(Path(a.papers))
        if a.shard:
            i, n = map(int, a.shard.split("/"))
            run(papers, Path(a.results), a.split, a.limit, a.cap_usd / n, a.paper_cap_usd, not a.no_browser,
                shard=(i, n), out=Path(f"{a.results}.shard{i}"))
            return 0
        if a.workers > 1:
            run_shards(a, argv)
        rows = run(papers, Path(a.results), a.split, a.limit, a.cap_usd, a.paper_cap_usd, not a.no_browser)
        total = {s: sum(x["split"] == s for x in papers) for s in ("dev", "test")}
        out = Path(a.out)
        out.mkdir(parents=True, exist_ok=True)
        text = report(rows, agent_version(), total)
        (out / "summary.md").write_text(text)
        (out / "metrics.json").write_text(json.dumps({"version": agent_version(), **by_split(rows)}, indent=1) + "\n")
        print(text)
    elif a.cmd == "roles":
        works = load(Path(a.works)) if a.works else index_works(Path(a.root))
        out = role_check(works, supplement_truth.load_reference(), load(PAPERS))
        print(json.dumps({**out, "landing_page_only": len(out["landing_page_only"])}, indent=1))
        for w in out["landing_page_only"]:
            print("landing page only:", w, file=sys.stderr)
        return 1 if out["mislabelled"] or out["eval_papers_without_full_text"] else 0
    else:
        print(compare(load(Path(a.results)), load(Path(a.baseline))))
    return 0


if __name__ == "__main__":
    sys.exit(main())

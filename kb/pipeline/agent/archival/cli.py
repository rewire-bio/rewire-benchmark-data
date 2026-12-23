"""Run the archival agent on its cases and score it.

    uv run python -m kb.pipeline.agent.archival run --sets hard --split dev --provider local \\
        --model qwen3.6:35b-a3b --tape ~/archival-tape --live --out runs/r1

`--tape` keeps every web answer; with `--live` unknown URLs are fetched and recorded, without it the
run is offline and a URL not on tape answers "not recorded". Each run writes `results.jsonl` (one
row per case, with the agent's tool calls), `scores.jsonl` and `summary.json` to `--out`.

Every scored round is kept: `--round r3 --note "what changed"` appends a row (code version, model,
case set, scores) to `ledger.jsonl` beside this file, and `rounds.md` says for each idea whether
it was kept or reverted. `diff OLD_OUT NEW_OUT` lists the cases a change won and lost.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kb.pipeline.agent.archival import cases as case_sets
from kb.pipeline.agent.archival import policy
from kb.pipeline.agent.archival import task as archival_task
from kb.pipeline.agent.archival.web import Web, live_fetch
from kb.pipeline.agent.harness import BudgetExceeded, Runner


def run_cases(
    chosen: list[dict[str, Any]],
    runner: Runner | None,
    web_for: Callable[[], Web],
    out: Path,
    max_actions: int,
    system: str = archival_task.SYSTEM,
    fast: bool = False,
    workers: int = 1,
) -> dict[str, Any]:
    """Run each case with the agent, or with the fixed policy when `runner` is None. Code-only runs
    may use several `workers` (cases are independent); a local model serves one case at a time."""
    out.mkdir(parents=True, exist_ok=True)

    def one(case: dict[str, Any]) -> dict[str, Any]:
        try:
            if runner is None:
                return policy.run(case["request"], web_for(), max_actions=max_actions).row()
            return archival_task.archive(
                case["request"], runner, web_for(), max_actions=max_actions, system=system, fast=fast
            ).row()
        except BudgetExceeded:
            raise
        except Exception as exc:  # one broken case must not end the run
            return {"request": case["request"], "status": "error", "note": f"{type(exc).__name__}: {exc}"[:300]}

    scores = []
    pool = ThreadPoolExecutor(max(1, workers) if runner is None else 1)
    with pool, open(out / "results.jsonl", "w") as res, open(out / "scores.jsonl", "w") as sc:
        rows = pool.map(one, chosen)
        for case in chosen:
            try:
                got = next(rows)
            except BudgetExceeded as exc:
                print(f"stopped: {exc}")
                break
            s = case_sets.score(case, got)
            res.write(json.dumps({"case": case["id"], **got}, ensure_ascii=False) + "\n")
            sc.write(json.dumps(s) + "\n")
            res.flush()
            sc.flush()
            scores.append(s)
            print(f"{'ok  ' if s['right'] else 'MISS'} {case['id'][:50]:50} expect {s['expect']:11} got {s['status']}")
    summary = case_sets.summary(scores)
    (out / "summary.json").write_text(json.dumps(summary, indent=1) + "\n")
    return summary


LEDGER = Path(__file__).resolve().parent / "ledger.jsonl"


def code_version(system: str) -> str:
    """A hash of the agent's code and its system prompt: two runs with the same version ran the same agent."""
    h = hashlib.sha256(system.encode())
    for f in sorted(Path(__file__).resolve().parent.glob("*.py")):
        h.update(f.read_bytes())
    return h.hexdigest()[:12]


def ledger_row(a: argparse.Namespace, system: str, summary: dict[str, Any], seconds: float) -> dict[str, Any]:
    return {
        "round": a.round,
        "date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%MZ"),
        "code": code_version(system),
        "model": a.model or "none (fixed policy)",
        "provider": a.provider if a.model else "",
        "sets": a.sets,
        "split": a.split,
        "group": a.group,
        "shard": a.shard,
        "fast": a.fast,
        "max_turns": a.max_turns,
        "minutes": round(seconds / 60, 1),
        "cases": summary["cases"],
        "right": summary["right"],
        "wrong_files": summary["wrong_files"],
        "by_group": {k: v["right"] for k, v in summary["by_group"].items()},
        "note": a.note,
    }


def diff(old: Path, new: Path) -> list[str]:
    """Cases whose `right` changed between two runs' scores.jsonl."""
    before = {r["id"]: r for r in map(json.loads, (old / "scores.jsonl").read_text().splitlines())}
    lines = []
    for r in map(json.loads, (new / "scores.jsonl").read_text().splitlines()):
        b = before.get(r["id"])
        if b is not None and b["right"] != r["right"]:
            lines.append(f"{'WIN ' if r['right'] else 'LOSS'} {r['id']}: {b['status']} -> {r['status']}")
    return lines


def search_eval(chosen: list[dict[str, Any]], web: Web) -> dict[str, Any]:
    """How often code's searches list the requested work among the 8 records the agent sees: the plain
    search of the request, and (for citations) the search by first author and year. No model."""
    from kb.pipeline.agent.archival import copies

    def rank(recs: list[dict[str, Any]], case: dict[str, Any]) -> int:
        for i, r in enumerate(recs[:8], 1):
            if case_sets.same_work({"record": r}, case):
                return i
        return 0

    rows = []
    for c in chosen:
        author, year, words = copies.cited(c["request"])
        plain = rank(copies.records_for(c["request"], web), c)
        cite = rank(copies.records_for(words, web, author=author, year=year), c) if (author or year) else 0
        rows.append({"id": c["id"], "plain": plain, "cited": cite})
        print(f"{plain:2} {cite:2}  {c['request'][:70]}")
    n = len(rows) or 1
    return {
        "cases": len(rows),
        "plain_found": round(sum(bool(r["plain"]) for r in rows) / n, 3),
        "plain_first": round(sum(r["plain"] == 1 for r in rows) / n, 3),
        "either_found": round(sum(bool(r["plain"] or r["cited"]) for r in rows) / n, 3),
    }


def main(argv: list[str] | None = None, runner_for: Callable[..., Runner] = Runner) -> int:
    p = argparse.ArgumentParser(prog="archival")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the agent on cases and score it")
    r.add_argument("--sets", default="hard", help="comma list: hard, vague, regression")
    r.add_argument("--split", default="dev", choices=("dev", "test", "all"))
    r.add_argument("--group", default="", help="only cases of this group (closed-18dec, deposit, malformed-id)")
    r.add_argument("--limit", type=int, default=0)
    r.add_argument("--shard", default="", help="i/n: every n-th case from the i-th, to split a long round")
    r.add_argument("--provider", default="local")
    r.add_argument("--model", default="", help="the model; leave out to run the fixed policy (the baseline)")
    r.add_argument("--cap-usd", type=float, default=0.0)
    r.add_argument("--max-turns", type=int, default=40)
    r.add_argument("--max-actions", type=int, default=40)
    r.add_argument("--cache", default="kb/pipeline/agent/archival/.cache")
    r.add_argument("--tape", required=True, help="folder of recorded web answers")
    r.add_argument("--live", action="store_true", help="fetch and record URLs not on tape")
    r.add_argument("--system", default="", help="a file with another system prompt (a variant)")
    r.add_argument("--out", required=True)
    r.add_argument("--fast", action="store_true", help="run the fixed policy first; ask the model only when it fails")
    r.add_argument("--workers", type=int, default=1, help="cases at once, for code-only runs")
    r.add_argument("--round", default="", help="name of this round in the ledger (no ledger row when empty)")
    r.add_argument("--note", default="", help="what this round changed, for the ledger")
    r.add_argument("--ledger", default=str(LEDGER))
    se = sub.add_parser("search-eval", help="does code's search list the requested work? (no model)")
    se.add_argument("--sets", default="vague")
    se.add_argument("--split", default="dev", choices=("dev", "test", "all"))
    se.add_argument("--tape", required=True)
    se.add_argument("--live", action="store_true")
    d = sub.add_parser("diff", help="cases won and lost between two runs")
    d.add_argument("old")
    d.add_argument("new")
    a = p.parse_args(argv)
    if a.cmd == "search-eval":
        web = Web(live=live_fetch() if a.live else None, tape=Path(a.tape).expanduser())
        print(json.dumps(search_eval(case_sets.cases(a.sets.split(","), a.split), web), indent=1))
        return 0
    if a.cmd == "diff":
        print("\n".join(diff(Path(a.old), Path(a.new))) or "no case changed")
        return 0
    chosen = case_sets.cases(a.sets.split(","), a.split)
    if a.group:
        chosen = [c for c in chosen if c.get("group") == a.group]
    if a.shard:
        i, n = (int(x) for x in a.shard.split("/"))
        chosen = chosen[i - 1 :: n]
    chosen = chosen[: a.limit or None]
    runner = runner_for(Path(a.cache), a.cap_usd, a.provider, a.model, max_turns=a.max_turns) if a.model else None
    tape = Path(a.tape).expanduser()
    live = live_fetch() if a.live else None
    system = Path(a.system).read_text() if a.system else archival_task.SYSTEM
    start = time.monotonic()
    summary = run_cases(
        chosen, runner, lambda: Web(live=live, tape=tape), Path(a.out), a.max_actions, system, a.fast, a.workers
    )
    print(json.dumps(summary, indent=1))
    if a.round:
        row = ledger_row(a, system, summary, time.monotonic() - start)
        (Path(a.out) / "ledger-row.json").write_text(json.dumps(row) + "\n")
        with open(a.ledger, "a") as f:
            f.write(json.dumps(row) + "\n")
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

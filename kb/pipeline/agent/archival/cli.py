"""Run the archival agent on its cases and score it.

    uv run python -m kb.pipeline.agent.archival run --sets hard --split dev --provider local \\
        --model qwen3.6:35b-a3b --tape ~/archival-tape --live --out runs/r1

`--tape` keeps every web answer; with `--live` unknown URLs are fetched and recorded, without it the
run is offline and a URL not on tape answers "not recorded". Each run writes `results.jsonl` (one
row per case, with the agent's tool calls), `scores.jsonl` and `summary.json` to `--out`.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Callable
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
) -> dict[str, Any]:
    """Run each case with the agent, or with the fixed policy when `runner` is None."""
    out.mkdir(parents=True, exist_ok=True)
    scores = []
    with open(out / "results.jsonl", "w") as res, open(out / "scores.jsonl", "w") as sc:
        for case in chosen:
            try:
                if runner is None:
                    got = policy.run(case["request"], web_for(), max_actions=max_actions).row()
                else:
                    got = archival_task.archive(
                        case["request"], runner, web_for(), max_actions=max_actions, system=system, fast=fast
                    ).row()
            except BudgetExceeded as exc:
                print(f"stopped: {exc}")
                break
            except Exception as exc:  # one broken case must not end the run
                got = {"request": case["request"], "status": "error", "note": f"{type(exc).__name__}: {exc}"[:300]}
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


def main(argv: list[str] | None = None, runner_for: Callable[..., Runner] = Runner) -> int:
    p = argparse.ArgumentParser(prog="archival")
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="run the agent on cases and score it")
    r.add_argument("--sets", default="hard", help="comma list: hard, regression")
    r.add_argument("--split", default="dev", choices=("dev", "test", "all"))
    r.add_argument("--group", default="", help="only cases of this group (closed-18dec, deposit, malformed-id)")
    r.add_argument("--limit", type=int, default=0)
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
    a = p.parse_args(argv)
    chosen = case_sets.cases(a.sets.split(","), a.split)
    if a.group:
        chosen = [c for c in chosen if c.get("group") == a.group]
    chosen = chosen[: a.limit or None]
    runner = runner_for(Path(a.cache), a.cap_usd, a.provider, a.model, max_turns=a.max_turns) if a.model else None
    tape = Path(a.tape).expanduser()
    live = live_fetch() if a.live else None
    system = Path(a.system).read_text() if a.system else archival_task.SYSTEM
    summary = run_cases(chosen, runner, lambda: Web(live=live, tape=tape), Path(a.out), a.max_actions, system, a.fast)
    print(json.dumps(summary, indent=1))
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())

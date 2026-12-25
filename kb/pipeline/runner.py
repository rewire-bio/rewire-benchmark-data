"""Runs the stages over papers, reusing every output that is still current.

For each paper, each stage in order:

- A stage before `start` is not rerun: its stored output at the current version is used as it is,
  even if made from other inputs; with none at this version, the newest output of an earlier version
  that still fits the contract. If there is none at all, the stage runs (and spends from the budget).
- From `start` on, a stored output is reused when it was made at the current version from the same
  inputs (the hash of the upstream outputs). Otherwise the stage runs and its eval scores the output.
  `force` reruns every stage from `start` even when its output is current.
- A stage that is not ready runs as a stub: nothing is stored and later stages are skipped for the
  paper, with the reason in the report.
- A paid stage spends from one budget for the whole run. A stage that would go past the cap stops
  for that paper (the stages after it are skipped); later papers still run, so those whose outputs
  are stored are scored without spending.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import subprocess
import sys
import time
import traceback
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from pydantic import BaseModel, ValidationError

from kb.pipeline.contracts import Envelope, EvalResult, InputRef, PaperRun, RunReport, StageRun, Work
from kb.pipeline.events import Trail
from kb.pipeline.stage import ROOT, Context, Skip, Stage, Stop, sha256
from kb.pipeline.store import Store


def payload_hash(payload: dict[str, Any]) -> str:
    return sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode())


def commit() -> str:
    """The git commit the code ran from: GITHUB_SHA on a runner, else HEAD, else unknown."""
    if os.environ.get("GITHUB_SHA"):
        return os.environ["GITHUB_SHA"]
    try:
        out = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return out.stdout.strip()


def now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def stored(stage: Stage, version: str, work: Work, store: Store) -> tuple[Envelope | None, BaseModel | None]:
    """The stored envelope and its validated output, or (None, None)."""
    env = store.read(stage.folder, version, work.work_id)
    if env is None:
        return None, None
    return env, stage.output.model_validate(env.payload) if env.status == "ok" else None


def earlier(stage: Stage, work: Work, store: Store) -> tuple[Envelope, BaseModel] | None:
    """The newest stored output of the stage at any version, when it still fits the stage's contract."""
    env = store.newest(stage.folder, work.work_id)
    if env is None:
        return None
    try:
        return env, stage.output.model_validate(env.payload)
    except ValueError:
        return None  # made under a contract the stage no longer reads


def adopted(stage: Stage, version: str, work: Work, store: Store, inputs: dict[str, BaseModel]) -> BaseModel | None:
    """An output written outside the pipeline (the bucket runner's extractions), when the stage accepts it."""
    adopt: Callable[..., BaseModel | None] | None = getattr(stage, "adopt", None)
    legacy_folder = getattr(stage, "adopt_folder", None)
    if adopt is None or legacy_folder is None:
        return None
    path = store.legacy_path(legacy_folder, version, work.work_id)
    if not path.is_file():
        return None
    try:
        return adopt(json.loads(path.read_text()), work, inputs)
    except (ValueError, ValidationError):
        return None


def run_paper(
    work: Work,
    stages: list[Stage],
    versions: dict[str, str],
    store: Store,
    ctx: Context,
    start: int,
    stop: int,
    force: bool,
    trail: Trail | None = None,
) -> PaperRun:
    """One paper through the stages."""
    trail = trail or Trail()
    outputs: dict[str, BaseModel] = {}
    hashes: dict[str, str] = {}
    runs: list[StageRun] = []
    blocked = ""
    lost: dict[str, str] = {}
    clock: list[tuple[str, float]] = []

    def done(run: StageRun) -> None:
        runs.append(run)
        trail.stage_end(work.work_id, run)

    for i, stage in enumerate(stages[: stop + 1]):
        clock.append((stage.name, time.monotonic()))
        version = versions[stage.name]
        # The spend cap and a stub stop the paper. Any other loss stops only the stages that need
        # the lost output, so a stage nothing reads yet cannot take the paper down with it.
        waits = blocked or next((lost[n] for n in stage.needs if n in lost and n not in stage.optional), "")
        needs = [n for n in stage.needs if n in outputs or n not in stage.optional]
        if waits:
            lost[stage.name] = waits
            done(StageRun(stage=stage.name, version=version, status="skipped", reused=False, reason=waits))
            continue
        not_ready = stage.ready()
        if not_ready:
            done(StageRun(stage=stage.name, version=version, status="stub", reused=False, reason=not_ready))
            blocked = f"{stage.name} is a stub"
            continue
        if stage.needs:
            refs = [InputRef(stage=n, version=versions[n], sha256=hashes[n]) for n in needs]
        else:
            refs = [InputRef(stage="work", version="", sha256=payload_hash(work.model_dump()))]
        own = stage.of_work(work)
        if own is not None and stage.needs:
            # what the stage reads of the work itself, beside the outputs it needs: a change there
            # (the source record a paper's records cite) must not leave a stored output or skip standing
            refs.append(InputRef(stage="work", version="", sha256=payload_hash({"of_work": own})))
        input_sha = sha256("|".join(r.sha256 for r in refs).encode())
        contract = stage.contract()
        common = {
            "stage": stage.name,
            "version": version,
            "contract": contract,
            "work_id": work.work_id,
            "inputs": refs,
            "input_sha256": input_sha,
        }
        inputs = {n: outputs[n] for n in needs}
        env, output = stored(stage, version, work, store)
        # An output written outside the pipeline is taken when nothing current is stored: either
        # nothing at all, or an output made from other inputs or under an older contract.
        current = env is not None and env.input_sha256 == input_sha and env.contract == contract
        if not current and (taken := adopted(stage, version, work, store, inputs)) is not None:
            output = taken
            env = Envelope(
                **common,
                status="ok",
                reason="adopted from the bucket runner",
                cost_usd=stage.cost(output),
                created_at=now(),
                payload=output.model_dump(),
                eval=stage.evaluate(work, output, inputs, ctx),
            )
            store.write(stage.folder, env)
        if i < start:
            # Before `start`, any stored output at the current version is used as it is. With none
            # at this version, the newest output of an earlier version is used: a change to the
            # stage's code is no reason to run it when the run was told to start later (structure
            # would call its paid table reader again). A stage with no stored output at all runs, so
            # a paper new to the pipeline can still start from a later stage.
            if env is None and (older := earlier(stage, work, store)) is not None:
                env, output = older
            reuse = env is not None and env.status == "ok"
        else:
            reuse = (
                env is not None
                and env.input_sha256 == input_sha
                and env.contract == contract
                and not force
                and env.status in ("ok", "skipped")
            )
        if reuse:
            assert env is not None
            done(
                StageRun(
                    stage=stage.name,
                    version=version,
                    status=env.status,
                    reused=True,
                    reason=env.reason,
                    cost_usd=0.0,
                    eval=env.eval,
                )
            )
        else:
            spent_before = ctx.budget.mine
            trail.stage_start(work.work_id, stage.name, version)
            try:
                try:
                    output = stage.run(work, inputs, ctx)
                finally:
                    ctx.budget.release()  # an offer the stage did not charge is no longer held for it
                evaluation = stage.evaluate(work, output, inputs, ctx)
            except Skip as skip:
                env = Envelope(
                    **common,
                    status="skipped",
                    reason=str(skip),
                    created_at=now(),
                )
                store.write(stage.folder, env)
                done(StageRun(stage=stage.name, version=version, status="skipped", reused=False, reason=str(skip)))
                lost[stage.name] = f"{stage.name} skipped"
                continue
            except Stop as cap:
                done(
                    StageRun(
                        stage=stage.name,
                        version=version,
                        status="error",
                        reused=False,
                        reason=f"stopped at the spend cap: {cap}",
                        cost_usd=round(ctx.budget.mine - spent_before, 4),
                    )
                )
                blocked = f"{stage.name} stopped at the spend cap"
                continue
            except Exception as exc:
                trail.stage_error(exc)
                tail = traceback.format_exception_only(exc)[-1].strip()
                done(StageRun(stage=stage.name, version=version, status="error", reused=False, reason=tail))
                lost[stage.name] = f"{stage.name} failed"
                continue
            env = Envelope(
                **common,
                status="ok",
                cost_usd=round(ctx.budget.mine - spent_before, 4),
                created_at=now(),
                payload=output.model_dump(),
                eval=evaluation,
            )
            # Files beside the envelope first (rule P15), so a stored envelope always has its files.
            for name, data in getattr(output, "beside", dict)().items():
                store.write_beside(stage.folder, version, work.work_id, name, data)
            store.write(stage.folder, env)
            done(
                StageRun(
                    stage=stage.name, version=version, status="ok", reused=False, cost_usd=env.cost_usd, eval=evaluation
                )
            )
        if env.status != "ok":
            lost[stage.name] = f"{stage.name} {env.status}"
            continue
        assert output is not None
        outputs[stage.name] = output
        hashes[stage.name] = payload_hash(env.payload)
    progress(work.work_id, clock, runs)
    trail.paper_end(work.work_id)
    return PaperRun(work_id=work.work_id, stages=runs)


def progress(work_id: str, clock: list[tuple[str, float]], runs: list[StageRun]) -> None:
    """One line per paper as it finishes, with each stage's seconds, so a slow paper shows in the
    log while the run is still going."""
    ends = [t for _, t in clock[1:]] + [time.monotonic()]
    took = [f"{r.stage} {r.status}{' (stored)' if r.reused else ''} {end - at:.0f}s"
            for (_, at), end, r in zip(clock, ends, runs, strict=True)]  # fmt: skip
    print(f"{now()} {work_id}: " + ", ".join(took), file=sys.stderr, flush=True)


def summary(stages: list[Stage], papers: list[PaperRun]) -> dict[str, dict[str, Any]]:
    out: dict[str, dict[str, Any]] = {}
    for stage in stages:
        rows = [r for p in papers for r in p.stages if r.stage == stage.name]
        if not rows:
            continue
        statuses: dict[str, int] = {}
        for r in rows:
            statuses[r.status] = statuses.get(r.status, 0) + 1
        evals: list[EvalResult] = [r.eval for r in rows if r.eval is not None]
        out[stage.name] = {
            "runs": statuses,
            "reused": sum(r.reused for r in rows),
            "cost_usd": round(sum(r.cost_usd for r in rows), 4),
            "eval": Stage.summarise(evals),
        }
    return out


def run(
    works: list[Work],
    stages: list[Stage],
    store: Store,
    ctx: Context,
    start: int = 0,
    stop: int | None = None,
    force: bool = False,
    run_id: str | None = None,
    workers: int = 1,
    trail: Trail | None = None,
) -> RunReport:
    stop = len(stages) - 1 if stop is None else stop
    if not 0 <= start <= stop < len(stages):
        raise ValueError("the start stage must come before the stop stage")
    started = now()
    run_id = run_id or started.replace(":", "").replace("-", "")
    trail = trail or Trail()
    versions = {s.name: ("stub" if s.ready() else s.version()) for s in stages}
    made_by = {"git_commit": commit(), "created_at": started}
    for s in stages[start : stop + 1]:
        if versions[s.name] != "stub":
            store.describe(s.folder, versions[s.name], {**s.describe(), **made_by})
    # Papers wait on model calls, not on this machine, so several run at once; reports keep the order.
    ctx.budget.shares = max(1, min(workers, len(works)))
    trail.run_start(
        len(works),
        run_id=run_id,
        stages=[s.name for s in stages[start : stop + 1]],
        versions=versions,
        cap_usd=ctx.budget.cap_usd,
        workers=ctx.budget.shares,
        git_commit=made_by["git_commit"],
    )
    with ThreadPoolExecutor(max_workers=ctx.budget.shares) as pool, trail.beating():
        papers = list(
            pool.map(lambda work: run_paper(work, stages, versions, store, ctx, start, stop, force, trail), works)
        )
    trail.run_end(spent_usd=round(ctx.budget.spent_usd, 4))
    return RunReport(
        run_id=run_id,
        started_at=started,
        versions=versions,
        start=stages[start].name,
        stop=stages[stop].name,
        cap_usd=ctx.budget.cap_usd,
        spent_usd=round(ctx.budget.spent_usd, 4),
        papers=papers,
        summary=summary(stages, papers),
    )

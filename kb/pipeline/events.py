"""The live trail of a pipeline run: what each paper is doing now, and why a stage failed.

A `Trail` writes one JSON line per event to `<root>/derived/runs/<run>.events.jsonl` as it happens,
and the lines a person needs to the log (stderr):

    run_start, run_end      the papers, stages, cap and versions; the spend at the end
    stage_start, stage_end  one pair per stage a paper runs, with status, seconds, cost and reason
    stage_error             the full traceback of a stage that raised, written when it raises
    model_call              one model call: model, stored or paid, seconds, tokens, cost, or its error
    agent_start, agent_end  one agent session: stop reason, turns, tool counts, cost, or its error
    agent_tool              each tool the agent calls, as it calls it
    heartbeat               every `beat` seconds: each paper in flight, its stage and what it has done

`pipeline status` reads the file back, so the state of a run can be asked for while it is going.

Events hold names, counts, seconds, tokens and costs. They never hold what a tool was given or
returned, a prompt or an answer, so the file can be kept beside the run report. An error is written
as it was raised (its message cut to 500 characters, a stage's traceback whole).

The words go to a second file when the trail is given a `trace` (trace.py): every question with its
answer, every message of an agent session, every page the table reader was sent. The watchers below
write both.

The model session, the agent runner and the PDF table reader are watched from outside (`watch_*`
replace one method on the object a stage is about to use), so no file that shapes a stage's version
changes.
"""

from __future__ import annotations

import contextvars
import datetime as dt
import hashlib
import itertools
import json
import os
import sys
import threading
import time
import traceback
from collections import Counter
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TextIO

from kb.pipeline import trace

SUFFIX = ".events.jsonl"
SLOW = 120.0  # seconds: a model call slower than this is said in the log


def now() -> str:
    return dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def brief(error: BaseException, limit: int = 500) -> str:
    return f"{type(error).__name__}: {error}"[:limit]


def refusal(error: BaseException, took: float) -> dict[str, Any]:
    """The fields of a call that raised. A call refused at the spend cap (BudgetExceeded, of the model
    session or of the agent harness) is not a failure of the call, and is not counted as one."""
    if type(error).__name__ == "BudgetExceeded":
        return {"seconds": took, "refused": str(error)[:500]}
    return {"seconds": took, "error": brief(error)}


def outcome(fields: dict[str, Any]) -> str:
    return f"refused at the spend cap: {fields['refused']}" if "refused" in fields else f"failed: {fields['error']}"


def span(seconds: float) -> str:
    return f"{seconds:.0f}s" if seconds < 120 else f"{seconds // 60:.0f}m{seconds % 60:02.0f}s"


@dataclass
class Scope:
    """One stage of one paper while it runs, and what has been seen of it so far."""

    work: str
    stage: str
    since: float
    last: float
    counts: Counter = field(default_factory=Counter)
    cost_usd: float = 0.0

    def doing(self, at: float) -> str:
        c = self.counts
        parts = [f"{self.work} {self.stage} {span(at - self.since)}"]
        if c["model_call"]:
            parts.append(f"{c['model_call']} model calls ({c['stored']} stored)")
        if c["agent_start"]:
            parts.append(f"{c['agent_start'] - c['agent_end']} agent sessions open, {c['agent_end']} done")
        if c["agent_tool"]:
            parts.append(f"{c['agent_tool']} tool calls")
        if c["failed"]:
            parts.append(f"{c['failed']} failed calls")
        if c["refused"]:
            parts.append(f"{c['refused']} refused at the spend cap")
        parts.append(f"${self.cost_usd:.3f}")
        parts.append(f"last event {span(at - self.last)} ago")
        return ", ".join(parts)


# The agent session a thread is in: set around Runner.run, read where the agent's messages arrive.
SESSION: contextvars.ContextVar[tuple[Scope | None, int] | None] = contextvars.ContextVar("session", default=None)
# The page a PDF table reader is on (first 16 characters of the file's sha256, then the page number).
PAGE: contextvars.ContextVar[str | None] = contextvars.ContextVar("page", default=None)


class Trail:
    def __init__(
        self,
        path: Path | None = None,
        stream: TextIO | None = None,
        beat: float = 0.0,
        clock: Callable[[], float] = time.monotonic,
        trace: Any = None,
    ):
        self.path, self.stream, self.beat, self.clock = path, stream, beat, clock
        self.trace = trace  # a trace.Trace, or None: the words are then not kept
        self.live: dict[str, Scope] = {}
        self.papers, self.done, self.cost_usd = 0, 0, 0.0
        self._lock = threading.Lock()
        self._file: TextIO | None = None
        self._here = threading.local()

    def emit(self, event: str, scope: Scope | None = None, say: str = "", **fields: Any) -> None:
        """Write one event; `say` also goes to the log, with the time and the paper and stage."""
        at = now()
        row = {"at": at, "event": event}
        if scope is not None:
            row.update(work=scope.work, stage=scope.stage)
        row.update(fields)
        with self._lock:
            cost = float(fields.get("cost_usd") or 0.0) if event in ("model_call", "agent_end") else 0.0
            self.cost_usd += cost
            if scope is not None:
                scope.counts[event] += 1
                scope.counts["stored"] += bool(fields.get("cached")) and event == "model_call"
                scope.counts["failed"] += bool(fields.get("error"))
                scope.counts["refused"] += bool(fields.get("refused"))
                scope.cost_usd += cost
                scope.last = self.clock()
            if self.path is not None:
                if self._file is None:
                    self.path.parent.mkdir(parents=True, exist_ok=True)
                    self._file = self.path.open("a")
                self._file.write(json.dumps(row, ensure_ascii=False) + "\n")
                self._file.flush()
            if say:
                where = f"{scope.work} {scope.stage}: " if scope is not None else ""
                print(f"{at} {where}{say}", file=self.stream or sys.stderr, flush=True)
        if event in ("stage_start", "stage_end", "stage_error"):
            self.keep(event, scope, **fields)

    def keep(self, kind: str, scope: Scope | None = None, **fields: Any) -> None:
        """Write one row of the run's trace (the words of a step), when the run keeps one."""
        if self.trace is not None:
            self.trace.keep(kind, scope.work if scope else None, scope.stage if scope else None, **fields)

    def here(self) -> Scope | None:
        """The stage the calling thread is running, if any."""
        return getattr(self._here, "scope", None)

    def run_start(self, papers: int, **fields: Any) -> None:
        self.papers = papers
        self.emit("run_start", say=f"run started: {papers} papers", papers=papers, **fields)

    def run_end(self, **fields: Any) -> None:
        self.emit("run_end", say=f"run ended: {self.done} of {self.papers} papers", **fields)
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None
        if self.trace is not None:
            self.trace.close()

    def stage_start(self, work: str, stage: str, version: str) -> None:
        at = self.clock()
        scope = Scope(work, stage, at, at)
        self._here.scope = scope
        with self._lock:
            self.live[work] = scope
        self.emit("stage_start", scope, say="started", version=version)

    def stage_error(self, error: BaseException) -> None:
        """The traceback of the stage the calling thread is running, written now, not at the run's end."""
        scope = self.here()
        text = "".join(traceback.format_exception(error))
        self.emit("stage_error", scope, say="failed\n" + text.rstrip(), error=brief(error), traceback=text)
        if os.environ.get("GITHUB_ACTIONS") and scope is not None:
            # An annotation on the run's page while the run is still going.
            line = brief(error).replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
            print(f"::error title={scope.stage} failed for {scope.work}::{line}", flush=True)

    def stage_end(self, work: str, run: Any) -> None:
        """`run` is the paper's StageRun for a stage: one it ran, or one that was stored or skipped."""
        scope = self.here()
        if scope is not None and scope.stage == run.stage and scope.work == work:
            self._here.scope = None
            with self._lock:
                self.live.pop(work, None)
            seconds = round(self.clock() - scope.since, 1)
            said = f"{run.status} in {span(seconds)}"
        else:
            scope, seconds = Scope(work, run.stage, 0.0, 0.0), 0.0
            said = f"{run.status}{' (stored)' if run.reused else ''}"
        if run.cost_usd:
            said += f", ${run.cost_usd:.4f}"
        if run.eval is not None:
            said += f", eval {run.eval.status}"
        if run.reason:
            said += f": {run.reason}"
        self.emit(
            "stage_end",
            scope,
            say=said,
            status=run.status,
            reused=run.reused,
            seconds=seconds,
            spent_usd=run.cost_usd,
            eval=run.eval.status if run.eval is not None else None,
            reason=run.reason,
        )

    def paper_end(self, work: str) -> None:
        with self._lock:
            self.done += 1
            done = self.done
        self.emit("paper_end", work=work, done=done, papers=self.papers)

    def pulse(self) -> None:
        """One heartbeat: every paper in flight, its stage and what has been seen of it."""
        at = self.clock()
        with self._lock:
            doing = [scope.doing(at) for scope in self.live.values()]
            head = f"{self.done} of {self.papers} papers done, {len(doing)} in a stage, ${self.cost_usd:.3f} seen"
        self.emit("heartbeat", say="\n  ".join([head, *doing]), done=self.done, cost_usd_seen=self.cost_usd)

    @contextmanager
    def beating(self) -> Iterator[None]:
        """Pulse every `beat` seconds until the block ends."""
        if self.beat <= 0:
            yield
            return
        stop = threading.Event()

        def loop() -> None:
            while not stop.wait(self.beat):
                self.pulse()

        thread = threading.Thread(target=loop, name="trail-heartbeat", daemon=True)
        thread.start()
        try:
            yield
        finally:
            stop.set()
            thread.join()


ASKED = ("model", "system", "content", "schema", "repeat")  # Session.ask's arguments, in order


def watch_session(session: Any, trail: Trail) -> Any:
    """Report every `ask` of a model session (kb/experiments/llm.py) under the calling thread's stage."""
    scope, ask = trail.here(), session.ask

    def watched(*args: Any, **kwargs: Any) -> dict:
        model = kwargs.get("model") or (args[0] if args else None)
        asked = {**dict(zip(ASKED, args, strict=False)), **kwargs}
        asked = {k: asked[k] for k in ("system", "content", "repeat") if k in asked}
        began = trail.clock()
        try:
            record = ask(*args, **kwargs)
        except Exception as error:
            fields = refusal(error, round(trail.clock() - began, 1))
            trail.emit("model_call", scope, say=f"model call to {model} {outcome(fields)}", model=model, **fields)
            trail.keep("model_call", scope, model=model, **asked, **fields)
            raise
        took = round(trail.clock() - began, 1)
        cached, usage = bool(record.get("cached")), record.get("usage") or {}
        empty = record.get("data") is None
        say = ""
        if empty:
            say = f"model call to {model} gave no answer ({record.get('stop_reason')})"
        elif took >= SLOW:
            say = f"model call to {model} took {span(took)}"
        trail.emit(
            "model_call",
            scope,
            say=say,
            model=record.get("model") or model,
            cached=cached,
            seconds=took,
            cost_usd=0.0 if cached else record.get("cost_usd") or 0.0,
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            stop_reason=record.get("stop_reason"),
        )
        trail.keep(
            "model_call",
            scope,
            model=record.get("model") or model,
            cached=cached,
            seconds=took,
            stop_reason=record.get("stop_reason"),
            **asked,
            data=record.get("data"),
        )
        return record

    session.ask = watched
    return session


def _sdk_query() -> Any:  # pragma: no cover - the real SDK, which starts Claude Code
    from kb.pipeline.agent.harness import _sdk_query

    return _sdk_query()


def watching(query: Any, trail: Trail) -> Any:
    """`query` (None for the SDK's own), reporting each tool the agent calls as the message arrives."""

    async def watched(**kwargs: Any) -> Any:
        source = query or _sdk_query()
        session = SESSION.get()
        if session is not None:
            trail.keep(
                "agent_pass",
                session[0],
                agent=session[1],
                prompt=kwargs.get("prompt"),
                allowed=[str(t).rsplit("__", 1)[-1] for t in getattr(kwargs.get("options"), "allowed_tools", [])],
                resumed=bool(getattr(kwargs.get("options"), "resume", None)),
            )
        async for message in source(**kwargs):
            content = getattr(message, "content", None)
            if session is not None and isinstance(content, list):
                for block in content:
                    name = getattr(block, "name", None)
                    if isinstance(name, str) and hasattr(block, "input"):
                        trail.emit("agent_tool", session[0], agent=session[1], tool=name.rsplit("__", 1)[-1])
                trail.keep("agent_message", session[0], agent=session[1], blocks=trace.blocks(content))
            elif session is not None and hasattr(message, "subtype") and hasattr(message, "num_turns"):
                trail.keep(
                    "agent_message",
                    session[0],
                    agent=session[1],
                    result=message.subtype,
                    turns=message.num_turns,
                    is_error=bool(getattr(message, "is_error", False)),
                    said=getattr(message, "result", None),
                )
            yield message

    return watched


def stored_key(runner: Any, task: Any) -> str | None:
    """The name of the file a harness.Runner keeps this task's answer in, so a trace row leads to it."""
    if not hasattr(runner, "max_turns"):
        return None
    from kb.pipeline.agent import harness

    return "agent-" + harness.task_key(
        runner.provider, runner.model, runner.effort, runner.max_turns, task, runner.context, runner.repeat
    )


def watch_runner(runner: Any, trail: Trail) -> Any:
    """Report every agent session of a harness.Runner under the calling thread's stage: its start,
    each tool call, and how it ended."""
    scope, run, numbers = trail.here(), runner.run, itertools.count(1)
    if hasattr(runner, "query"):
        runner.query = watching(runner.query, trail)

    def watched(*args: Any, **kwargs: Any) -> dict:
        n = next(numbers)
        began = trail.clock()
        trail.emit("agent_start", scope, agent=n)
        task = kwargs.get("task") or (args[0] if args else None)
        trail.keep(
            "agent_task",
            scope,
            agent=n,
            key=stored_key(runner, task),
            system=getattr(task, "system", None),
            prompt=getattr(task, "prompt", None),
            tools=[t.name for t in getattr(task, "tools", [])],
        )
        token = SESSION.set((scope, n))
        try:
            record = run(*args, **kwargs)
        except Exception as error:
            fields = refusal(error, round(trail.clock() - began, 1))
            trail.emit("agent_end", scope, say=f"agent session {n} {outcome(fields)}", agent=n, **fields)
            trail.keep("agent_result", scope, agent=n, **fields)
            raise
        finally:
            SESSION.reset(token)
        took = round(trail.clock() - began, 1)
        cached, usage = bool(record.get("cached")), record.get("usage") or {}
        tools = dict(Counter(c["tool"] for c in record.get("calls") or []))
        cost = 0.0 if cached else record.get("cost_usd") or 0.0
        failed = bool(record.get("is_error")) or not record.get("answers")
        say = ""
        if failed:
            # An error result's text is the error Claude Code or the API gave, not the paper's.
            said = f": {record.get('said')}" if record.get("is_error") and record.get("said") else ""
            say = f"agent session {n} gave no answer ({record.get('stop')}){said}"
        elif not cached:
            say = (
                f"agent session {n}: {record.get('stop')}, {record.get('turns')} turns, "
                f"{sum(tools.values())} tool calls, ${cost:.4f}, {span(took)}"
            )
        trail.emit(
            "agent_end",
            scope,
            say=say,
            agent=n,
            cached=cached,
            seconds=took,
            cost_usd=cost,
            stop=record.get("stop"),
            turns=record.get("turns"),
            passes=record.get("passes"),
            tools=tools,
            answers=len(record.get("answers") or []),
            input_tokens=usage.get("input_tokens"),
            output_tokens=usage.get("output_tokens"),
            model=record.get("model"),
            **({"error": str(record.get("stop"))} if failed else {}),
        )
        trail.keep(
            "agent_result",
            scope,
            agent=n,
            cached=cached,
            seconds=took,
            stop=record.get("stop"),
            said=record.get("said"),
            turns=record.get("turns"),
            passes=record.get("passes"),
            answers=record.get("answers"),
            calls=record.get("calls"),
            # a stored session has no messages to keep: what its tools returned is in what was stored
            transcript=record.get("transcript") if cached else None,
        )
        return record

    runner.run = watched
    return runner


def watch_reader(reader: Any, trail: Trail, prices: dict[str, tuple[float, float]] | None = None) -> Any:
    """Report every paid page a PDF table reader asks about under the calling thread's stage. The
    reader keeps a failed call to itself (the page is read by the rules instead), so this is the
    only place its error is seen."""
    scope, post = trail.here(), reader.post

    def watched(payload: dict, *args: Any, **kwargs: Any) -> dict:
        model = str(payload.get("model"))
        began = trail.clock()
        page = PAGE.get()
        try:
            reply = post(payload, *args, **kwargs)
        except Exception as error:
            fields = refusal(error, round(trail.clock() - began, 1))
            trail.emit(
                "model_call", scope, say=f"table reader call to {model} {outcome(fields)}", model=model, **fields
            )
            trail.keep("reader_call", scope, model=model, page=page, messages=payload.get("messages"), **fields)
            raise
        trail.keep(
            "reader_call",
            scope,
            model=model,
            page=page,
            seconds=round(trail.clock() - began, 1),
            messages=payload.get("messages"),
            reply=[(c.get("message") or {}).get("content") for c in reply.get("choices") or []],
        )
        usage = reply.get("usage") or {}
        tokens_in, tokens_out = usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)
        price_in, price_out = (prices or {}).get(model, (0.0, 0.0))
        trail.emit(
            "model_call",
            scope,
            model=model,
            cached=False,
            seconds=round(trail.clock() - began, 1),
            cost_usd=round((tokens_in * price_in + tokens_out * price_out) / 1_000_000, 6),
            input_tokens=tokens_in,
            output_tokens=tokens_out,
        )
        return reply

    reader.post = watched
    if hasattr(reader, "ask"):
        ask = reader.ask

        def asked(media: str, blob: bytes, text: str, name: str) -> Any:
            tables = ask(media, blob, text, name)
            page = PAGE.get()
            fields = {"page": page, "name": name, "media": media, "bytes": len(blob)}
            if tables is None:
                # a reply that is no JSON, a failed call or the cap: the reader keeps which to itself
                trail.emit("reader_page", scope, say=f"table reader gave no answer for page {page or name}", **fields)
            trail.keep("reader_page", scope, tables=tables, **fields)
            return tables

        reader.ask = asked
    if callable(reader):
        kind = type(reader)

        def call(self: Any, data: bytes, number: int, lines: Any) -> Any:
            token = PAGE.set(f"{hashlib.sha256(data).hexdigest()[:16]}:{number}")
            try:
                return kind.__call__(self, data, number, lines)
            finally:
                PAGE.reset(token)

        # the reader is called as a function, which Python looks up on the class
        reader.__class__ = type(kind.__name__, (kind,), {"__call__": call})
    return reader


def latest(root: Path) -> Path | None:
    """The events file of the run that wrote last under `root`."""
    files = sorted((root / "derived" / "runs").glob(f"*{SUFFIX}"), key=lambda p: p.stat().st_mtime)
    return files[-1] if files else None


def read(path: Path) -> list[dict]:
    rows = []
    for line in path.read_text().splitlines():
        try:
            rows.append(json.loads(line))
        except ValueError:  # a line still being written
            continue
    return rows


def _seconds(at: str) -> float:
    return dt.datetime.strptime(at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=dt.UTC).timestamp()


def status(rows: list[dict], at: str | None = None) -> str:
    """What a run has done and is doing, from its events so far."""
    at = at or now()
    start = next((r for r in rows if r["event"] == "run_start"), {})
    end = next((r for r in rows if r["event"] == "run_end"), None)
    live: dict[str, dict] = {}
    counts: dict[str, Counter] = {}
    stages: Counter = Counter()
    errors: list[dict] = []
    failed_calls: list[dict] = []
    done, cost, refused = 0, 0.0, 0
    for r in rows:
        event, work = r["event"], r.get("work")
        if event == "stage_start":
            live[work] = r
            counts[work] = Counter()
        elif event == "stage_end":
            if work in live and live[work]["stage"] == r["stage"]:
                del live[work]
            stages[f"{r['stage']} {r['status']}{' (stored)' if r.get('reused') else ''}"] += 1
            # Any other error has a stage_error, with its traceback, before it.
            if r["status"] == "error" and str(r.get("reason") or "").startswith("stopped at the spend cap"):
                errors.append(r)
        elif event == "stage_error":
            errors.append(r)
        elif event == "paper_end":
            done += 1
        elif event in ("model_call", "agent_start", "agent_end", "agent_tool"):
            cost += float(r.get("cost_usd") or 0.0) if event != "agent_start" else 0.0
            if work in counts:
                counts[work][event] += 1
                counts[work]["last"] = _seconds(r["at"])  # type: ignore[assignment]
            if r.get("error"):
                failed_calls.append(r)
            refused += bool(r.get("refused"))
    state = f"ended {end['at']}" if end else f"running, last event {rows[-1]['at']}" if rows else "no events"
    lines = [
        f"run {start.get('run_id', '?')}: started {start.get('at', '?')}, {state}",
        f"{done} of {start.get('papers', '?')} papers done, {len(live)} in a stage, "
        f"${cost:.3f} seen of a ${float(start.get('cap_usd') or 0.0):.2f} cap",
    ]
    if live and not end:
        lines += ["", "In a stage now:"]
        for work, r in sorted(live.items()):
            c = counts[work]
            idle = f", last event {span(_seconds(at) - c['last'])} ago" if c["last"] else ""
            lines.append(
                f"- {work} {r['stage']} for {span(_seconds(at) - _seconds(r['at']))}: {c['model_call']} model calls, "
                f"{c['agent_start'] - c['agent_end']} agent sessions open and {c['agent_end']} done, "
                f"{c['agent_tool']} tool calls{idle}"
            )
    if stages:
        lines += ["", "Stages finished: " + ", ".join(f"{k} {n}" for k, n in sorted(stages.items()))]
    if failed_calls:
        lines += ["", "Failed calls:"]
        tally = Counter(f"{r.get('work')} {r.get('stage')}: {r['error']}" for r in failed_calls)
        lines += [f"- {k}" + (f" ({n} times)" if n > 1 else "") for k, n in tally.items()]
    if refused:
        lines += ["", f"Calls refused at the spend cap: {refused}"]
    if errors:
        lines += ["", "Stage errors:"]
        for r in errors:
            lines.append(f"- {r['at']} {r.get('work')} {r.get('stage')}: {r.get('error') or r.get('reason')}")
            if r.get("traceback"):
                lines += ["", *("    " + line for line in r["traceback"].rstrip().splitlines()), ""]
    return "\n".join(lines)

from __future__ import annotations

import io
import json
import threading
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from kb.pipeline import cli, events, runner, trace
from kb.pipeline.agent import harness, table_reader
from kb.pipeline.agent.harness import Runner, Task
from kb.pipeline.contracts import StageRun
from kb.pipeline.stage import Budget, Context
from kb.pipeline.store import Store

from .conftest import chain, make_work
from .test_agent import result, scripted, submit_tool


@pytest.fixture(autouse=True)
def plain_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harness, "server_for", lambda tools: {"tools": tools})


class Clock:
    def __init__(self) -> None:
        self.at = 0.0

    def __call__(self) -> float:
        return self.at


def trail_at(tmp_path: Path, **kwargs: Any) -> tuple[events.Trail, io.StringIO, Path]:
    log, path = io.StringIO(), tmp_path / "derived/runs/r1.events.jsonl"
    return events.Trail(path, stream=log, **kwargs), log, path


def kinds(path: Path) -> list[str]:
    return [r["event"] for r in events.read(path)]


def test_a_run_writes_each_stage_as_it_happens(tmp_path, ctx):
    trail, log, path = trail_at(tmp_path)
    stages = chain("", "pay")
    ctx.budget = Budget(cap_usd=1.0)
    runner.run([make_work()], stages, Store(tmp_path), ctx, run_id="r1", trail=trail)
    rows = events.read(path)
    assert [r["event"] for r in rows] == [
        "run_start", "stage_start", "stage_end", "stage_start", "stage_end", "paper_end", "run_end",
    ]  # fmt: skip
    assert rows[0]["run_id"] == "r1" and rows[0]["papers"] == 1 and rows[0]["stages"] == ["a", "b"]
    assert rows[0]["versions"] == {"a": "v1", "b": "v1"} and rows[0]["cap_usd"] == 1.0
    end = rows[4]
    assert (end["work"], end["stage"], end["status"], end["reused"], end["spent_usd"]) == (
        "doi:10.1/x", "b", "ok", False, 0.25,
    )  # fmt: skip
    assert rows[-1]["spent_usd"] == 0.25 and trail.live == {} and trail.done == 1
    said = log.getvalue()
    assert "doi:10.1/x a: started" in said and "doi:10.1/x b: ok in 0s, $0.2500, eval pass" in said
    # A second run reuses both outputs: no stage starts, and each stored stage is still reported.
    again, log2, path2 = trail_at(tmp_path / "again")
    runner.run([make_work()], stages, Store(tmp_path), ctx, trail=again)
    assert kinds(path2) == ["run_start", "stage_end", "stage_end", "paper_end", "run_end"]
    assert "doi:10.1/x a: ok (stored), eval pass" in log2.getvalue()


def test_a_failed_stage_writes_its_traceback_before_the_paper_ends(tmp_path, ctx, monkeypatch, capsys):
    monkeypatch.setenv("GITHUB_ACTIONS", "true")
    trail, log, path = trail_at(tmp_path)
    runner.run([make_work()], chain("fail", ""), Store(tmp_path), ctx, trail=trail)
    rows = events.read(path)
    order = [r["event"] for r in rows]
    assert order.index("stage_error") < order.index("stage_end") < order.index("paper_end")
    error = rows[order.index("stage_error")]
    assert error["error"] == "ValueError: broken" and error["work"] == "doi:10.1/x" and error["stage"] == "a"
    assert "Traceback" in error["traceback"] and 'raise ValueError("broken")' in error["traceback"]
    said = log.getvalue()
    assert "doi:10.1/x a: failed\nTraceback" in said and "doi:10.1/x a: error in 0s: ValueError: broken" in said
    assert "doi:10.1/x b: skipped: a failed" in said
    assert "::error title=a failed for doi:10.1/x::ValueError: broken" in capsys.readouterr().out


def test_no_annotation_outside_github_actions(tmp_path, ctx, monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_ACTIONS", raising=False)
    runner.run([make_work()], chain("fail"), Store(tmp_path), ctx)  # no trail given: the log only
    captured = capsys.readouterr()
    assert "::error" not in captured.out and "ValueError: broken" in captured.err
    assert not (tmp_path / "derived/runs").exists()


def test_the_heartbeat_names_what_each_paper_in_flight_is_doing(tmp_path):
    clock = Clock()
    trail, log, path = trail_at(tmp_path, clock=clock)
    trail.run_start(2)
    trail.stage_start("doi:10.1/x", "records", "v1")
    scope = trail.here()
    clock.at = 30.0
    trail.emit("model_call", scope, cached=True, cost_usd=0.0)
    trail.emit("model_call", scope, cached=False, cost_usd=0.02)
    trail.emit("model_call", scope, error="TimeoutError: slow")
    trail.emit("model_call", scope, refused="spent $1.00")
    trail.emit("agent_start", scope, agent=1)
    trail.emit("agent_tool", scope, agent=1, tool="find")
    clock.at = 200.0
    trail.pulse()
    beat = events.read(path)[-1]
    assert beat["event"] == "heartbeat" and beat["done"] == 0 and beat["cost_usd_seen"] == 0.02
    said = log.getvalue().splitlines()
    assert said[-2].endswith("0 of 2 papers done, 1 in a stage, $0.020 seen")
    assert said[-1] == (
        "  doi:10.1/x records 3m20s, 4 model calls (1 stored), 1 agent sessions open, 0 done, 1 tool calls, "
        "1 failed calls, 1 refused at the spend cap, $0.020, last event 2m50s ago"
    )
    trail.stage_end("doi:10.1/x", StageRun(stage="records", version="v1", status="ok", reused=False))
    trail.pulse()
    assert log.getvalue().splitlines()[-1].endswith("0 of 2 papers done, 0 in a stage, $0.020 seen")


def test_beating_pulses_until_the_block_ends(tmp_path):
    trail, _, path = trail_at(tmp_path, beat=0.01)
    seen = threading.Event()
    pulse = trail.pulse
    trail.pulse = lambda: (pulse(), seen.set())  # type: ignore[method-assign]
    with trail.beating():
        assert seen.wait(5)
    assert "heartbeat" in kinds(path)
    quiet, _, quiet_path = trail_at(tmp_path / "quiet")
    with quiet.beating():
        pass
    assert not quiet_path.exists()


class Session:
    spent = 0.0

    def __init__(self, clock: Clock, answers: list[Any]):
        self.clock, self.answers = clock, answers

    def ask(self, model: str, system: str, **kwargs: Any) -> dict:
        self.clock.at += 150.0
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def test_a_model_session_reports_each_call(tmp_path):
    clock = Clock()
    trail, log, path = trail_at(tmp_path, clock=clock)
    trail.stage_start("doi:10.1/x", "extract", "v1")
    paid = {"data": {}, "cached": False, "cost_usd": 0.5, "stop_reason": "end_turn", "model": "m-1",
            "usage": {"input_tokens": 10, "output_tokens": 2}}  # fmt: skip
    answers = [paid, {**paid, "cached": True}, {**paid, "data": None, "stop_reason": "refusal"}, RuntimeError("402")]
    session = events.watch_session(Session(clock, answers), trail)
    assert session.ask(model="m", system="system", repeat=0) is paid
    session.ask("m", "system")
    session.ask("m", "system")
    with pytest.raises(RuntimeError):
        session.ask("m", "system")
    calls = [r for r in events.read(path) if r["event"] == "model_call"]
    assert [(c["work"], c["stage"]) for c in calls] == [("doi:10.1/x", "extract")] * 4
    assert calls[0] == {**calls[0], "model": "m-1", "cached": False, "seconds": 150.0, "cost_usd": 0.5,
                        "input_tokens": 10, "output_tokens": 2, "stop_reason": "end_turn"}  # fmt: skip
    assert calls[1]["cached"] is True and calls[1]["cost_usd"] == 0.0
    assert calls[3]["error"] == "RuntimeError: 402" and trail.cost_usd == 1.0
    said = log.getvalue()
    assert "extract: model call to m took 2m30s" in said
    assert "extract: model call to m gave no answer (refusal)" in said
    assert "extract: model call to m failed: RuntimeError: 402" in said
    assert "prompt" not in json.dumps(calls) and "system" not in json.dumps(calls)


def agent(tmp_path: Path, query: Any) -> Runner:
    return Runner(tmp_path / "cache", 5.0, "anthropic", "claude-haiku-5-5", query=query)


def task(answers: list) -> Task:
    return Task(system="s", prompt="the paper's text", tools=[submit_tool(answers)], answers=answers)


def test_an_agent_runner_reports_sessions_and_tool_calls_from_other_threads(tmp_path):
    trail, log, path = trail_at(tmp_path)
    trail.stage_start("doi:10.1/x", "records", "v1")
    made = agent(tmp_path, scripted([("submit", {"x": "secret answer"})], result(cost=0.03)))
    watched = events.watch_runner(made, trail)
    assert watched is made
    # The metric step asks its sessions from a pool of its own: the events still name the stage.
    with ThreadPoolExecutor(2) as pool:
        first = pool.submit(watched.run, task([])).result()
    assert first["answers"] == ["secret answer"] and first["cached"] is False
    assert watched.run(task([]))["cached"] is True
    rows = events.read(path)[1:]
    assert [r["event"] for r in rows] == ["agent_start", "agent_tool", "agent_end", "agent_start", "agent_end"]
    assert all((r["work"], r["stage"]) == ("doi:10.1/x", "records") for r in rows)
    assert rows[1]["tool"] == "submit" and rows[1]["agent"] == 1
    end = rows[2]
    assert (end["stop"], end["turns"], end["tools"], end["answers"], end["cost_usd"], end["cached"]) == (
        "success", 3, {"submit": 1}, 1, 0.03, False,
    )  # fmt: skip
    assert rows[4]["cached"] is True and rows[4]["cost_usd"] == 0.0 and rows[4]["agent"] == 2
    assert "records: agent session 1: success, 3 turns, 1 tool calls, $0.0300" in log.getvalue()
    assert "agent session 2" not in log.getvalue()  # a stored session is in the file only
    assert "secret" not in path.read_text() and "the paper's text" not in path.read_text()


def test_an_agent_session_that_fails_is_said_with_its_reason(tmp_path, capsys):
    trail, log, path = trail_at(tmp_path)
    watched = events.watch_runner(agent(tmp_path, scripted([], result(error=True))), trail)
    assert watched.run(task([]))["answers"] == []
    end = events.read(path)[-1]
    assert end["error"] == "error_max_turns" and end["answers"] == 0 and "work" not in end
    assert "agent session 1 gave no answer (error_max_turns)" in log.getvalue()

    def broken(task: Task) -> dict:
        raise harness.BudgetExceeded("spent $5.00")

    class Plain:
        run = staticmethod(broken)

    with pytest.raises(harness.BudgetExceeded):
        events.watch_runner(Plain(), trail).run(task([]))
    refused = events.read(path)[-1]
    assert refused["refused"] == "spent $5.00" and "error" not in refused
    assert "agent session 1 refused at the spend cap: spent $5.00" in log.getvalue()

    said = {"answers": [], "is_error": True, "stop": "error: exit 1", "said": "API Error: 402 no credit"}
    Plain.run = staticmethod(lambda task: said)
    events.watch_runner(Plain(), trail).run(task([]))
    assert "gave no answer (error: exit 1): API Error: 402 no credit" in log.getvalue()


def test_a_table_reader_reports_paid_pages_and_the_error_it_keeps_to_itself(tmp_path):
    trail, log, path = trail_at(tmp_path)
    trail.stage_start("doi:10.1/x", "structure", "v1")
    model = next(iter(table_reader.PRICES))
    replies: list[Any] = [
        {
            "usage": {"prompt_tokens": 1_000_000, "completion_tokens": 0},
            "choices": [{"message": {"content": '{"tables": []}'}}],
        },
        OSError("connection reset"),
    ]

    def post(payload: dict) -> dict:
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    reader = events.watch_reader(table_reader.Reader(tmp_path, 100.0, model, arm="text", post=post), trail)
    priced = events.watch_reader(table_reader.Reader(tmp_path, 100.0, model, arm="text", post=post), trail,
                                 table_reader.PRICES)  # fmt: skip
    assert priced.ask("", b"", "page one", "p1") == []
    assert reader.ask("", b"", "page two", "p2") is None  # the reader swallows the error
    calls = [r for r in events.read(path) if r["event"] == "model_call"]
    assert calls[0]["model"] == model and calls[0]["cost_usd"] == table_reader.PRICES[model][0]
    assert calls[0]["input_tokens"] == 1_000_000 and calls[0]["stage"] == "structure"
    assert calls[1]["error"] == "OSError: connection reset"
    assert f"structure: table reader call to {model} failed: OSError: connection reset" in log.getvalue()


def test_status_reads_a_run_back_while_it_is_going(tmp_path, ctx):
    trail, _, path = trail_at(tmp_path)
    ctx.budget = Budget(cap_usd=2.0)
    trail.run_start(3, run_id="r1", cap_usd=2.0)
    for work, behaviour in (("doi:10.1/x", "fail"), ("doi:10.1/y", "stop")):
        runner.run_paper(make_work(work), chain(behaviour), {"a": "v1"}, Store(tmp_path), ctx, 0, 0, False, trail)
    trail.stage_start("doi:10.1/z", "records", "v1")
    scope = trail.here()
    trail.emit("model_call", scope, cached=False, cost_usd=0.125)
    trail.emit("model_call", scope, error="RuntimeError: 402")
    trail.emit("model_call", scope, error="RuntimeError: 402")
    trail.emit("model_call", scope, refused="spent $2.00")
    trail.emit("agent_start", scope, agent=1)
    trail.emit("agent_tool", scope, agent=1, tool="find")
    rows = events.read(path)
    later = events.now()[:11] + "23:59:59Z"
    text = events.status(rows, later)
    assert "run r1: started " in text and "running, last event" in text
    assert "2 of 3 papers done, 1 in a stage, $0.125 seen of a $2.00 cap" in text
    assert (
        "- doi:10.1/z records for " in text and "4 model calls, 1 agent sessions open and 0 done, 1 tool calls" in text
    )
    assert "Stages finished: a error 2" in text and "Calls refused at the spend cap: 1" in text
    assert "- doi:10.1/z records: RuntimeError: 402 (2 times)" in text
    assert "doi:10.1/x a: ValueError: broken" in text and '    raise ValueError("broken")' in text
    assert "doi:10.1/y a: stopped at the spend cap: cap" in text
    trail.stage_end("doi:10.1/z", StageRun(stage="records", version="v1", status="ok", reused=False))
    trail.run_end()
    with path.open("a") as fh:
        fh.write('{"at": "2026-12-22T22:00:0')  # a line still being written
    ended = events.status(events.read(path))
    assert "ended " in ended and "In a stage now" not in ended and "a error 2, records ok 1" in ended
    assert (
        events.status([]) == "run ?: started ?, no events\n0 of ? papers done, 0 in a stage, $0.000 seen of a $0.00 cap"
    )
    assert events.latest(tmp_path) == path and events.latest(tmp_path / "none") is None


def test_the_cli_writes_the_events_of_a_run_and_reads_them_back(tmp_path, capsys, monkeypatch):
    from .conftest import Fake

    works = tmp_path / "works.jsonl"
    works.write_text(make_work("doi:10.1/a").model_dump_json() + "\n")
    monkeypatch.setattr(cli, "default", lambda: [Fake("archive"), Fake("extract", ("archive",), "fail")])
    root = tmp_path / "r"
    assert cli.main(["status", "--root", str(root)]) == 1
    assert "no run events under" in capsys.readouterr().err
    assert cli.main(["run", "--works", str(works), "--paper", "doi:10.1/a", "--root", str(root), "--beat", "0"]) == 1
    (path,) = (root / "derived/runs").glob("*.events.jsonl")
    report = json.loads((root / "derived/runs" / path.name.replace(events.SUFFIX, ".json")).read_text())
    assert events.read(path)[0]["run_id"] == report["run_id"]
    capsys.readouterr()
    assert cli.main(["status", "--root", str(root)]) == 0
    assert "doi:10.1/a extract: ValueError: broken" in capsys.readouterr().out
    assert cli.main(["status", "--root", str(root), "--run", report["run_id"]]) == 0
    assert cli.main(["status", "--root", str(root), "--run", "nope"]) == 1


def test_the_cli_watches_what_the_stages_pay_for(tmp_path, monkeypatch):
    trail, _, _ = trail_at(tmp_path)
    made = cli.observed(trail, {"cache": tmp_path / "cache"})
    trail.stage_start("doi:10.1/x", "records", "v1")
    session = made["session"](1.5)
    assert session.cap_usd == 1.5 and session.cache == tmp_path / "cache" and session.ask.__name__ == "watched"
    agent_runner = made["agent_runner"]("openrouter", "deepseek/deepseek-v4.1-flash", tmp_path, 2.0)
    assert isinstance(agent_runner, Runner) and agent_runner.cap_usd == 2.0
    assert agent_runner.run.__name__ == "watched" and agent_runner.query.__name__ == "watched"
    monkeypatch.setenv("PIPELINE_TABLE_READER", next(iter(table_reader.PRICES)))
    reader = made["table_reader"](0.5)
    assert isinstance(reader, table_reader.Reader) and reader.cap_usd == 0.5 and reader.post.__name__ == "watched"
    assert set(Context(workdir=tmp_path, settings=made).settings) == {"session", "agent_runner", "table_reader"}


# --------------------------------------------------------------------------------------------- trace


def traced(tmp_path: Path, **kwargs: Any) -> tuple[events.Trail, Path]:
    path = tmp_path / "derived/runs/r1.trace.jsonl"
    kept = trace.Trace(path, lambda: "2026-12-23T21:00:00Z")
    return events.Trail(tmp_path / "derived/runs/r1.events.jsonl", stream=io.StringIO(), trace=kept, **kwargs), path


def test_a_trace_keeps_each_question_with_its_answer_and_long_texts_once(tmp_path):
    clock = Clock()
    trail, path = traced(tmp_path, clock=clock)
    trail.stage_start("doi:10.1/x", "extract", "v1")
    paper = "the paper's text " * 40
    image = "A" * 5000
    content = [{"type": "text", "text": paper}, {"type": "image", "data": image, "raw": b"png"}]
    answer = {"data": {"values": [1]}, "cached": True, "cost_usd": 0.0, "stop_reason": "end_turn", "model": "m-1"}
    session = events.watch_session(Session(clock, [answer, dict(answer), RuntimeError("402")]), trail)
    session.ask("m", "system", content=content, schema={}, repeat=0)
    session.ask("m", "system", content=content, schema={}, repeat=1)
    with pytest.raises(RuntimeError):
        session.ask("m", "system", content=content)
    trail.run_end()
    rows = trace.read(path)
    assert [r["kind"] for r in rows] == ["stage_start", "text", "model_call", "model_call", "model_call"]
    assert rows[1]["text"] == paper  # written once, named by its hash in both calls
    first = rows[2]
    assert (first["n"], first["work"], first["stage"], first["system"]) == (2, "doi:10.1/x", "extract", "system")
    assert first["content"][0]["text"] == {"text": rows[1]["sha"], "chars": len(paper)}
    assert first["content"][1]["data"] == {"blob": first["content"][1]["data"]["blob"], "chars": 5000}
    assert first["content"][1]["raw"]["bytes"] == 3 and image not in path.read_text()
    assert first["data"] == {"values": [1]} and first["cached"] is True and rows[3]["repeat"] == 1
    assert rows[4]["error"] == "RuntimeError: 402" and "data" not in rows[4]
    assert trail.trace._file is None  # closed with the run
    trail.trace.close()

    printed = trace.render(rows, "DOI:10.1/X")
    assert "2 2026-12-23T21:00:00Z extract model_call model=m-1 cached=True" in printed
    assert "the paper's text the paper's text" in printed and f"({len(paper)} characters, text " in printed
    assert paper not in printed and paper in trace.render(rows, "doi:10.1/x", full=True)
    assert trace.render(rows, "doi:10.1/x", stage="link") == "" and trace.render(rows, "doi:10.1/other") == ""
    assert trace.latest(tmp_path) == path and trace.latest(tmp_path / "none") is None
    path.write_text(path.read_text() + '{"n": 9')
    assert len(trace.read(path)) == len(rows)


def test_a_trace_keeps_every_message_of_an_agent_session(tmp_path):
    from claude_agent_sdk import AssistantMessage, ThinkingBlock, ToolResultBlock, ToolUseBlock, UserMessage

    trail, path = traced(tmp_path)
    trail.stage_start("doi:10.1/x", "records", "v1")
    seen: list[Any] = []

    async def query(prompt: str, options: Any):
        seen.append(prompt)
        tools = {t.name: t for t in options.mcp_servers[harness.SERVER]["tools"]}
        yield AssistantMessage(
            content=[
                ThinkingBlock(thinking="which metric", signature="s"),
                ToolUseBlock(id="t0", name="mcp__task__open", input={"at": "T1"}),
                object(),
            ],
            model="m",
        )
        yield UserMessage(content=[ToolResultBlock(tool_use_id="t0", content="denied: not allowed", is_error=True)])
        yield UserMessage(content="a plain turn")
        yield AssistantMessage(
            content=[ToolUseBlock(id="t1", name="mcp__task__submit", input={"x": "auroc"})], model="m"
        )
        await tools["submit"].handler({"x": "auroc"})
        yield result(cost=0.03)

    watched = events.watch_runner(agent(tmp_path, query), trail)
    assert watched.run(task([]))["answers"] == ["auroc"]
    assert watched.run(task([]))["cached"] is True
    rows = [r for r in trace.read(path) if r["kind"] != "stage_start"]
    assert [r["kind"] for r in rows] == [
        "agent_task", "agent_pass", "agent_message", "agent_message", "agent_message", "agent_message",
        "agent_result", "agent_task", "agent_result",
    ]  # fmt: skip
    start = rows[0]
    assert start["system"] == "s" and start["prompt"] == "the paper's text" and start["tools"] == ["submit"]
    assert (tmp_path / "cache/llm" / f"{start['key']}.json").is_file()
    assert rows[1]["prompt"] == "the paper's text" and rows[1]["allowed"] == ["submit"] and rows[1]["resumed"] is False
    assert rows[2]["blocks"] == [
        {"thinking": "which metric"},
        {"tool_use": "open", "id": "t0", "input": {"at": "T1"}},
    ]
    assert rows[3]["blocks"] == [{"tool_result": "t0", "is_error": True, "content": "denied: not allowed"}]
    assert (rows[5]["result"], rows[5]["turns"], rows[5]["is_error"]) == ("success", 3, False)
    assert rows[6]["answers"] == ["auroc"] and rows[6]["cached"] is False and rows[6]["transcript"] is None
    assert rows[8]["cached"] is True and rows[8]["transcript"] == [] and rows[8]["agent"] == 2
    assert trace.blocks("text") == []

    def broken(task: Task) -> dict:
        raise RuntimeError("exit 1")

    class Plain:
        run = staticmethod(broken)

    with pytest.raises(RuntimeError):
        events.watch_runner(Plain(), trail).run(task([]))
    last = trace.read(path)[-2:]
    assert last[0]["key"] is None and last[1]["error"] == "RuntimeError: exit 1"


def test_a_trace_keeps_each_page_the_table_reader_was_sent(tmp_path):
    trail, path = traced(tmp_path)
    trail.stage_start("doi:10.1/x", "structure", "v1")
    model = next(iter(table_reader.PRICES))
    replies: list[Any] = [
        {"choices": [{"message": {"content": '{"tables": []}'}}]},
        {"choices": [{"message": {"content": "I cannot read this page"}}]},
        OSError("connection reset"),
    ]

    def post(payload: dict) -> dict:
        reply = replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    reader = events.watch_reader(table_reader.Reader(tmp_path, 100.0, model, arm="text", post=post), trail)
    assert isinstance(reader, table_reader.Reader) and type(reader).__name__ == "Reader"
    assert reader(b"%PDF one", 3, []) == []
    assert reader.ask("", b"", "page two", "p2") is None  # a reply that is no JSON
    assert reader.ask("", b"", "page three", "p3") is None
    rows = [r for r in trace.read(path) if r["kind"] not in ("stage_start", "text")]
    assert [r["kind"] for r in rows] == ["reader_call", "reader_page"] * 3
    page = rows[0]["page"]
    assert page.endswith(":3") and len(page) == 18 and rows[1]["page"] == page and rows[1]["tables"] == []
    assert rows[0]["reply"] == ['{"tables": []}'] and rows[0]["messages"][0]["role"] == "user"
    assert rows[2]["reply"] == ["I cannot read this page"] and rows[3]["tables"] is None and rows[3]["name"] == "p2"
    assert rows[4]["error"] == "OSError: connection reset" and rows[4]["page"] is None
    said = trail.stream.getvalue()
    assert "structure: table reader gave no answer for page p2" in said and f"no answer for page {page}" not in said
    assert [r["name"] for r in events.read(trail.path) if r["event"] == "reader_page"] == ["p2", "p3"]

    class Bare:  # a reader that is no function and has no `ask` is watched at its `post` only
        pass

    bare = Bare()
    bare.post = post
    assert not hasattr(events.watch_reader(bare, trail), "ask") and type(bare) is Bare


def test_messages_outside_a_session_are_passed_on_and_not_kept(tmp_path):
    import asyncio

    trail, path = traced(tmp_path)

    async def query(prompt: str):
        yield result()

    async def drain() -> list[Any]:
        return [m async for m in events.watching(query, trail)(prompt="p")]

    assert len(asyncio.run(drain())) == 1 and not path.exists()


def test_the_cli_keeps_a_trace_and_prints_one_paper(tmp_path, capsys, monkeypatch):
    from .conftest import Fake

    works = tmp_path / "works.jsonl"
    works.write_text(make_work("doi:10.1/a").model_dump_json() + "\n")
    monkeypatch.setattr(cli, "default", lambda: [Fake("archive")])
    root = tmp_path / "r"
    assert cli.main(["trace", "--paper", "doi:10.1/a", "--root", str(root)]) == 1
    assert "no run trace under" in capsys.readouterr().err
    run = ["run", "--works", str(works), "--paper", "doi:10.1/a", "--root", str(root), "--beat", "0"]
    assert cli.main([*run, "--no-trace"]) == 0 and not list((root / "derived/runs").glob("*.trace.jsonl"))
    assert cli.main([*run, "--force"]) == 0
    (path,) = (root / "derived/runs").glob("*.trace.jsonl")
    capsys.readouterr()
    assert cli.main(["trace", "--paper", "doi:10.1/a", "--root", str(root)]) == 0
    out = capsys.readouterr().out
    assert "archive stage_start version=" in out and "archive stage_end status=ok" in out
    run_id = path.name.removesuffix(trace.SUFFIX)
    assert cli.main(["trace", "--paper", "doi:10.1/a", "--root", str(root), "--run", run_id, "--stage", "x"]) == 0
    assert capsys.readouterr().out.strip() == ""

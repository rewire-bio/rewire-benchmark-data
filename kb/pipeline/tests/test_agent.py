from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, ClassVar

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

from kb.pipeline.agent import cli, harness, metric
from kb.pipeline.agent.harness import BudgetExceeded, Runner, Task
from kb.pipeline.contracts import Work

ARTICLE = (
    b"""<article><body><p>We report the enrichment factor (EF) of each method at 1%.</p>
<p>"""
    + b"Filler words for a long enough article. " * 60
    + b"""</p>
<p>EF is higher for the docking model. EFFECT is not a hit.</p></body></article>"""
)


class Vocab:
    """The few parts of the record writer's vocabulary the metric step reads."""

    metrics: ClassVar[dict] = {
        "auroc": ["area-under-roc"],
        "enrichment factor": ["enrichment-factor"],
        "ef": ["enrichment-factor"],
    }
    valid = ("area-under-roc", "enrichment-factor", "source-defined-measure")
    directions: ClassVar[dict] = {"area-under-roc": "higher", "enrichment-factor": "higher"}

    def metric(self, labels: dict, caption: str) -> tuple[str | None, str | None, Any]:
        for label in reversed(labels["labels"]):
            if label.lower() in self.metrics:
                return self.metrics[label.lower()][0], "label", None
        return None, None, None

    def heading(self, text: str) -> str | None:
        return self.metrics.get(text.lower(), [None])[0]


def result(cost: float = 0.01, usage: dict | None = None, error: bool = False) -> ResultMessage:
    return ResultMessage(
        subtype="error_max_turns" if error else "success",
        duration_ms=1,
        duration_api_ms=1,
        is_error=error,
        num_turns=3,
        session_id="s",
        total_cost_usd=cost,
        usage={"input_tokens": 1000, "output_tokens": 100, "service_tier": "standard"} if usage is None else usage,
    )


def scripted(calls: list[tuple[str, dict]], end: ResultMessage | None = None, seen: list | None = None):
    """A stand-in for claude_agent_sdk.query that calls the task's tools in order."""

    async def query(prompt: str, options: Any):
        if seen is not None:
            seen.append(options)
        tools = {t.name: t for t in options.mcp_servers[harness.SERVER]["tools"]}
        for n, (name, args) in enumerate(calls):
            yield AssistantMessage(content=[ToolUseBlock(id=f"t{n}", name=f"mcp__task__{name}", input=args)], model="m")
            await tools[name].handler(args)
        yield AssistantMessage(content=[TextBlock(text="done")], model="m")
        if end is not None:
            yield end

    return query


@pytest.fixture(autouse=True)
def plain_server(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harness, "server_for", lambda tools: {"tools": tools})


def submit_tool(answers: list) -> Any:
    from claude_agent_sdk import tool

    @tool("submit", "s", {"x": str})
    async def submit(args: dict) -> dict:
        answers.append(args["x"])
        return {"content": []}

    return submit


# ------------------------------------------------------------------------------------------- harness


def test_env_for_each_provider() -> None:
    env = harness.env_for("openrouter", "deepseek/deepseek-v4-pro", {"OPENROUTER_API_KEY": "k"})
    assert env["ANTHROPIC_BASE_URL"] == harness.OPENROUTER
    assert env["ANTHROPIC_AUTH_TOKEN"] == "k" and env["ANTHROPIC_API_KEY"] == ""
    assert env["ANTHROPIC_SMALL_FAST_MODEL"] == "deepseek/deepseek-v4-pro"
    assert harness.env_for("anthropic", "claude-sonnet-5-5", {"ANTHROPIC_API_KEY": "a"})["ANTHROPIC_API_KEY"] == "a"
    assert "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC" in harness.env_for("anthropic", "claude-sonnet-5-5")
    with pytest.raises(ValueError):
        harness.env_for("other", "m", {})


def test_costs() -> None:
    usage = {"input_tokens": 1_000_000, "cache_read_input_tokens": 0, "output_tokens": 1_000_000}
    assert harness.usage_cost("claude-sonnet-5-5", usage) == pytest.approx(12.0)
    assert harness.usage_cost("claude-sonnet-5-5", {}) == 0
    small = harness.worst_cost("deepseek/deepseek-v4-pro", "s" * 250, "p" * 250, 2)
    assert small == pytest.approx((200 + 1700) * 0.881228 / 1e6 + 3000 * 1.5082 / 1e6)


def test_runner_rejects_unknown_provider_or_model(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        Runner(tmp_path, 1, "other", "claude-sonnet-5-5")
    with pytest.raises(ValueError):
        Runner(tmp_path, 1, "openrouter", "unpriced/model")


def test_runner_pays_once_then_replays(tmp_path: Path) -> None:
    answers: list = []
    seen: list = []
    query = scripted([("submit", {"x": "a"})], result(), seen)
    runner = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=query)
    first = runner.run(Task("sys", "prompt", [submit_tool(answers)], answers))
    assert first["answers"] == ["a"] and not first["cached"] and first["turns"] == 3
    assert first["calls"] == [{"tool": "submit", "input": {"x": "a"}}]
    assert first["cost_usd"] == pytest.approx(harness.usage_cost("deepseek/deepseek-v4-pro", first["usage"]), abs=1e-6)
    assert "service_tier" not in first["usage"]
    options = seen[0]
    assert options.tools == [] and options.allowed_tools == ["mcp__task__submit"] and options.effort is None
    assert options.max_budget_usd is None and options.env["ANTHROPIC_BASE_URL"] == harness.OPENROUTER
    again: list = []
    replay = Runner(tmp_path, 0.0, "openrouter", "deepseek/deepseek-v4-pro", query=scripted([], result()))
    second = replay.run(Task("sys", "prompt", [submit_tool(again)], again))
    assert second["cached"] and second["answers"] == ["a"] and replay.counts["cached"] == 1
    assert replay.answers_cost == pytest.approx(first["cost_usd"]) and replay.spent == 0


def test_runner_anthropic_cost_and_budget(tmp_path: Path) -> None:
    answers: list = []
    seen: list = []
    runner = Runner(
        tmp_path,
        5.0,
        "anthropic",
        "claude-sonnet-5-5",
        effort="low",
        query=scripted([("submit", {"x": "b"})], result(0.25), seen),
    )
    record = runner.run(Task("s", "p", [submit_tool(answers)], answers))
    assert record["cost_usd"] == 0.25 and runner.spent == 0.25
    assert seen[0].effort == "low" and seen[0].max_budget_usd == 5.0
    with pytest.raises(BudgetExceeded):
        Runner(tmp_path, 0.0, "anthropic", "claude-sonnet-5-5").run(Task("other", "p", [], []))


def test_runner_failed_run_is_not_stored(tmp_path: Path) -> None:
    runner = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=scripted([], result(error=True)))
    record = runner.run(Task("s", "p", [], []))
    assert record["is_error"] and runner.counts["failed"] == 1
    assert not (tmp_path / "llm").exists()
    # the pipeline's runner keeps a run that used every turn, so the next run of the paper does not pay again
    from kb.pipeline.agent import step

    kept = step.runner("openrouter", "deepseek/deepseek-v4.1-flash", tmp_path / "kept", 1.0)
    kept.query = scripted([], result(error=True))
    assert kept.run(Task("s", "p", [], []))["cached"] is False and kept.counts["failed"] == 1
    again = kept.run(Task("s", "p", [], []))
    assert again["cached"] is True and not again["answers"] and kept.counts == {"cached": 1, "paid": 0, "failed": 1}


def test_runner_keeps_answers_when_claude_code_exits_with_an_error(tmp_path: Path) -> None:
    from claude_agent_sdk import ClaudeSDKError

    def failing(with_result: bool):
        async def query(prompt: str, options: Any):
            async for message in scripted([("submit", {"x": "c"})], result(error=True) if with_result else None)(
                prompt, options
            ):
                yield message
            raise ClaudeSDKError("Reached maximum number of turns")

        return query

    answers: list = []
    runner = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=failing(True))
    record = runner.run(Task("s", "p", [submit_tool(answers)], answers))
    assert record["answers"] == ["c"] and record["stop"] == "error_max_turns" and runner.counts["paid"] == 1
    again: list = []
    runner = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=failing(False))
    record = runner.run(Task("s2", "p", [submit_tool(again)], again))
    assert record["stop"].startswith("error: Reached") and record["turns"] == 1
    assert record["cost_usd"] == pytest.approx(harness.worst_cost("deepseek/deepseek-v4-pro", "s2", "p", 30), abs=1e-6)
    lost = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=failing(False))
    assert lost.run(Task("s3", "p", [submit_tool([])], []))["is_error"] and lost.counts["failed"] == 1


def test_runner_asks_once_more_when_the_agent_stops_without_answering(tmp_path: Path) -> None:
    seen: list = []

    async def query(prompt: str, options: Any):
        seen.append((prompt, options.resume, options.max_turns, len(options.allowed_tools)))
        calls = [("submit", {"x": "d"})] if options.resume else first
        async for message in scripted(calls, result())(prompt, options):
            yield message

    answers: list = []
    first: list = []
    runner = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=query)
    record = runner.run(Task("s", "p", [submit_tool(answers)], answers, nudge="Call submit now."))
    assert record["answers"] == ["d"] and record["passes"] == 2 and record["turns"] == 6
    assert record["usage"]["output_tokens"] == 200
    # it looked nothing up in the first pass, so the second keeps every turn
    assert seen == [("p", None, 30, 1), ("Call submit now.", "s", 30, 1)]
    # With an answer tool, the second pass offers only that tool, so the agent answers instead of reading on.
    seen.clear()
    answers = []
    other = submit_tool([])
    other.name = "read"
    task = Task("s2", "p", [submit_tool(answers), other], answers, nudge="Now.", answer_tool="submit")
    first[:] = [("read", {"x": "page"})]
    Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=query).run(task)
    assert [(turns, n) for *_, turns, n in seen] == [(30, 2), (6, 1)]
    # A task whose answer must cite a place it opened keeps that tool in the second pass.
    seen.clear()
    answers.clear()
    task = Task(
        "s4", "p", [submit_tool(answers), other], answers, nudge="Now.", answer_tool="submit", nudge_tools=["read"]
    )
    Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=query).run(task)
    assert [(turns, n) for *_, turns, n in seen] == [(30, 2), (6, 2)]
    # An agent that read nothing keeps its tools: with only the answer tool it would have nothing to answer from.
    seen.clear()
    first[:] = []
    answers.clear()
    task = Task("s3", "p", [submit_tool(answers), other], answers, nudge="Now.", answer_tool="submit")
    Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=query).run(task)
    assert [(turns, n) for *_, turns, n in seen] == [(30, 2), (30, 2)]


def test_runner_flags_a_run_with_no_tokens(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    empty = result(usage={"input_tokens": 0, "output_tokens": 0})
    empty.result = "internal server error"
    runner = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=scripted([], empty))
    record = runner.run(Task("s", "p", [], [], nudge="again"))
    assert record["is_error"] and record["stop"] == "success: no tokens written" and record["passes"] == 1
    assert "internal server error" in capsys.readouterr().out
    # Out-of-credit error raises Stop instead of returning a cacheable/poisoned empty result.
    from kb.pipeline.stage import Budget, Stop

    broke = result(usage={"input_tokens": 0, "output_tokens": 0})
    broke.result = "API Error: 402 insufficient credits"
    credit_runner = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=scripted([], broke))
    with pytest.raises(Stop, match="no credit left"):
        credit_runner.run(Task("s2", "p", [], []))
    # Free provider bypasses shared Budget(cap_usd=0.0) without raising BudgetExceeded.
    free = Runner(tmp_path, 0.0, "subscription", "claude-sonnet-5-5", query=scripted([], result()))
    free.purse = Budget(cap_usd=0.0)
    assert free.run(Task("s3", "p", [], [], empty_ok=True))["is_error"] is False


def test_runner_without_result_raises(tmp_path: Path) -> None:
    runner = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=scripted([]))
    with pytest.raises(RuntimeError):
        runner.run(Task("s", "p", [], []))


# -------------------------------------------------------------------------------------------- metric


def test_article_text_prefers_markup_and_skips_bad_files() -> None:
    assert "enrichment factor" in metric.article_text([("article-pdf", b"not a pdf"), ("article-xml", ARTICLE)])
    assert metric.article_text([("article-pdf", b"not a pdf"), ("supplement", ARTICLE)]) == ""
    assert metric.article_text([("article-xml", b"<a><p>short</p></a>")]) == ""


def test_passages() -> None:
    text = metric.article_text([("article-xml", ARTICLE)])
    hits = metric.passages(text, "EF")
    assert len(hits) == 2 and all("EF" in h for h in hits)
    assert metric.passages(text, "ef") == []  # short forms keep their case
    assert len(metric.passages(text, "ENRICHMENT factor")) == 1
    assert metric.passages(text, " ") == [] and metric.passages("", "EF") == []
    assert len(metric.passages("EF. " * 2000, "EF")) == metric.MAX_HITS


def test_concepts_and_answers() -> None:
    listing = "k1 | area-under-roc | auroc | higher\nk2 | enrichment-factor | ef | higher"
    assert metric.concept_lines(listing, "enrichment") == ["k2 | enrichment-factor | ef | higher"]
    assert metric.concept_lines(listing, "!") == []
    concepts = ["area-under-roc", "enrichment-factor"]
    assert metric.read_concept("k2", concepts) == "enrichment-factor"
    assert metric.read_concept("Enrichment-Factor", concepts) == "enrichment-factor"
    assert metric.read_concept("none", concepts) is None
    assert metric.read_concept("k9", concepts) is False and metric.read_concept("x", concepts) is False


class FixedAnswers:
    """A runner that gives the same answers to every task, and keeps the prompts it was given."""

    def __init__(self, answers: list[dict]):
        self.answers, self.prompts = answers, []

    def run(self, task: Task) -> dict:
        self.prompts.append(task.prompt)
        usage = {"input_tokens": 10, "output_tokens": 2}
        return {"answers": self.answers, "calls": [], "cost_usd": 0.01, "turns": 2, "stop": "success", "usage": usage}


def test_tools() -> None:
    answers: list = []
    listing = "k1 | area-under-roc | auroc | higher"
    search, find, submit = metric.tools(
        metric.article_text([("article-xml", ARTICLE)]), listing, ["area-under-roc"], ["AUROC"], answers
    )

    def call(t: Any, args: dict) -> str:
        return asyncio.run(t.handler(args))["content"][0]["text"]

    assert "[1]" in call(search, {"text": "EF"}) and call(search, {"text": "zzz"}) == "No passage contains that phrase."
    assert call(find, {"query": "roc"}) == listing and call(find, {"query": "zzz"}) == "No concept matches."
    out = call(
        submit,
        {"answers": [{"label": 1, "concept": "k1"}, {"label": 5, "concept": "k1"}, {"label": 1, "concept": "k7"}]},
    )
    assert out.startswith("Recorded 1 answers.") and "5: k1" in out and answers == [{"label": 1, "concept": "k1"}]
    assert call(submit, {"answers": []}) == "Recorded 0 answers." and answers[-1] == {"label": 0, "concept": "none"}
    named, _ = metric.name_labels("t", HEADINGS[:1], Vocab(), "", FixedAnswers([{"label": 0, "concept": "none"}]))
    assert named == {}
    blank, _, _ = metric.tools("", listing, [], [], [])
    assert "not available" in call(blank, {"text": "EF"})


HEADINGS = [
    {"id": "h1", "paper": "p1", "labels": ["Method A", "EF"], "caption": "Table 1"},
    {"id": "h2", "paper": "p1", "labels": ["Method A", "AUROC"], "caption": ""},
    {"id": "h3", "paper": "p1", "labels": ["Method A", "Depth"], "caption": ""},
    {"id": "h4", "paper": "p2", "labels": ["B", "EF"], "caption": ""},
]


def test_decide_with_the_agent(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # p1 asks Method A, AUROC, Depth, EF (most used first). EF named by the agent; AUROC left out,
    # so the writer's rules name it; Depth named none.
    # p2: the agent submits nothing.
    script = {
        "p1": [
            ("search_paper", {"text": "EF"}),
            ("submit", {"answers": [{"label": 4, "concept": "enrichment-factor"}, {"label": 3, "concept": "none"}]}),
        ],
        "p2": [("find_concepts", {"query": "ef"})],
    }

    async def query(prompt: str, options: Any):
        paper = "p1" if "Paper: First" in prompt else "p2"
        async for message in scripted(script[paper], result())(prompt, options):
            yield message

    runner = Runner(tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=query)
    texts = {"p1": metric.article_text([("article-xml", ARTICLE)])}
    decided, records = metric.decide(HEADINGS, Vocab(), runner, texts, {"p1": "First", "p2": "Second"})
    assert decided["h1"] == {"metric": "enrichment-factor", "by": "agent", "direction": "higher"}
    assert decided["h2"] == {"metric": "area-under-roc", "by": "label", "direction": "higher"}
    assert decided["h3"]["metric"] is None and decided["h3"]["direction"] is None
    assert "h4" not in decided
    assert [r["searches"] for r in records] == [1, 0] and records[0]["text"] and not records[1]["text"]
    task, asked, _ = metric.paper_task("First", HEADINGS[:3], Vocab(), texts["p1"])
    assert asked[0] == "Method A" and "available to search_paper" in task.prompt and task.extra["text_sha"]
    assert metric.AGENT_NOTE in task.system
    capped = Runner(tmp_path / "other", 0.0, "openrouter", "deepseek/deepseek-v4-pro", query=query)
    assert metric.decide(HEADINGS, Vocab(), capped, texts) == ({}, [])
    with pytest.raises(BudgetExceeded):  # the pipeline's step stops instead
        metric.decide(HEADINGS, Vocab(), capped, texts, strict=True)


def test_name_labels_skips_answers_for_unknown_labels(tmp_path: Path) -> None:
    fixed = FixedAnswers([{"label": 9, "concept": "k1"}, {"label": 1, "concept": "k99"}, {"label": 3, "concept": "k2"}])
    named, record = metric.name_labels("t", HEADINGS[:2], Vocab(), "", fixed)  # type: ignore[arg-type]
    assert named == {"EF": "enrichment-factor"} and record["batches"] == 1


def test_name_labels_asks_long_label_lists_in_batches() -> None:
    headings = [{"id": f"h{n}", "paper": "p", "labels": [f"Label {n:03d}"], "caption": ""} for n in range(150)]
    fixed = FixedAnswers([{"label": 1, "concept": "k1"}])
    named, record = metric.name_labels("t", headings, Vocab(), "", fixed)  # type: ignore[arg-type]
    assert named == {"Label 000": "area-under-roc", "Label 100": "area-under-roc"}
    assert record["batches"] == 2 and record["cost_usd"] == 0.02 and record["turns"] == 4
    assert record["usage"] == {"input_tokens": 20, "output_tokens": 4} and not record["cached"]
    assert "Label 099" in fixed.prompts[0] and "Label 100" not in fixed.prompts[0]
    lost = FixedAnswers([])
    assert metric.name_labels("t", headings, Vocab(), "", lost)[0] is None and len(lost.prompts) == 1


# ----------------------------------------------------------------------------------------------- cli


class Store:
    paper_of: ClassVar[dict] = {"src-1": "p1"}
    records: ClassVar[dict] = {"p1": {"name": "First"}}


def questions(store: Any, vocab: Any, which: str, papers: int) -> list[dict]:
    return [
        {**HEADINGS[0], "split": which, "truth": {"metric": "enrichment-factor", "direction": "higher"}},
        {**HEADINGS[1], "split": which, "truth": {"metric": "area-under-roc", "direction": "higher"}},
        {**HEADINGS[2], "split": which, "truth": {"metric": "area-under-roc", "direction": "higher"}},
    ]


def work(sha: str) -> Work:
    files = [
        {"sha256": sha, "role": "article-xml", "media_type": "application/xml", "source_ids": ["src-1"]},
        {"sha256": "b" * 64, "role": "supplement", "media_type": "application/zip", "source_ids": ["src-1"]},
        {"sha256": "c" * 64, "role": "article-pdf", "media_type": "application/pdf", "source_ids": ["src-other"]},
    ]
    return Work(work_id="doi:10.1/x", kind="paper", files=files)


def test_cli_keys(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import hashlib

    sha = hashlib.sha256(ARTICLE).hexdigest()
    monkeypatch.setattr(cli, "questions", questions)
    (tmp_path / "files.jsonl").write_text(
        json.dumps({"sha256": sha, "path": "archive/x.xml"}) + "\n" + json.dumps({"sha256": "d" * 64}) + "\n"
    )
    assert cli.main(["keys", "--index", str(tmp_path)], Store(), Vocab(), [work(sha)]) == 0
    assert capsys.readouterr().out == f"{sha} archive/x.xml\n"
    assert cli.main(["keys"], Store(), Vocab(), [work(sha)]) == 0


def test_cli_metric(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]) -> None:
    import hashlib

    sha = hashlib.sha256(ARTICLE).hexdigest()
    objects = tmp_path / "objects"
    objects.mkdir()
    (objects / sha).write_bytes(ARTICLE)
    monkeypatch.setattr(cli, "questions", questions)
    query = scripted([("submit", {"answers": [{"label": 4, "concept": "k2"}]})], result())
    runner = Runner(tmp_path / "cache", 5.0, "openrouter", "deepseek/deepseek-v4-pro", query=query)
    ledger = tmp_path / "ledger.jsonl"
    argv = [
        "metric",
        "--objects",
        str(objects),
        "--cache",
        str(tmp_path / "cache"),
        "--record",
        "test",
        "--ledger",
        str(ledger),
    ]
    assert cli.main(argv, Store(), Vocab(), [work(sha)], runner) == 0
    out = capsys.readouterr().out
    assert "full text for 1" in out and "x1 'Depth' decided=None stored=area-under-roc" in out
    entry = json.loads(ledger.read_text())
    assert entry["papers_answered"] == 1 and entry["papers_with_text"] == 1 and entry["note"] == "test"
    assert entry["scores"]["agent"]["found"]["mean"] == pytest.approx(2 / 3, abs=1e-3)
    assert entry["scores"]["model"]["found"]["papers"] == 0  # no stored answers for the fixed step
    empty = Runner(tmp_path / "none", 0.0, "openrouter", "deepseek/deepseek-v4-pro", query=query)
    entry = cli.run_metric(cli.parser().parse_args(["metric", "--no-baseline"]), Store(), Vocab(), empty, [work(sha)])
    assert entry["cost_per_paper_usd"] == 0.0 and "model" not in entry["scores"]


def test_cli_builds_its_own_runner(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    made: list = []
    monkeypatch.setattr(cli, "run_metric", lambda args, store, vocab, runner, works: made.append(runner))
    cli.main(
        ["metric", "--provider", "anthropic", "--model", "claude-sonnet-5-5", "--cache", str(tmp_path)],
        Store(),
        Vocab(),
        [],
    )
    assert made[0].provider == "anthropic" and made[0].model == "claude-sonnet-5-5"


def test_nearest_skips_labels_left_out() -> None:
    heading = {"labels": ["(0.1, 1]", "test_auroc", " mean "]}
    assert metric.nearest(heading, {"mean": None, "test_auroc": "auroc"}) == "test_auroc"
    assert metric.nearest(heading, {"mean": "accuracy", "test_auroc": "auroc"}) == "mean"
    assert metric.nearest(heading, {"mean": None}) is None


def test_a_task_waits_for_running_sessions_instead_of_stopping(tmp_path: Path) -> None:
    import threading
    import time

    from kb.pipeline.agent.harness import worst_cost

    model = "deepseek/deepseek-v4.1-flash"
    worst = worst_cost(model, "s", "p0", 50)

    async def slow(prompt: str, options: Any):
        time.sleep(0.05)
        async for m in scripted([], result(cost=0.001))(prompt, options):
            yield m

    # Room for one worst case at a time, not for two: the second waits for the first.
    runner = Runner(tmp_path, worst * 1.5, "openrouter", model, max_turns=50, query=slow)
    stopped: list[Exception] = []

    def ask(n: int) -> None:
        try:
            runner.run(Task("s", f"p{n}", [], [], empty_ok=True))
        except BudgetExceeded as error:  # pragma: no cover - the fault this test guards against
            stopped.append(error)

    threads = [threading.Thread(target=ask, args=(n,)) for n in range(3)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert not stopped and runner.counts["paid"] == 3 and abs(runner.reserved) < 1e-9
    with pytest.raises(BudgetExceeded):  # nothing is running, so there is nothing to wait for
        Runner(tmp_path / "b", worst / 2, "openrouter", model, max_turns=50, query=slow).run(Task("s", "p", [], []))


def test_a_runner_given_the_run_budget_draws_on_it_call_by_call(tmp_path: Path) -> None:
    import threading

    from kb.pipeline.agent.harness import worst_cost
    from kb.pipeline.stage import Budget

    model = "deepseek/deepseek-v4.1-flash"
    worst = worst_cost(model, "s", "p0", 50)
    budget = Budget(cap_usd=worst * 1.5, shares=4)
    query = scripted([], result(cost=0.001))
    # two papers' runners, each handed a share too small for one call, share the run's budget
    runners = [Runner(tmp_path / str(n), worst / 4, "openrouter", model, max_turns=50, query=query) for n in range(2)]
    for runner in runners:
        runner.purse = budget
    threads = [
        threading.Thread(target=runners[n % 2].run, args=(Task("s", f"p{n}", [], [], empty_ok=True),)) for n in range(4)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    paid = sum(r.settled for r in runners)
    assert paid > 0 and budget.spent_usd == pytest.approx(paid) and budget.held_usd == pytest.approx(0.0)
    assert [r.counts["paid"] for r in runners] == [2, 2] and budget.mine == 0.0
    budget.own(paid)
    assert budget.mine == pytest.approx(paid, abs=1e-6)
    assert budget.left == pytest.approx((budget.cap_usd - budget.spent_usd) / 4)
    spent = Budget(cap_usd=worst / 2)
    runners[0].purse = spent
    with pytest.raises(BudgetExceeded):  # it cannot fit alone
        runners[0].run(Task("s", "other", [], []))
    assert spent.held_usd == 0.0


def test_an_agent_that_does_not_start_in_time_is_started_again(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    tries: list[int] = []

    def flaky(fails: int, message: str):
        async def query(prompt: str, options: Any):
            tries.append(1)
            if len(tries) <= fails:
                raise Exception(message)
            async for m in scripted([], result(cost=0.0))(prompt, options):
                yield m

        return query

    model = "deepseek/deepseek-v4.1-flash"
    slow = Runner(tmp_path / "a", 5.0, "openrouter", model, query=flaky(2, "Control request timeout: initialize"))
    assert slow.run(Task("s", "p", [], [], empty_ok=True))["cached"] is False and len(tries) == 3
    assert "starting it again" in capsys.readouterr().out and abs(slow.reserved) < 1e-9
    tries.clear()
    never = Runner(tmp_path / "b", 5.0, "openrouter", model, query=flaky(9, "Control request timeout: initialize"))
    with pytest.raises(Exception, match="timeout"):
        never.run(Task("s", "p", [], []))
    assert len(tries) == 3 and abs(never.reserved) < 1e-9
    tries.clear()
    broken = Runner(tmp_path / "c", 5.0, "openrouter", model, query=flaky(9, "boom"))
    with pytest.raises(Exception, match="boom"):  # any other fault is not asked again
        broken.run(Task("s", "p", [], []))
    assert len(tries) == 1


def test_a_task_can_bring_another_mcp_server_and_its_allowed_tools(tmp_path: Path) -> None:
    answers: list = []
    seen: list = []
    runner = Runner(
        tmp_path,
        1.0,
        "openrouter",
        "deepseek/deepseek-v4-pro",
        query=scripted([("submit", {"x": "a"})], result(), seen),
    )
    graph = {"type": "stdio", "command": "rdf-kg-mcp", "args": ["serve", "bundle"]}
    task = Task(
        "sys", "prompt", [submit_tool(answers)], answers, servers={"kg": graph}, server_tools=["mcp__kg__search"]
    )
    assert runner.run(task)["answers"] == ["a"]
    options = seen[0]
    assert options.mcp_servers["kg"] == graph and set(options.mcp_servers) == {harness.SERVER, "kg"}
    assert options.allowed_tools == ["mcp__task__submit", "mcp__kg__search"]


def test_a_run_uses_an_answer_another_agent_stored_before_it_asks_its_own(tmp_path: Path) -> None:
    answers: list = []
    paid = Runner(
        tmp_path, 1.0, "openrouter", "deepseek/deepseek-v4-pro", query=scripted([("submit", {"x": "paid"})], result())
    )
    assert paid.run(Task("sys", "prompt", [submit_tool(answers)], answers))["answers"] == ["paid"]
    asked: list = []
    local = Runner(
        tmp_path, 0.0, "local", "qwen3.5:9b", query=scripted([("submit", {"x": "local"})], result(cost=0.0), asked)
    )
    mine: list = []
    assert local.run(Task("sys", "new", [submit_tool(mine)], mine))["answers"] == ["local"] and len(asked) == 1
    local.stored_as = [("openrouter", "other/model"), ("openrouter", "deepseek/deepseek-v4-pro")]
    kept = local.run(Task("sys", "prompt", [submit_tool([])], []))
    assert kept["answers"] == ["paid"] and kept["cached"] and len(asked) == 1  # the paid answer, not asked again
    assert local.run(Task("sys", "new", [submit_tool([])], []))["answers"] == ["local"]  # its own answer comes first


def test_a_subscription_run_uses_the_machines_sign_in_and_is_charged_nothing(tmp_path: Path) -> None:
    env = harness.env_for("subscription", "claude-sonnet-5-6", {"ANTHROPIC_API_KEY": "blocked"})
    assert env["ANTHROPIC_API_KEY"] == "" and env["ANTHROPIC_AUTH_TOKEN"] == "" and "ANTHROPIC_BASE_URL" not in env
    seen: list = []
    answers: list = []
    paid = scripted([("submit", {"x": 1})], result(cost=0.4), seen)
    runner = Runner(tmp_path, 0.0, "subscription", "claude-sonnet-5-5", effort="low", query=paid)  # no cap needed
    record = runner.run(Task("sys", "prompt", [submit_tool(answers)], answers))
    assert record["cost_usd"] == 0.0 and runner.spent == 0.0 and answers == [1]
    assert seen[0].effort == "low" and seen[0].max_budget_usd is None
    Runner(tmp_path, 0.0, "subscription", "a-model-with-no-price")  # any model the plan serves


def test_a_stored_session_that_could_not_read_is_asked_again_where_that_is_free(tmp_path: Path) -> None:
    task = Task("s", "p", [submit_tool([])], [], nudge="Now.", answer_tool="submit")
    old = {"answers": [], "passes": 2, "calls": [{"tool": "submit"}, {"tool": "find"}]}
    assert harness.starved(old, task) and harness.starved({**old, "calls": []}, task)
    assert not harness.starved({**old, "kept_tools": True}, task)  # it had its tools and still gave nothing
    assert not harness.starved({**old, "calls": [{"tool": "find"}]}, task)  # it read first
    refused = {**old, "calls": [{"tool": "find"}, {"tool": "submit"}], "transcript": [{"tool": "submit"}]}
    assert harness.starved(refused, task)  # its lookup was called and never ran
    assert harness.starved({**refused, "calls": [{"tool": "find"}], "transcript": []}, task)  # nothing ran at all
    assert not harness.starved({**refused, "transcript": [{"tool": "find"}, {"tool": "submit"}]}, task)
    assert not harness.starved({**old, "answers": [1]}, task) and not harness.starved({**old, "passes": 1}, task)
    assert not harness.starved(old, Task("s", "p", [], []))
    for provider, model, asked in (
        ("subscription", "claude-sonnet-5-5", 1),
        ("openrouter", "deepseek/deepseek-v4-pro", 0),
    ):
        answers: list = []
        seen: list = []
        mine = Task("s", "p", [submit_tool(answers)], answers, nudge="Now.", answer_tool="submit")
        runner = Runner(tmp_path, 1.0, provider, model, query=scripted([("submit", {"x": "a"})], result(), seen))
        key = harness.task_key(provider, model, runner.effort, runner.max_turns, mine, None, 0)
        (tmp_path / "llm").mkdir(exist_ok=True)
        (tmp_path / "llm" / f"agent-{key}.json").write_text(json.dumps({**old, "cost_usd": 0.0}))
        record = runner.run(mine)
        assert len(seen) == asked and record["answers"] == (["a"] if asked else [])

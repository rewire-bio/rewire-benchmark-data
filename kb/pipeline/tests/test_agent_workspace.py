"""The metric step run inside a paper workspace: sessions per table, cited answers, local models, transcripts."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from kb.pipeline.agent import cli, harness, metric, tools
from kb.pipeline.agent import workspace as ws
from kb.pipeline.agent.harness import Runner
from kb.pipeline.contracts import Work
from kb.pipeline.tests.test_agent import Vocab, plain_server, questions, result, scripted
from kb.pipeline.tests.test_workspace import JATS

__all__ = ["plain_server"]

HEADINGS = [
    {"id": "h1", "paper": "p1", "labels": ["Method", "EF1%"], "caption": "Docking results on DUD-E."},
    {"id": "h2", "paper": "p1", "labels": ["Method", "AUROC"], "caption": "Docking results on DUD-E."},
    {"id": "h3", "paper": "p1", "labels": ["Runtime"], "caption": ""},
]


def space() -> ws.Workspace:
    return ws.Workspace.build([("article-xml", "p.xml", JATS)])


def test_sessions_follow_captions_and_cap_their_size(monkeypatch: pytest.MonkeyPatch) -> None:
    assert metric.sessions(HEADINGS) == [["Runtime"], ["Method", "AUROC", "EF1%"]]
    monkeypatch.setattr(metric, "SESSION_LABELS", 2)
    assert metric.sessions(HEADINGS) == [["Runtime"], ["Method", "AUROC"], ["EF1%"]]


def test_workspace_task_asks_for_cited_answers() -> None:
    task, asked, _concepts = metric.workspace_task("DockBench", HEADINGS, Vocab(), space(), ["EF1%", "AUROC"])
    assert asked == ["EF1%", "AUROC"] and "Caption: Docking results on DUD-E." in task.prompt
    assert metric.WORKSPACE_NOTE.format(none="") in task.system and task.extra["workspace"] == space().key()
    assert [t.name for t in task.tools] == ["contents", "find", "open", "rows", "find_concepts", "record"]
    assert task.transcript is not None and task.nudge == metric.WORKSPACE_NUDGE and task.answer_tool == "record"
    assert "tweaks" not in task.extra and metric.NONE_NOTE not in task.system
    tried, *_ = metric.workspace_task(
        "DockBench", HEADINGS, Vocab(), space(), ["EF1%"], tweaks=frozenset({"none-check"})
    )
    assert metric.NONE_NOTE in tried.system and tried.extra["tweaks"] == ["none-check"]
    assert "budget" not in tried.extra
    local, *_ = metric.workspace_task("DockBench", HEADINGS, Vocab(), space(), ["EF1%"], context=32768)
    assert local.extra["budget"][0] == metric.reading_budget(32768, local.system, local.prompt)


def test_decide_in_the_workspace_keeps_only_cited_answers(tmp_path: Path) -> None:
    # Vocab concepts: k1 area-under-roc, k2 enrichment-factor (render_vocabulary order).
    script = [
        ("find", {"query": "EF1% AUROC"}),
        ("record", {"answers": [{"label": 2, "concept": "k1", "locator": "table:Table 1", "quote": "AUROC"}]}),
        ("open", {"locator": "table:Table 1"}),
        (
            "record",
            {
                "answers": [
                    {"label": 2, "concept": "k1", "locator": "table:Table 1", "quote": "AUROC"},
                    {"label": 3, "concept": "k2", "locator": "table:Table 1", "quote": "enrichment factor at 1%"},
                ]
            },
        ),
    ]
    seen: list = []
    runner = Runner(tmp_path, 0.0, "local", "qwen3.6:35b-a3b", query=scripted(script, result(cost=0.0), seen))
    decided, records = metric.decide(HEADINGS[:2], Vocab(), runner, {}, {"p1": "DockBench"}, spaces={"p1": space()})
    assert decided["h2"] == {"metric": "area-under-roc", "by": "agent", "direction": "higher"}
    assert decided["h1"]["metric"] == "enrichment-factor"
    assert records[0]["refused"] == 1 and records[0]["tools"] == {"find": 1, "record": 2, "open": 1}
    assert [e["tool"] for e in records[0]["transcript"]] == ["find", "record", "open", "record"]
    assert seen[0].env["ANTHROPIC_BASE_URL"] == harness.LOCAL and runner.spent == 0.0
    stored = json.loads(next((tmp_path / "llm").glob("agent-*.json")).read_text())
    assert len(stored["transcript"]) == 4  # kept with the answer, so a replay can be read too


def test_a_session_with_no_answer_does_not_end_the_paper(tmp_path: Path) -> None:
    headings = [*HEADINGS, {"id": "h4", "paper": "p1", "labels": ["Depth"], "caption": "Other table"}]
    calls = {"n": 0}

    async def query(prompt: str, options: Any):
        calls["n"] += 1
        script = [("open", {"locator": "table:Table 1"})]
        if "EF1%" in prompt:
            script.append(
                ("record", {"answers": [{"label": 3, "concept": "k2", "locator": "table:Table 1", "quote": "EF1%"}]})
            )
        async for m in scripted(script, result(cost=0.0))(prompt, options):
            yield m

    runner = Runner(tmp_path, 0.0, "local", "glm-4.7-flash", query=query)
    decided, _ = metric.decide(headings, Vocab(), runner, {}, {}, spaces={"p1": space()})
    assert decided["h1"]["metric"] == "enrichment-factor" and calls["n"] >= 3
    # A session that ends normally without recording anything has answered: no label names a metric,
    # so the writer's rules decide. Only a run that errored leaves the paper unscored.
    nothing = Runner(tmp_path / "b", 0.0, "local", "glm-4.7-flash", query=scripted([], result(cost=0.0)))
    decided, _ = metric.decide(headings, Vocab(), nothing, {}, {}, spaces={"p1": space()})
    assert set(decided) == {"h1", "h2", "h3", "h4"} and decided["h1"]["by"] != "agent"
    broken = Runner(tmp_path / "c", 0.0, "local", "glm-4.7-flash", query=scripted([], result(cost=0.0, error=True)))
    assert metric.decide(headings, Vocab(), broken, {}, {}, spaces={"p1": space()})[0] == {}


def test_a_table_no_label_names_is_asked_as_a_whole(tmp_path: Path) -> None:
    shots = {"id": "s1", "paper": "p1", "labels": ["Marine", "1"], "caption": "Few-shot  results by number of shots."}
    bare = {"id": "s2", "paper": "p1", "labels": ["Plant", "2"], "caption": ""}
    table = metric.whole(shots)
    assert table == 'the numbers of the table captioned "Few-shot results by number of shots."' and not metric.whole(
        bare
    )
    asked: list[list[list[str]]] = []

    def ask_all(batches: list[list[str]]) -> dict[str, str | None]:
        asked.append(batches)
        return {label: "auroc" if label == table else None for batch in batches for label in batch}

    named = metric.nearest_first([shots, bare], ask_all, lambda heading: True)
    assert asked[-1] == [[table]] and named[table] == "auroc"
    assert table not in metric.nearest_first([shots, bare], ask_all, lambda heading: False)
    prompts: list[str] = []

    async def query(prompt: str, options: Any):
        prompts.append(prompt)
        script = [("open", {"locator": "table:Table 1"})]
        if table in prompt:
            script.append(
                ("record", {"answers": [{"label": 1, "concept": "k1", "locator": "table:Table 1", "quote": "AUROC"}]})
            )
        async for m in scripted(script, result(cost=0.0))(prompt, options):
            yield m

    runner = Runner(tmp_path, 0.0, "local", "glm-4.7-flash", query=query)
    stat = {**shots, "id": "s3", "labels": ["Marine", "t"]}
    decided, _ = metric.decide(
        [shots, bare, stat, HEADINGS[1]],
        Vocab(),
        runner,
        {},
        {},
        spaces={"p1": space()},
        tweaks=frozenset({"nearest-first"}),
    )
    assert decided["s1"] == {"metric": "area-under-roc", "by": "agent", "direction": "higher"}
    assert decided["s2"]["metric"] is None  # no caption, so no table to ask about
    assert decided["s3"]["metric"] is None  # a t statistic beside the scores
    whole = next(p for p in prompts if table in p)
    assert "Caption: Few-shot  results" in whole and "AUROC" not in whole.split("Labels:")[1]


def test_a_table_with_a_metric_to_each_heading_is_asked_heading_by_heading(tmp_path: Path, monkeypatch) -> None:
    caption = "Scores of the 7B models."
    mmlu = {"id": "b1", "paper": "p1", "labels": ["ModelA", "MMLU"], "caption": caption}
    gsm = {"id": "b2", "paper": "p1", "labels": ["ModelA", "GSM8K"], "caption": caption}
    shots = {"id": "b3", "paper": "p1", "labels": ["ModelA", "5"], "caption": caption}
    table, first, second = metric.whole(mmlu), metric.under(mmlu), metric.under(gsm)
    assert first == 'the numbers under "MMLU" in the table captioned "Scores of the 7B models."'
    # a number, a statistic or a table with no caption has no such question
    assert not metric.under(shots) and not metric.under({**mmlu, "labels": ["ModelA", "p"]})
    assert not metric.under({**mmlu, "caption": ""}) and not metric.under({**mmlu, "labels": []})
    asked: list[list[list[str]]] = []

    def ask_all(batches: list[list[str]]) -> dict[str, str | None]:
        asked.append(batches)
        return {label: "accuracy" if label == first else None for batch in batches for label in batch}

    named = metric.nearest_first([mmlu, gsm, shots], ask_all, lambda heading: True)
    # the table as a whole first; it has no one metric, so each heading of it, in one session
    assert asked[-2:] == [[[table]], [[first, second]]]
    assert named[first] == "accuracy" and named[second] is None
    # a table past a session's worth of headings: the rest are asked only when the first ones had an answer
    with monkeypatch.context() as patch:
        patch.setattr(metric, "SESSION_LABELS", 1)
        asked.clear()
        metric.nearest_first([mmlu, gsm], ask_all, lambda heading: True)
        assert asked[-2:] == [[[first]], [[second]]]
        asked.clear()
        metric.nearest_first([gsm, mmlu], ask_all, lambda heading: True)
        assert asked[-1] == [[second]]
    prompts: list[tuple[str, str]] = []

    async def query(prompt: str, options: Any):
        prompts.append((prompt, options.system_prompt))
        script = [("open", {"locator": "table:Table 1"})]
        if first in prompt:
            script.append(
                ("record", {"answers": [{"label": 1, "concept": "k1", "locator": "table:Table 1", "quote": "AUROC"}]})
            )
        async for m in scripted(script, result(cost=0.0))(prompt, options):
            yield m

    runner = Runner(tmp_path, 0.0, "local", "glm-4.7-flash", query=query)
    decided, _ = metric.decide(
        [mmlu, gsm, HEADINGS[1]], Vocab(), runner, {}, {}, spaces={"p1": space()}, tweaks=frozenset({"nearest-first"})
    )
    assert decided["b1"] == {"metric": "area-under-roc", "by": "agent", "direction": "higher"}
    assert decided["b2"]["metric"] is None
    # only a session of such questions is told they are questions; a session of labels reads as before
    by = {
        ("question" if first in p else "whole" if table in p else "labels"): system
        for p, system in prompts
        if "Labels:" in p
    }
    assert metric.MEASURED_NOTE in by["question"] and metric.MEASURED_NOTE in by["whole"]
    assert metric.MEASURED_NOTE not in by["labels"] and f"Caption: {caption}" in next(
        p for p, _ in prompts if first in p
    )


def test_sessions_in_parallel_give_the_same_answers(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    headings = [*HEADINGS, {"id": "h4", "paper": "p1", "labels": ["Depth"], "caption": "Other table"}]

    async def query(prompt: str, options: Any):
        script = [("open", {"locator": "table:Table 1"})]
        if "EF1%" in prompt:
            script.append(
                ("record", {"answers": [{"label": 3, "concept": "k2", "locator": "table:Table 1", "quote": "EF1%"}]})
            )
        async for m in scripted(script, result(cost=0.01))(prompt, options):
            yield m

    one = Runner(tmp_path / "a", 5.0, "openrouter", "deepseek/deepseek-v4.1-flash", query=query)
    many = Runner(tmp_path / "b", 5.0, "openrouter", "deepseek/deepseek-v4.1-flash", query=query)
    alone, _ = metric.decide(headings, Vocab(), one, {}, {}, spaces={"p1": space()})
    together, records = metric.decide(headings, Vocab(), many, {}, {}, spaces={"p1": space()}, workers=4)
    assert together == alone and len(records) == 1 and records[0]["batches"] >= 2
    assert abs(many.reserved) < 1e-9 and many.spent == pytest.approx(one.spent) and many.counts == one.counts
    assert "session 3/3" in capsys.readouterr().out
    # a paper's ceiling: once it is paid, the sessions not yet started are not asked
    capped = Runner(tmp_path / "c", 5.0, "openrouter", "deepseek/deepseek-v4.1-flash", query=query)
    some, _ = metric.decide(headings, Vocab(), capped, {}, {}, spaces={"p1": space()}, ceiling=1e-9)
    assert capped.counts["paid"] == 1 and "labels not asked" in capsys.readouterr().out
    assert set(some) <= set(alone)

    # Asked from the value outwards, the same headings get the same metrics.
    async def second(prompt: str, options: Any):  # "EF1%" is the second label of its session here
        answer = {"label": 2, "concept": "k2", "locator": "table:Table 1", "quote": "EF1%"}
        script = [("open", {"locator": "table:Table 1"})]
        script += [("record", {"answers": [answer]})] if "EF1%" in prompt else []
        async for m in scripted(script, result(cost=0.01))(prompt, options):
            yield m

    outwards = Runner(tmp_path / "c", 5.0, "openrouter", "deepseek/deepseek-v4.1-flash", query=second)
    nearest, _ = metric.decide(
        headings, Vocab(), outwards, {}, {}, spaces={"p1": space()}, tweaks=frozenset({"nearest-first"})
    )
    assert {k: v["metric"] for k, v in nearest.items()} == {k: v["metric"] for k, v in alone.items()}


def test_local_provider() -> None:
    env = harness.env_for("local", "qwen3.6:35b-a3b", {"LOCAL_MODEL_URL": "http://mac:8080"})
    assert env["ANTHROPIC_BASE_URL"] == "http://mac:8080" and env["ANTHROPIC_DEFAULT_SONNET_MODEL"] == "qwen3.6:35b-a3b"
    assert harness.usage_cost("qwen3.6:35b-a3b", {"input_tokens": 10**6}) == 0.0
    with pytest.raises(ValueError):
        Runner(Path("."), 0.0, "openrouter", "qwen3.6:35b-a3b")


class Store:
    paper_of: dict = {"src-1": "p1"}  # noqa: RUF012
    records: dict = {"p1": {"name": "DockBench"}}  # noqa: RUF012


def test_cli_runs_the_workspace_and_writes_transcripts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    article, sheet = JATS, b"model,ef\nours,25.3\n"
    files = [
        {
            "sha256": hashlib.sha256(article).hexdigest(),
            "role": "article-xml",
            "media_type": "application/xml",
            "source_ids": ["src-1"],
        },
        {
            "sha256": hashlib.sha256(sheet).hexdigest(),
            "role": "supplement",
            "media_type": "text/csv",
            "source_ids": ["src-1"],
        },
    ]
    objects = tmp_path / "objects"
    objects.mkdir()
    for f, body in zip(files, (article, sheet), strict=True):
        (objects / f["sha256"]).write_bytes(body)
    work = Work(work_id="doi:10.1/x", kind="paper", files=files)
    monkeypatch.setattr(cli, "questions", questions)
    script = [("open", {"locator": "data:" + files[1]["sha256"][:12] + ".csv"}), ("record", {"answers": []})]
    runner = Runner(tmp_path / "cache", 0.0, "local", "qwen3.6:35b-a3b", query=scripted(script, result(cost=0.0)))
    out = tmp_path / "t" / "transcripts.jsonl"
    argv = [
        "metric",
        "--objects",
        str(objects),
        "--toolset",
        "workspace",
        "--offline",
        "--no-baseline",
        "--transcripts",
        str(out),
    ]
    entry = cli.run_metric(cli.parser().parse_args(argv), Store(), Vocab(), runner, [work])
    assert entry["toolset"] == "workspace" and entry["refused"] == 0
    lines = [json.loads(line) for line in out.read_text().splitlines()]
    assert lines[0]["paper"] == "p1" and lines[0]["transcript"][0]["tool"] == "open"
    assert len(lines[0]["questions"]) == 3 and "transcript" not in lines[0]["record"]
    assert {"stored", "rules", "labels", "caption"} <= set(lines[0]["questions"][0])
    # The session recorded nothing but ended normally: that is an answer, stored and replayed for free.
    assert entry["counts"]["failed"] == 0 and list((tmp_path / "cache" / "llm").glob("agent-*.json"))
    assert "PAPER" in capsys.readouterr().out
    keys = cli.article_files(Store(), [work], {"p1"}, data=True)
    assert len(keys["p1"]) == 2 and len(cli.article_files(Store(), [work], {"p1"})["p1"]) == 1


def test_hard_cases_are_the_rules_misses_once_each(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    gold = [
        {"id": "a", "paper": "p", "labels": ["EF"], "caption": "", "truth": {"metric": "enrichment-factor"}},
        {"id": "b", "paper": "p", "labels": ["ef "], "caption": "T2", "truth": {"metric": "enrichment-factor"}},
        {"id": "c", "paper": "p", "labels": ["AUROC"], "caption": "", "truth": {"metric": "area-under-roc"}},
    ]
    fake = SimpleNamespace(
        GOLD=tmp_path,
        gold_items=lambda store, valid, folder, named: gold,
        blind=lambda i: i,
        decide=lambda items, how, vocab: {
            i["id"]: {"metric": "area-under-roc" if i["id"] == "c" else None} for i in items
        },
    )
    monkeypatch.setattr(cli.legacy, "module", lambda name: fake)
    cases = cli.hard_cases(Store(), Vocab())
    assert [c["id"] for c in cases] == ["a"] and cases[0]["split"] == "hard" and cases[0]["rules"] is None
    out = tmp_path / "hard.jsonl"
    monkeypatch.setattr(cli, "HARD", out)
    assert cli.main(["hard-cases", "--out", str(out)], Store(), Vocab(), []) == 0
    assert [q["id"] for q in cli.questions(Store(), Vocab(), "hard", 0)] == ["a"]
    fake.items = lambda store, valid, papers: [{**g, "split": "dev" if g["id"] != "c" else "test"} for g in gold]
    fake.dev_gold_papers = lambda store: {"p"}
    assert [q["id"] for q in cli.questions(Store(), Vocab(), "gold", 1)] == ["a", "b", "c"]
    assert [q["id"] for q in cli.questions(Store(), Vocab(), "dev", 0)] == ["a", "b"]


def test_a_workspace_keeps_one_document_per_locator_and_finds_quotes() -> None:
    space = ws.Workspace()
    space.add(ws.Doc("section:1", "section", "Results", "Top-1  accuracy was\n0.91 on the test set."))
    empty = space.key()
    space.add(ws.Doc("section:1", "section", "Results", "another text under the same locator"))
    space.add(ws.Doc("section:2", "section", "Blank", "   "))
    assert [d.locator for d in space.docs] == ["section:1"] and space.key() == empty
    space.add(ws.Doc("table:1", "table", "Table 1", "accuracy was 0.91"))
    assert space.key() != empty
    space.opened.add("table:1")
    assert space.where("ACCURACY was 0.91") == ["table:1", "section:1"]
    assert space.where("  ") == [] and space.where("not printed") == []


def test_a_local_model_with_a_short_context_is_refused(monkeypatch: pytest.MonkeyPatch, capsys) -> None:
    served = {"models": [{"name": "qwen3.5:9b", "context_length": 4096}]}
    asked: list[str] = []

    def http(url: str, body: dict | None) -> dict:
        asked.append(url.rsplit("/", 1)[-1])
        return served if url.endswith("/api/ps") else {}

    assert harness.local_context("qwen3.5:9b", "http://x", http) == 4096 and asked == ["generate", "ps"]
    assert harness.local_context("other", "http://x", http) is None

    def down(url: str, body: dict | None) -> dict:
        raise OSError("refused")

    assert harness.local_context("qwen3.5:9b", "http://x", down) is None
    monkeypatch.setattr(harness, "local_context", lambda model, base: 4096)
    argv = ["metric", "--provider", "local", "--model", "qwen3.5:9b"]
    assert cli.main(argv, Store(), Vocab(), []) == 2 and "OLLAMA_CONTEXT_LENGTH" in capsys.readouterr().out
    ran: list = []
    monkeypatch.setattr(cli, "run_metric", lambda args, store, vocab, runner, works: ran.append(runner))
    monkeypatch.setattr(harness, "local_context", lambda model, base: 32768)
    assert (
        cli.main(argv, Store(), Vocab(), []) == 0
        and ran[0].provider == "local"
        and ran[0].context == 32768
        and ran[0].max_turns == cli.LOCAL_TURNS
    )
    assert "context 32768" in capsys.readouterr().out
    monkeypatch.setattr(harness, "local_context", lambda model, base: 4096)
    assert cli.main([*argv, "--allow-short-context"], Store(), Vocab(), []) == 0 and ran[-1].context == 4096


def test_a_local_answer_is_keyed_on_the_served_context() -> None:
    task = harness.Task(system="s", prompt="p", tools=[])
    plain = harness.task_key("local", "qwen3.5:9b", "medium", 30, task)
    assert plain == harness.task_key("local", "qwen3.5:9b", "medium", 30, task, None)
    short = harness.task_key("local", "qwen3.5:9b", "medium", 30, task, 4096)
    again = harness.task_key("local", "qwen3.5:9b", "medium", 30, task, 4096, repeat=1)
    assert len({plain, short, again, harness.task_key("local", "qwen3.5:9b", "medium", 30, task, 32768)}) == 4


def test_the_reading_budget_fits_the_local_context() -> None:
    from kb.pipeline.agent import metric

    assert metric.reading_budget(None, "s", "p") is None
    assert metric.reading_budget(32768, "s" * 30_000, "p" * 3_000) == int((32768 - 7_500 - 750) * 0.7)
    assert metric.reading_budget(1000, "s" * 30_000, "") == 0
    assert tools.tokens("| 1 | ours | 25.3 |") == 9 and tools.tokens("enrichment") == 3


def test_compare_pairs_two_ledger_entries(tmp_path: Path) -> None:
    ledger = tmp_path / "ledger.jsonl"
    before = {"note": "r3", "outcomes": {"a": ["x", "x"], "b": ["y", "z"], "c": ["y", "z"], "d": [None, "z"]}}
    after = {"note": "r4", "outcomes": {"a": ["x", "x"], "b": ["z", "z"], "c": ["z", "z"], "e": ["q", "q"]}}
    ledger.write_text("\n".join(json.dumps(e) for e in ({"note": "r3"}, before, after)) + "\n")
    got = cli.compare(ledger, "r3", "r4")
    assert got == {
        "questions": 3,
        "before_right": 1,
        "after_right": 3,
        "before_wrong": 2,
        "after_wrong": 0,
        "wins": 2,
        "losses": 0,
        "p": 0.5,
    }
    assert cli.sign_test(0, 0) == 1.0 and cli.sign_test(10, 0) == round(2 / 1024, 10)
    assert cli.main(["compare", "r3", "r4", "--ledger", str(ledger)], Store(), Vocab(), []) == 0
    with pytest.raises(SystemExit):
        cli.compare(ledger, "r3", "r9")


def test_unknown_tweaks_are_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(harness, "local_context", lambda model, base: 32768)
    with pytest.raises(SystemExit):
        cli.main(["metric", "--provider", "local", "--model", "m", "--tweaks", "magic"], Store(), Vocab(), [])


def test_majority_keeps_an_answer_more_than_half_the_runs_gave() -> None:
    ballots = [{"a": "x", "b": "y", "c": None}, {"a": "x", "b": "z", "c": None}, {"a": "w", "c": "q"}]
    assert metric.majority(ballots) == {"a": "x", "c": None}
    assert metric.majority([{"a": "x"}]) == {"a": "x"}


def test_votes_run_each_session_again_and_keep_the_majority(tmp_path: Path) -> None:
    script = [
        ("open", {"locator": "table:Table 1"}),
        ("record", {"answers": [{"label": 2, "concept": "k1", "locator": "table:Table 1", "quote": "AUROC"}]}),
    ]
    seen: list = []
    runner = Runner(tmp_path, 0.0, "local", "qwen3.6:35b-a3b", query=scripted(script, result(cost=0.0), seen))
    decided, records = metric.decide(
        HEADINGS[:2], Vocab(), runner, {}, {"p1": "DockBench"}, spaces={"p1": space()}, votes=3
    )
    assert len(seen) == 3 and records[0]["batches"] == 3  # three runs, three cache entries
    assert len(list((tmp_path / "llm").glob("agent-*.json"))) == 3
    assert decided["h2"]["metric"] == "area-under-roc"


def test_candidates_list_the_closest_concepts_under_each_label() -> None:
    listing = (
        "k1 | area-under-roc | auroc; roc auc | higher\nk2 | enrichment-factor | ef; enrichment factor | higher\nbad"
    )
    assert metric.candidates("AUROC (%)", listing, k=1) == ["k1 | area-under-roc | auroc; roc auc | higher"]
    assert metric.candidates("Enrichment factor 1%", listing)[0].startswith("k2")
    task, *_ = metric.workspace_task("D", HEADINGS, Vocab(), space(), ["EF1%"], tweaks=frozenset({"candidates"}))
    assert "1. EF1%\n   candidate: k" in task.prompt


def test_context_labels_adds_its_note() -> None:
    task, *_ = metric.workspace_task("D", HEADINGS, Vocab(), space(), ["EF1%"], tweaks=frozenset({"context-labels"}))
    assert metric.CONTEXT_NOTE in task.system


def test_generic_concepts_note_in_both_toolsets() -> None:
    task, *_ = metric.workspace_task("D", HEADINGS, Vocab(), space(), ["EF1%"])
    assert metric.GENERIC_NOTE in task.system
    plain, *_ = metric.paper_task("D", HEADINGS, Vocab(), "text", ["EF1%"], tweaks=frozenset({"candidates"}))
    assert metric.GENERIC_NOTE in plain.system and plain.extra["tweaks"] == ["candidates"]
    assert "tweaks" not in metric.paper_task("D", HEADINGS, Vocab(), "text", ["EF1%"])[0].extra


def test_near_labels_asks_only_labels_nearest_the_value() -> None:
    headings = [
        {"id": "a", "paper": "p", "labels": ["BRCA1", "Assay", "AUROC"], "caption": "T1"},
        {"id": "b", "paper": "p", "labels": ["BRCA2", "Assay", "AUPRC"], "caption": "T1"},
    ]
    assert set(metric.sessions(headings)[0]) == {"BRCA1", "BRCA2", "Assay", "AUROC", "AUPRC"}
    assert set(metric.sessions(headings, 2)[0]) == {"Assay", "AUROC", "AUPRC"}
    assert headings[0]["labels"][0] == "BRCA1"  # the headings themselves are not changed


def test_nearest_first_asks_outer_labels_only_where_the_nearer_one_names_nothing() -> None:
    headings = [
        {"id": "a", "paper": "p", "labels": ["BRCA1", "AUROC"], "caption": "T1"},
        {"id": "b", "paper": "p", "labels": ["BRCA2", "AUROC"], "caption": "T1"},
        {"id": "c", "paper": "p", "labels": ["Recall", "mean"], "caption": "T2"},
        {"id": "d", "paper": "p", "labels": ["x" * 81, "AUROC"], "caption": "T2"},
    ]
    asked: list[list[list[str]]] = []
    concepts = {"AUROC": "auroc", "Recall": "recall"}

    def ask_all(batches: list[list[str]]) -> dict[str, str | None]:
        asked.append(batches)
        return {label: concepts.get(label) for batch in batches for label in batch}

    headings.append({"id": "e", "paper": "p", "labels": ["Errors", "median (eV)"], "caption": "T3"})
    named = metric.nearest_first(headings, ask_all)
    # The gene rows are never asked and AUROC is asked once. "mean" is a summary, so "Recall" is asked
    # in its place; "median (eV)" is asked in the last round, because "Errors" named nothing.
    assert asked == [[["AUROC"]], [], [["Recall"], ["Errors"]], [], [["median (eV)"]], []]
    assert named == {"AUROC": "auroc", "Recall": "recall", "Errors": None, "median (eV)": None}
    assert metric.nearest(headings[2], named) == "Recall"
    # one character is asked only as a letter nearest the value: "r" yes, the panel "A" and a "1" never
    marks = [{"labels": ["A", "tool", "r"], "caption": "T"}, {"labels": ["tool", "1"], "caption": "T"}]
    assert metric.at_depth(marks, {}, 1, False) == {"T": ["r"]}
    assert metric.at_depth(marks, {"r": None}, 3, False) == {} and metric.at_depth(marks, {}, 4, True) == {
        "T": ["tool"]
    }


def test_nearest_first_asks_the_rest_of_a_table_only_when_its_most_used_labels_name_a_metric(monkeypatch) -> None:
    monkeypatch.setattr(metric, "SESSION_LABELS", 2)
    genes = [{"id": f"g{i}", "paper": "p", "labels": [f"gene{i}"], "caption": "T1"} for i in range(5)]
    metrics = [{"id": f"m{i}", "paper": "p", "labels": [f"metric{i}"], "caption": "T2"} for i in range(5)]
    asked: list[list[list[str]]] = []

    def ask_all(batches: list[list[str]]) -> dict[str, str | None]:
        asked.append(batches)
        return {label: "auroc" if label.startswith("metric") else None for batch in batches for label in batch}

    named = metric.nearest_first(genes + metrics, ask_all)
    assert asked[:2] == [[["gene0", "gene1"], ["metric0", "metric1"]], [["metric2", "metric3"], ["metric4"]]]
    assert asked[2:] == [[], []]  # the last round does not ask the genes that were left out again
    assert named["gene4"] is None and named["metric4"] == "auroc"  # gene4 was never asked


def test_the_knowledge_graph_joins_the_session_when_a_bundle_is_named(monkeypatch) -> None:
    plain, *_ = metric.workspace_task("DockBench", HEADINGS, Vocab(), space(), ["EF1%"])
    assert plain.servers == {} and "kg" not in plain.extra and metric.knowledge_graph({}) is None
    monkeypatch.setenv("PIPELINE_KG_BUNDLE", "/data/kg-2026-12-22.tar.gz")
    monkeypatch.setenv("KG_MCP_COMMAND", "/opt/bin/rdf-kg-mcp")
    alone, *_ = metric.workspace_task("DockBench", HEADINGS, Vocab(), space(), ["EF1%"])
    assert alone.servers == {} and alone.extra == plain.extra  # the bundle is the linker's too: it switches nothing on
    monkeypatch.setenv("PIPELINE_METRIC_KG", "1")
    task, *_ = metric.workspace_task("DockBench", HEADINGS, Vocab(), space(), ["EF1%"])
    assert task.servers == {
        "kg": {"type": "stdio", "command": "/opt/bin/rdf-kg-mcp", "args": ["serve", "/data/kg-2026-12-22.tar.gz"]}
    }
    assert task.server_tools == ["mcp__kg__find_entity", "mcp__kg__search", "mcp__kg__describe_resource"]
    assert task.extra["kg"][0] == "2026-12-22" and "knowledge graph" in task.system
    assert task.system.startswith(plain.system) and task.extra != plain.extra


def test_labels_a_session_skipped_are_asked_again_a_few_at_a_time() -> None:
    labels = [f"m{n}" for n in range(12)]
    headings = [{"id": f"h{n}", "labels": [x], "caption": "Table 1"} for n, x in enumerate(labels)]
    headings += [{"id": "g", "labels": ["gene pair"], "caption": "Table 2"}]
    asked: list[list[list[str]]] = []

    def ask_all(batches: list[list[str]]) -> dict[str, str | None]:
        asked.append(batches)
        if len(asked) == 1:  # the first sessions: two of Table 1's labels answered, Table 2's none
            return {"m0": "k1", "m1": None}
        return {x: "k2" for batch in batches for x in batch}

    named = metric.nearest_first(headings, ask_all)
    assert sorted(map(len, asked[1])) == [2, 8] and {x for b in asked[1] for x in b} == set(labels[2:])
    assert named["m0"] == "k1" and named["m1"] is None and named["m5"] == "k2" and named["gene pair"] is None


def test_labels_a_later_session_skipped_are_asked_once_more(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(metric, "SESSION_LABELS", 2)
    monkeypatch.setattr(metric, "AGAIN_LABELS", 2)
    labels = ["auroc", "auroc", "recall", "recall", "precision", "f1", "mcc"]
    headings = [{"labels": [label], "caption": "Table 1"} for label in labels]
    asked: list[list[list[str]]] = []
    answers = {
        ("auroc", "recall"): {"auroc": "area-under-roc", "recall": "recall"},
        ("f1", "mcc"): {"f1": "f1"},  # says nothing of mcc
        ("precision",): {},  # names nothing: its label is left
        ("mcc",): {"mcc": "matthews-correlation"},
    }

    def ask_all(batches: list[list[str]]) -> dict[str, str | None]:
        asked.append(batches)
        return {label: concept for batch in batches for label, concept in answers[tuple(batch)].items()}

    named = metric.nearest_first(headings, ask_all)
    assert named["mcc"] == "matthews-correlation" and named["precision"] is None
    assert [["mcc"]] in asked


def test_a_label_answered_in_one_list_is_not_asked_again_in_another(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Dropping one figure moves a paper's labels into other sessions; the answered ones keep their answer."""
    prompts: list[str] = []

    async def query(prompt: str, options: Any):
        listed = prompt.split("Labels:")[-1] if "Labels:" in prompt else ""
        prompts.extend([prompt] if listed else [])
        asked = [line.split(". ", 1)[1] for line in listed.split("\n") if ". " in line]
        answers = [
            {"label": n, "concept": "k2", "locator": "table:Table 1", "quote": "EF1%"}
            for n, label in enumerate(asked, 1)
            if label == "EF1%"
        ]
        answers += [
            {"label": n, "concept": "none", "locator": "table:Table 1", "quote": "AUROC"}
            for n, label in enumerate(asked, 1)
            if label == "Depth"
        ]
        script = [("open", {"locator": "table:Table 1"}), *([("record", {"answers": answers})] if answers else [])]
        async for m in scripted(script, result(cost=0.0))(prompt, options):
            yield m

    figure = {"id": "h4", "paper": "p1", "labels": ["Depth"], "caption": HEADINGS[0].get("caption")}
    runner = Runner(tmp_path, 0.0, "local", "glm-4.7-flash", query=query)
    first, _ = metric.decide([*HEADINGS, figure], Vocab(), runner, {}, {}, spaces={"p1": space()})
    asked = len(prompts)
    # the same lists again are the stored sessions, and the first answers stand
    assert metric.decide([*HEADINGS, figure], Vocab(), runner, {}, {}, spaces={"p1": space()})[0] == first
    assert len(prompts) == asked
    # one file, for the label given a concept: a label passed over or answered "none" is asked again
    assert len(list((tmp_path / "llm").glob("label-*.json"))) == 1
    # without the figure the list is a new one: only the labels with no answer are asked
    again, records = metric.decide(HEADINGS, Vocab(), runner, {}, {}, spaces={"p1": space()})
    assert {k: v for k, v in first.items() if k != "h4"} == again
    assert len(prompts) == asked + 1 and "EF1%" not in prompts[-1].split("Labels:")[1]
    assert "1 of " in capsys.readouterr().out
    # and where every label of a list has its answer, no session is run
    only = [h for h in HEADINGS if "EF1%" in h["labels"]][:1]
    only = [{**only[0], "labels": ["EF1%"]}]
    alone, records = metric.decide(only, Vocab(), runner, {}, {}, spaces={"p1": space()})
    assert len(prompts) == asked + 1 and alone[only[0]["id"]]["metric"] == first[only[0]["id"]]["metric"]
    assert records[0]["stop"] == "answered before" and records[0]["cached"]

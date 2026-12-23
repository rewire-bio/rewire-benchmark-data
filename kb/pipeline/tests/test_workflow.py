"""The two-step linker as one agent workflow, in three shapes (workflow.py)."""

from __future__ import annotations

import asyncio
import hashlib
import json
import types
from pathlib import Path
from typing import Any

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock, ToolUseBlock

from kb.pipeline.agent import context_probe as probe
from kb.pipeline.agent import match_agent, resolve, workflow
from kb.pipeline.contracts import ExtractedValue
from kb.pipeline.structure import store as structure_store
from kb.pipeline.tests.test_agent import plain_server
from kb.pipeline.tests.test_match_agent import RECORDS, Graph, catalogue, hit
from kb.pipeline.tests.test_stages import NAMED, stored

__all__ = ["plain_server"]

ON = ("phases", "subscription", "claude-sonnet-5-5", "/data/kg-2026-12-16-abc.tar.gz")
QUOTE = "HS is the high sensitivity mode of ToolB"


def values(index: structure_store.Index) -> list[ExtractedValue]:
    """The three values of the stored table, each at its cell."""
    at = {(c["row"], c["col"]): c["address"] for c in index.cells("t1")}
    rows = [("a", "HS", "0.9", 2), ("b", "ToolA", "0.8", 3), ("c", "HS", "0.7", 4)]
    return [
        ExtractedValue(pred_id=p, kind="table", value=v, table_ref="Table 1", labels=[label, "F1"], printed_at=at[r, 2])
        for p, label, v, r in rows
    ]


@pytest.fixture
def index(tmp_path: Path) -> structure_store.Index:
    sha = hashlib.sha256(NAMED).hexdigest()
    return structure_store.Index.of(stored((sha, NAMED))["structure"].document, tmp_path)


@pytest.fixture(autouse=True)
def offered(monkeypatch: pytest.MonkeyPatch) -> None:
    """The name search offers the Random selection record for every name."""
    found = types.SimpleNamespace(offered=lambda items, cat: {i["id"]: [("m-sel", "named", "")] for i in items})
    monkeypatch.setattr(probe.legacy, "module", lambda name: found)


def make(index: structure_store.Index, graph: Graph | None = None) -> workflow.Run:
    return workflow.Run(
        values(index), index, "A paper", "paper-x", catalogue(), RECORDS, ("m-assay",), graph or Graph([])
    )


def ended(session: str = "s") -> ResultMessage:
    return ResultMessage(
        subtype="success", duration_ms=1, duration_api_ms=1, is_error=False, num_turns=2, session_id=session,
        usage={"input_tokens": 10, "output_tokens": 5},
        model_usage={"m": {"inputTokens": 30, "outputTokens": 9, "maxOutputTokens": 64000, "webSearchRequests": 0}},
    )  # fmt: skip


def scripted(passes: list[list[tuple[str, dict]]], seen: list, hooked: list | None = None):
    """Stands in for claude_agent_sdk.query: each query calls the next list of tools, through the
    options' hook when there is one, and skips a tool the phase's server does not hold."""

    async def query(prompt: str, options: Any):
        seen.append((prompt, options))
        tools = {t.name: t for t in options.mcp_servers[workflow.SERVER]["tools"]}
        for n, (name, args) in enumerate(passes.pop(0) if passes else []):
            yield AssistantMessage(
                content=[ToolUseBlock(id=f"t{n}", name=f"mcp__paper__{name}", input=args)], model="m"
            )
            agent, args = args.get("_agent"), {k: v for k, v in args.items() if k != "_agent"}
            for matcher in (options.hooks or {}).get("PreToolUse", []):
                asked = {"tool_name": f"mcp__paper__{name}", **({"agent_id": agent} if agent else {})}
                verdict = await matcher.hooks[0](asked, None, {})
                if verdict and hooked is not None:
                    hooked.append((name, verdict["hookSpecificOutput"]["permissionDecisionReason"]))
                if verdict:
                    break
            else:
                if name in tools:
                    await tools[name].handler(args)
        yield AssistantMessage(content=[TextBlock(text="done")], model="m")
        yield ended()

    return query


READ_ALL = [
    ("find", {"query": "high sensitivity"}),
    ("name", {"question": 1, "system": "", "change": "", "quote": ""}),
    ("name", {"question": 2, "system": "ToolB", "change": "high sensitivity mode", "quote": QUOTE}),
    ("name", {"question": 3, "system": "ToolA", "change": "", "quote": "ToolA"}),
]
LINK_ALL = [("match", {"question": 1, "record": "c1", "why": "same"}), ("match", {"question": 2, "record": "new"})]


def resolved(index, tmp_path, shape: str, passes: list, seen: list, hooked: list | None = None, graph=None) -> dict:
    return workflow.resolve_paper(
        values(index), index, "A paper", "paper-x", catalogue(), RECORDS, lambda *a: {"answers": []}, ("m-assay",),
        on=(shape, *ON[1:]), cache=tmp_path / "cache", graph=graph or Graph([]), query=scripted(passes, seen, hooked),
    )  # fmt: skip


def ledger(tmp_path: Path) -> list[dict]:
    path = next(p for p in (tmp_path / "cache/workflow-ledger.jsonl", tmp_path / "workflow-ledger.jsonl") if p.exists())
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_the_workflow_is_chosen_by_shape_provider_and_model_and_is_part_of_the_stage_version() -> None:
    assert workflow.chosen({}) is None and workflow.setting({}) == {}
    with pytest.raises(ValueError, match="PIPELINE_WORKFLOW must be"):
        workflow.chosen({"PIPELINE_WORKFLOW": "loop:subscription:x"})
    with pytest.raises(ValueError, match="needs PIPELINE_KG_BUNDLE"):
        workflow.chosen({"PIPELINE_WORKFLOW": "phases:subscription:claude-sonnet-5-5"})
    env = {"PIPELINE_WORKFLOW": "gated:local:qwen3.5:9b", "PIPELINE_KG_BUNDLE": ON[3]}
    assert workflow.chosen(env) == ("gated", "local", "qwen3.5:9b", ON[3])
    assert workflow.setting(env) == {
        "workflow": "gated:local:qwen3.5:9b", "graph": "2026-12-16-abc", "workflow_rules": workflow.VERSION,
    }  # fmt: skip


def test_a_system_needs_a_quote_that_was_shown_and_the_third_try_is_kept_unquoted(index) -> None:
    run = make(index)
    assert [label for _, label, _ in run.questions] == ["F1", "HS", "ToolA"]
    assert "Accuracy of callers." in run.read_text and QUOTE in run.read_text
    assert "Not recorded" in run.name({"question": 2, "system": "ToolB", "quote": "never printed"})
    assert "Not recorded" in run.name({"question": 2, "system": "ToolB", "quote": ""})
    assert run.refused["quote"] == 2 and run.unread() == [1, 2, 3]
    assert "Recorded" in run.name({"question": 2, "system": "ToolB", "quote": "never printed"})
    assert run.unquoted == 1 and run.read[2]["quote"] == ""
    assert "no question 9" in run.name({"question": 9, "system": "x"}) and "no question x" in run.name(
        {"question": "x"}
    )
    # a quote from a tool result counts: what a read tool showed is kept
    cell = next(t for t in run.store_tools() if t.name == "cell")
    assert "Not recorded" in run.name({"question": 3, "system": "ToolA", "quote": "labels in its row: ToolA"})
    asyncio.run(cell.handler({"ref": "t1!r3c2"}))
    assert "Recorded" in run.name({"question": 3, "system": "ToolA", "quote": "labels in its row: ToolA"})
    assert "Recorded" in run.name({"question": 1, "system": "", "quote": ""}) and run.unread() == []
    run.close_read()
    assert "read phase is closed" in run.name({"question": 1, "system": "x"}) and run.refused["phase"] == 1


def test_the_gate_holds_the_link_phase_until_every_question_is_read(index) -> None:
    run = make(index)
    assert "Not yet" in run.gate() and run.refused["gate"] == 1 and run.phase == "read"
    assert "has not started" in asyncio.run(run.match({"question": 1, "record": "new"}))
    assert "has not started" in run.listed({"results": []})
    for n in (1, 2, 3):
        run.name({"question": n, "system": "", "quote": ""})
    assert "nothing to link" in run.gate() and run.phase == "link" and run.done()


def test_the_link_rules_hold_a_first_new_and_a_record_without_the_names_number(index) -> None:
    graph = Graph([hit("m-sel")])
    run = make(index, graph)
    run.name({"question": 1, "system": "", "quote": ""})
    run.name({"question": 2, "system": "ToolB 2.5", "quote": "ToolB"})
    run.name({"question": 3, "system": "ToolA", "quote": "ToolA"})
    shown = run.gate()
    assert "LINK PHASE" in shown and "c1: m-sel" in shown and "c2: m-assay" in shown and "Question 2: ToolA" in shown
    assert run.gate() == shown  # asked again, the same questions
    match = lambda **args: asyncio.run(run.match(args))  # noqa: E731
    assert "no question 7" in match(question=7, record="new")
    assert "Not recorded yet. The database has these records" in match(question=2, record="new")
    assert "Recorded" in match(question=2, record="new") and run.matched[2] == "new"
    assert "is not a system record" in match(question=1, record="b-1")
    assert "carries 2.5" in match(question=1, record="c1") and "Recorded" in match(question=1, record="c1")
    assert run.matched[1] == "m-sel" and run.refused == {"new": 1, "number": 1} and run.done()
    tools = {t.name: t for t in run.graph_tools()}
    said = lambda name, **args: asyncio.run(tools[name].handler(args))["content"][0]["text"]  # noqa: E731
    assert "m-sel | Random selection" in said("find_record", text="random")
    assert "m-sel | Random selection" in said("search_record", text="draws genes")
    assert "No such system record" in said("describe_record", record="nothing")
    assert said("describe_record", record="c1").startswith("m-sel | Random selection")
    assert "Recorded" in said("match", question=2, record="new", why="none")


def test_phases_resumes_one_session_and_gives_each_phase_only_its_tools(index, tmp_path) -> None:
    seen: list = []
    out = resolved(index, tmp_path, "phases", [list(READ_ALL), list(LINK_ALL)], seen)
    assert out["a"] == {"system": "m-sel", "named": "ToolB", "new": False, "quote": QUOTE}
    assert out["b"] == {"system": None, "named": "ToolA", "new": True, "quote": "ToolA"} and out["c"] == out["a"]
    (read_prompt, read), (link_prompt, link) = seen
    names = lambda options: {t.name for t in options.mcp_servers[workflow.SERVER]["tools"]}  # noqa: E731
    assert names(read) == {*workflow.READ, "name"} and read.resume is None and "READ PHASE" in read_prompt
    assert names(link) == {*workflow.READ, *workflow.GRAPH, "match"} and link.resume == "s"
    assert "LINK PHASE" in link_prompt and "Question 1: ToolB" in link_prompt
    line = ledger(tmp_path)[-1]
    assert line["phase_reached"] == "link" and line["matched"] == 2 and line["new"] == 1 and line["turns"] == 4
    assert line["usage_all"] == {"inputTokens": 30, "outputTokens": 9} and line["usage"]["output_tokens"] == 10
    assert line["tools"] == {"find": 1, "name": 3, "match": 2} and [p["phase"] for p in line["passes"]] == [
        "read",
        "link",
    ]
    # a finished run is stored: asked again, no query is made
    again = resolved(index, tmp_path, "phases", [], seen)
    assert again == out and len(seen) == 2 and ledger(tmp_path)[-1]["stored"] is True


def test_phases_nudges_each_phase_once_and_a_half_read_paper_goes_to_the_two_step_linker(
    index, tmp_path, monkeypatch
) -> None:
    seen: list = []
    out = resolved(index, tmp_path, "phases", [READ_ALL[:2], READ_ALL[2:], LINK_ALL[:1], LINK_ALL[1:]], seen)
    assert out["a"]["system"] == "m-sel" and len(seen) == 4
    assert "no answer yet: 2, 3" in seen[1][0] and "no answer yet: 2" in seen[3][0] and seen[1][1].resume == "s"
    monkeypatch.setattr(resolve, "resolve_paper", lambda *a: {"fell": "back"})
    assert resolved(index, tmp_path / "b", "phases", [READ_ALL[:2], []], seen) == {"fell": "back"}
    assert ledger(tmp_path / "b")[-1]["phase_reached"] == "read"
    monkeypatch.setenv("PIPELINE_WORKFLOW_MAX_LABELS", "2")
    assert (
        workflow.setting({"PIPELINE_WORKFLOW": "phases:local:q", "PIPELINE_KG_BUNDLE": "b", workflow.MOST: "2"})[
            "workflow_max_labels"
        ]
        == "2"
    )
    assert resolved(index, tmp_path / "c", "phases", [], seen) == {"fell": "back"}
    assert ledger(tmp_path / "c")[-1]["left_to"] == "resolve"
    assert (
        workflow.resolve_paper([], index, "", "p", catalogue(), RECORDS, None, on=ON, cache=tmp_path, graph=None) == {}
    )


def test_a_query_with_no_result_ends_the_run_and_unmatched_names_go_to_the_one_call_step(
    index, tmp_path, monkeypatch
) -> None:
    async def dead(prompt: str, options: Any):
        return
        yield

    monkeypatch.setattr(resolve, "resolve_paper", lambda *a: {"fell": "back"})
    for shape in workflow.SHAPES:
        got = workflow.resolve_paper(
            values(index), index, "A paper", "paper-x", catalogue(), RECORDS, None, on=(shape, *ON[1:]),
            cache=tmp_path / shape, graph=Graph([]), query=dead,
        )  # fmt: skip
        assert got == {"fell": "back"} and "error" in ledger(tmp_path / shape)[-1]["passes"][0]["stop"]
    asked: list = []

    def one_call(left, *rest):
        asked.append(sorted(a["system"] for a in left.values()))
        for a in left.values():
            a["choice"] = "m-assay"

    monkeypatch.setattr(match_agent, "one_call", one_call)
    out = resolved(index, tmp_path / "left", "phases", [list(READ_ALL), LINK_ALL[:1], []], [])
    assert asked == [["ToolA"]] and out["b"]["system"] == "m-assay" and out["a"]["system"] == "m-sel"
    assert not (tmp_path / "left/cache/llm").exists()  # an unfinished run is not stored


def test_gated_refuses_a_tool_of_the_other_phase_by_hook_and_next_phase_is_the_gate(index, tmp_path) -> None:
    seen: list = []
    hooked: list = []
    script = [
        ("match", {"question": 1, "record": "new"}),  # refused by the hook: the read phase is open
        ("next_phase", {}),  # refused by the gate: nothing is read
        *READ_ALL,
        ("next_phase", {}),
        ("name", {"question": 1, "system": "", "quote": ""}),  # refused by the hook: the read phase is closed
        ("not_a_paper_tool", {}),
        *LINK_ALL,
    ]
    out = resolved(index, tmp_path, "gated", [script], seen, hooked)
    assert out["a"]["system"] == "m-sel" and out["b"]["new"] is True and len(seen) == 1
    assert [name for name, _ in hooked] == ["match", "name"] and "has not started" in hooked[0][1]
    line = ledger(tmp_path)[-1]
    assert line["refused"] == {"hook": 2, "gate": 1} and line["link_seconds"] is not None
    tools = {t.name for t in seen[0][1].mcp_servers[workflow.SERVER]["tools"]}
    assert tools == {*workflow.READ, "name", *workflow.GRAPH, "match", "next_phase"}
    # an agent that stops in the read phase, then in the link phase, is told what is left
    seen.clear()
    resolved(index, tmp_path / "b", "gated", [READ_ALL[:2], [*READ_ALL[2:], ("next_phase", {}), *LINK_ALL]], seen)
    assert "Then call next_phase" in seen[1][0]
    seen.clear()
    resolved(index, tmp_path / "c", "gated", [[*READ_ALL, ("next_phase", {})], list(LINK_ALL)], seen)
    assert "link questions have no answer yet: 1, 2" in seen[1][0]


def test_subagents_gives_each_worker_its_tools_and_the_lead_none(index, tmp_path) -> None:
    seen: list = []
    hooked: list = []
    worker = lambda calls: [(name, {**args, "_agent": "w1"}) for name, args in calls]  # noqa: E731
    script = [
        ("tables", {"query": ""}),  # the lead itself: refused
        *worker([("names", {}), ("questions", {}), *READ_ALL[:2], ("questions", {}), *READ_ALL[2:]]),
        *worker([("names", {}), *LINK_ALL]),
    ]
    out = resolved(index, tmp_path, "subagents", [script], seen, hooked)
    assert out["a"]["system"] == "m-sel" and [name for name, _ in hooked] == ["tables"]
    options = seen[0][1]
    assert options.tools == ["Agent"] and options.system_prompt == workflow.LEAD
    assert options.agents["reader"].tools == [f"mcp__paper__{n}" for n in (*workflow.READ, "name", "questions")]
    assert (
        "mcp__paper__name" not in options.agents["linker"].tools
        and "mcp__paper__match" in options.agents["linker"].tools
    )
    assert ledger(tmp_path)[-1]["refused"] == {"hook": 1, "gate": 1}
    for at, said in ((0, "Start the reader again"), (9, "Start the linker again")):
        seen.clear()
        resolved(index, tmp_path / str(at), "subagents", [script[1 : at + 1], script[at + 1 :]], seen)
        assert said in seen[1][0]


def test_a_run_past_the_name_limit_leaves_the_rest_to_the_one_call_step(index, monkeypatch) -> None:
    monkeypatch.setattr(workflow, "MAX_NAMES", 1)
    run = make(index)
    run.name({"question": 1, "system": "", "quote": ""})
    run.name({"question": 2, "system": "ToolB", "quote": "ToolB"})
    run.name({"question": 3, "system": "ToolA", "quote": "ToolA"})
    run.close_read()
    assert len(run.names) == 1 and len(run.left_names) == 1
    state = run.state()
    other = make(index)
    other.restore(state)
    assert other.phase == "link" and other.names == run.names


def test_extractor_tables_show_their_caption_and_sentence(index) -> None:
    held = [
        ExtractedValue(
            pred_id="t", kind="text", value="0.5", labels=["ToolC"], context="ToolC reached 0.5.", caption="Cap."
        ),
        ExtractedValue(pred_id="u", kind="table", value="1", table_ref="Table 9", labels=["X"], caption="Nine."),
    ]
    run = workflow.Run(held, index, "T", "paper-x", catalogue(), RECORDS, (), Graph([]))
    assert (
        "Results printed outside the paper's stored tables" in run.read_text
        and "sentence: ToolC reached 0.5." in run.read_text
    )
    assert "Table: Table 9" in run.read_text and "Caption: Nine." in run.read_text
    assert workflow.whole(None) == 0 and workflow.numbers(list(range(50))).endswith("and more")


def test_phases_reads_one_batch_of_a_table_per_pass_in_the_same_session(index, tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(workflow, "PER_PASS", 2)
    seen: list = []
    # two batches (questions 1 and 2, then 3); the first pass leaves question 2 and is told so
    out = resolved(index, tmp_path, "phases", [READ_ALL[:2], READ_ALL[2:3], READ_ALL[3:], list(LINK_ALL)], seen)
    assert out["a"]["system"] == "m-sel" and len(seen) == 4
    prompts = [prompt for prompt, _ in seen]
    assert "READ PHASE" in prompts[0] and "Question 2:" in prompts[0] and "Question 3:" not in prompts[0]
    assert (
        "no answer yet: 2." in prompts[1] and prompts[2].startswith("The next table.") and "Question 3:" in prompts[2]
    )
    assert "Accuracy of callers." in prompts[2] and [o.resume for _, o in seen] == [None, "s", "s", "s"]
    monkeypatch.setattr(resolve, "resolve_paper", lambda *a: {"fell": "back"})
    assert resolved(index, tmp_path / "b", "phases", [READ_ALL[:3], []], []) == {"fell": "back"}

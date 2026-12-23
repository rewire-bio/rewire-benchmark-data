"""Step two of the two-step linker as an agent that looks in the knowledge graph (match_agent.py)."""

from __future__ import annotations

import asyncio
import json
import types
from pathlib import Path
from typing import Any, ClassVar

import pytest

from kb.pipeline import legacy
from kb.pipeline.agent import harness, match_agent, resolve
from kb.pipeline.agent.harness import Runner
from kb.pipeline.tests.test_agent import plain_server, result, scripted

__all__ = ["plain_server"]

RECORDS: dict[str, dict] = {
    "m-sel": {
        "id": "m-sel",
        "kind": "method",
        "name": "Random selection",
        "description": "Genes drawn at random from the pool.",
    },
    "m-rand": {"id": "m-rand", "kind": "method", "name": "Random", "description": "Random ranking baseline."},
    "m-assay": {"id": "m-assay", "kind": "method", "name": "AssayFormer", "description": "A transformer over assays."},
    "c-genept": {
        "id": "c-genept",
        "kind": "configuration",
        "name": "AssayFormer, GenePT-PCA embeddings",
        "of": "m-assay",
    },
    "c-own": {"id": "c-own", "kind": "configuration", "name": "AssayFormer, K562-PCA (this paper)", "of": "m-assay"},
    "m-own": {"id": "m-own", "kind": "method", "name": "OwnOnly", "description": "Known from this paper alone."},
    "b-1": {"id": "b-1", "kind": "benchmark", "name": "AssayBench"},
    "c-lost": {"id": "c-lost", "kind": "configuration", "name": "A setting of nothing", "of": "gone"},
}
SUPPORT = {"c-genept": {"other"}, "c-own": {"paper-x"}}


class Store:
    records = RECORDS
    paper_of: ClassVar[dict] = {"src-x": "paper-x", "src-o": "other"}

    def system(self, rec: dict | None) -> str | None:
        if rec is None:
            return None
        if rec["kind"] == "configuration":
            return rec["of"]
        return rec["id"] if rec["kind"] in ("model", "method", "pipeline", "service") else None

    def supporters(self, rec: dict) -> set[str]:
        return SUPPORT.get(rec["id"], set())


def catalogue() -> Any:
    names = {
        "random selection": {"m-sel": {"other"}},
        "random": {"m-rand": {"other2"}},
        "assayformer": {"m-assay": {"other", "paper-x"}},
        "ownonly": {"m-own": {"paper-x"}},
    }
    return types.SimpleNamespace(store=Store(), names={"system": names})


def hit(record: str) -> dict:
    return {
        "id": f"id:{record}",
        "iri": f"https://benchmarks.rewire.it/id/{record}",
        "label": RECORDS.get(record, {}).get("name"),
    }


class Graph:
    """Stands in for the server: every find and search returns the same hits."""

    def __init__(self, hits: list[Any], statements: list[dict] | None = None):
        self.hits, self.statements, self.calls = hits, statements or [], []

    def __call__(self, tool: str, args: dict) -> dict:
        self.calls.append((tool, args))
        if tool == "describe_resource":
            return {"id": args["iri"], "outgoing": {"statements": self.statements}}
        return {"results": self.hits}


def call(tools: list[Any], name: str, **args: Any) -> str:
    handler = next(t.handler for t in tools if t.name == name)
    return asyncio.run(handler(args))["content"][0]["text"]


def test_the_agent_is_chosen_by_two_settings_and_its_graph_version_is_part_of_the_stage(tmp_path: Path) -> None:
    assert match_agent.chosen({}) is None and match_agent.setting({}) == {}
    with pytest.raises(ValueError, match="PIPELINE_LINK_AGENT must be"):
        match_agent.chosen({"PIPELINE_LINK_AGENT": "qwen"})
    with pytest.raises(ValueError, match="needs PIPELINE_KG_BUNDLE"):
        match_agent.chosen({"PIPELINE_LINK_AGENT": "local:qwen3.5:9b"})
    env = {"PIPELINE_LINK_AGENT": "local:qwen3.5:9b", "PIPELINE_KG_BUNDLE": "/data/kg-2026-12-16-abc.tar.gz"}
    assert match_agent.chosen(env) == ("local", "qwen3.5:9b", "/data/kg-2026-12-16-abc.tar.gz")
    assert match_agent.setting(env) == {
        "match_agent": "local:qwen3.5:9b",
        "graph": "2026-12-16-abc",
        "matcher_rules": match_agent.VERSION,
    }
    (tmp_path / "manifest.json").write_text(json.dumps({"version": "2026-12-20-def"}))
    assert harness.graph_version(str(tmp_path)) == "2026-12-20-def"
    assert harness.graph_version("/data/some-folder") == "some-folder"


def test_a_lookup_shows_only_systems_another_paper_supplies_and_a_setting_as_its_system() -> None:
    hits = ["m-rand", "c-own", "m-own", "b-1", "c-genept", "m-assay", "zz"]
    graph = Graph([*map(hit, hits), "odd", {"id": "split:random"}, hit("c-lost"), hit("m-sel")])
    tools = match_agent.tools_for(graph, match_agent.Visible(catalogue(), "paper-x"), [], ["a", "b"], [])
    shown = call(tools, "find", text="Random").splitlines()
    assert [x.split(" | ")[0] for x in shown] == [
        "m-rand",
        "m-assay",
        "m-sel",
    ]  # the paper's own, and what is no system, left out
    assert shown[1].endswith("found as its setting: AssayFormer, GenePT-PCA embeddings")
    assert "Random ranking baseline." in shown[0] and " | method | " in shown[0]
    assert graph.calls[0] == ("find_entity", {"text": "Random", "type": "rb:System", "limit": 30})
    call(tools, "search", text="random baseline")
    assert graph.calls[1] == ("search", {"text": "random baseline", "types": ["rb:System"], "limit": 30})
    # another paper sees this paper's records
    other = match_agent.tools_for(graph, match_agent.Visible(catalogue(), "other3"), [], ["a"], [])
    assert [x.split(" | ")[0] for x in call(other, "find", text="Random").splitlines()] == [
        "m-rand",
        "m-assay",
        "m-own",
        "m-sel",
    ]
    nothing = match_agent.tools_for(Graph([hit("b-1")]), match_agent.Visible(catalogue(), "paper-x"), [], ["a"], [])
    assert call(nothing, "find", text="x").startswith("No system record matches")
    failed = match_agent.tools_for(
        lambda tool, args: {"error": "timeout"}, match_agent.Visible(catalogue(), "paper-x"), [], ["a"], []
    )
    assert call(failed, "search", text="x") == "The lookup failed: timeout"
    assert call(failed, "describe", record="m-sel") == "The lookup failed: timeout"
    many = match_agent.tools_for(
        Graph([hit("m-sel")] * 3 + [hit("m-rand")]), match_agent.Visible(catalogue(), "p"), [], ["a"], []
    )
    assert len(call(many, "find", text="x").splitlines()) == 2


def test_describe_reads_one_visible_record_without_the_papers_own_sources() -> None:
    statements = [
        {"predicate": "dcterms:description", "object": '"Genes drawn at random."'},
        {"predicate": "rdf:type", "object": "rb:Method"},
        {"predicate": "dcterms:source", "object": "id:src-x", "object_label": "This paper"},
        {"predicate": "dcterms:source", "object": "id:src-o", "object_label": "Another paper"},
        {"predicate": "rb:area", "object": "area:genetics", "object_label": "Genetics"},
        {"predicate": "rb:depthTier", "object": '"3"^^xsd:integer'},
        {"predicate": "rb:missingValue", "object": "<https://benchmarks.rewire.it/id/m-sel/missing/version>"},
        "odd",
    ]
    graph = Graph([], statements)
    tools = match_agent.tools_for(graph, match_agent.Visible(catalogue(), "paper-x"), ["m-sel"], ["a"], [])
    said = call(tools, "describe", record="c1").splitlines()
    assert said[0].startswith("m-sel | Random selection | method")
    assert said[1:] == [
        "dcterms:description: Genes drawn at random.",
        "dcterms:source: Another paper",
        "rb:area: Genetics",
        "rb:depthTier: 3",
    ]
    assert graph.calls == [("describe_resource", {"iri": "id:m-sel", "direction": "out", "limit": 60})]
    assert call(tools, "describe", record="id:c-genept").startswith(
        "m-assay | AssayFormer"
    )  # a setting is read as its system
    for hidden in ("m-own", "c-own", "b-1", "nothing"):
        assert call(tools, "describe", record=hidden).startswith("No such system record")
    long = Graph([], [{"predicate": "p", "object": f"o{n}"} for n in range(60)])
    lines = call(
        match_agent.tools_for(long, match_agent.Visible(catalogue(), "p"), [], ["a"], []), "describe", record="m-sel"
    )
    assert len(lines.splitlines()) == match_agent.DESCRIBED + 1


def test_match_takes_a_visible_system_or_new_and_nothing_else() -> None:
    answers: list[dict] = []
    tools = match_agent.tools_for(
        Graph([]), match_agent.Visible(catalogue(), "paper-x"), ["m-rand", "m-sel"], ["Random", "BPMF"], answers
    )
    assert call(tools, "match", question=3, record="new", why="").startswith("There is no question 3")
    assert call(tools, "match", question="x", record="new", why="").startswith("There is no question x")
    for bad in ("m-own", "c-own", "b-1", "made-up", "c9", ""):
        assert "is not a system record" in call(tools, "match", question=1, record=bad, why="")
    assert answers == []
    assert call(tools, "match", question=1, record="c1", why="named so") == "Recorded for question 1."
    assert call(tools, "match", question=1, record="c2", why="its description says genes") == "Recorded for question 1."
    assert call(tools, "match", question=2, record=" New ", why="") == "Recorded for question 2."
    assert answers == [
        {"question": 1, "choice": "m-sel", "why": "its description says genes"},
        {"question": 2, "choice": "new", "why": ""},
    ]
    assert (
        call(tools, "match", question=2, record="https://benchmarks.rewire.it/id/c-genept", why="a setting")
        and answers[-1]["choice"] == "m-assay"
    )
    assert match_agent.picked('"id:m-sel"', []) == "m-sel" and match_agent.record_id("rb:System") is None


def test_the_first_new_for_a_name_the_graph_holds_is_held_and_the_second_stands() -> None:
    answers: list[dict] = []
    graph = Graph([hit("m-sel"), hit("c-own")])
    tools = match_agent.tools_for(graph, match_agent.Visible(catalogue(), "paper-x"), [], ["Random", "BPMF"], answers)
    held = call(tools, "match", question=1, record="new", why="a baseline")
    assert held.startswith("Not recorded yet.") and "m-sel | Random selection" in held and "c-own" not in held
    assert graph.calls == [("find_entity", {"text": "Random", "type": "rb:System", "limit": 30})] and answers == []
    assert call(tools, "match", question=1, record="new", why="not it") == "Recorded for question 1."
    assert len(graph.calls) == 1 and answers == [{"question": 1, "choice": "new", "why": "not it"}]
    graph.hits = [hit("c-own")]  # nothing the paper may see under the name: "new" stands at once
    assert call(tools, "match", question=2, record="new", why="") == "Recorded for question 2."
    failing = match_agent.tools_for(
        lambda tool, args: {"error": "down"}, match_agent.Visible(catalogue(), "paper-x"), [], ["Random"], []
    )
    assert call(failing, "match", question=1, record="new", why="") == "Recorded for question 1."


def test_a_record_without_the_names_number_is_held_once() -> None:
    answers: list[dict] = []
    tools = match_agent.tools_for(
        Graph([]), match_agent.Visible(catalogue(), "paper-x"), ["m-rand"], ["Random-2.6", "Random"], answers
    )
    held = call(tools, "match", question=1, record="c1", why="same family")
    assert held.startswith("Not recorded yet. The name of question 1 carries 2.6") and answers == []
    assert call(tools, "match", question=1, record="c1", why="a seed, not a version") == "Recorded for question 1."
    assert call(tools, "match", question=2, record="c1", why="") == "Recorded for question 2."
    assert [a["choice"] for a in answers] == ["m-rand", "m-rand"]


def test_the_agent_answers_names_and_the_one_call_step_gets_what_it_leaves(tmp_path: Path, monkeypatch) -> None:
    offered = {"random": [("m-rand", "", "")], "assayformer (genept-pca)": [], "bpmf": [("zz", "", "")], "1985": []}
    monkeypatch.setattr(
        legacy.module("link_model"),
        "offered",
        lambda items, cat: {i["id"]: offered[i["labels"][0].lower()] for i in items},
    )
    left: list[list[str]] = []

    def one_call(answers, paper, title, cat, records, ask, also):
        left.append(sorted(a["system"] for a in answers.values()))
        for a in answers.values():
            a["choice"] = "new"
        return True

    monkeypatch.setattr(match_agent.probe, "match_names", one_call)
    script = [
        ("search", {"text": "genes drawn at random"}),
        ("match", {"question": 1, "record": "m-sel", "why": "random from the pool"}),
        ("match", {"question": 2, "record": "c2", "why": "a setting of AssayFormer"}),
    ]
    seen: list = []
    runner = Runner(tmp_path, 0.0, "local", "qwen3.5:9b", query=scripted(script, result(cost=0.0), seen))

    class Named(Graph):  # the graph holds nothing under two of the names
        def __call__(self, tool: str, args: dict) -> dict:
            reply = super().__call__(tool, args)
            return {"results": []} if tool == "find_entity" and args["text"] in ("BPMF", "1985") else reply

    graph = Named([hit("m-rand"), hit("m-sel")])

    def answers() -> dict[int, dict]:
        return {
            0: {"system": "Random", "quote": "genes chosen at random"},
            1: {"system": "AssayFormer (GenePT-PCA)", "quote": "AssayFormer with GenePT-PCA"},
            2: {"system": "random", "quote": "again"},
            3: {"system": "BPMF", "quote": "BPMF [41]"},
            4: {"system": "", "quote": ""},
            5: {"system": "1985", "quote": "screen 1985"},
        }

    first = answers()
    run = dict(runner=runner, graph=graph, version="2026-12-16-abc")
    assert match_agent.match_names(first, "paper-x", "A paper", catalogue(), RECORDS, None, ("m-assay", "gone"), **run)
    assert [a["choice"] for a in first.values()] == ["m-sel", "m-assay", "m-sel", "new", None, "new"]
    # a name with no record to weigh is not put to the agent: it goes to the one-call step
    assert left == [["1985", "BPMF"]]
    assert [c[0] for c in graph.calls] == ["find_entity"] * 3 + ["search"]
    prompt = seen[0].system_prompt, [t.name for t in seen[0].mcp_servers["task"]["tools"]]
    assert prompt[1] == ["find", "search", "describe", "match"] and "knowledge graph" in prompt[0]
    again = answers()
    assert match_agent.match_names(again, "paper-x", "A paper", catalogue(), RECORDS, None, ("m-assay",), **run)
    assert [a["choice"] for a in again.values()] == ["m-sel", "m-assay", "m-sel", "new", None, "new"]
    assert (
        len(seen) == 1 and [c[0] for c in graph.calls].count("search") == 1
    )  # the session is replayed from its stored answer
    other = answers()
    match_agent.match_names(
        other, "paper-x", "A paper", catalogue(), RECORDS, None, ("m-assay",), **{**run, "version": "later"}
    )
    assert len(seen) == 2  # another release of the graph is another question


def test_a_session_shows_the_found_and_known_records_and_each_names_quote() -> None:
    task = match_agent.task_for(
        [{"system": "Random", "quote": "genes chosen at random", "where": "Table 2 Hit rate per round"},
         {"system": "X", "quote": ""}],
        "A paper", ["m-rand"], ["m-assay", "m-rand"], match_agent.Visible(catalogue(), "paper-x"), Graph([]), "v1",
    )  # fmt: skip
    lines = task.prompt.splitlines()
    assert lines[0] == "Paper: A paper" and lines[2] == "Records a name search found:"
    assert lines[3].startswith("c1: m-rand | Random | method") and lines[5] == "Records the paper is already linked to:"
    assert lines[6].startswith("c2: m-assay | AssayFormer") and "Question 1: Random" in lines
    assert lines[lines.index("Question 1: Random") + 1] == "  read in: Table 2 Hit rate per round"
    assert not any(x.startswith("  read in") for x in lines[lines.index("Question 2: X") :])
    assert "  the paper: genes chosen at random" in lines and task.answer_tool == "match" and task.empty_ok
    assert task.extra == {"linker": match_agent.VERSION, "graph": "v1", "paper": "paper-x"}
    bare = match_agent.task_for([{"system": "X"}], "T", [], [], match_agent.Visible(catalogue(), "p"), Graph([]), "v1")
    assert "Records a name search found: none" in bare.prompt and "already linked" not in bare.prompt


def test_a_cut_reply_of_the_one_call_step_is_asked_again_for_half_the_names(monkeypatch) -> None:
    asked: list[list[str]] = []

    def cut_when_many(answers, *rest):
        names = sorted({a["system"] for a in answers.values()})
        asked.append(names)
        return len(names) < 2

    monkeypatch.setattr(match_agent.probe, "match_names", cut_when_many)
    left = {n: {"system": s} for n, s in enumerate(["A", "B", "a", "C"])}
    match_agent.one_call(left, "p", "T", None, {}, None, ())
    assert asked == [["A", "B", "C", "a"], ["A", "a"], ["B", "C"], ["B"], ["C"]]
    asked.clear()
    monkeypatch.setattr(match_agent.probe, "match_names", lambda answers, *rest: asked.append(1) or False)
    match_agent.one_call({0: {"system": "A"}}, "p", "T", None, {}, None, ())
    assert asked == [1]  # one name cannot be halved


def test_a_tool_result_of_the_graph_is_read_as_json_or_as_an_error() -> None:
    block = types.SimpleNamespace
    assert match_agent.parsed(block(content=[block(text='{"results": [1]}')], is_error=False)) == {"results": [1]}
    assert match_agent.parsed(block(content=[block(text="[1, 2]")])) == {"results": [1, 2]}
    assert match_agent.parsed(block(content=[block(text="bad iri")], isError=True)) == {"error": "bad iri"}
    assert match_agent.parsed(block(content=[block(text="plain")])) == {"error": "not JSON: plain"}
    assert match_agent.parsed(block(content=None)) == {"error": "not JSON: "}


def test_step_two_of_the_linker_can_be_another_matcher() -> None:
    read = {("t", "A"): {"system": "ToolA", "quote": ""}, ("t", "B"): {"system": "", "quote": ""}}
    seen = []

    def matcher(answers, paper, title, catalogue, records, ask, known):
        seen.append((sorted(a["system"] for a in answers.values()), paper, known))
        for a in answers.values():
            a["choice"] = "model-a"
        return True

    resolve.match_systems(read, "paper-x", "T", None, {}, None, ("k",), matcher)
    assert seen == [(["ToolA"], "paper-x", ("k",))] and read[("t", "A")]["choice"] == "model-a"


def test_hits_stop_at_the_number_shown(monkeypatch) -> None:
    monkeypatch.setattr(match_agent, "SHOWN", 2)
    reply = {"results": [hit("m-sel"), hit("m-rand"), hit("m-assay")]}
    assert list(match_agent.hits(reply, match_agent.Visible(catalogue(), "p"))) == ["m-sel", "m-rand"]

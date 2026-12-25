from __future__ import annotations

import types
from pathlib import Path

import pytest

from kb.pipeline.agent import cast as casting
from kb.pipeline.agent import harness
from kb.pipeline.agent.harness import Runner
from kb.pipeline.contracts import Cast, ExtractedValue, Extraction, Member
from kb.pipeline.stage import Budget, Stop
from kb.pipeline.stages import cast, records

from .conftest import make_work
from .test_agent import result, scripted
from .test_stages import read_inputs


def member(name, *printed, **more):
    return Member(name=name, printed=list(printed), **more)


def value(pred_id, labels, system=None, **more):
    return ExtractedValue(pred_id=pred_id, kind="table", value="1", labels=labels, system=system, **more)


def test_a_label_names_the_member_it_spells_or_holds():
    names = casting.Names([member("DeepDTA", "DTA", "—"), member("GIN"), member("Graph DTA", "GraphDTA")])
    assert names.exact("deep-dta") == "DeepDTA" and names.exact("DeepDTA (2018)") is None
    assert names.held("DeepDTA (Öztürk et al., 2018)") == "DeepDTA"
    assert names.held("Proposed method: GraphDTA") == "Graph DTA"  # the longest spelling it holds
    assert names.held("GIN") == "GIN" and names.held("GIN, 1D") is None  # a short spelling only as a whole label
    assert names.held("Davis") is None and names.held("") is None


def test_casts_are_joined_by_any_shared_spelling():
    seeded = [member("CNN", own=False, what="baseline"), member("PLM-CLA", "DLPLM-CLA", own=True)]
    read = [
        member("DLPLM CLA", "EN_FS", own=True, what="the paper's model", evidence="abstract"),
        member("Sei", citation="Chen 2022"),
    ]
    joined = casting.joined([seeded, read])
    assert [m.name for m in joined] == ["CNN", "PLM-CLA", "Sei"]
    assert joined[1].printed == ["DLPLM-CLA", "DLPLM CLA", "EN_FS"] and joined[1].what == "the paper's model"
    assert joined[1].evidence == "abstract" and joined[2].citation == "Chen 2022"
    assert casting.joined([]) == []


def test_a_read_subject_outside_the_cast_gives_way_to_a_label_that_names_a_member():
    held = Cast(work_id="w", members=[member("ProtT5-BFD"), member("DeepCLA"), member("GIN")])
    read = {"reading": {"category": "result"}}
    values = [
        # the reading took a condition as the subject; the row's own first cell is a member
        value("swap", ["Cross-validation", "ProtT5-BFD", "ACC"], "Cross-validation", metric="ACC", **read),
        value("rows", ["CLA-IND1.0", "DeepCLA"], "CLA-IND1.0", row_labels=["CLA-IND1.0", "DeepCLA"], **read),
        value("long", ["Bat virus", "reads of three people, classified by DeepCLA"], "Bat virus", **read),
        # the subject holds a member: left alone, whatever its other labels are
        value("kept", ["GIN", "DeepCLA"], "GIN", **read),
        value("part", ["DeepCLA (ours)", "ProtT5-BFD"], "DeepCLA (ours)", **read),
        # no reading: nothing is moved, and a label that names a member is enough
        value("text", ["fold 1", "DeepCLA"], "fold 1"),
        value("unnamed", ["DeepCLA", "ACC"]),
        # no label names a member
        value("outside", ["BA.2.2", "ACC"], "BA.2.2", **read),
        value("bare", ["Length 400"]),
        # the quantity is not moved to the subject, even when it is spelled like a member
        value("quantity", ["Length 400", "GIN"], "Length 400", metric="GIN", **read),
    ]
    out = {
        r.pred_id: r
        for r in casting.applied(Extraction(work_id="w", extractor_version="v", records=values), held).records
    }
    assert out["swap"].system == "ProtT5-BFD" and out["swap"].labels == ["ProtT5-BFD", "Cross-validation", "ACC"]
    assert out["swap"].model_extra["cast"] == {
        "member": "ProtT5-BFD",
        "was": "Cross-validation",
        "held": ["ProtT5-BFD"],
    }
    assert out["rows"].system == "DeepCLA" and out["rows"].model_extra["row_labels"] == ["DeepCLA", "CLA-IND1.0"]
    assert out["long"].system == "DeepCLA" and out["long"].labels[0] == "reads of three people, classified by DeepCLA"
    for same in ("kept", "part", "text", "unnamed", "quantity"):
        was = next(v for v in values if v.pred_id == same)
        assert out[same].model_copy(update={"cast": None}) == was.model_copy(update={"cast": None})
    # a label that is a member's printed name is marked as held; the quantity never is
    assert out["unnamed"].model_extra["cast"] == {"held": ["DeepCLA"]} and "cast" not in out["quantity"].model_extra
    for outside in ("outside", "bare"):
        assert out[outside].model_extra["cast"] == {"outside": True}
    assert out["outside"].system == "BA.2.2" and out["quantity"].system == "Length 400"
    # no cast, nothing said
    plain = Extraction(work_id="w", extractor_version="v", records=values)
    assert casting.applied(plain, Cast(work_id="w")) is plain


def test_the_lists_a_session_is_shown():
    inputs, _ = read_inputs()
    extraction = cast.as_read(inputs)
    assert casting.subjects(extraction) == ["HS", "ToolA"]
    assert casting.hints(inputs["extract"]) == ["F1", "HS", "ToolA", "ToolC"]
    assert casting.listed(["a", "ok", "ok", "x" * 81, " kept "]) == ["ok", "kept"]
    # without a reading the extraction is as extracted
    assert cast.as_read({**inputs, "read": None}) is inputs["extract"]


def test_cast_is_off_until_an_agent_is_chosen(ctx, monkeypatch, tmp_path):
    monkeypatch.setattr("kb.pipeline.agent.harness.server_for", lambda tools: {"tools": tools})
    inputs, _ = read_inputs()
    stage = cast.CastStage()
    monkeypatch.delenv(cast.ENV, raising=False)
    assert cast.chosen() is None and stage.settings() == {} and [f.name for f in stage.code_files()] == ["cast.py"]
    assert cast.setting() == {} and "cast" not in records.RecordsStage().settings()
    off = stage.run(make_work(), inputs, ctx)
    assert off == Cast(work_id="doi:10.1/x") and stage.cost(off) == 0.0 and stage.cost(inputs["extract"]) == 0.0
    assert stage.evaluate(make_work(), off, inputs, ctx).metrics["named_share"] is None
    plain, writes = stage.version(), records.RecordsStage().version()
    monkeypatch.setenv(cast.ENV, "claude-sonnet")
    with pytest.raises(ValueError, match="must be <provider>:<model>"):
        cast.chosen()
    monkeypatch.setenv(cast.ENV, "local:glm-4.7-flash")
    assert stage.settings() == {"caster": "local:glm-4.7-flash"} and stage.version() != plain
    assert {f.name for f in stage.code_files()} == {"cast.py", "cast.md", "readings.py", "headings.py"}
    # the stage that applies the cast carries it in its version
    assert records.RecordsStage().settings()["cast"] == "local:glm-4.7-flash"
    assert records.RecordsStage().version() != writes
    scripts = {
        True: [
            ("member", {"name": "ToolA", "own": False, "what": "a caller", "printed": ["Tool A", " "]}),
            ("member", {"name": " ", "own": False, "what": "nothing"}),
            ("not_a_system", {"label": "HS", "reason": "a setting of ToolB"}),
            ("not_a_system", {"label": "ToolA", "reason": "a slip"}),
        ],
        False: [
            ("member", {"name": "ToolB", "own": True, "what": "first try"}),
            ("member", {"name": "ToolB", "own": True, "what": "the paper's caller", "evidence": "Results"}),
            ("member", {"name": "ToolC", "own": False, "what": "a caller", "citation": "[3]"}),
        ],
    }
    seen: list[tuple[bool, list[str]]] = []

    async def query(prompt, options):
        seeded = "Start from that list" in options.system_prompt
        seen.append((seeded, sorted(t.name for t in options.mcp_servers[harness.SERVER]["tools"])))
        async for message in scripted(scripts[seeded], result(cost=0.0))(prompt, options):
            yield message

    made = {}

    def make_runner(provider, model, cache, cap):
        made["runner"] = Runner(tmp_path, cap, provider, model, query=query)
        return made["runner"]

    ctx.settings.update(agent_runner=make_runner)
    ctx.budget = Budget(cap_usd=1.0)
    out = stage.run(make_work(), inputs, ctx)
    assert out.caster == "local:glm-4.7-flash" and made["runner"].purse is ctx.budget
    assert [m.name for m in out.members] == ["ToolA", "ToolB", "ToolC"] and out.members[0].printed == ["Tool A"]
    assert out.members[1].what == "the paper's caller" and out.members[1].own
    # a label one session took off and another listed stays a member
    assert out.not_systems == {"HS": "a setting of ToolB"} and out.stops == []
    assert sorted(seen) == [
        (False, ["contents", "find", "member", "open", "rows"]),
        (True, ["contents", "find", "member", "not_a_system", "open", "rows"]),
    ]
    evaluation = stage.evaluate(make_work(), out, inputs, ctx)
    assert evaluation.status == "measured" and evaluation.notes == []
    assert evaluation.metrics == {
        "members": 3,
        "own": 1,
        "labels_removed": 1,
        "values": 3,  # the reading left one of the four out as no result
        "values_outside": 1,  # "HS", which no member is spelled as
        "named_share": 0.6667,
        "subjects_changed": 0,
        "sessions_stopped": 0,
    }
    stopped = out.model_copy(update={"stops": ["max turns"]})
    assert stage.evaluate(make_work(), stopped, inputs, ctx).notes == ["sessions_stopped: 1"]
    # a paper with no value asks nothing
    empty = inputs["extract"].model_copy(update={"records": []})
    assert stage.run(make_work(), {**inputs, "extract": empty, "read": None}, ctx).members == []

    def stops(*args):
        raise harness.BudgetExceeded("the cap is used")

    monkeypatch.setattr(cast.cast, "cast_of", stops)
    with pytest.raises(Stop, match="the cap is used"):
        stage.run(make_work(), inputs, ctx)


def test_a_paper_with_no_table_reading_is_asked_once(tmp_path, monkeypatch):
    monkeypatch.setattr("kb.pipeline.agent.harness.server_for", lambda tools: {"tools": tools})
    asked: list[str] = []

    async def query(prompt, options):
        asked.append(prompt)
        async for message in scripted([("member", {"name": "ToolC", "own": True, "what": "x"})], result(cost=0.0))(
            prompt, options
        ):
            yield message

    extraction = Extraction(work_id="w", extractor_version="v", records=[value("a", ["ToolC", "F1"])])
    space = types.SimpleNamespace(key=lambda: "k")
    monkeypatch.setattr(casting, "workspace_tools", lambda *a, **k: [])
    out = casting.cast_of(
        "w", "A paper", extraction, space, Runner(tmp_path, 1.0, "local", "m", query=query), "local:m"
    )
    assert [m.name for m in out.members] == ["ToolC"] and len(asked) == 1 and asked[0] == "Paper: A paper\n\nToolC\nF1"


def test_the_data_a_paper_reports_on_is_listed_when_asked_for(ctx, tmp_path, monkeypatch):
    from kb.pipeline.contracts import DataSource

    monkeypatch.setattr("kb.pipeline.agent.harness.server_for", lambda tools: {"tools": tools})
    monkeypatch.setenv(cast.ENV, "local:m")
    stage = cast.CastStage()
    plain = stage.version()
    assert not cast.with_data() and "data.md" not in {f.name for f in stage.code_files()}
    monkeypatch.setenv(cast.DATA_ENV, "1")
    assert cast.with_data() and stage.settings() == {"caster": "local:m", "data": True} and stage.version() != plain
    assert "data.md" in {f.name for f in stage.code_files()}
    inputs, _ = read_inputs()
    table = inputs["read"].tables[0]
    stated = table.blocks[0].model_copy(update={"conditions": [{"text": "Davis dataset, fold 2"}]})
    inputs["read"] = inputs["read"].model_copy(
        update={"tables": [table.model_copy(update={"blocks": [stated, *table.blocks[1:]]})]}
    )
    listing = [
        ("data", {"name": "BindingBench", "kind": "benchmark", "what": "affinity tasks", "own": False}),
        ("data", {"name": "Davis", "kind": "part", "part_of": "BindingBench", "what": "first try"}),
        ("data", {"name": "Davis", "kind": "part", "part_of": "BindingBench", "what": "kinase affinities",
                  "split": True, "version": " v1 ",
                  "printed": ["Davis dataset", " "], "citation": "[7]", "evidence": "Table 1"}),
        ("data", {"name": "KIBA", "kind": "set", "what": "refused: no such kind"}),
        ("data", {"name": " ", "kind": "dataset", "what": "refused: no name"}),
    ]  # fmt: skip
    seen: list[tuple[str, list[str]]] = []

    async def query(prompt, options):
        of_data = "You list the data" in options.system_prompt
        seen.append((prompt, sorted(t.name for t in options.mcp_servers[harness.SERVER]["tools"])))
        script = listing if of_data else [("member", {"name": "ToolA", "own": False, "what": "a caller"})]
        async for message in scripted(script, result(cost=0.0))(prompt, options):
            yield message

    ctx.settings.update(
        agent_runner=lambda provider, model, cache, cap: Runner(tmp_path, cap, provider, model, query=query)
    )
    ctx.budget = Budget(cap_usd=1.0)
    out = stage.run(make_work(), inputs, ctx)
    assert out.data == [
        DataSource(name="BindingBench", kind="benchmark", what="affinity tasks"),
        DataSource(name="Davis", printed=["Davis dataset"], kind="part", part_of="BindingBench",
                   what="kinase affinities", split=True, version="v1", citation="[7]", evidence="Table 1"),
    ]  # fmt: skip
    # the data session is shown the readings' conditions, and has the reading tools and its own
    assert ("Paper: A paper\n\nDavis dataset, fold 2", ["contents", "data", "find", "open", "rows"]) in [
        (prompt.replace(make_work().title or "", "A paper"), tools) for prompt, tools in seen
    ]
    # a value is measured on the entry its condition holds, and on what that entry is a part of
    held = casting.measured_on(cast.as_read(inputs), out)
    assert held == {"a": ["Davis", "BindingBench"], "b": ["Davis", "BindingBench"]}
    metrics = stage.evaluate(make_work(), out, inputs, ctx).metrics
    assert (metrics["data"], metrics["data_parts"], metrics["values_with_data"], metrics["data_share"]) == (
        2,
        1,
        2,
        0.6667,
    )
    assert casting.measured_on(cast.as_read(inputs), out.model_copy(update={"data": []})) == {}
    # a spelling stands in a text as whole words, and a short one only as the whole text
    names = casting.DataNames(
        [DataSource(name="MMLU"), DataSource(name="Davis", printed=["Davis set"]), DataSource(name="MS")]
    )
    assert names.held("mmlu") == "MMLU" and names.held("MMMLU (Arabic)") is None
    assert names.held("the Davis set, fold 2") == "Davis" and names.held("ms") == "MS"
    assert names.held("MS coverage") is None
    # the file and the caption state the data when no condition or label does
    filed = value("f", ["ToolA", "MSE"], system="ToolA", file="runs/davis-fold0.csv")
    captioned = value("g", ["ToolA", "MSE"], system="ToolA", caption="Results on BindingBench.")
    loose = Extraction(
        work_id="w", extractor_version="v", records=[filed, captioned, value("h", ["Davis"], system="Davis")]
    )
    assert casting.measured_on(loose, out) == {"f": ["Davis", "BindingBench"], "g": ["BindingBench"]}
    # the nearest statement alone counts: a label before the file, the file before the caption
    near = value("n", ["ToolA", "Davis"], system="ToolA", file="runs/kiba.csv", caption="BindingBench and KIBA.")
    kiba = out.model_copy(update={"data": [*out.data, DataSource(name="KIBA", kind="part", part_of="BindingBench")]})
    by_file = value("o", ["ToolA"], system="ToolA", file="runs/kiba.csv", caption="Results on Davis.")
    # a caption that names two parts says nothing of one value; one that names a part and its whole does
    two = value("p", ["ToolA"], system="ToolA", caption="Results on Davis and KIBA of BindingBench.")
    one = value("q", ["ToolA"], system="ToolA", caption="Results on the Davis part of BindingBench.")
    mixed = Extraction(work_id="w", extractor_version="v", records=[near, by_file, two, one])
    assert casting.measured_on(mixed, kiba) == {
        "n": ["Davis", "BindingBench"],
        "o": ["KIBA", "BindingBench"],
        "q": ["Davis", "BindingBench"],
    }
    assert names.all_held("Davis set and MMLU") == ["Davis", "MMLU"] and names.all_held("nothing") == []
    # a paper whose tables were not read is asked with no list
    assert casting.conditions(inputs["extract"]) == []
    assert (
        casting.DATA_HINTED
        not in casting.data_task("T", [], cast.store_space.space(inputs["structure"].document)).system
    )


def test_a_name_can_be_looked_up_in_other_papers_readings(ctx, tmp_path, monkeypatch):
    import asyncio

    from kb.pipeline.agent import elsewhere
    from kb.pipeline.agent.tools import Transcript

    assert elsewhere.root({}) is None and elsewhere.setting({}) == {}
    assert elsewhere.root({elsewhere.ENV: " /r "}) == Path("/r") and elsewhere.setting({elsewhere.ENV: "/r"})
    from kb.pipeline import api, serve
    from kb.pipeline.contracts import Envelope
    from kb.pipeline.store import Store

    member = {"name": "ESM-2", "printed": ["ESM2 (650M)"], "what": "protein language model"}
    davis, kiba = {"name": "Davis", "kind": "benchmark", "what": "kinases"}, {"name": "KIBA"}
    outputs = [
        ("p1", "cast", Cast(work_id="p1", members=[member], not_systems={"Davis": "a dataset"})),
        ("p2", "cast", Cast(work_id="p2", members=[{"name": "esm 2"}], data=[davis])),
        ("p3", "cast", Cast(work_id="p3", not_systems={"ESM-2": "an embedding  input, unscored"}, data=[kiba])),
    ]  # fmt: skip
    held = tmp_path / "held"
    store = Store(held)

    def put(work, stage, payload):
        at = f"2026-12-25T00:00:0{work[-1]}Z"
        env = Envelope(stage=stage, version="v1", work_id=work, input_sha256="0" * 64, status="ok", created_at=at,
                       payload=payload.model_dump())  # fmt: skip
        store.write(stage, env)

    for work, stage, payload in outputs:
        put(work, stage, payload)
    seen = elsewhere.Seen(api.operations(serve.Derived(held, text=False), api.Archive(None)))
    assert seen.look("esm-2", but="p9") == [
        "listed as a system in 2 other papers",
        "refused as a system in 1 other paper: an embedding input, unscored",
    ]
    # the paper in hand never sees its own earlier run
    assert seen.look("ESM-2", but="p3") == ["listed as a system in 2 other papers"]
    assert seen.look("ESM-2", but="p1") == [
        "listed as a system in 1 other paper",
        "refused as a system in 1 other paper: an embedding input, unscored",
    ]
    assert seen.look("Davis", but="p9") == [
        "listed as data (benchmark) in 1 other paper",
        "refused as a system in 1 other paper: a dataset",
    ]
    assert seen.look("KIBA", but="p9") == ["listed as data (dataset) in 1 other paper"]
    assert seen.look("Nothing", but="p9") == ["No other paper's reading holds 'Nothing'."]
    assert seen.look("ESM", but="p9") == ["No other paper's reading holds 'ESM'."]  # a part of a name is not the name
    assert seen.look(" - ", but="p9") == ["No other paper's reading holds ' - '."]
    assert elsewhere.taken("link", "named system") and elsewhere.taken("link", "system record") == ""
    assert elsewhere.taken("records", "model") == "written as a model record"
    assert elsewhere.told(seen, "p9", ["Nothing", "ESM-2", "Davis", "KIBA"])[:2] == [
        elsewhere.HEADING,
        "- ESM-2: listed as a system in 2 other papers; "
        "refused as a system in 1 other paper: an embedding input, unscored",
    ]
    assert elsewhere.told(seen, "p9", ["Nothing"]) == [] and len(elsewhere.told(seen, "p9", ["Davis"] * 99)) == 41
    first = seen.key()
    put("p4", "cast", Cast(work_id="p4"))
    assert first != elsewhere.Seen(api.operations(serve.Derived(held, text=False), api.Archive(None))).key()

    transcript = Transcript()
    answer = asyncio.run(elsewhere.lookup(seen, "p9", transcript).handler({"name": "KIBA"}))
    assert answer["content"][0]["text"] == "listed as data (dataset) in 1 other paper" and transcript.used(
        elsewhere.TOOL
    )

    # the session that lists systems gets the tool, a line of its prompt and another key
    monkeypatch.setattr(casting, "workspace_tools", lambda *a, **k: [])
    space = types.SimpleNamespace(key=lambda: "k")
    plain, looked = casting.task("T", ["A"], space, True), casting.task("T", ["A"], space, True, (seen, "p9"))
    assert elsewhere.TOOL not in [t.name for t in plain.tools] and "elsewhere" not in plain.extra
    assert plain.prompt == "Paper: T\n\nA" and looked.prompt == plain.prompt  # nothing held on "A": nothing handed over
    assert casting.task("T", ["KIBA"], space, True, (seen, "p9")).prompt.endswith(
        elsewhere.HEADING + "\n- KIBA: listed as data (dataset) in 1 other paper"
    )
    assert elsewhere.TOOL in [t.name for t in looked.tools] and looked.extra["elsewhere"] == seen.key()
    assert looked.system.endswith(elsewhere.PROMPT) and plain.system + elsewhere.PROMPT == looked.system

    # the stage: the switch is in the version, and the root's readings reach the sessions
    monkeypatch.setenv(cast.ENV, "local:m")
    stage = cast.CastStage()
    off = stage.version()
    monkeypatch.setenv(elsewhere.ENV, str(tmp_path))
    assert stage.settings()["elsewhere"] is True and stage.version() != off
    assert "elsewhere.py" in {f.name for f in stage.code_files()}
    got = {}

    def cast_of(*args):
        got["seen"] = args[-1]
        return Cast(work_id="w")

    monkeypatch.setattr(cast.cast, "cast_of", cast_of)
    ctx.settings["elsewhere"] = lambda root: (root, seen)
    inputs, _ = read_inputs()
    stage.run(make_work(), inputs, ctx)
    assert got["seen"] == (tmp_path, seen)

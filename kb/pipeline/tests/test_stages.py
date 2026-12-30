from __future__ import annotations

import hashlib
import types

import pytest

from kb.pipeline import data_records, legacy, stages
from kb.pipeline.agent import harness, resolve
from kb.pipeline.contracts import (
    Archived,
    Cast,
    DataSource,
    ExtractedValue,
    Extraction,
    Links,
    Reading,
    RecordBatch,
    Structured,
)
from kb.pipeline.stage import Budget, Context, Skip, Stop
from kb.pipeline.stages import archive, compare, extract, link, read, records
from kb.pipeline.structure import store as structure_store
from kb.pipeline.structure.model import Document

from .conftest import SHA, XML, make_work

# ------------------------------------------------------------------------------------------- archive


def test_archive_checks_each_article_file(ctx):
    ctx.settings["read_object"] = lambda sha: XML
    stage = archive.ArchiveStage()
    out = stage.run(make_work(), {}, ctx)
    assert [(c.role, c.verdict) for c in out.checks] == [("article-xml", "thin")]
    ev = stage.evaluate(make_work(), out, {}, ctx)
    assert ev.status == "fail" and ev.metrics["full_text"] == 0 and "is thin" in ev.notes[0]
    assert len(stage.version()) == 12


def test_archive_passes_a_full_text_and_counts_missing_objects(ctx):
    body = b"<article><body>" + b"word " * 1600 + b"</body></article>"
    ctx.settings["read_object"] = lambda sha: body if sha == SHA else None
    out = archive.ArchiveStage().run(make_work(roles=("article-xml", "article-html")), {}, ctx)
    assert [c.verdict for c in out.checks] == ["ok", "ok"]
    out.checks[1].verdict = "not-available"
    ev = archive.ArchiveStage().evaluate(make_work(), out, {}, ctx)
    assert ev.status == "pass" and ev.metrics["not_available"] == 1


def test_archive_passes_a_data_deposit_with_no_article(ctx):
    work = make_work(roles=("other",))
    out = archive.ArchiveStage().run(work, {}, ctx)
    assert out.checks == []
    ev = archive.ArchiveStage().evaluate(work, out, {}, ctx)
    assert ev.status == "pass" and ev.metrics["data_deposit"] == 1 and "data deposit" in ev.notes[0]


@pytest.mark.parametrize("work", [make_work(roles=("code",)), make_work(kind="repository")])
def test_archive_skips_works_without_full_text_or_data(ctx, work):
    with pytest.raises(Skip):
        archive.ArchiveStage().run(work, {}, ctx)


# ------------------------------------------------------------------------------------------- extract


class Session:
    answers_cost = 0.0

    def __init__(self, cap):
        self.cap, self.spent = cap, 0.0
        self.calls = {"cached": 0, "paid": 0, "failed": 0}

    def ask(self, model, system, content, schema, repeat, effort="high", max_tokens=0):
        if self.cap < 0.01:
            raise legacy.module("llm").BudgetExceeded("cap")
        self.calls["paid"] += 1
        self.answers_cost += 0.01
        self.spent += 0.01
        if "columns" in schema["properties"]:
            return {"data": {"columns": [{"column": "1", "role": "result", "metric": "AUROC", "unit": ""}]}}
        return {"data": None}


def stored(*files: tuple[str, bytes], work_id: str = "doi:10.1/x") -> dict:
    """The structure stage's output for these files, as the extract stage is handed it."""
    document = structure_store.build(work_id, [(sha, "article-xml", sha[:12], data) for sha, data in files])
    return {"structure": Structured(document=document)}


STORED = stored((SHA, XML))


def extraction_ctx(ctx, cap=1.0):
    ctx.budget = Budget(cap_usd=cap)
    ctx.settings.update(session=Session, read_object=lambda sha: XML if sha == SHA else None, gold_papers=lambda: {})
    return ctx


def test_extract_runs_the_pinned_extractor_and_charges_the_budget(ctx):
    stage = extract.ExtractStage()
    out = stage.run(make_work(), STORED, extraction_ctx(ctx))
    assert isinstance(out, Extraction) and out.extractor_version == stage.version() and out.sources == [SHA]
    assert sorted(r.value for r in out.records if r.pred_id.startswith("column-roles:")) == ["0.80", "0.91"]
    assert ctx.budget.spent_usd > 0 and stage.cost(out) == out.cost_usd > 0 and stage.ready() is None
    assert extract.__file__ in map(str, stage.code_files()) and stage.needs == ("archive", "structure")
    assert stage.of_work(make_work()) == [[SHA, "article-xml-0.xml"]]  # the files read, as placed
    ev = stage.evaluate(make_work(), out, STORED, ctx)
    assert ev.status == "measured" and ev.metrics["values"] == len(out.records) and ev.metrics["with_file"] == 1.0
    cells = [r for r in out.records if r.kind == "table"]
    assert cells and all(r.printed_at and r.printed_at.file == SHA and r.printed_at.exact == r.value for r in cells)
    assert ev.metrics["with_address"] == round(sum(r.printed_at is not None for r in out.records) / len(out.records), 4)


def test_extract_stops_at_the_cap_and_skips_missing_files(ctx):
    with pytest.raises(Stop):
        extract.ExtractStage().run(make_work(), STORED, extraction_ctx(ctx, cap=0.0))
    ctx.settings["read_object"] = lambda sha: None
    ctx.budget = Budget(cap_usd=1.0)
    with pytest.raises(Skip):
        extract.ExtractStage().run(make_work(), STORED, ctx)


def test_extract_adopts_only_a_current_document_of_the_same_files(monkeypatch):
    stage = extract.ExtractStage()
    doc = {"work_id": "doi:10.1/x", "extractor_version": stage.version(), "sources": [SHA], "records": []}
    assert stage.adopt(doc, make_work(), STORED).work_id == "doi:10.1/x"
    assert stage.adopt({**doc, "sources": ["0" * 64]}, make_work(), STORED) is None
    assert stage.adopt({**doc, "extractor_version": "old"}, make_work(), STORED) is None
    with_repo = make_work().model_copy(
        update={"code_repositories": [{"url": "https://github.com/lab/tool", "relation": "own"}]}
    )
    assert stage.adopt(doc, with_repo, STORED).work_id == "doi:10.1/x"  # a new link alone does not re-extract
    monkeypatch.setenv(extract.REREAD, "1")
    assert stage.adopt(doc, with_repo, STORED) is None
    assert (
        extract.reread({extract.REREAD: "on"}) and not extract.reread({}) and not extract.reread({extract.REREAD: "0"})
    )
    read = {
        **doc,
        "repositories": [{"url": "https://github.com/lab/tool", "repository": "x", "commit": "abc", "files": 1}],
    }
    assert stage.adopt(read, with_repo, STORED).work_id == "doi:10.1/x"


def test_extract_scores_a_gold_paper_with_paths_mapped_to_the_gold(ctx, monkeypatch):
    seen = {}
    ledger = legacy.module("ledger")
    monkeypatch.setattr(ledger, "load_gold", lambda d: (["cell"], {"items": 1}))

    def scores(gold, items, preds, tau):
        seen["preds"] = preds
        return {
            "f1_primary": 0.5,
            "recall_primary": 0.4,
            "precision_primary": 0.6,
            "matched_primary": 3,
            "recall_by_kind": {"markup_table": {"hit": 1, "units": 2}, "text": {"hit": 0, "units": 0}},
        }

    monkeypatch.setattr(ledger, "paper_scores", scores)
    ctx.settings.update(
        gold_papers=lambda: {"doi:10.1/x": "p1"}, gold_paths=lambda p: {SHA: "fullText.xml"}, gold_dir=ctx.workdir
    )
    out = Extraction(
        work_id="doi:10.1/x",
        extractor_version="v",
        records=[
            {"pred_id": "a", "kind": "table", "value": "1", "file": "article-xml-0.xml", "labels": ["A"]},
            {"pred_id": "b", "kind": "figure", "value": "2", "file": "article-pdf-9.pdf", "labels": ["A"]},
        ],
        files=[{"sha256": SHA, "path": "article-xml-0.xml"}, {"sha256": "p" * 64, "path": "article-pdf-9.pdf"}],
    )
    ev = extract.ExtractStage().evaluate(make_work(), out, {}, ctx)
    assert [p["file"] for p in seen["preds"]] == ["fullText.xml"] and ev.metrics["values_outside_gold_files"] == 1
    assert ev.status == "measured" and ev.metrics["gold_f1"] == 0.5 and ev.metrics["gold_recall_markup_table"] == 0.5
    assert ev.metrics["gold_recall_text"] is None
    ctx.settings["extract_f1_bar"] = 0.6
    assert extract.ExtractStage().evaluate(make_work(), out, {}, ctx).status == "fail"
    ctx.settings["extract_f1_bar"] = 0.4
    assert extract.ExtractStage().evaluate(make_work(), out, {}, ctx).status == "pass"
    assert extract.ExtractStage().evaluate(make_work("github:o/r"), out, {}, ctx).status == "measured"


def test_remap_handles_unpacked_zips_and_unknown_files():
    recs = [{"file": "supplement-1/a/b.xlsx"}, {"file": "article-xml-0.xml"}, {"file": "other.pdf"}, {"file": None}]
    out = extract.remap(recs, {"z": "supplement-1/", "x": "article-xml-0.xml", "q": "q"}, {"z": "S1/", "x": "f.xml"})
    assert [r["file"] for r in out] == ["S1/a/b.xlsx", "f.xml", "other.pdf", None]
    tables = [
        {"file": "supplement-1/a/b.xlsx", "table_ref": "supplement-1/a/b.xlsx!Sheet1"},
        {"file": "x.pdf", "table_ref": "Table 2"},
    ]
    out = extract.remap(tables, {"z": "supplement-1/"}, {"z": "S1/"})
    assert [r["table_ref"] for r in out] == ["S1/a/b.xlsx!Sheet1", "Table 2"]
    assert extract.shape(Extraction(work_id="w", extractor_version="v", records=[]))["with_file"] is None


def test_gold_lookups_read_the_committed_gold():
    papers = extract.gold_papers()
    assert papers["doi:10.1126/sciadv.ady9432"] == "p2889740d0133"
    assert papers["arxiv:2609.11877"] == "p367f74d28aae"
    assert extract.gold_paths("p2889740d0133")
    assert extract.gold_paths("nope") == {}


# ---------------------------------------------------------------------------------------------- link


class Cat:
    def __init__(self):
        self.store = types.SimpleNamespace(paper_of={"src-x": "paper-x"}, records={"src-x": {"name": "Title"}})


def fake_candidates(item, catalogue, slot):
    """Where the fake matcher found its record: a whole label, words inside one ("in A"), or nowhere."""
    label = (item["labels"] or [""])[0]
    place = {"A": 3, "in A": 1}.get(label)
    return [((place, 1, 1), "model-a", label)] if place else []


def fake_ranked(item, catalogue):
    label = (item["labels"] or [""])[0]
    system = "model-a" if label in ("A", "in A") or label.startswith("far A") else None
    return {"system": system, "benchmark": None, "dataset": "ds" if label else None}


@pytest.fixture
def linked(ctx, monkeypatch):
    monkeypatch.setitem(legacy.module("link_match").MATCHERS, "ranked", fake_ranked)
    monkeypatch.setattr(legacy.module("link_match"), "candidates", fake_candidates)
    monkeypatch.setattr(legacy.module("link_match"), "system_label", lambda item, cat, entity: item["labels"][0])
    ctx.settings["catalogue"] = Cat
    ctx.settings["writer_rules"] = lambda work, extraction, cat: {}
    ctx.settings["results"] = lambda preds, title, session: {}  # every table holds results
    return ctx


EXTRACTION = Extraction(
    work_id="doi:10.1/x",
    extractor_version="v",
    records=[
        {"pred_id": "a", "kind": "table", "value": "0.9", "labels": ["A", "AUROC"], "table_ref": "T1"},
        {"pred_id": "b", "kind": "text", "value": "0.8", "system": "B", "labels": [], "context": "B got 0.8"},
    ],
)


def test_link_decides_each_value_against_the_store(linked):
    stage = link.LinkStage()
    out = stage.run(make_work(), {"extract": EXTRACTION}, linked)
    assert out.paper == "paper-x" and out.matcher == "ranked"
    assert [(d.pred_id, d.labels, d.system) for d in out.decisions] == [
        ("a", ["A", "AUROC"], "model-a"),
        ("b", ["B"], None),
    ]
    linked.settings["benchmark_items"] = lambda: {}
    ev = stage.evaluate(make_work(), out, {}, linked)
    assert ev.metrics["system_linked"] == 0.5 and ev.metrics["dataset_linked"] == 1.0 and ev.status == "measured"
    assert len(stage.version()) == 12


GROUPED = b"caller\tset\tF1\nA\tone\t0.9\n\ttwo\t0.8\n"


def test_link_adds_the_labels_and_caption_the_store_prints_around_a_value(linked, monkeypatch):
    sha = hashlib.sha256(GROUPED).hexdigest()
    structured = stored((sha, GROUPED))
    at = {c.text: c.address for c in structured["structure"].document.tables[0].cells}
    values = [
        {"pred_id": "a", "kind": "table", "value": "0.8", "labels": ["two", "F1"], "printed_at": at["0.8"]},
        {"pred_id": "b", "kind": "table", "value": "0.9", "labels": ["A", "one", "F1"], "printed_at": at["0.9"]},
        {"pred_id": "c", "kind": "table", "value": "0.7", "labels": ["x"], "caption": "Table 9"},
        {
            "pred_id": "d",
            "kind": "text",
            "value": "0.8",
            "labels": [],
            "printed_at": {**at["0.8"].model_dump(), "value": "cell=9,9"},
        },
    ]
    inputs = {"extract": Extraction(work_id="doi:10.1/x", extractor_version="v", records=values), **structured}
    stage = link.LinkStage()
    plain, before = stage.run(make_work(), inputs, linked), stage.version()
    assert (
        plain.context == "extractor"
        and plain.decisions[0].labels == ["two", "F1"]
        and plain.decisions[0].system is None
    )
    monkeypatch.setenv("PIPELINE_LINK_CONTEXT", "store")
    out = stage.run(make_work(), inputs, linked)
    assert [d.labels for d in out.decisions] == [["two", "F1", "A"], ["A", "one", "F1"], ["x"], []]
    assert (out.context, out.values_with_store_labels, stage.version() != before) == ("store", 1, True)
    seen = []
    monkeypatch.setitem(legacy.module("link_match").MATCHERS, "ranked", lambda item, cat: seen.append(item) or {})
    stage.run(make_work(), inputs, linked)
    assert [i["caption"] for i in seen] == [sha[:12], sha[:12], "Table 9", ""]
    assert stage.evaluate(make_work(), out, {}, linked).metrics["values_with_store_labels"] == 1
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "model")
    monkeypatch.setattr(legacy.module("link_model"), "voters", lambda: ["m"])
    assert stage.settings() == {"matcher": "model", "voters": ["m"], "context": "store"}
    monkeypatch.setenv("PIPELINE_LINK_CONTEXT", "paper")
    with pytest.raises(ValueError, match="PIPELINE_LINK_CONTEXT must be"):
        stage.settings()


def test_link_scores_the_matcher_on_the_papers_benchmark_items(linked):
    items = [
        {
            "id": "L1",
            "paper": "paper-x",
            "set": "dev",
            "labels": ["A"],
            "locator": "",
            "paper_title": "",
            "truth": {"system": "model-a", "benchmark": None, "dataset": None},
            "status": {"system": "existing", "benchmark": "none", "dataset": "none"},
        }
    ]
    linked.settings["benchmark_items"] = lambda: {"paper-x": items}
    out = link.LinkStage().run(make_work(), {"extract": EXTRACTION}, linked)
    ev = link.LinkStage().evaluate(make_work(), out, {}, linked)
    assert ev.metrics["key_system_found"] == 1.0 and ev.metrics["key_items"] == 1 and "dev" in ev.notes[0]


def test_link_helpers():
    assert link.store_paper(make_work(roles=("supplement",)), Cat()) == "doi:10.1/x"
    assert link.labels_of({"system": "S", "labels": ["", "x"]}) == ["S", "x"]
    assert (
        link.LinkStage()
        .evaluate(
            make_work(),
            Links(work_id="w", paper="p", matcher="m", decisions=[]),
            {},
            Context(workdir=None, settings={"benchmark_items": lambda: {}}),
        )
        .metrics["system_linked"]
        is None
    )


# ------------------------------------------------------------------------------------------- records


def writer_module(records_out):
    def build(
        doc, source_id, title, cat, matcher, vocab, captions, decide=None, reuse=None, systems=None, metrics=None
    ):
        assert source_id == "src-x" and title == "Title" and vocab == "V"
        assert metrics is None or metrics([{"id": "h"}]) == {"h": ("model", "V", {"src-x": "Title"})}
        assert systems([{"name": "B"}], title) == {"B": "model"}
        return {
            "records": records_out,
            "entity_requests": [{"name": "B"}],
            "metric_requests": [],
            "counts": {"system_linked": 1},
        }

    return types.SimpleNamespace(build=build, Vocab=lambda: "V")


GOOD = [
    {
        "id": "ev1",
        "kind": "evaluation",
        "name": "e",
        "status": "needs_review",
        "links": [{"relation": "system", "target_id": "src-x"}],
    },
    {
        "id": "r1",
        "kind": "result",
        "name": "r",
        "status": "needs_review",
        "links": [{"relation": "evaluation", "target_id": "ev1"}],
    },
]


def test_records_writes_a_batch_and_its_eval_passes(linked, monkeypatch):
    monkeypatch.setattr(legacy, "exists", lambda rel: True)
    linked.settings["writer"] = lambda: writer_module(GOOD)
    session = types.SimpleNamespace(spent=0.25)
    linked.settings["session"] = lambda cap: session
    linked.settings["systems"] = lambda candidates, title, asked: {
        c["name"]: "model" for c in candidates if asked is session
    }
    linked.settings["metrics"] = lambda headings, matcher, vocab, asked, titles: {
        h["id"]: (matcher, vocab, titles) for h in headings
    }
    stage = records.RecordsStage()
    assert stage.ready() is None and len(stage.code_files()) == 10
    out = stage.run(make_work(), {"extract": EXTRACTION}, linked)
    assert isinstance(out, RecordBatch) and len(out.records) == 2 and linked.budget.spent_usd == 0.25

    # a paper the store has never cited brings its own source record, which its records then cite
    seen: list[tuple] = []

    def build(doc, source_id, title, *args, **kwargs):
        seen.append((source_id, title))
        return {"records": GOOD, "entity_requests": [], "metric_requests": [], "counts": {}}

    linked.settings["writer"] = lambda: types.SimpleNamespace(build=build, Vocab=lambda: "V")
    for work_id, known in (
        ("doi:10.1/new", {"url": "https://doi.org/10.1/new", "doi": "10.1/new"}),
        ("arxiv:2501.00001", {"url": "https://arxiv.org/abs/2501.00001"}),
        ("isbn:1", {}),
    ):
        fresh = make_work(work_id)
        fresh.title = "A new paper" if known else ""
        for f in fresh.files:
            f.source_ids = []
        batch = stage.run(fresh, {"extract": EXTRACTION}, linked)
        source = batch.records[0]
        assert source.kind == "source" and source.status == "needs_review" and len(batch.records) == 3
        assert source.id.startswith("intake-") and seen[-1] == (source.id, "A new paper" if known else work_id)
        assert {k: source.attributes[k] for k in known} == known and source.attributes["source_locator"] == work_id
        assert source.attributes["artifact_sha256"] == fresh.files[0].sha256
        assert ("url" in source.attributes["missing_metadata"]) is (not known)
    # a table judged to hold no benchmark results is left out before the writer, and said in the fates
    kept: list[list[str]] = []

    def build_seen(doc, *args, **kwargs):
        kept.append([r["pred_id"] for r in doc["records"]])
        return {"records": GOOD, "entity_requests": [], "metric_requests": [], "counts": {"written": 1}, "fates": []}

    linked.settings["writer"] = lambda: types.SimpleNamespace(build=build_seen, Vocab=lambda: "V")
    linked.settings["results"] = lambda preds, title, asked: {("", "T1"): "sample counts"} if asked is session else {}
    batch = stage.run(make_work(), {"extract": EXTRACTION}, linked)
    assert kept == [["b"]] and batch.counts == {"written": 1, "not_a_result": 1}
    assert batch.fates == [{"pred_id": "a", "fate": "not_a_result", "holds": "sample counts"}]
    monkeypatch.setenv("PIPELINE_RESULTS_GATE", "off")
    assert stage.settings()["results_gate"] == "off" and not records.gated()
    assert stage.run(make_work(), {"extract": EXTRACTION}, linked).counts["not_a_result"] == 0 and kept[-1] == [
        "a",
        "b",
    ]
    monkeypatch.delenv("PIPELINE_RESULTS_GATE")
    assert (
        "results_gate" not in stage.settings()
        and records.gated({})
        and not records.gated({"PIPELINE_RESULTS_GATE": "0"})
    )
    linked.settings["results"] = lambda preds, title, session: {}
    bare = make_work("doi:10.1/bare", roles=("supplement",))
    assert "artifact_sha256" not in records.new_source(bare)["attributes"]
    assert records.new_source(make_work("acl:D18-1523"))["attributes"]["url"] == "https://aclanthology.org/D18-1523/"
    assert (
        records.new_source(make_work("pmlr:v119/chen20j"))["attributes"]["url"]
        == "https://proceedings.mlr.press/v119/chen20j.html"
    )
    linked.settings["writer"] = lambda: writer_module(GOOD)
    llm = legacy.module("llm")

    def over(candidates, title, asked):
        raise llm.BudgetExceeded("the cap is spent")

    linked.settings["systems"] = over
    with pytest.raises(Stop):
        stage.run(make_work(), {"extract": EXTRACTION}, linked)

    # The account's own spend limit stops the run too; any other error is the paper's.
    def refused(candidates, title, asked):
        raise RuntimeError("400 You have reached your specified API usage limits.")

    linked.settings["systems"] = refused
    with pytest.raises(Stop, match="no credit left"):
        stage.run(make_work(), {"extract": EXTRACTION}, linked)

    def broken(candidates, title, asked):
        raise RuntimeError("something else")

    linked.settings["systems"] = broken
    with pytest.raises(RuntimeError, match="something else"):
        stage.run(make_work(), {"extract": EXTRACTION}, linked)
    ev = stage.evaluate(make_work(), out, {"extract": EXTRACTION}, linked)
    assert ev.status == "pass" and ev.metrics["kept_share"] == 0.5 and ev.metrics["entity_requests"] == 1


def test_records_asks_the_merged_metric_step_when_no_other_is_set(linked, monkeypatch):
    asked = []

    def build(extraction, *args, metrics=None, **kwargs):
        asked.append(metrics([{"id": "h1"}]))
        return {"records": [], "entity_requests": [], "metric_requests": [], "counts": {}}

    def decide(headings, matcher, vocab, session, titles):
        return {h["id"]: matcher for h in headings}

    monkeypatch.setattr(legacy.module("link_metric"), "decide", decide)
    linked.settings["writer"] = lambda: types.SimpleNamespace(build=build, Vocab=lambda: None)
    linked.settings["session"] = lambda cap: types.SimpleNamespace(spent=0.0)
    records.RecordsStage().run(make_work(), {"extract": EXTRACTION}, linked)
    assert asked == [{"h1": "model"}]


def test_records_names_metrics_with_the_agent_when_chosen(linked, monkeypatch):
    from kb.pipeline.agent import harness, step

    monkeypatch.setattr(legacy, "exists", lambda rel: True)
    monkeypatch.setenv(read.ENV, "off")  # the table reading follows the metric agent unless it is switched off
    stage = records.RecordsStage()
    assert stage.settings() == {"directions": "on"}
    monkeypatch.setenv(records.DIRECTIONS, "0")  # the direction step has its own test
    plain = stage.version()
    assert stage.settings() == {}
    monkeypatch.setenv(step.ENV, "openrouter:deepseek/deepseek-v4.1-flash")
    with_code = {"metric_agent": "openrouter:deepseek/deepseek-v4.1-flash", "metric_repositories": "github"}
    assert stage.settings() == with_code  # the agent reads the paper's repositories unless that is switched off
    monkeypatch.setenv(step.REPOS, "0")
    assert stage.settings() == {"metric_agent": "openrouter:deepseek/deepseek-v4.1-flash"}
    monkeypatch.delenv(step.REPOS)
    assert stage.version() != plain and len(stage.code_files()) == 9 + len(step.CODE)
    session = types.SimpleNamespace(spent=0.25)
    runner = types.SimpleNamespace(spent=0.5)
    made = {}

    def make_runner(provider, model, cache, cap):
        made.update(provider=provider, model=model, cap=cap)
        return runner

    linked.settings.update(session=lambda cap: session, agent_runner=make_runner, read_object=lambda sha: None)
    linked.settings["systems"] = lambda candidates, title, asked: {c["name"]: "model" for c in candidates}
    linked.settings["metrics"] = lambda *a: pytest.fail("the one-call step is not asked")
    monkeypatch.setattr(
        step,
        "metrics",
        lambda work, read, r, vocab, titles, doc, get, tables: (
            lambda headings: (
                handed.append(doc)
                or read_tables.append(tables)
                or got.append(get)
                or {h["id"]: ("model", vocab, titles) for h in headings}
            )
        ),
    )
    handed: list = []
    read_tables: list = []
    got: list = []
    linked.settings["github_get"] = "github"
    linked.settings["writer"] = lambda: writer_module(GOOD)
    out = stage.run(make_work(), {"extract": EXTRACTION}, linked)
    assert len(out.records) == 2 and linked.budget.spent_usd == 0.75
    assert made["provider"] == "openrouter" and made["model"] == "deepseek/deepseek-v4.1-flash"
    assert set(handed) == {None} and stage.needs == ("extract", "link", "structure", "read", "cast")
    assert set(got) == {"github"}  # the agent is handed the way to read the paper's repositories
    monkeypatch.setenv(step.REPOS, "0")
    stage.run(make_work(), {"extract": EXTRACTION}, linked)
    assert got[-1] is None
    monkeypatch.delenv(step.REPOS)
    # the store toolset: the stage needs the structure stage and hands its document to the agent
    monkeypatch.setenv(step.TOOLSET, "store")
    assert (
        stage.needs == ("extract", "link", "structure", "read", "cast")
        and stage.settings()["metric_toolset"] == "store"
    )
    document = Document(work_id="w", parser={"name": "p", "version": "1"}, files=[])
    structured = Structured(document=document, table_reader="", cost_usd=0.0)
    stage.run(make_work(), {"extract": EXTRACTION, "structure": structured}, linked)
    assert handed[-1] == document and read_tables[-1] is None
    monkeypatch.delenv(step.TOOLSET)
    # the workspace toolset gets the same document for the tables a reader proposed from a PDF
    stage.run(make_work(), {"extract": EXTRACTION, "structure": structured}, linked)
    assert handed[-1] is None and read_tables[-1] == document and read_tables[0] is None

    def capped(work, read, r, vocab, titles, doc, get, tables):
        def name(headings):
            raise harness.BudgetExceeded("cap")

        return name

    monkeypatch.setattr(step, "metrics", capped)
    with pytest.raises(Stop):
        stage.run(make_work(), {"extract": EXTRACTION}, linked)


def test_records_eval_fails_on_dangling_links_and_wrong_status(linked):
    bad = RecordBatch(
        work_id="w",
        records=[
            {
                "id": "r1",
                "kind": "result",
                "name": "r",
                "status": "published",
                "links": [{"relation": "evaluation", "target_id": "gone"}],
            },
            {"id": "r2", "kind": "result", "name": "r", "status": "needs_review"},
        ],
    )
    ev = records.RecordsStage().evaluate(
        make_work(), bad, {"extract": Extraction(work_id="w", extractor_version="v", records=[])}, linked
    )
    assert ev.status == "fail" and ev.metrics["dangling_links"] == 1 and ev.metrics["kept_share"] is None
    assert ev.metrics["results_without_evaluation"] == 1 and ev.metrics["not_needs_review"] == 1


def test_records_eval_fails_when_a_value_loses_its_address(linked):
    place = {"file": "a" * 64, "member": None, "kind": "csv-cell", "value": "cell=2,3", "exact": "0.9"}
    doc = Extraction(
        work_id="w",
        extractor_version="v",
        records=[
            {"pred_id": "p1", "kind": "table", "value": "0.9", "printed_at": place},
            {"pred_id": "p2", "kind": "figure", "value": "0.8"},
        ],
    )

    def score(*addresses):
        rows = [
            {
                "id": f"r{n}",
                "kind": "result",
                "name": "r",
                "status": "needs_review",
                "links": [{"relation": "evaluation", "target_id": "src-x"}],
                "attributes": {"extraction_id": f"p{n}", "locator": {"file": "t.csv", **at}},
            }
            for n, at in enumerate(addresses, 1)
        ]
        return records.RecordsStage().evaluate(
            make_work(), RecordBatch(work_id="w", records=rows), {"extract": doc}, linked
        )

    kept = score({"address": place}, {})
    assert kept.metrics["with_address"] == 1 and kept.metrics["wrong_address"] == 0 and kept.status == "pass"
    for wrong in (
        score({}, {}),
        score({"address": {**place, "value": "cell=2,4"}}, {}),
        score({"address": place}, {"address": place}),
    ):
        assert wrong.status == "fail" and wrong.notes == ["wrong_address: 1"]


def test_records_is_a_stub_until_the_writer_is_merged(monkeypatch, linked):
    monkeypatch.setattr(legacy, "exists", lambda rel: False)
    assert "PR 688" in records.RecordsStage().ready() and records.RecordsStage().code_files() == []
    unsourced = make_work()
    unsourced.files[0].source_ids = []
    assert records.source_of(unsourced) is None and records.source_of(make_work()) == "src-x"
    late = make_work(roles=("article-pdf", "landing-page"))
    late.files[0].source_ids = []
    late.files[1].source_ids = ["src-b", "src-a"]
    assert records.source_of(late) == "src-a"


# ------------------------------------------------------------------------------------------- compare


def test_compare_is_a_stub_until_the_check_is_merged(monkeypatch):
    monkeypatch.setattr(legacy, "exists", lambda rel: False)
    assert "PR 687" in compare.CompareStage().ready() and compare.CompareStage().code_files() == []


def test_compare_runs_the_check_and_fails_on_lost_pinned_results(ctx, monkeypatch):
    monkeypatch.setattr(legacy, "exists", lambda rel: True)
    seen = {}

    def compare_paper(work_id, records, old=None, pins=None):
        seen.update(work_id=work_id, ids=[r["id"] for r in records], old=old, pins=pins)
        return {
            "work_id": work_id,
            "pinned": {"reproduced": 3, "changed": 1, "missing": 0},
            "comparison_ready": 0.5,
            "results": 2,
            "lacking": {"origin": 1, "unit": 0},
        }

    ctx.settings.update(
        current=lambda: ("OLD", {"e1"}), check=lambda: types.SimpleNamespace(compare_paper=compare_paper)
    )
    stage = compare.CompareStage()
    assert stage.ready() is None and len(stage.code_files()) == 2
    batch = RecordBatch(work_id="doi:10.1/x", records=GOOD)
    out = stage.run(make_work(), {"records": batch}, ctx)
    assert seen == {"work_id": "doi:10.1/x", "ids": ["ev1", "r1"], "old": "OLD", "pins": {"e1"}}
    ev = stage.evaluate(make_work(), out, {}, ctx)
    assert (
        ev.status == "fail" and ev.metrics["pinned_reproduced_share"] == 0.75 and ev.metrics["comparison_ready"] == 0.5
    )
    assert ev.notes == ["1 pinned results changed or missing", "1 results lack origin"]
    none = out.model_copy(update={"pinned": {"reproduced": 0, "changed": 0, "missing": 0}})
    ev = stage.evaluate(make_work(), none, {}, ctx)
    assert ev.status == "pass" and ev.metrics["pinned_reproduced_share"] is None


# ---------------------------------------------------------------------------------------------- order


def test_stage_order_and_aliases():
    order = stages.default()
    assert [s.name for s in order] == [
        "archive",
        "structure",
        "mentions",
        "extract",
        "read",
        "cast",
        "link",
        "records",
        "compare",
    ]
    assert stages.resolve("intake", order) == 3 and stages.resolve("compare", order) == 8
    with pytest.raises(ValueError, match="no stage named"):
        stages.resolve("nope", order)
    assert all(s.output is not None for s in order) and Archived


def test_legacy_loader(tmp_path, monkeypatch):
    assert legacy.file("extractor/run.py", "kb_extractor_run") is legacy.file("extractor/run.py", "kb_extractor_run")
    with pytest.raises(ModuleNotFoundError):
        legacy.file("nope/none.py", "kb_none")
    assert legacy.exists("extractor/run.py") and not legacy.exists("nope.py")
    monkeypatch.setattr(legacy, "KB", tmp_path)
    (tmp_path / "broken.py").write_text("def broken(:\n")
    with pytest.raises(SyntaxError):
        legacy.file("broken.py", "kb_broken")
    assert "kb_broken" not in __import__("sys").modules


def test_compare_counts_moved_pinned_results_as_kept_and_carries_the_repin(ctx, monkeypatch):
    monkeypatch.setattr(legacy, "exists", lambda rel: True)

    def compare_paper(work_id, records, old=None, pins=None):
        return {
            "work_id": work_id,
            "pinned": {"reproduced": 1, "moved": 2, "changed": 0, "missing": 1},
            "comparison_ready": 1.0,
            "results": 2,
            "lacking": {},
            "repin": {"e-old": "e-new"},
        }

    ctx.settings.update(
        current=lambda: ("OLD", set()), check=lambda: types.SimpleNamespace(compare_paper=compare_paper)
    )
    stage = compare.CompareStage()
    out = stage.run(make_work(), {"records": RecordBatch(work_id="doi:10.1/x", records=GOOD)}, ctx)
    assert out.repin == {"e-old": "e-new"}
    ev = stage.evaluate(make_work(), out, {}, ctx)
    assert ev.status == "fail" and ev.notes == ["1 pinned results changed or missing"]
    assert ev.metrics["pinned_kept_share"] == 0.75 and ev.metrics["pinned_moved"] == 2
    assert ev.metrics["repinned_evaluations"] == 1


# ------------------------------------------------------------------------------- link, model matcher


def test_link_asks_the_model_matcher_when_set_and_charges_the_run(linked, monkeypatch):
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "model")
    session = types.SimpleNamespace(spent=0.5)
    linked.settings["session"] = lambda cap: session
    seen = {}

    def match_paper(items, cat, records, asked):
        seen["items"] = items
        assert asked is session and records is cat.store.records
        return {i["id"]: {"system": "model-b", "benchmark": None, "dataset": None} for i in items}

    monkeypatch.setattr(legacy.module("link_model"), "match_paper", match_paper)
    stage = link.LinkStage()
    extraction = Extraction(
        work_id="doi:10.1/x",
        extractor_version="v",
        records=[{"pred_id": "a", "kind": "table", "value": "1", "labels": ["HS"], "caption": "HS: tool B"}],
    )
    out = stage.run(make_work(), {"extract": extraction}, linked)
    assert out.matcher == "model" and out.decisions[0].system == "model-b" and linked.budget.spent_usd == 0.5
    assert seen["items"][0]["caption"] == "HS: tool B" and seen["items"][0]["id"] == "a"
    assert len(stage.code_files()) == 10
    with_model = stage.version()
    monkeypatch.setenv("PIPELINE_LINK_VOTERS", "claude-opus-5-5,claude-sonnet-5-5,claude-haiku-5-5")
    assert stage.settings()["voters"] == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    assert stage.version() != with_model  # a vote of models is stored apart from one model's answers
    monkeypatch.delenv("PIPELINE_LINK_VOTERS")
    monkeypatch.delenv("PIPELINE_LINK_MATCHER")
    assert stage.version() != with_model  # the two matchers' outputs are stored apart
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "model")
    # The key is scored with the free matcher.
    items = [
        {
            "id": "L1",
            "paper": "paper-x",
            "set": "dev",
            "labels": ["A"],
            "locator": "",
            "paper_title": "",
            "truth": {"system": "model-a", "benchmark": None, "dataset": None},
            "status": {"system": "existing", "benchmark": "none", "dataset": "none"},
        }
    ]
    linked.settings["benchmark_items"] = lambda: {"paper-x": items}
    assert stage.evaluate(make_work(), out, {}, linked).metrics["key_system_found"] == 1.0
    # No values, no question; the cap stops the run and what was spent is still charged.
    empty = Extraction(work_id="doi:10.1/x", extractor_version="v", records=[])
    assert stage.run(make_work(), {"extract": empty}, linked).decisions == []
    llm = legacy.module("llm")

    def over(items, cat, records, asked):
        raise llm.BudgetExceeded("the cap is spent")

    monkeypatch.setattr(legacy.module("link_model"), "match_paper", over)
    with pytest.raises(Stop):
        stage.run(make_work(), {"extract": extraction}, linked)
    assert linked.budget.spent_usd == 1.0

    # The account's own spend limit stops the run too; any other error is the paper's.
    def refused(items, cat, records, asked):
        raise RuntimeError("400 You have reached your specified API usage limits.")

    monkeypatch.setattr(legacy.module("link_model"), "match_paper", refused)
    with pytest.raises(Stop, match="no credit left"):
        stage.run(make_work(), {"extract": extraction}, linked)

    def broken(items, cat, records, asked):
        raise RuntimeError("something else")

    monkeypatch.setattr(legacy.module("link_model"), "match_paper", broken)
    with pytest.raises(RuntimeError, match="something else"):
        stage.run(make_work(), {"extract": extraction}, linked)
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "guess")
    with pytest.raises(ValueError):
        stage.settings()


def test_the_writer_takes_the_link_stages_system_when_the_model_chose_it():
    def ranked(mention, cat):
        return {"system": "r", "benchmark": "b", "dataset": None}

    assert records.matcher_from(None, ranked) is ranked
    assert records.matcher_from(Links(work_id="w", paper="p", matcher="ranked", decisions=[]), ranked) is ranked
    links = Links(work_id="w", paper="p", matcher="model", decisions=[{"pred_id": "a", "labels": [], "system": None}])
    matcher = records.matcher_from(links, ranked)
    assert matcher({"id": "a"}, None) == {"system": None, "benchmark": "b", "dataset": None}
    assert matcher({"id": "z"}, None)["system"] == "r"
    decisions = [
        {"pred_id": "a", "labels": [], "system": None, "named": "ichorCNA", "quote": "ichorCNA estimates TF"},
        {"pred_id": "b", "labels": [], "system": "model-b", "named": "ToolB"},
    ]
    matcher = records.matcher_from(Links(work_id="w", paper="p", matcher="resolve", decisions=decisions), ranked)
    assert matcher({"id": "a"}, None)["system_name"] == "ichorCNA" and "system_name" not in matcher({"id": "b"}, None)
    assert matcher({"id": "a"}, None)["system_quote"] == "ichorCNA estimates TF"


def test_a_word_inside_a_label_does_not_overrule_the_link_stages_data():
    def ranked(mention, cat):
        return {"system": "r", "benchmark": "b-free", "dataset": "d-free"}

    def candidates(mention, cat, slot):
        place = mention["places"][slot]
        return (
            [((place, 1, 0), {"benchmark": "b-free", "dataset": "d-free"}[slot], "label")] if place is not None else []
        )

    decisions = [
        {"pred_id": "a", "labels": [], "system": "s", "benchmark": "b-link", "dataset": None},
        {"pred_id": "b", "labels": [], "system": "s", "benchmark": "b-free", "dataset": "d-link"},
    ]
    links = Links(work_id="w", paper="p", matcher="resolve", decisions=decisions)
    matcher = records.matcher_from(links, ranked, candidates)
    weak = {"benchmark": 1, "dataset": 0}
    assert matcher({"id": "a", "places": weak}, None) == {"system": "s", "benchmark": "b-link", "dataset": None}
    assert matcher({"id": "b", "places": weak}, None) == {"system": "s", "benchmark": "b-free", "dataset": "d-link"}
    sure = {"benchmark": 2, "dataset": 3}
    assert matcher({"id": "a", "places": sure}, None) == {"system": "s", "benchmark": "b-free", "dataset": "d-free"}
    gone = {"benchmark": None, "dataset": None}  # the free matcher no longer lists what it returned
    assert matcher({"id": "a", "places": gone}, None)["dataset"] is None
    assert matcher({"id": "z", "places": weak}, None)["dataset"] == "d-free"  # no decision: the free match stands
    assert records.matcher_from(links, ranked)({"id": "a"}, None)["dataset"] == "d-free"


def test_link_eval_reports_the_writers_rules_on_a_gold_paper(linked):
    seen = {}

    def rules(work, extraction, cat):
        seen["args"] = (work.work_id, extraction.extractor_version, cat)
        return {"writer_system_named": 0.5, "notes": ['writer system x3: "BLASSO" written split 4']}

    linked.settings["writer_rules"] = rules
    linked.settings["benchmark_items"] = lambda: {}
    stage = link.LinkStage()
    out = stage.run(make_work(), {"extract": EXTRACTION}, linked)
    ev = stage.evaluate(make_work(), out, {"extract": EXTRACTION}, linked)
    assert ev.metrics["writer_system_named"] == 0.5 and seen["args"][:2] == ("doi:10.1/x", "v")
    assert ev.notes[0] == 'writer system x3: "BLASSO" written split 4' and "notes" not in ev.metrics
    assert "writer_system_named" not in stage.evaluate(make_work(), out, {}, linked).metrics

    def broken(work, extraction, cat):
        raise KeyError("gold.jsonl")

    linked.settings["writer_rules"] = broken
    ev = stage.evaluate(make_work(), out, {"extract": EXTRACTION}, linked)
    assert ev.notes[0].startswith("writer rules not scored: KeyError")


def test_writer_rules_list_the_commonest_wrong_answers_first():
    from kb.pipeline import writer_rules

    miss = {
        "what": "metric",
        "printed": "Frac. hits (%)",
        "written": "proportion",
        "gold": "recall",
        "labels": ["GLM-5.1", "Frac. hits (%)"],
    }
    other = {"what": "system", "printed": "BLASSO", "written": "", "gold": "BLASSO"}
    assert writer_rules.commonest([miss, other, miss], kept=5) == [
        'writer metric x2: "Frac. hits (%)" written proportion, gold recall; labels GLM-5.1 | Frac. hits (%)',
        'writer system x1: "BLASSO" written (none)',
    ]
    assert len(writer_rules.commonest([other] * 3 + [miss], kept=1)) == 1


def test_out_of_credit_reads_both_providers():
    from kb.pipeline.stage import Budget, out_of_credit

    assert out_of_credit(RuntimeError("OpenRouter: {'code': 402, 'message': 'Insufficient credits'}"))
    assert out_of_credit(RuntimeError("HTTP Error 402: Payment Required"))
    assert out_of_credit(RuntimeError("You've hit your weekly limit · out of usage credits"))
    assert not out_of_credit(RuntimeError("HTTP Error 429: Too Many Requests"))
    b = Budget(cap_usd=0.0)
    assert b.take(0.0) == 0.0
    assert b.take(0.1) is None


def test_compare_stage_of_work_and_records_deterministic_mode(monkeypatch):
    from kb.pipeline.contracts import Work
    from kb.pipeline.stages.compare import CompareStage
    from kb.pipeline.stages.records import RecordsStage

    w = Work(work_id="doi:10.1/a", kind="paper", files=[])
    assert CompareStage().of_work(w)["work_id"] == "doi:10.1/a"
    monkeypatch.setenv("PIPELINE_RECORDS_MODELS", "off")
    monkeypatch.setenv("PIPELINE_RECORDS_MODEL", "deepseek/deepseek-v4.1-flash")
    monkeypatch.setenv("PIPELINE_METRIC_MODEL", "deepseek/deepseek-v4.1-flash")
    s = RecordsStage().settings()
    assert s["records_models"] == "off"
    assert s["records_model"] == "deepseek/deepseek-v4.1-flash"
    assert s["metric_model"] == "deepseek/deepseek-v4.1-flash"


def test_extract_stage_stops_on_out_of_credit(ctx, monkeypatch):
    from kb.pipeline import stage as stage_mod
    from kb.pipeline.contracts import Work
    from kb.pipeline.stages.extract import ExtractStage

    class FakeEx:
        sources = type("S", (), {"release_object": lambda *a: b""})()
        repo = type("R", (), {"github_get": lambda *a: None})()

        def extract(self, *a, **k):
            raise RuntimeError("OpenRouter: Insufficient credits")

    monkeypatch.setattr("kb.pipeline.stages.extract.extractor", lambda: FakeEx())
    with pytest.raises(stage_mod.Stop, match="no credit left"):
        ExtractStage().run(Work(work_id="doi:10.1/a", kind="paper", files=[]), {}, ctx)

    class BoomEx(FakeEx):
        def extract(self, *a, **k):
            raise RuntimeError("unexpected failure")

    monkeypatch.setattr("kb.pipeline.stages.extract.extractor", lambda: BoomEx())
    with pytest.raises(RuntimeError, match="unexpected failure"):
        ExtractStage().run(Work(work_id="doi:10.1/a", kind="paper", files=[]), {}, ctx)


def test_records_stage_passes_records_model_to_results_gate(linked, monkeypatch):
    from kb.pipeline.stages.records import RecordsStage

    monkeypatch.delenv("PIPELINE_RESULTS_GATE", raising=False)
    monkeypatch.setenv("PIPELINE_RECORDS_MODEL", "deepseek/deepseek-v4.1-flash")
    seen_models: list[str | None] = []
    gate = legacy.file("intake/results.py", "kb_intake_results")
    monkeypatch.setattr(gate, "judge", lambda preds, title, s, model=None: seen_models.append(model) or {})
    linked.settings.pop("results", None)
    linked.settings["writer"] = lambda: types.SimpleNamespace(
        build=lambda *a, **k: {
            "records": GOOD,
            "entity_requests": [],
            "metric_requests": [],
            "counts": {"written": 1},
            "fates": [],
        },
        Vocab=lambda: "V",
    )
    RecordsStage().run(make_work(), {"extract": EXTRACTION}, linked)
    assert seen_models == ["deepseek/deepseek-v4.1-flash"]


# ----------------------------------------------------------------------------- link, two-step linker

NAMED = (
    b"<article><body><sec><title>Results</title><p>Table 1 compares the callers; HS is the high sensitivity mode of "
    b"ToolB and was run with default settings.</p>"
    b'<table-wrap id="t1"><label>Table 1</label><caption><p>Accuracy of callers.</p></caption>'
    b"<table><thead><tr><th>caller</th><th>F1</th></tr></thead>"
    b"<tbody><tr><td>HS</td><td>0.9</td></tr><tr><td>ToolA</td><td>0.8</td></tr><tr><td>HS</td><td>0.7</td></tr>"
    b"</tbody></table></table-wrap></sec></body></article>"
)


def test_the_two_step_linker_names_each_system_from_the_store_then_matches_the_names(linked, monkeypatch):
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "resolve")
    sha = hashlib.sha256(NAMED).hexdigest()
    structured = stored((sha, NAMED))
    at = {c.text: c.address for c in structured["structure"].document.tables[0].cells}
    values = [
        {"pred_id": "a", "kind": "table", "value": "0.9", "labels": ["HS", "F1"], "printed_at": at["0.9"]},
        {"pred_id": "b", "kind": "table", "value": "0.8", "labels": ["ToolA", "F1"], "printed_at": at["0.8"]},
        {"pred_id": "c", "kind": "table", "value": "0.7", "labels": ["HS", "F1"], "printed_at": at["0.7"]},
        {"pred_id": "d", "kind": "text", "value": "0.6", "system": "ToolC", "labels": [], "context": "ToolC got 0.6"},
        {"pred_id": "f", "kind": "table", "value": "3", "labels": ["X"], "table_ref": "Table 7", "caption": "Seven."},
        {"pred_id": "e", "kind": "text", "value": "0.5", "labels": []},
        {"pred_id": "g", "kind": "table", "value": "0.4", "labels": ["A", "Kept"], "table_ref": "Table 8"},
        # linked by words inside a label, or from nowhere in the labels: the model is asked about these too
        {"pred_id": "h", "kind": "table", "value": "1", "labels": ["in A"], "table_ref": "Table 9"},
        {"pred_id": "i", "kind": "table", "value": "2", "labels": ["far A1"], "table_ref": "Table 9"},
        {"pred_id": "j", "kind": "table", "value": "3", "labels": ["far A2"], "table_ref": "Table 9"},
        {"pred_id": "k", "kind": "table", "value": "4", "labels": ["in A"], "table_ref": "Table 10"},
    ]
    inputs = {"extract": Extraction(work_id="doi:10.1/x", extractor_version="v", records=values), **structured}
    found = {"toolb": [("model-b", "", "")], "toola": [], "toolc": [("model-b", "", "")]}
    found.update({"model a large": [], "other": []})
    monkeypatch.setattr(
        legacy.module("link_model"),
        "offered",
        lambda items, cat: {i["id"]: found[i["labels"][0].lower()] for i in items},
    )

    def catalogue():
        cat = Cat()
        cat.store.records["model-b"] = {"name": "ToolB", "description": "a caller"}
        cat.store.records["model-a"] = {"name": "Model A"}
        return cat

    linked.settings["catalogue"] = catalogue
    asked = []

    class Session:
        spent = 0.25

        def ask(self, model, prompt, content, schema, repeat, effort, max_tokens):
            text = content[0]["text"]
            asked.append((model, prompt, text))
            if prompt == resolve.probe.MATCH_PROMPT:
                answers = [
                    {"question": 1, "choice": "c1", "why": "same"},
                    {"question": 2, "choice": "new", "why": "absent"},
                    {"question": 3, "choice": "c7", "why": "no such candidate"},
                    {"question": 9, "choice": "c1", "why": "no such question"},
                ]
            elif "Table 1" in text:
                answers = [
                    {"question": 1, "system": "", "change": "", "quote": ""},  # F1: a metric, no system
                    {"question": 2, "system": "ToolB", "change": "high sensitivity", "quote": "HS is the high"},
                    {"question": 3, "system": "ToolA", "change": "", "quote": ""},
                    {"question": 5, "system": "Nope", "change": "", "quote": ""},
                ]
            elif "Table 9" in text:
                read = {"in A": "ToolB", "far A1": "Model A large", "far A2": "Other"}
                asked_of = [x.split(": ", 1) for x in text.splitlines() if x.startswith("Question")]
                answers = [
                    {"question": int(q.split()[1]), "system": read[label], "change": "", "quote": ""}
                    for q, label in asked_of
                ]
            elif "Table 10" in text:
                answers = [{"question": 1, "system": "", "change": "", "quote": ""}]
            else:
                answers = [{"question": 1, "system": "ToolC", "change": "", "quote": "ToolC got 0.6"}]
            return {"data": {"answers": answers}}

    linked.settings["session"] = lambda cap: Session()
    stage = link.LinkStage()
    out = stage.run(make_work(), inputs, linked)
    assert out.matcher == "resolve" and linked.budget.spent_usd == 0.25
    assert [(d.pred_id, d.system) for d in out.decisions] == [
        ("a", "model-b"),
        ("b", None),
        ("c", "model-b"),
        ("d", None),
        ("f", None),
        ("e", None),
        ("g", "model-a"),  # the free matcher links it by a whole label, so the model is not asked about it
        ("h", "model-b"),  # linked by words inside a label, and the model read another system there
        ("i", "model-a"),  # the model read the record's own name with more words: the link stands
        ("j", None),  # the model read a system the database lacks
        ("k", "model-a"),  # the model read no system: the link stands
    ]
    # where no record matched, the name the paper gives the system is kept for the writer
    assert {d.pred_id: d.named for d in out.decisions if d.named} == {
        "b": "ToolA",
        "d": "ToolC",
        "f": "ToolC",
        "j": "Other",
    }
    assert {d.pred_id: d.quote for d in out.decisions if d.quote} == {"d": "ToolC got 0.6", "f": "ToolC got 0.6"}
    assert not any("Kept" in text for _, _, text in asked)
    # One reading call for each table and one for the values outside any, then one matching call for the paper.
    # Tables 9 and 10 hold only values the free matcher linked on thin grounds.
    assert [m for m, _, _ in asked] == ["claude-haiku-5-5"] * 6
    table, loose, named, _, _, match = (text for _, _, text in asked)
    assert "Table: Table 7\nCaption: Seven." in named  # a table the store does not hold: the extractor's caption
    assert asked[0][1] == resolve.probe.READ_PROMPT and "Candidates" not in table and "choice" not in asked[0][1]
    assert "Caption: Accuracy of callers." in table and "caller | F1" in table
    assert "HS is the high sensitivity mode of ToolB" in table  # the sentence that mentions the table
    # A label is one question however many values carry it, the label most values carry first.
    assert [x for x in table.splitlines() if x.startswith("Question")] == [
        "Question 1: F1",
        "Question 2: HS",
        "Question 3: ToolA",
    ]
    assert "  its other labels: F1" in table
    assert "sentence: ToolC got 0.6" in loose and "Table:" not in loose
    assert "c2: Model A." in match  # the system the paper's other values are linked to is offered too
    assert "c1: ToolB. a caller" in match and "Question 1: ToolB" in match and "the paper: HS is the high" in match
    assert stage.settings() == {"matcher": "resolve", "model": "claude-haiku-5-5"}
    assert {f.name for f in stage.code_files()} >= {"resolve.py", "context_probe.py"}
    monkeypatch.setenv("PIPELINE_LINK_RESOLVE_MODEL", "claude-sonnet-5-5")
    assert stage.settings()["model"] == "claude-sonnet-5-5"
    # Nothing the model names: no matching call. No values: no call at all.
    asked.clear()
    Session.ask = lambda self, *a, **k: asked.append(a) or {"data": {"answers": []}}
    again = {d.pred_id: d.system for d in stage.run(make_work(), inputs, linked).decisions}
    assert [k for k, system in again.items() if system] == ["g", "h", "i", "j", "k"] and len(asked) == 5
    inputs = {**inputs, "extract": Extraction(work_id="doi:10.1/x", extractor_version="v", records=values[:7])}
    # A reply cut at its length limit has no data: the batch is asked again in halves, down to one question.
    asked.clear()
    Session.ask = lambda self, *a, **k: asked.append(a) or {"data": None}
    assert all(d.system is None for d in stage.run(make_work(), inputs, linked).decisions[:-1])
    assert [a[2][0]["text"].count("Question ") for a in asked] == [3, 1, 1, 1, 2, 1, 1]
    # The same for the matching call: two names that got no answer together are asked one by one.
    asked.clear()

    def cut(self, model, prompt, content, schema, repeat, effort, max_tokens):
        text = content[0]["text"]
        asked.append(text)
        if prompt != resolve.probe.MATCH_PROMPT:
            names = {"HS": "ToolB", "ToolA": "ToolA"}
            labels = [x.split(": ")[1] for x in text.splitlines() if x.startswith("Question")]
            read = [
                {"question": k, "system": names.get(label, ""), "change": "", "quote": ""}
                for k, label in enumerate(labels, 1)
            ]
            return {"data": {"answers": read}}
        if text.count("Question ") > 1:
            return {"data": None}
        return {"data": {"answers": [{"question": 1, "choice": "c1", "why": "same"}]}}

    Session.ask = cut
    out = stage.run(make_work(), inputs, linked)
    matching = [t.count("Question ") for t in asked if "Candidates" in t]
    assert matching == [2, 1, 1] and {d.pred_id: d.system for d in out.decisions}["a"] == "model-b"
    asked.clear()
    empty = {"extract": Extraction(work_id="doi:10.1/x", extractor_version="v", records=[]), **structured}
    assert stage.run(make_work(), empty, linked).decisions == [] and asked == []


def test_what_the_linker_is_shown_about_a_table_is_cut_to_size_and_names_where_short_labels_are_used(tmp_path):
    sha = hashlib.sha256(NAMED).hexdigest()
    index = structure_store.Index.of(stored((sha, NAMED))["structure"].document, tmp_path)
    table = index.tables()[0]["id"]
    text = resolve.table_text(index, table, ["HS", "a label of more than three words", "default settings", ""])
    assert "The paper on this table:" in text and "Where the paper uses a label:" not in text  # shown once
    assert resolve.cut("abcdefgh", 6) == "abc..." and resolve.cut("abc", 6) == "abc"
    other = b"<article><body><sec><p>HS means high sensitivity.</p><table-wrap><table><tr><td>HS</td><td>1</td></tr>" \
            b"</table></table-wrap></sec></body></article>"  # fmt: skip
    index = structure_store.Index.of(stored((hashlib.sha256(other).hexdigest(), other))["structure"].document, tmp_path)
    text = resolve.table_text(index, index.tables()[0]["id"], ["HS"])
    assert (
        "- HS: HS means high sensitivity." in text and "Caption" not in text and "The paper on this table" not in text
    )


SPLIT = (
    b"<article><body><sec><title>Results</title><p>Errors of the two models on each split of the test set.</p>"
    b'<table-wrap id="tbl1"><label>Table 1</label><caption><p>Errors in eV and nm.</p></caption>'
    b'<table><thead><tr><th></th><th colspan="2">median</th><th colspan="2">mean</th></tr>'
    b"<tr><th>eV</th><th>ModelA</th><th>ModelB</th><th>ModelA</th><th>ModelB</th></tr></thead>"
    b"<tbody><tr><td>split 1</td><td>0.025</td><td>0.027</td><td>0.045</td><td>0.046</td></tr></tbody></table>"
    b"<table><thead><tr><th>nm</th><th>ModelA</th><th>ModelB</th><th>ModelA</th><th>ModelB</th></tr></thead>"
    b"<tbody><tr><td>split 1</td><td>5.20</td><td>6.14</td><td>8.85</td><td>10.29</td></tr></tbody></table>"
    b"</table-wrap></sec></body></article>"
)


def test_a_later_block_of_a_split_table_gets_the_headings_printed_above_the_first(linked):
    from kb.pipeline import headings

    sha = hashlib.sha256(SPLIT).hexdigest()
    structured = stored((sha, SPLIT))
    document = structured["structure"].document
    assert len(document.tables) == 1  # the store keeps the wrapper as the one table it is printed as
    at = {c.text: c.address for c in document.tables[0].cells}
    placed = [{"path": "article.xml", "sha256": sha}]

    def value(pred_id, text, ref, labels, **more):
        return {"pred_id": pred_id, "kind": "table", "value": text, "file": "article.xml", "labels": labels} | {
            "table_ref": f"article.xml#{ref}",
            **more,
        }

    values = [
        value("first", "0.025", "tbl1#0", ["split 1", "median", "ModelA"]),
        # no address from extract: the cell is found by what it prints
        value("b", "5.20", "tbl1#1", ["split 1", "ModelA"], row_labels=["split 1"], column_labels=["ModelA"]),
        value("c", "10.29", "tbl1#1", ["ModelB"], printed_at=at["10.29"]),
        value("has", "6.14", "tbl1#1", ["split 1", "median", "ModelB"]),
        value("gone", "7.77", "tbl1#1", ["split 1", "ModelB"]),
        value("zip", "8.85", "tbl1#1", ["split 1", "ModelA"]) | {"file": "other.xml"},
    ]
    doc = Extraction(work_id="doi:10.1/x", extractor_version="v", records=values)
    out = {r.pred_id: r for r in headings.headed(doc, document, placed).records}
    assert out["b"].labels == ["split 1", "median", "ModelA"] and out["b"].column_labels == ["median", "ModelA"]
    assert out["c"].labels == ["ModelB", "mean"]
    assert [out[k].labels for k in ("first", "has", "gone", "zip")] == [values[i]["labels"] for i in (0, 3, 4, 5)]
    # nothing to add, or no later block: the extraction is handed back as it was
    assert headings.headed(doc.model_copy(update={"records": doc.records[:1]}), document, placed).records[0].labels
    same = doc.model_copy(update={"records": [doc.records[3], doc.records[4]]})
    assert headings.headed(same, document, placed) is same
    # the records stage applies it before the writer sees the values
    seen = {}

    def build(extraction, *args, **kwargs):
        seen.update({r["pred_id"]: r["labels"] for r in extraction["records"]})
        return {"records": [], "entity_requests": [], "metric_requests": [], "counts": {}}

    linked.settings["writer"] = lambda: types.SimpleNamespace(build=build, Vocab=lambda: None)
    linked.settings["session"] = lambda cap: types.SimpleNamespace(spent=0.0)
    linked.settings["metrics"] = lambda *a: {}
    linked.settings["paper_files"] = lambda work: placed
    records.RecordsStage().run(make_work(), {"extract": doc, **structured}, linked)
    assert seen["b"] == ["split 1", "median", "ModelA"]


def test_a_free_link_from_outside_its_tables_system_column_is_doubted(monkeypatch):
    match = legacy.module("link_match")
    monkeypatch.setattr(match, "candidates", lambda item, cat, slot: [((3, 1, 1), "m-" + item["sys"], item["sys"])])
    monkeypatch.setattr(match, "system_label", lambda item, cat, entity: item["sys"])

    def item(n, labels, sys, table="T1"):
        return {"id": n, "labels": labels, "sys": sys, "paper": "p", "locator": table}

    items = [item(str(n), ["ToolA", "snv", "tp"], "ToolA") for n in range(3)]
    items += [item("u", ["Union", "snv", "tp"], "snv"), item("lone", ["Union", "snv", "tp"], "snv", "T2")]
    items += [item("none", ["x", "y", "z"], "x")]
    out = {i["id"]: {"system": None if i["id"] == "none" else "m-" + i["sys"]} for i in items}
    # three of four linked values of T1 take their system from the first label, so "snv" in the second is doubted;
    # T2 has no such agreement, and a value without a link is not this rule's business
    assert link.doubted(items, out, None) == {"u"}
    assert link.says("PolyPhen-2 (HumVar)", {"name": "Polyphen 2"}) and link.says(None, {})
    assert link.says("the SNV caller", {"name": "x", "attributes": {"reported_name": "SNV"}})
    assert not link.says("AssayFormer", {"name": "PCA", "attributes": {}}) and not link.says("x", {"name": "-"})


def test_the_matching_agent_takes_step_two_of_the_linker_when_it_is_switched_on(linked, monkeypatch):
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "resolve")
    plain = link.LinkStage()
    without, files = plain.version(), plain.code_files()
    monkeypatch.setenv("PIPELINE_LINK_AGENT", "local:qwen3.5:9b")
    monkeypatch.setenv("PIPELINE_KG_BUNDLE", "/data/kg-2026-12-16-abc.tar.gz")
    stage = link.LinkStage()
    assert stage.settings()["match_agent"] == "local:qwen3.5:9b" and stage.settings()["graph"] == "2026-12-16-abc"
    assert stage.version() != without  # outputs made with the agent are not read as outputs made without it
    assert {f.name for f in stage.code_files()} - {f.name for f in files} == {"match_agent.py", "harness.py"}
    values = [
        {"pred_id": "d", "kind": "text", "value": "0.6", "system": "ToolC", "labels": [], "context": "ToolC got 0.6"}
    ]
    inputs = {"extract": Extraction(work_id="doi:10.1/x", extractor_version="v", records=values), **STORED}

    class Session:
        spent = 0.0

        def ask(self, model, prompt, content, schema, repeat, **more):
            answer = {"question": 1, "system": "ToolC", "change": "", "quote": "ToolC got 0.6"}
            return {"data": {"answers": [answer]}}

    made = []

    def agent(on, cache, cap, purse):
        made.append((on, cache.name, cap, purse is linked.budget))

        def match_names(answers, paper, title, catalogue, records, ask, known):
            for a in answers.values():
                a["choice"] = "model-b"
            return True

        return match_names

    linked.settings["session"] = lambda cap: Session()
    linked.settings["match_agent"] = agent
    out = stage.run(make_work(), inputs, linked)
    assert [(d.pred_id, d.system) for d in out.decisions] == [("d", "model-b")]
    assert made == [(("local", "qwen3.5:9b", "/data/kg-2026-12-16-abc.tar.gz"), "agent", linked.budget.cap_usd, True)]


def test_a_stage_that_asks_models_is_another_version_when_new_answers_come_from_another_model(monkeypatch) -> None:
    from kb.pipeline.stage import Stage

    assert Stage.model_route({}) == {} and Stage.model_route({"LLM_PROVIDER": "openrouter"}) == {}
    assert Stage.model_route({"LLM_PROVIDER": "local"}) == {"new_answers": "local:qwen3.5:9b"}
    route = {"LLM_PROVIDER": "subscription", "SUBSCRIPTION_MODEL": "claude-sonnet-5-5"}
    assert Stage.model_route(route) == {"new_answers": "subscription:claude-sonnet-5-5"}
    monkeypatch.delenv("LLM_PROVIDER", raising=False)
    monkeypatch.delenv("PIPELINE_METRIC_AGENT", raising=False)
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "resolve")
    linked, written = link.LinkStage().settings(), records.RecordsStage().settings()
    monkeypatch.setenv("LLM_PROVIDER", "local")
    assert link.LinkStage().settings() == {**linked, "new_answers": "local:qwen3.5:9b"}
    assert records.RecordsStage().settings() == {**written, "new_answers": "local:qwen3.5:9b"}
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "model")
    assert link.LinkStage().settings()["new_answers"] == "local:qwen3.5:9b"
    monkeypatch.setenv("PIPELINE_METRIC_AGENT", "local:qwen3.5:9b")
    assert records.RecordsStage().settings()["new_answers"] == "local:qwen3.5:9b"


def test_a_name_read_from_the_examples_row_does_not_name_other_rows():
    def value(pred, *labels):
        return ExtractedValue(pred_id=pred, kind="table", value="1", labels=list(labels))

    column = {"system": "RhoMax", "quote": "split 1; RhoMax", "beside": ["RhoMax"]}
    assert resolve.lent(column) == ["RhoMax"]
    assert resolve.applies(column, value("a", "RhoMax", "split 1"))
    assert not resolve.applies(column, value("b", "BLASSO", "split 1"))
    # a row label that holds the name as a word lends it too; one that only looks like it does not
    plus = {"system": "RhoMax", "beside": ["RhoMax + retinal", "MAE"]}
    assert resolve.lent(plus) == ["RhoMax + retinal"] and resolve.applies(
        plus, value("c", "RhoMax + retinal", "split 2")
    )
    assert resolve.lent({"system": "Rho", "beside": ["RhoMax"]}) == []
    # a value whose own label states the name keeps it, though it is another row than the example's
    init = {"system": "ASSAYFORMER", "beside": ["ASSAYFORMER with BPMF initialization", "EF"]}
    assert resolve.applies(init, value("h", "ASSAYFORMER with SVD initialization", "EF"))
    assert not resolve.applies(init, value("i", "ASSAYLLM (SFT + GRPO)", "EF"))
    many = {"system": "GLM-5.1", "beside": ["GLM-5.1"]}
    assert resolve.applies(many, value("j", "GLM-5.1 → AssayFormer")) and not resolve.applies(
        many, value("k", "GLM-5.2")
    )
    # a name read from the caption or the text is the label's own answer, for every value
    caption = {"system": "ASSAYFORMER", "beside": ["BPMF", "After RL"]}
    assert resolve.lent(caption) == [] and resolve.applies(caption, value("d", "SVD", "After SFT"))
    assert resolve.applies({"system": "X"}, value("e", "Y"))  # an answer stored before `beside` was kept
    assert not resolve.applies(None, value("f", "Y")) and not resolve.applies({"system": ""}, value("g", "Y"))


def test_a_value_named_only_from_another_row_is_told_apart_and_its_doubted_link_falls(linked, monkeypatch):
    table = ("extractor", "T1")
    read = {
        (table, "C1"): {"system": "", "quote": ""},
        (table, "AUROC"): {"system": "C1 net", "quote": "C1 net; AUROC", "beside": ["C1 net"], "choice": "new"},
    }
    monkeypatch.setattr(resolve, "read_systems", lambda groups, index, title, ask, stated=None: read)
    monkeypatch.setattr(resolve, "match_systems", lambda *a, **k: None)

    def value(pred, *labels):
        return ExtractedValue(pred_id=pred, kind="table", value="1", labels=list(labels), table_ref="T1")

    values = [value("own", "C1 net", "AUROC"), value("other", "C7", "AUROC"), value("bare", "C1")]
    read[table, "C5"] = {"system": "C5", "quote": "C5", "beside": ["AUROC"], "choice": "m-delfi"}
    read[table, "K9"] = {"system": "K9", "quote": "K9", "choice": "m-k9"}
    read[table, "Union"] = {"system": "Union", "quote": "Union", "choice": "m-vote"}
    store = {"m-delfi": {"name": "DELFI fragmentation profile"}, "m-vote": {"name": "Majority vote"},
             "m-k9": {"name": "Kernel", "attributes": {"aliases": ["K9 kernel"]}}}  # fmt: skip
    values += [value("code", "C5"), value("alias", "K9"), value("word", "Union")]
    out = resolve.resolve_paper(values, None, "T", "p", None, store, None)
    # a bare code is not matched to a record that nowhere carries it; a word is, and so is a code the record carries
    assert (out["code"]["system"], out["code"]["new"], out["code"]["named"]) == (None, True, "C5")
    assert out["alias"]["system"] == "m-k9" and out["word"]["system"] == "m-vote"
    assert resolve.bare_code("12", {}) and not resolve.bare_code("ResNet18", {})
    # a code the paper's cast lists as a system ("AF3") keeps the record step two chose for it
    listed = resolve.resolve_paper(values, None, "T", "p", None, store, None, cast=frozenset({"c5"}))
    assert listed["code"]["system"] == "m-delfi" and not listed["code"]["new"]
    assert out["own"]["named"] == "C1 net" and out["own"]["new"] and "bare" not in out
    assert out["other"] == {"system": None, "named": "", "new": False, "quote": "", "other_row": True}

    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "resolve")
    stage = link.LinkStage()

    def systems(doubt, answers=None):
        monkeypatch.setattr(link, "doubted", lambda items, out, cat: set(doubt))
        if answers is not None:
            monkeypatch.setattr(stage, "paid", lambda ctx, work: answers)
        return {
            d.pred_id: d.system for d in stage.run(make_work(), {"extract": EXTRACTION, **STORED}, linked).decisions
        }

    # through the real two-step path: value "a" (labels A, AUROC) is named only by the AUROC answer of another row
    assert systems({"a"})["a"] is None  # the doubted link stood on nothing the model read for this row
    assert systems(set(), {"a": out["other"], "b": out["other"]})["a"] == "model-a"  # a sure link is left alone
    assert systems({"a"}, {})["a"] == "model-a"  # and a doubted one the model was not asked about stands

    # each run removed the index folder it made for the paper
    assert not list((linked.workdir / "link-store").iterdir())

    # the model read the record's name with more words. With no answer from step two the record stands;
    # when step two looked and answered "new", it is a system of its own ("Fast-BWA" beside "BWA")
    class Named(Cat):
        def __init__(self):
            super().__init__()
            self.store.records["model-a"] = {"name": "BWA"}

    linked.settings["catalogue"] = Named
    fuller = {"system": None, "named": "Fast-BWA", "quote": ""}
    assert systems({"a"}, {"a": {**fuller, "new": False}})["a"] == "model-a"
    assert systems({"a"}, {"a": {**fuller, "new": True}})["a"] is None

    # each decision says which rule or answer gave it
    def why(doubt, answer):
        monkeypatch.setattr(link, "doubted", lambda items, out, cat: set(doubt))
        monkeypatch.setattr(stage, "paid", lambda ctx, work: {"a": answer, "gone": answer} if answer else {})
        decisions = stage.run(make_work(), {"extract": EXTRACTION, **STORED}, linked).decisions
        return next(d.why for d in decisions if d.pred_id == "a")

    assert why(set(), None) == "free match"
    assert why({"a"}, None) == "free match, doubted"
    assert why({"a"}, out["other"]) == "free match, doubted; the model read only another row's names: link dropped"
    assert why(set(), out["other"]) == "free match; the model read only another row's names"
    assert why({"a"}, {**fuller, "new": False}).endswith(
        "the model read 'Fast-BWA', which holds the record's name: link stands"
    )
    assert why({"a"}, {**fuller, "new": True}).endswith("the model read 'Fast-BWA' and step two answered new")
    assert why(set(), {**fuller, "new": False}).endswith("the model read 'Fast-BWA' and no record matched")
    assert why(set(), {**fuller, "system": "model-b"}).endswith(
        "the model read 'Fast-BWA' and step two matched a record"
    )
    assert why(set(), {"system": None, "named": "", "new": False}) == "free match; the model read no name"


def test_a_table_value_without_a_caption_takes_the_stored_tables():
    from kb.pipeline import headings

    xml = UNDER.replace(b"<label>Table 1</label>", b"<label>Table 1</label><caption><p>Scores as ARI.</p></caption>")
    sha = hashlib.sha256(xml).hexdigest()
    document = stored((sha, xml))["structure"].document
    at = {c.text: c.address for c in document.tables[0].cells}
    values = [
        {"pred_id": "a", "kind": "table", "value": "4.00", "labels": ["EF"], "printed_at": at["4.00"]},
        {
            "pred_id": "b",
            "kind": "table",
            "value": "3.65",
            "labels": ["EF"],
            "printed_at": at["3.65"],
            "caption": "Own.",
        },
        {"pred_id": "c", "kind": "table", "value": "7", "labels": ["EF"]},
    ]
    doc = Extraction(work_id="doi:10.1/x", extractor_version="v", records=values)
    out = {r.pred_id: r.model_dump() for r in headings.captioned(doc, document).records}
    assert "Scores as ARI." in out["a"]["caption"] and out["b"]["caption"] == "Own." and not out["c"].get("caption")
    rest = doc.model_copy(update={"records": doc.records[1:]})
    assert headings.captioned(rest, document) is rest
    # an HTML article prints the caption in the figure around the table
    page = (
        b"<html><body><figure id='T3'><figcaption>Table 3: Scores as MCC.</figcaption>"
        b"<table><tr><th>Model</th><th>GUE</th></tr><tr><td>Net</td><td>0.71</td></tr></table></figure>"
        b"<figure><figcaption>Figure 1: a plot.</figcaption></figure>"
        b"<table><tr><th>Model</th><th>X</th></tr><tr><td>Net</td><td>0.33</td></tr></table></body></html>"
    )
    sha = hashlib.sha256(page).hexdigest()
    document = stored((sha, page))["structure"].document
    at = {c.text: c.address for t in document.tables for c in t.cells}
    values = [
        {"pred_id": "h", "kind": "table", "value": "0.71", "labels": ["GUE"], "printed_at": at["0.71"]},
        {"pred_id": "n", "kind": "table", "value": "0.33", "labels": ["X"], "printed_at": at["0.33"]},
    ]
    doc = Extraction(work_id="doi:10.1/x", extractor_version="v", records=values)
    out = {r.pred_id: r.model_dump() for r in headings.captioned(doc, document).records}
    assert out["h"]["caption"] == "Table 3: Scores as MCC." and not out["n"].get("caption")
    assert headings.figure_of("/html/body/p") == ""
    # a chart's values take the passage that starts with the figure's name
    page = (
        b"<html><body><p>Figure 2 shows the codon usage.</p><p>Extended Data Fig. 5 | Codon usage heatmap.</p>"
        b"<p>Figure 2. Accuracy by model.</p><p>Fig. 21: Another.</p></body></html>"
    )
    sha = hashlib.sha256(page).hexdigest()
    document = stored((sha, page))["structure"].document
    values = [
        {
            "pred_id": "e",
            "kind": "figure",
            "value": "0.4",
            "labels": ["UGU"],
            "figure_id": "Extended Data Fig. 5",
            "file": "other.pdf",
        },
        {"pred_id": "f", "kind": "figure", "value": "0.9", "labels": ["Net"], "figure_id": "Fig. 2"},
        {"pred_id": "g", "kind": "figure", "value": "0.9", "labels": ["Net"], "figure_id": "Figure 7"},
        {"pred_id": "k", "kind": "figure", "value": "0.9", "labels": ["Net"], "figure_id": "panel", "caption": "Own."},
        {"pred_id": "m", "kind": "figure", "value": "0.9", "labels": ["Net"], "figure_id": "panel"},
    ]
    doc = Extraction(work_id="doi:10.1/x", extractor_version="v", records=values)
    told = headings.captioned(doc, document).records
    out = {r.pred_id: r.model_dump().get("figure_caption") for r in told}
    assert out == {
        "e": "Extended Data Fig. 5 | Codon usage heatmap.",
        "f": "Figure 2. Accuracy by model.",
        "g": None,
        "k": None,
        "m": None,
    }
    # kept apart from the values' own caption, which the metric rules read
    assert [r.model_dump().get("caption") for r in told] == [None, None, None, "Own.", None]


UNDER = (
    b'<article><body><sec><title>Results</title><table-wrap id="t1"><label>Table 1</label>'
    b"<table><thead><tr><th>Method</th><th>EF</th><th>AUC</th></tr></thead><tbody>"
    b"<tr><td>Base LLMs</td></tr>"
    b"<tr><td>Model One</td><td>4.00</td><td>16.3</td></tr><tr><td>w/o labels</td><td>3.65</td><td>15.0</td></tr>"
    b"<tr><td>w/o text</td><td>3.11</td><td>14.1</td></tr>"
    b"<tr><td>Model Two</td><td>4.71</td><td>20.6</td></tr><tr><td>w/o labels</td><td>4.38</td><td>18.5</td></tr>"
    b"<tr><td>Ours</td></tr><tr><td>w/o labels</td><td>9.99</td><td>9.98</td></tr>"
    b"<tr><td>w/o labels</td><td>8.88</td><td>8.87</td></tr>"
    b"</tbody></table></table-wrap></sec></body></article>"
)


def test_a_row_printed_under_the_row_it_varies_gets_that_rows_name():
    from kb.pipeline import headings

    sha = hashlib.sha256(UNDER).hexdigest()
    document = stored((sha, UNDER))["structure"].document
    at = {c.text: c.address for c in document.tables[0].cells}

    def value(pred_id, text, labels, **more):
        return {"pred_id": pred_id, "kind": "table", "value": text, "labels": labels, "printed_at": at.get(text)} | more

    rows = {"row_labels": ["Base LLMs", "w/o labels"], "column_labels": ["EF"]}
    values = [
        value("one", "4.00", ["Base LLMs", "Model  One", "EF"]),
        value("a", "3.65", ["Base LLMs", "w/o labels", "EF"], **rows),
        value("b", "4.38", ["Base LLMs", "w/o labels", "EF"], **rows),
        value("c", "15.0", ["AUC"]),  # its own row's text is not among its labels: the name goes last
        value("d", "18.5", ["AUC"]),
        value("alone", "3.11", ["Base LLMs", "w/o text", "EF"]),  # no other value shares its labels
        value("e", "9.99", ["Ours", "w/o labels", "EF"]),  # under a group title, not under a row
        value("f", "8.88", ["Ours", "w/o labels", "EF"]),
        value("prose", "7", ["Base LLMs", "w/o labels", "EF"]),  # no address
        value("g", "16.3", ["same"]),  # two values of one row
        value("h", "16.3", ["same"]),
    ]
    doc = Extraction(work_id="doi:10.1/x", extractor_version="v", records=values)
    out = {r.pred_id: r for r in headings.told_apart(doc, document).records}
    # the name as the extractor wrote it for the row's own values, before the row's own text
    assert out["a"].labels == ["Base LLMs", "Model  One", "w/o labels", "EF"]
    assert out["a"].row_labels == ["Base LLMs", "Model  One", "w/o labels"]
    assert out["b"].labels == ["Base LLMs", "Model Two", "w/o labels", "EF"]  # no value of that row names it: the cell
    assert (out["c"].labels, out["d"].labels) == (["AUC", "Model  One"], ["AUC", "Model Two"])
    for same in ("one", "alone", "e", "f", "prose", "g", "h"):
        assert out[same].labels == next(v["labels"] for v in values if v["pred_id"] == same)
    untouched = doc.model_copy(update={"records": doc.records[:1]})
    assert headings.told_apart(untouched, document) is untouched


def test_the_tool_server_is_made_by_the_sdk_and_each_stage_loads_its_legacy_file(monkeypatch) -> None:
    import sys
    from types import SimpleNamespace

    from kb.pipeline.agent import harness
    from kb.pipeline.stages import compare as compare_stage
    from kb.pipeline.stages import records as records_stage

    made = SimpleNamespace(create_sdk_mcp_server=lambda name, tools: (name, tools))
    monkeypatch.setitem(sys.modules, "claude_agent_sdk", made)
    assert harness.server_for(["a tool"]) == (harness.SERVER, ["a tool"])
    assert callable(records_stage.writer().build) and callable(compare_stage.check().main)


def test_a_row_stands_under_nothing_when_no_row_above_prints_its_text_once():
    from kb.pipeline import headings

    cells = [types.SimpleNamespace(row=row, header=False) for row in (1, 1, 2, 2, 3, 3)]
    table = types.SimpleNamespace(cells=cells)
    first = {1: "w/o labels", 2: "w/o labels", 3: "w/o text"}
    assert headings.under(table, 3, first, {"w/o text"}) is None
    assert headings.under(table, 3, first | {1: "Model One"}, {"Model One"}) == 1


def read_inputs():
    """The NAMED paper, its three table values and one text value, and a reading of its table."""
    sha = hashlib.sha256(NAMED).hexdigest()
    structured = stored((sha, NAMED))
    table = structured["structure"].document.tables[0]
    at = {c.text: c.address for c in table.cells}
    values = [
        {"pred_id": "a", "kind": "table", "value": "0.9", "labels": ["HS", "F1"], "printed_at": at["0.9"]},
        {"pred_id": "b", "kind": "table", "value": "0.8", "labels": ["ToolA", "F1"], "printed_at": at["0.8"]},
        {"pred_id": "c", "kind": "table", "value": "0.7", "labels": ["HS", "F1"], "printed_at": at["0.7"]},
        {"pred_id": "d", "kind": "table", "value": "0.6", "labels": ["ToolC"], "table_ref": "T1"},
    ]
    extraction = Extraction(work_id="doi:10.1/x", extractor_version="v", records=values)
    block = {
        "first_row": 1,
        "last_row": 2,
        "first_col": 1,
        "last_col": 1,
        "category": "result",
        "subject": {"from": "row", "columns": [0]},
        "quantity": {"from": "column", "row": 0},
        "concepts": {"F1": "f1"},
        "evidence": "HS is the high sensitivity setting",
    }
    counts = {**block, "first_row": 3, "last_row": 3, "category": "descriptive"}
    reading = Reading(
        work_id="doi:10.1/x",
        reader="local:m",
        tables=[{"table": table.id, "reports_results": True, "what": "accuracy", "blocks": [block, counts]}],
    )
    return {"extract": extraction, **structured, "read": reading}, table


def test_read_is_off_until_an_agent_is_chosen(ctx, monkeypatch, tmp_path):
    from kb.pipeline.agent.harness import Runner
    from kb.pipeline.tests.test_agent import result, scripted

    monkeypatch.setattr("kb.pipeline.agent.harness.server_for", lambda tools: {"tools": tools})
    inputs, table = read_inputs()
    stage = read.ReadStage()
    monkeypatch.delenv(read.ENV, raising=False)
    assert read.chosen() is None and stage.settings() == {} and [f.name for f in stage.code_files()] == ["read.py"]
    # unset, the stage follows the metric agent; "off" turns it off whatever agent is chosen
    agents = {"PIPELINE_METRIC_AGENT": "local:glm-4.7-flash"}
    assert read.chosen(agents) == ("local", "glm-4.7-flash")
    assert read.chosen({**agents, read.ENV: "local:other"}) == ("local", "other")
    assert read.chosen({**agents, read.ENV: " Off "}) is None
    off = stage.run(make_work(), inputs, ctx)
    assert off == Reading(work_id="doi:10.1/x") and stage.cost(off) == 0.0 and stage.cost(inputs["extract"]) == 0.0
    assert stage.evaluate(make_work(), off, inputs, ctx).metrics["covered_share"] is None
    plain = stage.version()
    monkeypatch.setenv(read.ENV, "claude-sonnet")
    with pytest.raises(ValueError, match="must be <provider>:<model>"):
        read.chosen()
    monkeypatch.setenv(read.ENV, "local:glm-4.7-flash")
    assert stage.settings() == {"reader": "local:glm-4.7-flash"} and stage.version() != plain
    # the stages that apply the readings carry the reader in their version
    assert link.reader() == {"table_reading": "local:glm-4.7-flash"}
    assert records.RecordsStage().settings()["table_reading"] == "local:glm-4.7-flash"
    for applies in (records.RecordsStage(), link.LinkStage()):
        assert {"readings.py", "blocks.py"} <= {f.name for f in applies.code_files()}
    assert {f.name for f in stage.code_files()} >= {
        "blocks.py",
        "blocks.md",
        "readings.py",
        "link_metric.py",
        "headings.py",
    }
    script = [
        ("table", {"reports_results": True, "what": "accuracy of callers"}),
        (
            "block",
            {
                "first_row": 1,
                "last_row": 3,
                "first_col": "B",
                "last_col": "B",
                "category": "result",
                "subject": {"from": "row", "column": "A"},
                "quantity": {"from": "column", "row": 0},
                "quantity_concepts": {"F1": "k1"},
                "evidence": "caption",
            },
        ),
    ]
    made = {}

    def make_runner(provider, model, cache, cap):
        made["runner"] = Runner(tmp_path, cap, provider, model, query=scripted(script, result(cost=0.0)))
        return made["runner"]

    vocab = types.SimpleNamespace(metrics={"F1": ["f1"]}, valid={"f1"}, directions={"f1": "higher"})
    ctx.settings.update(agent_runner=make_runner, vocab=vocab)
    ctx.budget = Budget(cap_usd=1.0)
    out = stage.run(make_work(), inputs, ctx)
    assert out.reader == "local:glm-4.7-flash" and [t.table for t in out.tables] == [table.id, "values::T1"]
    assert out.tables[0].blocks[0].concepts == {"F1": "f1"} and made["runner"].purse is ctx.budget
    evaluation = stage.evaluate(make_work(), out, inputs, ctx)
    assert evaluation.status == "measured" and evaluation.notes == []
    assert evaluation.metrics == {
        "tables_read": 2,  # the table, and the value with no cell address as a grid of its own
        "blocks": 1,
        "table_values": 4,
        "values_in_a_block": 3,
        "covered_share": 0.75,
        "not_results": 0,
        "sessions_without_a_reading": 0,
    }
    silent = out.model_copy(
        update={"tables": [out.tables[0].model_copy(update={"blocks": [], "reports_results": None})]}
    )
    assert stage.evaluate(make_work(), silent, inputs, ctx).notes == ["sessions_without_a_reading: 1"]
    # a paper with no value in a table asks nothing
    text = ExtractedValue(pred_id="t", kind="text", value="1")
    text_only = inputs["extract"].model_copy(update={"records": [text]})
    assert stage.run(make_work(), {**inputs, "extract": text_only}, ctx).tables == []

    def stops(*args):
        raise harness.BudgetExceeded("the cap is used")

    monkeypatch.setattr(read.blocks, "read_tables", stops)
    with pytest.raises(Stop, match="the cap is used"):
        stage.run(make_work(), inputs, ctx)


def test_link_takes_the_system_a_table_reading_named(linked, monkeypatch):
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "resolve")
    inputs, _ = read_inputs()
    monkeypatch.setattr(
        legacy.module("link_model"),
        "offered",
        lambda items, cat: {i["id"]: [("model-b", "", "")] for i in items},
    )

    def catalogue():
        cat = Cat()
        cat.store.records["model-b"] = {"name": "ToolB", "description": "a caller"}
        return cat

    linked.settings["catalogue"] = catalogue
    asked = []

    class Session:
        spent = 0.0

        def ask(self, model, prompt, content, schema, repeat, effort, max_tokens):
            text = content[0]["text"]
            asked.append((prompt, text))
            names = [x.split(": ", 1)[1] for x in text.splitlines() if x.startswith("Question")]
            if prompt != resolve.probe.MATCH_PROMPT:
                # step one reads what system each subject label stands for
                read = {"HS": "ToolB", "ToolA": "ToolA"}
                return {
                    "data": {
                        "answers": [
                            {"question": n, "system": read.get(x, ""), "change": "", "quote": f"{x} is printed"}
                            for n, x in enumerate(names, 1)
                        ]
                    }
                }
            choice = {"ToolB": "c1", "ToolA": "new"}
            return {"data": {"answers": [{"question": n, "choice": choice[x]} for n, x in enumerate(names, 1)]}}

    linked.settings["session"] = lambda cap: Session()
    out = link.LinkStage().run(make_work(), inputs, linked)
    decided = {d.pred_id: d for d in out.decisions}
    # the reading named the subject of rows 1 and 2; row 3 is in a block of descriptive numbers
    assert decided["a"].system == "model-b" and decided["a"].labels == ["HS", "F1"]
    assert decided["a"].why.startswith(
        "no record matched by the free matcher; the table reading said which label names the system; "
        "the model read 'ToolB'"
    )
    assert decided["b"].system is None and decided["b"].named == "ToolA" and "step two answered new" in decided["b"].why
    # the questions are the ones asked with no reading: every value, by the labels the extractor gave
    assert {"c", "d"} <= set(decided) and "table reading" not in decided["d"].why
    matched = [text for prompt, text in asked if prompt == resolve.probe.MATCH_PROMPT]
    assert "HS is printed" in matched[0]
    # a record the free matcher finds in the subject label stands; one found in another label is asked about
    match = legacy.module("link_match")
    monkeypatch.setitem(match.MATCHERS, "ranked", lambda item, cat: {"system": "model-a", "dataset": "ds"})
    monkeypatch.setattr(match, "candidates", lambda item, cat, slot: [((9, 0), "model-a", "")])
    free = {d.pred_id: d for d in link.LinkStage().run(make_work(), inputs, linked).decisions}
    assert free["b"].system == "model-a"
    assert free["b"].why == "free match; the table reading said which label names the system"
    monkeypatch.setattr(match, "system_label", lambda item, cat, entity: item["labels"][-1])
    other = {d.pred_id: d for d in link.LinkStage().run(make_work(), inputs, linked).decisions}
    assert other["b"].why.startswith("free match, doubted; the table reading said which label names the system")
    # ... unless that other label is the whole name of the record
    monkeypatch.setattr(match, "candidates", lambda item, cat, slot: [((3, 0), "model-a", item["labels"][-1])])
    whole = {d.pred_id: d for d in link.LinkStage().run(make_work(), inputs, linked).decisions}
    assert whole["b"].why == "free match; the table reading said which label names the system"
    # ... and the reading did not give that name as a condition the subject was measured under
    table = inputs["read"].tables[0]
    under = table.blocks[0].model_copy(update={"conditions": [{"text": "F1 of predicted structures"}]})
    conditioned = inputs["read"].model_copy(
        update={"tables": [table.model_copy(update={"blocks": [under, *table.blocks[1:]]})]}
    )
    asked.clear()
    told = {d.pred_id: d for d in link.LinkStage().run(make_work(), {**inputs, "read": conditioned}, linked).decisions}
    assert told["b"].why.startswith("free match, doubted; the table reading said which label names the system")
    read_texts = "\n".join(text for prompt, text in asked if prompt == resolve.probe.READ_PROMPT)
    assert "  the table's reading: this label names what was measured, under: F1 of predicted structures" in read_texts
    monkeypatch.setattr(match, "candidates", lambda item, cat, slot: [((9, 0), "model-a", "")])
    monkeypatch.setattr(match, "system_label", lambda item, cat, entity: None)
    assert (
        "doubted"
        in next(d for d in link.LinkStage().run(make_work(), inputs, linked).decisions if d.pred_id == "b").why
    )
    monkeypatch.setitem(match.MATCHERS, "ranked", fake_ranked)
    monkeypatch.setattr(match, "candidates", fake_candidates)
    monkeypatch.setattr(match, "system_label", lambda item, cat, entity: item["labels"][0])
    # with no reading the stage links as before
    plain = link.LinkStage().run(make_work(), {**inputs, "read": Reading(work_id="doi:10.1/x")}, linked)
    assert {d.pred_id for d in plain.decisions} == {"a", "b", "c", "d"}
    # a fold or class code a record nowhere carries is a system of its own
    monkeypatch.setattr(resolve, "bare_code", lambda name, record: True)
    coded = link.LinkStage().run(make_work(), inputs, linked)
    assert next(d for d in coded.decisions if d.pred_id == "a").system is None


def test_records_writes_what_a_table_reading_says(linked):
    inputs, _ = read_inputs()
    seen: list[dict] = []
    gated: list[list[str]] = []

    def build_seen(doc, *args, **kwargs):
        seen.extend(doc["records"])
        return {"records": GOOD, "entity_requests": [], "metric_requests": [], "counts": {"written": 1}, "fates": []}

    def results(preds, title, session):
        gated.append([p["pred_id"] for p in preds])
        return {("", "T1"): "not asked of a table that was read"}

    linked.settings.update(
        writer=lambda: types.SimpleNamespace(build=build_seen, Vocab=lambda: "V"),
        session=lambda cap: types.SimpleNamespace(spent=0.0),
        results=results,
        paper_files=lambda work: [],
    )
    batch = records.RecordsStage().run(make_work(), inputs, linked)
    assert gated == [["d"]] and [r["pred_id"] for r in seen] == ["a", "b"]
    assert seen[0]["system"] == "HS" and seen[0]["metric"] == "F1" and seen[0]["reading"]["concept"] == "f1"
    assert batch.fates == [
        {"pred_id": "c", "fate": "not_a_result", "holds": "descriptive"},
        {"pred_id": "d", "fate": "not_a_result", "holds": "not asked of a table that was read"},
    ]
    assert batch.counts["not_a_result"] == 2


def test_records_holds_each_value_against_the_cast(linked):
    inputs, _ = read_inputs()
    seen: list[dict] = []

    def build_seen(doc, *args, **kwargs):
        seen.extend(doc["records"])
        fates = [{"pred_id": r["pred_id"], "fate": "written"} for r in doc["records"]]
        return {"records": GOOD, "entity_requests": [], "metric_requests": [], "counts": {"written": 2}, "fates": fates}

    linked.settings.update(
        writer=lambda: types.SimpleNamespace(build=build_seen, Vocab=lambda: "V"),
        session=lambda cap: types.SimpleNamespace(spent=0.0),
        results=lambda preds, title, session: {},
        paper_files=lambda work: [],
    )
    held = Cast(work_id="doi:10.1/x", caster="local:m", members=[{"name": "ToolA"}])
    batch = records.RecordsStage().run(make_work(), {**inputs, "cast": held}, linked)
    assert isinstance(batch, RecordBatch) and [r["pred_id"] for r in seen] == ["a", "b", "d"]
    assert seen[0]["cast"] == {"outside": True} and seen[1]["cast"] == {"held": ["ToolA"]}
    assert batch.counts["outside_cast"] == 2 and batch.counts["subject_from_cast"] == 0
    assert {"pred_id": "a", "fate": "written", "cast": {"outside": True}} in batch.fates
    assert {"pred_id": "b", "fate": "written"} in batch.fates
    # no cast, no counts
    plain = records.RecordsStage().run(make_work(), {**inputs, "cast": Cast(work_id="doi:10.1/x")}, linked)
    assert "outside_cast" not in plain.counts


def test_a_label_nobody_took_for_a_system_starts_no_new_system(linked, monkeypatch):
    inputs, _ = read_inputs()
    seen: list[dict] = []

    def build_seen(doc, *args, **kwargs):
        seen.extend(doc["records"])
        fates = [{"pred_id": r["pred_id"], "fate": "written"} for r in doc["records"]]
        return {"records": GOOD, "entity_requests": [], "metric_requests": [], "counts": {"written": 2}, "fates": fates}

    linked.settings.update(
        writer=lambda: types.SimpleNamespace(build=build_seen, Vocab=lambda: "V"),
        session=lambda cap: types.SimpleNamespace(spent=0.0),
        results=lambda preds, title, session: {},
        paper_files=lambda work: [],
    )
    held = Cast(work_id="doi:10.1/x", caster="local:m", members=[{"name": "ToolA"}])
    first, second = "a", "d"  # the two values none of whose labels names a member

    def links(**of_second):
        decisions = [
            {"pred_id": first, "labels": []},  # no record, no name read: only a table label is left
            {"pred_id": second, "labels": [], **of_second},
        ]
        return Links(work_id="doi:10.1/x", paper="p", matcher="resolve", decisions=decisions)

    # the link stage read a name for the second in the paper: it is kept, the first is left out
    batch = records.RecordsStage().run(make_work(), {**inputs, "cast": held, "link": links(named="NewTool")}, linked)
    assert first not in [r["pred_id"] for r in seen] and second in [r["pred_id"] for r in seen]
    assert batch.counts["no_system_named"] == 1 and {"pred_id": first, "fate": "no_system_named"} in batch.fates
    # a record found for it keeps it too, and a value the link stage did not decide is never left out
    seen.clear()
    one = Links(
        work_id="doi:10.1/x", paper="p", matcher="resolve", decisions=[{"pred_id": second, "labels": [], "system": "s"}]
    )
    batch = records.RecordsStage().run(make_work(), {**inputs, "cast": held, "link": one}, linked)
    assert {first, second} <= {r["pred_id"] for r in seen} and "no_system_named" not in batch.counts
    # without a link stage's decisions nothing is left out
    assert records.unlisted(records.casting.applied(inputs["extract"], held), None)[1] == []
    # the written records are asked for the directions their concepts lack, unless PIPELINE_DIRECTIONS is off
    stage = records.RecordsStage()
    monkeypatch.setenv(records.DIRECTIONS, "off")
    before = (stage.version(), {f.name for f in stage.code_files()})
    assert "directions" not in stage.settings()
    monkeypatch.delenv(records.DIRECTIONS)
    assert stage.settings()["directions"] == "on" and stage.version() != before[0]
    assert {f.name for f in stage.code_files()} - before[1] == {"directions.py", "directions.md"}
    shown: list = []
    linked.settings["directions"] = lambda made, preds, title, session: (
        shown.append((len(made), len(preds))) or made,
        3,
    )
    batch = stage.run(make_work(), {**inputs, "cast": held, "link": one}, linked)
    assert batch.counts["direction_from_paper"] == 3 and shown[0][0] == len(GOOD) and shown[0][1] > 0


def test_link_takes_the_subject_the_cast_moved(linked, monkeypatch):
    from kb.pipeline.stages import cast

    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "resolve")
    inputs, _ = read_inputs()
    records_ = inputs["extract"].records
    moved = records_[1].model_copy(update={"labels": ["ToolA", "ToolZ", "F1"]})
    inputs["extract"] = inputs["extract"].model_copy(update={"records": [records_[0], moved, *records_[2:]]})

    class Session:
        spent = 0.0

        def ask(self, model, prompt, content, schema, repeat, effort, max_tokens):
            names = [x for x in content[0]["text"].splitlines() if x.startswith("Question")]
            if prompt != resolve.probe.MATCH_PROMPT:
                return {"data": {"answers": [{"question": n, "system": ""} for n, _ in enumerate(names, 1)]}}
            return {"data": {"answers": [{"question": n, "choice": "new"} for n, _ in enumerate(names, 1)]}}

    linked.settings["session"] = lambda cap: Session()
    match = legacy.module("link_match")
    monkeypatch.setitem(match.MATCHERS, "ranked", lambda item, cat: {"system": "model-a", "dataset": "ds"})
    monkeypatch.setattr(match, "candidates", lambda item, cat, slot: [((9, 0), "model-a", "")])
    monkeypatch.setattr(match, "system_label", lambda item, cat, entity: item["labels"][0])
    stage = link.LinkStage()
    # the record was found in the label the reading calls the subject: it stands
    plain = {d.pred_id: d for d in stage.run(make_work(), inputs, linked).decisions}
    assert plain["b"].why == "free match; the table reading said which label names the system"
    # the cast holds "ToolZ" and not "ToolA": the subject is "ToolZ", and a record found in "ToolA" is asked about
    held = Cast(work_id="doi:10.1/x", caster="local:m", members=[{"name": "ToolZ"}])
    swapped = {d.pred_id: d for d in stage.run(make_work(), {**inputs, "cast": held}, linked).decisions}
    assert swapped["b"].why.startswith("free match, doubted; the table reading said which label names the system")
    assert stage.needs == ("extract", "structure", "read", "cast")
    before = stage.version()
    monkeypatch.setenv(cast.ENV, "local:m")
    assert stage.settings()["cast"] == "local:m" and stage.version() != before
    assert "cast.py" in {f.name for f in stage.code_files()}


def test_link_takes_a_dataset_the_reading_read_from_the_caption(linked, monkeypatch):
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "resolve")
    inputs, _ = read_inputs()
    table = inputs["read"].tables[0]
    stated = table.blocks[0].model_copy(update={"conditions": [{"text": "Davis dataset"}, {"text": "F1"}]})
    inputs["read"] = inputs["read"].model_copy(
        update={"tables": [table.model_copy(update={"blocks": [stated, *table.blocks[1:]]})]}
    )

    class Session:
        spent = 0.0

        def ask(self, model, prompt, content, schema, repeat, effort, max_tokens):
            names = [x for x in content[0]["text"].splitlines() if x.startswith("Question")]
            if prompt != resolve.probe.MATCH_PROMPT:
                return {"data": {"answers": [{"question": n, "system": ""} for n, _ in enumerate(names, 1)]}}
            return {"data": {"answers": [{"question": n, "choice": "new"} for n, _ in enumerate(names, 1)]}}

    linked.settings["session"] = lambda cap: Session()
    match = legacy.module("link_match")
    # the labels name a benchmark and no dataset; only the caption's condition names the dataset
    monkeypatch.setitem(match.MATCHERS, "ranked", lambda item, cat: {"system": "model-a", "benchmark": "bench"})
    seen = []

    def candidates(item, cat, slot):
        seen.append((slot, item["labels"]))
        if slot == "dataset" and item["labels"] == ["Davis dataset"]:
            return [((2, 1, 1), "ds-davis", "Davis dataset"), ((1, 1, 1), "ds-inside", "Davis dataset")]
        return [((9, 0), "model-a", "")] if slot == "system" else []

    monkeypatch.setattr(match, "candidates", candidates)
    monkeypatch.setattr(match, "system_label", lambda item, cat, entity: item["labels"][0])
    decisions = {d.pred_id: d for d in link.LinkStage().run(make_work(), inputs, linked).decisions}
    # the condition that is one of the value's own labels ("F1") is not offered again
    assert ("dataset", ["Davis dataset"]) in seen and all("F1" not in labels for _, labels in seen if _ != "system")
    assert (decisions["a"].dataset, decisions["a"].benchmark) == ("ds-davis", "bench")
    assert decisions["d"].dataset is None  # a value with no reading keeps what its labels gave


def test_records_writes_the_listed_data_only_when_switched_on(linked, monkeypatch):
    inputs, _ = read_inputs()
    asked: list = []
    kiba = data_records.entry_id("dataset", "KIBA")

    def build(doc, *args, data=None, **kwargs):
        asked.append(data)
        found = [data(r) for r in doc["records"]] if data else []
        target = next((f["data"] for f in found if f), "src-x")
        rows = [
            {
                "id": "ev1",
                "kind": "evaluation",
                "name": "e",
                "status": "needs_review",
                "links": [{"relation": "system", "target_id": "src-x"}, {"relation": "data", "target_id": target}],
            },
            {
                "id": "r1",
                "kind": "result",
                "name": "r",
                "status": "needs_review",
                "links": [{"relation": "evaluation", "target_id": "ev1"}],
            },
        ]
        return {"records": rows, "entity_requests": [], "metric_requests": [], "counts": {"written": 1}, "fates": []}

    linked.settings.update(
        writer=lambda: types.SimpleNamespace(build=build, Vocab=lambda: "V", WRITER="kb/intake/records.py"),
        session=lambda cap: types.SimpleNamespace(spent=0.0),
        results=lambda preds, title, session: {},
        paper_files=lambda work: [],
        # the store pins one evaluation of the paper, whose result the rebuild holds as r1
        current=lambda: (types.SimpleNamespace(records={"old-1": {"id": "old-1", "links": []}}), {"old-1"}),
        check=lambda: types.SimpleNamespace(
            compare_paper=lambda work_id, rows, old, pins: {"moved_to": {"old-1": ["r1"]}}
        ),
    )
    listed = Cast(work_id="doi:10.1/x", caster="local:m", data=[DataSource(name="KIBA", printed=["T1"])])
    stage = records.RecordsStage()
    off = stage.run(make_work(), {**inputs, "cast": listed}, linked)
    assert asked == [None] and "data_made" not in off.counts and "data_records" not in stage.settings()
    assert data_records.__file__ not in map(str, stage.code_files())
    monkeypatch.setenv("PIPELINE_DATA_RECORDS", "1")
    assert records.data_named() and not records.data_named({"PIPELINE_DATA_RECORDS": "off"})
    assert stage.settings()["data_records"] == "on" and data_records.__file__ in map(str, stage.code_files())
    on = stage.run(make_work(), {**inputs, "cast": listed}, linked)
    assert on.pinned_mixes_data == [] and on.counts["pinned_mixes_data"] == 0
    assert isinstance(on, RecordBatch) and on.counts["data_made"] == 1 and on.counts["values_on_named_data"] >= 1
    written = {r.id: r for r in on.records}
    assert written[kiba].kind == "dataset" and written[kiba].attributes["promoted_by"].startswith(
        "kb/intake/records.py"
    )
    scored = stage.evaluate(make_work(), on, inputs, linked)
    assert scored.metrics["evaluations_without_whole"] == 0 and scored.metrics["data_made"] == 1
    # no list, nothing asked
    stage.run(make_work(), {**inputs, "cast": Cast(work_id="doi:10.1/x")}, linked)
    assert asked[-1] is None
    lost = RecordBatch(work_id="doi:10.1/x", records=[r for r in on.records if r.id != kiba])
    assert stage.evaluate(make_work(), lost, inputs, linked).status == "fail"


def test_a_figure_whose_subjects_are_no_systems_reports_the_papers_one_own_system():
    def value(pred_id, labels, figure=None, **more):
        return {"pred_id": pred_id, "kind": "figure" if figure else "table", "value": "0.9", "labels": labels,
                "file": "a.pdf", "figure_id": figure, "table_ref": None if figure else "T1", **more}  # fmt: skip

    values = [
        value("a", ["Training", "Sensitivity"], "Figure 2", system="Training", reading={"concept": "sensitivity"}),
        value("b", ["All", "Sensitivity"], "Figure 2"),
        value("c", ["OurNet", "AUC"]),
        value("d", ["Cohort size", "n"]),  # a row of a table whose other row names a system
        {"pred_id": "e", "kind": "text", "value": "0.5", "labels": ["overall"]},
        value("f", ["bar 1", "AUC"], "Figure S9"),  # bars nobody named: several systems, for all the paper says
        value("i", ["bar 2", "AUC"], "Figure S9"),
        value("g", ["Validation", "AUC"], "Figure 3"),
        value("h", ["Validation", "F1"], "Figure 3"),
    ]
    extraction = Extraction(work_id="doi:10.1/x", extractor_version="v", records=values)
    members = [{"name": "OurNet", "own": True}, {"name": "OurNet-small", "own": True, "variant_of": "OurNet"},
               {"name": "Baseline"}]  # fmt: skip
    refusals = {"Training": "a cohort, not a system", "validation": "a cohort"}
    cast = Cast(work_id="doi:10.1/x", caster="local:m", members=members, not_systems=refusals)
    held = records.casting.applied(extraction, cast)
    called = {"model-ournet": "OurNet (base)", "method-other": "Spearman"}

    def links(**systems):
        decisions = [{"pred_id": p, "labels": [], "system": systems.get(p)} for p in "abcdefghi"]
        return Links(work_id="doi:10.1/x", paper="p", matcher="resolve", decisions=decisions)

    def given(linked, cast=cast, called=called):
        out, after = records.alone(held, linked, cast, called)
        return {r.pred_id: r for r in out.records}, {d.pred_id: d for d in after.decisions}

    # a figure with a refused label takes the system and the record its named values were linked to
    by, decided = given(links(c="model-ournet"))
    assert by["a"].system == by["b"].system == "OurNet" and by["a"].labels == ["OurNet", "Training", "Sensitivity"]
    assert by["a"].model_extra["cast"] == {"member": "OurNet", "alone": True}
    assert decided["a"].system == decided["b"].system == decided["g"].system == "model-ournet"
    assert decided["a"].named is None and "one own system" in decided["a"].why
    # the table row beside a named row, the text result and the unnamed bars are left as they were
    assert by["d"].system is None and decided["d"].system is None and by["e"].labels == ["overall"]
    assert by["f"].system is None and decided["f"].system is None
    # a value of the figure linked to the system's record by what the paper says is told too
    by, decided = given(links(a="model-ournet"))
    assert by["b"].system == "OurNet" and decided["b"].system == "model-ournet"
    # a record the store calls something else is not the system's: the linked value keeps its figure
    # as it was, and the other figure is a new system under the paper's name
    by, decided = given(links(a="method-other", c="method-other"))
    assert by["a"].system == "Training" and by["b"].system is None
    assert (by["g"].system, decided["g"].system, decided["g"].named) == ("OurNet", None, "OurNet")
    # two records called like the system: neither is chosen
    by, decided = given(links(c="model-ournet", g="model-b"), called={**called, "model-b": "ournet"})
    assert decided["a"].named == "OurNet" and by["g"].system is None
    # a name the link stage read for one value of the figure keeps the figure as it was ...
    read = links()
    read = read.model_copy(update={"decisions": [d.model_copy(update={"named": "X"}) if d.pred_id == "g" else d
                                                 for d in read.decisions]})  # fmt: skip
    assert given(read)[0]["h"].system is None
    # ... unless that name is itself a label the cast refused
    knowing = cast.model_copy(update={"not_systems": {**refusals, "x": "a cohort"}})
    assert given(read, knowing)[0]["h"].system == "OurNet"
    # two own systems, no link decisions, or no refusals: nothing is given
    two = cast.model_copy(update={"members": [*cast.members, cast.members[0].model_copy(update={"name": "Other"})]})
    assert records.alone(held, links(), two)[0] == held and records.alone(held, None, cast) == (held, None)
    assert records.alone(held, links(), cast.model_copy(update={"not_systems": {}}))[0] == held
    # labels refused as numbered places ("bar 1", "bar 2") say nothing of whose values they are
    bars = {"bar 1": "a bar position (same for bar 2)", "auc": "a measure"}  # whatever else is refused there
    bars = cast.model_copy(update={"not_systems": bars})
    by, _ = given(links(), bars)
    assert by["f"].system is None and by["i"].system is None and by["g"].system == "OurNet"
    # a value left with only a refused name starts no system of that name
    lone = read.model_copy(update={"decisions": [d.model_copy(update={"named": "X"}) for d in read.decisions]})
    assert [f["pred_id"] for f in records.unlisted(held, lone, knowing)[1]] == ["a", "b", "d", "e", "f", "i", "g", "h"]
    assert records.unlisted(held, lone, cast)[1] == []


def test_link_stage_unlocks_fuzzy_dense_glinker_and_expands_mentions(ctx, monkeypatch):
    from kb.pipeline.contracts import ExtractedValue, Extraction, Mention, Mentions
    from kb.pipeline.stages.link import MATCHERS, LinkStage

    for name in ("fuzzy", "dense", "glinker"):
        assert name in MATCHERS
    monkeypatch.setenv("PIPELINE_LINK_MATCHER", "fuzzy")
    cat = type("C", (), {"store": type("S", (), {"records": {}, "paper_of": {}})()})()
    seen_labels: list[list[str]] = []
    monkeypatch.setitem(
        legacy.module("link_match").MATCHERS,
        "fuzzy",
        lambda item, c: seen_labels.append(item["labels"]) or {"system": None, "why": "fuzzy"},
    )
    ctx.settings["catalogue"] = lambda: cat
    ctx.settings["benchmark_items"] = lambda: {}
    ext = Extraction(
        work_id="doi:10.1/a",
        extractor_version="v",
        records=[ExtractedValue(pred_id="p1", kind="table", value="0.9", labels=["AG", "AUC"])],
    )
    mentions_out = Mentions(
        work_id="doi:10.1/a",
        mentions=[Mention(by="abbreviation", place="p1", role="body", text="AG", long="AlphaGenome")],
    )
    out = LinkStage().run(make_work(), {"extract": ext, "mentions": mentions_out}, ctx)
    assert out.matcher == "fuzzy"
    assert "AlphaGenome" in seen_labels[0]
    # Verify writer_rules.score receives continued document when Structured is present (covers link.py:555)
    from kb.pipeline import writer_rules
    from kb.pipeline.contracts import Structured
    from kb.pipeline.structure.model import Document, Parser

    seen_docs: list = []
    monkeypatch.setattr(writer_rules, "score", lambda w, e, c, document=None: seen_docs.append(document) or {})
    doc = Document(work_id="doi:10.1/a", parser=Parser(name="t", version="1"), files=[])
    LinkStage().evaluate(
        make_work(),
        out,
        {"extract": ext, "structure": Structured(document=doc)},
        ctx,
    )
    assert len(seen_docs) == 1 and seen_docs[0] is not None

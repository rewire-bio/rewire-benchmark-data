"""`pipeline serve`: every stage's stored output reachable through one read-only server."""

from __future__ import annotations

import asyncio
import gzip
import json

import pytest

from kb.pipeline import cli, serve
from kb.pipeline.contracts import Envelope
from kb.pipeline.stage import Skip
from kb.pipeline.stages import served as default
from kb.pipeline.store import INDEX_FILE, Store
from kb.pipeline.structure import store as source_store

from .conftest import SHA, XML, make_work

PAPER = "doi:10.1/x"
OTHER = "doi:10.1/Other_Paper"


def envelope(work_id, stage, payload, *, version="v1", at="2026-12-24T00:00:00Z", status="ok"):
    return Envelope(stage=stage, version=version, work_id=work_id, input_sha256="0" * 64, status=status,
                    created_at=at, payload=payload, eval={"status": "measured", "metrics": {"n": 1}})  # fmt: skip


FOLDER = {s.name: s.folder for s in default()}


def put(root, work_id, stage, payload, **more):
    """Store an output where its stage keeps it (a stage's folder is not always its name)."""
    return Store(root).write(FOLDER[stage], envelope(work_id, stage, payload, **more))


def document(work_id=PAPER):
    return source_store.build(work_id, [(SHA, "article-xml", "article.xml", XML)]).model_dump(mode="json")


def value(pred_id, text, labels, table="Table 1"):
    return {
        "pred_id": pred_id,
        "kind": "table",
        "value": text,
        "table_ref": table,
        "labels": labels,
        "system": labels[0],
    }


@pytest.fixture
def root(tmp_path):
    """Two papers. The first has every stage; the second only an archive check and an older and a newer extraction."""
    work = make_work(PAPER).model_dump()
    payloads = {
        "archive": {"work": work, "checks": []},
        "structure": {"document": document()},
        "mentions": {"work_id": PAPER, "mentions": [
            {"by": "tagger", "place": "p1", "role": "body", "text": "Model  A", "kind": "system"},
            {"by": "tagger", "place": "p9", "role": "references", "text": "Cited Thing", "kind": "system"},
            {"by": "abbreviation", "place": "p1", "role": "body", "text": "AUROC", "long": "area under the curve"},
        ]},
        "extract": {"work_id": PAPER, "extractor_version": "e1", "records": [
            value("v1", "0.91", ["A", "AUROC"]), value("v2", "0.80", ["B", "AUROC"]),
            value("v3", "12", ["Samples"], table="Table 2"),
        ]},
        "read": {"work_id": PAPER, "tables": [{"table": "t1", "reports_results": True, "what": "x" * 400,
                                              "blocks": []}]},
        "cast": {"work_id": PAPER, "members": [{"name": "Model A", "printed": ["A"]}],
                 "data": [{"name": "ClinVar", "kind": "dataset", "printed": []}, {"name": "BEND", "kind": ""}]},
        "link": {"work_id": PAPER, "paper": "src-x", "matcher": "ranked", "decisions": [
            {"pred_id": "v1", "labels": ["A", "AUROC"], "system": "model-a", "named": "Model A", "why": "name"},
            {"pred_id": "v2", "labels": ["B", "AUROC"]},
        ]},
        "records": {"work_id": PAPER, "records": [
            {"id": "model-a", "kind": "model", "name": "Model A", "status": "needs_review"},
            {"id": "r1", "kind": "result", "name": "A AUROC", "status": "needs_review"},
        ], "fates": [{"pred_id": "v1", "fate": "written", "result": "r1"}, {"fate": "no pred id"}]},
        "compare": {"work_id": PAPER, "pinned": {"reproduced": 1}},
        "rows": {"work_id": PAPER, "schema_name": "scores", "schema_sha256": "0" * 64, "rows": [
            {"table": "score", "source_table": "t1", "region": 0, "fields": {
                "value": {"value": "0.91"}, "tool": {"value": "Tool Q"},
                "data": {"value": "Set F", "origin": "figure", "records": ["v1"]}}},
            {"table": "score", "source_table": "t1", "region": 0, "fields": {"value": {"value": "0.80"}}},
            {"table": "tool", "source_table": "t1", "region": 1, "fields": {"name": {"value": "Tool Q"}}},
        ]},
    }  # fmt: skip
    for stage, payload in payloads.items():
        put(tmp_path, PAPER, stage, payload)
    put(tmp_path, OTHER, "archive", {"work": make_work(OTHER).model_dump() | {"title": "Second"}})
    put(tmp_path, OTHER, "extract", {"work_id": OTHER, "extractor_version": "e0", "records": []}, version="v0")
    newer = {"work_id": OTHER, "extractor_version": "e1", "records": [value("o1", "0.5", ["Model A"])]}
    put(tmp_path, OTHER, "extract", newer, at="2026-12-24T01:00:00Z")
    put(tmp_path, OTHER, "extract", {"work_id": OTHER}, version="v2", at="2026-12-24T02:00:00Z", status="skipped")
    (tmp_path / "derived" / "runs").mkdir()
    return tmp_path


@pytest.fixture
def derived(root):
    return serve.Derived(root)


def test_rule_every_stage_of_the_pipeline_is_served(derived):
    """Rule P12: the server takes its stages from the pipeline's own list, and serves each one's output."""
    assert list(derived.stages) == [s.name for s in default()]
    seen = derived.overview()
    assert [s["stage"] for s in seen["stages"]] == [s.name for s in default()]
    assert all(s["holds"] and s["papers"] == (2 if s["stage"] in ("archive", "extract") else 1) for s in seen["stages"])
    assert seen["papers"] == 2 and seen["folders_not_served"] == ["runs"]
    for stage in default():
        out = derived.output(PAPER, stage.name)
        assert out["version"] == "v1" and ("value" in out or "outline" in out)


def test_papers_are_found_by_id_title_and_stage(derived):
    assert [p["work_id"] for p in derived.papers()["papers"]] == [OTHER, PAPER]
    assert derived.papers("second")["papers"] == [
        {"work_id": OTHER, "title": "Second", "stages": ["archive", "extract"]}
    ]
    assert [p["work_id"] for p in derived.papers(stage="link")["papers"]] == [PAPER]
    assert derived.papers(limit=1, offset=1) == {
        "papers": [{"work_id": PAPER, "title": "A paper", "stages": [s.name for s in default()]}],
        "total": 2, "offset": 1, "limit": 1,
    }  # fmt: skip
    with pytest.raises(serve.NotServed, match="no stage named"):
        derived.papers(stage="nope")


def test_a_paper_shows_each_stage_and_what_it_holds(derived):
    seen = derived.paper(PAPER.upper())  # an id is found in any letter case
    assert seen["work_id"] == PAPER and seen["title"] == "A paper" and seen["files"][0]["sha256"] == SHA
    by = {s["stage"]: s for s in seen["stages"]}
    assert by["extract"]["holds"] == {"records": 3} and by["structure"]["holds"]["document.tables"] == 1
    assert by["link"]["eval"]["metrics"] == {"n": 1}
    other = derived.paper(OTHER)
    # the newest output that ended ok is the one served; a later skipped one and the older one are listed
    assert [(s["stage"], s["version"], s["other_versions"]) for s in other["stages"]] == [
        ("archive", "v1", []),
        ("extract", "v1", ["v0", "v2"]),
    ]
    with pytest.raises(serve.NotServed, match="Call papers"):
        derived.paper("doi:10.1/unknown")


def test_output_walks_into_a_payload_and_pages_lists(derived):
    out = derived.output(PAPER, "extract", "/records", limit=2, offset=1)
    assert [v["pred_id"] for v in out["value"]] == ["v2", "v3"] and out["total"] == 3 and out["path"] == "/records"
    assert derived.output(PAPER, "extract", "records/0/labels/1")["value"] == "AUROC"
    assert derived.output(OTHER, "extract", version="v0")["value"]["extractor_version"] == "e0"
    with pytest.raises(serve.NotServed, match="keys extractor_version, records, work_id"):
        derived.output(PAPER, "extract", "/nope")
    with pytest.raises(serve.NotServed, match="3 items"):
        derived.output(PAPER, "extract", "/records/7")
    with pytest.raises(serve.NotServed, match="single value"):
        derived.output(PAPER, "extract", "/work_id/x")
    with pytest.raises(serve.NotServed, match="no version v9"):
        derived.output(PAPER, "extract", version="v9")
    with pytest.raises(serve.NotServed, match="it has archive, extract"):
        derived.output(OTHER, "link")
    with pytest.raises(serve.NotServed, match="no stage named"):
        derived.output(PAPER, "nope")


def test_a_part_too_long_to_send_comes_back_as_its_outline(derived, monkeypatch):
    monkeypatch.setattr(serve, "MAX_CHARS", 300)
    out = derived.output(PAPER, "structure")
    assert "value" not in out and out["too_long"]
    assert out["outline"]["document"]["tables"] == {"items": 1, "first": "object, 9 keys"}
    assert derived.output(PAPER, "read", "/tables/0")["outline"]["what"] == "text, 400 characters"
    assert serve.outline([]) == {"items": 0} and serve.outline([[1]], 1) == {"items": 1, "first": {"items": 1}}
    assert serve.step({"a/b": {"~": 1}}, "a~1b") == {"~": 1}


def test_values_join_the_extraction_to_its_links_and_fates(derived):
    seen = derived.values(PAPER)
    assert seen["total"] == 3 and seen["linked"] and seen["written"]
    first, second, third = seen["values"]
    assert first["link"] == {"system": "model-a", "named": "Model A", "why": "name"}
    assert first["fate"] == {"fate": "written", "result": "r1"} and first["as_extracted"] == {"system": "A"}
    assert second["link"] == {} and second["fate"] is None and third["link"] is None
    assert [v["pred_id"] for v in derived.values(PAPER, text="auroc")["values"]] == ["v1", "v2"]
    assert [v["pred_id"] for v in derived.values(PAPER, table="Table 2")["values"]] == ["v3"]
    other = derived.values(OTHER)
    assert other["total"] == 1 and not other["linked"] and not other["written"]


def test_the_source_store_is_read_with_addresses(derived):
    tables = derived.source_tables(PAPER)["tables"]
    assert [(t["id"], t["label"], t["rows"], t["cols"]) for t in tables] == [("t1", "Table 1", 3, 2)]
    assert derived.source_tables(PAPER, "nothing")["tables"] == []
    assert "r2 | A | 0.91" in derived.source_table(PAPER, "t1")["grid"]
    cells = derived.source_cells(PAPER, "t1", "0.91")
    assert cells["total"] == 1 and cells["cells"][0]["ref"] == "t1!r2c2"
    assert cells["cells"][0]["address"]["file"] == SHA and cells["cells"][0]["address"]["exact"] == "0.91"
    cell = derived.source_cell(PAPER, " t1!r2c2 ")
    assert cell["text"] == "0.91" and cell["columns"] == ["AUROC"] and cell["rows"] == ["A"]
    assert cell["address"] == cells["cells"][0]["address"]
    found = derived.source_find(PAPER, "AUROC reached")["passages"]
    assert found[0]["text"].startswith("Model A reached") and found[0]["address"]["file"] == SHA
    with pytest.raises(serve.NotServed, match="not a cell"):
        derived.source_cell(PAPER, "t1")
    with pytest.raises(serve.NotServed, match="no cell at row 9"):
        derived.source_cell(PAPER, "t1!r9c9")
    with pytest.raises(serve.NotServed, match="no stored structure output"):
        derived.source_tables(OTHER)


def test_search_databases_are_kept_in_memory_and_only_a_few(derived, root, monkeypatch, tmp_path_factory):
    """The machine that holds the roots has little free disk: serving a paper's store leaves no file behind."""
    monkeypatch.setattr(serve, "INDEXES_KEPT", 1)
    scratch = tmp_path_factory.mktemp("scratch")
    monkeypatch.setattr(serve.tempfile, "tempdir", str(scratch))
    put(root, OTHER, "structure", {"document": document(OTHER)})
    first = derived.index(PAPER)
    assert derived.index(PAPER) is first and derived.source_tables(PAPER)["tables"]
    derived.source_tables(OTHER)
    assert list(derived._indexes) == [("v1", OTHER)] and list(scratch.iterdir()) == []
    assert derived.index(PAPER) is not first  # built again when it is asked for again
    assert derived.source_find(PAPER, "AUROC")["passages"]


def test_search_finds_a_name_across_papers_and_stages(derived):
    found = derived.search("model a")
    top = found["names"][0]
    assert top["name"] == "Model A" and top["papers"] == 2 and top["work_ids"] == [OTHER, PAPER]
    assert {(n["kind"], tuple(n["stages"])) for n in found["names"]} == {
        ("system", ("cast", "extract", "mentions")),
        ("label", ("extract",)),
        ("named system", ("link",)),
        ("system record", ("link",)),  # the record id model-a holds both words
        ("model", ("records",)),
    }
    assert not found["cut"] and found["total"] == 5
    assert [n["kind"] for n in derived.search("model a", stage="link")["names"]] == ["named system", "system record"]
    assert derived.search("model-a", stage="link", limit=1, offset=1)["names"][0]["kind"] == "system record"
    assert {n["name"]: n["kind"] for n in derived.search("clinvar")["names"] + derived.search("BEND")["names"]} == {
        "ClinVar": "dataset",
        "BEND": "dataset",
    }
    assert derived.search("AUROC", stage="mentions")["names"][0]["kind"] == "abbreviation"
    # reference lists are left out, and a result record is not a name
    assert derived.search("cited")["names"] == [] and derived.search("A AUROC", stage="records")["names"] == []
    with pytest.raises(serve.NotServed, match="not one of them"):
        derived.search("x", stage="structure")
    with pytest.raises(serve.NotServed, match="some words"):
        derived.search("  ")


def test_a_root_that_is_still_being_written_stays_current(derived, root):
    assert derived.search("newcomer")["names"] == [] and derived.listing() is derived.listing()
    third = "doi:10.1/third"
    put(root, third, "archive", {"work": make_work(third).model_dump() | {"title": "T"}})
    late = {"work_id": third, "members": [{"name": "Newcomer"}]}
    put(root, third, "cast", late, at="2026-12-25T00:00:00Z")
    assert derived.papers("third")["papers"][0]["title"] == "T"
    assert derived.search("newcomer")["names"][0]["work_ids"] == [third]


def test_folders_from_before_the_index_and_older_file_names_are_read(tmp_path):
    store = Store(tmp_path)
    path = store.write("extract", envelope(PAPER, "extract", {"work_id": PAPER, "records": []}))
    (path.parent / INDEX_FILE).unlink()
    path.rename(store.legacy_path("extract", "v1", PAPER))
    (path.parent / "_version.json").write_text("{}")
    (path.parent / "notes.json").write_text('{"not": "an output"}')
    served = serve.Derived(tmp_path)
    assert served.paper(PAPER)["stages"][0]["holds"] == {"records": 0} and served.paper(PAPER)["title"] == ""
    assert serve.Derived(tmp_path / "empty").overview()["papers"] == 0


def test_an_output_the_index_does_not_name_is_still_served(tmp_path):
    """Each machine that fills a folder appends to its own copy of the index, so one copy can be short."""
    put(tmp_path, PAPER, "records", {"work_id": PAPER, "records": []})
    served = serve.Derived(tmp_path)
    assert served.overview()["papers"] == 1
    path = put(tmp_path, OTHER, "records", {"work_id": OTHER, "records": []})
    index = path.parent / INDEX_FILE
    index.write_text(index.read_text().splitlines()[0] + "\n")
    assert sorted(p["work_id"] for p in served.papers()["papers"]) == sorted([PAPER, OTHER])
    assert served.output(OTHER, "records")["value"]["records"] == []


def gz(path):
    path.with_name(path.name + ".gz").write_bytes(gzip.compress(path.read_bytes()))
    path.unlink()


def test_outputs_gzipped_to_save_room_are_still_served(tmp_path):
    """Old version folders are gzipped file by file on the machine that holds the roots."""
    first = put(tmp_path, PAPER, "records", {"work_id": PAPER, "records": []}, version="v0")
    gz(first)
    gz(first.parent / INDEX_FILE)
    second = put(tmp_path, OTHER, "records", {"work_id": OTHER, "records": []}, version="v1")
    gz(second)
    (second.parent / INDEX_FILE).unlink()
    served = serve.Derived(tmp_path)
    assert (
        served.output(PAPER, "records")["version"] == "v0" and served.output(OTHER, "records")["value"]["records"] == []
    )
    third = put(tmp_path, "doi:10.1/gone", "records", {"work_id": "doi:10.1/gone", "records": []}, version="v0")
    third.unlink()
    with pytest.raises(serve.NotServed, match="listed but its file is gone"):
        served.output("doi:10.1/gone", "records")


def test_a_record_is_served_as_it_is_stored(derived):
    whole = derived.output(PAPER, "records")
    assert whole["value"]["records"][0] == {
        "id": "model-a",
        "kind": "model",
        "name": "Model A",
        "status": "needs_review",
    }
    assert derived.output(PAPER, "records", "/fates")["value"][0] == {
        "pred_id": "v1",
        "fate": "written",
        "result": "r1",
    }


def test_rule_only_stage_folders_are_read(derived, root):
    """Rule P13: an answer key or a run's trace kept under the root is reached by no tool."""
    secret = "SECRETKEYVALUE"
    for folder in ("gold", "derived/gold", "derived/runs", "derived/extract"):
        (root / folder).mkdir(parents=True, exist_ok=True)
        (root / folder / "key.json").write_text(json.dumps({"work_id": PAPER, "answer": secret}))
    (root / "derived" / "extract" / "key.jsonl").write_text(json.dumps({"work_id": PAPER, "answer": secret}) + "\n")
    before = sorted(p for p in root.rglob("*") if p.is_file())
    seen = [derived.overview(), derived.papers(), derived.paper(PAPER), derived.values(PAPER), derived.search("answer")]
    seen += [derived.search(secret), derived.source_find(PAPER, "AUROC"), derived.source_tables(PAPER)]
    seen += [derived.output(PAPER, s.name) for s in default()]
    assert secret not in json.dumps(seen) and "gold" in derived.overview()["folders_not_served"]
    for name in ("gold", "runs", "../gold", "key"):
        with pytest.raises(serve.NotServed):
            derived.output(PAPER, name)
    with pytest.raises(serve.NotServed):
        derived.paper("key")
    assert sorted(p for p in root.rglob("*") if p.is_file()) == before  # and nothing under the root was written


def call(server, name, args):
    return call_tool(server, name, args)


def call_tool(server, name, args):
    async def go():
        return await server.call_tool(name, args)

    return asyncio.run(go())


def text_of(result):
    content = result[0] if isinstance(result, tuple) else getattr(result, "content", result)
    return json.loads(content[0].text)


def test_the_server_offers_each_tool_read_only_and_reports_a_callers_mistake(derived):
    server = serve.build_server(derived)
    tools = asyncio.run(server.list_tools())
    assert sorted(t.name for t in tools) == sorted([
        "overview", "papers", "paper", "output", "values", "rows", "source_tables", "source_table", "source_cells",
        "source_cell", "source_find", "search", "corpus_names", "corpus_name", "corpus_together", "same_as",
        "archive_overview", "archive_works", "archive_work", "archive_files", "tables_overview", "table_rows", "query",
    ])  # fmt: skip
    assert all(t.annotations.read_only_hint and t.description for t in tools)
    assert text_of(call(server, "overview", {}))["papers"] == 2
    assert text_of(call(server, "papers", {"query": "second"}))["total"] == 1
    assert text_of(call(server, "paper", {"work_id": PAPER}))["title"] == "A paper"
    assert text_of(call(server, "output", {"work_id": PAPER, "stage": "cast", "path": "/members"}))["total"] == 1
    assert text_of(call(server, "values", {"work_id": PAPER, "text": "0.91"}))["total"] == 1
    assert text_of(call(server, "source_tables", {"work_id": PAPER}))["tables"][0]["id"] == "t1"
    assert "0.80" in text_of(call(server, "source_table", {"work_id": PAPER, "table": "t1"}))["grid"]
    assert text_of(call(server, "source_cells", {"work_id": PAPER, "table": "t1", "text": "B"}))["total"] == 1
    assert text_of(call(server, "source_cell", {"work_id": PAPER, "ref": "t1!r3c2"}))["text"] == "0.80"
    assert text_of(call(server, "source_find", {"work_id": PAPER, "query": "AUROC"}))["passages"]
    assert text_of(call(server, "search", {"text": "Model A"}))["total"] == 5
    with pytest.raises(Exception, match="no stage named"):
        call(server, "output", {"work_id": PAPER, "stage": "nope"})


def test_rule_the_text_of_archived_files_is_served_on_this_machine_only(root, monkeypatch):
    """Rule P13: extracted data may be served to anyone; what the archived files print may not."""
    assert serve.loopback("localhost") and serve.loopback("127.0.0.1") and serve.loopback("::1")
    assert not serve.loopback("0.0.0.0") and not serve.loopback("example.org") and not serve.loopback("192.168.1.4")
    public = serve.Derived(root, text=False)
    names = [s.name for s in default() if s.name != "structure"]
    assert list(public.stages) == names and [s["stage"] for s in public.overview()["stages"]] == names
    assert "structure" in public.overview()["folders_not_served"]
    assert "structure" not in public.paper(PAPER)["stages"] and public.values(PAPER)["total"] == 3
    # an eval is scored against answer keys, so a host others can reach does not show it
    assert all(s["eval"] is None for s in public.paper(PAPER)["stages"])
    assert public.search("model a")["total"] == 5
    for call in (lambda: public.output(PAPER, "structure"), lambda: public.source_tables(PAPER),
                 lambda: public.source_find(PAPER, "AUROC")):  # fmt: skip
        with pytest.raises(serve.NotServed):
            call()
    offered = {t.name for t in asyncio.run(serve.build_server(public).list_tools())}
    assert offered == {"overview", "papers", "paper", "output", "values", "search", "rows", "corpus_names",
                       "corpus_name", "corpus_together", "same_as", "archive_overview", "archive_works", "archive_work",
                       "archive_files", "tables_overview", "table_rows"}  # fmt: skip
    ran = []

    class Server:
        def run(self, transport, **more):
            ran.append((transport, more))

    def build(derived, index=None):
        ran.append(derived.text)
        return Server()

    monkeypatch.setattr(serve, "build_server", build)
    assert cli.main(["serve", "--root", str(root)]) == 0
    assert cli.main(["serve", "--root", str(root), "--transport", "streamable-http", "--port", "9"]) == 0
    assert cli.main(["serve", "--root", str(root), "--transport", "streamable-http", "--host", "0.0.0.0"]) == 0
    assert ran == [
        True, ("stdio", {}),
        True, ("streamable-http", {"host": "127.0.0.1", "port": 9}),
        False, ("streamable-http", {"host": "0.0.0.0", "port": 8765}),
    ]  # fmt: skip


TOLD = {"value": "Tool R", "given": True, "quoted_in": "p4"}


def test_rows_of_a_schema_are_served_across_papers(root):
    """The rows a run given --schema wrote: what there is, one table's rows, and the names in them."""
    older = {
        "work_id": OTHER,
        "schema_name": "scores",
        "rows": [{"table": "score", "fields": {"value": {"value": "1"}}}],
    }
    newer = {"work_id": OTHER, "schema_name": "scores", "rows": [
        {"table": "score", "source_table": "t2", "fields": {"value": {"value": "0.5"}, "tool": TOLD}},
    ]}  # fmt: skip
    put(root, OTHER, "rows", older, version="v0")
    put(root, OTHER, "rows", newer, at="2026-12-24T01:00:00Z")
    put(root, OTHER, "rows", {"work_id": OTHER}, version="v2", at="2026-12-24T02:00:00Z", status="skipped")
    derived = serve.Derived(root)
    # two schema files can share a name: each is listed by its sha256, with the papers that have its rows
    assert derived.rows() == {"schemas": [
        {"schema": "scores", "schema_sha256": "", "tables": {"score": 1}, "papers": 1, "work_ids": [OTHER]},
        {"schema": "scores", "schema_sha256": "0" * 64, "tables": {"score": 2, "tool": 1}, "papers": 1,
         "work_ids": [PAPER]},
    ]}  # fmt: skip
    assert derived.rows(schema="other") == {"schemas": []}
    assert derived.rows(schema_sha256="0" * 64, table="score")["total"] == 2
    assert "stored" not in derived.rows(table="score")["rows"][0]
    assert derived.rows(table="score", work_id=OTHER, stored=True)["rows"][0]["stored"] == newer["rows"][0]["fields"]
    seen = derived.rows(table="score")
    assert seen["total"] == 3 and [r["work_id"] for r in seen["rows"]] == [OTHER, PAPER, PAPER]
    assert seen["rows"][0]["fields"] == {"value": "0.5", "tool": "Tool R"} and seen["rows"][0]["version"] == "v1"
    assert seen["rows"][0]["given_as_text"] == {"tool": "p4"} and seen["rows"][1]["given_as_text"] == {}
    assert seen["rows"][1]["not_from_a_cell"] == {"data": "figure"} and seen["rows"][2]["not_from_a_cell"] == {}
    assert [r["row"] for r in derived.rows(table="score", text="tool q")["rows"]] == [0]
    assert derived.rows(table="score", work_id=OTHER.upper(), limit=1)["rows"][0]["source_table"] == "t2"
    assert derived.rows(schema="scores", table="tool")["rows"][0]["fields"] == {"name": "Tool Q"}
    found = derived.search("tool", stage="rows")["names"]
    assert {(n["kind"], n["name"]) for n in found} >= {("score.tool", "Tool Q"), ("tool.name", "Tool Q")}
    assert not derived.search("0.91", stage="rows")["names"]  # a number is not a name
    # the stage that reads stored rows writes none
    stored = serve.served_stages()[-1]
    assert (stored.name, stored.code_files(), stored.version()) == ("rows", [], "stub")
    with pytest.raises(Skip):
        stored.run(make_work(), {}, None)
    assert stored.evaluate(make_work(), None, {}, None).status == "measured"
    server = serve.build_server(derived)
    assert text_of(call_tool(server, "rows", {"table": "score", "text": "Tool R"}))["total"] == 1


def tagged(place, text, kind="dataset", by="tagger", **more):
    return {"by": by, "place": place, "role": "body", "text": text, "kind": kind, **more}


def test_the_names_of_the_whole_archive_are_counted_and_read_one_at_a_time(tmp_path):
    """The corpus tools: frequent names with and without a record, one name's spellings, places and
    near names, and what it is printed beside."""
    xml = XML.replace(b"</body>", b"<p>We test on the Protein Data Bank (PDB) with Model A.</p></body>")
    doc = source_store.build(PAPER, [(SHA, "article-xml", "article.xml", xml)]).model_dump(mode="json")
    place = next(p["id"] for p in doc["passages"] if "Protein Data Bank" in p["text"])
    put(tmp_path, PAPER, "structure", {"document": doc})
    put(tmp_path, PAPER, "mentions", {"work_id": PAPER, "mentions": [
        tagged(place, "Protein Data Bank"), tagged(place, "PDB"),
        tagged(place, "PDB", by="abbreviation", kind="", long="Protein Data Bank"),
        tagged(place, "Model A", by="record", kind="system", records=["model-a"]),
        tagged(place, "Model A", kind="system"), tagged(place, "Reworded Name"),
        {**tagged("p9", "Cited Set"), "role": "references"},
    ]})  # fmt: skip
    put(tmp_path, OTHER, "mentions", {"work_id": OTHER, "mentions": [
        tagged("p2", "the PDB"), tagged("p2", "PDBbind"), tagged("p2", "Model-A", kind="system"),
        tagged("p3", "accuracy", kind="metric"), tagged("p3", "(1)"), tagged("p2", "EVE", kind="system"),
        tagged("p2", "Unlisted Model", by="record", kind="system", records=["gone"]),
    ]})  # fmt: skip
    held = {"modela": {("model-a", "system"): "Model A"}, "pdbjespersen": {("d-1", "dataset"): "PDB-Jespersen"}}
    served = serve.Derived(tmp_path, record_names=lambda: held)

    listed = served.corpus_names()
    assert [(n["name"], n["papers"], n["held_by_a_record"]) for n in listed["names"]] == [
        ("PDB", 2, False), ("Model A", 2, True),
    ]  # fmt: skip
    assert [n["key"] for n in served.corpus_names(record="without")["names"]] == ["proteindatabank"]
    assert served.corpus_names(min_papers=1, kind="metric")["names"][0]["name"] == "accuracy"
    assert not served.corpus_names(min_papers=1, kind="metric", proper=True)["names"]
    assert served.corpus_names(text="pdb", min_papers=1)["total"] == 1  # PDBbind: PDB itself counts as its long form
    assert not served.corpus_names(text="cited", min_papers=1)["names"]  # reference lists are left out

    one = served.corpus_name("PDB")
    assert one["key"] == "proteindatabank" and one["papers"] == 2 and one["kinds"] == {"dataset": 3}
    assert {s["text"] for s in one["spellings"]} == {"Protein Data Bank", "PDB", "the PDB"}
    assert one["long_forms"] == [{"long": "Protein Data Bank", "papers": 1}]
    assert "We test on the Protein Data Bank" in one["places"][1]["printed"] and "printed" not in one["places"][0]
    assert "printed" not in served.corpus_name("Reworded Name")["places"][0]  # the passage does not hold the span
    assert served.corpus_name("pdbbind")["near_records"] == []
    assert [r["record"] for r in served.corpus_name("Model A")["records"]] == ["model-a"]
    # the store holds only the short form: the name counted under the long form still shows the record
    short = serve.Derived(tmp_path, record_names=lambda: {"pdb": {("d-pdb", "dataset"): "PDB"}})
    assert short.corpus_names(text="protein")["names"][0]["held_by_a_record"]
    assert [r["record"] for r in short.corpus_name("Protein Data Bank")["records"]] == ["d-pdb"]
    near = served.corpus_name("PDBbind")
    assert near["near_names"] == [] and near["papers"] == 1

    # same_as: a second spelling, a defined short form and its long form, each with what says so
    same = {e["name"]: e for e in served.same_as("Protein Data Bank")["same"]}
    assert same["PDB"]["score"] == 0.95 and "short form" in same["PDB"]["evidence"]
    assert served.same_as("PDB")["same"][0] == {
        "name": "the PDB", "record": "", "score": 1.0, "papers": 1,
        "evidence": "the same spelling but for case, spacing and punctuation",
    }  # fmt: skip
    long = {e["name"]: e for e in served.same_as("PDB")["same"]}["Protein Data Bank"]
    assert long["score"] == 0.95 and "short form" in long["evidence"]
    assert [e["name"] for e in served.same_as("model a")["same"]] == ["Model A", "Model-A"]
    assert served.same_as("Model-A", limit=1)["same"][0]["record"] == "model-a"  # the record's own name comes first
    # a kind the records are not of leaves the record out; a word that is no kind is ignored
    assert all(not e["record"] for e in served.same_as("Model-A", kind="dataset")["same"])
    assert served.same_as("Model-A", kind="method") == served.same_as("Model-A", kind="whatever")
    assert served.same_as("Nobody Prints This") == {"name": "Nobody Prints This", "same": []}
    # the store holds only the short form: the long form reaches the record and its name
    assert short.same_as("Protein Data Bank")["same"][0]["evidence"] == "the dataset record d-pdb holds both names"

    beside = served.corpus_together("Protein Data Bank")
    assert {b["name"]: b["papers_together"] for b in beside["together"]} == {
        "Model A": 2, "EVE": 1, "PDBbind": 1, "Reworded Name": 1,
    }  # fmt: skip
    assert beside["together"][0]["name"] == "Model A"
    assert [b["name"] for b in served.corpus_together("PDB", kind="system")["together"]] == ["Model A", "EVE"]
    assert len(served.corpus_together("PDB", limit=1)["together"]) == 1
    # a name too short to search inside others lists no near names
    assert served.corpus_name("EVE")["near_names"] == [] and served.corpus_name("EVE")["near_records"] == []
    # another stage's output does not rebuild the database; a new mentions output does
    built = served.corpus()
    put(tmp_path, OTHER, "cast", {"work_id": OTHER, "members": [], "data": []})
    assert served.corpus() is built
    put(tmp_path, "doi:10.1/third", "mentions", {"work_id": "doi:10.1/third", "mentions": [tagged("p1", "PDB")]})
    assert served.corpus() is not built and served.corpus_name("PDB")["papers"] == 3
    for call in (lambda: served.corpus_name("nothing"), lambda: served.corpus_together("nothing"),
                 lambda: served.corpus_names(record="maybe")):  # fmt: skip
        with pytest.raises(serve.NotServed):
            call()
    assert serve.Derived(tmp_path, text=False, record_names=lambda: held).corpus_name("PDB")["places"][0].keys() == {
        "work_id", "place", "role", "text",
    }  # fmt: skip
    server = serve.build_server(served)
    assert text_of(call_tool(server, "corpus_names", {"record": "without"}))["total"] == 1
    assert text_of(call_tool(server, "corpus_name", {"name": "PDB"}))["papers"] == 3
    assert text_of(call_tool(server, "corpus_together", {"name": "PDB"}))["together"]


def test_same_as_joins_a_name_and_the_same_name_written_with_a_noun(tmp_path):
    put(tmp_path, PAPER, "mentions", {"work_id": PAPER, "mentions": [
        tagged("p1", "ClinVar"), tagged("p1", "ClinVar database"), tagged("p1", "ClinVar variants"),
        tagged("p1", "ClinVarious"), tagged("p1", "Lone dataset"),
    ]})  # fmt: skip
    served = serve.Derived(tmp_path, record_names=lambda: {})
    assert served.same_as("ClinVar")["same"] == [{
        "name": "ClinVar database", "record": "", "score": 0.9, "papers": 1,
        "evidence": 'the same name written with "database" after it',
    }]  # fmt: skip
    back = served.same_as("ClinVar database")["same"]
    assert [(e["name"], e["evidence"]) for e in back] == [
        ("ClinVar", 'this name is that one written with "database" after it')
    ]
    # a part of the thing is not the thing, and a head nobody prints alone joins nothing
    assert served.same_as("ClinVar variants")["same"] == [] and served.same_as("Lone dataset")["same"] == []


def test_corpus_reads_prebuilt_names_pass_and_cast_keeps_not_systems(tmp_path):
    from kb.pipeline import corpus_pass

    put(tmp_path, PAPER, "mentions", {"work_id": PAPER, "mentions": [tagged("p1", "ClinVar")]})
    corpus_pass.names(tmp_path, lambda: {})
    served = serve.Derived(tmp_path, record_names=lambda: {})
    db = served.corpus()
    assert served.corpus() is db
    assert db.execute("select name from name").fetchall() == [("ClinVar",)]
    cast_names = list(serve._cast({"members": [], "data": [], "not_systems": {"Baseline": "not a tool"}}))
    assert cast_names == [("not a system", "Baseline")]

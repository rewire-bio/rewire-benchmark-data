"""The read API over the archive, the corpus and the derived data, and its HTTP and MCP forms."""

from __future__ import annotations

import asyncio
import json

import pytest
from starlette.requests import Request

from kb.pipeline import api, cli, serve

from . import test_serve
from .test_serve import OTHER, PAPER, call_tool, text_of

root = test_serve.root  # the two papers the serve tests store

OLD = "pmc:PMC1"
FILE = {
    "sha256": "a" * 64,
    "work_id": PAPER,
    "name": "article.xml",
    "path": "archive/x/v1/article.xml",
    "role": "article-xml",
    "media_type": "application/xml",
    "bytes": 10,
    "origin": "publisher",
    "licence": "CC-BY-4.0",
}


def lines(path, rows):
    path.write_text("".join(json.dumps(row) + "\n" for row in rows))


@pytest.fixture
def index(tmp_path):
    folder = tmp_path / "index"
    folder.mkdir()
    lines(folder / "works.jsonl", [
        {"work_id": PAPER, "kind": "article", "title": "A paper", "year": 2025, "roles": ["article-xml", "supplement"],
         "licences": ["CC-BY-4.0"], "flags": [], "code_repositories": [{"url": "https://github.com/a/b"}],
         "also_known_as": [OLD]},
        {"work_id": OTHER, "kind": "dataset", "title": "Second deposit", "year": 2024, "roles": ["data"],
         "licences": [], "flags": ["no-full-text"]},
    ])  # fmt: skip
    lines(folder / "files.jsonl", [
        FILE,
        {**FILE, "sha256": "b" * 64, "name": "s1.csv", "role": "supplement", "media_type": "text/csv", "bytes": 5},
        {**FILE, "sha256": "b" * 64, "work_id": OTHER, "name": "data.csv", "role": "data", "media_type": "text/csv"},
    ])  # fmt: skip
    lines(
        folder / "merged.jsonl",
        [
            {"work_id": OLD, "into": PAPER, "reason": "same paper"},
            {"work_id": "pmc:PMC2", "into": "doi:10.1/gone", "reason": "left the archive"},
        ],
    )
    lines(folder / "withdrawn.jsonl", [{"work_id": PAPER, "sha256": "c" * 64, "name": "all.zip"}])
    (folder / "report.json").write_text(json.dumps({"built_at": "2026-12-25T00:00:00Z"}))
    return folder


def test_the_archive_is_read_from_the_bucket_index(index):
    archive = api.Archive(index)
    seen = archive.overview()
    assert (seen["works"], seen["files"], seen["bytes"], seen["merged_works"], seen["withdrawn_files"]) == (
        2,
        3,
        25,
        2,
        1,
    )
    assert seen["works_by_kind"] == {"article": 1, "dataset": 1} and seen["works_with_code_links"] == 1
    assert seen["files_by_role"] == {"article-xml": 1, "supplement": 1, "data": 1}
    assert seen["last_build"] == {"built_at": "2026-12-25T00:00:00Z"}
    assert [w["work_id"] for w in archive.works()["works"]] == [OTHER, PAPER]
    found = archive.works(query="PAPER 10.1/x")
    assert found["total"] == 1 and found["works"][0] == {
        "work_id": PAPER, "kind": "article", "title": "A paper", "year": 2025, "roles": ["article-xml", "supplement"],
        "licences": ["CC-BY-4.0"], "flags": [], "files": 2, "code_repositories": 1}  # fmt: skip
    for asked, total in (
        ({"kind": "dataset"}, 1),
        ({"role": "supplement"}, 1),
        ({"year": 2024}, 1),
        ({"code": True}, 1),
        ({"kind": "article", "year": 2024}, 0),
        ({"limit": 1, "offset": 1}, 2),
    ):
        assert archive.works(**asked)["total"] == total
    assert archive.files()["total"] == 3 and archive.files(work_id=PAPER.upper())["total"] == 2
    assert [f["work_id"] for f in archive.files(sha256="B" * 64)["files"]] == [OTHER, PAPER]
    assert archive.files(role="data")["total"] == 1 and archive.files(media_type="text/csv")["total"] == 2


def test_rule_a_work_id_is_followed_through_the_merged_list(index):
    """Rule A36: a reader follows a work id through index/merged.jsonl."""
    archive = api.Archive(index)
    work = archive.work(PAPER)
    assert work["title"] == "A paper" and len(work["files"]) == 2 and "asked_as" not in work
    assert work["code_repositories"] == [{"url": "https://github.com/a/b"}]
    assert [w["name"] for w in work["withdrawn_files"]] == ["all.zip"]
    old = archive.work(OLD.upper())
    assert old["work_id"] == PAPER and old["asked_as"] == OLD and old["merged"]["reason"] == "same paper"
    assert archive.work(OTHER)["files"][0]["name"] == "data.csv" and archive.work(OTHER)["withdrawn_files"] == []
    for unknown in ("doi:10.1/none", "pmc:PMC2"):  # the second was merged into a work that is not there
        with pytest.raises(serve.NotServed, match="holds no work"):
            archive.work(unknown)


def test_the_index_is_read_again_after_a_build_and_its_lack_is_said(index, tmp_path):
    archive = api.Archive(index)
    assert archive.overview()["works"] == 2
    lines(index / "works.jsonl", [{"work_id": PAPER, "kind": "article"}])
    (index / "report.json").unlink()
    (index / "merged.jsonl").unlink()
    seen = archive.overview()
    assert (seen["works"], seen["merged_works"], seen["last_build"]) == (1, 0, {})
    assert archive.works()["works"][0]["title"] is None
    for without in (api.Archive(None), api.Archive(tmp_path / "nowhere")):
        with pytest.raises(serve.NotServed, match="--index"):
            without.overview()


def test_rule_the_api_is_the_one_way_in_and_mcp_and_http_add_nothing(root, index):
    """Rule P19: the MCP tools and the HTTP paths are the API's operations, one for one."""
    derived = serve.Derived(root)
    found = api.operations(derived, api.Archive(index))
    server = serve.build_server(derived, index)
    tools = {t.name: t for t in asyncio.run(server.list_tools())}
    listed = api.described(found)
    assert list(tools) == list(found) == [d["name"] for d in listed]
    for one in listed:
        assert " ".join(tools[one["name"]].description.split()) == one["description"] != ""
        assert list(tools[one["name"]].input_schema["properties"]) == [p["name"] for p in one["parameters"]]
    assert next(d for d in listed if d["name"] == "archive_works")["parameters"][3:5] == [
        {"name": "year", "type": "integer", "default": 0},
        {"name": "code", "type": "boolean", "default": False},
    ]
    assert next(d for d in listed if d["name"] == "archive_work")["parameters"] == [
        {"name": "work_id", "type": "string", "required": True}]  # fmt: skip
    # the same call, three ways
    direct = found["archive_work"](OLD)
    assert text_of(call_tool(server, "archive_work", {"work_id": OLD})) == direct
    assert api.answer(found, "archive_work", {"work_id": OLD}) == (200, direct)
    assert text_of(call_tool(server, "values", {"work_id": PAPER})) == found["values"](PAPER)
    assert text_of(call_tool(server, "archive_files", {"role": "data"})) == found["archive_files"](role="data")
    with pytest.raises(Exception, match="holds no work"):
        call_tool(server, "archive_work", {"work_id": "nope"})


def test_rule_what_archived_files_print_is_not_offered_to_other_machines(root, index):
    """Rules L3 and P13: the archive's metadata and the derived data may be served to anyone; the
    operations that return the text of archived files exist on this machine only."""
    private = set(api.operations(serve.Derived(root), api.Archive(index)))
    public = set(api.operations(serve.Derived(root, text=False), api.Archive(index)))
    assert private - public == {"source_tables", "source_table", "source_cells", "source_cell", "source_find", "query"}
    assert {"archive_overview", "archive_works", "archive_work", "archive_files", "papers", "values"} <= public


def test_a_call_over_http_is_checked_and_typed(root, index):
    found = api.operations(serve.Derived(root), api.Archive(index))
    assert api.answer(found, "archive_works", {"year": "2024", "code": "false", "limit": "1"})[1]["total"] == 1
    assert api.answer(found, "archive_works", {"code": "1"})[1]["total"] == 1
    assert api.answer(found, "archive_overview", {})[1]["works"] == 2
    # a name no paper prints is an empty answer, not a caller's mistake
    assert api.answer(found, "same_as", {"name": "Nobody", "kind": "method"}) == (200, {"name": "Nobody", "same": []})
    status, body = api.answer(found, "nope", {})
    assert status == 404 and "archive_work" in body["operations"]
    wrong = (
        ({"year": "last"}, "year must be a whole number"),
        ({"code": "yes"}, "code must be true or false"),
        ({"colour": "red"}, "takes no parameter 'colour'"),
    )
    for given, said in wrong:
        status, body = api.answer(found, "archive_works", given)
        assert status == 400 and said in body["error"]
    assert api.answer(found, "archive_work", {}) == (400, {"error": "archive_work needs work_id"})
    assert api.answer(found, "archive_overview", {"x": "1"})[1]["error"].endswith("it takes none")
    assert api.answer(found, "archive_work", {"work_id": "nope"})[0] == 400


def test_the_http_paths_answer_from_the_same_server(root, index):
    server = serve.build_server(serve.Derived(root), index)
    paths = {
        r.path: r.endpoint for r in server.streamable_http_app().routes if getattr(r, "path", "").startswith("/api")
    }
    assert sorted(paths) == ["/api", "/api/{name}"]

    def get(path, name="", query=b""):
        scope = {"type": "http", "method": "GET", "path": path, "query_string": query, "headers": [],
                 "path_params": {"name": name}}  # fmt: skip
        response = asyncio.run(paths["/api/{name}" if name else "/api"](Request(scope)))
        return response.status_code, json.loads(response.body)

    status, listed = get("/api")
    assert status == 200 and "GET /api/<operation>" in listed["about"]
    assert listed["operations"][0]["path"] == "/api/archive_overview"
    assert get("/api/archive_works", "archive_works", b"query=second&limit=5")[1]["works"][0]["work_id"] == OTHER
    assert get("/api/nope", "nope")[0] == 404 and get("/api/paper", "paper")[0] == 400


def test_the_command_takes_the_index(root, index, monkeypatch):
    seen = []

    class Server:
        def run(self, transport, **more):
            seen.append(transport)

    monkeypatch.setattr(serve, "build_server", lambda derived, given: seen.append(given) or Server())
    assert cli.main(["serve", "--root", str(root), "--index", str(index)]) == 0
    assert seen == [index, "stdio"]

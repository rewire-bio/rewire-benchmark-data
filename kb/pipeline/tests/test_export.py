"""`pipeline export`: the extracted data of a root as one file that can be published (rule P14)."""

from __future__ import annotations

import hashlib
import json
import sqlite3

import pytest

from kb.pipeline import cli, export, serve
from kb.pipeline.stages import served as default

from .conftest import make_work
from .test_serve import OTHER, PAPER, put, root  # noqa: F401 (root is a fixture)

HEAD = "a" * 40
LONG = "A page of a paper. " * 40


def rows(path, sql, *args):
    db = sqlite3.connect(path)
    db.row_factory = sqlite3.Row
    try:
        return [dict(r) for r in db.execute(sql, args)]
    finally:
        db.close()


def tables(path):
    names = rows(path, "select name from sqlite_master where type = 'table' and name not like 'name_%' order by name")
    return [n["name"] for n in names]


def snapshot(folder):
    return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture
def out(root, tmp_path_factory):  # noqa: F811
    path = tmp_path_factory.mktemp("export") / "extracted.sqlite"
    export.export(root, path, HEAD, created_at="2026-12-24T22:00:00Z")
    return path


def test_rule_the_export_is_its_own_file_and_changes_nothing_else(root, tmp_path_factory):  # noqa: F811
    """Rule P14.1: one SQLite file, written whole; the root, and so the release built from the store, is untouched."""
    before = snapshot(root)
    path = tmp_path_factory.mktemp("elsewhere") / "site" / "extracted.sqlite"
    seen = export.export(root, path, HEAD)
    assert snapshot(root) == before and [p.name for p in path.parent.iterdir()] == ["extracted.sqlite"]
    assert seen["rows"]["value"] == 4 and seen["rows"]["paper"] == 2 and seen["papers_not_in_the_index"] == 0
    assert tables(path) == sorted(
        ["corpus_same", "made_by", "meta", "name", "same_name", *export.TABLES, *export.CORPUS, *export.ARCHIVE]
    )


def test_rule_only_named_fields_are_written_and_none_holds_the_papers_text(root, tmp_path):  # noqa: F811
    """Rule P14.2: no source store, and no text longer than a short quote in any column of any table."""
    put(root, OTHER, "cast", {"work_id": OTHER, "members": [{"name": "M", "what": LONG, "printed": [LONG]}],
                             "data": [{"name": "D", "evidence": LONG, "version": "v2", "surprise": LONG}]})  # fmt: skip
    put(root, OTHER, "read", {"work_id": OTHER, "tables": [{"table": "t1", "what": LONG, "blocks": [
        {"first_row": 1, "last_row": 2, "first_col": 1, "last_col": 2, "category": "result", "evidence": LONG,
         "subject": {"name": LONG}}]}]})  # fmt: skip
    put(
        root,
        OTHER,
        "records",
        {
            "work_id": OTHER,
            "records": [
                {"id": "x", "kind": "model", "name": "X", "status": "needs_review", "attributes": {"description": LONG}}
            ],
        },
    )
    path = tmp_path / "extracted.sqlite"
    export.export(root, path, HEAD)

    def texts(value):
        if isinstance(value, str):
            try:
                parsed = json.loads(value)
            except ValueError:
                return [value]
            return texts(parsed) if isinstance(parsed, list | dict) else [value]
        if isinstance(value, list):
            return [t for v in value for t in texts(v)]
        if isinstance(value, dict):
            return [t for k, v in value.items() for t in [k, *texts(v)]]
        return []

    seen = 0
    for table in [*export.TABLES, *export.CORPUS, "name", "meta", "made_by"]:
        for row in rows(path, f'select * from "{table}"'):
            for text in texts(list(row.values())):
                seen += 1
                assert len(text) <= export.QUOTE, (table, text[:60])
    assert seen > 100
    member = rows(path, "select * from member where work_id = ?", OTHER)[0]
    assert member["what"].endswith(export.CUT) and len(member["what"]) == export.QUOTE
    assert "structure" not in {r["stage"] for r in rows(path, "select stage from output")}
    assert "Model A reached" not in path.read_bytes().decode("latin-1")  # the paper's own sentence
    # a field the contract does not name is not copied
    assert "surprise" not in json.dumps(rows(path, "select * from data where work_id = ?", OTHER))
    assert rows(path, "select printed_version from data where work_id = ?", OTHER) == [{"printed_version": "v2"}]


def test_rule_nothing_but_extracted_data_is_written(root, out):  # noqa: F811
    """Rule P14.3: no eval (scored against answer keys), no run report, trace or model answer."""
    (root / "derived" / "runs" / "r1.json").write_text('{"e2e": "SECRETSCORE"}')
    (root / "gold").mkdir()
    (root / "gold" / "key.json").write_text('{"answer": "SECRETKEY"}')
    path = out.with_name("again.sqlite")
    export.export(root, path, HEAD)
    raw = path.read_bytes().decode("latin-1")
    assert "SECRET" not in raw and '"metrics"' not in raw and "measured" not in raw
    columns = {c["name"] for t in export.TABLES for c in rows(path, f'pragma table_info("{t}")')}
    assert not columns & {"eval", "payload", "cost_usd", "inputs", "document"}


def test_rule_every_row_says_where_it_came_from_and_a_new_export_replaces_the_old(root, out, tmp_path):  # noqa: F811
    """Rule P14.4: work id, stage, stage version and code head on every row; whole replacement; index works only."""
    for table in export.TABLES:
        found = rows(out, f'select work_id, stage, version, head from "{table}"')
        assert found and all(r["work_id"] and r["stage"] and r["version"] and r["head"] == HEAD for r in found), table
    meta = {r["key"]: r["value"] for r in rows(out, "select * from meta")}
    assert meta["head"] == HEAD and meta["created_at"] == "2026-12-24T22:00:00Z" and meta["quote_limit"] == "300"
    assert "Separate from the released records" in meta["what"]
    # the newest output that ended ok is the one exported
    assert rows(out, "select version, status from output where work_id = ? and stage = 'extract'", OTHER) == [
        {"version": "v1", "status": "ok"}
    ]
    index = tmp_path / "index"
    index.mkdir()
    (index / "works.jsonl").write_text(json.dumps({"work_id": PAPER}) + "\n\n")
    out.with_name(out.name + ".tmp").write_text("left by a run that was stopped")
    seen = export.export(root, out, "b" * 40, index)
    assert seen["papers_not_in_the_index"] == 1 and not out.with_name(out.name + ".tmp").exists()
    assert {r["work_id"] for r in rows(out, "select work_id from paper")} == {PAPER}
    assert {r["head"] for r in rows(out, "select head from value")} == {"b" * 40}
    assert rows(out, "select count(*) n from name where work_id = ?", OTHER) == [{"n": 0}]


def test_rule_a_record_is_exported_as_stored_with_its_status(out):
    """Rule P14.5: no marks are added."""
    found = rows(out, "select * from record order by id")
    assert [(r["id"], r["kind"], r["name"], r["status"]) for r in found] == [
        ("model-a", "model", "Model A", "needs_review"),
        ("r1", "result", "A AUROC", "needs_review"),
    ]
    assert set(found[0]) == {*export.EVERY, *export.TABLES["record"]}


def test_the_receipt_says_what_made_each_stage_version(root, tmp_path_factory):  # noqa: F811
    """What a rerun or a reader needs to know of a run: the commit, settings and contract of each stage version."""
    made = {"stage": "cast", "version": "v1", "git_commit": "c" * 40, "created_at": "2026-12-24T20:00:00Z",
            "contract": "abc123abc123", "settings": {"caster": "subscription:claude-sonnet-5-5", "note": LONG},
            "code_files": [{"path": "kb/pipeline/stages/cast.py", "sha256": "0" * 64}]}  # fmt: skip
    (root / "derived" / "cast" / "v1" / "_version.json").write_text(json.dumps(made))
    path = tmp_path_factory.mktemp("receipt") / "extracted.sqlite"
    seen = export.export(root, path, HEAD)
    found = {(r["stage"], r["version"]): r for r in rows(path, "select * from made_by")}
    assert set(found) == {(r["stage"], r["version"]) for r in rows(path, "select distinct stage, version from output")}
    assert seen["rows"]["made_by"] == len(found) and ("extract", "v0") not in found  # only versions that were exported
    cast = found[("cast", "v1")]
    assert cast["git_commit"] == "c" * 40 and cast["contract"] == "abc123abc123" and cast["head"] == HEAD
    assert json.loads(cast["settings"])["caster"] == "subscription:claude-sonnet-5-5"
    assert "code_files" not in cast and len(json.loads(cast["settings"])["note"]) == export.QUOTE
    # a version folder with no description still has its line
    assert found[("link", "v1")]["git_commit"] is None and found[("link", "v1")]["settings"] == "{}"


def test_each_stage_gives_its_rows(out):
    value = rows(out, "select * from value where pred_id = 'v1'")[0]
    assert value["value"] == "0.91" and json.loads(value["labels"]) == ["A", "AUROC"] and value["system_printed"] == "A"
    assert value["address"] is None and value["stage"] == "extract"
    assert rows(out, "select system, named, why from link where pred_id = 'v1'") == [
        {"system": "model-a", "named": "Model A", "why": "name"}
    ]
    assert rows(out, "select pred_id, fate, result from fate") == [{"pred_id": "v1", "fate": "written", "result": "r1"}]
    mentions = rows(out, "select text, kind, by, long, times from mention order by text")
    assert mentions == [
        {"text": "AUROC", "kind": "", "by": "abbreviation", "long": "area under the curve", "times": 1},
        {"text": "Model  A", "kind": "system", "by": "tagger", "long": "", "times": 1},
    ]
    assert rows(out, "select reports_results, blocks from reading") == [{"reports_results": 1, "blocks": "[]"}]
    assert [r["name"] for r in rows(out, "select name from data order by name")] == ["BEND", "ClinVar"]
    assert rows(out, "select name, printed from member") == [{"name": "Model A", "printed": '["A"]'}]
    assert rows(out, "select pinned from comparison") == [{"pinned": '{"reproduced": 1}'}]
    assert {r["title"] for r in rows(out, "select title from paper")} == {"A paper", "Second"}
    found = rows(out, "select distinct work_id from name where name match ? order by work_id", '"model" AND "a"')
    assert [r["work_id"] for r in found] == [OTHER, PAPER]


def test_an_address_is_kept_as_the_place_and_a_short_quote(root, tmp_path):  # noqa: F811
    at = {"file": "f" * 64, "member": None, "kind": "xpath", "value": "/a/b", "exact": "0.5", "more": "not kept"}
    record = {"pred_id": "a1", "kind": "table", "value": "0.5", "labels": ["M"], "printed_at": at}
    put(root, OTHER, "extract", {"work_id": OTHER, "extractor_version": "e2", "records": [record]},
        at="2026-12-25T00:00:00Z")  # fmt: skip
    path = tmp_path / "extracted.sqlite"
    export.export(root, path, HEAD)
    found = json.loads(rows(path, "select address from value where pred_id = 'a1'")[0]["address"])
    assert found == {"file": "f" * 64, "member": None, "kind": "xpath", "value": "/a/b", "exact": "0.5"}


def test_every_stage_but_the_source_store_has_rows_and_the_command_writes_the_file(root, tmp_path, capsys):  # noqa: F811
    assert set(export.ROWS) == {s.name for s in default()} - {"structure"}
    put(root, "doi:10.1/skipped", "cast", {"work_id": "doi:10.1/skipped"}, status="skipped")
    out = tmp_path / "extracted.sqlite"
    assert cli.main(["export", "--root", str(root), "--out", str(out)]) == 0
    seen = json.loads(capsys.readouterr().out)
    assert seen["rows"]["record"] == 2 and out.is_file() and len(seen["head"]) >= 7
    # an output that did not end ok is listed and gives no rows
    assert rows(out, "select stage, status from output where work_id = 'doi:10.1/skipped'") == [
        {"stage": "cast", "status": "skipped"}
    ]
    assert rows(out, "select count(*) n from member where work_id = 'doi:10.1/skipped'") == [{"n": 0}]


def test_the_names_counted_over_the_exported_papers_are_in_the_file(tmp_path):
    """The corpus tables `pipeline serve` answers from, built over the exported papers only, and the
    key that joins each mention to them."""

    def tagged(text, **more):
        return {"text": text, "kind": "dataset", "by": "tagger", "place": "p1", "role": "body", **more}

    put(tmp_path, PAPER, "mentions", {"work_id": PAPER, "mentions": [
        tagged("Protein Data Bank"), tagged("PDB"), tagged("PDB", by="abbreviation", kind="", long="Protein Data Bank"),
        tagged("Model A", kind="system"),
    ]})  # fmt: skip
    put(
        tmp_path,
        OTHER,
        "mentions",
        {"work_id": OTHER, "mentions": [tagged("the PDB"), tagged("Model-A", kind="system")]},
    )
    put(tmp_path, "doi:10.1/unlisted", "mentions", {"work_id": "doi:10.1/unlisted", "mentions": [tagged("Model A")]})
    put(tmp_path, "doi:10.1/failed", "mentions", {"work_id": "doi:10.1/failed", "mentions": []}, status="error")
    index = tmp_path / "index"
    index.mkdir()
    (index / "works.jsonl").write_text(
        "".join(json.dumps({"work_id": w}) + "\n" for w in (PAPER, OTHER, "doi:10.1/failed"))
    )
    held = {"modela": {("model-a", "system"): "Model A"}}
    path = tmp_path / "extracted.sqlite"
    seen = export.export(tmp_path, path, HEAD, index, record_names=lambda: held)
    assert seen["papers_not_in_the_index"] == 1
    assert (seen["rows"]["corpus_name"], seen["rows"]["corpus_holds"], seen["rows"]["corpus_short"]) == (2, 1, 1)
    counted = rows(path, "select key, name, kind, papers, held, head from corpus_name order by key")
    assert counted == [
        {"key": "modela", "name": "Model A", "kind": "system", "papers": 2, "held": 1, "head": HEAD},
        {"key": "proteindatabank", "name": "PDB", "kind": "dataset", "papers": 2, "held": 0, "head": HEAD},
    ]
    assert rows(path, "select key, record, name from corpus_holds") == [
        {"key": "modela", "record": "model-a", "name": "Model A"}
    ]
    assert rows(path, "select short, key from corpus_short") == [{"short": "pdb", "key": "proteindatabank"}]
    # every spelling of a name carries the one key, so a mention joins to its count
    joined = rows(
        path, "select distinct m.text from mention m join corpus_name c on c.key = m.key where c.name = 'PDB'"
    )
    assert sorted(r["text"] for r in joined) == ["PDB", "Protein Data Bank", "the PDB"]


def test_rows_of_a_schema_are_exported_with_their_addresses(root, tmp_path):  # noqa: F811
    address = {"file": "f" * 64, "member": None, "kind": "xpath", "value": "/a/b", "exact": "0.91"}
    payload = {"work_id": PAPER, "schema_name": "scores", "rows": [{"table": "score", "source_table": "t1", "fields": {
        "value": {"value": "0.91", "printed_at": [address]},
        "data": {"value": "Set F", "origin": "figure", "records": ["v1"]},
        "tool": {"value": "Tool Q", "given": True, "quoted_in": "p4"},
    }}]}  # fmt: skip
    put(root, PAPER, "rows", payload, at="2026-12-24T03:00:00Z")
    # the same paper filled against a second schema: both are exported, each under its own version
    other = {"work_id": PAPER, "schema_name": "kinetics", "rows": [{"table": "k", "fields": {"km": {"value": "2"}}}]}
    put(root, PAPER, "rows", other, version="v9", at="2026-12-24T04:00:00Z")
    out = tmp_path / "rows.sqlite"
    assert export.export(root, out, "c" * 40)["rows"]["row"] == 2
    assert rows(out, 'select "schema", version from row order by "schema"') == [
        {"schema": "kinetics", "version": "v9"},
        {"schema": "scores", "version": "v1"},
    ]
    assert len(rows(out, "select version from output where stage = 'rows'")) == 2
    (row,) = rows(
        out,
        """select "schema", "table", fields, addresses, not_from_a_cell, given_as_text from row
        where "schema" = 'scores'""",
    )
    assert (row["schema"], row["table"]) == ("scores", "score")
    assert json.loads(row["fields"]) == {"data": "Set F", "tool": "Tool Q", "value": "0.91"}
    assert json.loads(row["given_as_text"]) == {"tool": "p4"}
    assert json.loads(row["addresses"]) == {"value": [{k: v for k, v in address.items() if k != "exact"}]}
    assert json.loads(row["not_from_a_cell"]) == {"data": "figure"}


def test_a_root_with_no_rows_serves_and_exports_none(tmp_path):
    put(tmp_path, PAPER, "archive", {"work": make_work(PAPER).model_dump(), "checks": []})
    derived = serve.Derived(tmp_path)
    assert derived.rows() == {"schemas": []} and derived.rows(table="score")["rows"] == []
    assert derived.outputs(PAPER, "rows") == [] and not derived.search("tool", stage="rows")["names"]
    assert export.export(tmp_path, tmp_path / "none.sqlite", "c" * 40)["rows"].get("row", 0) == 0


def test_a_paper_stored_under_a_merged_id_is_exported_under_the_id_that_stays(root, tmp_path):  # noqa: F811
    """Rule A36: a reader follows a work id through index/merged.jsonl."""
    index = tmp_path / "index"
    index.mkdir()
    (index / "works.jsonl").write_text(json.dumps({"work_id": "doi:10.1/stays"}) + "\n")
    (index / "merged.jsonl").write_text(
        json.dumps({"work_id": PAPER, "into": "doi:10.1/stays"})
        + "\n\n"
        + json.dumps({"work_id": "pmc:PMC9", "into": "doi:10.1/elsewhere"})
        + "\n"
    )
    path = tmp_path / "extracted.sqlite"
    seen = export.export(root, path, HEAD, index)
    assert seen["papers_not_in_the_index"] == 1 and seen["rows"]["paper"] == 1
    assert rows(path, "select work_id, stored_as from paper") == [{"work_id": "doi:10.1/stays", "stored_as": PAPER}]
    assert {r["work_id"] for r in rows(path, "select work_id from value")} == {"doi:10.1/stays"}
    assert {r["work_id"] for r in rows(path, "select work_id from name")} == {"doi:10.1/stays"}
    # when the root holds the staying work too, each stage comes from it where it has one
    put(root, "doi:10.1/stays", "archive", {"work": {"title": "Kept", "kind": "paper"}, "checks": []})
    seen = export.export(root, path, HEAD, index)
    assert seen["papers_not_in_the_index"] == 1
    assert rows(path, "select work_id, title, stored_as from paper") == [
        {"work_id": "doi:10.1/stays", "title": "Kept", "stored_as": None}
    ]
    assert rows(path, "select count(*) n from value where work_id = 'doi:10.1/stays'") == [{"n": 3}]
    assert rows(path, "select count(*) n from output where stage = 'archive'") == [{"n": 1}]


def test_the_names_said_to_be_one_thing_are_exported_for_the_rows_that_print_them(root, tmp_path):  # noqa: F811
    """A group `pipeline curate` stored is exported under its first name an exported row prints; a
    name no exported row prints, a group left with one name and another schema's groups stay out."""
    put(root, PAPER, "rows", {"work_id": PAPER, "schema_name": "scores", "rows": [
        {"table": "score", "fields": {"tool": {"value": "Tool Q"}, "value": {"value": "1"}}},
        {"table": "score", "fields": {"tool": {"value": "TQ"}}},
    ]})  # fmt: skip
    folder = root / "derived" / export.SAME
    folder.mkdir(parents=True)
    groups = [
        {"kind": "tool", "names": ["Unseen Q", "Tool Q", "TQ"], "why": LONG},
        {"kind": "tool", "names": ["Tool Q", "Elsewhere"]},
    ]
    (folder / "scores.json").write_text(json.dumps(groups))
    (folder / "other.json").write_text(json.dumps([{"kind": "tool", "names": ["Tool Q", "TQ"]}]))
    path = tmp_path / "x.sqlite"
    seen = export.export(root, path, HEAD)
    found = rows(path, "select schema, kind, entity, printed, head from same_name order by printed")
    assert found == [
        {"schema": "scores", "kind": "tool", "entity": "Tool Q", "printed": "TQ", "head": HEAD},
        {"schema": "scores", "kind": "tool", "entity": "Tool Q", "printed": "Tool Q", "head": HEAD},
    ]
    assert seen["rows"]["same_name"] == 2
    assert all(len(r["why"]) <= export.QUOTE for r in rows(path, "select why from same_name"))


def test_the_archives_index_is_exported_for_every_work_it_lists(root, tmp_path):  # noqa: F811
    """Rule P14: the metadata of every archived work and file, read or not; never a file."""
    index = tmp_path / "index"
    index.mkdir()
    unread = "doi:10.1/unread"
    (index / "works.jsonl").write_text(
        json.dumps({"work_id": unread, "kind": "dataset", "title": LONG, "year": 2024, "roles": ["data"],
                    "metadata": "archive/u/v1/ro-crate-metadata.json", "also_known_as": ["pmc:PMC9"]})
        + "\n\n"
        + json.dumps({"work_id": PAPER, "kind": "article", "title": "A paper", "year": 2025, "licences": ["CC-BY-4.0"],
                      "code_repositories": [{"url": "https://github.com/a/b"}]})
        + "\n"
    )  # fmt: skip
    (index / "files.jsonl").write_text(
        json.dumps({"work_id": unread, "sha256": "b" * 64, "name": "data.csv", "path": "archive/u/v1/data.csv",
                    "role": "data", "media_type": "text/csv", "bytes": 5, "origin": "zenodo", "second_copy": True})
        + "\n"
    )  # fmt: skip
    out = tmp_path / "extracted.sqlite"
    seen = export.export(root, out, HEAD, index)
    assert seen["rows"]["archive_work"] == 2 and seen["rows"]["archive_file"] == 1
    db = sqlite3.connect(out)
    works = db.execute("select * from archive_work order by work_id").fetchall()
    assert [w[0] for w in works] == [unread, PAPER] or [w[0] for w in works] == [PAPER, unread]
    by_id = {w[0]: w for w in works}
    assert by_id[PAPER][1:] == ("article", "A paper", 2025, None, '["CC-BY-4.0"]', None,
                                '[{"url": "https://github.com/a/b"}]', None, HEAD)  # fmt: skip
    assert len(by_id[unread][2]) == export.QUOTE and by_id[unread][8] == '["pmc:PMC9"]'
    assert db.execute("select * from archive_file").fetchall() == [
        (unread, "b" * 64, "data.csv", "archive/u/v1/data.csv", "data", "text/csv", 5, "zenodo", None, HEAD)
    ]
    # with no index, or one without a files list, the tables are there and empty
    assert export.export(root, out, HEAD)["rows"].get("archive_work") is None
    (index / "files.jsonl").unlink()
    assert export.export(root, out, HEAD, index)["rows"].get("archive_file") is None

"""The table files beside each stage output and the questions asked over all of them at once."""

from __future__ import annotations

import json
import sqlite3

import pytest

from kb.pipeline import api, cli, export, serve, tables

from . import test_serve
from .test_serve import OTHER, PAPER, put

root = test_serve.root  # the two papers the serve tests store


def table_files(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*.parquet") if "corpus" not in p.parts)


def lists(root):
    return {str(p.relative_to(root)): p.read_text() for p in root.rglob(tables.LISTED)}


def test_rule_a_table_is_built_from_the_envelope_beside_it_and_read_only_when_listed_with_its_hash(root):
    """Rule P16: one builder, from the envelope alone; unlisted or stale files are not read; deleting
    every table file and building again gives the same rows."""
    old = [test_serve.value("o1", "7", ["Old"]), test_serve.value("o2", "8", ["Old"])]
    put(root, OTHER, "extract", {"work_id": OTHER, "records": old}, version="v00", at="2026-12-01T00:00:00Z")
    envelopes = sorted(p for p in root.rglob("*.json") if not p.name.startswith("_"))
    before = {p: p.read_bytes() for p in envelopes}
    seen = tables.build(root)
    built = [p for p in envelopes if p.parent.parent.name != "structure"]
    assert seen["envelopes_written"] == len(built) and seen["envelopes_unchanged"] == 0
    assert seen["rows"]["value"] == 6 and seen["current_outputs"] >= 8  # every version has its tables
    assert {p: p.read_bytes() for p in envelopes} == before  # no envelope is touched
    extract = next(p for p in envelopes if p.parent.parent.name == "extract" and PAPER.split("/")[-1] in p.name)
    line = next(r for r in tables.listed(extract.parent)[extract.name] if r["table"] == "value")
    assert line["file"] == f"{extract.stem}.value.parquet" and line["rows"] == 3
    assert line["envelope_sha256"] == tables.sha256(extract) and line["sha256"] == tables.sha256(
        extract.parent / line["file"]
    )
    assert not [p for p in root.rglob("*parquet") if "structure" in p.parts]  # the source store has no table here
    read = tables.Tables(root)
    first = read.rows("value", limit=500)
    assert first["total"] == 4  # the newest output of each paper, not every version in a folder
    # nothing changed: nothing is written
    again = tables.build(root)
    assert (again["envelopes_written"], again["rows"], again["current"]) == (0, {}, seen["current"])
    assert again["envelopes_unchanged"] == seen["envelopes_written"]
    # a file nobody listed is not read, and neither is one whose envelope has changed since
    stray = extract.parent / f"{extract.stem}.record.parquet"
    tables.write_parquet(stray, tables.columns("record"), [])
    env = json.loads(extract.read_text())
    env["payload"]["records"][0]["value"] = "0.99"
    extract.write_text(json.dumps(env))
    stale = tables.Tables(root)
    assert stale.rows("value", limit=500)["total"] == 4 and "0.99" not in json.dumps(stale.rows("value", limit=500))
    assert tables.check(root)["wrong"] == [
        f"{extract.relative_to(root)}: the envelope is not the one its tables were built from"
    ]
    rebuilt = tables.build(root)
    assert rebuilt["envelopes_written"] == 1 and not stray.exists()
    assert "0.99" in json.dumps(tables.Tables(root).rows("value", work_id=PAPER))
    assert (
        rebuilt["current"] != seen["current"] and read.rows("value", text="0.99")["total"] == 1
    )  # the open reader follows
    # from nothing: the same rows and the same row hashes
    listed = lists(root)
    for file in root.rglob("*.parquet"):
        file.unlink()
    for file in root.rglob(tables.LISTED):
        file.unlink()
    tables.build(root)
    hashes = lambda text: sorted((r["file"], r["row_hash"]) for r in map(json.loads, text.splitlines()))  # noqa: E731
    assert {k: hashes(v) for k, v in lists(root).items()} == {k: hashes(v) for k, v in listed.items()}


def test_rule_the_tables_hold_what_the_export_holds_and_nothing_of_the_text(root, tmp_path):
    """Rules P17 and P18: named columns by the export's own list, and the API's answers over the files
    are the same as over the envelopes (the export reads the envelopes)."""
    tables.build(root)
    out = tmp_path / "extracted.sqlite"
    export.export(root, out, "")
    db = sqlite3.connect(out)
    read = tables.Tables(root)
    seen = {t["table"]: t for t in read.overview()["tables"]}
    assert set(seen) <= set(export.TABLES) and {"value", "link", "fate", "record", "mention", "paper"} <= set(seen)
    for name, table in seen.items():
        assert table["columns"] == [*tables.EVERY, *export.TABLES[name]] and table["files"] >= 1
        ours = [tuple(r[c] for c in table["columns"]) for r in read.rows(name, limit=500)["rows"]]
        theirs = db.execute(f'select {", ".join(f'"{c}"' for c in table["columns"])} from "{name}"').fetchall()
        norm = lambda rows: sorted(tuple("" if v is None else str(v) for v in row) for row in rows)  # noqa: E731
        # the export's head is the exporting commit, and it fills a mention's key from all papers at once
        same = [i for i, c in enumerate(table["columns"]) if c not in ("head", "key")]
        assert norm([[r[i] for i in same] for r in ours]) == norm([[r[i] for i in same] for r in theirs])
        assert table["rows"] == len(theirs)
    assert seen["value"]["papers"] == 2
    values = read.rows("value", work_id=PAPER.upper(), text="0.91")
    assert values["total"] == 1 and values["rows"][0]["stage"] == "extract"
    assert (
        len(read.rows("value", limit=1, offset=1)["rows"]) == 1 and read.rows("value", limit=1, offset=1)["total"] == 4
    )
    with pytest.raises(serve.NotServed, match="no table named 'structure'"):
        read.rows("structure")


def test_rule_a_check_makes_the_rows_again_and_compares(root, capsys):
    """Rule P18: the same envelope gives the same rows; a file or a listing that differs is reported."""
    assert tables.check(root) == {"checked": 0, "wrong": []}  # nothing built, nothing to compare
    tables.build(root)
    assert cli.main(["tables", "--root", str(root), "--check"]) == 0
    whole = json.loads(capsys.readouterr().out)
    assert whole["wrong"] == [] and whole["checked"] > tables.check(root, sample=1)["checked"] > 0
    folder = next(
        p for p in (root / "derived" / "extract").iterdir() if (p / tables.LISTED).is_file() and "v1" in p.name
    )
    lines = sorted(tables.listed(folder).items())[-1][1]
    value = next(line for line in lines if line["table"] == "value")
    tables.write_parquet(folder / value["file"], tables.columns("value"), [])
    wrong = tables.check(root)["wrong"]
    assert wrong[0] == f"{(folder / value['file']).relative_to(root)}: the file is not the one listed"
    # the one file of the table no longer holds what the papers' files hold, and that is said too
    assert wrong[1].startswith("derived/corpus/tables/") and wrong[1].endswith("rows differ from the papers' files")
    assert len(wrong) == 2
    from pathlib import Path

    merged_path = Path(tables.merged_files(root, tables.pointer(root, tables.CURRENT))["value"])
    saved_merged = merged_path.read_bytes()
    try:
        tables.write_parquet(merged_path, tables.columns("value"), [])
        assert any(w.startswith("api parity value:") for w in tables.check_api_parity(root))
    finally:
        merged_path.write_bytes(saved_merged)
    text = (folder / tables.LISTED).read_text()
    (folder / tables.LISTED).write_text(
        text.replace(value["row_hash"], "0" * 64).replace('"table": "value"', '"table": "value"')
    )
    assert "its rows are not the envelope's" in tables.check(root)["wrong"][0]
    (folder / tables.LISTED).write_text(text.replace('"table": "value"', '"table": "record"'))
    wrong = tables.check(root)["wrong"]
    assert "listed, ['value'] made" in wrong[0] and "all rows differ" in wrong[-1]
    assert cli.main(["tables", "--root", str(root), "--check", "--sample", "50"]) == 1
    capsys.readouterr()
    assert cli.main(["tables", "--root", str(root), "--again"]) == 0
    assert json.loads(capsys.readouterr().out)["envelopes_unchanged"] == 0 and tables.check(root)["wrong"] == []


def test_one_question_is_asked_of_every_papers_files_and_nothing_else_can_be_read(root, tmp_path):
    with pytest.raises(serve.NotServed, match="pipeline tables"):
        tables.Tables(root).overview()
    tables.build(root)
    read = tables.Tables(root)
    counted = read.query("select work_id, count(*) n from value group by 1 order by 1;")
    assert counted == {"columns": ["work_id", "n"], "rows": [{"work_id": OTHER, "n": 1}, {"work_id": PAPER, "n": 3}],
                       "more": False}  # fmt: skip
    assert read.query("select count(*) n from value v join link l using (work_id, pred_id)")["rows"][0]["n"] >= 1
    two = read.query("select * from value", limit=2)
    assert two["more"] and len(two["rows"]) == 2
    secret = tmp_path / "secret.csv"
    secret.write_text("a\n1\n")
    for refused in (
        f"select * from read_csv('{secret}')",
        f"copy value to '{root}/derived/x.parquet'",
        "create table z as select 1",
        "select 1; select 2",
        "select * from nowhere",
        "set enable_external_access=true",
    ):
        with pytest.raises(serve.NotServed, match="tables are"):
            read.query(refused)
    assert not (root / "derived" / "x.parquet").exists()


def test_other_files_in_a_folder_are_left_and_an_output_with_no_rows_is_listed_once(root):
    folder = next((root / "derived" / "extract").iterdir())
    (folder / "notes.json").write_text(json.dumps({"not": "an output"}))
    put(root, OTHER, "cast", {"work_id": OTHER, "members": [], "data": []})
    put(root, OTHER, "link", {"work_id": OTHER}, status="skipped", version="v9")
    seen = tables.build(root)
    assert "notes.json" not in tables.listed(folder)
    cast = next(
        p for p in (root / "derived" / "cast").iterdir() if any(OTHER.split("/")[-1] in f.name for f in p.iterdir())
    )
    empty = next(lines for name, lines in tables.listed(cast).items() if OTHER.split("/")[-1] in name)
    assert [(line["table"], line["rows"]) for line in empty] == [("", 0)]
    assert tables.build(root)["envelopes_written"] == 0 and tables.check(root)["wrong"] == []
    assert seen["envelopes_written"] > 0
    assert "member" not in {t["table"] for t in tables.Tables(root).overview()["tables"] if t["papers"] == 2}
    # a folder gzipped to save room is still served, and has no file to build tables from
    import gzip

    put(root, OTHER, "mentions", {"work_id": OTHER, "mentions": []}, version="vz")
    packed = root / "derived" / "mentions" / "vz"
    for file in list(packed.iterdir()):
        (packed / (file.name + ".gz")).write_bytes(gzip.compress(file.read_bytes()))
        file.unlink()
    after = tables.build(root)
    assert after["envelopes_written"] == 0 and not (packed / tables.LISTED).exists()
    assert serve.Derived(root).envelope(OTHER, "mentions").version == "vz"
    assert "vz" not in {r["version"] for r in tables.current_rows(serve.Derived(root))}


def test_the_tables_are_operations_of_the_api_and_the_free_query_stays_on_this_machine(root):
    tables.build(root)
    found = api.operations(serve.Derived(root), api.Archive(None))
    assert {t["table"] for t in found["tables_overview"]()["tables"]} >= {"value", "record"}
    assert found["table_rows"]("record", text="model a")["total"] >= 1
    assert found["query"]("select count(*) n from value")["rows"] == [{"n": 4}]
    assert api.answer(found, "table_rows", {"table": "value", "work_id": PAPER, "limit": "1"})[1]["total"] == 3
    public = api.operations(serve.Derived(root, text=False), api.Archive(None))
    assert "query" not in public and {"tables_overview", "table_rows"} <= set(public)


def test_one_file_for_each_table_is_read_when_it_was_made_from_what_is_current(root):
    """Section 8.1.2: the pass `tables` holds each table as one file, made whole from the papers'
    files that `current` names. It is read only while it stands for what is current; without it,
    or after a paper is added and before the next build, the papers' own files answer."""
    seen = tables.build(root)
    out = root / seen["merged"]
    manifest = json.loads((out / "manifest.json").read_text())
    assert manifest["pass"] == "tables" and manifest["inputs"][0]["pass"] == "current"
    read = tables.Tables(root)
    one = {t["table"]: (t["files"], t["rows"]) for t in read.overview()["tables"]}
    assert {files for files, _ in one.values()} == {1}
    assert {name: rows for name, (_, rows) in one.items()} == {
        name.removesuffix(".parquet"): said["rows"] for name, said in manifest["files"].items()
    }
    assert manifest["files"]["value.parquet"]["from"] == 2
    before = (out / "value.parquet").read_bytes()
    assert tables.build(root)["merged"] == seen["merged"] and (out / "value.parquet").read_bytes() == before
    # the pointer gone: the papers' files answer, with the same rows
    (root / "derived" / "corpus" / "tables" / "current.json").rename(root / "kept.json")
    many = {t["table"]: (t["files"], t["rows"]) for t in read.overview()["tables"]}
    assert many["value"] == (2, one["value"][1]) and {n: r for n, (_, r) in many.items()} == {
        n: r for n, (_, r) in one.items()
    }
    (root / "kept.json").rename(root / "derived" / "corpus" / "tables" / "current.json")
    # a file of it gone: not read
    (out / "value.parquet").rename(out / "value.kept")
    assert tables.Tables(root).overview()["tables"][-1]["files"] == 2
    (out / "value.kept").rename(out / "value.parquet")
    # a paper's output changes: `current` moves on, and the old one file is not read for it
    put(root, OTHER, "cast", {"work_id": OTHER, "members": [], "data": []})
    rows = tables.current_rows(serve.Derived(root, text=False))
    tables.write_current(root, rows)
    assert {t["files"] for t in tables.Tables(root).overview()["tables"]} != {1}
    assert tables.build(root)["merged"] != seen["merged"]
    assert {t["files"] for t in tables.Tables(root).overview()["tables"]} == {1}

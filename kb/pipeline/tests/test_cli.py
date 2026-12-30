from __future__ import annotations

import json

import pytest

from kb.pipeline import cli
from kb.pipeline.contracts import MODELS
from kb.pipeline.store import slug

from .conftest import Fake, make_work


@pytest.fixture
def works(tmp_path):
    path = tmp_path / "works.jsonl"
    rows = [
        make_work("doi:10.1/b"),
        make_work("doi:10.1/a"),
        make_work("github:o/r", kind="repository"),
        make_work("doi:10.1/s", roles=("supplement",)),
    ]
    path.write_text("".join(w.model_dump_json() + "\n" for w in rows) + "\n")
    return path


@pytest.fixture
def fake_stages(monkeypatch):
    made = []

    def default():
        made[:] = [Fake("archive"), Fake("extract", ("archive",)), Fake("link", ("extract",), not_ready="later")]
        return made

    monkeypatch.setattr(cli, "default", default)
    return made


def test_stages_lists_versions_and_readiness(capsys, fake_stages):
    assert cli.main(["stages"]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].split() == ["archive", "v1", "ready"] and out[2].split() == ["link", "stub", "later"]


def test_schema_writes_one_file_per_contract(tmp_path):
    assert cli.main(["schema", "--out", str(tmp_path / "s")]) == 0
    files = sorted(p.name for p in (tmp_path / "s").iterdir())
    assert len(files) == len(MODELS) and "Envelope.json" in files
    assert json.loads((tmp_path / "s/Extraction.json").read_text())["title"] == "Extraction"


def test_sources_lists_the_source_ids_to_pull(capsys, works):
    assert cli.main(["sources", "--works", str(works), "--all"]) == 0
    assert capsys.readouterr().out == "src-x\n"


def test_run_one_paper_writes_outputs_report_and_summary(tmp_path, capsys, works, fake_stages):
    summary = tmp_path / "summary.md"
    code = cli.main(
        [
            "run",
            "--works",
            str(works),
            "--paper",
            "DOI:10.1/a",
            "--root",
            str(tmp_path / "r"),
            "--summary",
            str(summary),
        ]
    )
    assert code == 0
    text = summary.read_text()
    assert "| archive | `v1` | ok 1 | 0 | pass 1 | value 1.0 |" in text and "- link stub: later" in text
    assert (tmp_path / "r/derived/extract/v1" / f"{slug('doi:10.1/a')}.json").is_file()
    assert len(list((tmp_path / "r/derived/runs").glob("*.json"))) == 1
    assert "report:" in capsys.readouterr().out


def test_run_all_from_a_stage_and_strict(tmp_path, works, fake_stages):
    root = ["--works", str(works), "--root", str(tmp_path / "r")]
    summary = tmp_path / "all.md"
    assert cli.main(["run", "--all", "--summary", str(summary), *root]) == 0
    assert "- link stub: later (2 papers)" in summary.read_text()
    assert cli.main(["run", "--all", "--from", "intake", "--to", "extract", "--force", "--strict", *root]) == 0
    assert [s.calls for s in fake_stages[:2]] == [0, 2]  # fresh stages per main()
    # starting later on a fresh root runs the earlier stage first
    fresh = ["--root", str(tmp_path / "x"), "--works", str(works)]
    assert cli.main(["run", "--paper", "doi:10.1/a", "--from", "extract", "--to", "extract", *fresh]) == 0


def test_strict_fails_on_a_failed_eval(tmp_path, works, monkeypatch):
    monkeypatch.setattr(cli, "default", lambda: [Fake("a"), Fake("b", ("a",)), Fake("c", ("b",))])
    args = ["run", "--works", str(works), "--paper", "doi:10.1/a", "--root", str(tmp_path)]
    assert cli.main(args) == 0
    assert cli.main([*args, "--strict"]) == 1


def test_choose():
    ws = [make_work("doi:10.1126/sciadv.ady9432"), make_work("doi:10.1/a")]
    assert [w.work_id for w in cli.choose(ws, None, False, True, None)] == ["doi:10.1126/sciadv.ady9432"]
    assert len(cli.choose(ws, None, True, False, 1)) == 1
    with pytest.raises(SystemExit, match="not in the works list"):
        cli.choose(ws, ["doi:10.1/zz"], False, False, None)
    with pytest.raises(SystemExit, match="name papers"):
        cli.choose(ws, None, False, False, None)


def test_parts_hold_each_work_once(capsys, works):
    ws = [make_work(f"doi:10.1/{i}") for i in range(7)]
    parts = [cli.part_of(ws, f"{k}/3") for k in (1, 2, 3)]
    assert [len(p) for p in parts] == [3, 2, 2] and sorted(w.work_id for p in parts for w in p) == [
        w.work_id for w in ws
    ]
    assert cli.part_of(ws, None) == ws and cli.part_of(ws, "1/1") == ws
    for bad in ("0/3", "4/3", "a/3", "2"):
        with pytest.raises(SystemExit, match="--part must be K/N"):
            cli.part_of(ws, bad)
    assert cli.main(["sources", "--all", "--works", str(works), "--part", "2/2"]) == 0
    assert capsys.readouterr().out == "src-x\n"


def test_reindex_lists_every_output_in_a_folder_filled_from_several_machines(tmp_path, capsys, works, fake_stages):
    assert cli.main(["run", "--all", "--works", str(works), "--root", str(tmp_path), "--to", "archive"]) == 0
    index = next((tmp_path / "derived").glob("*/*/_index.jsonl"))
    before = index.read_text()
    index.write_text("")  # as when another machine's index replaced this one
    capsys.readouterr()
    assert cli.main(["reindex", "archive", "--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out == "2 outputs listed\n"
    assert sorted(index.read_text().splitlines()) == sorted(before.splitlines())
    # a version folder whose files are gzipped is left as it is, and named
    index.write_text("")
    (index.parent / "old.json.gz").write_bytes(b"")
    assert cli.main(["reindex", "archive", "--root", str(tmp_path)]) == 0
    assert capsys.readouterr().out == f"0 outputs listed; left alone, gzipped: {index.parent.name}\n"
    assert index.read_text() == ""


def test_without_leaves_out_papers_whose_stage_output_is_stored(tmp_path, capsys, works, fake_stages):
    chosen = ["sources", "--all", "--works", str(works), "--root", str(tmp_path), "--without", "archive"]
    assert cli.main(chosen) == 0
    assert capsys.readouterr().out == "src-x\n"
    assert cli.main(["run", "--all", "--works", str(works), "--root", str(tmp_path), "--to", "archive"]) == 0
    capsys.readouterr()
    assert cli.main(chosen) == 0
    assert capsys.readouterr().out == ""
    # an output of an older version does not count, unless any version is asked for
    folder = next(p for p in (tmp_path / "derived").glob("*/*") if any(p.glob("*.json")))
    folder.rename(folder.with_name("older"))
    assert cli.main(chosen) == 0
    assert capsys.readouterr().out == "src-x\n"
    assert cli.main([*chosen, "--any-version"]) == 0
    assert capsys.readouterr().out == ""


def test_run_and_sources_from_the_bucket_index(tmp_path, capsys, fake_stages, works):
    index = tmp_path / "index"
    index.mkdir()
    (index / "works.jsonl").write_text(
        json.dumps({"work_id": "doi:10.1/a", "kind": "paper", "title": None, "files": 1}) + "\n"
    )
    (index / "files.jsonl").write_text(
        json.dumps(
            {
                "work_id": "doi:10.1/a",
                "sha256": "a" * 64,
                "role": "article-pdf",
                "media_type": "application/pdf",
                "path": "archive/p/v1/content/article.pdf",
            }
        )
        + "\n"
    )
    assert cli.main(["sources", "--index", str(index), "--works", str(works), "--all", "--keys"]) == 0
    assert capsys.readouterr().out == f"{'a' * 64} archive/p/v1/content/article.pdf\n"
    assert (
        cli.main(["run", "--index", str(index), "--all", "--root", str(tmp_path / "r"), "--objects", str(tmp_path)])
        == 0
    )


def test_the_end_to_end_score_is_reported_when_records_ran(tmp_path, works, monkeypatch):
    monkeypatch.setattr(cli, "default", lambda: [Fake("extract"), Fake("records", ("extract",))])
    monkeypatch.setattr(cli.legacy, "exists", lambda rel: True)
    seen = {}

    def score(ws, output):
        seen["out"] = output("records", ws[0])
        seen["none"] = output("records", make_work("doi:10.1/none"))
        return {
            "papers": 1,
            "cells": 3,
            "e2e": 0.5,
            "extracted_share": 1.0,
            "recorded_share": 1.0,
            "linked_share": 0.5,
            "ready_share": 0.5,
            "all_cells": 5,
            "all_extracted_share": 0.8,
            "all_recorded_share": 0.6,
            "not_in_store": 2,
        }

    monkeypatch.setattr(cli.e2e, "score", score)
    summary = tmp_path / "s.md"
    args = [
        "run",
        "--works",
        str(works),
        "--paper",
        "doi:10.1/a",
        "--root",
        str(tmp_path / "r"),
        "--summary",
        str(summary),
    ]
    assert cli.main(args) == 0
    assert seen["out"].value == 2 and seen["none"] is None
    assert "End to end on 1 dev gold papers: e2e 0.5 over the 3 result cells" in summary.read_text()
    monkeypatch.setattr(cli.legacy, "exists", lambda rel: False)
    assert cli.main(args) == 0 and "End to end" not in summary.read_text()


def test_the_score_reads_the_stored_output_of_a_stage_the_run_did_not_make(tmp_path, monkeypatch):
    import types

    from kb.pipeline.contracts import Envelope
    from kb.pipeline.store import Store

    store, work = Store(tmp_path), make_work("doi:10.1/a")

    class Payload(types.SimpleNamespace):
        @classmethod
        def model_validate(cls, payload):
            return cls(**payload)

    def env(stage, version, status="ok"):
        return Envelope(stage=stage, version=version, work_id=work.work_id, input_sha256="x", status=status,
                        created_at="2026-12-25T00:00:00Z", payload={"made_by": version})  # fmt: skip

    store.write("extract", env("extract", "old"))  # made by earlier code; the run started at records
    store.write("records", env("records", "new"))
    stages = [types.SimpleNamespace(name=n, folder=n, output=Payload) for n in ("extract", "records")]
    report = types.SimpleNamespace(versions={"extract": "now", "records": "new"}, summary={"records": {}})
    monkeypatch.setattr(cli.legacy, "exists", lambda rel: True)
    monkeypatch.setattr(cli.e2e, "score", lambda ws, output: {n: output(n, ws[0]) for n in ("extract", "records")})
    got = cli.end_to_end([work], stages, report, store)
    assert got["extract"].made_by == "old" and got["records"].made_by == "new"
    # a stage the run did make is read at the run's version only
    report.summary["extract"] = {}
    assert cli.end_to_end([work], stages, report, store)["extract"] is None
    report.start = "records"
    assert cli.end_to_end([work], stages, report, store)["extract"].made_by == "old"

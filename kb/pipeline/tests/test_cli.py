from __future__ import annotations

import json

import pytest

from kb.pipeline import cli
from kb.pipeline.contracts import MODELS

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
    assert (tmp_path / "r/derived/extract/v1/doi_10.1_a.json").is_file()
    assert len(list((tmp_path / "r/derived/runs").glob("*.json"))) == 1
    assert "report:" in capsys.readouterr().out


def test_run_all_from_a_stage_and_strict(tmp_path, works, fake_stages):
    root = ["--works", str(works), "--root", str(tmp_path / "r")]
    summary = tmp_path / "all.md"
    assert cli.main(["run", "--all", "--summary", str(summary), *root]) == 0
    assert "- link stub: later (2 papers)" in summary.read_text()
    assert cli.main(["run", "--all", "--from", "intake", "--to", "extract", "--force", "--strict", *root]) == 0
    assert [s.calls for s in fake_stages[:2]] == [0, 2]  # fresh stages per main()
    # a stage after the start with no stored input is an error
    assert (
        cli.main(
            ["run", "--paper", "doi:10.1/a", "--from", "extract", "--root", str(tmp_path / "x"), "--works", str(works)]
        )
        == 1
    )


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


def test_load_works(tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        cli.load_works(tmp_path / "missing.jsonl")
    target = tmp_path / "works.jsonl"
    monkeypatch.setattr(cli, "WORKS", target)
    monkeypatch.setattr(
        cli.legacy,
        "file",
        lambda rel, name: type(
            "B", (), {"render": staticmethod(lambda root: (make_work().model_dump_json() + "\n", "{}"))}
        ),
    )
    assert [w.work_id for w in cli.load_works(target)] == ["doi:10.1/x"] and target.is_file()

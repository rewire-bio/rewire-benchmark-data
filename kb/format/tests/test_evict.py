import gzip
import json
import subprocess
from pathlib import Path

import pytest

from kb.format import cli, evict


def put(root: Path, path: str, data: bytes) -> None:
    target = root / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A git repository with copies in batch folders, a test fixture and a record-named file."""
    original = b"%PDF-1.7 paper"
    put(tmp_path, "data/omics/b1/artifacts/paper.pdf.gz", gzip.compress(original, mtime=0))
    put(tmp_path, "data/omics/b1/artifacts/table.xlsx", b"PK workbook")
    put(tmp_path, "data/omics/b1/artifacts/notes.md", b"text stays")
    put(tmp_path, "data/omics/b1/artifacts/broken.gz", b"not gzip")
    put(tmp_path, "data/omics/b1/value-check.tsv", b"not a copy")
    put(tmp_path, "data/omics/reviewed/r1/paper.pdf.gz", gzip.compress(b"reviewed", mtime=0))
    put(tmp_path, "data/omics/b2/sources/fixture.pdf", b"fixture")
    put(tmp_path, "data/omics/b2/sources/named.zip", b"named")
    put(tmp_path, "data/omics/audits/checks.jsonl.gz", gzip.compress(b"audit", mtime=0))
    put(tmp_path, "tests/x.test.ts", b'const f = "data/omics/b2/sources/fixture.pdf";')
    source = {"id": "s", "attributes": {"review_artifact": "data/omics/b2/sources/named.zip"}}
    put(tmp_path, "data/entities/sources.jsonl", (json.dumps(source) + "\n\n").encode())
    index = {"sha256": evict.sha256(b"PK workbook")}
    put(tmp_path, "data/archive/objects/0.jsonl", (json.dumps(index) + "\n\n").encode())
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    subprocess.run(["git", "add", "-A"], cwd=tmp_path, check=True)
    return tmp_path


def test_candidate():
    assert evict.candidate("data/omics/b/artifacts/x.pdf")
    assert evict.candidate("data/omics/reviewed/r/x.pdf.gz")
    assert not evict.candidate("data/omics/b/artifacts/x.md")
    assert not evict.candidate("data/omics/audits/x.gz")
    assert not evict.candidate("data/omics/b/artifacts/x.html.gz.facts.json.gz")
    assert not evict.candidate("data/omics/x.pdf")


def test_plan(repo):
    lines = {line["path"]: line for line in evict.plan(repo)}
    # A source record naming a file does not keep it in git; a test reading it does.
    assert sorted(lines) == [
        "data/omics/b1/artifacts/broken.gz",
        "data/omics/b1/artifacts/paper.pdf.gz",
        "data/omics/b1/artifacts/table.xlsx",
        "data/omics/b2/sources/named.zip",
        "data/omics/reviewed/r1/paper.pdf.gz",
    ]
    paper = lines["data/omics/b1/artifacts/paper.pdf.gz"]
    assert paper["gzip"] and paper["sha256"] == evict.sha256(b"%PDF-1.7 paper") and not paper["in_index"]
    assert lines["data/omics/b1/artifacts/table.xlsx"]["in_index"]
    broken = lines["data/omics/b1/artifacts/broken.gz"]
    assert not broken["gzip"] and broken["sha256"] == broken["stored_sha256"]
    assert [x["path"] for x in evict.plan(repo, ["data/omics/b1/artifacts/table.xlsx"])] == [
        "data/omics/b1/artifacts/table.xlsx"
    ]


def test_plan_takes_any_file_the_archive_already_holds(repo):
    path = "data/omics/b1/artifacts/notes.md"
    assert path not in {line["path"] for line in evict.plan(repo)}
    put(repo, "data/archive/objects/1.jsonl", (json.dumps({"sha256": evict.sha256(b"text stays")}) + "\n").encode())
    assert path in {line["path"] for line in evict.plan(repo)}


def test_stage_apply_restore(repo, tmp_path):
    lines = evict.plan(repo)
    objects = tmp_path / "objects"
    staged = evict.stage(repo, lines, objects)
    assert len(staged) == 5
    for line in lines:
        data = gzip.decompress((objects / f"{line['sha256']}.gz").read_bytes())
        assert evict.sha256(data) == line["sha256"]

    paper = next(x for x in lines if x["path"].endswith("b1/artifacts/paper.pdf.gz"))
    (repo / "data/omics/reviewed/r1/paper.pdf.gz").write_bytes(b"changed since the plan")
    present = {x["sha256"] for x in lines} - {next(x for x in lines if x["path"].endswith("broken.gz"))["sha256"]}
    moved, left = evict.apply(repo, lines, present)
    assert [m["path"] for m in moved] == ["data/omics/b1/artifacts/paper.pdf.gz", "data/omics/b1/artifacts/table.xlsx",
                                          "data/omics/b2/sources/named.zip"]
    assert sorted(x["path"] for x in left) == ["data/omics/b1/artifacts/broken.gz", "data/omics/reviewed/r1/paper.pdf.gz"]
    assert not (repo / paper["path"]).exists()
    manifest = (repo / evict.MANIFEST).read_text().splitlines()
    assert [json.loads(x)["path"] for x in manifest] == [m["path"] for m in moved]

    # A second apply adds to the manifest and keeps what is there.
    broken = next(x for x in lines if x["path"].endswith("broken.gz"))
    moved2, _ = evict.apply(repo, [broken], {broken["sha256"]})
    assert len(moved2) == 1 and len((repo / evict.MANIFEST).read_text().splitlines()) == 4
    assert evict.apply(repo, [], set()) == ([], [])

    written = evict.restore(repo, objects, [paper["path"]])
    assert written == [paper["path"]]
    assert gzip.decompress((repo / paper["path"]).read_bytes()) == b"%PDF-1.7 paper"
    assert len(evict.restore(repo, objects)) == 4
    assert (repo / "data/omics/b1/artifacts/table.xlsx").read_bytes() == b"PK workbook"


def test_restore_refuses_bad_objects(repo, tmp_path):
    lines = evict.plan(repo, ["data/omics/b1/artifacts/table.xlsx"])
    evict.apply(repo, lines, {lines[0]["sha256"]})
    (repo / evict.MANIFEST).write_text("\n" + (repo / evict.MANIFEST).read_text() + "\n")
    objects = tmp_path / "objects"
    objects.mkdir()
    (objects / f"{lines[0]['sha256']}.gz").write_bytes(gzip.compress(b"other bytes"))
    with pytest.raises(ValueError, match="does not hash"):
        evict.restore(repo, objects)
    row = json.loads((repo / evict.MANIFEST).read_text().splitlines()[1])
    row["stored_sha256"] = "0" * 64
    (repo / evict.MANIFEST).write_text(json.dumps(row) + "\n")
    (objects / f"{lines[0]['sha256']}.gz").write_bytes(gzip.compress(b"PK workbook"))
    with pytest.raises(ValueError, match="differ"):
        evict.restore(repo, objects)


def test_nothing_is_kept_without_tests(tmp_path):
    assert evict.kept(tmp_path) == set()


def test_cli_evict(repo, tmp_path, capsys):
    plan = tmp_path / "plan.jsonl"
    root = ["--root", str(repo)]
    assert cli.main(["evict", "plan", *root]) == 2
    assert cli.main(["evict", "plan", "--out", str(plan), *root]) == 0
    assert "5 files" in capsys.readouterr().err
    objects = tmp_path / "objects"
    assert cli.main(["evict", "stage", *root]) == 2
    assert cli.main(["evict", "stage", "--plan", str(plan), "--objects", str(objects), *root]) == 0
    present = tmp_path / "present.txt"
    present.write_text(json.loads(plan.read_text().splitlines()[2])["sha256"] + "\n")
    assert cli.main(["evict", "apply", *root]) == 2
    assert cli.main(["evict", "apply", "--plan", str(plan), "--present", str(present), *root]) == 0
    out = capsys.readouterr()
    assert "moved 1 files" in out.err and out.out.count("left\t") == 4
    assert cli.main(["evict", "restore", *root]) == 2
    assert cli.main(["evict", "restore", "--objects", str(objects), *root]) == 0
    assert "restored 1 files" in capsys.readouterr().err


def test_the_package_runs_its_command_as_a_module(monkeypatch):
    import runpy

    monkeypatch.setattr(cli, "main", lambda: 3)
    with pytest.raises(SystemExit) as stop:
        runpy.run_module("kb.format", run_name="__main__")
    assert stop.value.code == 3

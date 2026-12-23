import io
import json
import sys
import zipfile
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "gold"), str(HERE.parent / "benchmark")]
import sources  # noqa: E402


def zipped(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as zf:
        zf.writestr("tables/", b"")
        for name, raw in members.items():
            zf.writestr(name, raw)
    return buffer.getvalue()


PAPER = {
    "doi": "10.1/x",
    "paper_key": "x",
    "grid_sha256": "pinned",
    "files": [
        {"sha256": "a", "path": "article/paper.xml"},
        {"sha256": "z", "path": "supp/", "unpacked_from_zip": True},
    ],
}
OBJECTS = {
    "a": b"<article/>",
    "z": zipped({"tables/t1.csv": b"1,2\n", "__MACOSX/._t1.csv": b"junk", "../outside.txt": b"escape"}),
}


def test_a_folder_holds_each_object_and_the_members_of_each_zip(tmp_path):
    folder = tmp_path / "folders" / "x"
    sources.build_folder(folder, PAPER, OBJECTS.get)
    assert (folder / "article/paper.xml").read_bytes() == b"<article/>"
    assert (folder / "supp/tables/t1.csv").read_bytes() == b"1,2\n"
    assert not (folder / "supp/__MACOSX").exists()
    assert not (folder / "outside.txt").exists()
    manifest = json.loads((folder / "manifest.json").read_text())
    assert manifest["doi"] == "10.1/x"
    assert manifest["files"][0] == {"sha256": "a", "path": "article/paper.xml"}
    assert manifest["files"][1]["members"] == ["supp/tables/t1.csv"]


def test_an_object_the_mirror_does_not_hold_stops_the_build(tmp_path):
    with pytest.raises(SystemExit, match="source object a is not on the release mirror"):
        sources.build_folder(tmp_path / "x", PAPER, lambda sha: None)


def test_the_prepass_is_written_only_when_the_grid_hash_is_the_pinned_one(tmp_path, monkeypatch):
    import grid

    rows = [{"value": "0.9", "b": 1, "a": 2}]
    monkeypatch.setattr(grid, "run", lambda folder, key: ({"grid_sha256": "pinned", "paper": key}, rows))
    out = tmp_path / "prepass" / "x"
    sources.build_prepass(tmp_path / "x", out, PAPER)
    assert json.loads((out / "prepass.json").read_text()) == {"grid_sha256": "pinned", "paper": "x"}
    assert (out / "grid.jsonl").read_text() == '{"a": 2, "b": 1, "value": "0.9"}\n'

    monkeypatch.setattr(grid, "run", lambda folder, key: ({"grid_sha256": "other"}, rows))
    with pytest.raises(SystemExit, match="grid hash other differs from the pinned pinned"):
        sources.build_prepass(tmp_path / "x", tmp_path / "prepass" / "y", PAPER)
    assert not (tmp_path / "prepass" / "y").exists()


def test_an_object_is_fetched_from_the_mirror_then_read_from_the_cache(monkeypatch):
    import common

    calls = []
    monkeypatch.setattr(common, "fetch_public_release_object", lambda sha: calls.append(("fetch", sha)))
    monkeypatch.setattr(common, "read_archive_bytes", lambda sha: calls.append(("read", sha)) or b"bytes")
    assert sources.release_object("abc") == b"bytes"
    assert calls == [("fetch", "abc"), ("read", "abc")]


def test_main_builds_the_named_papers_or_all_of_them(tmp_path, monkeypatch, capsys):
    pinned = tmp_path / "dev-sources.json"
    pinned.write_text(json.dumps({"b": PAPER, "a": {**PAPER, "files": PAPER["files"][:1]}}))
    built = []
    monkeypatch.setattr(sources, "PINNED", pinned)
    monkeypatch.setattr(sources, "build_folder", lambda folder, paper, read: built.append(("folder", folder.name)))
    monkeypatch.setattr(sources, "build_prepass", lambda folder, out, paper: built.append(("prepass", out.name)))
    assert sources.main(["--out", str(tmp_path / "out")]) == 0
    assert built == [("folder", "a"), ("prepass", "a"), ("folder", "b"), ("prepass", "b")]
    assert capsys.readouterr().out == "a 1 files\nb 2 files\n"
    built.clear()
    assert sources.main(["--out", str(tmp_path / "out"), "--paper", "b"]) == 0
    assert built == [("folder", "b"), ("prepass", "b")]

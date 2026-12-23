from __future__ import annotations

import json

import pytest

from kb.pipeline import works

from .conftest import SHA, XML, make_work


def test_from_index_joins_works_and_files(tmp_path):
    (tmp_path / "works.jsonl").write_text(
        json.dumps({"work_id": "doi:10.1/a", "kind": "paper", "title": None, "files": 2, "head": "v2", "metadata": "m"})
        + "\n"
        + json.dumps({"work_id": "github:o/r", "kind": "repository", "title": "R", "files": 0})
        + "\n"
    )
    (tmp_path / "files.jsonl").write_text(
        json.dumps(
            {
                "work_id": "doi:10.1/a",
                "sha256": SHA,
                "role": "article-xml",
                "media_type": "application/xml",
                "bytes": 10,
                "path": "archive/papers/doi/x/v1/content/article.xml",
            }
        )
        + "\n"
    )
    got = works.from_index(tmp_path, [make_work()])
    assert [w.work_id for w in got] == ["doi:10.1/a", "github:o/r"]
    assert got[0].title == "" and got[0].files[0].path.endswith("article.xml") and got[1].files == []
    assert got[0].files[0].source_ids == ["src-x"]
    # A new archive version that only rewrites metadata must not make every stage run again.
    assert not {"head", "metadata"} & set(got[0].model_dump())


def test_from_repository_builds_the_default_list_when_missing(tmp_path, monkeypatch):
    with pytest.raises(SystemExit):
        works.from_repository(tmp_path / "missing.jsonl")
    target = tmp_path / "works.jsonl"
    monkeypatch.setattr(works, "WORKS", target)
    monkeypatch.setattr(
        works.legacy,
        "file",
        lambda rel, name: type(
            "B", (), {"render": staticmethod(lambda root: (make_work().model_dump_json() + "\n", "{}"))}
        ),
    )
    assert [w.work_id for w in works.from_repository(target)] == ["doi:10.1/x"] and target.is_file()


def test_object_reader_checks_the_hash_and_falls_back(tmp_path):
    (tmp_path / SHA).write_bytes(XML)
    read = works.object_reader(tmp_path, lambda sha: b"fallback")
    assert read(SHA) == XML and read("b" * 64) == b"fallback"
    (tmp_path / SHA).write_bytes(b"tampered")
    with pytest.raises(ValueError, match="does not match"):
        read(SHA)
    assert works.object_reader(None, lambda sha: None)(SHA) is None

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


def test_a_second_copy_of_a_full_text_is_left_out(tmp_path):
    """Rule A39: a file marked second_copy is skipped when the work holds another file of its role."""
    first, copy, alone, earlier = "a" * 64, "b" * 64, "c" * 64, "d" * 64
    (tmp_path / "works.jsonl").write_text(json.dumps({"work_id": "doi:10.1/a", "kind": "paper", "title": "P"}) + "\n")
    rows = [
        {"sha256": first, "role": "article-xml", "path": "x/article.xml"},
        {"sha256": copy, "role": "article-xml", "path": "x/article-2.xml", "second_copy": True},
        # the only file of its role is read, marked or not
        {"sha256": alone, "role": "article-pdf", "path": "x/article-2.pdf", "second_copy": True},
        # the preprint of the paper, held beside the article, is not read as the article
        {"sha256": earlier, "role": "preprint", "path": "x/article.pdf"},
    ]
    (tmp_path / "files.jsonl").write_text(
        "".join(json.dumps({"work_id": "doi:10.1/a", "media_type": "x", "bytes": 1, **r}) + "\n" for r in rows)
    )
    got = works.from_index(tmp_path)[0]
    assert [f.sha256 for f in got.files] == [first, alone]


def test_the_members_of_a_withdrawn_packed_file_take_its_source_ids(tmp_path):
    # the repository's source record cites the zip (SHA); the index now lists its two members only
    member, other = "c" * 64, "d" * 64
    (tmp_path / "works.jsonl").write_text(json.dumps({"work_id": "doi:10.1/a", "kind": "dataset", "title": "D"}) + "\n")
    rows = [{"work_id": "doi:10.1/a", "sha256": sha, "role": "supplement", "media_type": "text/csv", "bytes": 1,
             "path": f"archive/x/{sha[:2]}.csv"} for sha in (member, other)]  # fmt: skip
    (tmp_path / "files.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    withdrawn = [{"sha256": SHA, "members": {"a.csv": member}}, {"sha256": "e" * 64, "members": {"b.csv": other}}]
    (tmp_path / "withdrawn.jsonl").write_text("".join(json.dumps(r) + "\n" for r in withdrawn))
    got = works.from_index(tmp_path, [make_work()])[0]
    # the member of the cited zip is cited; the member of a zip no source record cites is not
    assert {f.sha256: f.source_ids for f in got.files} == {member: ["src-x"], other: []}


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

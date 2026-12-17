import gzip
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crate  # noqa: E402
import migrate  # noqa: E402
import validate  # noqa: E402
import ocfl_store as ocfl  # noqa: E402

CREATED = "2026-12-17T16:00:00Z"


def test_object_paths():
    assert crate.object_path("doi:10.1038/s41467-025-64972-0", "paper") == "papers/doi/10.1038_s41467-025-64972-0"
    assert crate.object_path("arxiv:2401.01234", "paper") == "papers/arxiv/2401.01234"
    assert crate.object_path("github:org/repo", "repository") == "repositories/github/org_repo"
    assert crate.object_path("huggingface:datasets/a/b", "repository") == "repositories/huggingface/datasets_a_b"
    long = crate.object_path("url:example.org/" + "x" * 300, "other")
    assert long.startswith("pages/url/example.org_x") and len(long.split("/")[-1]) == crate.MAX_SLUG


def f(sha, role, media, origin, seen="2026-12-01T00:00:00Z", licence="CC BY 4.0"):
    return {"sha256": sha, "role": role, "media_type": media, "origin": origin, "first_seen_at": seen,
            "bytes": 3, "licence": licence, "tier": "t0-public", "visibility": "public",
            "copies": ["r2"], "source_ids": ["s1"]}


def test_file_names_by_role_and_unique():
    files = [f("a" * 64, "article-pdf", "application/pdf", "https://x.org/p.pdf"),
             f("b" * 64, "article-pdf", "application/pdf", "https://x.org/q.pdf", seen="2026-12-02T00:00:00Z"),
             f("c" * 64, "supplement", "text/csv", "https://x.org/media/Table%20S1.csv"),
             f("d" * 64, "supplement", "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
               "https://x.org/media/suppl"),
             f("e" * 64, "file", "text/plain",
               "https://raw.githubusercontent.com/org/repo/abc123/src/run.py")]
    names = crate.file_names(files)
    assert names["a" * 64] == "article.pdf" and names["b" * 64] == "article-2.pdf"
    assert names["c" * 64] == "supplements/Table_S1.csv"
    assert names["d" * 64] == "supplements/suppl.xlsx"
    assert names["e" * 64] == "files/src/run.py"
    assert names == crate.file_names(list(reversed(files)))


@pytest.mark.parametrize("text,url", [
    ("CC BY 4.0", "https://creativecommons.org/licenses/by/4.0/"),
    ("CC-BY-NC-ND-4.0", "https://creativecommons.org/licenses/by-nc-nd/4.0/"),
    ("http://creativecommons.org/licenses/by-nc/4.0/", "https://creativecommons.org/licenses/by-nc/4.0/"),
    ("cc by", None), ("MIT (repository LICENSE)", "https://spdx.org/licenses/MIT"),
    ("apache-2.0", "https://spdx.org/licenses/Apache-2.0"), (None, None),
    ("Not stated on the retrieved page", None),
])
def test_licence_url(text, url):
    assert crate.licence_url(text) == url


def test_versions_are_forward_deltas(tmp_path):
    obj = tmp_path / "o"
    inv, writes = ocfl.plan_version("doi:1", {"a.txt": b"one", "b.txt": b"two"}, None, CREATED, "first", migrate.USER)
    ocfl.write_version(obj, inv, writes)
    assert ocfl.check_object(obj) == []
    assert ocfl.plan_version("doi:1", {"a.txt": b"one", "b.txt": b"two"}, inv, CREATED, "same", migrate.USER) is None
    inv2, writes2 = ocfl.plan_version("doi:1", {"a.txt": b"one", "b.txt": b"two!", "c.txt": b"two"}, inv, CREATED,
                                      "second", migrate.USER)
    assert inv2["head"] == "v2" and set(writes2) == {"v2/content/b.txt"}
    ocfl.write_version(obj, inv2, writes2)
    assert (obj / "v1/content/b.txt").read_bytes() == b"two"
    assert ocfl.check_object(obj) == []
    assert sorted(p for ps in inv2["versions"]["v2"]["state"].values() for p in ps) == ["a.txt", "b.txt", "c.txt"]
    (obj / "v1/content/a.txt").write_bytes(b"changed")
    assert ocfl.check_object(obj) == ["digest mismatch v1/content/a.txt"]


def store(tmp_path, blobs):
    objects = tmp_path / "objects"
    objects.mkdir(exist_ok=True)
    for data in blobs:
        (objects / f"{ocfl.sha256(data)}.gz").write_bytes(gzip.compress(data))
    return objects


def work(wid, kind, blobs, roles):
    return {"work_id": wid, "kind": kind, "title": f"title {wid}", "year": 2025, "flags": [],
            "versions": [{"source_id": "s1", "url": "https://x.org", "stored": True}],
            "files": [f(ocfl.sha256(b), r, m, o) for b, (r, m, o) in zip(blobs, roles)]}


def test_migrate_builds_objects_index_and_versions(tmp_path):
    pdf, xml, py = b"%PDF article", b"<article/>", b"print(1)"
    objects = store(tmp_path, [pdf, xml, py])
    works = [work("doi:10.1/x", "paper", [pdf, xml], [("article-pdf", "application/pdf", "https://x.org/x.pdf"),
                                                      ("article-xml", "application/xml", "https://x.org/x.xml")]),
             work("github:o/r", "repository", [py], [("file", "text/plain",
                                                      "https://raw.githubusercontent.com/o/r/abc/run.py")]),
             work("doi:10.1/missing", "paper", [b"absent"], [("article-pdf", "application/pdf", "https://x.org/m")])]
    rep = migrate.migrate(works, objects, None, tmp_path / "out", CREATED, "test")
    assert rep["outcome"] == {"new": 2, "skipped-missing-bytes": 1}
    assert list(rep["missing_bytes"]) == ["doi:10.1/missing"]
    stray = b"not in any work"
    store(tmp_path, [stray])
    assert migrate.unindexed(objects, {f["sha256"] for w in works for f in w["files"]}) == [
        {"sha256": ocfl.sha256(stray), "bytes": len(stray), "media_type": "text/plain", "doi_seen": None}]
    assert migrate.sniff(b"%PDF-1.7 doi 10.1/x") == "application/pdf"
    assert migrate.sniff(b"  <!DOCTYPE html><html>") == "text/html"
    root = tmp_path / "out/archive"
    paper = root / "papers/doi/10.1_x"
    assert (root / ocfl.ROOT_DECLARATION).read_text() == "ocfl_1.1\n"
    assert (paper / "v1/content/article.pdf").read_bytes() == pdf
    assert ocfl.check_object(paper) == []
    meta = json.loads((paper / "v1/content/ro-crate-metadata.json").read_text())
    root_entity = meta["@graph"][1]
    assert root_entity["identifier"] == "doi:10.1/x" and root_entity["license"]["@id"].endswith("/by/4.0/")
    assert {e["@id"] for e in meta["@graph"][2:]} == {"article.pdf", "article.xml"}
    rows = [json.loads(x) for x in (tmp_path / "out/index/files.jsonl").read_text().splitlines()]
    assert {r["path"] for r in rows} >= {"archive/papers/doi/10.1_x/v1/content/article.pdf",
                                          "archive/repositories/github/o_r/v1/content/files/run.py"}
    if importlib.util.find_spec("ocfl"):
        assert validate.validate(str(root)) == (True, 2, 2)

    # A second run against the bucket's copy: unchanged works write nothing, a changed one a v2.
    existing = tmp_path / "out/archive"
    supp = b"a,b\n1,2\n"
    store(tmp_path, [supp])
    works[0]["files"].append(f(ocfl.sha256(supp), "supplement", "text/csv", "https://x.org/suppl/s1.csv"))
    rep2 = migrate.migrate(works[:2], objects, existing, tmp_path / "out2", CREATED, "second")
    assert rep2["outcome"] == {"new-version": 1, "unchanged": 1}
    changed = tmp_path / "out2/archive/papers/doi/10.1_x"
    assert sorted(p.relative_to(changed).as_posix() for p in changed.rglob("*") if p.is_file()) == [
        "inventory.json", "inventory.json.sha256", "v2/content/ro-crate-metadata.json",
        "v2/content/supplements/s1.csv", "v2/inventory.json", "v2/inventory.json.sha256"]
    assert not (tmp_path / "out2/archive" / ocfl.ROOT_DECLARATION).exists()
    assert not (tmp_path / "out2/archive/repositories").exists()
    if importlib.util.find_spec("ocfl"):
        merged = tmp_path / "merged"
        shutil.copytree(existing, merged)
        shutil.copytree(tmp_path / "out2/archive", merged, dirs_exist_ok=True)
        assert validate.validate(str(merged)) == (True, 2, 2)
        (merged / "papers/doi/10.1_x/v1/content/article.pdf").write_bytes(b"tampered")
        assert validate.validate(str(merged))[0] is False


def test_bytes_that_do_not_match_their_key_are_refused(tmp_path):
    objects = tmp_path / "objects"
    objects.mkdir()
    (objects / f"{'0' * 64}.gz").write_bytes(gzip.compress(b"x"))
    with pytest.raises(ValueError):
        migrate.read_object(objects, "0" * 64)


def test_clashing_folders_are_refused(tmp_path):
    works = [work("url:a/b", "other", [], []), work("url:a_b", "other", [], [])]
    with pytest.raises(ValueError):
        migrate.migrate(works, tmp_path, None, tmp_path / "out", CREATED, "x")

import bz2
import gzip
import importlib.util
import io
import json
import lzma
import re
import shutil
import sys
import tarfile
import zipfile
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crate  # noqa: E402
import describe  # noqa: E402
import migrate  # noqa: E402
import needed  # noqa: E402
import unpack  # noqa: E402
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
                                                      "https://raw.githubusercontent.com/o/r/abc/run.md")]),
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
    assert {e["@id"] for e in meta["@graph"] if e["@type"] == "File"} == {"article.pdf", "article.xml"}
    rows = [json.loads(x) for x in (tmp_path / "out/index/files.jsonl").read_text().splitlines()]
    assert {r["path"] for r in rows} >= {"archive/papers/doi/10.1_x/v1/content/article.pdf",
                                          "archive/repositories/github/o_r/v1/content/files/run.md"}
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


def test_a_build_never_drops_what_the_archive_holds(tmp_path):
    pdf, extra = b"%PDF article", b"extra file"
    objects = store(tmp_path, [pdf, extra])
    w = work("doi:10.1/x", "paper", [pdf], [("article-pdf", "application/pdf", "https://x.org/x.pdf")])
    added = work("doi:10.1/x", "paper", [extra], [("other", "text/plain", "")])
    added["files"][0]["origin"] = None
    migrate.migrate([w], objects, None, tmp_path / "a", CREATED, "first", [added])
    # The extra file came from the inbox: the next build has only the index's works, and no bytes for it.
    (objects / f"{ocfl.sha256(extra)}.gz").unlink()
    rep = migrate.migrate([w], objects, tmp_path / "a/archive", tmp_path / "b", CREATED, "second")
    assert rep["outcome"] == {"unchanged": 1}
    rows = [json.loads(x) for x in (tmp_path / "b/index/files.jsonl").read_text().splitlines()]
    assert sorted(r["name"] for r in rows) == ["article.pdf", f"other/{ocfl.sha256(extra)[:12]}.txt"]
    # A work held only in the archive (not in the index's works) stays indexed too.
    rep = migrate.migrate([], objects, tmp_path / "a/archive", tmp_path / "c", CREATED, "third")
    assert rep["outcome"] == {"unchanged": 1} and rep["indexed_works"] == 1


def test_ingest_files_uploads_and_unindexed_objects(tmp_path, monkeypatch):
    import ingest
    monkeypatch.setattr(ingest, "check", lambda data, media: ("ok", 5000) if b"good" in data else ("thin", 3))
    known_pdf = b"%PDF known"
    objects = store(tmp_path, [known_pdf, b"%PDF-1.4 doi:10.1234/x supplement copy", b"loose bytes"])
    known = work("doi:10.1234/x", "paper", [known_pdf], [("article-pdf", "application/pdf", "https://x.org/x.pdf")])
    inbox = tmp_path / "inbox"
    up = inbox / "2026-12-17/u1"
    up.mkdir(parents=True)
    (up / "paper.pdf").write_bytes(b"%PDF good article")
    (up / "page.html").write_bytes(b"<html>thin landing page</html>")
    (up / "upload.json").write_text(json.dumps({"work_id": "doi:10.2/Y", "title": "Y", "files": [
        {"name": "paper.pdf", "url": "https://y.org/y.pdf", "role_hint": "article-pdf", "licence": "CC BY 4.0"},
        {"name": "page.html", "url": "https://y.org/y", "role_hint": "article-html"}]}))
    bad = inbox / "2026-12-17/u2"
    bad.mkdir(parents=True)
    (bad / "x.txt").write_bytes(b"no id here")
    (bad / "upload.json").write_text(json.dumps({"files": [{"name": "x.txt", "role_hint": "other"}]}))
    done = inbox / "2026-12-16/u0"
    done.mkdir(parents=True)
    (done / "upload.json").write_text("{}")
    (done / "ingest-report.json").write_text("{}")
    reports = tmp_path / "reports"
    extras = ingest.run([known], inbox, objects, None, reports, CREATED)
    by_id = {w["work_id"]: w for w in extras}
    assert {f["role"] for f in by_id["doi:10.2/y"]["files"]} == {"article-pdf", "landing-page"}
    assert json.loads((reports / "2026-12-17/u2/ingest-report.json").read_text())["status"] == "refused"
    assert not (reports / "2026-12-16").exists()
    assert [f["role"] for f in by_id["doi:10.1234/x"]["files"]] == ["other"]
    loose = [w for w in extras if w["kind"] == "unidentified"]
    assert len(loose) == 1 and loose[0]["work_id"].startswith("sha256:")
    rep = migrate.migrate([known], objects, None, tmp_path / "out", CREATED, "ingest", extras)
    assert rep["unindexed"] == [] and rep["outcome"] == {"new": 3}
    assert (tmp_path / f"out/archive/unidentified/sha256/{loose[0]['work_id'][7:]}/v1/content/object.txt").is_file()
    if importlib.util.find_spec("ocfl"):
        assert validate.validate(str(tmp_path / "out/archive")) == (True, 3, 3)
    assert ingest.normalise("arxiv:2401.01234v2") == "arxiv:2401.01234"
    assert ingest.normalise("doi:10.1101/2024.01.02.123456v2") == "doi:10.1101/2024.01.02.123456"


def test_a_malformed_upload_is_refused_and_the_others_are_filed(tmp_path, monkeypatch):
    import ingest
    monkeypatch.setattr(ingest, "check", lambda data, media: ("ok", 5000))
    objects = store(tmp_path, [])
    texts = {"a": "not json", "b": "[]", "c": json.dumps({"work_id": "doi:10.1/c", "files": [{"url": "https://x.org"}]}),
             "d": json.dumps({"work_id": "doi:10.1/d", "files": [{"name": "p.pdf", "role_hint": "article-pdf"}]})}
    for name, text in texts.items():
        up = tmp_path / "inbox/2026-12-22" / name
        up.mkdir(parents=True)
        (up / "p.pdf").write_bytes(b"%PDF " + name.encode())
        (up / "upload.json").write_text(text)
    extras = ingest.run([], tmp_path / "inbox", objects, None, tmp_path / "reports", CREATED)
    assert [w["work_id"] for w in extras] == ["doi:10.1/d"]
    reports = {p.parent.name: json.loads(p.read_text()) for p in (tmp_path / "reports").rglob("ingest-report.json")}
    assert {k: r["status"] for k, r in reports.items()} == {"a": "refused", "b": "refused", "c": "refused", "d": "filed"}
    assert "does not follow the format" in reports["a"]["reason"]


def test_a_work_id_has_one_spelling():
    import ingest
    assert ingest.normalise("GitHub:Owner/Name") == "github:owner/name"
    assert ingest.normalise("huggingface:datasets/A/b") == "huggingface:datasets/a/b"
    assert ingest.normalise("pmc:pmc123") == "pmc:PMC123"


def test_code_repositories_ride_along_without_new_versions(tmp_path):
    import ingest
    pdf = b"%PDF article"
    objects = store(tmp_path, [pdf])
    w = work("doi:10.1/x", "paper", [pdf], [("article-pdf", "application/pdf", "https://x.org/x.pdf")])
    first = migrate.migrate([w], objects, None, tmp_path / "a", CREATED, "first")
    again = migrate.migrate([w], objects, tmp_path / "a/archive", tmp_path / "b", CREATED, "same")
    assert first["outcome"] == {"new": 1} and again["outcome"] == {"unchanged": 1}
    up = tmp_path / "inbox/2026-12-18/r1"
    up.mkdir(parents=True)
    (up / "upload.json").write_text(json.dumps({"work_id": "doi:10.1/x", "files": [], "code_repositories": [
        {"url": "https://github.com/a/b", "relation": "own"}, {"url": "https://github.com/c/d"}, "junk"]}))
    lost = tmp_path / "inbox/2026-12-18/r2"
    lost.mkdir(parents=True)
    (lost / "upload.json").write_text(json.dumps({"work_id": "doi:10.9/none", "files": [],
                                                  "code_repositories": [{"url": "https://github.com/e/f"}]}))
    extras = ingest.run([], tmp_path / "inbox", objects, tmp_path / "a/archive", tmp_path / "reports", CREATED)
    repo_only = [x for x in extras if x["work_id"] == "doi:10.1/x"][0]
    assert repo_only["files"] == [] and len(repo_only["code_repositories"]) == 2
    rep = migrate.migrate([w], objects, tmp_path / "a/archive", tmp_path / "c", CREATED, "repos", extras)
    assert rep["outcome"] == {"new-version": 1}
    doc = json.loads(next((tmp_path / "c/archive").rglob("ro-crate-metadata.json")).read_text())
    root = next(e for e in doc["@graph"] if e["@id"] == "./")
    assert root["codeRepository"] == ["https://github.com/a/b"]
    back, _, _ = crate.files_from_crate(doc)
    assert back["code_repositories"][1] == {"url": "https://github.com/c/d", "relation": "mentioned"}
    merged = migrate.merge_repos([{"url": "u", "relation": "mentioned"}], [{"url": "u", "relation": "own"}])
    assert merged == [{"url": "u", "relation": "own"}]


OLD = {"@context": [], "@graph": [
    {"@id": "ro-crate-metadata.json"},
    {"@id": "./", "identifier": "doi:10.1/x", "name": "doi:10.1/x", "rw:kind": "paper", "rw:flags": [],
     "rw:sourceRecords": [{"source_id": "s 1", "url": "https://x.org", "stored": True, "licence": "MIT"}],
     "rw:codeRepositories": [{"url": "https://github.com/a/b", "relation": "own"}]},
    {"@id": "article.pdf", "@type": "File", "sha256": "a" * 64, "encodingFormat": "application/pdf",
     "contentSize": "3", "sdDatePublished": "2026-12-01T00:00:00Z", "rw:role": "article-pdf", "rw:tier": "t0-public",
     "rw:visibility": "public", "rw:copies": ["r2"], "rw:sourceIds": ["s 1"],
     "rw:checkResult": {"verdict": "ok", "words": 5000}}]}


def test_metadata_of_the_old_form_is_read_and_rewritten_once():
    """The nested form written until 22 December 2026 loses nothing but its tiers, and the new form
    read back and written again is the same document, so a build does not add a version every run."""
    w, _, names = crate.files_from_crate(OLD)
    new = crate.crate(w, names)
    back, _, names_again = crate.files_from_crate(new)
    assert (back, names_again) == (w, names)
    assert crate.crate(back, names_again) == new
    assert back["files"][0]["check"] == {"verdict": "ok", "words": 5000}
    assert back["versions"] == OLD["@graph"][1]["rw:sourceRecords"]
    root = new["@graph"][1]
    assert (root["datePublished"], root["rw:datePublishedFrom"], back["year"]) == ("2026-12-01", "retrieval", None)
    assert root["license"] == crate.NO_LICENCE
    assert "rw:tier" not in json.dumps(new)


def test_the_root_licence_and_date():
    w = work("doi:10.1/x", "paper", [b"a", b"b"], [("article-pdf", "application/pdf", "https://x.org/x.pdf"),
                                                  ("supplement", "text/csv", "https://x.org/s.csv")])
    root = lambda: crate.crate(w, crate.file_names(w["files"]))["@graph"][1]
    assert root()["license"] == {"@id": "https://creativecommons.org/licenses/by/4.0/"}
    assert (root()["datePublished"], root()["rw:datePublishedFrom"]) == ("2025", "work")
    w["files"][1]["licence"] = "MIT"
    assert root()["license"] == crate.MIXED_LICENCE
    w.update(files=[], year=None, versions=[{"source_id": "s", "retrieved_at": "2026-09-16T10:31:54.531595+00:00"}])
    assert root()["datePublished"] == "2026-09-16" and root()["license"] == crate.NO_LICENCE
    assert crate.licence_entity("https://spdx.org/licenses/MIT")["name"] == "MIT"
    assert crate.licence_entity("https://creativecommons.org/licenses/by-nc/4.0/")["name"] == "CC BY-NC 4.0"


def test_data_files_are_supplements():
    import build
    paper = lambda origin, media="binary/octet-stream": build.file_role({"media_type": media, "origin": origin}, "paper")
    assert paper("https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/sciadv.x_data_files_s1_and_s2.zip") == "supplement"
    assert paper("https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/elife-1-supp1.xlsx") == "supplement"
    assert paper("https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/ADVS-s001.docx") == "supplement"
    assert paper("https://zenodo.org/api/records/1/files/calls.bed/content") == "supplement"
    assert paper("https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/PMC1.1.pdf", "application/pdf") == "article-pdf"
    assert paper("https://pmc-oa-opendata.s3.amazonaws.com/PMC1.1/PMC1.1.xml", "application/xml") == "article-xml"
    assert paper("https://x.org/paper.pdf", "application/pdf") == "article-pdf"


def test_a_build_reads_only_what_the_archive_does_not_hold(tmp_path, monkeypatch, capsys):
    pdf, new, stray, both = b"%PDF article", b"<article/>", b"stray", b"shared data"
    role = ("article-pdf", "application/pdf", "https://x.org/x.pdf")
    xml, data = ("article-xml", "application/xml", "https://x.org/x.xml"), ("supplement", "text/csv", "https://x.org/t.csv")
    full = store(tmp_path, [pdf, new, stray, both])
    first = [work("doi:10.1/x", "paper", [pdf, both], [role, data])]
    migrate.migrate(first, full, None, tmp_path / "out", CREATED, "first")
    existing = tmp_path / "out/archive"
    # x gains a file; y is new and holds a file that x already holds.
    works = [work("doi:10.1/x", "paper", [pdf, both, new], [role, data, xml]), work("doi:10.1/y", "paper", [both], [data])]
    flat = {ocfl.sha256(b) for b in (pdf, new, stray, both)}
    copies = dict(reversed(c) for c in needed.needed(works, migrate.load_archive(existing), flat))
    base = "archive/papers/doi/10.1_x/"
    assert copies == {f"{ocfl.sha256(new)}.gz": f"{ocfl.sha256(new)}.gz", f"{ocfl.sha256(stray)}.gz": f"{ocfl.sha256(stray)}.gz",
                      ocfl.sha256(both): base + "v1/content/supplements/t.csv"}
    # A build from those copies alone writes what a build from the whole flat store writes.
    few = tmp_path / "few"
    few.mkdir()
    for name, key in copies.items():
        shutil.copy(tmp_path / "out" / key if key.startswith("archive/") else full / key, few / name)
    for objects, out in ((full, "a"), (few, "b")):
        migrate.migrate(works, objects, existing, tmp_path / out, CREATED, "second")
    written = [{p.relative_to(tmp_path / o).as_posix(): p.read_bytes() for p in (tmp_path / o).rglob("*") if p.is_file()} for o in "ab"]
    assert written[0] == written[1] and len(written[0]) > 8
    # The command: other keys at the bucket root are ignored.
    (tmp_path / "flat.txt").write_text(f"{ocfl.sha256(stray)}.gz\nREADME.md\n")
    monkeypatch.setattr(migrate.works_build, "load", lambda root: ([], {}))
    monkeypatch.setattr(sys, "argv", ["needed", "--flat", str(tmp_path / "flat.txt"), "--existing", str(existing),
                                      "--out", str(tmp_path / "copies.tsv")])
    assert needed.main() == 0
    assert json.loads(capsys.readouterr().out) == {"flat_store_objects": 1, "to_download": 1, "from": {"flat store": 1}}
    assert (tmp_path / "copies.tsv").read_text() == f"{ocfl.sha256(stray)}.gz\t{ocfl.sha256(stray)}.gz\n"


def test_code_is_linked_and_not_copied_from_a_code_host(tmp_path):
    import ingest
    import program_source
    raw = "https://raw.githubusercontent.com/a/b/abc/"
    assert program_source.copied_from_a_code_host(raw + "run.PY")
    assert program_source.copied_from_a_code_host("https://github.com/a/b/blob/main/n.ipynb?raw=1")
    for kept in (raw + "README.md", raw + "scores.csv", "https://zenodo.org/records/1/files/train.py", "train.py", None):
        assert not program_source.copied_from_a_code_host(kept), kept
    # From the inbox: the script from GitHub is refused with the reason; the same kind of file from
    # the paper's supplement, and the table beside it, are filed.
    up = tmp_path / "inbox/2026-12-23/u1"
    up.mkdir(parents=True)
    for name in ("train.py", "supplement-code.py", "scores.csv"):
        (up / name).write_bytes(name.encode())
    (up / "upload.json").write_text(json.dumps({"work_id": "doi:10.1/y", "files": [
        {"name": "train.py", "url": raw + "train.py"}, {"name": "supplement-code.py", "url": "https://x.org/suppl/code.py"},
        {"name": "scores.csv", "url": raw + "scores.csv"}],
        "code_repositories": [{"url": "https://github.com/a/b", "relation": "own"}]}))  # fmt: skip
    (tmp_path / "objects-in").mkdir()
    filed, report = ingest.ingest_upload(up, "2026-12-23/u1", tmp_path / "objects-in", CREATED)
    assert report["refused_files"] == [{"name": "train.py", "reason": ingest.NO_CODE}] and len(filed["files"]) == 2
    # From any other route: a build leaves new code from a code host out and says so; what it held stays.
    script, table, later = b"import x\n", b"a,b\n1,2\n", b"library(y)\n"
    objects = store(tmp_path, [script, table, later])
    work_of = work("github:a/b", "repository", [script, table], [("file", "text/plain", raw + "eval.py"), ("file", "text/csv", raw + "scores.csv")])
    kept, refused = migrate.without_new_code([work_of], {})
    assert [f["origin"] for f in kept[0]["files"]] == [raw + "scores.csv"] and refused[0]["origin"] == raw + "eval.py"
    only = work("github:c/d", "repository", [script], [("file", "text/plain", raw + "eval.py")])
    assert migrate.without_new_code([only], {})[0] == []  # a work of nothing but code is not made
    first = migrate.migrate([work_of], objects, None, tmp_path / "a", CREATED, "first")
    assert first["files"] == 1 and len(first["program_source_refused"]) == 1
    held = {"github:a/b": {"inventory": {"manifest": {migrate.ocfl.sha256(script): ["v1/content/files/eval.py"]}}}}
    more = work("github:a/b", "repository", [script, later], [("file", "text/plain", raw + "eval.py"), ("file", "text/plain", raw + "plot.R")])
    kept, refused = migrate.without_new_code([more], held)
    assert [f["origin"] for f in kept[0]["files"]] == [raw + "eval.py"] and [r["origin"] for r in refused] == [raw + "plot.R"]
    # The index carries the links, so a reader finds a work's code without opening its metadata.
    linked = {**work("doi:10.1/x", "paper", [table], [("supplement", "text/csv", "https://x.org/s1.csv")]),
              "code_repositories": [{"url": "https://github.com/a/b", "relation": "own"}]}  # fmt: skip
    assert migrate.migrate([linked, work_of], objects, None, tmp_path / "b", CREATED, "links")["works_with_code_repositories"] == 1
    rows = {r["work_id"]: r for r in map(json.loads, (tmp_path / "b/index/works.jsonl").read_text().splitlines())}
    assert rows["doi:10.1/x"]["code_repositories"] == [{"url": "https://github.com/a/b", "relation": "own"}]
    assert "code_repositories" not in rows["github:a/b"]


# ------------------------------------------------------------------------------------------- packed files


def zipped(members):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
    return out.getvalue()


def tarred(members):
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w", format=tarfile.USTAR_FORMAT) as t:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))
    return out.getvalue()


def test_a_packed_file_is_told_from_its_bytes():
    assert unpack.packed_kind(zipped({"a.csv": b"1"})) == "zip"
    assert unpack.packed_kind(zipped({"[Content_Types].xml": b"<x/>", "xl/workbook.xml": b"<x/>"})) == ""
    assert unpack.packed_kind(tarred({"a": b"1"})) == "tar"
    assert unpack.packed_kind(gzip.compress(b"x")) == "gzip"
    assert unpack.packed_kind(bz2.compress(b"x")) == "bzip2" and unpack.packed_kind(lzma.compress(b"x")) == "xz"
    assert unpack.packed_kind(b"Rar!\x1a\x07\x00") == "rar" and unpack.packed_kind(b"%PDF-1.7") == ""
    assert unpack.suspect({"media_type": "application/octet-stream"}, "supplements/data")
    assert unpack.suspect({"media_type": "text/plain"}, "supplements/calls.vcf.gz")
    assert not unpack.suspect({"media_type": "application/pdf"}, "article.pdf")


def test_members_are_read_through_every_layer():
    inner = zipped({"deep/t.tsv": b"a\tb\n"})
    data = zipped({"Table S1.csv": b"a,b\n", "more.zip": inner, "__MACOSX/._x": b"junk", "empty.txt": b"", "d/": b""})
    assert unpack.members(data, "supplements/s.zip", "https://x.org/s.zip") == [
        ("Table S1.csv", b"a,b\n"), ("more.zip!/deep/t.tsv", b"a\tb\n")]
    ball = gzip.compress(tarred({"p/a.npy": b"1", "p/b.npy": b"2", ".DS_Store": b"junk", "none": b""}))
    assert unpack.members(ball, "supplements/Predictions.tar.gz", None) == [("p/a.npy", b"1"), ("p/b.npy", b"2")]
    assert unpack.members(gzip.compress(b"##vcf"), "supplements/calls.vcf.gz", None) == [("calls.vcf", b"##vcf")]
    assert unpack.members(bz2.compress(b"x"), "other/object", None) == [("object", b"x")]
    assert unpack.inner_name("a/b.tgz") == "b.tar" and unpack.inner_name("x.gz") == "x" and unpack.inner_name(".gz") == "content"


@pytest.mark.parametrize("data,origin,why", [
    (zipped({"r-main/run.py": b"1"}), "https://codeload.github.com/o/r/zip/abc", "a snapshot fetched from a code host (rule A20)"),
    (zipped({"r-main/.gitignore": b"x", "r-main/run.py": b"1"}), None, "a repository snapshot of unknown origin (rule A20)"),
    (b"Rar!\x1a\x07\x00rest", "https://x.org/s.rar", "no reader for rar"),
    (b"\x1f\x8bnot gzip at all", "https://x.org/s.gz", "unreadable: BadGzipFile"),
])
def test_what_is_left_packed_says_why(data, origin, why):
    with pytest.raises(unpack.Left, match=re.escape(why)):
        unpack.members(data, "supplements/s", origin)


def test_the_limits_leave_a_file_packed(monkeypatch):
    data = zipped({"a": b"12", "b": b"34", "c": b"56"})
    monkeypatch.setattr(unpack, "MAX_MEMBERS", 2)
    with pytest.raises(unpack.Left, match="over 2 members"):
        unpack.members(data, "s.zip", None)
    monkeypatch.setattr(unpack, "MAX_MEMBERS", 5000)
    monkeypatch.setattr(unpack, "MAX_TOTAL_BYTES", 5)
    with pytest.raises(unpack.Left, match="over 5 bytes unpacked"):
        unpack.members(data, "s.zip", None)
    monkeypatch.setattr(unpack, "MAX_MEMBER_BYTES", 1)
    with pytest.raises(unpack.Left, match="a member is over 1 bytes"):
        unpack.members(data, "s.zip", None)
    with pytest.raises(unpack.Left, match="a member is over 1 bytes"):
        unpack.members(gzip.compress(b"long"), "s.gz", None)
    monkeypatch.setattr(unpack, "MAX_MEMBER_BYTES", 10**6)
    monkeypatch.setattr(unpack, "MAX_TOTAL_BYTES", 10**6)
    monkeypatch.setattr(unpack, "MAX_DEPTH", 2)
    nested = zipped({"1.zip": zipped({"2.zip": zipped({"x": b"1"})})})
    with pytest.raises(unpack.Left, match="nested deeper than 2"):
        unpack.members(nested, "s.zip", None)
    # a packed member is not counted against the limits, only what is filed
    monkeypatch.setattr(unpack, "MAX_DEPTH", 5)
    monkeypatch.setattr(unpack, "MAX_MEMBERS", 1)
    assert unpack.members(nested, "s.zip", None) == [("1.zip!/2.zip!/x", b"1")]


def test_packed_files_are_unpacked_into_their_work_and_kept(tmp_path, monkeypatch, capsys):
    sheet = zipped({"[Content_Types].xml": b"<x/>", "xl/workbook.xml": b"<x/>"})
    csv, tsv, pdf = b"a,b\n1,2\n", b"a\tb\n", b"%PDF article"
    bundle = zipped({"Table S1.csv": csv, "data/Table S2.xlsx": sheet, "more.zip": zipped({"t.tsv": tsv}), "copy.pdf": pdf})
    snapshot = zipped({"r/run.py": b"print(1)"})
    objects = store(tmp_path, [pdf, bundle, sheet, snapshot])
    works = [work("doi:10.1000/x", "paper", [pdf, bundle, sheet], [
        ("article-pdf", "application/pdf", "https://x.org/x.pdf"),
        ("supplement", "application/zip", "https://x.org/suppl/supplementaryFiles"),
        ("supplement", "application/zip", "https://x.org/suppl/Table%20S2.xlsx")]),
        work("github:o/r", "repository", [snapshot], [("file", "application/zip", "https://codeload.github.com/o/r/zip/abc")])]
    assert migrate.migrate(works, objects, None, tmp_path / "out", CREATED, "first")["packed_files"] == 0
    existing = tmp_path / "out/archive"
    archived = migrate.load_archive(existing)

    # only files that could be packed and have not been looked at are fetched
    fetch = unpack.suspects(archived)
    assert sorted(sha for _, sha in fetch) == sorted(ocfl.sha256(b) for b in (bundle, sheet, snapshot))
    assert all(key.startswith("archive/") and "/v1/content/" in key for key, _ in fetch)
    assert set(fetch) <= set(needed.needed(works, archived, set()))

    extras, report = tmp_path / "extras.jsonl", tmp_path / "unpack.json"
    extras.write_text("")
    monkeypatch.setattr(sys, "argv", ["unpack.py", "--objects", str(objects), "--existing", str(existing),
                                      "--extras", str(extras), "--report", str(report)])
    assert unpack.main() == 0
    assert json.loads(capsys.readouterr().out) == {"left_packed": 1, "members_filed": 2, "packed_files": 2,
                                                   "unpacked": 1, "works_changed": 2}
    said = {x["work_id"]: x for x in json.loads(report.read_text())}
    assert said["doi:10.1000/x"]["members"] == 4 and said["doi:10.1000/x"]["filed"] == 2  # the PDF and the sheet are held
    assert said["github:o/r"]["not_unpacked"] == "a snapshot fetched from a code host (rule A20)"

    out2 = tmp_path / "out2"
    more = [json.loads(x) for x in extras.read_text().splitlines()]
    rep = migrate.migrate(works, objects, existing, out2, CREATED, "unpacked", more)
    assert rep["outcome"] == {"new-version": 2}
    assert rep["packed_files"] == 2 and rep["members_filed"] == 2
    assert [x["not_unpacked"] for x in rep["left_packed"]] == ["a snapshot fetched from a code host (rule A20)"]
    rows = {r["name"]: r for r in map(json.loads, (out2 / "index/files.jsonl").read_text().splitlines())}
    zip_sha = ocfl.sha256(bundle)
    # the packed file stays where it was, and each member is a file of the work that says where it came from
    assert rows["supplements/supplementaryFiles.zip"]["packed_kind"] == "zip"
    assert rows["supplements/supplementaryFiles.zip"]["path"].endswith("/v1/content/supplements/supplementaryFiles.zip")
    assert rows["supplements/supplementaryFiles/Table_S1.csv"]["unpacked_from"] == {
        "sha256": zip_sha, "member": "Table S1.csv"}
    assert rows["supplements/supplementaryFiles/more.zip/t.tsv"]["unpacked_from"] == {
        "sha256": zip_sha, "member": "more.zip!/t.tsv"}
    member = rows["supplements/supplementaryFiles/Table_S1.csv"]
    assert (member["role"], member["media_type"], member["origin"], member["licence"]) == ("supplement", "text/csv", None, "CC BY 4.0")
    assert "packed_kind" not in rows["supplements/Table_S2.xlsx"] and "unpacked_from" not in rows["supplements/Table_S2.xlsx"]
    assert not [n for n in rows if n.endswith(("copy.pdf", "run.py"))]
    shutil.copytree(out2 / "archive", existing, dirs_exist_ok=True)
    paper = existing / "papers/doi/10.1000_x"
    assert ocfl.check_object(paper) == [] and (paper / "v2/content/supplements/supplementaryFiles/Table_S1.csv").read_bytes() == csv
    doc = json.loads((paper / "v2/content/ro-crate-metadata.json").read_text())
    by_id = {e["@id"]: e for e in doc["@graph"]}
    assert by_id["supplements/supplementaryFiles/Table_S1.csv"]["rw:unpackedFrom"] == {"@id": "supplements/supplementaryFiles.zip"}
    assert by_id["supplements/supplementaryFiles/Table_S1.csv"]["rw:member"] == "Table S1.csv"
    assert by_id["supplements/Table_S2.xlsx"]["rw:packedKind"] == "none"
    if importlib.util.find_spec("pydantic"):  # the formats of the specification, where its checker is installed
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        from kb.pipeline.spec import formats

        index = [list(map(json.loads, (out2 / f"index/{n}.jsonl").read_text().splitlines())) for n in ("works", "files")]
        assert formats.check_crate(doc, "paper") == [] and formats.check_index(*index) == []

    # looked at once: nothing is fetched or filed again, and a build that changes nothing writes no version
    archived = migrate.load_archive(existing)
    assert unpack.suspects(archived) == []
    assert unpack.run(archived, objects) == ([], [])
    rep = migrate.migrate(works, objects, existing, tmp_path / "out3", CREATED, "again")
    assert rep["outcome"] == {"unchanged": 2} and rep["members_filed"] == 2


def test_members_go_in_a_folder_no_other_file_uses():
    taken = {"s", "s/readme.txt", "b.tar.gz"}
    assert unpack.folder_for("supplements/s.zip", taken) == "s-2"
    assert unpack.folder_for("supplements/b.tar.gz", taken) == "b"
    assert unpack.folder_for("object", taken) == "object-unpacked"
    f1 = {"sha256": "a" * 64, "role": "unidentified", "media_type": "application/zip", "bytes": 1}
    data = zipped({"../../etc/passwd": b"x"})
    got, _ = unpack.unpack_work({"work_id": "sha256:" + "a" * 64, "kind": "unidentified", "files": [f1]},
                                {"a" * 64: "object.zip"}, lambda sha: data, lambda sha, d: None)
    assert got["files"][1]["name_hint"] == "object/etc/passwd" and got["files"][1]["role"] == "other"
    assert crate.file_names(got["files"], {"a" * 64: "object.zip"})[got["files"][1]["sha256"]] == "other/object/etc/passwd.txt"
    # a file that is not there to be read is left for another build
    assert unpack.unpack_work({"work_id": "w", "kind": "paper", "files": [f1]}, {"a" * 64: "object.zip"},
                              lambda sha: None, lambda sha, d: None) == (None, [])


# ------------------------------------------------------------------------------ what a paper states itself

JATS = b"""<?xml version="1.0"?><article><front><article-meta>
<article-id pub-id-type="doi">10.1000/x</article-id>
<title-group><article-title>Deep <italic>learning</italic> of
 enhancers &amp; promoters</article-title></title-group>
<pub-date pub-type="collection"><year>2025</year></pub-date>
<pub-date pub-type="epub"><day>3</day><month>12</month><year>2024</year></pub-date>
</article-meta></front><body><p>See <article-title>A cited paper of 1999</article-title>
<pub-date><year>1999</year></pub-date></p></body></article>"""
PAGE = b"""<html><head><meta name="citation_title" content="A page&#39;s paper">
<meta content='2023/05/17' name='citation_publication_date'><meta name="citation_online_date" content="2022-11-02">
<meta property="og:title" content="not this"><meta name="citation_date" content="soon"></head><body></body></html>"""


def test_a_title_and_year_are_read_from_the_article_and_the_identifier():
    assert describe.from_markup(JATS, 2026) == ("Deep learning of enhancers & promoters", 2024, {"doi:10.1000/x"})
    assert describe.from_markup(PAGE, 2026) == ("A page's paper", 2022, set())
    assert describe.from_markup(b"<html><body>Just a moment...</body></html>", 2026) == (None, None, set())
    named = b'<meta name="citation_doi" content="https://doi.org/10.1000/ABC"><meta name="citation_arxiv_id" content="2502.09571v2">'
    named += b'<article-id pub-id-type="pmc">9556750</article-id><article-id pub-id-type="pmcid">PMC9556750</article-id>'
    assert describe.from_markup(named, 2026)[2] == {"doi:10.1000/abc", "arxiv:2502.09571", "pmc:PMC9556750"}
    assert describe.work_id_of("doi", "10.21203/rs.3.rs-4181617/v1") == "doi:10.21203/rs.3.rs-4181617"
    shouting = {"work_id": "doi:10.1000/x", "kind": "paper", "title": "Deep learning of Enhancers & promoters", "year": 2024,
                "files": [{"sha256": "a" * 64, "role": "article-xml", "media_type": "application/xml"}]}
    assert describe.describe_work(shouting, lambda sha: JATS, 2026)[0]["title"] == "Deep learning of Enhancers & promoters"
    # markup is the work's own unless it names another work of the same kind; filed as `other` it must name the work
    assert describe.is_this_work("doi:10.1000/x", "article-xml", {"doi:10.1000/x", "pmc:PMC1"})
    assert describe.is_this_work("pmc:PMC1", "article-xml", {"doi:10.1000/x"}) and describe.is_this_work("doi:10.1000/x", "article-html", set())
    assert not describe.is_this_work("doi:10.1000/x", "article-xml", {"doi:10.1000/y"})
    assert not describe.is_this_work("doi:10.1000/x", "other", set()) and describe.is_this_work("doi:10.1000/x", "other", {"doi:10.1000/x"})
    assert describe.from_markup(JATS.replace(b"2024", b"2031"), 2026)[1] == 2025  # a year not yet reached is no date
    assert describe.from_identifier("arxiv:2502.09571", 2026) == 2025
    assert describe.from_identifier("arxiv:9912.12345", 2026) is None and describe.from_identifier("arxiv:2613.00001", 2026) is None
    assert describe.from_identifier("doi:10.1101/2024.12.01.625444", 2026) == 2024
    assert describe.from_identifier("doi:10.64898/2026.12.06.771668", 2026) == 2026
    assert describe.from_identifier("doi:10.1038/s41586-024-07487-w", 2026) is None


def test_papers_are_described_once_from_what_they_state(tmp_path, monkeypatch, capsys):
    pdf, other, landing = b"%PDF article", b"%PDF second", b"<html>Just a moment</html>"
    related = JATS.replace(b"10.1000/x", b"10.1000/related").replace(b"Deep", b"A related paper on deep")
    objects = store(tmp_path, [JATS, pdf, other, landing, PAGE, related])
    roles = {"xml": ("article-xml", "application/xml", "https://x.org/x.xml"), "pdf": ("article-pdf", "application/pdf", "https://x.org/x.pdf"),
             "page": ("article-html", "text/html", "https://x.org/x")}
    works = [work("doi:10.1000/x", "paper", [JATS, pdf], [roles["xml"], roles["pdf"]]),
             work("arxiv:2502.09571", "paper", [other], [roles["pdf"]]),
             work("doi:10.1000/blocked", "paper", [landing, related], [roles["page"], ("other", "application/xml", "https://x.org/r.xml")]),
             work("github:o/r", "repository", [PAGE], [("file", "text/html", "https://github.com/o/r")])]
    works[0]["title"], works[0]["year"] = "PMC1.xml", None
    works[1]["title"], works[1]["year"] = "arXiv 2502.09571v2 full text, text layer", None
    works[2]["year"] = None
    assert migrate.migrate(works, objects, None, tmp_path / "out", CREATED, "first")["described_from"] == {"source record": 3}
    existing = tmp_path / "out/archive"
    archived = migrate.load_archive(existing)
    # only the markup of papers not yet described is fetched
    fetch = describe.wanted(archived)
    assert sorted(sha for _, sha in fetch) == sorted(ocfl.sha256(b) for b in (JATS, landing, related))
    assert set(fetch) <= set(needed.needed(works, archived, set()))
    # a paper whose markup is not there to be read waits for another build
    assert describe.describe_work(archived["doi:10.1000/x"]["work"], lambda sha: None, 2026) == (None, None)

    extras, report = tmp_path / "extras.jsonl", tmp_path / "describe.json"
    extras.write_text("")
    monkeypatch.setattr(sys, "argv", ["describe.py", "--objects", str(objects), "--existing", str(existing),
                                      "--extras", str(extras), "--report", str(report), "--latest", "2026"])
    assert describe.main() == 0
    said = capsys.readouterr().out.splitlines()
    assert said[0] == "title  doi:10.1000/x: 'PMC1.xml' -> 'Deep learning of enhancers & promoters'"
    # the XML of another paper, filed as `other`, gives this one no title: it is named in the report
    assert said[1] == f"other  doi:10.1000/blocked: other {ocfl.sha256(related)[:12]} names ['doi:10.1000/related']"
    assert json.loads(said[-1]) == {"from": {"article": 1, "identifier": 1, "none": 1}, "markup_of_another_work": 1,
                                    "papers_described": 3, "titles_changed": 1, "years_added": 2}
    more = [json.loads(x) for x in extras.read_text().splitlines()]
    rep = migrate.migrate(works, objects, existing, tmp_path / "out2", CREATED, "described", more)
    assert rep["outcome"] == {"new-version": 3, "unchanged": 1}
    assert rep["described_from"] == {"article": 1, "identifier": 1, "none": 1}
    rows = {r["work_id"]: r for r in map(json.loads, (tmp_path / "out2/index/works.jsonl").read_text().splitlines())}
    # the paper's own title and year outrank the source record's; a year from the id leaves the title alone
    assert (rows["doi:10.1000/x"]["title"], rows["doi:10.1000/x"]["year"]) == ("Deep learning of enhancers & promoters", 2024)
    assert (rows["arxiv:2502.09571"]["title"], rows["arxiv:2502.09571"]["year"]) == ("arXiv 2502.09571v2 full text, text layer", 2025)
    assert (rows["doi:10.1000/blocked"]["title"], rows["doi:10.1000/blocked"]["year"]) == ("title doi:10.1000/blocked", None)
    shutil.copytree(tmp_path / "out2/archive", existing, dirs_exist_ok=True)
    doc = json.loads((existing / "papers/doi/10.1000_x/v2/content/ro-crate-metadata.json").read_text())
    root = doc["@graph"][1]
    assert (root["name"], root["datePublished"], root["rw:datePublishedFrom"], root["rw:describedFrom"]) == (
        "Deep learning of enhancers & promoters", "2024", "work", "article")

    # described once: nothing is fetched again, and the next build keeps what the paper states and writes nothing
    archived = migrate.load_archive(existing)
    assert describe.wanted(archived) == [] and describe.run(archived, objects, 2026) == ([], [])
    rep = migrate.migrate(works, objects, existing, tmp_path / "out3", CREATED, "again")
    assert rep["outcome"] == {"unchanged": 4}
    rows = {r["work_id"]: r for r in map(json.loads, (tmp_path / "out3/index/works.jsonl").read_text().splitlines())}
    assert rows["doi:10.1000/x"]["title"] == "Deep learning of enhancers & promoters"


def test_flags_that_follow_from_the_files_are_set_again():
    article = {"role": "article-pdf", "licence": "CC BY 4.0", "copies": ["r2", "mirror"]}
    stale = {"kind": "paper", "flags": ["no-full-text", "origin-unknown"], "files": [article]}
    assert migrate.flagged(stale)["flags"] == ["origin-unknown"]
    bare = {"kind": "paper", "flags": [], "files": [{"role": "landing-page", "copies": ["r2"]}]}
    assert migrate.flagged(bare)["flags"] == ["landing-page-stored", "licence-missing", "no-full-text", "single-copy"]
    same = {"kind": "repository", "flags": ["single-copy", "licence-missing"], "files": [{"role": "file", "copies": ["r2"]}]}
    assert migrate.flagged(same) is same  # nothing to change, so the order written before stays and no version is added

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
import withdraw  # noqa: E402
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
    assert ingest.normalise("acl:d18-1523") == "acl:D18-1523"
    assert ingest.normalise("acl:2020.EMNLP-main.523") == "acl:2020.emnlp-main.523"
    assert ingest.normalise("pmlr:V119/Chen20j") == "pmlr:v119/chen20j"
    assert ingest.kind_of("acl:D18-1523") == "paper"
    assert ingest.kind_of("pmlr:v119/chen20j") == "paper"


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


def test_a_release_download_is_unpacked_and_a_snapshot_is_not():
    import program_source

    snapshots = ["https://github.com/o/r/archive/refs/heads/main.zip", "https://codeload.github.com/o/r/tar.gz/abc",
                 "https://api.github.com/repos/o/r/tarball/v1", "https://gitlab.com/o/r/-/archive/main/r-main.zip"]
    assert all(program_source.snapshot_of_a_repository(u) for u in snapshots)
    release = "https://github.com/o/r/releases/download/v1/scores.tsv.gz"
    assert not program_source.snapshot_of_a_repository(release) and not program_source.snapshot_of_a_repository(None)
    skipped = []
    assert unpack.members(gzip.compress(b"a\tb\n"), "files/scores.tsv.gz", release, skipped) == [("scores.tsv", b"a\tb\n")]
    # a file left packed as a snapshot before the two were told apart is looked at again, and the old reason goes
    left = {"sha256": ocfl.sha256(gzip.compress(b"a\tb\n")), "role": "file", "media_type": "application/gzip", "bytes": 3,
            "origin": release, "packed_kind": "gzip", "not_unpacked": unpack.SNAPSHOT}
    assert not unpack.looked_at(left) and unpack.looked_at({**left, "origin": snapshots[0]})
    w, lines = unpack.unpack_work({"work_id": "github:o/r", "files": [left]}, {left["sha256"]: "files/scores.tsv.gz"},
                                  lambda sha: gzip.compress(b"a\tb\n"), lambda sha, data: None)
    assert w["files"][0]["not_unpacked"] is None and lines[0]["filed"] == 1 and w["files"][1]["unpacked_from"]["member"] == "scores.tsv"
    held = {"work_id": "github:o/r", "kind": "repository", "files": [dict(left)]}
    merged = migrate.merge([held], [w], {})[0]
    assert merged["files"][0]["not_unpacked"] is None and len(merged["files"]) == 2
    # what unpacking passes over is named, inside packed members too
    skipped = []
    data = zipped({"a.txt": b"1", "__MACOSX/._a": b"x", "in.zip": zipped({"e.txt": b"", "b.txt": b"2"}),
                   "t.tar.gz": gzip.compress(tarred({"c.txt": b"3", ".DS_Store": b"x"}))})
    assert [p for p, _ in unpack.members(data, "s.zip", None, skipped)] == ["a.txt", "in.zip!/b.txt", "t.tar.gz!/c.txt"]
    assert sorted(skipped) == [("__MACOSX/._a", "operating system litter"), ("in.zip!/e.txt", "empty"),
                               ("t.tar.gz!/.DS_Store", "operating system litter")]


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


def build_with_a_zip_and_copied_code(tmp_path):
    """An archive holding a paper with an unpacked zip, and a repository with a copied script."""
    commit = "a" * 40
    csv, tsv, pdf, readme, script = b"a,b\n1,2\n", b"a\tb\n", b"%PDF article", b"# r\n", b"print(1)\n"
    bundle = zipped({"Table S1.csv": csv, "more.zip": zipped({"t.tsv": tsv}), "copy.pdf": pdf, "empty.txt": b"",
                     "__MACOSX/._x": b"litter"})
    objects = store(tmp_path, [pdf, bundle, readme, script])
    works = [work("doi:10.1000/x", "paper", [pdf, bundle], [
        ("article-pdf", "application/pdf", "https://x.org/x.pdf"),
        ("supplement", "application/zip", "https://x.org/suppl/supplementaryFiles")]),
        work("github:o/r", "repository", [readme, script], [
            ("file", "text/markdown", f"https://raw.githubusercontent.com/o/r/{commit}/README.md"),
            ("file", "text/x-python", "https://raw.githubusercontent.com/o/r/main/run.py")])]
    works[1]["versions"] = [{"source_id": "s1", "url": "https://github.com/o/r", "version": f"git commit {commit}", "stored": True}]
    for f in works[1]["files"]:
        f["source_ids"] = ["s1"]
    with pytest.MonkeyPatch.context() as before_the_rule:  # the script was copied before rule A20 refused such files
        before_the_rule.setattr(migrate, "without_new_code", lambda works, archived: (works, []))
        migrate.migrate(works, objects, None, tmp_path / "out", CREATED, "first")
    existing = tmp_path / "out/archive"
    unpacked, _ = unpack.run(migrate.load_archive(existing), objects)
    migrate.migrate(works, objects, existing, tmp_path / "out2", CREATED, "unpacked", unpacked)
    shutil.copytree(tmp_path / "out2/archive", existing, dirs_exist_ok=True)
    return works, objects, existing, {"bundle": bundle, "script": script, "csv": csv, "tsv": tsv, "pdf": pdf, "commit": commit}


def test_a_withdrawal_is_planned_from_the_bytes_and_only_for_approved_files(tmp_path, monkeypatch, capsys):
    works, objects, existing, made = build_with_a_zip_and_copied_code(tmp_path)
    archived = migrate.load_archive(existing)
    zip_sha, script_sha = ocfl.sha256(made["bundle"]), ocfl.sha256(made["script"])
    assert [(c["work_id"], c["reason"]) for c in withdraw.candidates(archived)] == [
        ("doi:10.1000/x", "unpacked"), ("github:o/r", "code-host-source")]
    assert [sha for _, sha in withdraw.wanted(archived)] == [zip_sha]
    assert set(withdraw.wanted(archived)) <= set(needed.needed(works, archived, set(), withdrawing=True))
    assert not set(withdraw.wanted(archived)) & set(needed.needed(works, archived, set()))

    # nothing approved: every candidate is checked and listed, and no work changes
    changed, lines = withdraw.plan(archived, objects, None, "2026-12-23")
    assert changed == [] and not [x for x in lines if "held_back" in x or "withdrawn" in x]
    packed = lines[0]
    assert packed["members"] == 3 and packed["held_before"] == 1 and packed["not_filed"] == {
        "empty": 1, "operating system litter": 1}
    assert lines[1]["commit"] == made["commit"]  # from the source record: the address names a branch

    # a candidate is held back when its bytes are not there, when a member is not held, or with no commit
    assert withdraw.plan(archived, tmp_path / "nowhere", set(), "d")[1][0]["held_back"] == "its bytes were not fetched"
    short = {k: {**a, "inventory": {**a["inventory"], "manifest": {zip_sha: ["v1/content/x"]}}} for k, a in archived.items()}
    assert withdraw.plan(short, objects, set(), "d")[1][0]["held_back"] == "3 members are not held, the first Table S1.csv"
    loose = json.loads(json.dumps(archived))
    loose["github:o/r"]["work"]["versions"] = []
    assert withdraw.plan(loose, objects, set(), "d")[1][1]["held_back"] == "no commit is recorded for it"
    assert withdraw.check({"files": []}, set(), {"file": {"sha256": "0" * 64}, "name": "e.zip", "reason": "unpacked"},
                          lambda sha: zipped({"e": b""}))[1] == "nothing inside it is filed"
    assert withdraw.check({"files": []}, set(), {"file": {"sha256": "0" * 64}, "name": "e.gz", "reason": "unpacked"},
                          lambda sha: b"\x1f\x8bnot gzip")[1] == "it cannot be opened again: unreadable: BadGzipFile"

    approved, extras, report = tmp_path / "approved.tsv", tmp_path / "extras.jsonl", tmp_path / "withdraw.json"
    approved.write_text(f"# approved by Tim\ndoi:10.1000/x\t{zip_sha}\n\ngithub:o/r\t{script_sha}\ngithub:o/r\t{'0' * 64}\n")
    extras.write_text("")
    monkeypatch.setattr(sys, "argv", ["withdraw.py", "plan", "--existing", str(existing), "--objects", str(objects),
                                      "--approved", str(approved), "--extras", str(extras), "--report", str(report),
                                      "--date", "2026-12-23"])
    assert withdraw.main() == 0
    said = capsys.readouterr().out.splitlines()
    assert said[0].split("\t")[:6] == ["doi:10.1000/x", zip_sha, "unpacked", "3",
                                       "supplements/supplementaryFiles.zip", "ok"]
    assert json.loads(said[-1]) == {"approved_and_not_a_candidate": 1, "bytes": 6,
                                    "candidates": {"code-host-source": 1, "unpacked": 1}, "held_back": 0,
                                    "members_checked": 3, "withdrawn_now": 2, "works_changed": 2}
    paper, repo = [json.loads(x) for x in extras.read_text().splitlines()]
    assert paper["withdrawn"][0]["members"] == {"Table S1.csv": ocfl.sha256(made["csv"]), "copy.pdf": ocfl.sha256(made["pdf"]),
                                                "more.zip!/t.tsv": ocfl.sha256(made["tsv"])}
    assert repo["withdrawn"][0]["commit"] == made["commit"] and repo["withdrawn"][0]["reason"] == "code-host-source"
    assert len(json.loads(report.read_text())) == 2


def test_a_withdrawn_file_leaves_the_work_and_its_record_stays(tmp_path):
    works, objects, existing, made = build_with_a_zip_and_copied_code(tmp_path)
    zip_sha, script_sha = ocfl.sha256(made["bundle"]), ocfl.sha256(made["script"])
    approved = {("doi:10.1000/x", zip_sha), ("github:o/r", script_sha)}
    changed, _ = withdraw.plan(migrate.load_archive(existing), objects, approved, "2026-12-23")
    rep = migrate.migrate(works, objects, existing, tmp_path / "out3", CREATED, "withdrawn", changed)
    assert rep["outcome"] == {"new-version": 2} and rep["withdrawn"] == {"code-host-source": 1, "unpacked": 1}
    assert rep["program_source_refused"] == [] and rep["packed_files"] == 0 and rep["members_filed"] == 2
    index = tmp_path / "out3/index"
    rows = {r["name"]: r for r in map(json.loads, (index / "files.jsonl").read_text().splitlines())}
    assert sorted(rows) == ["article.pdf", "files/README.md", "supplements/supplementaryFiles/Table_S1.csv",
                            "supplements/supplementaryFiles/more.zip/t.tsv"]
    assert rows["supplements/supplementaryFiles/Table_S1.csv"]["unpacked_from"] == {"sha256": zip_sha, "member": "Table S1.csv"}
    gone = {r["name"]: r for r in map(json.loads, (index / "withdrawn.jsonl").read_text().splitlines())}
    assert gone["supplements/supplementaryFiles.zip"]["members"]["more.zip!/t.tsv"] == ocfl.sha256(made["tsv"])
    assert gone["supplements/supplementaryFiles.zip"]["origin"] == "https://x.org/suppl/supplementaryFiles"
    assert gone["files/run.py"] == {"work_id": "github:o/r", "sha256": script_sha, "bytes": 3, "name": "files/run.py",
                              "media_type": "text/x-python", "role": "file", "first_seen_at": "2026-12-01T00:00:00Z",
                              "origin": "https://raw.githubusercontent.com/o/r/main/run.py", "source_ids": ["s1"],
                              "licence": "CC BY 4.0", "reason": "code-host-source", "withdrawn_at": "2026-12-23",
                              "commit": made["commit"]}
    shutil.copytree(tmp_path / "out3/archive", existing, dirs_exist_ok=True)
    paper = existing / "papers/doi/10.1000_x"
    doc = json.loads((paper / "v3/content/ro-crate-metadata.json").read_text())
    by_id = {e["@id"]: e for e in doc["@graph"]}
    was = by_id[f"#withdrawn-{zip_sha}"]
    assert by_id["./"]["rw:withdrawn"] == [{"@id": was["@id"]}] and was["name"] == "supplements/supplementaryFiles.zip"
    assert was["rw:withdrawnBecause"] == "unpacked" and f"{ocfl.sha256(made['csv'])} Table S1.csv" in was["rw:members"]
    assert by_id["supplements/supplementaryFiles/Table_S1.csv"]["rw:unpackedFrom"] == {"@id": was["@id"]}
    if importlib.util.find_spec("pydantic"):
        sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
        from kb.pipeline.spec import formats

        lists = [list(map(json.loads, (index / f"{n}.jsonl").read_text().splitlines())) for n in ("works", "files", "withdrawn")]
        assert formats.check_crate(doc, "paper") == [] and formats.check_index(*lists) == []
        assert formats.check_index(lists[0], lists[1], [{**lists[2][0], "sha256": rows["article.pdf"]["sha256"]}]) == [
            "withdrawn.jsonl: doi:10.1000/x still holds supplements/supplementaryFiles.zip"]

    # the bytes are still in the earlier version, and nothing files them again: not the index's works,
    # which still list them, and not the flat store, which still holds them
    assert (paper / "v1/content/supplements/supplementaryFiles.zip").is_file()
    archived = migrate.load_archive(existing)
    assert withdraw.candidates(archived) == [] and unpack.suspects(archived) == []
    flat = {ocfl.sha256(b) for b in (made["bundle"], made["script"])}
    assert not [name for _, name in needed.needed(works, archived, flat) if name.endswith(".gz")]
    rep = migrate.migrate(works, objects, existing, tmp_path / "out4", CREATED, "again")
    assert rep["outcome"] == {"unchanged": 2} and rep["unindexed"] == [] and rep["withdrawn"] == {"code-host-source": 1, "unpacked": 1}
    # a file that takes the withdrawn file's place gets another name
    later = work("doi:10.1000/x", "paper", [b"other zip"], [("supplement", "application/zip", "https://x.org/suppl/supplementaryFiles")])
    store(tmp_path, [b"other zip"])
    migrate.migrate(works, objects, existing, tmp_path / "out5", CREATED, "more", [later])
    names = [json.loads(x)["name"] for x in (tmp_path / "out5/index/files.jsonl").read_text().splitlines()]
    assert "supplements/supplementaryFiles-2.zip" in names and "supplements/supplementaryFiles.zip" not in names


def test_the_bytes_of_a_withdrawn_file_go_and_the_inventories_say_what_was_there(tmp_path, monkeypatch, capsys):
    works, objects, existing, made = build_with_a_zip_and_copied_code(tmp_path)
    zip_sha, script_sha = ocfl.sha256(made["bundle"]), ocfl.sha256(made["script"])
    paper, repo = existing / "papers/doi/10.1000_x", existing / "repositories/github/o_r"
    approved = {("doi:10.1000/x", zip_sha), ("github:o/r", script_sha)}
    listed = tmp_path / "approved.tsv"
    listed.write_text("".join(f"{w}\t{sha}\n" for w, sha in sorted(approved)))
    # nothing is recorded as withdrawn yet: nothing goes
    assert withdraw.run(existing, tmp_path / "p0", "2026-12-23", approved, False) == {"removed": [], "held_back": []}
    changed, _ = withdraw.plan(migrate.load_archive(existing), objects, approved, "2026-12-23")
    migrate.migrate(works, objects, existing, tmp_path / "out3", CREATED, "withdrawn", changed)
    shutil.copytree(tmp_path / "out3/archive", existing, dirs_exist_ok=True)
    before = json.loads((paper / "inventory.json").read_text())

    # a file that is not on the approved list, or a path that is not content of a version, stops the
    # run before anything changes
    with pytest.raises(SystemExit, match="files/run.py is not on the approved list"):
        withdraw.run(existing, tmp_path / "g1", "2026-12-23", {("doi:10.1000/x", zip_sha)}, False)
    line = {"object": "o", "name": "n", "sha256": zip_sha}
    for bad in ("inventory.json", "v1/inventory.json", "v1/content/ro-crate-metadata.json", "v1/content/../../x", "logs/x"):
        with pytest.raises(SystemExit, match="is not a file a withdrawal may delete"):
            withdraw.guard("doi:10.1000/x", [{**line, "content": [bad]}], approved)
    assert (repo / "v1/content/files/run.py").is_file() and not (repo / "logs").exists()

    # a member whose bytes are not what the packed file holds keeps the packed file
    member = paper / "v2/content/supplements/supplementaryFiles/Table_S1.csv"
    good = member.read_bytes()
    member.write_bytes(b"changed")
    monkeypatch.setattr(sys, "argv", ["withdraw.py", "purge", "--root", str(existing), "--out", str(tmp_path / "p1"),
                                      "--approved", str(listed), "--date", "2026-12-23"])
    assert withdraw.main() == 1
    said = capsys.readouterr().out.splitlines()
    assert said[0] == ("held back\tpapers/doi/10.1000_x\tsupplements/supplementaryFiles.zip\t"
                       "member Table S1.csv is not held with its bytes")
    assert json.loads(said[-1]) == {"bytes_removed": 3, "files_removed": 1, "held_back": 1, "objects_changed": 1}
    assert (paper / "v1/content/supplements/supplementaryFiles.zip").is_file() and not (repo / "v1/content/files/run.py").exists()
    member.write_bytes(good)
    for why, damage in (("its members are not the ones recorded", lambda w: w["members"].pop("copy.pdf")),
                        ("no commit is recorded for it", lambda w: w.update(reason="code-host-source")),
                        ("it cannot be opened again: a snapshot fetched from a code host (rule A20)",
                         lambda w: w.update(origin="https://github.com/o/r/archive/main.zip"))):
        gone = json.loads(json.dumps(withdraw.head_work(paper, before)["withdrawn"][0]))
        damage(gone)
        assert withdraw.sound(paper, before, gone) == why
    assert withdraw.sound(paper, {**before, "head": "v1"}, gone) == "it is still a file of the head version"

    out = tmp_path / "p2"
    monkeypatch.setattr(sys, "argv", ["withdraw.py", "purge", "--root", str(existing), "--out", str(out), "--approved", str(listed),
                                      "--date", "2026-12-23"])
    assert withdraw.main() == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {
        "bytes_removed": 3, "files_removed": 1, "held_back": 0, "objects_changed": 1}
    assert (out / "delete.txt").read_text() == "archive/papers/doi/10.1000_x/v1/content/supplements/supplementaryFiles.zip\n"
    assert not (paper / "v1/content/supplements/supplementaryFiles.zip").exists()
    assert (paper / "v2/content/supplements/supplementaryFiles/Table_S1.csv").read_bytes() == made["csv"]
    # every object is sound, every version's inventory lost the file, and the old inventories are kept
    assert ocfl.check_object(paper) == [] and ocfl.check_object(repo) == []
    after = json.loads((paper / "inventory.json").read_text())
    assert zip_sha not in after["manifest"] and not [v for v in after["versions"].values() if zip_sha in v["state"]]
    assert {**after, "manifest": before["manifest"], "versions": before["versions"]} == before
    assert (paper / "inventory.json").read_bytes() == (paper / "v3/inventory.json").read_bytes()
    for version in ("v1", "v2", "v3"):
        inv = json.loads((paper / version / "inventory.json").read_text())
        assert zip_sha not in inv["manifest"] and inv["head"] == version
        side = (paper / version / "inventory.json.sha256").read_text().split()[0]
        assert side == ocfl.sha256((paper / version / "inventory.json").read_bytes())
        assert zip_sha in json.loads((paper / f"logs/withdrawal-2026-12-23/{version}.inventory.json").read_text())["manifest"]
    assert json.loads((paper / "logs/withdrawal-2026-12-23/root.inventory.json").read_text()) == before
    logged = json.loads((paper / "logs/withdrawal-2026-12-23/withdrawn.json").read_text())
    assert [(x["sha256"], x["content"]) for x in logged] == [(zip_sha, ["v1/content/supplements/supplementaryFiles.zip"])]
    # what to upload: logs and version inventories first, the root inventory last; a second run the same day keeps both logs
    rel = "papers/doi/10.1000_x"
    assert sorted(p.relative_to(out / "stage3" / rel).as_posix() for p in (out / "stage3" / rel).rglob("*") if p.is_file()) == [
        "inventory.json", "inventory.json.sha256"]
    assert (out / "stage2" / rel / "v1/inventory.json").is_file() and not (out / "stage2" / rel / "inventory.json").exists()
    assert sorted(p.name for p in (out / "stage1" / rel / "logs/withdrawal-2026-12-23").iterdir()) == [
        "root.inventory.json", "v1.inventory.json", "v2.inventory.json", "v3.inventory.json", "withdrawn.json"]
    assert (repo / "logs/withdrawal-2026-12-23/withdrawn.json").is_file() and not (repo / "logs/withdrawal-2026-12-23-2").exists()
    if importlib.util.find_spec("ocfl"):
        assert validate.validate(str(existing)) == (True, 2, 2)

    # the copy afterwards proves it: the log is there, the bytes are gone, and an address into the zip
    # leads to each member's file
    index = tmp_path / "out3/index"
    purged = json.loads((out / "purge.json").read_text())["removed"]
    said, wrong = withdraw.proof(existing, purged, index)
    assert wrong == [] and said == [
        "papers/doi/10.1000_x: 5 files under logs/",
        f"papers/doi/10.1000_x: 3 of 3 addresses into supplements/supplementaryFiles.zip lead to the member's file, "
        f"for one {zip_sha[:12]} + Table S1.csv -> archive/papers/doi/10.1000_x/v2/content/supplements/supplementaryFiles/Table_S1.csv"]
    monkeypatch.setattr(sys, "argv", ["withdraw.py", "proof", "--root", str(existing), "--purged", str(out / "purge.json"),
                                      "--index", str(index)])
    assert withdraw.main() == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"objects_checked": 1, "packed_files_followed": 1, "wrong": 0}
    broken = tmp_path / "broken"
    shutil.copytree(existing, broken)
    shutil.rmtree(broken / rel / "logs")
    (broken / rel / "v2/content/supplements/supplementaryFiles/Table_S1.csv").write_bytes(b"changed")
    (broken / rel / "v1/content/supplements").mkdir(parents=True, exist_ok=True)
    (broken / rel / "v1/content/supplements/supplementaryFiles.zip").write_bytes(b"back")
    assert withdraw.proof(broken, purged, index)[1] == [
        f"{rel}: no old root inventory under logs/", f"{rel}: no withdrawn.json names supplements/supplementaryFiles.zip",
        f"{rel}: v1/content/supplements/supplementaryFiles.zip is still there",
        f"{rel}: {zip_sha[:12]} + Table S1.csv does not lead to a file with sha256 {ocfl.sha256(made['csv'])[:12]}"]
    monkeypatch.setattr(sys, "argv", ["withdraw.py", "proof", "--root", str(broken), "--purged", str(out / "purge.json"),
                                      "--index", str(index)])
    assert withdraw.main() == 1 and "WRONG: " in capsys.readouterr().out
    (index / "withdrawn.jsonl").write_text("")
    assert withdraw.proof(existing, purged, index)[1] == [f"{rel}: supplements/supplementaryFiles.zip is not in index/withdrawn.jsonl"]

    # done once: a second run finds nothing, and the next build changes nothing and reads the work back whole
    nothing = {"removed": [], "held_back": []}
    assert withdraw.run(existing, tmp_path / "p3", "2026-12-23", approved, False) == nothing
    assert withdraw.run(existing, tmp_path / "p4", "2026-12-23", approved, True) == nothing
    rep = migrate.migrate(works, objects, existing, tmp_path / "out6", CREATED, "after")
    assert rep["outcome"] == {"unchanged": 2} and rep["files"] == 4


def test_what_is_a_candidate_for_withdrawal():
    commit = "b" * 40
    snapshot = {"sha256": "1" * 64, "origin": f"https://github.com/o/r/archive/{commit}.tar.gz", "packed_kind": "gzip",
                "not_unpacked": unpack.SNAPSHOT}
    assert withdraw.reason_for(snapshot) == "code-host-snapshot" and withdraw.commit_of({}, snapshot) == commit
    assert withdraw.check({}, set(), {"file": snapshot, "name": "r.tar.gz", "reason": "code-host-snapshot"}, None) == (
        {"commit": commit}, None)
    # a packed file left packed stays, and so do a file that is not packed and a README from a code host
    assert withdraw.reason_for({"origin": "https://zenodo.org/x.tar.gz", "packed_kind": "gzip", "not_unpacked": "over 5000 members"}) is None
    assert withdraw.reason_for({"origin": "https://x.org/t.xlsx", "packed_kind": "none"}) is None
    assert withdraw.reason_for({"origin": "https://raw.githubusercontent.com/o/r/main/README.md"}) is None
    assert withdraw.reason_for({"origin": None, "packed_kind": "zip"}) == "unpacked"


def test_a_purge_that_stopped_part_of_the_way_is_finished_by_the_next_run(tmp_path, monkeypatch, capsys):
    works, objects, existing, made = build_with_a_zip_and_copied_code(tmp_path)
    zip_sha = ocfl.sha256(made["bundle"])
    approved = {("doi:10.1000/x", zip_sha)}
    changed, _ = withdraw.plan(migrate.load_archive(existing), objects, approved, "2026-12-23")
    migrate.migrate(works, objects, existing, tmp_path / "out3", CREATED, "withdrawn", changed)
    shutil.copytree(tmp_path / "out3/archive", existing, dirs_exist_ok=True)
    paper, rel, packed = existing / "papers/doi/10.1000_x", "papers/doi/10.1000_x", "v1/content/supplements/supplementaryFiles.zip"
    bucket = tmp_path / "bucket"  # stands for the bucket: the purge works on a copy of it
    shutil.copytree(existing, bucket)
    out = tmp_path / "p1"
    assert len(withdraw.run(existing, out, "2026-12-23", approved, False)["removed"]) == 1
    done = {p.relative_to(paper).as_posix(): p.read_bytes() for p in paper.rglob("*") if p.is_file()}

    def copy_again():
        shutil.rmtree(existing)
        shutil.copytree(bucket, existing)

    def finish(n):
        report = withdraw.run(existing, tmp_path / f"r{n}", "2026-12-23", approved, True)
        assert [x["sha256"] for x in report["removed"]] == [zip_sha]
        assert (tmp_path / f"r{n}/delete.txt").read_text() == f"archive/{rel}/{packed}\n"
        assert {p.relative_to(paper).as_posix(): p.read_bytes() for p in paper.rglob("*") if p.is_file()} == done
        assert ocfl.check_object(paper) == []

    # stopped while the logs were going up, the old inventories not all there: not resumed, purge starts again
    shutil.copytree(out / "stage1", bucket, dirs_exist_ok=True)
    (bucket / rel / "logs/withdrawal-2026-12-23/v2.inventory.json").unlink()
    copy_again()
    assert withdraw.run(existing, tmp_path / "r0", "2026-12-23", approved, True) == {"removed": [], "held_back": []}
    assert [x["sha256"] for x in withdraw.run(existing, tmp_path / "r0b", "2026-12-23", approved, False)["removed"]] == [zip_sha]
    assert (paper / "logs/withdrawal-2026-12-23-2/withdrawn.json").is_file()
    shutil.rmtree(bucket / rel / "logs")

    # stopped after the logs, after the version inventories, after the root inventory, and after the delete
    shutil.copytree(out / "stage1", bucket, dirs_exist_ok=True)
    copy_again()
    finish(1)
    # a logged file that is a file of the head version is not touched
    copy_again()
    shutil.copy(paper / "v2/inventory.json", paper / "inventory.json")
    with pytest.raises(SystemExit, match="is a file of the head version"):
        withdraw.run(existing, tmp_path / "r5", "2026-12-23", approved, True)
    shutil.copytree(out / "stage2", bucket, dirs_exist_ok=True)
    copy_again()
    finish(2)
    assert not (tmp_path / "r2/stage2" / rel / "v1").exists() and (tmp_path / "r2/stage3" / rel / "inventory.json").is_file()
    shutil.copytree(out / "stage3", bucket, dirs_exist_ok=True)
    copy_again()
    finish(3)
    assert not (tmp_path / "r3/stage3").exists()
    (bucket / rel / packed).unlink()
    copy_again()
    monkeypatch.setattr(sys, "argv", ["withdraw.py", "resume", "--root", str(existing), "--out", str(tmp_path / "r4"),
                                      "--approved", str(tmp_path / "approved.tsv"), "--date", "2026-12-23"])
    (tmp_path / "approved.tsv").write_text(f"doi:10.1000/x\t{zip_sha}\n")
    assert withdraw.main() == 0 and (tmp_path / "r4/delete.txt").read_text() == ""


def test_an_archive_copy_without_its_head_metadata_is_refused(tmp_path):
    pdf = b"%PDF article"
    objects = store(tmp_path, [pdf])
    w = work("doi:10.1/x", "paper", [pdf], [("article-pdf", "application/pdf", "https://x.org/x.pdf")])
    migrate.migrate([w], objects, None, tmp_path / "a", CREATED, "first")
    next((tmp_path / "a/archive").rglob(crate.METADATA)).unlink()
    with pytest.raises(ValueError, match="head metadata .* not downloaded"):
        migrate.load_archive(tmp_path / "a/archive")


def test_what_a_paper_states_replaces_the_source_records_title_and_year():
    held = {"work_id": "doi:10.1/x", "files": [{"sha256": "a"}], "title": "x.xml", "year": 2020}
    stated = {**held, "title": "The paper's own title", "year": 2021, "described_from": "article"}
    merged = migrate.merge([held], [stated], {})[0]
    assert (merged["title"], merged["year"], merged["described_from"]) == ("The paper's own title", 2021, "article")
    # a list that does not say where its title came from only fills what is missing
    plain = migrate.merge([held], [{**held, "title": "Another", "year": None}], {})[0]
    assert (plain["title"], plain["year"]) == ("x.xml", 2020) and "described_from" not in plain
    repo = {"url": "https://github.com/o/r", "relation": "own"}
    linked = migrate.merge([held], [{**held, "code_repositories": [repo]}], {})[0]
    assert linked["code_repositories"] == [repo]


def test_a_packed_file_whose_bytes_are_not_in_the_copy_stays(tmp_path):
    sha = "a" * 64
    inventory = {"head": "v1", "versions": {"v1": {"state": {}}}, "manifest": {sha: ["v1/content/data.zip"]}}
    gone = {"sha256": sha, "reason": withdraw.UNPACKED}
    assert withdraw.sound(tmp_path, inventory, gone) == "its bytes are not in the copy"


def test_a_year_outside_the_usual_range_is_printed_to_be_read(tmp_path, monkeypatch, capsys):
    line = {"work_id": "doi:10.1/old", "described_from": "article", "title": "T", "title_was": "T"}
    lines = [{**line, "year": 1931, "year_was": None}, {**line, "year": 2024, "year_was": None}]
    monkeypatch.setattr(describe, "run", lambda archived, objects, latest: ([], lines))
    monkeypatch.setattr(sys, "argv", ["describe.py", "--objects", str(tmp_path), "--existing", str(tmp_path / "none"),
                                      "--extras", str(tmp_path / "e.jsonl"), "--report", str(tmp_path / "r.json"),
                                      "--latest", "2026"])  # fmt: skip
    assert describe.main() == 0
    assert capsys.readouterr().out.splitlines()[0] == "year   doi:10.1/old: 1931"


def test_an_upload_of_links_alone_is_filed(tmp_path):
    """What kb/archive_agent/backfill_repos.py writes: no files, the work's id and title, and its links."""
    sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
    import ingest

    from kb.archive_agent import backfill_repos

    (tmp_path / "index").mkdir()
    (tmp_path / "index/works.jsonl").write_text(json.dumps({"work_id": "doi:10.1/y", "kind": "paper", "title": "A tool"}) + "\n")
    (tmp_path / "index/files.jsonl").write_text(json.dumps({"work_id": "doi:10.1/y", "path": "archive/a.xml", "role": "article-xml"}) + "\n")
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive/a.xml").write_bytes(b"<p>Code availability: our code is at https://github.com/Lab/MyTool.</p>")
    backfill_repos.run(tmp_path / "index", tmp_path, tmp_path, "2026-12-23", lambda url, **kw: (200, "text/html", b"ok", url), say=lambda *a, **k: None)
    up = tmp_path / "inbox/2026-12-23/repo-links-0001"
    filed, report = ingest.ingest_upload(up, "2026-12-23/repo-links-0001", tmp_path / "objects-in", CREATED)
    assert report["status"] == "filed" and filed["files"] == [] and filed["title"] == "A tool"
    assert filed["code_repositories"] == [{"url": "https://github.com/lab/mytool", "relation": "own"}]


def corrected_build(tmp_path, monkeypatch):
    """A paper filed with a sign-in page as its article and its own PDF under `other`, then corrected."""
    import ingest
    import roles

    monkeypatch.setattr(ingest, "check", lambda data, media: ("ok", 5000) if b"good" in data else ("thin", 3))
    page, pdf, table = b"<html>sign in</html>", b"%PDF good article", b"a,b\n1,2\n"
    objects = store(tmp_path, [page, pdf, table])
    w = work("doi:10.1/r", "paper", [page, pdf, table], [("article-html", "text/html", "https://x.org/r"),
                                                         ("other", "application/pdf", "https://x.org/r.pdf"),
                                                         ("supplement", "text/csv", "https://x.org/t.csv")])  # fmt: skip
    migrate.migrate([w], objects, None, tmp_path / "a", CREATED, "first")
    approved = tmp_path / "roles.tsv"
    approved.write_text("# a list\n\n" + "".join(f"doi:10.1/r\t{ocfl.sha256(b)}\t{role}\t{why}\n" for b, role, why in (
        (page, "landing-page", "sign-in-or-consent-page"), (pdf, "article-pdf", "passes-the-byte-check"))))  # fmt: skip
    return roles, w, objects, approved, (page, pdf, table)


def test_a_role_is_corrected_from_an_approved_list_and_keeps_what_it_was(tmp_path, monkeypatch, capsys):
    roles, w, objects, approved, (page, pdf, table) = corrected_build(tmp_path, monkeypatch)
    existing, extras, held = tmp_path / "a/archive", tmp_path / "extras.jsonl", tmp_path / "bytes"
    # only the file that gains an article role is read: its bytes must pass the byte check
    assert roles.main(["keys", "--existing", str(existing), "--approved", str(approved)]) == 0
    key, sha = capsys.readouterr().out.strip().split("\t")
    assert sha == ocfl.sha256(pdf) and key == "archive/papers/doi/10.1_r/v1/content/other/r.pdf"
    held.mkdir()
    (held / sha).write_bytes(pdf)
    extras.write_text("")
    assert roles.main(["apply", "--existing", str(existing), "--approved", str(approved), "--bytes", str(held), "--extras", str(extras)]) == 0
    out = capsys.readouterr().out.splitlines()
    assert json.loads(out[-1]) == {"already": 0, "corrected": 2, "works": 1}
    assert out[0].split("\t")[2:] == ["article-html", "landing-page", "sign-in-or-consent-page"]
    fixes = [json.loads(x) for x in extras.read_text().splitlines()]
    rep = migrate.migrate([w], objects, existing, tmp_path / "b", CREATED, "roles", fixes)
    assert rep["outcome"] == {"new-version": 1} and rep["roles_corrected"] == 2 and rep["flags"].get("no-full-text") is None
    assert rep["article_checks"] == {"ok": 1}
    rows = {r["sha256"]: r for r in map(json.loads, (tmp_path / "b/index/files.jsonl").read_text().splitlines())}
    # the role, the name and the role it had; the bytes stay where the first version stored them
    assert (rows[ocfl.sha256(page)]["role"], rows[ocfl.sha256(page)]["name"], rows[ocfl.sha256(page)]["role_was"]) == ("landing-page", "landing-page.html", "article-html")
    assert (rows[sha]["role"], rows[sha]["name"], rows[sha]["role_was"]) == ("article-pdf", "article.pdf", "other")
    assert rows[sha]["path"].endswith("/v1/content/other/r.pdf") and "role_was" not in rows[ocfl.sha256(table)]
    assert rows[ocfl.sha256(table)]["name"] == "supplements/t.csv"
    doc = json.loads((tmp_path / "b/archive/papers/doi/10.1_r/v2/content/ro-crate-metadata.json").read_text())
    entity = next(e for e in doc["@graph"] if e.get("sha256") == sha)
    assert (entity["rw:role"], entity["rw:roleWas"], entity["rw:roleChangedBecause"], entity["rw:checkVerdict"]) == ("article-pdf", "other", "passes-the-byte-check", "ok")
    # The next build has only the index's works, which still give the old roles: the correction holds,
    # nothing is renamed again and no version is written.
    for src, dst in (("a", "ab"), ("b", "ab")):
        shutil.copytree(tmp_path / src / "archive", tmp_path / dst / "archive", dirs_exist_ok=True)
    rep = migrate.migrate([w], objects, tmp_path / "ab/archive", tmp_path / "c", CREATED, "later")
    assert rep["outcome"] == {"unchanged": 1} and rep["roles_corrected"] == 2
    # the list read again changes nothing
    again, report = roles.apply(migrate.load_archive(tmp_path / "ab/archive"), roles.read_approved(approved), lambda sha: None)
    assert again == [] and report["already"] == 2
    # a second correction keeps the first role the file had
    held_now = migrate.load_archive(tmp_path / "ab/archive")
    again = [{"work_id": "doi:10.1/r", "sha256": sha, "role": "supplement", "reason": "not-the-papers-text"}]
    works, _ = roles.apply(held_now, again, lambda sha: None)
    assert (works[0]["files"][0]["role"], works[0]["files"][0]["role_was"]) == ("supplement", "other")
    # and one back to that first role undoes the correction: the file is named as before and records none
    back = [{"work_id": "doi:10.1/r", "sha256": sha, "role": "other", "reason": "not-the-papers-text"}]
    works, _ = roles.apply(held_now, back, lambda sha: None)
    rep = migrate.migrate([w], objects, tmp_path / "ab/archive", tmp_path / "d", CREATED, "undone", works)
    rows = {r["sha256"]: r for r in map(json.loads, (tmp_path / "d/index/files.jsonl").read_text().splitlines())}
    assert rep["outcome"] == {"new-version": 1} and rep["roles_corrected"] == 1
    assert (rows[sha]["role"], rows[sha]["name"], rows[sha].get("role_was")) == ("other", "other/r.pdf", None)
    doc = json.loads((tmp_path / "d/archive/papers/doi/10.1_r/v3/content/ro-crate-metadata.json").read_text())
    assert "rw:roleWas" not in next(e for e in doc["@graph"] if e.get("sha256") == sha)


def test_a_correction_that_is_not_allowed_stops_the_list(tmp_path, monkeypatch):
    roles, w, objects, approved, (page, pdf, table) = corrected_build(tmp_path, monkeypatch)
    archived = migrate.load_archive(tmp_path / "a/archive")

    def row(blob, role, reason, work_id="doi:10.1/r"):
        return {"work_id": work_id, "sha256": ocfl.sha256(blob), "role": role, "reason": reason}

    refused = {
        "holds no file": row(b"unknown", "other", "no-body"),
        "holds no file ": row(page, "other", "no-body", "doi:10.1/unknown"),
        "is not a role": row(page, "file", "no-body"),
        "is not one of": row(page, "other", "because"),
        "gains an article role only": row(pdf, "article-pdf", "landing-page"),
        "loses an article role": row(table, "other", "no-body"),
        "do not pass the byte check as article-xml: thin": row(pdf, "article-xml", "passes-the-byte-check"),
        "not-read": row(pdf, "article-pdf", "passes-the-byte-check"),
    }
    for message, bad in refused.items():
        read = (lambda sha: None) if message == "not-read" else (lambda sha: b"thin")
        with pytest.raises(SystemExit, match=message.strip()):
            roles.apply(archived, [bad], read)
    # a member of a packed file and the packed file keep their role
    member = {"role": "article-html", "unpacked_from": {"sha256": "0" * 64, "member": "a.html"}}
    assert "packed file or a member" in roles.refuse(row(page, "other", "no-body"), member)
    assert "packed file or a member" in roles.refuse(row(page, "other", "no-body"), {"role": "article-html", "packed_kind": "zip"})
    bad_list = tmp_path / "bad.tsv"
    bad_list.write_text("doi:10.1/r\tabc\n")
    with pytest.raises(SystemExit, match="expected work id"):
        roles.read_approved(bad_list)
    with pytest.raises(SystemExit):
        roles.main(["apply", "--existing", str(tmp_path / "a/archive"), "--approved", str(approved)])


def twins(tmp_path):
    """A paper filed under a doi: and a pmc: id, and an unidentified copy of its PDF."""
    import merge_works

    pdf, xml, pmc_pdf, table = b"%PDF publisher copy", b"<article>x</article>", b"%PDF pmc copy", b"a,b\n1,2\n"
    objects = store(tmp_path, [pdf, xml, pmc_pdf, table])
    doi = work("doi:10.1/t", "paper", [pdf, xml], [("article-pdf", "application/pdf", "https://x.org/t.pdf"),
                                                   ("article-xml", "application/xml", "https://x.org/t.xml")])
    pmc = work("pmc:PMC77", "paper", [pdf, pmc_pdf, table], [("article-pdf", "application/pdf", "https://x.org/t.pdf"),
                                                            ("article-pdf", "application/pdf", "https://pmc.org/77.pdf"),
                                                            ("supplement", "text/csv", "https://pmc.org/77.csv")])  # fmt: skip
    pmc["title"], pmc["versions"] = "77.pdf", [{"source_id": "s2", "url": "https://pmc.org/77", "stored": True}]
    pmc["files"][0]["source_ids"] = ["s2"]
    copy = work("sha256:" + ocfl.sha256(pdf), "unidentified", [pdf], [("unidentified", "application/pdf", "")])
    migrate.migrate([doi, pmc, copy], objects, None, tmp_path / "a", CREATED, "first")
    approved = tmp_path / "merges.tsv"
    approved.write_text(f"# goes, stays, reason\n\npmc:PMC77\tdoi:10.1/t\tsame-paper\n{copy['work_id']}\tdoi:10.1/t\tcopy-of-a-file\n")
    return merge_works, (doi, pmc, copy), objects, approved, (pdf, xml, pmc_pdf, table)


def carry_out(out: Path, root: Path) -> None:
    """What merge-upload.sh does in the bucket, done to a folder: the logs first, then the deletes."""
    shutil.copytree(out / "stage1", root, dirs_exist_ok=True)
    folders = (out / "folders.txt").read_text().split()
    for key in (out / "delete.txt").read_text().split():
        assert any(key.startswith(folder) for folder in folders)
        (root.parent / key).unlink()


def test_a_work_filed_twice_is_merged_and_its_id_leads_to_the_work_that_stays(tmp_path, capsys):
    merge_works, (doi, pmc, copy), objects, approved, (pdf, xml, pmc_pdf, table) = twins(tmp_path)
    existing, extras = tmp_path / "a/archive", tmp_path / "extras.jsonl"
    # the build reads the two files the staying work lacks from the going work's folder
    assert merge_works.main(["keys", "--existing", str(existing), "--approved", str(approved)]) == 0
    keys = dict(line.split("\t")[::-1] for line in capsys.readouterr().out.splitlines())
    assert keys == {ocfl.sha256(pmc_pdf): "archive/papers/pmc/PMC77/v1/content/article-2.pdf",
                    ocfl.sha256(table): "archive/papers/pmc/PMC77/v1/content/supplements/77.csv"}
    archived = migrate.load_archive(existing)
    assert needed.needed([doi], archived, set(), merging=merge_works.wanted(archived, merge_works.read_approved(approved)))[-2:] == [
        (key, sha) for sha, key in sorted(keys.items(), key=lambda kv: kv[1])]
    extras.write_text("")
    args = ["--existing", str(existing), "--approved", str(approved), "--extras", str(extras), "--date", "2026-12-24"]
    assert merge_works.main(["plan", *args]) == 0
    printed = capsys.readouterr().out.splitlines()
    assert json.loads(printed[-1]) == {"files_gained": 2, "merges": 2, "staying_works": 1}
    assert printed[0].split("\t") == ["pmc:PMC77", "doi:10.1/t", "same-paper", "3", "2"]
    fixes = [json.loads(x) for x in extras.read_text().splitlines()]
    rep = migrate.migrate([doi, pmc, copy], objects, existing, tmp_path / "b", CREATED, "merge", fixes)
    assert rep["outcome"] == {"new-version": 1} and rep["merged"] == {"copy-of-a-file": 1, "same-paper": 1}
    index = tmp_path / "b/index"
    works_now = [json.loads(x) for x in (index / "works.jsonl").read_text().splitlines()]
    assert [(w["work_id"], w["files"], w["title"]) for w in works_now] == [("doi:10.1/t", 4, "title doi:10.1/t")]
    assert works_now[0]["also_known_as"] == ["pmc:PMC77", copy["work_id"]]
    rows = {r["sha256"]: r for r in map(json.loads, (index / "files.jsonl").read_text().splitlines())}
    # the staying work's names stay; the second full text is marked, so a reader takes one
    assert {r["name"]: r.get("second_copy") for r in rows.values()} == {
        "article.pdf": None, "article.xml": None, "article-2.pdf": True, "supplements/77.csv": None}
    merged = [json.loads(x) for x in (index / "merged.jsonl").read_text().splitlines()]
    assert [(m["work_id"], m["into"], m["reason"], m["versions"], len(m["files"])) for m in merged] == [
        ("pmc:PMC77", "doi:10.1/t", "same-paper", ["v1"], 3), (copy["work_id"], "doi:10.1/t", "copy-of-a-file", ["v1"], 1)]
    doc = json.loads((tmp_path / "b/archive/papers/doi/10.1_t/v2/content/ro-crate-metadata.json").read_text())
    root = next(e for e in doc["@graph"] if e["@id"] == "./")
    assert len(root["rw:mergedFrom"]) == 2 and {r["@id"] for r in root["rw:sourceRecords"]} == {"#source-record-s1", "#source-record-s2"}
    shared = next(e for e in doc["@graph"] if e.get("sha256") == ocfl.sha256(pdf))
    assert shared["rw:sourceIds"] == ["s1", "s2"]

    # The bucket after the upload: both objects are there. The going ones are removed only now.
    bucket = tmp_path / "bucket/archive"
    for src in ("a", "b"):
        shutil.copytree(tmp_path / src / "archive", bucket, dirs_exist_ok=True)
    out = tmp_path / "purge"
    assert merge_works.main(["purge", "--root", str(bucket), "--approved", str(approved), "--out", str(out), "--date", "2026-12-24"]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"held_back": 0, "keys_to_delete": 16, "removed_earlier": 0, "works_removed": 2}
    assert (out / "folders.txt").read_text().split() == ["archive/papers/pmc/PMC77/", f"archive/unidentified/sha256/{ocfl.sha256(pdf)}/"]
    listed = (out / "delete.txt").read_text().split()
    assert [k.rsplit("PMC77/", 1)[1] for k in listed[6:9]] == ["0=ocfl_object_1.1", "inventory.json", "inventory.json.sha256"] and listed[0].endswith("PMC77/v1/content/article-2.pdf")
    log = out / "stage1/papers/doi/10.1_t/logs/merged-2026-12-24/papers_pmc_PMC77"
    assert sorted(p.name for p in log.iterdir()) == [
        "merged.json", "root.inventory.json", "root.inventory.json.sha256", "v1.content.ro-crate-metadata.json",
        "v1.inventory.json", "v1.inventory.json.sha256"]
    carry_out(out, bucket)
    assert not list((bucket / "papers/pmc").rglob("*.*")) and set(merge_works.objects(bucket)) == {"doi:10.1/t"}
    assert merge_works.main(["proof", "--root", str(bucket), "--purged", str(out / "purge.json")]) == 0
    said = capsys.readouterr().out.splitlines()
    assert said[0] == "pmc:PMC77 -> doi:10.1/t: 3 of 3 files held with their bytes, 5 log files, folder papers/pmc/PMC77 gone"
    assert json.loads(said[-1]) == {"merges_checked": 2, "wrong": 0}
    # run again, the purge finds nothing left to do, and the plan passes over what is recorded
    again = merge_works.purge(bucket, tmp_path / "again", merge_works.read_approved(approved), "2026-12-25")
    assert again["removed"] == [] and [e["goes"] for e in again["earlier"]] == ["pmc:PMC77", copy["work_id"]]
    # and the run that finds it gone proves it again from the log the first run left
    assert merge_works.main(["proof", "--root", str(bucket), "--purged", str(tmp_path / "again/purge.json")]) == 0
    assert '"merges_checked": 2, "wrong": 0' in capsys.readouterr().out
    held = migrate.load_archive(bucket)
    assert set(held) == {"doi:10.1/t"} and merge_works.plan(held, merge_works.read_approved(approved), "2026-12-25") == ([], {"merged": []})

    # Later builds: the lists still name the works that went, and an upload names the pmc: id.
    # Each is read as the staying work: nothing comes back, and a new file is filed where the paper is.
    rep = migrate.migrate([doi, pmc, copy], objects, bucket, tmp_path / "c", CREATED, "later")
    assert rep["outcome"] == {"unchanged": 1} and rep["works"] == 1
    late = b"late supplement"
    store(tmp_path, [late])
    upload = work("pmc:PMC77", "paper", [late], [("supplement", "text/plain", "https://pmc.org/late.txt")])
    rep = migrate.migrate([doi], objects, bucket, tmp_path / "d", CREATED, "upload", [upload])
    assert rep["outcome"] == {"new-version": 1} and rep["works"] == 1 and rep["files"] == 5
    assert migrate.merged_into([{"work_id": "b", "merged_from": [{"work_id": "a"}]}, {"work_id": "c", "merged_from": [{"work_id": "b"}]}]) == {"a": "c", "b": "c"}


def test_a_merge_that_would_lose_a_file_is_refused_and_nothing_is_deleted(tmp_path, capsys):
    merge_works, (doi, pmc, copy), objects, approved, (pdf, xml, pmc_pdf, table) = twins(tmp_path)
    archived = migrate.load_archive(tmp_path / "a/archive")
    refused = {
        "is not one of": ("pmc:PMC77", "doi:10.1/t", "tidy"),
        "does not hold both": ("pmc:PMC78", "doi:10.1/t", "same-paper"),
        "is itself on the list to go": ("pmc:PMC77", "pmc:PMC77", "same-paper"),
        "so it is not a copy": ("pmc:PMC77", "doi:10.1/t", "copy-of-a-file"),
        "both works must be papers": (copy["work_id"], "doi:10.1/t", "same-paper"),
    }
    for message, (goes, stays, reason) in refused.items():
        with pytest.raises(SystemExit, match=message):
            merge_works.plan(archived, [{"goes": goes, "stays": stays, "reason": reason}], "2026-12-24")
    with pytest.raises(SystemExit, match="on the list twice"):
        merge_works.plan(archived, [{"goes": "pmc:PMC77", "stays": "doi:10.1/t", "reason": "same-paper"}] * 2, "2026-12-24")
    # a file the going work withdrew may not be one the staying work holds: the merge would take it away
    archived["pmc:PMC77"]["work"]["withdrawn"] = [{"sha256": ocfl.sha256(xml)}]
    with pytest.raises(SystemExit, match="which the staying work holds as a file"):
        merge_works.plan(archived, [{"goes": "pmc:PMC77", "stays": "doi:10.1/t", "reason": "same-paper"}], "2026-12-24")
    archived["pmc:PMC77"]["work"]["withdrawn"] = []
    archived["doi:10.1/t"]["work"]["withdrawn"] = [{"sha256": ocfl.sha256(table)}]
    with pytest.raises(SystemExit, match="which the staying work withdrew: withdraw that file from it first"):
        merge_works.plan(archived, [{"goes": "pmc:PMC77", "stays": "doi:10.1/t", "reason": "same-paper"}], "2026-12-24")
    # The copies the archive holds, found from the archive itself: the unidentified work's one file
    # is held by the doi: and the pmc: work, and the doi: work is the one it goes to.
    assert merge_works.main(["copies", "--existing", str(tmp_path / "a/archive")]) == 0
    said = capsys.readouterr().out.splitlines()
    assert said == [f"copy\t{copy['work_id']}\tdoi:10.1/t\tcopy-of-a-file\tarticle-pdf", '{"copies": 1, "unclear": 0}']
    two = {**archived, "doi:10.1/u": {"work": {"kind": "paper", "files": [{"sha256": ocfl.sha256(pdf)}]}},
           "sha256:none": {"work": {"kind": "unidentified", "files": [{"sha256": "e" * 64}]}},
           "sha256:empty": {"work": {"kind": "unidentified", "files": []}}}
    assert merge_works.copies(two) == ([], [f"{copy['work_id']}: held by doi:10.1/t, doi:10.1/u"])
    del two["doi:10.1/t"], two["doi:10.1/u"]
    two["url:x.org/p"] = {"work": {"kind": "other", "files": [{"sha256": ocfl.sha256(pdf)}]}}
    assert [(r["stays"], r["roles"]) for r in merge_works.copies(two)[0]] == [("pmc:PMC77", "article-pdf")]
    bad = tmp_path / "bad.tsv"
    bad.write_text("pmc:PMC77\tdoi:10.1/t\n")
    with pytest.raises(SystemExit, match="expected the work that goes"):
        merge_works.read_approved(bad)

    # A purge before the staying work holds the files: held back, and nothing is listed for deletion.
    bucket = tmp_path / "a/archive"
    rows = merge_works.read_approved(approved)
    assert merge_works.wanted(archived, [{"goes": "pmc:PMC78", "stays": "doi:10.1/t", "reason": "same-paper"}]) == []
    # an object that is not in an object's place is never listed for deletion
    odd = tmp_path / "odd"
    shutil.copytree(bucket, odd / "archive")
    shutil.move(odd / "archive/papers/pmc/PMC77", odd / "archive/PMC77")
    monkey = pytest.MonkeyPatch()
    monkey.setattr(merge_works, "unsound", lambda goes, stays, work_id: None)
    with pytest.raises(SystemExit, match="PMC77 is not the folder of pmc:PMC77"):
        merge_works.purge(odd / "archive", tmp_path / "odd-out", rows[:1], "2026-12-24")
    monkey.undo()
    out = tmp_path / "early"
    assert merge_works.main(["purge", "--root", str(bucket), "--approved", str(approved), "--out", str(out), "--date", "2026-12-24"]) == 1
    assert "held back: pmc:PMC77 into doi:10.1/t: the staying work's metadata does not record the merge" in capsys.readouterr().out
    assert (out / "delete.txt").read_text() == "" and not (out / "stage1").exists()
    # The merge is recorded and built, but a file's bytes did not reach the staying object.
    fixes, _ = merge_works.plan(migrate.load_archive(bucket), rows, "2026-12-24")
    migrate.migrate([doi, pmc, copy], objects, bucket, tmp_path / "b", CREATED, "merge", fixes)
    shutil.copytree(tmp_path / "b/archive", bucket, dirs_exist_ok=True)
    arrived = bucket / "papers/doi/10.1_t/v2/content/article-2.pdf"
    kept = arrived.read_bytes()
    arrived.write_bytes(b"cut short")
    held_back = merge_works.purge(bucket, tmp_path / "cut", rows, "2026-12-24")["held_back"]
    assert [h["held_back"] for h in held_back] == [f"the staying object does not hold the bytes of {ocfl.sha256(pmc_pdf)[:12]}"]
    arrived.unlink()
    assert "does not hold the bytes" in merge_works.unsound(bucket / "papers/pmc/PMC77", bucket / "papers/doi/10.1_t", "pmc:PMC77")
    arrived.write_bytes(kept)
    # a staying work that is missing, and a head version that lacks a file
    assert merge_works.purge(bucket, tmp_path / "none", [{"goes": "pmc:PMC77", "stays": "doi:10.1/none", "reason": "same-paper"}],
                             "2026-12-24")["held_back"][0]["held_back"] == "the archive does not hold the work that stays"
    inv = bucket / "papers/pmc/PMC77/inventory.json"
    inventory = json.loads(inv.read_text())
    inventory["manifest"]["f" * 64] = ["v1/content/extra.bin"]
    inv.write_text(json.dumps(inventory))
    assert "head version does not hold ffffffffffff" in merge_works.unsound(bucket / "papers/pmc/PMC77", bucket / "papers/doi/10.1_t", "pmc:PMC77")
    # after a purge, a copy of the bucket that still has the folder, or lacks the log or a file, is named
    del inventory["manifest"]["f" * 64]
    inv.write_text(json.dumps(inventory))
    out = tmp_path / "done"
    report = merge_works.purge(bucket, out, rows, "2026-12-24")
    assert len(report["removed"]) == 2
    lines, wrong = merge_works.proof(bucket, report["removed"])
    assert lines == [] and sum("files are still there" in w for w in wrong) == 2 and sum("no log of" in w for w in wrong) == 2
    carry_out(out, bucket)
    arrived.write_bytes(b"cut short")
    lines, wrong = merge_works.proof(bucket, report["removed"])
    assert wrong == [f"papers/doi/10.1_t: does not hold {ocfl.sha256(pmc_pdf)[:12]} of pmc:PMC77"] and "2 of 3 files" in lines[0]
    assert merge_works.main(["proof", "--root", str(bucket), "--purged", str(out / "purge.json")]) == 1


def test_a_work_with_several_files_of_one_full_text_role_has_exactly_one_default(tmp_path):
    """Rule A37: the file held first, then the publisher's before a repository's copy, then the
    smaller sha256; the mark moves when the default is withdrawn or its role corrected."""
    ours, theirs, late = "b" * 64, "a" * 64, "0" * 64
    paper = {"work_id": "doi:10.1/d", "kind": "paper", "files": [
        f(ours, "article-xml", "application/xml", "https://www.publisher.org/a.xml"),
        f(theirs, "article-xml", "application/xml", "https://europepmc.org/a.xml"),
        f(late, "article-xml", "application/xml", "https://publisher.org/b.xml"),
        f("c" * 64, "article-pdf", "application/pdf", "https://publisher.org/a.pdf"),
        f("d" * 64, "supplement", "text/csv", "https://publisher.org/s.csv")]}
    held = {"versions": {"v1": {"state": {ours: ["article.xml"], theirs: ["article-2.xml"]}},
                         "v2": {"state": {ours: ["article.xml"], theirs: ["article-2.xml"], late: ["article-3.xml"]}}}}
    marked = lambda w: sorted(x["sha256"] for x in w["files"] if x.get("second_copy"))
    # held first wins over the smallest sha256, and the publisher's copy over Europe PMC's
    assert marked(migrate.one_default(paper, held)) == sorted([theirs, late])
    # with nothing held yet, the publisher's copies come first and the smaller sha256 of them is taken
    assert marked(migrate.one_default(paper, None)) == sorted([theirs, ours])
    # unless one was fetched first; a file with no fetch date comes after one that has it
    dated = {**paper, "files": [{**x, "first_seen_at": "2026-11-30T00:00:00Z"} if x["sha256"] == ours else x for x in paper["files"]]}
    assert marked(migrate.one_default(dated, None)) == sorted([theirs, late])
    undated = {**paper, "files": [{**x, "first_seen_at": None} if x["sha256"] == late else x for x in paper["files"]]}
    assert marked(migrate.one_default(undated, None)) == sorted([theirs, late])
    # the default held first although another was fetched before it: named for the pipeline to look at
    early = migrate.one_default({**paper, "files": [{**x, "first_seen_at": "2026-11-01T00:00:00Z"} if x["sha256"] == late else x
                                                    for x in paper["files"]]}, held)
    assert [x["sha256"] for x in early["files"] if x.get("second_copy") and migrate.fetched_before_default(early, x)] == [late]
    # the default withdrawn or given another role: the mark moves, and a stale mark is taken off
    once = migrate.one_default(paper, held)
    gone = {**once, "files": [x for x in once["files"] if x["sha256"] != ours]}
    assert marked(migrate.one_default(gone, held)) == [late]
    other = {**once, "files": [{**x, "role": "other"} if x["sha256"] in (ours, theirs) else x for x in once["files"]]}
    assert marked(migrate.one_default(other, held)) == []
    alone = {"work_id": "doi:10.1/e", "kind": "paper", "files": [paper["files"][3]]}
    assert migrate.one_default(alone, None) is alone
    # two texts of one role that differ by more than a fifth in words are listed for a look
    counted = {**paper, "files": [{**paper["files"][0], "check": {"words": 1000}}, {**paper["files"][1], "check": {"words": 790}},
                                  {**paper["files"][2], "check": {"verdict": "ok"}}]}
    assert migrate.texts_apart([counted, alone]) == [{"work_id": "doi:10.1/d", "role": "article-xml", "words": {theirs: 790, ours: 1000}}]
    counted["files"][1]["check"]["words"] = 800
    assert migrate.texts_apart([counted]) == []
    # a build writes the marks to the index and counts them
    xml, copy = b"<article>one</article>", b"<article>one, from a repository</article>"
    objects = store(tmp_path, [xml, copy])
    w = work("doi:10.1/two", "paper", [xml, copy], [("article-xml", "application/xml", "https://europepmc.org/x.xml"),
                                                    ("article-xml", "application/xml", "https://publisher.org/x.xml")])
    report = migrate.migrate([w], objects, None, tmp_path / "out", CREATED, "first")
    rows = [json.loads(x) for x in (tmp_path / "out/index/files.jsonl").read_text().splitlines()]
    assert [r["sha256"] for r in rows if r.get("second_copy")] == [ocfl.sha256(xml)]
    assert report["second_copies"] == 1 and report["texts_apart"] == []
    assert report["defaults"] == {"doi:10.1/two article-xml": "article.xml"} and report["defaults_not_fetched_first"] == []
    # and the next build, reading its own metadata back, changes nothing
    again = migrate.migrate([w], objects, tmp_path / "out/archive", tmp_path / "out2", CREATED, "again")
    assert again["outcome"] == {"unchanged": 1} and again["second_copies"] == 1


def test_a_default_named_by_an_approved_list_outranks_the_order_until_the_file_goes(tmp_path, capsys):
    """Rule A40: the list names the default, the file records why, later builds keep it, another
    list changes it, and the order applies again when the file loses the role."""
    import defaults

    thin, full = b"<article>thin</article>", b"<article>the full text of the paper</article>"
    objects = store(tmp_path, [thin, full])
    w = work("doi:10.1/pick", "paper", [thin, full], [("article-xml", "application/xml", "https://publisher.org/a.xml"),
                                                      ("article-xml", "application/xml", "https://europepmc.org/a.xml")])
    migrate.migrate([w], objects, None, tmp_path / "v1", CREATED, "first")
    rows = lambda out: {r["sha256"]: r for r in map(json.loads, (tmp_path / out / "index/files.jsonl").read_text().splitlines())}
    assert rows("v1")[ocfl.sha256(full)].get("second_copy") and "default_because" not in rows("v1")[ocfl.sha256(thin)]
    listed, extras = tmp_path / "defaults.tsv", tmp_path / "extras.jsonl"
    listed.write_text(f"# work, role, sha256, reason\n\ndoi:10.1/pick\tarticle-xml\t{ocfl.sha256(full)}\tfuller-text\n")
    args = ["apply", "--existing", str(tmp_path / "v1/archive"), "--approved", str(listed), "--extras", str(extras)]
    assert defaults.main(args) == 0
    said = capsys.readouterr().out.splitlines()
    assert said[0] == f"doi:10.1/pick\tarticle-xml\t{ocfl.sha256(full)}\tfuller-text\t{ocfl.sha256(thin)}"
    assert json.loads(said[1]) == {"already": 0, "chosen": 1, "works": 1}
    chosen = [json.loads(x) for x in extras.read_text().splitlines()]
    report = migrate.migrate([w], objects, tmp_path / "v1/archive", tmp_path / "v2", CREATED, "by list", extras=chosen)
    assert report["outcome"] == {"new-version": 1} and report["defaults_by_list"] == {"fuller-text": 1}
    assert rows("v2")[ocfl.sha256(full)]["default_because"] == "fuller-text" and "second_copy" not in rows("v2")[ocfl.sha256(full)]
    assert rows("v2")[ocfl.sha256(thin)].get("second_copy") and "default_because" not in rows("v2")[ocfl.sha256(thin)]
    # the next build, with no list, keeps the choice; the same list again finds it done
    shutil.copytree(tmp_path / "v1/archive", tmp_path / "held")
    shutil.copytree(tmp_path / "v2/archive", tmp_path / "held", dirs_exist_ok=True)
    again = migrate.migrate([w], objects, tmp_path / "held", tmp_path / "v3", CREATED, "again")
    assert again["outcome"] == {"unchanged": 1} and rows("v3")[ocfl.sha256(full)]["default_because"] == "fuller-text"
    archived = migrate.load_archive(tmp_path / "held")
    assert defaults.apply(archived, defaults.read_approved(listed)) == ([], {"chosen": [], "already": 1})
    # another list names the other file: the reason moves with the default
    back, report = defaults.apply(archived, [{"work_id": "doi:10.1/pick", "role": "article-xml", "sha256": ocfl.sha256(thin), "reason": "later-version"}])
    assert report["chosen"][0]["default_was"] == ocfl.sha256(full)
    migrate.migrate([w], objects, tmp_path / "held", tmp_path / "v4", CREATED, "back", extras=back)
    assert rows("v4")[ocfl.sha256(thin)]["default_because"] == "later-version" and "default_because" not in rows("v4")[ocfl.sha256(full)]
    assert rows("v4")[ocfl.sha256(full)].get("second_copy")
    # the chosen file loses the role or goes: the order applies again and no reason is left behind
    held = archived["doi:10.1/pick"]
    lost = {**held["work"], "files": [{**x, "role": "landing-page"} if x.get("default_because") else x for x in held["work"]["files"]]}
    assert not any(x.get("default_because") or x.get("second_copy") for x in migrate.one_default(lost, held["inventory"])["files"])
    # what is refused, each stopping the whole list
    row = {"work_id": "doi:10.1/pick", "role": "article-xml", "sha256": ocfl.sha256(full), "reason": "fuller-text"}
    for change, why in (({"role": "supplement"}, "supplement is not a full-text role"), ({"reason": "nicer"}, "nicer is not one of"),
                        ({"work_id": "doi:10.1/none"}, "the archive does not hold the work"),
                        ({"sha256": "0" * 64}, "is not a current article-xml file of the work"),
                        ({"role": "article-pdf"}, "is not a current article-pdf file of the work")):
        with pytest.raises(SystemExit, match=why):
            defaults.apply(archived, [{**row, **change}])
    with pytest.raises(SystemExit, match="on the list twice"):
        defaults.apply(archived, [row, {**row, "sha256": ocfl.sha256(thin)}])
    listed.write_text("doi:10.1/pick\tarticle-xml\n")
    with pytest.raises(SystemExit, match="expected work id, role, sha256 and reason"):
        defaults.read_approved(listed)


def test_a_preprint_held_as_the_article_takes_the_role_preprint_on_the_doi_it_prints(tmp_path):
    """Rule A33, reason preprint-of-the-paper: the file stays in the work, records the preprint's
    DOI, and the work is left with one article PDF."""
    import roles

    journal, preprint = b"%PDF the journal article 10.1038/j1", b"%PDF bioRxiv preprint doi: https://doi.org/10.1101/2024.05.10.592927; this version"
    objects = store(tmp_path, [journal, preprint])
    w = work("doi:10.1038/j1", "paper", [preprint, journal], [("article-pdf", "application/pdf", "https://www.biorxiv.org/p.pdf"),
                                                             ("article-pdf", "application/pdf", "https://nature.com/j1.pdf")])
    first = migrate.migrate([w], objects, None, tmp_path / "a", CREATED, "first")
    assert first["second_copies"] == 1
    archived = migrate.load_archive(tmp_path / "a/archive")
    row = {"work_id": "doi:10.1038/j1", "sha256": ocfl.sha256(preprint), "role": "preprint", "reason": "preprint-of-the-paper"}
    read = {ocfl.sha256(preprint): preprint, ocfl.sha256(journal): journal}.get
    assert [sha for _, sha in roles.keys(archived, [row])] == [ocfl.sha256(preprint)]
    works, report = roles.apply(archived, [row], read, pdf_text=lambda raw: raw.decode())
    assert report["corrected"][0]["was"] == "article-pdf" and works[0]["files"][0]["doi_seen"] == "10.1101/2024.05.10.592927"
    built = migrate.migrate([w], objects, tmp_path / "a/archive", tmp_path / "b", CREATED, "the preprint", works)
    rows = {r["sha256"]: r for r in map(json.loads, (tmp_path / "b/index/files.jsonl").read_text().splitlines())}
    assert rows[ocfl.sha256(preprint)]["role"] == "preprint" and rows[ocfl.sha256(preprint)]["role_was"] == "article-pdf"
    assert built["second_copies"] == 0 and "second_copy" not in rows[ocfl.sha256(journal)]
    doc = json.loads(next((tmp_path / "b/archive").rglob("v2/content/ro-crate-metadata.json")).read_text())
    entity = next(e for e in doc["@graph"] if e.get("sha256") == ocfl.sha256(preprint))
    assert entity["rw:doiSeen"] == "10.1101/2024.05.10.592927" and entity["rw:roleChangedBecause"] == "preprint-of-the-paper"
    # a DOI the metadata already records is enough, and the bytes are then not read for it
    recorded = {"role": "article-xml", "doi_seen": "10.1101/2024.05.10.592927"}
    assert roles.printed_preprint("doi:10.1038/j1", recorded, None, None) == "10.1101/2024.05.10.592927"
    assert roles.printed_preprint("doi:10.1038/j1", {"role": "article-xml"}, b"<p>doi 10.48550/arXiv.2401.00001</p>", None) == "10.48550/arxiv.2401.00001"
    # refused: a file that prints no preprint DOI, the reason with another role, the role with another reason
    for bad, why in (({"sha256": ocfl.sha256(journal)}, "does not print a preprint's DOI"),
                     ({"role": "other"}, "go together"), ({"reason": "no-body"}, "go together")):
        with pytest.raises(SystemExit, match=why):
            roles.apply(archived, [{**row, **bad}], read, pdf_text=lambda raw: raw.decode())


def test_a_file_corrected_to_an_article_role_takes_that_format_when_it_was_recorded_as_plain_text(monkeypatch):
    import ingest
    import roles

    monkeypatch.setattr(ingest, "check", lambda data, media: ("ok", 5000))
    files = [{"sha256": "a" * 64, "role": "other", "media_type": "text/plain"},
             {"sha256": "b" * 64, "role": "other", "media_type": "application/pdf"}]
    archived = {"doi:10.1/j": {"work": {"work_id": "doi:10.1/j", "kind": "paper", "title": "J", "year": 2026, "files": files}}}
    rows = [{"work_id": "doi:10.1/j", "sha256": "a" * 64, "role": "article-xml", "reason": "passes-the-byte-check"},
            {"work_id": "doi:10.1/j", "sha256": "b" * 64, "role": "article-pdf", "reason": "passes-the-byte-check"}]
    works, report = roles.apply(archived, rows, lambda sha: b"<article/>")
    assert [(f["role"], f["media_type"]) for f in works[0]["files"]] == [("article-xml", "application/xml"), ("article-pdf", "application/pdf")]
    assert "media_type" in migrate.CORRECTED and len(report["corrected"]) == 2


def test_the_latest_version_an_address_names_is_the_default_ahead_of_the_file_held_first():
    """Rule A37, first step: versions named by the addresses outrank "held first"."""
    v1, v4, bare, pub = "a" * 64, "b" * 64, "c" * 64, "d" * 64
    at = lambda sha, role, url, seen: {"sha256": sha, "role": role, "media_type": "x", "origin": url, "first_seen_at": seen}
    held = {"versions": {"v1": {"state": {v1: ["article.html"], pub: ["article.xml"]}},
                         "v2": {"state": {v1: ["article.html"], pub: ["article.xml"], v4: ["article-2.html"], bare: ["article-2.xml"]}}}}  # fmt: skip
    default = lambda w, role: [x["sha256"] for x in w["files"] if x["role"] == role and not x.get("second_copy")]
    w = migrate.one_default({"work_id": "arxiv:2408.10609", "files": [
        at(v1, "article-html", "https://arxiv.org/html/2408.10609v1", "2026-12-01"),
        at(v4, "article-html", "https://arxiv.org/html/2408.10609v4", "2026-12-25"),
        # no address names a version in this role: the order is as before
        at(pub, "article-xml", "https://publisher.org/a.xml", "2026-12-01"),
        at(bare, "article-xml", "https://europepmc.org/a.xml", "2026-12-25")]}, held)  # fmt: skip
    assert default(w, "article-html") == [v4] and default(w, "article-xml") == [pub]
    # an address that names no version: later than a version fetched before it, older than one fetched after
    pdf = lambda seen: [at(v1, "article-pdf", "https://arxiv.org/pdf/2406.10391v1", "2026-12-10"),
                        at(bare, "article-pdf", "https://arxiv.org/pdf/2406.10391", seen)]  # fmt: skip
    assert default(migrate.one_default({"work_id": "w", "files": pdf("2026-12-25")}, None), "article-pdf") == [bare]
    assert default(migrate.one_default({"work_id": "w", "files": pdf("2026-12-01")}, None), "article-pdf") == [v1]
    assert default(migrate.one_default({"work_id": "w", "files": pdf(None)}, None), "article-pdf") == [v1]
    # a list (rule A40) still outranks the order
    listed = [{**x, **({"default_because": "fuller-text"} if x["sha256"] == v1 else {})} for x in pdf("2026-12-25")]
    assert default(migrate.one_default({"work_id": "w", "files": listed}, None), "article-pdf") == [v1]
    named = migrate.version_named
    assert named("https://www.biorxiv.org/content/10.64898/2026.10.02.756289v2.full.pdf") == 2
    assert named("https://www.medrxiv.org/content/10.1101/2024.01.02.24300001v3") == 3
    assert named("https://arxiv.org/pdf/2406.10391V2.pdf") == 2
    assert named("https://arxiv.org/html/2408.10609v4/") == 4
    assert named("https://www.biorxiv.org/content/early/2017/09/25/192872.source.xml") is None
    assert named("https://publisher.org/review2.pdf") is None and named(None) is None
    # a non-preprint mirror without a version is not promoted past a versioned preprint fetched earlier
    mirror = [at(v1, "article-pdf", "https://arxiv.org/pdf/2406.10391v1", "2026-12-10"),
              at(pub, "article-pdf", "https://europepmc.org/articles/PMC1/pdf", "2026-12-25")]  # fmt: skip
    assert default(migrate.one_default({"work_id": "w", "files": mirror}, None), "article-pdf") == [v1]

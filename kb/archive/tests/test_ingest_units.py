"""Small rules of the inbox ingest: ids, roles, checks, and the command on an empty and a broken inbox."""

import gzip
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ingest  # noqa: E402

PDF_TEXT = b"%PDF-1.7 ... https://doi.org/10.1101/2026.01.02.123456v1.full.pdf. more"


@pytest.mark.parametrize(
    "given, written",
    [
        ("arXiv:2601.01234v3", "arxiv:2601.01234"),
        ("PMC:pmc7654321", "pmc:PMC7654321"),
        ("GitHub:Org/Repo", "github:org/repo"),
        ("url:HTTPS://X.org/A", "url:https://x.org/a"),
        ("isbn:978-X", "isbn:978-X"),
    ],
)
def test_work_ids_get_one_spelling(given, written):
    assert ingest.normalise(given) == written


def test_kinds_and_dois_found_in_a_file():
    assert [ingest.kind_of(w) for w in ("doi:10.1/x", "github:a/b", "url:x")] == ["paper", "repository", "other"]
    assert ingest.doi_in(PDF_TEXT, 20000) == "10.1101/2026.01.02.123456v1"
    assert ingest.doi_in(PDF_TEXT, 10) is None


def test_a_file_is_checked_by_its_type_and_given_a_role():
    assert ingest.check(b"plain words", "text/plain") == ("not-an-article", 0)
    for media in ("application/pdf", "application/xml", "text/html"):
        verdict, words = ingest.check(b"too short", media)
        assert verdict != "ok" and isinstance(words, int)
    assert ingest.role_for("preprint", "application/pdf", "ok") == "preprint"
    assert ingest.role_for("article-pdf", "application/pdf", "ok") == "article-pdf"
    assert ingest.role_for("article-xml", "application/jats+xml", "ok") == "article-xml"
    assert ingest.role_for("article-pdf", "image/png", "ok") == "other"
    assert ingest.role_for("article-html", "text/html", "landing-page") == "landing-page"
    assert ingest.role_for("article-pdf", "application/pdf", "too-short") == "other"
    assert ingest.role_for("supplement", "text/csv", "not-checked") == "supplement"
    assert ingest.role_for("figure", "image/png", "not-checked") == "other"


def test_an_object_is_stored_once_under_its_hash(tmp_path):
    sha = ingest.put_object(tmp_path, b"bytes")
    stamp = (tmp_path / f"{sha}.gz").stat().st_mtime_ns
    assert ingest.put_object(tmp_path, b"bytes") == sha
    assert (tmp_path / f"{sha}.gz").stat().st_mtime_ns == stamp
    assert gzip.decompress((tmp_path / f"{sha}.gz").read_bytes()) == b"bytes"


def test_the_command_files_nothing_from_an_inbox_with_one_malformed_upload(tmp_path, monkeypatch, capsys):
    inbox, objects, reports = tmp_path / "inbox", tmp_path / "objects", tmp_path / "reports"
    (inbox / "2026-12-23" / "bad").mkdir(parents=True)
    (inbox / "2026-12-23" / "bad" / "upload.json").write_text(json.dumps({"files": "not a list"}))
    objects.mkdir()
    monkeypatch.setattr(ingest.works_build, "load", lambda root: ())
    monkeypatch.setattr(ingest.works_build, "build", lambda *loaded: [])
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "ingest.py",
            "--inbox",
            str(inbox),
            "--objects",
            str(objects),
            "--extras",
            str(tmp_path / "extras.jsonl"),
            "--reports",
            str(reports),
            "--now",
            "2026-12-23T00:00:00Z",
        ],
    )
    assert ingest.main() == 0
    assert (tmp_path / "extras.jsonl").read_text() == ""
    report = json.loads((reports / "2026-12-23" / "bad" / "ingest-report.json").read_text())
    assert report["status"] == "refused" and "does not follow the format" in report["reason"]
    assert json.loads(capsys.readouterr().out) == {
        "uploads_filed": 0,
        "uploads_refused": 1,
        "works_added_or_extended": 0,
        "unidentified_works": 0,
    }


def test_an_upload_names_its_work_by_the_doi_in_the_article_and_refuses_a_file_it_does_not_hold(tmp_path, monkeypatch):
    folder = tmp_path / "inbox" / "one"
    folder.mkdir(parents=True)
    (folder / "paper.pdf").write_bytes(PDF_TEXT)
    (folder / "upload.json").write_text(
        json.dumps(
            {
                "files": [
                    {"name": "paper.pdf", "role_hint": "article-pdf", "url": "https://pub.example/paper.pdf"},
                    {"name": "absent.csv", "role_hint": "supplement"},
                    {"name": "../outside.txt", "role_hint": "supplement"},
                ]
            }
        )
    )
    monkeypatch.setattr(ingest, "check", lambda data, media: ("ok", 2000))
    (tmp_path / "objects").mkdir()
    work, report = ingest.ingest_upload(folder, "inbox/one", tmp_path / "objects", "2026-12-23T00:00:00Z")
    assert work["work_id"] == "doi:10.1101/2026.01.02.123456"
    assert [f["role"] for f in work["files"]] == ["article-pdf"]
    assert [r["name"] for r in report["refused_files"]] == ["absent.csv", "../outside.txt"]
    assert {r["reason"] for r in report["refused_files"]} == {"file not in the upload"}


def test_store_helpers_read_types_from_bytes_and_list_what_no_work_names(tmp_path, monkeypatch):
    migrate = ingest.migrate
    assert migrate.sniff(b"  <!DOCTYPE html><p>x</p>") == "text/html"
    assert migrate.sniff(b"<!DOCTYPE article PUBLIC \"-//NLM//DTD JATS\"><article>") == "application/xml"
    assert migrate.sniff(b"<article xmlns:xlink=\"x\"><front/></article>") == "application/xml"
    assert migrate.sniff(b"<articles are words") == "text/plain"
    assert migrate.sniff(b"plain words") == "text/plain"
    assert migrate.sniff(b"\xff\xfe\x00\x81binary") == "application/octet-stream"
    known = ingest.put_object(tmp_path, b"indexed already")
    stray = ingest.put_object(tmp_path, b"see doi 10.1234/stray.5, and more")
    (tmp_path / "short-name.gz").write_bytes(gzip.compress(b"x"))
    assert migrate.unindexed(tmp_path, {known}) == [
        {"sha256": stray, "bytes": 33, "media_type": "text/plain", "doi_seen": "10.1234/stray.5"}
    ]
    monkeypatch.setattr(migrate.subprocess, "run", lambda *a, **k: (_ for _ in ()).throw(OSError("no git")))
    assert migrate.commit(tmp_path) == "unknown"


def test_the_build_command_reports_an_empty_archive(tmp_path, monkeypatch, capsys):
    migrate = ingest.migrate
    (tmp_path / "objects").mkdir()
    (tmp_path / "extras.jsonl").write_text("\n")
    monkeypatch.setattr(migrate.works_build, "load", lambda root: ())
    monkeypatch.setattr(migrate.works_build, "build", lambda *loaded: [])
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "migrate.py",
            "--objects",
            str(tmp_path / "objects"),
            "--out",
            str(tmp_path / "out"),
            "--extras",
            str(tmp_path / "extras.jsonl"),
            "--created",
            "2026-12-23T00:00:00Z",
        ],
    )
    assert migrate.main() == 0
    summary = json.loads(capsys.readouterr().out)
    assert (summary["works"], summary["files"], summary["works_missing_bytes"], summary["unindexed"]) == (0, 0, 0, 0)
    assert summary["message"].startswith("Built from the archive index at rewire-benchmark-data ")

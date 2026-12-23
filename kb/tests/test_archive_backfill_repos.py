import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "archive"))
import ingest  # noqa: E402

from kb.archive_agent import backfill_repos as backfill  # noqa: E402
from kb.pipeline.spec import formats  # noqa: E402
from kb.tests.archive_fixtures import FakeWeb  # noqa: E402

XML = b"""<article><body><p>We aligned reads with BWA (https://github.com/lh3/bwa).</p>
<sec><title>Code availability</title><p>All scripts are at https://github.com/Lab/MyTool.</p></sec></body></article>"""
WEB = {"https://github.com/lh3/bwa": b"ok", "https://github.com/lab/mytool": b"ok"}


def work(work_id, kind="paper", repos=None):
    return {"work_id": work_id, "kind": kind, "title": "A tool", **({"code_repositories": repos} if repos else {})}


def file(work_id, path, role="article-xml"):
    return {"work_id": work_id, "path": path, "role": role}


@pytest.fixture
def archive(tmp_path):
    works = [work("doi:10.1/new"), work("doi:10.1/has", repos=[{"url": "https://github.com/Lab/MyTool/", "relation": "mentioned"}]),
             work("doi:10.1/all", repos=[{"url": "https://github.com/lab/mytool", "relation": "own"},
                                         {"url": "https://github.com/lh3/bwa", "relation": "mentioned"}]),
             work("doi:10.1/gone"), work("doi:10.1/supplement-only"), work("github:lab/mytool", kind="repository")]
    files = [file("doi:10.1/new", "archive/a/article.xml"), file("doi:10.1/has", "archive/b/article.xml"),
             file("doi:10.1/all", "archive/c/article.xml"), file("doi:10.1/gone", "archive/d/article.xml"),
             file("doi:10.1/supplement-only", "archive/e/table.csv", role="supplement"),
             file("github:lab/mytool", "archive/f/article.xml")]
    (tmp_path / "index").mkdir()
    (tmp_path / "index/works.jsonl").write_text("".join(json.dumps(w) + "\n" for w in works))
    (tmp_path / "index/files.jsonl").write_text("".join(json.dumps(f) + "\n" for f in files) + "\n")
    for name in "abc":
        (tmp_path / "archive" / name).mkdir(parents=True)
        (tmp_path / "archive" / name / "article.xml").write_bytes(XML)
    return tmp_path


def test_only_the_article_files_of_papers_are_read(archive):
    out = io.StringIO()
    with redirect_stdout(out):
        assert backfill.main(["--index", str(archive / "index"), "--keys"]) == 0
    assert out.getvalue().split() == [f"archive/{n}/article.xml" for n in "abcd"]


def test_a_link_the_work_lacks_goes_into_an_upload_and_a_recorded_one_is_left(archive):
    report = backfill.run(archive / "index", archive, archive / "out", "2026-12-23", FakeWeb(WEB).get)
    assert report["papers_read"] == 3 and report["not_read"] == ["doi:10.1/gone"]
    assert report["papers_with_new_links"] == 2 and report["own"] == 1 and report["mentioned"] == 2
    uploads = sorted((archive / "out/inbox/2026-12-23").glob("*/upload.json"))
    first, second = (json.loads(u.read_text()) for u in uploads)
    assert first["work_id"] == "doi:10.1/new" and first["files"] == [] and first["title"] == "A tool"
    assert first["code_repositories"] == [{"url": "https://github.com/lab/mytool", "relation": "own"},
                                          {"url": "https://github.com/lh3/bwa", "relation": "mentioned"}]
    # the link doi:10.1/has records under another spelling is not sent again, so its relation stays
    assert second["code_repositories"] == [{"url": "https://github.com/lh3/bwa", "relation": "mentioned"}]


def test_the_upload_follows_the_format_and_a_build_files_its_links(archive):
    backfill.run(archive / "index", archive, archive / "out", "2026-12-23", FakeWeb(WEB).get, limit=1)
    folder = archive / "out/inbox/2026-12-23/repo-links-0001"
    formats.Upload.model_validate_json((folder / "upload.json").read_text())
    filed, report = ingest.ingest_upload(folder, "inbox/2026-12-23/repo-links-0001", archive / "objects", "2026-12-23T00:00:00Z")
    assert report["status"] == "filed" and report["code_repositories"] == 2
    assert filed["work_id"] == "doi:10.1/new" and filed["files"] == []


def test_the_command_writes_the_report_and_needs_the_archive(archive, monkeypatch):
    monkeypatch.setattr(backfill.net, "get", FakeWeb(WEB).get)
    monkeypatch.setattr(backfill.run, "__defaults__", (FakeWeb(WEB).get, None))
    out = io.StringIO()
    with redirect_stdout(out):
        assert backfill.main(["--index", str(archive / "index"), "--archive", str(archive), "--out", str(archive / "out")]) == 0
    lines = out.getvalue().splitlines()
    assert lines[0] == "doi:10.1/new\town:https://github.com/lab/mytool mentioned:https://github.com/lh3/bwa"
    assert json.loads(lines[-1]) == {"added": 2, "mentioned": 2, "not_read": 1, "own": 1, "papers_read": 3, "papers_with_new_links": 2}
    assert json.loads((archive / "out/repo-links.json").read_text())["papers_read"] == 3
    with pytest.raises(SystemExit):
        backfill.main(["--index", str(archive / "index")])

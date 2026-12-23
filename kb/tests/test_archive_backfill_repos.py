import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "archive"))
import ingest  # noqa: E402

from kb.archive_agent import backfill_repos as backfill  # noqa: E402
from kb.tests.archive_fixtures import FakeWeb  # noqa: E402

XML = b"""<article><body><p>We aligned reads with BWA (https://github.com/lh3/bwa).</p>
<sec><title>Code availability</title><p>All scripts are at https://github.com/Lab/MyTool.</p></sec></body></article>"""
WEB = {"https://github.com/lh3/bwa": b"ok", "https://github.com/lab/mytool": b"ok"}


def work(work_id, kind="paper", repos=None):
    return {"work_id": work_id, "kind": kind, "title": "A tool", **({"code_repositories": repos} if repos else {})}


def file(work_id, path, role="article-xml"):
    return {"work_id": work_id, "path": path, "role": role}


class TestBackfill(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        works = [
            work("doi:10.1/new"),
            work("doi:10.1/has", repos=[{"url": "https://github.com/Lab/MyTool/", "relation": "mentioned"}]),
            work("doi:10.1/all", repos=[{"url": "https://github.com/lab/mytool", "relation": "own"},
                                        {"url": "https://github.com/lh3/bwa", "relation": "mentioned"}]),
            work("doi:10.1/gone"), work("doi:10.1/supplement-only"), work("github:lab/mytool", kind="repository")]
        files = [file("doi:10.1/new", "archive/a/article.xml"), file("doi:10.1/has", "archive/b/article.xml"),
                 file("doi:10.1/all", "archive/c/article.xml"), file("doi:10.1/gone", "archive/d/article.xml"),
                 file("doi:10.1/supplement-only", "archive/e/table.csv", role="supplement"),
                 file("github:lab/mytool", "archive/f/article.xml")]
        (root / "index").mkdir()
        (root / "index/works.jsonl").write_text("".join(json.dumps(w) + "\n" for w in works))
        (root / "index/files.jsonl").write_text("".join(json.dumps(f) + "\n" for f in files) + "\n")
        for name in "abc":
            (root / "archive" / name).mkdir(parents=True)
            (root / "archive" / name / "article.xml").write_bytes(XML)

    def test_only_the_article_files_of_papers_are_read(self):
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(backfill.main(["--index", str(self.root / "index"), "--keys"]), 0)
        self.assertEqual(out.getvalue().split(), [f"archive/{n}/article.xml" for n in "abcd"])

    def test_a_link_the_work_lacks_goes_into_an_upload_and_a_recorded_one_is_left(self):
        report = backfill.run(self.root / "index", self.root, self.root / "out", "2026-12-23", FakeWeb(WEB).get)
        self.assertEqual((report["papers_read"], report["not_read"]), (3, ["doi:10.1/gone"]))
        self.assertEqual((report["papers_with_new_links"], report["own"], report["mentioned"]), (2, 1, 2))
        uploads = sorted((self.root / "out/inbox/2026-12-23").glob("*/upload.json"))
        first, second = (json.loads(u.read_text()) for u in uploads)
        self.assertEqual((first["work_id"], first["files"], first["title"]), ("doi:10.1/new", [], "A tool"))
        self.assertEqual(first["code_repositories"], [{"url": "https://github.com/lab/mytool", "relation": "own"},
                                                      {"url": "https://github.com/lh3/bwa", "relation": "mentioned"}])
        # the link doi:10.1/has records under another spelling is not sent again, so its relation stays
        self.assertEqual(second["code_repositories"], [{"url": "https://github.com/lh3/bwa", "relation": "mentioned"}])

    def test_a_build_files_the_links_of_the_upload(self):
        backfill.run(self.root / "index", self.root, self.root / "out", "2026-12-23", FakeWeb(WEB).get, limit=1)
        folder = self.root / "out/inbox/2026-12-23/repo-links-0001"
        self.assertEqual(set(json.loads((folder / "upload.json").read_text())),
                         {"work_id", "title", "requested_by", "notify_url", "files", "code_repositories"})
        filed, report = ingest.ingest_upload(folder, "inbox/2026-12-23/repo-links-0001", self.root / "objects",
                                             "2026-12-23T00:00:00Z")
        self.assertEqual((report["status"], report["code_repositories"]), ("filed", 2))
        self.assertEqual((filed["work_id"], filed["files"]), ("doi:10.1/new", []))

    def test_the_command_writes_the_report_and_needs_the_archive(self):
        out = io.StringIO()
        args = ["--index", str(self.root / "index"), "--archive", str(self.root), "--out", str(self.root / "out")]
        with mock.patch.object(backfill.run, "__defaults__", (FakeWeb(WEB).get, None)), redirect_stdout(out):
            self.assertEqual(backfill.main(args), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "doi:10.1/new\town:https://github.com/lab/mytool mentioned:https://github.com/lh3/bwa")
        self.assertEqual(json.loads(lines[-1]), {"added": 2, "mentioned": 2, "not_read": 1, "own": 1, "papers_read": 3,
                                                 "papers_with_new_links": 2})
        self.assertEqual(json.loads((self.root / "out/repo-links.json").read_text())["papers_read"], 3)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            backfill.main(["--index", str(self.root / "index")])


if __name__ == "__main__":
    unittest.main()

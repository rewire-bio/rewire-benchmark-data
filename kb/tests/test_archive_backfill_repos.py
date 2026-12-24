import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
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
            work("doi:10.1/gone"), work("doi:10.1/supplement-only"), work("doi:10.1/pdf-only"), work("github:lab/mytool", kind="repository")]
        files = [file("doi:10.1/new", "archive/a/article.xml"), file("doi:10.1/has", "archive/b/article.xml"),
                 file("doi:10.1/all", "archive/c/article.xml"), file("doi:10.1/gone", "archive/d/article.xml"),
                 file("doi:10.1/supplement-only", "archive/e/table.csv", role="supplement"),
                 file("github:lab/mytool", "archive/f/article.xml"),
                 # a paper with markup is read from it, not from its PDF as well
                 file("doi:10.1/new", "archive/a/article.pdf", role="article-pdf"),
                 file("doi:10.1/pdf-only", "archive/g/article.pdf", role="article-pdf")]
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
        self.assertEqual(out.getvalue().split(), [f"archive/{n}/article.xml" for n in "abcd"] + ["archive/g/article.pdf"])

    def test_a_link_the_work_lacks_goes_into_an_upload_and_a_recorded_one_is_left(self):
        web = FakeWeb(WEB)
        report = backfill.run(self.root / "index", self.root, self.root / "out", "2026-12-23", web.get, say=lambda *a, **k: None)
        # each repository is asked for once, and a recorded one not at all for the work that records it
        self.assertEqual(sorted(web.asked), sorted(WEB))
        self.assertEqual((report["papers_read"], report["not_read"]), (3, ["doi:10.1/gone", "doi:10.1/pdf-only"]))
        self.assertEqual((report["papers_with_new_links"], report["own"], report["mentioned"]), (2, 1, 2))
        uploads = sorted((self.root / "out/inbox/2026-12-23").glob("*/upload.json"))
        first, second = (json.loads(u.read_text()) for u in uploads)
        self.assertEqual((first["work_id"], first["files"], first["title"]), ("doi:10.1/new", [], "A tool"))
        self.assertEqual(first["code_repositories"], [{"url": "https://github.com/lab/mytool", "relation": "own"},
                                                      {"url": "https://github.com/lh3/bwa", "relation": "mentioned"}])
        # the link doi:10.1/has records under another spelling is not sent again, so its relation stays
        self.assertEqual(second["code_repositories"], [{"url": "https://github.com/lh3/bwa", "relation": "mentioned"}])

    def test_the_command_writes_the_report_and_needs_the_archive(self):
        out = io.StringIO()
        args = ["--index", str(self.root / "index"), "--archive", str(self.root), "--out", str(self.root / "out")]
        with mock.patch.dict(backfill.os.environ, clear=True), mock.patch.object(backfill.run, "__defaults__", (FakeWeb(WEB).get, None, print, None, backfill.ask_github)), redirect_stdout(out):
            self.assertEqual(backfill.main(args), 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "doi:10.1/new\town:https://github.com/lab/mytool mentioned:https://github.com/lh3/bwa")
        self.assertEqual(json.loads(lines[-1]), {"added": 2, "mentioned": 2, "not_read": 2, "own": 1, "papers_read": 3,
                                                 "papers_with_new_links": 2, "repositories_found": 2,
                                                 "repositories_not_found": 0})
        self.assertEqual(json.loads((self.root / "out/repo-links.json").read_text())["papers_read"], 3)
        with self.assertRaises(SystemExit), redirect_stderr(io.StringIO()):
            backfill.main(["--index", str(self.root / "index")])

    def test_github_repositories_are_asked_for_through_the_api(self):
        asked = []

        class Answer:
            def __init__(self, body):
                self.body = body

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self.body

        def opener(request, timeout):
            asked.append((request.full_url, request.get_header("Authorization")))
            if request.full_url.endswith("/lh3/bwa"):
                return Answer(json.dumps({"html_url": "https://github.com/lh3/bwa-renamed"}).encode())
            if request.full_url.endswith("/lab/mytool"):
                return Answer(b"{}")
            code = 404 if request.full_url.endswith("/gone/gone") else 403
            raise backfill.urllib.error.HTTPError(request.full_url, code, "no", {}, None)

        # a renamed repository comes back under its new name, a missing one as 404
        self.assertEqual(backfill.ask_github("https://github.com/lh3/bwa", "t", opener)[3], "https://github.com/lh3/bwa-renamed")
        self.assertEqual(backfill.ask_github("https://github.com/lab/mytool", "", opener)[3], "https://github.com/lab/mytool")
        self.assertEqual(backfill.ask_github("https://github.com/gone/gone", "t", opener)[0], 404)
        self.assertEqual(asked[0][1], "Bearer t")
        self.assertIsNone(asked[1][1])
        # a refusal stops the run: carrying on would read every repository as missing
        with self.assertRaises(backfill.Refused):
            backfill.ask_github("https://github.com/any/thing", "t", opener)
        # an allowance that is used up is waited out once, then the question is asked again
        waits, calls = [], []

        def limited(request, timeout):
            calls.append(1)
            if len(calls) == 1:
                raise backfill.urllib.error.HTTPError(request.full_url, 403, "limit", {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "160"}, None)
            return Answer(b"{}")

        self.assertEqual(backfill.ask_github("https://github.com/a/b", "t", limited, waits.append, lambda: 100.0)[0], 200)
        self.assertEqual(waits, [65.0])
        # with a token GitHub goes through the API and any other host through the web
        web = FakeWeb({"https://gitlab.com/a/b": b"ok"})
        get = backfill.once(web.get, "t", lambda url, token: (200, "text/html", b"", url + "?api"))
        self.assertEqual(get("https://github.com/lab/mytool")[3], "https://github.com/lab/mytool?api")
        self.assertEqual(get("https://gitlab.com/a/b")[0], 200)
        self.assertEqual(web.asked, ["https://gitlab.com/a/b"])
        self.assertEqual(get.answers, {True: 2, False: 0})

    def test_a_refusal_stops_the_run_and_is_not_read_as_no_repository(self):
        def refuse(url, token):
            raise backfill.Refused("GitHub answered 403 for " + url)

        with self.assertRaises(backfill.Refused):
            backfill.run(self.root / "index", self.root, self.root / "out", "2026-12-23", FakeWeb(WEB).get, token="t",
                         github=refuse)
        self.assertFalse((self.root / "out/inbox").exists())


if __name__ == "__main__":
    unittest.main()

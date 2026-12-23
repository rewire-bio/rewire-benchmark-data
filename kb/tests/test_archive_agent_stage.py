import argparse
import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kb.archive_agent import agent, browser, llm, sources  # noqa: E402
from kb.tests.archive_fixtures import FakeWeb, article_pdf  # noqa: E402

REC = {"work_id": "doi:10.1234/paper", "doi": "10.1234/paper", "title": "Deep models of gene regulation in cells",
       "aliases": ["doi:10.1234/paper", "doi:10.1101/2024.01.01.000001"]}
PDF = article_pdf("doi: 10.1234/paper")


class Model:
    """A model stand-in: web_search answers from found, ask_json says done, spend is counted."""

    def __init__(self, found=(), available=True, fail=None):
        self.found, self.available, self.fail = list(found), available, fail
        self.spent_usd, self.calls, self.model, self.disabled_reason = 0.0, 0, "fake", None

    def web_search(self, query, max_results=8):
        if self.fail:
            raise self.fail
        self.calls += 1
        return self.found

    def ask_json(self, system, user):
        return {"action": "done"}


def quiet(fn, *a, **kw):
    with redirect_stdout(io.StringIO()):
        return fn(*a, **kw)


class TestNamesPaper(unittest.TestCase):
    def test_own_doi(self):
        self.assertEqual(agent.names_paper(PDF, REC)[:2], (True, None))

    def test_preprint_alias_is_kept_as_preprint(self):
        raw = article_pdf("bioRxiv preprint doi: https://doi.org/10.1101/2024.01.01.000001;")
        self.assertEqual(agent.names_paper(raw, REC)[:2], (True, "preprint"))

    def test_another_doi_is_refused(self):
        ok, _, why = agent.names_paper(article_pdf("doi: 10.1017/s0033583525000034"), REC)
        self.assertFalse(ok)
        self.assertIn("another DOI", why)

    def test_title_without_doi(self):
        self.assertTrue(agent.names_paper(article_pdf("Deep models of gene regulation in cells"), REC)[0])
        self.assertFalse(agent.names_paper(article_pdf("Something else entirely here"), REC)[0])

    def test_short_title_needs_a_doi(self):
        ok, _, why = agent.names_paper(article_pdf("Mass Spectrometry"), {"title": "Mass Spectrometry"})
        self.assertFalse(ok)
        self.assertIn("too short", why)

    def test_research_square_title_from_the_versioned_doi(self):
        from kb.archive_agent import resolve
        web = FakeWeb({"https://api.crossref.org/works/10.21203/rs.3.rs-11/v1": {"message": {"title": ["A preprint"]}}})
        rec = resolve.lookup_ids({"kind": "doi", "value": "10.21203/rs.3.rs-11", "work_id": "doi:10.21203/rs.3.rs-11"},
                                 web.get_json, web.get)
        self.assertEqual(rec["title"], "A preprint")

    def test_versioned_preprint_doi_matches(self):
        rec = {"doi": "10.21203/rs.3.rs-11", "title": "x"}
        ok, role, why = agent.names_paper(article_pdf("DOI: https://doi.org/10.21203/rs.3.rs-11/v1"), rec)
        self.assertTrue(ok, why)

    def test_supplement_pdf_is_refused(self):
        ok, _, why = agent.names_paper(article_pdf("Supplementary Information for doi: 10.1234/paper"), REC)
        self.assertFalse(ok)
        self.assertIn("supplement", why)
        web = FakeWeb({})
        agent.web_copies(REC, Model(["https://media.springernature.com/esm/x/41564_MOESM1_ESM.pdf"]), [], web.get)
        self.assertEqual(web.asked, [])

    def test_unreadable(self):
        self.assertEqual(agent.names_paper(b"%PDF-1.4 broken", REC), (False, None, "unreadable PDF"))


class TestWebCopies(unittest.TestCase):
    def test_finds_the_paper_and_skips_pages(self):
        web = FakeWeb({"https://lab.edu/paper.pdf": PDF})
        log = []
        files = agent.web_copies(REC, Model(["https://lab.edu/index.html", "https://lab.edu/paper.pdf"]), log, web.get)
        self.assertEqual(files[0]["via"], "websearch")
        self.assertEqual(web.asked, ["https://lab.edu/paper.pdf"])

    def test_no_title_or_model_error(self):
        self.assertEqual(agent.web_copies({"doi": "10.1/x"}, Model(), [], None), [])
        log = []
        self.assertEqual(agent.web_copies(REC, Model(fail=llm.SpendCapReached("cap")), log, None), [])
        self.assertEqual(log[0]["tier"], "web")

    def test_refuses_a_pdf_of_another_paper(self):
        web = FakeWeb({"https://lab.edu/review.pdf": article_pdf("doi: 10.9999/review")})
        log = []
        self.assertEqual(agent.web_copies(REC, Model(["https://lab.edu/review.pdf"]), log, web.get), [])
        self.assertFalse(log[0]["ok"])


class TestArchiveOne(unittest.TestCase):
    def run_one(self, files, found=(), resolve=(REC, "id given"), archived=(), browser_factory=None, model=None):
        with mock.patch.object(agent.resolve, "resolve", return_value=resolve), \
             mock.patch.object(agent, "open_sources", return_value=(list(files), [])), \
             mock.patch.object(agent.deepdyve, "lookup", return_value={"url": "https://www.deepdyve.com/lp/x"}):
            web = FakeWeb({"https://lab.edu/paper.pdf": PDF})
            return agent.archive_one("doi:10.1234/paper", llm=model or Model(found), archived=set(archived),
                                     use_browser=browser_factory is not None, paper_cap=0.1,
                                     browser_factory=browser_factory, get=web.get, lookup_closed=True)

    def test_web_copy_when_open_sources_fail(self):
        r = self.run_one([], found=["https://lab.edu/paper.pdf"])
        self.assertEqual(r["status"], "archived")

    def test_closed_paper_gets_deepdyve(self):
        r = self.run_one([])
        self.assertEqual(r["status"], "not_found")
        self.assertIn("DeepDyve", r["reason"])

    def test_skipped_and_unresolved_and_error(self):
        self.assertEqual(self.run_one([], archived=["doi:10.1101/2024.01.01.000001"])["status"], "skipped")
        self.assertEqual(self.run_one([], resolve=(None, "no match"))["status"], "not_found")
        with mock.patch.object(agent.resolve, "resolve", side_effect=RuntimeError("down")):
            r = agent.archive_one("x", llm=Model(), archived=set(), use_browser=False, paper_cap=0.1)
        self.assertEqual(r["status"], "error")

    def test_browser_adds_files_and_survives_errors(self):
        class B:
            def __enter__(self):
                return self

            def __exit__(self, *e):
                return False

        supp = {"raw": b"supp", "role": "supplement", "url": "https://pub/s1.xlsx"}
        with mock.patch.object(agent.browser_tier, "run", return_value=([supp], [{"step": 1}])):
            r = self.run_one([{"raw": PDF, "role": "article-pdf", "via": "pmc-oa", "url": "u"}], browser_factory=B)
        self.assertEqual(sorted(f["role"] for f in r["files"]), ["article-pdf", "supplement"])
        with mock.patch.object(agent.browser_tier, "run", side_effect=RuntimeError("crash")):
            r = self.run_one([{"raw": PDF, "role": "article-pdf", "via": "pmc-oa", "url": "u"}], browser_factory=B)
        self.assertIn("crash", [s for s in r["log"] if s["tier"] == 3][-1]["error"])


class TestOpenSources(unittest.TestCase):
    def test_takes_one_full_text_and_dedupes(self):
        cands = [sources.cand("https://a/x.pdf", "article-pdf", "unpaywall"),
                 sources.cand("https://b/x.pdf", "article-pdf", "openalex"),
                 sources.cand("https://c/s1.xlsx", "supplement", "pmc-oa"),
                 sources.cand("https://c/s1-copy.xlsx", "supplement", "pmc-oa"),
                 sources.cand("https://epmc/supp.zip", "supplement", "europepmc")]
        web = FakeWeb({"https://a/x.pdf": PDF, "https://c/s1.xlsx": b"PK" + b"x" * 30000,
                       "https://c/s1-copy.xlsx": b"PK" + b"x" * 30000})
        with mock.patch.object(agent.sources, "candidates", return_value=cands), \
             mock.patch.object(agent.sources, "biorxiv", return_value=[]):
            files, log = agent.open_sources({"work_id": "doi:10.1234/paper"}, get=web.get)
        self.assertEqual([f["url"] for f in files], ["https://a/x.pdf", "https://c/s1.xlsx"])
        self.assertNotIn("https://b/x.pdf", web.asked)
        self.assertNotIn("https://epmc/supp.zip", web.asked)

    def test_preprint_alias_xml_brings_supplements(self):
        xml = (b"<?xml version='1.0'?><article><front><article-title>Gene models</article-title></front><body>"
               + b"word " * 1600 + b"</body></article>")
        alias = [sources.cand("https://api.biorxiv.org/x.xml", "article-xml", "biorxiv")]
        with mock.patch.object(agent.sources, "candidates", return_value=[]), \
             mock.patch.object(agent.sources, "biorxiv", return_value=alias), \
             mock.patch.object(agent, "_preprint_supplements") as ps:
            web = FakeWeb({"https://api.biorxiv.org/x.xml": xml})
            files, log = agent.open_sources(REC, get=web.get)
        self.assertTrue(ps.called)
        self.assertEqual(log[0]["role"], "alias-xml")


class TestFetchAndStage(unittest.TestCase):
    def args(self, tmp, **kw):
        base = dict(papers=None, out=tmp, works=None, cap_usd=0.1, paper_cap_usd=0.1, limit=0, no_browser=True,
                    requested_by="t", notify_url=None, upload_prefix="t")
        return argparse.Namespace(**(base | kw))

    def test_fetch_writes_uploads_not_found_and_download_list(self):
        results = [
            {"status": "archived", "rec": REC, "resolved_by": "id", "log": [],
             "files": [{"raw": PDF, "role": "article-pdf", "url": "https://a/x.pdf", "via": "t"}]},
            {"status": "not_found", "rec": {"work_id": "doi:10.1234/closed"}, "resolved_by": "id",
             "deepdyve": {"url": "https://www.deepdyve.com/lp/y", "title": "Closed"},
             "log": [{"tier": 2, "url": "https://europepmc.org/render", "status": 403}], "reason": "none"}]
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "papers.txt").write_text("doi:10.1234/paper\n# comment\ndoi:10.1234/closed\n")
            works = Path(tmp, "works.jsonl")
            works.write_text(json.dumps({"work_id": "doi:10.1/old", "files": [{"role": "article-pdf"}]}) + "\n\n")
            with mock.patch.object(agent, "archive_one", side_effect=results), \
                 mock.patch.object(agent, "LLM", return_value=Model(available=False)):
                self.assertEqual(quiet(agent.cmd_fetch, self.args(tmp, papers=str(Path(tmp, "papers.txt")),
                                                                  works=str(works))), 0)
            rows = [json.loads(x) for x in Path(tmp, "results.jsonl").read_text().splitlines()]
            self.assertEqual([r["status"] for r in rows], ["archived", "not_found"])
            self.assertEqual(rows[1]["blocked"], ["https://europepmc.org/render"])
            listing = Path(tmp, "for-you-to-download.md").read_text()
            self.assertIn("DeepDyve: https://www.deepdyve.com/lp/y", listing)
            self.assertTrue(list(Path(tmp, "not-found").glob("*.json")))

    def test_stage_not_found(self):
        with tempfile.TemporaryDirectory() as tmp:
            a = argparse.Namespace(paper="doi:10.1234/closed", out=tmp, works=None, cap_usd=0.1, no_browser=True,
                                   upload=False, upload_id=None, requested_by="t")
            fake = lambda p, **kw: {"status": "not_found", "rec": {"work_id": "doi:10.1234/closed"},
                                    "log": [{"tier": 2, "url": "https://x/blocked.pdf", "status": 403}], "reason": "none"}
            with mock.patch.object(agent, "LLM", return_value=Model()):
                self.assertEqual(quiet(agent.cmd_stage, a, archive=fake), 0)
            m = json.loads(Path(tmp, "manifest.json").read_text())
        self.assertEqual((m["status"], m["blocked"], m["files"]), ("not_found", ["https://x/blocked.pdf"], []))

    def test_upload_dir_sends_upload_json_last(self):
        calls = []
        with tempfile.TemporaryDirectory() as tmp, \
             mock.patch.dict(os.environ, {"R2_BUCKET": "b", "R2_ACCOUNT_ID": "acc"}):
            d = Path(tmp, "inbox", "2026-12-18", "u1")
            d.mkdir(parents=True)
            for name in ("upload.json", "article.pdf", "agent-log.json"):
                (d / name).write_text("x")
            keys = agent.upload_dir(d, Path(tmp), run=lambda cmd, **kw: calls.append(cmd))
        self.assertEqual(keys[-1], "inbox/2026-12-18/u1/upload.json")
        self.assertEqual(calls[0][4], "s3://b/inbox/2026-12-18/u1/agent-log.json")

    def test_main_dispatches(self):
        with mock.patch.object(agent, "cmd_stage", return_value=0) as st:
            self.assertEqual(agent.main(["stage", "--paper", "x", "--out", "o"]), 0)
        self.assertEqual(st.call_args[0][0].paper, "x")


class TestNotifyFailures(unittest.TestCase):
    def test_callback_and_dispatch_failures_count(self):
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp, "results.jsonl")
            res.write_text(json.dumps({"upload": "inbox/d/u/"}) + "\n")
            a = argparse.Namespace(results=str(res), notify_url="https://cb", run_url=None, spend_usd=None,
                                   dispatch="archive-inbox")

            def post(url, payload, headers):
                raise OSError("down")

            with mock.patch.dict(os.environ, {"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "o/r"}):
                self.assertEqual(quiet(agent.cmd_notify, a, post=post), 1)


class TestBrowserDefaults(unittest.TestCase):
    def test_start_url(self):
        self.assertEqual(agent.start_url({"arxiv": "2401.1"}), "https://arxiv.org/abs/2401.1")
        self.assertEqual(agent.start_url({"pmcid": "PMC1"}), "https://pmc.ncbi.nlm.nih.gov/articles/PMC1/")
        self.assertIsNone(agent.start_url({}))
        self.assertTrue(browser.RATE_LIMIT_WAIT_S > 0)


if __name__ == "__main__":
    unittest.main()

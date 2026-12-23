import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kb.archive_agent import agent, repos  # noqa: E402
from kb.archive_agent import eval as ev  # noqa: E402
from kb.tests.archive_fixtures import FakeWeb, make_pdf  # noqa: E402

XML = b"""<article><front><article-title>A tool</article-title></front><body>
<p>We aligned reads with BWA (https://github.com/lh3/bwa).</p>
<sec><title>Code availability</title><p>All scripts are at
<ext-link xlink:href="https://github.com/Lab/MyTool.git">github.com/Lab/MyTool</ext-link>.</p></sec>
<p>See https://github.com/orgs/foo and https://github.com/topics/x.</p></body></article>"""
LIVE = {"https://github.com/lh3/bwa": b"ok", "https://github.com/lab/mytool": b"ok"}


class Model:
    def __init__(self, own=None, fail=False):
        self.own, self.fail, self.available, self.prompts = own or [], fail, True, []

    def ask_json(self, system, user, max_tokens=600):
        self.prompts.append(user)
        if self.fail:
            raise ValueError("bad reply")
        return {"own": self.own}


class TestRepos(unittest.TestCase):
    def test_candidates_from_xml(self):
        text, links = repos.text_of(XML)
        c = repos.candidates(text, links)
        self.assertEqual(set(c), {"https://github.com/lh3/bwa", "https://github.com/lab/mytool"})
        self.assertTrue(c["https://github.com/lab/mytool"]["rule_own"])
        self.assertFalse(c["https://github.com/lh3/bwa"]["rule_own"])

    def test_rule_without_model(self):
        found = repos.find([{"role": "article-xml", "raw": XML}], "A tool", None, FakeWeb(LIVE).get)
        self.assertEqual(found[0], {"url": "https://github.com/lab/mytool", "relation": "own", "by": "rule"})
        self.assertEqual(found[1]["relation"], "mentioned")

    def test_model_decides_and_failure_falls_back(self):
        files = [{"role": "article-xml", "raw": XML}, {"role": "supplement", "raw": b"https://github.com/x/y"}]
        m = Model(own=[1, "9", "x"])
        found = repos.find(files, "A tool", m, FakeWeb(LIVE).get)
        self.assertEqual([r["url"] for r in found if r["relation"] == "own"], ["https://github.com/lh3/bwa"])
        self.assertIn("[2]", m.prompts[0])
        found = repos.find(files, "A tool", Model(fail=True), FakeWeb(LIVE).get)
        self.assertEqual(found[0]["by"], "rule")

    def test_pdf_line_breaks_and_run_on_words(self):
        pdf = make_pdf(["Our code is at https://github.com/uw-ipd/Ro", "seTTAFold2NA and", "",
                        "Thecodeisathttps://github.com/songlab-cal/gpn.Themodelis here.",
                        "Data availability https://gitlab.com/me/", "proj"])
        web = FakeWeb({"https://github.com/uw-ipd/rosettafold2na": b"ok", "https://github.com/songlab-cal/gpn": b"ok",
                       "https://gitlab.com/me/proj": b"ok"})
        found = repos.find([{"role": "article-pdf", "raw": pdf}], "", None, web.get)
        self.assertEqual({r["url"] for r in found}, {"https://github.com/uw-ipd/rosettafold2na",
                                                    "https://github.com/songlab-cal/gpn", "https://gitlab.com/me/proj"})
        self.assertEqual(repos.text_of(b"%PDF-1.4 broken"), ("", []))

    def test_resolves_follows_renames_and_survives_errors(self):
        moved = lambda url, **kw: (200, "text/html", b"", "https://github.com/New/Name")
        self.assertEqual(repos.resolves("https://github.com/old/name", moved), "https://github.com/new/name")
        boom = mock.Mock(side_effect=OSError("down"))
        self.assertIsNone(repos.resolves("https://github.com/a/b", boom))
        self.assertIsNone(repos.normalise("github.com", "a", ".git"))
        self.assertIsNone(repos.normalise("github.com", "a", "issues"))

    def test_a_link_alone_another_spelling_and_a_strict_model_failure(self):
        from kb.archive_agent import check

        found = repos.candidates("No repository is named in the text.", ["https://github.com/only/link", None])
        self.assertEqual(found, {"https://github.com/only/link": {"context": "https://github.com/only/link",
                                                                  "alternatives": [], "rule_own": False}})
        cands = {"https://github.com/lab/my": {"context": "", "alternatives": ["https://github.com/lab/mytool"],
                                               "rule_own": True}}
        self.assertEqual(list(repos.checked(cands, FakeWeb(LIVE).get)), ["https://github.com/lab/mytool"])
        with self.assertRaises(ValueError):
            repos.classify("A tool", cands, Model(fail=True), strict=True)
        live = {"https://github.com/lh3/bwa": {"context": "", "alternatives": ["https://github.com/lh3/bwa2"],
                                               "rule_own": False}}
        self.assertEqual(list(repos.checked(live, FakeWeb(LIVE).get)), ["https://github.com/lh3/bwa"])
        self.assertEqual(check.verdict(b"a,b\n1,2\n", "data"), (True, "data", "other, 8 bytes"))

    def test_merge_keeps_own(self):
        cands = {"https://github.com/a/b": {"rule_own": False, "alternatives": []}}
        c2 = {"https://github.com/A/B": {"rule_own": True, "alternatives": []}}
        get = lambda url, **kw: (200, "text/html", b"", url)
        out = repos.checked({**cands, **c2}, get)
        self.assertTrue(out["https://github.com/a/b"]["rule_own"])


class TestVote(unittest.TestCase):
    def test_majority_of_three_billed_to_the_agent(self):
        from kb.archive_agent.llm import LLM
        answers = {"a": '{"own": [1, 2]}', "b": '{"own": [1]}'}

        def post(payload):
            if payload["model"] not in answers:
                return {"error": "down"}
            return {"choices": [{"message": {"content": answers[payload["model"]]}}], "usage": {"cost": 0.001}}

        llm = LLM(cap_usd=1, model="main", api_key="k", post=post)
        cands = {"https://github.com/x/one": {"rule_own": False, "context": "uses one"},
                 "https://github.com/x/two": {"rule_own": True, "context": "our code: two"}}
        own, how = repos.vote("T", cands, llm, voters=["a", "b", "c"])
        self.assertEqual(own, {"https://github.com/x/one", "https://github.com/x/two"})
        self.assertEqual(how, "vote+rule")
        self.assertAlmostEqual(llm.spent_usd, 0.002)
        self.assertEqual(repos.vote("T", cands, None), ({"https://github.com/x/two"}, "rule"))


class TestAgentRepos(unittest.TestCase):
    def test_code_repositories_logs_and_survives(self):
        log = []
        with mock.patch.object(repos, "find", return_value=[{"url": "u", "relation": "own"}, {"url": "v", "relation": "mentioned"}]):
            self.assertEqual(len(agent.code_repositories([], {"title": "t"}, None, log)), 2)
        self.assertEqual(log[-1], {"tier": "repos", "own": ["u"], "mentioned": 1})
        with mock.patch.object(repos, "find", side_effect=RuntimeError("x")):
            self.assertEqual(agent.code_repositories([], {}, None, log), [])
        self.assertIn("x", log[-1]["error"])

    def test_upload_json_carries_repositories(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = agent.write_upload(Path(tmp), "2026-12-18", "u", {"work_id": "doi:1/x"}, "x", [], [], "me", None, "t",
                                   [{"url": "https://github.com/a/b", "relation": "own", "by": "model"}])
            meta = json.loads((d / "upload.json").read_text())
            self.assertEqual(meta["code_repositories"], [{"url": "https://github.com/a/b", "relation": "own"}])
            d = agent.write_upload(Path(tmp), "2026-12-18", "v", {"work_id": "doi:1/x"}, "x", [], [], "me", None, "t")
            self.assertNotIn("code_repositories", json.loads((d / "upload.json").read_text()))

    def test_stage_skipped_paper_gets_a_repo_only_upload(self):
        rec = {"work_id": "doi:1/x", "title": "X", "aliases": []}
        found = [{"url": "https://github.com/a/b", "relation": "own", "by": "model"}]
        with tempfile.TemporaryDirectory() as tmp, mock.patch.object(agent, "sources_for", return_value=([], [])), \
                mock.patch.object(agent, "code_repositories", return_value=found):
            a = Namespace(paper="doi:1/x", out=tmp, works=None, cap_usd=0.1, no_browser=True, upload=False, upload_id="s",
                          requested_by="pipeline")
            agent.cmd_stage(a, archive=lambda *x, **k: {"status": "skipped", "rec": rec})
            m = json.loads(Path(tmp, "manifest.json").read_text())
            self.assertEqual(m["code_repositories"], found)
            self.assertEqual(m["files"], [])
            self.assertTrue(m["upload"].endswith("/s/"))


class TestRoleCheck(unittest.TestCase):
    def test_mislabelled_supplement_is_reported(self):
        works = [{"work_id": "w", "files": [{"sha256": "a", "role": "supplement"}, {"sha256": "b", "role": "other"}]}]
        ref = {"w": {"supplements": [{"name": "s1.zip", "sha256": "a"}, {"name": "s2.zip", "sha256": "b"},
                                     {"name": "s3.zip", "sha256": "c"}]}}
        out = ev.role_check(works, ref)
        self.assertEqual((out["supplements_in_index"], out["labelled_as_supplement"]), (2, 0.5))
        self.assertEqual(out["mislabelled"], [{"work_id": "w", "name": "s2.zip", "role": "other"}])
        self.assertIsNone(ev.role_check([], ref)["labelled_as_supplement"])

    def test_full_text_and_landing_pages(self):
        works = [{"work_id": "p", "files": [{"sha256": "x", "role": "landing-page"}]},
                 {"work_id": "q", "roles": ["article-pdf", "landing-page"], "files": 2}]
        out = ev.role_check(works, {}, [{"work_id": "p"}, {"work_id": "q"}, {"work_id": "r"}])
        self.assertEqual(out["eval_papers_without_full_text"], ["p"])
        self.assertEqual(out["landing_page_only"], ["p"])
        with tempfile.TemporaryDirectory() as tmp, mock.patch("sys.stdout"), mock.patch("sys.stderr"):
            Path(tmp, "w.jsonl").write_text("".join(json.dumps(w) + "\n" for w in works))
            with mock.patch.object(ev, "load", side_effect=lambda p: [json.loads(x) for x in Path(p).read_text().splitlines()]
                                   if str(p).startswith(tmp) else [{"work_id": "p"}]):
                self.assertEqual(ev.main(["roles", "--works", str(Path(tmp, "w.jsonl"))]), 1)

    def test_roles_command(self):
        with mock.patch.object(ev, "index_works", return_value=[]), mock.patch("sys.stdout"):
            self.assertEqual(ev.main(["roles"]), 0)
        self.assertTrue(ev.index_works(Path(__file__).resolve().parents[2]))


class TestEvalRepos(unittest.TestCase):
    def test_repo_score_and_metrics(self):
        self.assertEqual(ev.repo_score(None, []), {})
        s = ev.repo_score({"own": ["a", "b"]}, [{"url": "a", "relation": "own"}, {"url": "c", "relation": "own"},
                                                {"url": "b", "relation": "mentioned"}])
        self.assertEqual((s["repo_own_gold"], s["repo_own_agent"], s["repo_own_found"]), (2, 2, 1))
        self.assertEqual((s["repo_missed"], s["repo_extra"]), (["b"], ["c"]))


if __name__ == "__main__":
    unittest.main()

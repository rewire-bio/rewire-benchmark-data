"""Edges of the archive agent's open sources and commands: an API that fails or lists nothing, the
browser-only switch, and the shared browser being closed however a command ends."""

import argparse
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kb.archive_agent import agent, sources  # noqa: E402
from kb.tests.test_archive_agent_stage import Model, quiet  # noqa: E402

XML = (
    "<?xml version='1.0'?><article><front><article-title>Gene models</article-title></front><body>"
    + "word " * 1600
    + "</body>"
).encode()
SUPPLEMENT = b'<supplementary-material hwp:id="DC1"><media xlink:href="s/f.xlsx" hwp:id="media-1"/></supplementary-material></article>'
JATS = "https://www.biorxiv.org/content/early/2026/01/30/2026.01.27.1.source.xml"


class Factory:
    closed = 0

    def close(self):
        self.closed += 1


class OpenSources(unittest.TestCase):
    def test_locations_with_a_pdf_become_candidates(self):
        def get_json(url):
            if "unpaywall" in url:
                return {
                    "oa_locations": [
                        {
                            "host_type": "repository",
                            "version": "acceptedVersion",
                            "url_for_pdf": "https://r/a.pdf",
                            "license": "cc-by",
                        },
                        {"host_type": "publisher"},
                    ]
                }
            if "openalex" in url:
                return {
                    "locations": [{"pdf_url": "https://o/b.pdf", "source": {"display_name": "Repo"}}, {"pdf_url": None}]
                }
            return None

        rec = {"doi": "10.1234/x"}
        with mock.patch.dict(os.environ, {"UNPAYWALL_EMAIL": "reader@example.org"}):
            found = sources.unpaywall(rec, get_json=get_json)
        self.assertEqual(
            [(c["url"], c["licence"], c["licence_evidence"]) for c in found],
            [("https://r/a.pdf", "cc-by", "Unpaywall repository location, version acceptedVersion")],
        )
        with mock.patch.dict(os.environ, {"UNPAYWALL_EMAIL": ""}):
            self.assertEqual(sources.unpaywall(rec, get_json=get_json), [])
        self.assertEqual(
            [(c["url"], c["licence_evidence"]) for c in sources.openalex(rec, get_json=get_json)],
            [("https://o/b.pdf", "OpenAlex location Repo")],
        )
        self.assertEqual(sources.openalex({}, get_json=get_json), [])
        self.assertEqual(
            sources.biorxiv({"doi": "10.1101/2026.01.27.1"}, get_json=get_json), [], "neither server lists the preprint"
        )

    def test_one_failing_api_does_not_stop_the_others(self):
        def get_json(url):
            if "europepmc" in url:
                raise OSError("down")
            return None

        found = quiet(
            sources.candidates,
            {"doi": "10.1234/x", "arxiv": "2601.00001", "work_id": "arxiv:2601.00001"},
            get_json=get_json,
        )
        self.assertEqual([c["via"] for c in found], ["arxiv"])

    def test_a_preprint_brings_its_supplements_once(self):
        def get_json(url):
            return (
                {"collection": [{"version": "1", "jatsxml": JATS}]}
                if "details/biorxiv/10.1101/2026.01.27.1" in url
                else None
            )

        fetched = []

        def get(url, **kw):
            fetched.append(url)
            if url == JATS:
                return 200, "text/xml", XML + SUPPLEMENT, url
            if "DC1/embed/media-1.xlsx" in url:
                return 200, "application/zip", b"PK\x03\x04" + b"z" * 2000, url
            return 404, None, b"", url

        rec = {"work_id": "doi:10.1101/2026.01.27.1", "doi": "10.1101/2026.01.27.1"}
        files, _ = agent.open_sources(rec, get=get, get_json=get_json)
        self.assertEqual([f["role"] for f in files], ["article-xml", "supplement"])
        self.assertEqual(fetched.count(JATS), 1, "the paper's own DOI is not fetched again as its alias")
        with mock.patch.object(agent, "open_sources", return_value=([], [])) as opened:
            self.assertEqual(agent.sources_for(rec), ([], []))
        opened.assert_called_once_with(rec)


class Commands(unittest.TestCase):
    def test_browser_only_skips_the_open_sources(self):
        rec = {"work_id": "doi:10.1234/x", "doi": "10.1234/x", "title": "A paper"}
        with (
            mock.patch.object(agent.resolve, "resolve", return_value=(rec, "id")),
            mock.patch.object(agent, "open_sources") as opened,
            mock.patch.dict(os.environ, {"ARCHIVE_AGENT_BROWSER_ONLY": "1"}),
        ):
            result = agent.archive_one(
                "doi:10.1234/x", llm=Model(available=False), archived=set(), use_browser=False, paper_cap=0.1
            )
        opened.assert_not_called()
        self.assertEqual(result["status"], "not_found")

    def test_the_shared_browser_is_closed_and_a_model_that_stopped_is_reported(self):
        factory = Factory()
        model = Model(available=False)
        model.disabled_reason = "no credit"
        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.object(agent.browser_tier, "SharedBrowser", return_value=factory),
            mock.patch.object(agent, "LLM", return_value=model),
        ):
            Path(tmp, "papers.txt").write_text("doi:10.1234/x\n")
            fetch = argparse.Namespace(
                papers=str(Path(tmp, "papers.txt")),
                out=tmp,
                works=None,
                cap_usd=0.1,
                paper_cap_usd=0.1,
                limit=0,
                no_browser=False,
                requested_by="t",
                notify_url=None,
                upload_prefix="t",
            )
            with mock.patch.object(agent, "archive_one", return_value={"status": "not_found", "reason": "none"}):
                out = quiet(agent.cmd_fetch, fetch)
            stage = argparse.Namespace(
                paper="doi:10.1234/x",
                out=tmp,
                works=None,
                cap_usd=0.1,
                no_browser=False,
                upload=False,
                upload_id=None,
                requested_by="t",
            )
            with self.assertRaises(RuntimeError):
                quiet(agent.cmd_stage, stage, archive=mock.Mock(side_effect=RuntimeError("stopped")))
        self.assertEqual(out, 0)
        self.assertEqual(factory.closed, 2)

    def test_a_callback_is_posted_as_json(self):
        class Response:
            status = 204

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(agent.urllib.request, "urlopen", return_value=Response()) as opened:
            self.assertEqual(agent.post_json("https://cb.example/hook", {"a": 1}, {"Authorization": "Bearer t"}), 204)
        request = opened.call_args[0][0]
        self.assertEqual(
            (request.full_url, request.get_method(), json.loads(request.data)),
            ("https://cb.example/hook", "POST", {"a": 1}),
        )
        self.assertEqual(request.get_header("Content-type"), "application/json")


if __name__ == "__main__":
    unittest.main()

"""kb/archive_agent/net.py and deepdyve.py without a network: pacing, retries, dead hosts, the
answer cache and DeepDyve's request budget."""

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from duplicates import read_drafts

from kb.archive_agent import deepdyve, net


class Response:
    def __init__(self, body: bytes, status: int = 200, url: str = "https://final.example/x"):
        self.body, self.status, self.url = body, status, url
        self.headers = {"Content-Type": "text/plain"}

    def read(self, n: int = -1) -> bytes:
        return self.body

    def geturl(self) -> str:
        return self.url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def http_error(code: int, headers: dict | None = None) -> urllib.error.HTTPError:
    return urllib.error.HTTPError("https://x", code, "error", headers or {}, io.BytesIO(b""))


class Net(unittest.TestCase):
    def setUp(self):
        net._last.clear()
        net._dead.clear()
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("ARCHIVE_AGENT_HTTP_CACHE", None)
        self.slept = []
        sleep = mock.patch.object(net.time, "sleep", self.slept.append)
        sleep.start()
        self.addCleanup(sleep.stop)

    def urlopen(self, *answers):
        queue = list(answers)

        def fake(req, timeout):
            self.requests.append(req)
            answer = queue.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer

        self.requests = []
        patch = mock.patch.object(net.urllib.request, "urlopen", fake)
        patch.start()
        self.addCleanup(patch.stop)

    def test_a_fetch_returns_status_type_body_and_final_address(self):
        self.urlopen(Response(b"hello"))
        out = net.get("https://a.example/x", accept="text/html", headers={"X-Extra": "1"}, delay=0)
        self.assertEqual(out, (200, "text/plain", b"hello", "https://final.example/x"))
        sent = self.requests[0]
        self.assertEqual(sent.get_header("Accept"), "text/html")
        self.assertEqual(sent.get_header("X-extra"), "1")
        self.assertIn("rewire-archive-agent", sent.get_header("User-agent"))

    def test_requests_to_one_host_are_spaced(self):
        self.urlopen(Response(b"1"), Response(b"2"))
        net.get("https://a.example/1", delay=30)
        net.get("https://a.example/2", delay=30)
        self.assertEqual(len(self.slept), 1)
        self.assertGreater(self.slept[0], 25)

    def test_a_busy_server_is_tried_again_and_a_missing_page_is_not(self):
        self.urlopen(http_error(503), http_error(429), Response(b"ok"))
        self.assertEqual(net.get("https://a.example/x", delay=0)[0], 200)
        self.assertEqual(self.slept, [5, 10])
        self.urlopen(http_error(404))
        self.assertEqual(net.get("https://a.example/y", delay=0), (404, None, b"", "https://a.example/y"))
        self.urlopen(http_error(503), http_error(503))
        self.assertEqual(net.get("https://a.example/z", delay=0, retries=1)[0], 503)

    def test_a_host_that_fails_three_times_is_skipped_unless_it_is_an_open_api(self):
        self.urlopen(*[OSError("timed out")] * 3)
        for _ in range(3):
            self.assertEqual(net.get("https://dead.example/x", delay=0), (None, None, b"", "https://dead.example/x"))
        self.assertEqual(net.get("https://dead.example/x", delay=0)[0], None)
        self.assertEqual(len(self.requests), 3)
        net._dead["api.crossref.org"] = 9
        self.urlopen(Response(b"{}"))
        self.assertEqual(net.get("https://api.crossref.org/works", delay=0)[0], 200)

    def test_lasting_answers_are_kept_and_replayed_and_outages_are_not(self):
        with tempfile.TemporaryDirectory() as tmp:
            os.environ["ARCHIVE_AGENT_HTTP_CACHE"] = os.path.join(tmp, "cache")
            self.urlopen(Response(b"hello"), http_error(404), http_error(500), Response(b"later"))
            first = net.get("https://a.example/x", delay=0)
            self.assertEqual(net.get("https://a.example/x", delay=0), first)
            self.assertEqual(net.get("https://a.example/gone", delay=0)[0], 404)
            self.assertEqual(net.get("https://a.example/gone", delay=0)[0], 404)
            self.assertEqual(net.get("https://a.example/down", delay=0, retries=0)[0], 500)
            self.assertEqual(net.get("https://a.example/down", delay=0, retries=0)[2], b"later")
            self.assertEqual(len(self.requests), 4)
            self.assertEqual(len(os.listdir(os.path.join(tmp, "cache"))), 3)

    def test_json_is_returned_only_from_a_good_answer(self):
        self.urlopen(Response(b'{"a": 1}'), Response(b"not json"), http_error(404), Response(b""))
        self.assertEqual(net.get_json("https://a.example/1", delay=0), {"a": 1})
        self.assertIsNone(net.get_json("https://a.example/2", delay=0))
        self.assertIsNone(net.get_json("https://a.example/3", delay=0))
        self.assertIsNone(net.get_json("https://a.example/4", delay=0))


class DeepDyve(unittest.TestCase):
    def setUp(self):
        deepdyve._state.update(last=0.0, calls=0)
        env = mock.patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop("DEEPDYVE_API_KEY", None)
        self.slept = []

    def opener(self, *answers):
        queue = list(answers)
        self.requests = []

        def fake(req, timeout):
            self.requests.append(req)
            answer = queue.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return Response(json.dumps(answer).encode())

        return fake

    def lookup(self, doi, *answers, key="k"):
        return deepdyve.lookup(doi, key, self.opener(*answers), self.slept.append)

    def test_the_document_with_exactly_this_doi_is_returned(self):
        found = self.lookup(
            "10.1/ABC",
            {"results": [{"doi": "10.1/other"}, {"doi": "10.1/abc", "dd_doc_id": "d1", "url": "u", "extra": 1}]},
        )
        self.assertEqual(
            found, {"dd_doc_id": "d1", "url": "u", "access": None, "title": None, "journal": None, "date": None}
        )
        self.assertEqual(self.requests[0].get_header("X-api-key"), "k")
        self.assertIn("q=10.1%2FABC", self.requests[0].full_url)
        self.assertIsNone(self.lookup("10.1/abc", {"results": [{"doi": "10.1/other"}]}))
        self.assertIsNone(self.lookup("10.1/abc", {}))

    def test_nothing_is_asked_without_a_doi_or_a_key(self):
        self.assertIsNone(deepdyve.lookup(None, "k", self.opener(), self.slept.append))
        self.assertIsNone(deepdyve.lookup("10.1/abc", None, self.opener(), self.slept.append))
        self.assertEqual(self.requests, [])
        os.environ["DEEPDYVE_API_KEY"] = "from-env"
        self.assertIsNone(deepdyve.lookup("10.1/abc", None, self.opener({"results": []}), self.slept.append))
        self.assertEqual(self.requests[0].get_header("X-api-key"), "from-env")

    def test_calls_are_spaced_and_a_429_waits_as_long_as_it_says(self):
        self.lookup("10.1/abc", {"results": []})
        self.lookup(
            "10.1/abc", http_error(429, {"Retry-After": "7"}), http_error(429), {"results": [{"doi": "10.1/abc"}]}
        )
        waits = [round(s) for s in self.slept]
        self.assertEqual(waits[0], 1)
        self.assertIn(7, waits)
        self.assertIn(60, waits)
        self.assertEqual(len(self.requests), 3)

    def test_it_gives_up_after_three_429s_on_another_error_or_at_the_daily_budget(self):
        self.assertIsNone(self.lookup("10.1/abc", *[http_error(429)] * 3))
        self.assertIsNone(self.lookup("10.1/abc", http_error(500)))
        self.assertIsNone(self.lookup("10.1/abc", OSError("no network")))
        deepdyve._state["calls"] = deepdyve.DAILY_BUDGET
        self.assertIsNone(self.lookup("10.1/abc"))
        self.assertEqual(self.requests, [])


class ReadDrafts(unittest.TestCase):
    def test_drafts_come_inline_from_a_file_or_from_standard_input(self):
        self.assertEqual(read_drafts('{"id": "a"}'), [{"id": "a"}])
        self.assertEqual(read_drafts(' [{"id": "a"}, {"id": "b"}]'), [{"id": "a"}, {"id": "b"}])
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "drafts.jsonl"
            path.write_text('{"id": "a"}\n\n{"id": "b"}\n')
            self.assertEqual(read_drafts(str(path)), [{"id": "a"}, {"id": "b"}])
        with mock.patch.object(sys, "stdin", io.StringIO('{"id": "c"}')):
            self.assertEqual(read_drafts("-"), [{"id": "c"}])


if __name__ == "__main__":
    unittest.main()

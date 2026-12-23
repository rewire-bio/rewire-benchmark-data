"""The browsing loop's remaining actions, and the Chromium wrapper against a stand-in for Playwright."""

import sys
import types
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from kb.archive_agent import browser  # noqa: E402
from kb.archive_agent.llm import ModelUnavailable  # noqa: E402
from test_archive_agent import XML_ARTICLE, FakeBrowser, FakeLLM  # noqa: E402

ARTICLE_HTML = "<html><body><article>" + "word " * 1600 + "</article></body></html>"
PAGE = {
    "url": "https://doi.org/x",
    "status": 200,
    "title": "x",
    "text": "x",
    "html": ARTICLE_HTML,
    "links": [{"text": "XML", "href": "https://pub/x.xml"}],
}


class LoopActions(unittest.TestCase):
    def run_loop(self, replies, files=None):
        fb = FakeBrowser({"https://doi.org/x": PAGE}, files or {"https://pub/x.xml": XML_ARTICLE})
        model = FakeLLM(replies) if isinstance(replies, list) else replies
        return browser.run({"work_id": "doi:x"}, "https://doi.org/x", set(), model, fb, sleep=lambda s: None)

    def test_a_page_is_saved_a_file_is_taken_once_and_a_bad_reply_is_logged(self):
        replies = [
            {"action": "save_page", "why": "the text is on the page"},
            {"action": "download", "link": 0, "role": "article-xml"},
            {"action": "download", "link": 0},
            {"action": "dance"},
            {"action": "follow", "link": 7},
            {"action": "done"},
        ]
        files, log = self.run_loop(replies)
        self.assertEqual([f["role"] for f in files], ["article-html", "article-xml"])
        steps = {entry["step"]: entry for entry in log if entry.get("step")}
        self.assertTrue(steps[1]["ok"])
        self.assertEqual(steps[3]["error"], "already downloaded")
        self.assertEqual(steps[4]["error"], "unknown action or link")
        self.assertEqual(steps[5]["error"], "unknown action or link")
        self.assertEqual((log[-1]["action"], log[-1]["why"]), ("stop", "3 steps in a row changed nothing"))

    def test_the_loop_stops_when_the_model_cannot_be_reached(self):
        class Down(FakeLLM):
            def ask_json(self, system, user):
                raise ModelUnavailable("no key")

        files, log = self.run_loop(Down([]))
        self.assertEqual((files, log[-1]["action"], log[-1]["why"]), ([], "stop", "no key"))


def fake_playwright(opened: list, fail_on: str = "broken"):
    """A stand-in for playwright.sync_api that records what the wrapper asks of it."""

    class Page:
        url = "https://site/final"

        def goto(self, url, timeout, wait_until):
            opened.append(("goto", url))
            if fail_on in url:
                raise RuntimeError("Download is starting")
            return None if "nostatus" in url else types.SimpleNamespace(status=200)

        def wait_for_timeout(self, ms):
            pass

        def eval_on_selector_all(self, selector, script):
            return [{"text": "PDF", "href": "https://site/x.pdf"}]

        def title(self):
            return "Title"

        def query_selector(self, selector):
            return None if "nobody" in opened[-1][1] else object()

        def inner_text(self, selector):
            return "body text"

        def content(self):
            return "<html></html>"

    class Request:
        def get(self, url, timeout):
            if fail_on in url:
                raise RuntimeError("net down")
            return types.SimpleNamespace(status=200, headers={"content-type": "application/pdf"}, body=lambda: b"%PDF")

    class Context:
        request = Request()

        def new_page(self):
            return Page()

        def close(self):
            opened.append(("context closed", ""))

    class Chromium:
        def launch(self, executable_path):
            opened.append(("launch", executable_path))
            return types.SimpleNamespace(
                new_context=lambda accept_downloads, locale: Context(), close=lambda: opened.append(("closed", ""))
            )

    started = types.SimpleNamespace(chromium=Chromium(), stop=lambda: opened.append(("stopped", "")))
    module = types.ModuleType("playwright.sync_api")
    module.sync_playwright = lambda: types.SimpleNamespace(start=lambda: started)
    return {"playwright": types.ModuleType("playwright"), "playwright.sync_api": module}


class ChromiumWrapper(unittest.TestCase):
    def test_pages_and_files_are_read_through_one_browser(self):
        opened = []
        with (
            mock.patch.dict(sys.modules, fake_playwright(opened)),
            mock.patch.dict(browser.os.environ, {"ARCHIVE_AGENT_CHROMIUM": "/opt/chromium"}),
        ):
            with browser.PlaywrightBrowser(timeout_ms=10) as b:
                page = b.open("https://site/article")
                self.assertEqual(
                    (page["url"], page["status"], page["title"], page["text"]),
                    ("https://site/final", 200, "Title", "body text"),
                )
                self.assertEqual(page["links"], [{"text": "PDF", "href": "https://site/x.pdf"}])
                self.assertEqual(
                    (b.open("https://site/nostatus")["status"], b.open("https://site/nobody")["text"]), (None, "")
                )
                as_file = b.open("https://site/broken.pdf")
                self.assertIn("try downloading it", as_file["text"])
                self.assertEqual(as_file["links"], [{"text": "this file", "href": "https://site/broken.pdf"}])
                self.assertEqual(b.fetch("https://site/x.pdf"), (200, "application/pdf", b"%PDF"))
                self.assertEqual(b.fetch("https://site/broken.pdf"), (None, None, b""))
                b.new_paper()
        self.assertEqual(opened[0], ("launch", "/opt/chromium"))
        self.assertEqual([name for name, _ in opened[-3:]], ["context closed", "closed", "stopped"])

    def test_a_shared_browser_starts_once_and_gives_each_paper_a_new_context(self):
        opened = []
        with mock.patch.dict(sys.modules, fake_playwright(opened)):
            shared = browser.SharedBrowser()
            with shared() as first:
                pass
            with shared() as second:
                pass
            self.assertIs(first, second)
            shared.close()
            shared.close()
        self.assertEqual([name for name, _ in opened], ["launch", "context closed", "closed", "stopped"])


if __name__ == "__main__":
    unittest.main()

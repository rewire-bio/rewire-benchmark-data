"""The read API as a knowledge base a curation step can ask: over a root here, or over HTTP."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from kb.pipeline import api
from kb.pipeline.agent import knowledge
from kb.pipeline.serve import Derived, NotServed

from .test_serve import OTHER, PAPER, root  # noqa: F401 (root is a fixture)


def test_a_root_on_this_machine_is_asked_through_the_api_operations(root: Path) -> None:  # noqa: F811
    held = knowledge.opened(str(root))
    assert held.source == str(root) and {"corpus_name", "rows", "search"} <= {d["name"] for d in held.described}
    assert "source_find" not in {d["name"] for d in held.described}  # the text of archived files is not offered
    assert held.call("papers", {"limit": 1})["papers"][0]["work_id"] in (PAPER, OTHER)
    with pytest.raises(NotServed, match="started without the bucket index"):
        held.call("archive_overview", {})


def test_a_server_is_asked_over_http_with_the_same_operations(root: Path) -> None:  # noqa: F811
    here = knowledge.local(root)
    found = api.operations(Derived(root, text=False), api.Archive(None))
    asked: list[str] = []

    def get(url: str) -> bytes:
        asked.append(url)
        path, _, query = url.removeprefix("https://kb.test").partition("?")
        if path == "/api":
            return json.dumps({"operations": api.described(found)}).encode()
        given = dict(pair.split("=") for pair in query.split("&") if pair)
        return json.dumps(api.answer(found, path.removeprefix("/api/"), given)[1]).encode()

    there = knowledge.remote("https://kb.test/", get)
    assert there.source == "https://kb.test" and there.described == here.described
    assert there.call("papers", {"limit": 1, "query": ""}) == here.call("papers", {"limit": 1})
    assert asked[-1] == "https://kb.test/api/papers?limit=1&query="
    there.call("corpus_names", {"proper": True})
    assert asked[-1].endswith("corpus_names?proper=true")


def test_an_address_is_a_server_and_anything_else_a_root(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    class Reply:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self) -> bytes:
            return b'{"operations": []}'

    opened: list = []
    monkeypatch.setattr(knowledge.urllib.request, "urlopen", lambda url, timeout: opened.append(url) or Reply())
    assert knowledge.opened("http://localhost:8000").described == [] and opened == ["http://localhost:8000/api"]
    assert knowledge.opened(str(tmp_path), tmp_path).source == str(tmp_path)

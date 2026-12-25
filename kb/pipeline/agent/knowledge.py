"""The read API as a knowledge base a curation step may ask while it works.

`kb.pipeline.api.operations` is the API. A knowledge base is those operations over a root on this
machine (`local`) or over HTTP from a server that offers them under /api (`remote`); either way a
step calls an operation by its name with its parameters, so what curation can ask here is what
anyone can ask the server.
"""

from __future__ import annotations

import json
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

Call = Callable[[str, dict[str, Any]], dict[str, Any]]


@dataclass
class Knowledge:
    source: str  # the root or the address, as given
    described: list[dict[str, Any]]  # api.described: name, description, parameters
    call: Call


def local(root: Path, index: Path | None = None) -> Knowledge:
    """The API over a root on this machine, without the text of archived files."""
    from kb.pipeline import api
    from kb.pipeline.serve import Derived

    found = api.operations(Derived(root, text=False), api.Archive(index))
    return Knowledge(str(root), api.described(found), lambda name, args: found[name](**args))


def remote(address: str, get: Callable[[str], bytes] | None = None) -> Knowledge:
    """The API of a server at `address` (its /api lists the operations)."""
    base = address.rstrip("/")

    def fetched(url: str) -> bytes:
        with urllib.request.urlopen(url, timeout=30) as reply:
            return reply.read()

    get = get or fetched

    def call(name: str, args: dict[str, Any]) -> dict[str, Any]:
        given = {k: str(v).lower() if isinstance(v, bool) else str(v) for k, v in args.items()}
        return json.loads(get(f"{base}/api/{name}?{urllib.parse.urlencode(given)}"))

    return Knowledge(base, json.loads(get(f"{base}/api"))["operations"], call)


def opened(source: str, index: Path | None = None) -> Knowledge:
    """A knowledge base from what a command line gave: an http address or a root folder."""
    return remote(source) if source.startswith(("http://", "https://")) else local(Path(source), index)

"""Every byte the archival agent reads comes through a Web, so a run can be recorded and replayed.

- `Web(live=net.get)`: fetches live (kb/archive_agent/net.py: per-host pacing, retries, browser headers).
- `Web(live=..., tape=dir)`: fetches live and keeps each lasting answer on tape (record).
- `Web(live=None, tape=dir)`: answers only from tape (replay); a URL not on tape answers status None
  with the note "not recorded", so an offline eval run never touches the network.

A tape is a folder with one JSON file per request, named by the sha256 of the accept header and URL.
Rate limits and outages are never kept, so a replayed run does not inherit a bad day.
"""

from __future__ import annotations

import base64
import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

Fetch = Callable[..., tuple[int | None, str | None, bytes, str]]
LASTING = range(200, 300)
GONE = (404, 410)


@dataclass
class Response:
    status: int | None
    type: str | None
    body: bytes
    url: str  # after redirects
    note: str = ""

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300 and bool(self.body)


@dataclass
class Web:
    live: Fetch | None = None
    tape: Path | None = None
    log: list[dict[str, Any]] = field(default_factory=list)

    def _path(self, url: str, accept: str) -> Path | None:
        if self.tape is None:
            return None
        return self.tape / (hashlib.sha256(f"{accept} {url}".encode()).hexdigest() + ".json")

    def get(self, url: str, accept: str = "*/*") -> Response:
        path = self._path(url, accept)
        if path is not None and path.exists():
            c = json.loads(path.read_text())
            out = Response(c["status"], c["type"], base64.b64decode(c["body"]), c["final"], "replayed")
        elif self.live is None:
            out = Response(None, None, b"", url, "not recorded")
        else:
            status, ctype, body, final = self.live(url, accept=accept)
            out = Response(status, ctype, body, final)
            if path is not None and status is not None and (status in LASTING or status in GONE):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(
                    json.dumps(
                        {
                            "url": url,
                            "accept": accept,
                            "status": status,
                            "type": ctype,
                            "final": final,
                            "body": base64.b64encode(body).decode(),
                        }
                    )
                )
        self.log.append({"url": url, "status": out.status, "bytes": len(out.body), "note": out.note})
        return out

    def get_json(self, url: str, **_: Any) -> Any:
        r = self.get(url, accept="application/json")
        if not r.ok:
            return None
        try:
            return json.loads(r.body)
        except ValueError:
            return None

    def legacy_get(self, url: str, **kw: Any) -> tuple[int | None, str | None, bytes, str]:
        """The (status, type, body, final url) shape kb/archive_agent's modules expect."""
        r = self.get(url, accept=kw.get("accept", "*/*"))
        return r.status, r.type, r.body, r.url


def live_fetch() -> Fetch:  # pragma: no cover - the network
    from kb.archive_agent import net

    return net.get

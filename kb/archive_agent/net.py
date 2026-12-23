"""Downloads with per-host pacing, retries and a browser-like client.

A model never fetches anything: this module does, so a model's own refusals never matter.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

USER_AGENT = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0 Safari/537.36 rewire-archive-agent/1.0")
HOST_DELAY_S = 2.5
MAX_BYTES = 200 * 1024 * 1024

_last: dict[str, float] = {}
_dead: dict[str, int] = {}  # host -> connection failures this run; a host that fails 3 times is skipped
DEAD_AFTER = 3
# The open APIs every paper goes through: a slow answer from one of them is not a dead host.
NEVER_DEAD = {"www.ebi.ac.uk", "europepmc.org", "api.crossref.org", "api.openalex.org", "api.biorxiv.org",
              "export.arxiv.org", "arxiv.org", "api.unpaywall.org", "zenodo.org",
              "pmc-oa-opendata.s3.amazonaws.com"}
_lock = threading.Lock()


def _pace(url: str, delay: float) -> None:
    host = urllib.parse.urlsplit(url).netloc
    with _lock:
        wait = _last.get(host, 0) + delay - time.monotonic()
        _last[host] = max(time.monotonic(), _last.get(host, 0) + delay)
    if wait > 0:
        time.sleep(wait)


def _cache_path(url: str, accept: str) -> str | None:
    """ARCHIVE_AGENT_HTTP_CACHE names a folder that keeps every answer, for fast local eval reruns."""
    d = os.environ.get("ARCHIVE_AGENT_HTTP_CACHE")
    return os.path.join(d, hashlib.sha256(f"{accept} {url}".encode()).hexdigest() + ".json") if d else None


def get(url: str, *, accept: str = "*/*", timeout: int = 30, retries: int = 2,
        delay: float = HOST_DELAY_S, headers: dict | None = None) -> tuple[int | None, str | None, bytes, str]:
    """(status, content type, body, final url). Never raises: a failed fetch is (code or None, None, b'', url)."""
    path = _cache_path(url, accept)
    if path and os.path.exists(path):
        with open(path) as fh:
            c = json.load(fh)
        return c["status"], c["type"], base64.b64decode(c["body"]), c["final"]
    out = _get(url, accept=accept, timeout=timeout, retries=retries, delay=delay, headers=headers)
    # Only lasting answers are kept: an outage or rate limit must not be replayed on the next run.
    if path and out[0] is not None and (200 <= out[0] < 300 or out[0] in (404, 410)):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path + ".tmp", "w") as fh:
            json.dump({"url": url, "status": out[0], "type": out[1], "final": out[3],
                       "body": base64.b64encode(out[2]).decode()}, fh)
        os.replace(path + ".tmp", path)
    return out


def _get(url: str, *, accept: str, timeout: int, retries: int, delay: float,
         headers: dict | None) -> tuple[int | None, str | None, bytes, str]:
    host = urllib.parse.urlsplit(url).netloc
    if host not in NEVER_DEAD and _dead.get(host, 0) >= DEAD_AFTER:
        return None, None, b"", url
    hdrs = {"User-Agent": USER_AGENT, "Accept": accept, "Accept-Language": "en"}
    hdrs.update(headers or {})
    for attempt in range(retries + 1):
        _pace(url, delay)
        req = urllib.request.Request(url, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                body = resp.read(MAX_BYTES + 1)[:MAX_BYTES]
                _dead.pop(host, None)
                return resp.status, resp.headers.get("Content-Type"), body, resp.geturl()
        except urllib.error.HTTPError as exc:
            if exc.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(5 * (attempt + 1))
                continue
            return exc.code, None, b"", url
        except Exception:
            # A connection that fails or times out is not retried: on a dead or blocking host a
            # retry only multiplies the wait. Its count marks the host dead for the rest of the run.
            with _lock:
                _dead[host] = _dead.get(host, 0) + 1
            return None, None, b"", url
    return None, None, b"", url  # pragma: no cover


def get_json(url: str, **kw) -> dict | list | None:
    status, _, body, _ = get(url, accept="application/json", **kw)
    if status != 200 or not body:
        return None
    try:
        return json.loads(body)
    except ValueError:
        return None

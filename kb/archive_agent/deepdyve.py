"""DeepDyve: where a paper with no open copy can be read by a subscriber.

DeepDyve's agent API (https://api.deepdyve.com/v1/agent/openapi.json) returns metadata and abstracts
only, never the paper's text. So the agent does not download from it: for a paper it found no full
text for, it looks up the DOI and records DeepDyve's page, which the subscriber opens and reads in
their own browser. Limits per user: 60 requests a minute and 2,000 a day; a 429 says how long to wait.
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request

API = "https://api.deepdyve.com/v1/agent/search"
MIN_GAP_S = 1.05  # 60 a minute
DAILY_BUDGET = 1900  # under the 2,000 a day, for other use of the same key
_state = {"last": 0.0, "calls": 0}


def _call(params: dict, key: str, opener=urllib.request.urlopen, sleep=time.sleep) -> dict | None:
    for _ in range(3):
        if _state["calls"] >= DAILY_BUDGET:
            return None
        wait = _state["last"] + MIN_GAP_S - time.monotonic()
        if wait > 0:
            sleep(wait)
        _state["last"] = time.monotonic()
        _state["calls"] += 1
        req = urllib.request.Request(API + "?" + urllib.parse.urlencode(params),
                                     headers={"X-API-Key": key, "Accept": "application/json"})
        try:
            with opener(req, timeout=30) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError as exc:
            if exc.code == 429:
                sleep(min(float(exc.headers.get("Retry-After") or 60), 600))
                continue
            return None
        except Exception:
            return None
    return None


def lookup(doi: str | None, key: str | None = None, opener=urllib.request.urlopen, sleep=time.sleep) -> dict | None:
    """{dd_doc_id, url, access, title} for the document with exactly this DOI, or None."""
    key = key or os.environ.get("DEEPDYVE_API_KEY")
    if not doi or not key:
        return None
    data = _call({"q": doi, "page_size": 10}, key, opener, sleep) or {}
    for r in data.get("results") or []:
        if (r.get("doi") or "").lower() == doi.lower():
            return {k: r.get(k) for k in ("dd_doc_id", "url", "access", "title", "journal", "date")}
    return None

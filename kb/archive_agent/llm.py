"""The one model the agent uses, through OpenRouter's OpenAI-compatible API.

The model only chooses: which search hit is the paper, which link on a page to follow or save.
It never downloads and never writes to the bucket. Default model: DeepSeek, because it is cheap per
step and does not decline to handle publisher pages. Change it with ARCHIVE_AGENT_MODEL.

Spend is capped per run. OpenRouter reports each call's cost when asked (usage.include); if a
reply carries no cost, the tokens are priced at FALLBACK_USD_PER_MTOK so the cap still holds.
"""
from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request

ENDPOINT = "https://openrouter.ai/api/v1/chat/completions"
DEFAULT_MODEL = "deepseek/deepseek-chat"
FALLBACK_USD_PER_MTOK = {"prompt": 0.60, "completion": 2.00}  # deliberately above DeepSeek's list price


class SpendCapReached(RuntimeError):
    pass


class ModelUnavailable(RuntimeError):
    """The provider refused the call (no credit, bad key, outage). The run carries on without a model."""


class LLM:
    def __init__(self, cap_usd: float, model: str | None = None, api_key: str | None = None, post=None):
        self.cap_usd = cap_usd
        self.model = model or os.environ.get("ARCHIVE_AGENT_MODEL") or DEFAULT_MODEL
        self.api_key = api_key if api_key is not None else os.environ.get("OPENROUTER_API_KEY", "")
        self.spent_usd = 0.0
        self.calls = 0
        self.disabled_reason: str | None = None
        self._post = post or self._http_post

    @property
    def available(self) -> bool:
        return bool(self.api_key) and not self.disabled_reason

    def _call(self, payload: dict) -> dict:
        reply = self._post(payload)
        if "choices" not in reply:
            raise ValueError(f"no choices in reply: {str(reply.get('error') or reply)[:150]}")
        return reply

    def _http_post(self, payload: dict) -> dict:
        req = urllib.request.Request(ENDPOINT, data=json.dumps(payload).encode(), method="POST", headers={
            "Authorization": f"Bearer {self.api_key}", "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/rewire-bio/rewire-benchmark-data", "X-Title": "rewire archive agent"})
        with urllib.request.urlopen(req, timeout=120) as resp:
            return json.loads(resp.read())

    def ask_json(self, system: str, user: str, max_tokens: int = 600) -> dict:
        """One call; the reply must be a JSON object. Raises SpendCapReached before a call over the cap."""
        reply = self._ask({"model": self.model, "temperature": 0, "max_tokens": max_tokens,
                           "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}]})
        return parse_json_object(reply["choices"][0]["message"].get("content") or "")

    def web_search(self, query: str, max_results: int = 8) -> list[str]:
        """URLs a web search returns for the query, through OpenRouter's web plugin (about 1 cent a call)."""
        reply = self._ask({"model": self.model, "temperature": 0, "max_tokens": 400,
                           "plugins": [{"id": "web", "max_results": max_results}],
                           "messages": [{"role": "user", "content": f"{query}\n\nList the URLs of PDF copies, one per line."}]})
        msg = reply["choices"][0]["message"]
        urls = [(a.get("url_citation") or {}).get("url") for a in msg.get("annotations") or []]
        urls += re.findall(r"https?://[^\s)\]>\"']+", msg.get("content") or "")
        out = []
        for u in urls:
            u = (u or "").rstrip(".,;")
            if u and u not in out:
                out.append(u)
        return out

    def _ask(self, payload: dict) -> dict:
        if not self.available:
            raise ModelUnavailable(self.disabled_reason or "OPENROUTER_API_KEY is not set")
        if self.spent_usd >= self.cap_usd:
            raise SpendCapReached(f"spent {self.spent_usd:.4f} of {self.cap_usd} USD")
        try:
            reply = self._call({**payload, "usage": {"include": True}})
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 402, 403):
                self.disabled_reason = f"model provider refused: HTTP {exc.code} ({'no credit' if exc.code == 402 else 'key refused'})"
            raise ModelUnavailable(f"HTTP {exc.code}") from exc
        except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
            raise ModelUnavailable(f"{type(exc).__name__}: {exc}"[:200]) from exc
        self.calls += 1
        usage = reply.get("usage") or {}
        cost = usage.get("cost")
        if cost is None:
            cost = (usage.get("prompt_tokens", 0) * FALLBACK_USD_PER_MTOK["prompt"]
                    + usage.get("completion_tokens", 0) * FALLBACK_USD_PER_MTOK["completion"]) / 1e6
        self.spent_usd += float(cost)
        return reply


def parse_json_object(text: str) -> dict:
    """The first JSON object in a reply, fences and prose around it ignored; {} if there is none."""
    text = re.sub(r"```(?:json)?", "", text)
    start = text.find("{")
    while start != -1:
        depth = 0
        for i in range(start, len(text)):
            if text[i] == "{":
                depth += 1
            elif text[i] == "}":
                depth -= 1
                if depth == 0:
                    try:
                        value = json.loads(text[start:i + 1])
                        return value if isinstance(value, dict) else {}
                    except ValueError:
                        break
        start = text.find("{", start + 1)
    return {}

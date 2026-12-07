"""Gemini calls with a replay store and a spend cap.

Every answer is stored under a hash of (model id, prompt version, request bytes). A rerun with
the same inputs replays the stored answer and makes no call. Spend is counted from the usage the
API reports, priced from Google's published paid-tier prices, and summed across every arm and
iteration in one ledger; a call that would start past the cap is refused.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import prompts

# USD per million tokens, paid Standard tier, from https://ai.google.dev/gemini-api/docs/pricing
# (read 2026-12-05). Output prices include thinking tokens. Gemini 3.8 Flash prices hold through
# 2026-12-31.
PRICES = {
    "gemini-4-neon": {"input": 3.00, "output": 15.00, "cached": 0.15},
    "gemini-3.8-flash": {"input": 0.75, "output": 3.75, "cached": 0.075},
    "gemini-3.1-flash-lite": {"input": 0.25, "output": 1.50, "cached": 0.025},
    "gemini-4-hydrogen": {"input": 1.50, "output": 7.50, "cached": 0.075},
}
THINKING_LEVEL = "LOW"
MAX_OUTPUT_TOKENS = 65536
SPEND_CAP_USD = 40.0


class SpendCapReached(RuntimeError):
    pass


class TruncatedAnswer(RuntimeError):
    pass


def read_api_key() -> str:
    env_path = Path.home() / "Documents/projects/personal/budget/dashboard/.env"
    for line in env_path.read_text(encoding="utf-8").splitlines():
        if line.startswith("GEMINI_API_KEY="):
            return line.split("=", 1)[1].strip().strip("'\"")
    raise RuntimeError("GEMINI_API_KEY not found")


def cost_usd(model: str, usage: dict[str, int]) -> float:
    """Input tokens served from the implicit cache are priced at the context caching rate."""
    p = PRICES[model]
    out = usage.get("output", 0) + usage.get("thoughts", 0)
    cached = min(usage.get("cached", 0), usage.get("input", 0))
    return ((usage.get("input", 0) - cached) * p["input"] + cached * p["cached"] + out * p["output"]) / 1e6


@dataclass
class CallResult:
    answer: dict[str, Any]
    usage: dict[str, int]
    seconds: float
    replayed: bool
    key: str


class Extractor:
    def __init__(self, model: str, store_dir: Path, concurrency: int = 8):
        self.model = model
        self.store_dir = store_dir / "answers"
        self.store_dir.mkdir(parents=True, exist_ok=True)
        self.ledger = store_dir / "spend.jsonl"
        self.sem = asyncio.Semaphore(concurrency)
        self._client = None
        self.calls = 0
        self.replays = 0

    def _genai(self):
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=read_api_key())
        return self._client

    def spent(self) -> float:
        if not self.ledger.is_file():
            return 0.0
        return sum(json.loads(l)["usd"] for l in self.ledger.read_text().splitlines() if l.strip())

    def request_key(self, kind: str, text: str, images: list[bytes], system: str, schema: dict) -> str:
        h = hashlib.sha256()
        cfg = {
            "model": self.model,
            "prompt_version": prompts.PROMPT_VERSION,
            "kind": kind,
            "system": system,
            "schema": schema,
            "thinking": THINKING_LEVEL,
            "max_out": MAX_OUTPUT_TOKENS,
        }
        h.update(json.dumps(cfg, sort_keys=True).encode())
        h.update(text.encode())
        for img in images:
            h.update(hashlib.sha256(img).digest())
        return h.hexdigest()

    async def call(self, kind: str, text: str, images: list[bytes], label: str,
                   system: str | None = None, schema: dict | None = None) -> CallResult:
        """kind "grid" and "table" use the single-call prompts unless system and schema are given."""
        if system is None:
            system = prompts.GRID_SYSTEM_PROMPT if kind == "grid" else prompts.TABLE_SYSTEM_PROMPT
            schema = prompts.GRID_SCHEMA if kind == "grid" else prompts.TABLE_SCHEMA
        key = self.request_key(kind, text, images, system, schema)
        path = self.store_dir / f"{key}.json"
        if path.is_file():
            doc = json.loads(path.read_text())
            self.replays += 1
            return CallResult(doc["answer"], doc["usage"], doc["seconds"], True, key)
        async with self.sem:
            if self.spent() >= SPEND_CAP_USD:
                raise SpendCapReached(f"spend {self.spent():.2f} USD reached the cap")
            from google.genai import types

            parts = [types.Part.from_bytes(data=img, mime_type="image/jpeg") for img in images]
            parts.append(types.Part.from_text(text=text))
            config = types.GenerateContentConfig(
                system_instruction=system,
                response_mime_type="application/json",
                response_json_schema=schema,
                thinking_config=types.ThinkingConfig(thinking_level=THINKING_LEVEL),
                max_output_tokens=MAX_OUTPUT_TOKENS,
            )
            resp = None
            t0 = time.perf_counter()
            for attempt in range(6):
                try:
                    resp = await self._genai().aio.models.generate_content(
                        model=self.model,
                        contents=[types.Content(role="user", parts=parts)],
                        config=config,
                    )
                    break
                except Exception as exc:  # retry rate limits and server errors only
                    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
                    if code in (429, 500, 502, 503, 504) and attempt < 5:
                        await asyncio.sleep(min(60, 5 * 2**attempt))
                        continue
                    raise
            seconds = time.perf_counter() - t0
            um = resp.usage_metadata
            usage = {
                "input": int(um.prompt_token_count or 0),
                "output": int(um.candidates_token_count or 0),
                "thoughts": int(um.thoughts_token_count or 0),
                "cached": int(um.cached_content_token_count or 0),
            }
            usd = cost_usd(self.model, usage)
            with open(self.ledger, "a") as fh:
                fh.write(json.dumps({"model": self.model, "label": label, "key": key, "usd": usd, **usage}) + "\n")
            self.calls += 1
            finish = str(resp.candidates[0].finish_reason) if resp.candidates else "NONE"
            if "MAX_TOKENS" in finish:
                raise TruncatedAnswer(f"{label}: answer cut at the output limit")
            try:
                answer = json.loads(resp.text)
            except (json.JSONDecodeError, TypeError, ValueError) as exc:
                raise TruncatedAnswer(f"{label}: answer is not valid JSON ({finish})") from exc
            doc = {"answer": answer, "usage": usage, "seconds": round(seconds, 3), "model": self.model, "label": label, "finish": finish}
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(doc))
            os.replace(tmp, path)
            return CallResult(answer, usage, seconds, False, key)

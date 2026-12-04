"""Cached model calls for the intake pipeline.

A call is identified by the hash of its task, prompt version, model, schema and input. The answer is
stored under kb/agent/cache and replayed on every later run, so a paper processed twice gives the same
output and CI needs no model access. A live call happens only when REWIRE_AGENT_LIVE=1.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
CACHE_DIR = Path("kb/agent/cache")
DEFAULT_MODEL = "claude-haiku-5-5"
# The model reads untrusted paper text, so it gets no tools.
DISALLOWED_TOOLS = [
    "Agent", "Bash", "Edit", "Glob", "Grep", "NotebookEdit", "Read", "Task", "TodoWrite", "WebFetch", "WebSearch", "Write",
]


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"))


def call_key(task: str, prompt_version: str, model: str, schema: dict[str, Any], system: str, prompt: str) -> str:
    body = canonical_json(
        {"task": task, "prompt_version": prompt_version, "model": model, "schema": schema, "system": system, "prompt": prompt}
    )
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def cache_path(task: str, key: str, root: Path = REPO_ROOT) -> Path:
    return root / CACHE_DIR / task / key[:2] / f"{key}.json"


def live_enabled() -> bool:
    return os.environ.get("REWIRE_AGENT_LIVE") == "1"


async def _live(model: str, system: str, prompt: str, schema: dict[str, Any]) -> dict[str, Any]:
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

    options = ClaudeAgentOptions(
        model=model,
        system_prompt=system,
        max_turns=6,
        disallowed_tools=DISALLOWED_TOOLS,
        permission_mode="dontAsk",
        setting_sources=[],
        output_format={"type": "json_schema", "schema": schema},
    )
    result = None
    async for message in query(prompt=prompt, options=options):
        if isinstance(message, ResultMessage):
            result = message
    if result is None or result.structured_output is None:
        raise RuntimeError("model returned no structured output")
    usage = result.usage or {}
    return {
        "output": result.structured_output,
        "usage": {
            "input_tokens": usage.get("input_tokens"),
            "cache_creation_input_tokens": usage.get("cache_creation_input_tokens"),
            "cache_read_input_tokens": usage.get("cache_read_input_tokens"),
            "output_tokens": usage.get("output_tokens"),
            "estimated_usd": result.total_cost_usd,
        },
    }


def call(
    *,
    task: str,
    prompt_version: str,
    system: str,
    prompt: str,
    schema: dict[str, Any],
    model: str = DEFAULT_MODEL,
    root: Path = REPO_ROOT,
    live: Any = None,
) -> dict[str, Any] | None:
    """Return the stored answer for this call, making it first when live calls are enabled.

    Returns None on a cache miss with live calls off: the caller must then abstain. `live` replaces
    the model call in tests.
    """
    key = call_key(task, prompt_version, model, schema, system, prompt)
    path = cache_path(task, key, root)
    if path.is_file():
        return json.loads(path.read_text(encoding="utf-8"))
    if live is None:
        if not live_enabled():
            return None
        answer = asyncio.run(_live(model, system, prompt, schema))
    else:
        answer = live(model, system, prompt, schema)
    entry = {"key": key, "task": task, "prompt_version": prompt_version, "model": model, **answer}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(entry, indent=1, sort_keys=True, ensure_ascii=False) + "\n", encoding="utf-8")
    return entry

#!/usr/bin/env python3
"""Open-weight model arms on the in-process ADK harness, through LiteLLM and an OpenAI-compatible endpoint.

The session is the ADK harness's own (adk_harness.run_session): the same skill, tools, policy hook,
command sandbox, transcript and replay store. Only the model object changes: a LiteLlm pointed at
a base URL (OpenRouter by default), with the key read from the environment variable the run
config names. The key is never printed, logged or written, and it does not reach the command
sandbox, whose environment is rebuilt from scratch.

Cost: every model call is logged to a separate open-model ledger with the provider's reported
cost (OpenRouter usage accounting) and LiteLLM's own estimate. A session stops calling the model
once the ledger reaches the cap (USD 60 by default).

Run config (JSON):
    {"cap_usd": 60, "ledger": "open-spend.jsonl",
     "arms": {"or-qwen3-coder": {"model": "openrouter/qwen/qwen3-coder", "base_url": "https://openrouter.ai/api/v1",
                                 "key_env": "OPENROUTER_API_KEY", "max_output_tokens": 32000}}}

Usage:
    python kb/model_extract/open_harness.py check --config <json>                      # no calls: arms, key present or not
    python kb/model_extract/open_harness.py run --config <json> --arm <arm> --sealed-root <dir> --store <dir> --papers <papers.jsonl> [--paper sid ...]
    python kb/model_extract/open_harness.py convert --config <json> --arm <arm> --sealed-root <dir> --store <dir> --papers <papers.jsonl> --out <dir> --scratch <dir>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from pathlib import Path
from typing import Any

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from model_extract import harness_common as hc  # noqa: E402
from model_extract.adk_harness import HARNESS_NOTE, PROMPT, SESSION_TIMEOUT_S  # noqa: E402

DEFAULT_CAP_USD = 60.0


class Ledger:
    def __init__(self, path: Path, cap: float):
        self.path = path
        self.cap = cap
        self.context: dict[str, Any] = {}

    def spent(self) -> float:
        if not self.path.is_file():
            return 0.0
        return sum(float(json.loads(l).get("usd") or 0) for l in self.path.read_text().splitlines() if l.strip())

    def log_call(self, kwargs: dict, response: Any) -> None:
        usage = getattr(response, "usage", None)
        provider_cost = None
        if usage is not None:
            provider_cost = getattr(usage, "cost", None)
            if provider_cost is None and isinstance(usage, dict):
                provider_cost = usage.get("cost")
        litellm_cost = kwargs.get("response_cost")
        row = {"t": round(time.time(), 2), **self.context,
               "provider_cost": provider_cost, "litellm_cost": litellm_cost,
               "usd": provider_cost if provider_cost is not None else (litellm_cost or 0.0),
               "prompt_tokens": getattr(usage, "prompt_tokens", None), "completion_tokens": getattr(usage, "completion_tokens", None),
               "provider": (getattr(response, "_hidden_params", {}) or {}).get("custom_llm_provider")}
        with open(self.path, "a") as fh:
            fh.write(json.dumps(row) + "\n")


def key_for_spec(spec: dict) -> str | None:
    """The arm's key: from the environment variable the config names, or, for the Gemini key, from the approved .env file."""
    if not spec.get("key_env"):
        return "none"
    key = os.environ.get(spec["key_env"])
    if not key and spec["key_env"] == "GEMINI_API_KEY":
        from model_extract.client import read_api_key

        key = read_api_key()
    return key or None


def make_llm(spec: dict, ledger: Ledger):
    from google.adk.models.lite_llm import LiteLlm, LiteLLMClient

    class LoggingClient(LiteLLMClient):
        """Every model call goes through here: refuse it past the cap, log its cost after it returns."""

        async def acompletion(self, model, messages, tools, **kwargs):
            spent = ledger.spent()
            if spent >= ledger.cap:
                raise RuntimeError(f"open-model ledger at USD {spent:.2f} reached the cap {ledger.cap}")
            response = await super().acompletion(model=model, messages=messages, tools=tools, **kwargs)
            hidden = getattr(response, "_hidden_params", {}) or {}
            try:
                ledger.log_call({"response_cost": hidden.get("response_cost")}, response)
            except Exception as exc:  # a logging failure must not hide the cost: stop the session
                raise RuntimeError(f"could not log the call's cost: {exc}") from exc
            return response

    key = key_for_spec(spec)  # a local server (Ollama) takes no key
    if not key:
        raise SystemExit(f"environment variable {spec['key_env']} is not set")
    extra: dict[str, Any] = {}
    if "openrouter" in spec["model"] or "openrouter.ai" in spec.get("base_url", ""):
        extra["extra_body"] = {"usage": {"include": True}}
    return LiteLlm(model=spec["model"], api_base=spec.get("base_url"), api_key=key, llm_client=LoggingClient(), **extra)


def key_for(arm: str, spec: dict, d: Path) -> str:
    return hc.replay_key(arm, spec["model"], d, PROMPT + HARNESS_NOTE, extra=json.dumps({"base_url": spec.get("base_url"), "harness": "adk+litellm",
                                                                                          "images": bool(spec.get("images", False))}))


async def run_one(arm: str, spec: dict, p: dict, args, ledger: Ledger, sem: asyncio.Semaphore) -> dict:
    from model_extract import adk_harness

    sid = p["source_id"]
    d = hc.sealed_dir(args.sealed_root, sid)
    key = key_for(arm, spec, d)
    stored = args.store / "harness2" / key
    if (stored / "meta.json").is_file():
        return {"sid": sid, "replayed": True, **json.loads((stored / "meta.json").read_text())}
    async with sem:
        if ledger.spent() >= ledger.cap:
            return {"sid": sid, "skipped": f"open-model ledger reached the cap {ledger.cap}"}
        hc.reset_outputs(d)
        ledger.context = {"arm": arm, "sid": sid, "model": spec["model"], "key": key}
        before = ledger.spent()
        try:
            meta, transcript, hooks = await asyncio.wait_for(
                adk_harness.run_session(d, spec["model"], args.sealed_root.parent, llm=make_llm(spec, ledger),
                                        max_output_tokens=int(spec.get("max_output_tokens", 32000)),
                                        images=bool(spec.get("images", False))), SESSION_TIMEOUT_S)
        except asyncio.TimeoutError:
            meta, transcript, hooks = {"returncode": -9, "error": "timeout"}, [], []
        meta.update(arm=arm, sid=sid, route="google-adk LlmAgent + LiteLLM, in-process tools and before-tool callback",
                    base_url=spec.get("base_url"), usd=round(ledger.spent() - before, 4), have_candidates=(d / "candidates.jsonl").is_file())
        hc.store_session(args.store, key, d, transcript, hooks, meta)
        hc.reset_outputs(d)
    return {"sid": sid, **meta}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pk = sub.add_parser("check")
    pr = sub.add_parser("run")
    pc = sub.add_parser("convert")
    for x in (pk, pr, pc):
        x.add_argument("--config", type=Path, required=True)
    for x in (pr, pc):
        x.add_argument("--arm", required=True)
        x.add_argument("--model", help="Override the arm's LiteLLM model name")
        x.add_argument("--base-url", help="Override the arm's OpenAI-compatible base URL")
        x.add_argument("--sealed-root", type=Path, required=True)
        x.add_argument("--store", type=Path, required=True)
        x.add_argument("--papers", type=Path, required=True, help="Paper list (papers.jsonl)")
        x.add_argument("--paper", action="append")
    pr.add_argument("--parallel", type=int, default=2)
    pc.add_argument("--out", type=Path, required=True)
    pc.add_argument("--scratch", type=Path, required=True)
    args = ap.parse_args()
    cfg = json.loads(args.config.read_text())
    ledger_path = Path(cfg.get("ledger", "open-spend.jsonl"))
    if not ledger_path.is_absolute():
        ledger_path = args.config.parent / ledger_path
    ledger = Ledger(ledger_path, float(cfg.get("cap_usd", DEFAULT_CAP_USD)))
    if args.cmd == "check":
        for arm, spec in cfg["arms"].items():
            state = "no key needed" if not spec.get("key_env") else ("key set" if os.environ.get(spec["key_env"]) else "key NOT set")
            print(arm, spec["model"], spec.get("base_url"), spec.get("key_env"), state)
        print("ledger", ledger_path, "spent", round(ledger.spent(), 4), "cap", ledger.cap)
        return 0
    spec = dict(cfg["arms"][args.arm])
    if args.model:
        spec["model"] = args.model
    if args.base_url:
        spec["base_url"] = args.base_url
    from common import load_selected_papers

    papers = load_selected_papers(args.papers, split="dev")
    if args.paper:
        order = {s: i for i, s in enumerate(args.paper)}
        papers = sorted([p for p in papers if p["source_id"] in order], key=lambda p: order[p["source_id"]])
    if args.cmd == "run":
        async def go():
            sem = asyncio.Semaphore(args.parallel)
            for coro in asyncio.as_completed([run_one(args.arm, spec, p, args, ledger, sem) for p in papers]):
                r = await coro
                print(json.dumps({k: r.get(k) for k in ("sid", "replayed", "returncode", "wall_seconds", "num_turns", "usd", "have_candidates",
                                                        "hook_denials", "candidates_accepted", "candidates_rejected", "error", "skipped")}), flush=True)
        asyncio.run(go())
        print("open-model ledger", round(ledger.spent(), 4), "of", ledger.cap)
        return 0
    from model_extract.harness import audit_transcript, convert_stored, write_summary

    summary = []
    for p in papers:
        d = hc.sealed_dir(args.sealed_root, p["source_id"])
        summary.append(convert_stored(p, d, args.store / "harness2" / key_for(args.arm, spec, d), audit_transcript, args.out, args.scratch))
    write_summary(args.out, args.arm, summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

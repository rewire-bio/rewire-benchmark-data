#!/usr/bin/env python3
"""Run an agentic harness (ADK LlmAgent or LangGraph) over a benchmark paper set.

Usage:
    python kb/model_extract/run_agentic.py --harness adk|langgraph --model gemini-3.8-flash --out <dir> --store <dir> --scratch <dir>

Each paper gets one agent session with the shared tools (agentic.PaperTools). The submitted
answers go through the same value check and conversion as the fixed-step arm, and the stored
submissions replay without calls.
"""
from __future__ import annotations

import argparse
import asyncio
import collections
import json
import os
import sys
import time
import warnings
from pathlib import Path
from typing import Any

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

warnings.filterwarnings("ignore")

from common import PAPERS_PATH, detect_fetch_refused, load_selected_papers, read_archive_bytes  # noqa: E402
from model_extract import agentic  # noqa: E402
from model_extract.client import PRICES, THINKING_LEVEL, cost_usd, read_api_key  # noqa: E402
from model_extract.convert import build_outputs  # noqa: E402
from model_extract.expand import expand_and_check  # noqa: E402
from model_extract.inputs import units_for_bytes  # noqa: E402

MAX_LLM_CALLS = 80
PAPER_TIMEOUT_S = 1800


def _spent(store: Path) -> float:
    led = store / "spend.jsonl"
    return sum(json.loads(l)["usd"] for l in led.read_text().splitlines() if l.strip()) if led.is_file() else 0.0


async def _adk_session(tools: agentic.PaperTools, model: str, label: str, acc: dict[str, Any]) -> dict[str, Any]:
    from google.adk.agents import LlmAgent
    from google.adk.runners import InMemoryRunner
    from google.adk.agents.run_config import RunConfig
    from google.genai import types

    def add_pending_images(callback_context, llm_request):
        if tools.pending_images:
            parts = [types.Part.from_bytes(data=b, mime_type="image/jpeg") for b in tools.pending_images]
            tools.pending_images.clear()
            llm_request.contents.append(types.Content(role="user", parts=parts))
        return None

    agent = LlmAgent(
        name="extractor",
        model=model,
        instruction=lambda _ctx: agentic.AGENT_INSTRUCTION,
        tools=tools.tool_functions(),
        before_model_callback=add_pending_images,
        generate_content_config=types.GenerateContentConfig(
            thinking_config=types.ThinkingConfig(thinking_level=THINKING_LEVEL),
            max_output_tokens=65536,
        ),
    )
    runner = InMemoryRunner(agent=agent, app_name="mx_agent")
    sess = await runner.session_service.create_session(app_name="mx_agent", user_id="bench")
    usage = acc["usage"]
    final = ""
    async for ev in runner.run_async(
        user_id="bench", session_id=sess.id,
        new_message=types.Content(role="user", parts=[types.Part(text="Extract the results from this paper.")]),
        run_config=RunConfig(max_llm_calls=MAX_LLM_CALLS),
    ):
        um = ev.usage_metadata
        if um is not None:
            acc["llm_calls"] += 1
            usage["input"] += um.prompt_token_count or 0
            usage["output"] += um.candidates_token_count or 0
            usage["thoughts"] += um.thoughts_token_count or 0
            usage["cached"] += um.cached_content_token_count or 0
        if ev.content and ev.content.parts and ev.is_final_response():
            final = "".join(p.text or "" for p in ev.content.parts)
    return {"usage": dict(usage), "llm_calls": acc["llm_calls"], "final": final[:500]}


async def _langgraph_session(tools: agentic.PaperTools, model: str, label: str, acc: dict[str, Any]) -> dict[str, Any]:
    import base64

    from langchain_core.messages import HumanMessage, SystemMessage
    from langchain_core.tools import StructuredTool
    from langchain_google_genai import ChatGoogleGenerativeAI
    from langgraph.prebuilt import create_react_agent

    llm = ChatGoogleGenerativeAI(model=model, thinking_level=THINKING_LEVEL.lower(), max_output_tokens=65536)
    lc_tools = [StructuredTool.from_function(f) for f in tools.tool_functions()]

    def pre_model(state):
        msgs = list(state["messages"])
        if tools.pending_images:
            content = [{"type": "image_url", "image_url": f"data:image/jpeg;base64,{base64.b64encode(b).decode()}"} for b in tools.pending_images]
            tools.pending_images.clear()
            msgs.append(HumanMessage(content=content))
            return {"messages": [msgs[-1]], "llm_input_messages": msgs}
        return {"llm_input_messages": msgs}

    from langchain_core.callbacks import BaseCallbackHandler

    usage = acc["usage"]

    class Usage(BaseCallbackHandler):
        def on_llm_end(self, response, **kwargs):
            for gens in response.generations:
                for g in gens:
                    um = getattr(getattr(g, "message", None), "usage_metadata", None)
                    if um:
                        acc["llm_calls"] += 1
                        reasoning = (um.get("output_token_details") or {}).get("reasoning", 0)
                        usage["input"] += um.get("input_tokens", 0)
                        usage["output"] += um.get("output_tokens", 0) - reasoning
                        usage["thoughts"] += reasoning
                        usage["cached"] += (um.get("input_token_details") or {}).get("cache_read", 0)

    graph = create_react_agent(llm, lc_tools, prompt=SystemMessage(content=agentic.AGENT_INSTRUCTION), pre_model_hook=pre_model)
    final = ""
    result = await graph.ainvoke(
        {"messages": [HumanMessage(content="Extract the results from this paper.")]},
        config={"recursion_limit": 2 * MAX_LLM_CALLS + 1, "callbacks": [Usage()]},
    )
    if result["messages"]:
        final = str(result["messages"][-1].content)[:500]
    return {"usage": dict(usage), "llm_calls": acc["llm_calls"], "final": final}


async def run_paper(paper: dict, args: argparse.Namespace, sem: asyncio.Semaphore) -> dict[str, Any]:
    sid = paper["source_id"]
    stats: dict[str, Any] = {"source_id": sid, "failures": [], "refused": None, "replayed": False}
    raw = read_archive_bytes(paper["archive_key"])
    units = []
    if raw is None:
        stats["refused"] = "cache_missing"
    else:
        refused = detect_fetch_refused({"media_type": paper.get("media_type", ""), "origin": paper.get("origin", "")}, raw)
        if refused:
            stats["refused"] = refused
        else:
            units = await asyncio.to_thread(units_for_bytes, raw, sid, paper["archive_key"], sid, args.scratch)
    tools = agentic.PaperTools(units, args.scratch)
    session: dict[str, Any] = {"usage": {}, "llm_calls": 0, "final": "", "seconds": 0.0}
    if units:
        key = agentic.replay_key(args.harness, args.model, raw)
        stored = agentic.load_replay(args.store, key)
        if stored is not None:
            tools.submissions = stored["submissions"]
            session = stored["session"]
            stats["replayed"] = True
            stats["failures"] = list(session.get("failures") or [])
        else:
            async with sem:
                if _spent(args.store) >= args.cap:
                    stats["failures"].append("spend_cap")
                else:
                    t0 = time.perf_counter()
                    acc: dict[str, Any] = {"usage": collections.Counter(), "llm_calls": 0}
                    try:
                        fn = _adk_session if args.harness == "adk" else _langgraph_session
                        session = await asyncio.wait_for(fn(tools, args.model, sid, acc), timeout=PAPER_TIMEOUT_S)
                    except asyncio.TimeoutError:
                        stats["failures"].append("timeout")
                        session = {"usage": dict(acc["usage"]), "llm_calls": acc["llm_calls"], "final": ""}
                    except Exception as exc:
                        stats["failures"].append(f"{type(exc).__name__}: {str(exc)[:300]}")
                        session = {"usage": dict(acc["usage"]), "llm_calls": acc["llm_calls"], "final": ""}
                    session["seconds"] = round(time.perf_counter() - t0, 1)
                    session["tool_calls"] = tools.tool_calls
                    session["tool_errors"] = tools.errors
                    usd = cost_usd(args.model, session["usage"])
                    with open(args.store / "spend.jsonl", "a") as fh:
                        fh.write(json.dumps({"model": args.model, "label": f"{args.harness}:{sid}", "key": key, "usd": usd, **session["usage"]}) + "\n")
                    session["failures"] = list(stats["failures"])
                    agentic.save_replay(args.store, key, {"submissions": tools.submissions, "session": session})
    kept_all: list[dict] = []
    drops: collections.Counter[str] = collections.Counter()
    returned = 0
    for uid in sorted(tools.submissions):
        unit = tools.units.get(uid)
        if unit is None:
            continue
        kept, d, n = expand_and_check(unit, tools.submissions[uid])
        kept_all += kept
        drops.update(d)
        returned += n
    out = build_outputs(sid, kept_all)
    u = session.get("usage") or {}
    stats.update(
        units=len(units), units_submitted=len(tools.submissions), returned=returned, kept=len(kept_all),
        drops=dict(drops), candidates=len(out["candidates"]),
        promoted=sum(len(t["kept_cells"]) for t in out["promote_json"]["tables"]),
        llm_calls=session.get("llm_calls", 0), input_tokens=u.get("input", 0), output_tokens=u.get("output", 0),
        thought_tokens=u.get("thoughts", 0), cached_tokens=u.get("cached", 0), model_seconds=session.get("seconds", 0.0),
        tool_calls=session.get("tool_calls", {}), final=session.get("final", ""), usd=round(cost_usd(args.model, u), 4),
    )
    doc = {"paper": paper, "stats": stats, "results": kept_all, **out}
    path = args.out / "papers" / f"{sid}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, ensure_ascii=False))
    print(f"{sid}: units {len(units)} submitted {len(tools.submissions)} kept {len(kept_all)} promoted {stats['promoted']} "
          f"usd {stats['usd']} s {stats['model_seconds']} fail {stats['failures']}", flush=True)
    return stats


async def main_async(args: argparse.Namespace) -> list[dict]:
    papers = load_selected_papers(args.papers, split="dev")
    if args.paper:
        papers = [p for p in papers if p["source_id"] in set(args.paper)]
    sem = asyncio.Semaphore(args.concurrency)
    return await asyncio.gather(*(run_paper(p, args, sem) for p in papers))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--harness", choices=("adk", "langgraph"), required=True)
    ap.add_argument("--model", required=True, choices=sorted(PRICES))
    ap.add_argument("--papers", type=Path, default=PAPERS_PATH)
    ap.add_argument("--paper", action="append")
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--store", type=Path, required=True)
    ap.add_argument("--scratch", type=Path, required=True)
    ap.add_argument("--concurrency", type=int, default=5)
    ap.add_argument("--cap", type=float, default=40.0, help="Stop starting sessions once the ledger passes this many USD")
    args = ap.parse_args()
    os.environ["GOOGLE_API_KEY"] = read_api_key()
    os.environ.pop("GEMINI_API_KEY", None)
    args.out.mkdir(parents=True, exist_ok=True)
    args.scratch.mkdir(parents=True, exist_ok=True)
    t0 = time.perf_counter()
    rows = asyncio.run(main_async(args))
    summary = {
        "harness": args.harness, "model": args.model, "thinking_level": THINKING_LEVEL,
        "wall_seconds": round(time.perf_counter() - t0, 1),
        "usd": round(sum(r.get("usd", 0) for r in rows), 4),
        "ledger_spend_usd_all_runs": round(_spent(args.store), 4),
        **{k: sum(r.get(k, 0) for r in rows) for k in ("input_tokens", "output_tokens", "thought_tokens", "cached_tokens", "llm_calls", "kept", "returned", "promoted")},
        "papers": rows,
    }
    (args.out / "extract-summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps({k: v for k, v in summary.items() if k != "papers"}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

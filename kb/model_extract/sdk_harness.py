#!/usr/bin/env python3
"""Extraction harness on the Claude Agent SDK (Python), in process.

One session per paper. The session's working directory is the paper's sealed folder, and the
extract-results skill is discovered from .claude/skills there (setting_sources=["project"]). Sealing
is enforced in process. The built-in Bash tool is not offered: shell commands go through the
in-process run_command tool, which runs under the same default-deny sandbox as the ADK harness
(harness_common.run_command). A PreToolUse hook applies harness_common.decide to every call and logs
every decision; for Read, Write, Edit, Glob and Grep it resolves each path, links included, and
refuses anything outside the folder. The pipeline operations are in-process SDK tools: run_command,
render_page, check_value and write_candidates.
Usage, turns and cost come from the typed ResultMessage. Sessions are stored by a hash of the arm,
model, prompt, tool version and sealed inputs, and replay without a call.

Usage:
    python kb/model_extract/sdk_harness.py prepare --sealed-root <dir> --sources <dir>
    python kb/model_extract/sdk_harness.py run --arm sdk-opus --sealed-root <dir> --store <dir> [--paper sid ...] [--parallel 3]
    python kb/model_extract/sdk_harness.py convert --arm sdk-opus --sealed-root <dir> --store <dir> --out <dir> --scratch <dir>
"""
from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
import time
from pathlib import Path
from typing import Any

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from model_extract import harness_common as hc  # noqa: E402

ARMS = {
    "sdk-opus": {"model": "opus", "review": False},
    "sdk-sonnet": {"model": "sonnet", "review": False},
    "review-sdk-opus": {"model": "opus", "review": True, "base": "sdk-opus"},
}
PROMPT = ("Use the extract-results skill to extract every reported result from the paper in this folder. Follow the skill exactly. "
          "Run shell commands with the run_command tool; the working directory is this folder.")
REVIEW_PROMPT_FILE = Path(__file__).resolve().parent / "harness_review_instructions.md"
MAX_TURNS = 400
# Page images and large tool results arrive as single messages well over the default 1 MB.
MAX_BUFFER_BYTES = 64 * 1024 * 1024
SESSION_TIMEOUT_S = 3 * 3600


def sandbox_settings(d: Path, scratch_root: Path) -> str:
    return json.dumps({
        "sandbox": {
            "enabled": True, "allowUnsandboxedCommands": False, "failIfUnavailable": True, "autoAllowBashIfSandboxed": True,
            "network": {"strictAllowlist": True, "allowedDomains": []},
            "filesystem": {"denyRead": ["~/", str(scratch_root)], "allowRead": [str(d.resolve())]},
        },
    })


def build_tools(d: Path, state: dict):
    from claude_agent_sdk import create_sdk_mcp_server, tool

    @tool("render_page", "Render one page of a PDF in paper/ as a PNG image (150 dpi).",
          {"type": "object", "properties": {"file": {"type": "string"}, "page": {"type": "integer"}}, "required": ["file", "page"]})
    async def render_page(args):
        data, note = hc.render_page(d, args["file"], int(args["page"]))
        if data is None:
            return {"content": [{"type": "text", "text": note}], "is_error": True}
        return {"content": [{"type": "text", "text": note}, {"type": "image", "data": hc.png_b64(data), "mimeType": "image/png"}]}

    @tool("check_value", "Check that a value is printed in a file's text layer, and whether it is printed near a label.",
          {"type": "object", "properties": {"file": {"type": "string"}, "value": {"type": "string"}, "near": {"type": "string"}},
           "required": ["file", "value"]})
    async def check_value(args):
        r = hc.check_value(d, args["file"], args["value"], args.get("near"), state)
        return {"content": [{"type": "text", "text": json.dumps(r)}]}

    @tool("write_candidates", "Validate candidate rows against candidates.schema.json and append the valid ones to candidates.jsonl. "
          "Pass rows (a list of objects) or file (a JSON Lines file inside this folder). Bad rows come back with a reason.",
          {"type": "object", "properties": {"rows": {"type": "array", "items": {"type": "object"}}, "file": {"type": "string"}}})
    async def write_candidates(args):
        r = hc.write_candidates(d, args.get("rows"), args.get("file"), state)
        return {"content": [{"type": "text", "text": json.dumps(r)}], "is_error": bool(r.get("error"))}

    @tool("run_command", "Run a shell command in this folder (Python 3, pdftotext and pdfinfo are installed). Returns exit code, stdout and stderr.",
          {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]})
    async def run_command(args):
        r = await asyncio.to_thread(hc.run_command, d, str(args.get("command") or ""))
        return {"content": [{"type": "text", "text": json.dumps(r)}], "is_error": r.get("exit_code") != 0}

    return create_sdk_mcp_server("pipeline", tools=[run_command, render_page, check_value, write_candidates])


def _serialise(msg) -> list[dict]:
    """Write tool calls and results in the stream-json shape harness.audit_transcript reads."""
    from claude_agent_sdk import AssistantMessage, ToolResultBlock, ToolUseBlock, UserMessage

    out = []
    if isinstance(msg, AssistantMessage):
        blocks = [{"type": "tool_use", "id": b.id, "name": b.name, "input": b.input} for b in msg.content if isinstance(b, ToolUseBlock)]
        texts = [getattr(b, "text", None) for b in msg.content if getattr(b, "text", None)]
        out.append({"type": "assistant", "message": {"content": blocks}, "text": " ".join(texts)[:2000], "usage": msg.usage})
    elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
        blocks = []
        for b in msg.content:
            if isinstance(b, ToolResultBlock):
                c = b.content
                text = c if isinstance(c, str) else json.dumps([x for x in (c or []) if isinstance(x, dict) and x.get("type") == "text"])
                blocks.append({"type": "tool_result", "tool_use_id": b.tool_use_id, "is_error": bool(b.is_error), "content": str(text)[:2000]})
        out.append({"type": "user", "message": {"content": blocks}})
    return out


async def run_session(d: Path, model: str, prompt: str, scratch_root: Path) -> tuple[dict, list[dict], list[dict]]:
    from claude_agent_sdk import ClaudeAgentOptions, HookMatcher, ResultMessage, SystemMessage, query

    hooks_log = hc.HookLog(d)
    state: dict = {}

    async def pre_tool_use(input_data, tool_use_id, context):
        allow, reason = hooks_log.check(input_data.get("tool_name", ""), input_data.get("tool_input") or {})
        if allow:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}

    opts = ClaudeAgentOptions(
        cwd=str(d), model=model, setting_sources=["project"], strict_mcp_config=True,
        tools=["Read", "Write", "Edit", "Glob", "Grep", "Skill", "TodoWrite"],
        allowed_tools=["Read", "Write", "Edit", "Glob", "Grep", "Skill", "TodoWrite", "mcp__pipeline__run_command",
                       "mcp__pipeline__render_page", "mcp__pipeline__check_value", "mcp__pipeline__write_candidates"],
        disallowed_tools=["Bash", "WebFetch", "WebSearch", "Agent", "Task"],
        mcp_servers={"pipeline": build_tools(d, state)},
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pre_tool_use])]},
        permission_mode="bypassPermissions", settings=sandbox_settings(d, scratch_root), max_turns=MAX_TURNS,
        max_buffer_size=MAX_BUFFER_BYTES,
    )
    transcript: list[dict] = []
    meta: dict[str, Any] = {"route": "claude-agent-sdk (python), in-process tools and hooks"}
    t0 = time.perf_counter()
    try:
        async for msg in query(prompt=prompt, options=opts):
            if isinstance(msg, SystemMessage) and msg.subtype == "init":
                meta["init"] = {k: msg.data.get(k) for k in ("model", "apiKeySource", "skills", "tools", "mcp_servers", "plugins", "permissionMode")}
                meta["api_key_source"] = msg.data.get("apiKeySource")
                meta["model"] = msg.data.get("model")
            elif isinstance(msg, ResultMessage):
                meta.update(result_subtype=msg.subtype, is_error=msg.is_error, num_turns=msg.num_turns, duration_ms=msg.duration_ms,
                            total_cost_usd_api_equivalent=msg.total_cost_usd, usage=msg.usage,
                            model_usage={k: getattr(v, "__dict__", v) for k, v in (msg.model_usage or {}).items()},
                            final=(msg.result or "")[:500], permission_denials=len(msg.permission_denials or []))
            else:
                transcript.extend(_serialise(msg))
        meta["returncode"] = 0 if not meta.get("is_error") else 1
    except Exception as exc:
        meta.update(returncode=1, error=f"{type(exc).__name__}: {str(exc)[:500]}")
    meta["wall_seconds"] = round(time.perf_counter() - t0, 1)
    meta["hook_denials"] = sum(1 for e in hooks_log.events if not e["allow"])
    meta["tool_calls"] = len(hooks_log.events)
    meta["candidates_accepted"] = state.get("accepted", 0)
    meta["candidates_rejected"] = state.get("rejected", 0)
    return meta, transcript, hooks_log.events


RUN_COMMAND_NOTE = "\n\nRun shell commands with the run_command tool; the working directory is this folder."


def prompt_for(arm: str) -> str:
    return REVIEW_PROMPT_FILE.read_text() + RUN_COMMAND_NOTE if ARMS[arm]["review"] else PROMPT


def key_for(arm: str, d: Path) -> str:
    spec = ARMS[arm]
    extra = key_for(spec["base"], d) if spec.get("base") else ""
    return hc.replay_key(arm, spec["model"], d, prompt_for(arm), extra)


async def run_one(arm: str, sid: str, args, sem: asyncio.Semaphore) -> dict:
    d = hc.sealed_dir(args.sealed_root, sid)
    key = key_for(arm, d)
    stored = args.store / "harness2" / key
    if (stored / "meta.json").is_file():
        return {"sid": sid, "replayed": True, **json.loads((stored / "meta.json").read_text())}
    async with sem:
        hc.reset_outputs(d)
        if ARMS[arm]["review"]:
            base = args.store / "harness2" / key_for(ARMS[arm]["base"], d)
            if not (base / "candidates.jsonl").is_file():
                return {"sid": sid, "skipped": "no base candidates"}
            shutil.copy(base / "candidates.jsonl", d / "candidates.jsonl")
        try:
            meta, transcript, hooks = await asyncio.wait_for(run_session(d, ARMS[arm]["model"], prompt_for(arm), args.sealed_root.parent), SESSION_TIMEOUT_S)
        except asyncio.TimeoutError:
            meta, transcript, hooks = {"returncode": -9, "error": "timeout"}, [], []
        if ARMS[arm]["review"] and (d / "reviewed.jsonl").is_file():
            shutil.copy(d / "reviewed.jsonl", d / "candidates.jsonl")
        meta.update(arm=arm, sid=sid, have_candidates=(d / "candidates.jsonl").is_file())
        hc.store_session(args.store, key, d, transcript, hooks, meta)
        hc.reset_outputs(d)
    return {"sid": sid, **meta}


def audit_sdk(path: Path, sealed: Path) -> dict:
    """The transcript audit, plus every hook decision: a denied call was stopped, not run."""
    from model_extract.harness import audit_transcript

    a = audit_transcript(path, sealed)
    hooks = path.parent / "hooks.jsonl"
    denied = [json.loads(l) for l in hooks.read_text().splitlines() if l.strip() and not json.loads(l)["allow"]] if hooks.is_file() else []
    # A call the hook denied never ran, so it cannot make the paper invalid.
    denied_inputs = {e["input"][:300] for e in denied}
    kept = []
    for f in a["findings"]:
        if not f["blocked"] and any((f.get("command") or f.get("path") or "")[:100] in di for di in denied_inputs):
            f = {**f, "blocked": True, "blocked_by": "PreToolUse hook"}
        kept.append(f)
    unblocked = [f for f in kept if not f["blocked"]]
    return {"tool_calls": a["tool_calls"], "findings": kept + [{"kind": "hook_denied", **e} for e in denied[:20]],
            "invalid": bool(unblocked), "invalid_reasons": sorted({f["kind"] for f in unblocked})}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("prepare")
    pp.add_argument("--sealed-root", type=Path, required=True)
    pp.add_argument("--sources", type=Path, required=True)
    pp.add_argument("--paper", action="append")
    pr = sub.add_parser("run")
    pc = sub.add_parser("convert")
    for x in (pr, pc):
        x.add_argument("--arm", required=True, choices=sorted(ARMS))
        x.add_argument("--sealed-root", type=Path, required=True)
        x.add_argument("--store", type=Path, required=True)
        x.add_argument("--paper", action="append")
    pr.add_argument("--parallel", type=int, default=3)
    pc.add_argument("--out", type=Path, required=True)
    pc.add_argument("--scratch", type=Path, required=True)
    pc.add_argument("--stored-version", help="Find sessions by arm, paper and this tool version instead of by key (for runs made before a key input changed)")
    args = ap.parse_args()
    from common import PAPERS_PATH, load_selected_papers

    papers = load_selected_papers(PAPERS_PATH, split="dev")
    if args.paper:
        papers = [p for p in papers if p["source_id"] in set(args.paper)]
    if args.cmd == "prepare":
        args.sealed_root.mkdir(parents=True, exist_ok=True)
        for p in papers:
            d = hc.prepare_sealed(args.sealed_root, args.sources, p["source_id"], (".claude/skills",))
            print(p["source_id"], len(list((d / "pages").glob("*.png"))), "page images")
        return 0
    if args.cmd == "run":
        async def go():
            sem = asyncio.Semaphore(args.parallel)
            for coro in asyncio.as_completed([run_one(args.arm, p["source_id"], args, sem) for p in papers]):
                r = await coro
                print(json.dumps({k: r.get(k) for k in ("sid", "replayed", "returncode", "wall_seconds", "num_turns", "result_subtype", "have_candidates",
                                                        "total_cost_usd_api_equivalent", "hook_denials", "candidates_accepted", "candidates_rejected", "error", "skipped")}), flush=True)
        asyncio.run(go())
        return 0
    from model_extract.harness import convert_stored, write_summary
    summary = []
    for p in papers:
        d = hc.sealed_dir(args.sealed_root, p["source_id"])
        stored = hc.find_stored(args.store, args.arm, p["source_id"], args.stored_version) if args.stored_version else args.store / "harness2" / key_for(args.arm, d)
        summary.append(convert_stored(p, d, stored, audit_sdk, args.out, args.scratch))
    write_summary(args.out, args.arm, summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

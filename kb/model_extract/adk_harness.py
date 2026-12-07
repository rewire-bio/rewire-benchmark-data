#!/usr/bin/env python3
"""Extraction harness on Google ADK with Gemini, in process: the same skill, policy and tools as the Claude SDK harness.

One LlmAgent session per paper. The extract-results skill is loaded as the agent's instruction (ADK
has no skill discovery). The agent has file and shell tools that work only inside the paper's sealed
folder (list_files, read_file, write_file, run_command), plus the pipeline tools render_page,
check_value and write_candidates. A before-tool callback applies harness_common.decide to every
call and logs every decision. The guarantee is the command sandbox, not the callback: run_command
runs under a default-deny macOS sandbox with a clean environment (harness_common.run_command), and
the file tools resolve every path, links included, and refuse anything outside the folder. A rendered page image is passed
to the model on its next turn. Usage is summed from the model events and priced from the Gemini
price table; spend goes to the shared ledger with a cap.

Usage:
    python kb/model_extract/adk_harness.py run --arm adk-flash --sealed-root <dir> --store <dir> [--paper sid ...] [--parallel 3]
    python kb/model_extract/adk_harness.py convert --arm adk-flash --sealed-root <dir> --store <dir> --out <dir> --scratch <dir>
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

from model_extract import harness_common as hc  # noqa: E402
from model_extract.client import PRICES, cost_usd, read_api_key  # noqa: E402

ARMS = {
    "adk-flash": {"model": "gemini-3.8-flash"},
    "adk-neon": {"model": "gemini-4-neon"},
    "adk-flash-lite": {"model": "gemini-3.1-flash-lite"},
    "adk-hydrogen": {"model": "gemini-4-hydrogen"},
}
HARNESS_NOTE = """
## Tools in this harness

Run shell commands with `run_command` (the working directory is this folder), read files with
`read_file`, write files with `write_file` and list files with `list_files`. The pipeline tools are
`render_page`, `check_value` and `write_candidates`. When the work is finished, reply DONE.
"""
PROMPT = "Use the extract-results skill to extract every reported result from the paper in this folder. Follow the skill exactly."
MAX_LLM_CALLS = 300
SESSION_TIMEOUT_S = 3 * 3600


class PaperTools:
    def __init__(self, d: Path, scratch_root: Path):
        self.d = d
        self.scratch_root = scratch_root
        self.state: dict = {}
        self.pending_images: list[bytes] = []
        self.images = True

    def list_files(self, path: str = ".") -> dict:
        """List files under a folder in this directory (recursive, up to 500 entries)."""
        base = hc.inside_path(self.d, path)
        if base is None or not base.is_dir():
            return {"error": f"{path} is not a folder inside this directory"}
        files = [str(f.relative_to(self.d)) for f in sorted(base.rglob("*")) if f.is_file()][:500]
        return {"files": files}

    def read_file(self, path: str, offset: int = 0, limit: int = 60000) -> dict:
        """Read a text file in this directory, from character offset, at most limit characters."""
        p = hc.inside_path(self.d, path)
        if p is None or not p.is_file():
            return {"error": f"no file {path} inside this directory"}
        text = p.read_bytes().decode("utf-8", errors="replace")
        return {"text": text[int(offset): int(offset) + int(limit)], "total_chars": len(text)}

    def write_file(self, path: str, content: str) -> dict:
        """Write a text file in this directory (for example a script in work/)."""
        p = hc.inside_path(self.d, path)
        if p is None or p.name == "candidates.jsonl" or any(p.is_relative_to(self.d.resolve() / n) for n in hc.SANDBOX_READ_ONLY):
            return {"error": f"{path} cannot be written; write inside work/"}
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        return {"written": path, "chars": len(content)}

    def run_command(self, command: str) -> dict:
        """Run a shell command in this directory (Python 3 and pdftotext are installed). Returns exit code, stdout and stderr."""
        return hc.run_command(self.d, command)

    def render_page(self, file: str, page: int) -> dict:
        """Render one page of a PDF in paper/ as an image (150 dpi). The image is shown to you on your next turn."""
        if not self.images:
            return {"error": "this model cannot take images; read the page's text layer with pdftotext instead"}
        data, note = hc.render_page(self.d, file, int(page))
        if data is None:
            return {"error": note}
        self.pending_images.append(data)
        return {"ok": note + "; the image follows"}

    def check_value(self, file: str, value: str, near: str = "") -> dict:
        """Check that a value is printed in a file's text layer, and whether it is printed near a label."""
        return hc.check_value(self.d, file, value, near or None, self.state)

    def write_candidates(self, rows: list[dict] | None = None, file: str = "") -> dict:
        """Validate candidate rows against candidates.schema.json and append the valid ones to candidates.jsonl.
        Pass rows (a list of objects) or file (a JSON Lines file inside this folder). Bad rows come back with a reason."""
        return hc.write_candidates(self.d, rows, file or None, self.state)

    def functions(self) -> list:
        return [self.list_files, self.read_file, self.write_file, self.run_command, self.render_page, self.check_value, self.write_candidates]


class BudgetStop(RuntimeError):
    """Raised before a model call that could take the run past its cap, or after the provider refuses for quota."""


class RunBudget:
    """One run's spend: the ledger when the run started, plus what its live sessions have spent so far.

    Every model call is checked against the cap with a worst-case estimate of that call (the whole
    previous prompt again, uncached and a quarter larger, plus the maximum output), so parallel
    sessions cannot pass the cap between them. A provider quota refusal stops the whole run.
    """

    def __init__(self, spent_at_start: float, cap: float):
        self.base = spent_at_start
        self.cap = cap
        self.live: dict[str, float] = {}
        self.stopped: str | None = None

    def spent(self) -> float:
        return self.base + sum(self.live.values())

    def check(self, model: str, last_prompt_tokens: int, max_output_tokens: int) -> None:
        if self.stopped:
            raise BudgetStop(self.stopped)
        if model not in PRICES:
            return
        worst = cost_usd(model, {"input": int(last_prompt_tokens * 1.25) + 20000, "output": max_output_tokens})
        if self.spent() + worst > self.cap:
            self.stopped = f"the next call could take Gemini spend from {self.spent():.2f} past the cap {self.cap} (worst case USD {worst:.3f})"
            raise BudgetStop(self.stopped)


def is_quota_error(exc: BaseException) -> bool:
    text = f"{type(exc).__name__} {exc}"
    return "RESOURCE_EXHAUSTED" in text or "ResourceExhausted" in text or " 429" in text


async def run_session(d: Path, model: str, scratch_root: Path, prompt: str = PROMPT,
                      instruction: str | None = None, llm: Any = None,
                      max_output_tokens: int = 65536, images: bool = True, budget: RunBudget | None = None,
                      budget_key: str = "") -> tuple[dict, list[dict], list[dict]]:
    """llm, when given, is the model object the agent uses (a LiteLlm for an OpenAI-compatible endpoint); model then only names it."""
    from google.adk.agents import LlmAgent
    from google.adk.agents.run_config import RunConfig
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    tools = PaperTools(d, scratch_root)
    tools.images = images
    log = hc.HookLog(d)
    transcript: list[dict] = []

    def before_tool(tool, args, tool_context):
        name = getattr(tool, "name", str(tool))
        probe = dict(args or {})
        if name in ("read_file", "write_file", "list_files"):
            probe = {"file_path": args.get("path", ".")} if name != "write_file" else {"file_path": args.get("path", "")}
        if name == "run_command":
            probe = {"command": args.get("command", "")}
        allow, reason = log.check(name, probe)
        transcript.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": f"t{len(transcript)}",
                                                                          "name": "Bash" if name == "run_command" else name,
                                                                          "input": {"command": args.get("command")} if name == "run_command" else dict(args or {})}]}})
        if not allow:
            transcript.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": f"t{len(transcript) - 1}", "is_error": True, "content": reason}]}})
            return {"error": f"refused by the harness: {reason}"}
        return None

    def after_tool(tool, args, tool_context, tool_response):
        tid = next((c["id"] for ev in reversed(transcript) if ev["type"] == "assistant" for c in ev["message"]["content"]), "t?")
        transcript.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                                                                    "is_error": bool(isinstance(tool_response, dict) and tool_response.get("error")),
                                                                    "content": json.dumps(tool_response, default=str)[:2000]}]}})
        return None

    last_prompt = {"tokens": len(prompt + (instruction if instruction is not None else hc.SKILL_TEXT + HARNESS_NOTE)) // 3}

    def add_images(callback_context, llm_request):
        if budget is not None:
            budget.check(model, last_prompt["tokens"], max_output_tokens)
        if tools.pending_images:
            parts = [types.Part.from_bytes(data=b, mime_type="image/png") for b in tools.pending_images]
            tools.pending_images.clear()
            llm_request.contents.append(types.Content(role="user", parts=parts))
        return None

    agent = LlmAgent(name="extractor", model=llm if llm is not None else model, instruction=lambda _ctx: instruction if instruction is not None else hc.SKILL_TEXT + HARNESS_NOTE,
                     tools=tools.functions(), before_tool_callback=before_tool, after_tool_callback=after_tool, before_model_callback=add_images,
                     generate_content_config=types.GenerateContentConfig(max_output_tokens=max_output_tokens))
    runner = InMemoryRunner(agent=agent, app_name="mx_adk")
    sess = await runner.session_service.create_session(app_name="mx_adk", user_id="bench")
    usage = collections.Counter()
    meta: dict[str, Any] = {"route": "google-adk LlmAgent, in-process tools and before-tool callback"}
    calls = 0
    t0 = time.perf_counter()
    try:
        async for ev in runner.run_async(user_id="bench", session_id=sess.id,
                                         new_message=types.Content(role="user", parts=[types.Part(text=prompt)]),
                                         run_config=RunConfig(max_llm_calls=MAX_LLM_CALLS)):
            um = ev.usage_metadata
            if um is not None:
                calls += 1
                usage["input"] += um.prompt_token_count or 0
                usage["output"] += um.candidates_token_count or 0
                usage["thoughts"] += um.thoughts_token_count or 0
                usage["cached"] += um.cached_content_token_count or 0
                last_prompt["tokens"] = max(last_prompt["tokens"], um.prompt_token_count or 0)
                if budget is not None and model in PRICES:
                    budget.live[budget_key] = cost_usd(model, usage)
            if ev.content and ev.is_final_response():
                meta["final"] = "".join(p.text or "" for p in ev.content.parts or [])[:500]
        meta["returncode"] = 0
    except Exception as exc:
        meta.update(returncode=1, error=f"{type(exc).__name__}: {str(exc)[:500]}")
        if budget is not None and is_quota_error(exc):
            budget.stopped = f"provider quota refusal: {str(exc)[:200]}"
            meta["quota_stop"] = True
    meta.update(wall_seconds=round(time.perf_counter() - t0, 1), num_turns=calls, usage=dict(usage), model=model,
                usd=round(cost_usd(model, usage), 4) if model in PRICES else None, hook_denials=sum(1 for e in log.events if not e["allow"]), tool_calls=len(log.events),
                candidates_accepted=tools.state.get("accepted", 0), candidates_rejected=tools.state.get("rejected", 0))
    return meta, transcript, log.events


def key_for(arm: str, d: Path) -> str:
    return hc.replay_key(arm, ARMS[arm]["model"], d, PROMPT + HARNESS_NOTE)


def _spent(store: Path) -> float:
    led = store / "spend.jsonl"
    return sum(json.loads(l)["usd"] for l in led.read_text().splitlines() if l.strip()) if led.is_file() else 0.0


async def run_one(arm: str, sid: str, args, sem: asyncio.Semaphore, budget: RunBudget) -> dict:
    d = hc.sealed_dir(args.sealed_root, sid)
    key = key_for(arm, d)
    stored = args.store / "harness2" / key
    if (stored / "meta.json").is_file():
        return {"sid": sid, "replayed": True, **json.loads((stored / "meta.json").read_text())}
    async with sem:
        if budget.stopped:
            return {"sid": sid, "skipped": budget.stopped}
        if budget.spent() >= args.cap:
            return {"sid": sid, "skipped": f"Gemini spend {budget.spent():.2f} reached the cap {args.cap}"}
        hc.reset_outputs(d)
        try:
            meta, transcript, hooks = await asyncio.wait_for(run_session(d, ARMS[arm]["model"], args.sealed_root.parent,
                                                                         budget=budget, budget_key=sid), SESSION_TIMEOUT_S)
        except asyncio.TimeoutError:
            meta, transcript, hooks = {"returncode": -9, "error": "timeout", "usd": 0.0, "usage": {}}, [], []
        with open(args.store / "spend.jsonl", "a") as fh:
            fh.write(json.dumps({"model": ARMS[arm]["model"], "label": f"{arm}:{sid}", "key": key, "usd": meta.get("usd", 0.0), **(meta.get("usage") or {})}) + "\n")
        meta.update(arm=arm, sid=sid, have_candidates=(d / "candidates.jsonl").is_file())
        hc.store_session(args.store, key, d, transcript, hooks, meta)
        hc.reset_outputs(d)
    return {"sid": sid, **meta}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pr = sub.add_parser("run")
    pc = sub.add_parser("convert")
    for x in (pr, pc):
        x.add_argument("--arm", required=True, choices=sorted(ARMS))
        x.add_argument("--sealed-root", type=Path, required=True)
        x.add_argument("--store", type=Path, required=True)
        x.add_argument("--paper", action="append")
    pr.add_argument("--parallel", type=int, default=3)
    pr.add_argument("--cap", type=float, default=150.0)
    pc.add_argument("--out", type=Path, required=True)
    pc.add_argument("--scratch", type=Path, required=True)
    pc.add_argument("--stored-version", help="Find sessions by arm, paper and this tool version instead of by key (for runs made before a key input changed)")
    args = ap.parse_args()
    from common import PAPERS_PATH, load_selected_papers

    papers = load_selected_papers(PAPERS_PATH, split="dev")
    if args.paper:
        order = {s: i for i, s in enumerate(args.paper)}
        papers = sorted([p for p in papers if p["source_id"] in order], key=lambda p: order[p["source_id"]])
    if args.cmd == "run":
        os.environ["GOOGLE_API_KEY"] = read_api_key()
        os.environ.pop("GEMINI_API_KEY", None)

        async def go():
            sem = asyncio.Semaphore(args.parallel)
            budget = RunBudget(_spent(args.store), args.cap)
            for coro in asyncio.as_completed([run_one(args.arm, p["source_id"], args, sem, budget) for p in papers]):
                r = await coro
                print(json.dumps({k: r.get(k) for k in ("sid", "replayed", "returncode", "wall_seconds", "num_turns", "usd", "have_candidates",
                                                        "hook_denials", "candidates_accepted", "candidates_rejected", "error", "skipped")}), flush=True)
        asyncio.run(go())
        return 0
    from model_extract.harness import audit_transcript, convert_stored, write_summary
    summary = []
    for p in papers:
        d = hc.sealed_dir(args.sealed_root, p["source_id"])
        stored = hc.find_stored(args.store, args.arm, p["source_id"], args.stored_version) if args.stored_version else args.store / "harness2" / key_for(args.arm, d)
        summary.append(convert_stored(p, d, stored, audit_transcript, args.out, args.scratch))
    write_summary(args.out, args.arm, summary)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

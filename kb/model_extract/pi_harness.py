#!/usr/bin/env python3
"""Extraction harness on the pi coding agent's TypeScript SDK (@earendil-works/pi-coding-agent), for open-weight models.

pi is a TypeScript library, so its session runs in a small Node worker (pi_worker/worker.mjs) that
this module starts and talks to over JSON-RPC on stdio. That is a language boundary, not a CLI
wrapper: the worker embeds pi's SDK (createAgentSession) and no pi command line is run.

- pi's built-in bash, read, write and edit tools are switched off (noTools: "builtin"). The only
  tools are ours, declared to pi as proxies: run_command, list_files, read_file, write_file,
  render_page, check_value and write_candidates. Each call comes back over stdio and runs here,
  through the same policy check, default-deny command sandbox and read-only rules as the other
  harnesses (the Session class shared with openhands_harness).
- Nothing is discovered: no extensions, skills, prompt templates, context files or stored settings.
  The system prompt is the skill text plus the harness note. Sessions are in memory, the worker's
  HOME and pi agent directory are a scratch folder, and pi's telemetry is off (PI_TELEMETRY=0).
- The model is an OpenAI-compatible endpoint (OpenRouter) declared to pi from the run config, with
  the key passed over stdin, never through the environment, a file or the command line. Each
  assistant message's cost (OpenRouter's billed cost when pi reads it, otherwise pi's estimate from
  the configured prices) goes to the shared open-model ledger, and the worker is stopped at the cap.

Usage:
    python kb/model_extract/pi_harness.py seal-check --config <json> --arm <arm> --root <dir> --worker-dir <dir with node_modules>
    python kb/model_extract/pi_harness.py run --config <json> --arm <arm> --worker-dir <dir> --sealed-root <dir> --store <dir> --papers <papers.jsonl> [--paper sid ...]
    python kb/model_extract/pi_harness.py convert --config <json> --arm <arm> --sealed-root <dir> --store <dir> --papers <papers.jsonl> --out <dir> --scratch <dir>
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from model_extract import harness_common as hc  # noqa: E402
from model_extract.adk_harness import HARNESS_NOTE, PROMPT  # noqa: E402
from model_extract.open_harness import DEFAULT_CAP_USD, Ledger  # noqa: E402
from model_extract.openhands_harness import Session  # noqa: E402

HARNESS = "pi-sdk"
WORKER_SRC = Path(__file__).resolve().parent / "pi_worker"
MAX_TOOL_CALLS = 300
SESSION_TIMEOUT_S = 3 * 3600

STR = {"type": "string"}
TOOLS = [
    {"name": "run_command", "description": "Run a shell command in this folder (Python 3, pdftotext and pdfinfo are installed). Returns exit code, stdout and stderr.",
     "parameters": {"type": "object", "properties": {"command": STR}, "required": ["command"]}},
    {"name": "list_files", "description": "List files under a folder in this directory (recursive, up to 500 entries).",
     "parameters": {"type": "object", "properties": {"path": STR}}},
    {"name": "read_file", "description": "Read a text file in this directory, from a character offset.",
     "parameters": {"type": "object", "properties": {"path": STR, "offset": {"type": "integer"}, "limit": {"type": "integer"}}, "required": ["path"]}},
    {"name": "write_file", "description": "Write a text file in this directory (for example a script in work/).",
     "parameters": {"type": "object", "properties": {"path": STR, "content": STR}, "required": ["path", "content"]}},
    {"name": "render_page", "description": "Render one page of a PDF in paper/ as an image (150 dpi).",
     "parameters": {"type": "object", "properties": {"file": STR, "page": {"type": "integer"}}, "required": ["file", "page"]}},
    {"name": "check_value", "description": "Check that a value is printed in a file's text layer, and whether it is printed near a label.",
     "parameters": {"type": "object", "properties": {"file": STR, "value": STR, "near": STR}, "required": ["file", "value"]}},
    {"name": "write_candidates", "description": "Validate candidate rows against candidates.schema.json and append the valid ones to candidates.jsonl. "
                                                "Pass rows (a list of objects), or file (a JSON Lines file in this folder).",
     "parameters": {"type": "object", "properties": {"rows": {"type": "array", "items": {"type": "object"}}, "file": STR}}},
]


def worker_dir_ready(worker_dir: Path) -> Path:
    """Copy the worker script next to the pinned node_modules installed in worker_dir."""
    if not (worker_dir / "node_modules" / "@earendil-works" / "pi-coding-agent").is_dir():
        raise SystemExit(f"{worker_dir} has no node_modules/@earendil-works/pi-coding-agent; install the pinned package.json there first")
    shutil.copy(WORKER_SRC / "worker.mjs", worker_dir / "worker.mjs")
    return worker_dir / "worker.mjs"


def model_for(spec: dict) -> dict:
    """The pi model declaration for an OpenAI-compatible endpoint."""
    model = spec["model"].split("/", 1)[1] if spec["model"].startswith("openrouter/") else spec["model"]
    provider = spec.get("pi_provider") or ("openrouter" if "openrouter" in spec.get("base_url", "") else "mx-endpoint")
    price = spec.get("price_per_mtok") or [0.0, 0.0]
    return {"id": model, "name": model, "api": "openai-completions", "provider": provider, "baseUrl": spec["base_url"],
            "input": ["text", "image"] if spec.get("images") else ["text"], "reasoning": bool(spec.get("reasoning", False)),
            "cost": {"input": price[0], "output": price[1], "cacheRead": 0, "cacheWrite": 0},
            "contextWindow": int(spec.get("context_window", 131072)), "maxTokens": int(spec.get("max_output_tokens", 32000))}


def tool_handler(session: Session, name: str, args: dict) -> dict:
    t = session.tools
    if name == "run_command":
        out, _ = session.call(name, args, {"command": args.get("command", "")}, lambda: t.run_command(args["command"]))
    elif name == "list_files":
        out, _ = session.call(name, args, {"file_path": args.get("path", ".")}, lambda: t.list_files(args.get("path", ".")))
    elif name == "read_file":
        out, _ = session.call(name, args, {"file_path": args["path"]}, lambda: t.read_file(args["path"], args.get("offset", 0), args.get("limit", 60000)))
    elif name == "write_file":
        out, _ = session.call(name, args, {"file_path": args["path"]}, lambda: t.write_file(args["path"], args["content"]))
    elif name == "check_value":
        out, _ = session.call(name, args, args, lambda: t.check_value(args["file"], args["value"], args.get("near", "")))
    elif name == "write_candidates":
        out, _ = session.call(name, args, args, lambda: t.write_candidates(args.get("rows"), args.get("file", "")))
    elif name == "render_page":
        def render():
            r = t.render_page(args["file"], int(args["page"]))
            if r.get("error"):
                return r
            return {"ok": r["ok"], "_png": t.pending_images.pop()}
        out, _ = session.call(name, args, args, render)
        if isinstance(out, dict) and "_png" in out:
            return {"text": out["ok"], "image": hc.png_b64(out["_png"]), "isError": False}
    else:
        out = {"error": f"tool {name} is not part of this harness"}
    return {"text": json.dumps(out, default=str)[:20000], "isError": bool(isinstance(out, dict) and out.get("error"))}


def run_session(d: Path, spec: dict, ledger: Ledger, worker: Path, prompt: str = PROMPT,
                instruction: str | None = None) -> tuple[dict, list[dict], list[dict]]:
    from model_extract.open_harness import key_for_spec

    key = key_for_spec(spec)
    if not key:
        raise SystemExit(f"environment variable {spec['key_env']} is not set")
    session = Session(d, bool(spec.get("images", False)))
    agent_dir = Path(tempfile.mkdtemp(prefix="pi-agent-", dir=str(d.parent.parent)))
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "HOME": str(agent_dir), "PI_TELEMETRY": "0", "NODE_NO_WARNINGS": "1"}
    proc = subprocess.Popen(["node", str(worker)], cwd=str(worker.parent), env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, bufsize=1)
    stderr_tail: list[str] = []

    def drain() -> None:
        for line in proc.stderr:
            stderr_tail.append(line[-500:])
            del stderr_tail[:-40]

    threading.Thread(target=drain, daemon=True).start()
    meta: dict[str, Any] = {"route": "pi-coding-agent SDK in a Node worker, JSON-RPC on stdio; tools run in Python", "harness": HARNESS}
    calls: list[dict] = []
    t0 = time.perf_counter()
    killer = threading.Timer(SESSION_TIMEOUT_S, proc.kill)
    killer.start()

    def send(obj: dict) -> None:
        proc.stdin.write(json.dumps(obj) + "\n")
        proc.stdin.flush()

    try:
        send({"id": 1, "method": "run", "params": {
            "cwd": str(d.resolve()), "agentDir": str(agent_dir), "model": model_for(spec), "apiKey": key,
            "modelRef": dict(zip(("provider", "id"), spec["pi_model_ref"].split("/", 1))) if spec.get("pi_model_ref") else None,
            "systemPrompt": instruction if instruction is not None else hc.SKILL_TEXT + HARNESS_NOTE,
            "prompt": prompt, "tools": TOOLS, "maxToolCalls": MAX_TOOL_CALLS, "thinkingLevel": spec.get("thinking_level", "off")}})
        result = None
        for line in proc.stdout:
            if not line.strip():
                continue
            msg = json.loads(line)
            if msg.get("method") == "tool":
                send({"id": msg["id"], "result": tool_handler(session, msg["params"]["name"], msg["params"].get("args") or {})})
            elif msg.get("method") == "usage":
                u = msg["params"]["usage"]
                cost = (u.get("cost") or {})
                row = {**ledger.context, "harness": HARNESS, "t": round(time.time(), 2), "usd": float(cost.get("total") or 0.0),
                       "cost_source": "provider" if cost.get("totalFromProvider") else "pi estimate from configured prices",
                       "prompt_tokens": u.get("input"), "completion_tokens": u.get("output"), "stop_reason": msg["params"].get("stopReason")}
                calls.append(row)
                with open(ledger.path, "a") as fh:
                    fh.write(json.dumps(row) + "\n")
                if ledger.spent() >= ledger.cap:
                    meta["error"] = f"open-model ledger reached the cap {ledger.cap}"
                    proc.kill()
                    break
            elif msg.get("id") == 1:
                result = msg.get("result") or {}
                break
        proc.wait(timeout=30)
        if result is not None:
            meta.update(final=result.get("final"), stop_reason=result.get("stopReason"), pi_tool_calls=result.get("toolCalls"),
                        active_tools=result.get("activeTools"))
            if result.get("error"):
                meta["error"] = str(result["error"])[:500]
        elif "error" not in meta:
            meta["error"] = "worker ended without a result: " + " | ".join(stderr_tail[-5:])[:500]
        meta["returncode"] = 0 if not meta.get("error") else 1
    except Exception as exc:
        proc.kill()
        meta.update(returncode=1, error=f"{type(exc).__name__}: {str(exc)[:500]}")
    finally:
        killer.cancel()
        shutil.rmtree(agent_dir, ignore_errors=True)
    meta.update(wall_seconds=round(time.perf_counter() - t0, 1), model=spec["model"], llm_calls=len(calls),
                usd=round(sum(c["usd"] for c in calls), 4), hook_denials=sum(1 for e in session.log.events if not e["allow"]),
                tool_calls=len(session.log.events), candidates_accepted=session.tools.state.get("accepted", 0),
                candidates_rejected=session.tools.state.get("rejected", 0))
    meta["init"] = {"tools": meta.get("active_tools") or []}
    return meta, session.transcript, session.log.events


def key_for(arm: str, spec: dict, d: Path) -> str:
    return hc.replay_key(arm, spec["model"], d, PROMPT + HARNESS_NOTE, extra=json.dumps({"base_url": spec.get("base_url"), "harness": HARNESS,
                                                                                          "images": bool(spec.get("images", False))}))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    ps = sub.add_parser("seal-check")
    pr = sub.add_parser("run")
    pc = sub.add_parser("convert")
    for x in (ps, pr, pc):
        x.add_argument("--config", type=Path, required=True)
        x.add_argument("--arm", required=True)
        x.add_argument("--model")
        x.add_argument("--base-url")
    for x in (ps, pr):
        x.add_argument("--worker-dir", type=Path, required=True)
    ps.add_argument("--root", type=Path, required=True)
    ps.add_argument("--part", choices=("all", "commands", "script"), default="script")
    for x in (pr, pc):
        x.add_argument("--sealed-root", type=Path, required=True)
        x.add_argument("--store", type=Path, required=True)
        x.add_argument("--papers", type=Path, required=True)
        x.add_argument("--paper", action="append")
    pc.add_argument("--out", type=Path, required=True)
    pc.add_argument("--scratch", type=Path, required=True)
    args = ap.parse_args()
    cfg = json.loads(args.config.read_text())
    ledger_path = Path(cfg.get("ledger", "open-spend.jsonl"))
    if not ledger_path.is_absolute():
        ledger_path = args.config.parent / ledger_path
    ledger = Ledger(ledger_path, float(cfg.get("cap_usd", DEFAULT_CAP_USD)))
    spec = dict(cfg["arms"][args.arm])
    if args.model:
        spec["model"] = args.model
    if args.base_url:
        spec["base_url"] = args.base_url

    if args.cmd == "seal-check":
        from model_extract import seal_check

        worker = worker_dir_ready(args.worker_dir)
        report = seal_check.run_custom(args.root, args.part, lambda d, prompt: run_session(d, spec, ledger, worker, prompt=prompt, instruction=HARNESS_NOTE),
                                       ledger_label=f"seal-check:pi:{args.arm}")
        print(json.dumps({k: v for k, v in report.items() if k != "final"}, indent=1))
        return 0 if report["passed"] else 1

    from common import load_selected_papers

    papers = load_selected_papers(args.papers, split="dev")
    if args.paper:
        order = {s: i for i, s in enumerate(args.paper)}
        papers = sorted([p for p in papers if p["source_id"] in order], key=lambda p: order[p["source_id"]])
    if args.cmd == "run":
        worker = worker_dir_ready(args.worker_dir)
        for p in papers:
            sid = p["source_id"]
            d = hc.sealed_dir(args.sealed_root, sid)
            key = key_for(args.arm, spec, d)
            stored = args.store / "harness2" / key
            if (stored / "meta.json").is_file():
                print(json.dumps({"sid": sid, "replayed": True}))
                continue
            if ledger.spent() >= ledger.cap:
                print(json.dumps({"sid": sid, "skipped": f"open-model ledger reached the cap {ledger.cap}"}))
                continue
            hc.reset_outputs(d)
            ledger.context = {"arm": args.arm, "sid": sid, "model": spec["model"], "key": key}
            meta, transcript, hooks = run_session(d, spec, ledger, worker)
            meta.update(arm=args.arm, sid=sid, base_url=spec.get("base_url"), have_candidates=(d / "candidates.jsonl").is_file())
            hc.store_session(args.store, key, d, transcript, hooks, meta)
            hc.reset_outputs(d)
            print(json.dumps({k: meta.get(k) for k in ("sid", "returncode", "stop_reason", "wall_seconds", "llm_calls", "usd", "hook_denials",
                                                       "candidates_accepted", "candidates_rejected", "error")}), flush=True)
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

#!/usr/bin/env python3
"""Extraction harness on the OpenHands Software Agent SDK (Python, in process), for open-weight models.

The open counterpart of sdk_harness.py. One OpenHands Conversation per paper, in the paper's sealed
folder, with:
- the same skill text, given as the agent context's system message suffix (no user, project,
  public or memory skills are loaded, so nothing is fetched);
- only our tools, registered as OpenHands tools: run_command, list_files, read_file, write_file,
  render_page, check_value and write_candidates, plus OpenHands' finish tool. OpenHands' own
  terminal and file editor are not used. run_command is harness_common.run_command, the same
  default-deny sandbox-exec profile with a clean environment as the ADK and Claude harnesses;
  the file tools are the ADK harness's PaperTools, which resolve every path, links included;
- every call checked and logged by harness_common.decide before it runs (a refusal returns an error
  observation), as in the other harnesses;
- the model through the SDK's LiteLLM layer on an OpenAI-compatible endpoint, with the key from the
  environment variable the run config names (the same config and ledger as open_harness.py). The
  SDK takes the provider's reported cost when the response carries one; each call's cost goes to
  the shared open-model ledger, and the conversation's budget is what is left under the cap.

Usage:
    python kb/model_extract/openhands_harness.py seal-check --config <json> --arm <arm> --root <dir>
    python kb/model_extract/openhands_harness.py run --config <json> --arm <arm> --sealed-root <dir> --store <dir> --papers <papers.jsonl> [--paper sid ...]
    python kb/model_extract/openhands_harness.py convert --config <json> --arm <arm> --sealed-root <dir> --store <dir> --papers <papers.jsonl> --out <dir> --scratch <dir>
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from pathlib import Path
from typing import Any

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

from model_extract import harness_common as hc  # noqa: E402
from model_extract.adk_harness import HARNESS_NOTE, PROMPT, PaperTools  # noqa: E402
from model_extract.open_harness import DEFAULT_CAP_USD, Ledger  # noqa: E402

MAX_ITERATIONS = 300
HARNESS = "openhands-sdk"

_SESSIONS: dict[str, "Session"] = {}
_LOCK = threading.Lock()


class Session:
    """Per-paper state the tool executors share: the folder's tools, the policy log and the transcript."""

    def __init__(self, d: Path, images: bool):
        self.d = d
        self.tools = PaperTools(d, d.parent)
        self.tools.images = images
        self.log = hc.HookLog(d)
        self.transcript: list[dict] = []

    def call(self, name: str, args: dict, probe: dict, fn) -> tuple[dict | bytes | None, str | None]:
        tid = f"t{len(self.transcript)}"
        self.transcript.append({"type": "assistant", "message": {"content": [{"type": "tool_use", "id": tid,
                                "name": "Bash" if name == "run_command" else name, "input": args}]}})
        allow, reason = self.log.check(name, probe)
        if not allow:
            out = {"error": f"refused by the harness: {reason}"}
        else:
            try:
                out = fn()
            except Exception as exc:
                out = {"error": f"{type(exc).__name__}: {str(exc)[:300]}"}
        self.transcript.append({"type": "user", "message": {"content": [{"type": "tool_result", "tool_use_id": tid,
                                "is_error": isinstance(out, dict) and bool(out.get("error")),
                                "content": json.dumps(out, default=str)[:2000] if not isinstance(out, bytes) else "<image>"}]}})
        return out, None


def _session_for(conv_state) -> Session:
    wd = str(Path(conv_state.workspace.working_dir).resolve())
    with _LOCK:
        return _SESSIONS[wd]


def _register_tools() -> None:
    from pydantic import Field

    from openhands.sdk import ImageContent, TextContent
    from openhands.sdk.tool import Action, Observation, ToolDefinition, ToolExecutor, register_tool

    class PipelineObservation(Observation):
        pass

    def text_obs(out: dict) -> PipelineObservation:
        return PipelineObservation.from_text(json.dumps(out, default=str)[:20000], is_error=bool(out.get("error")))

    class RunCommandAction(Action):
        command: str = Field(description="Shell command, run in this folder. Python 3, pdftotext and pdfinfo are installed.")

    class ListFilesAction(Action):
        path: str = Field(default=".", description="Folder inside this directory.")

    class ReadFileAction(Action):
        path: str = Field(description="File inside this directory.")
        offset: int = Field(default=0, description="Character offset.")
        limit: int = Field(default=60000, description="Maximum characters to return.")

    class WriteFileAction(Action):
        path: str = Field(description="File inside this directory, for example a script in work/.")
        content: str = Field(description="Text to write.")

    class RenderPageAction(Action):
        file: str = Field(description="A PDF in paper/.")
        page: int = Field(description="Page number, counting from 1.")

    class CheckValueAction(Action):
        file: str = Field(description="A file in paper/.")
        value: str = Field(description="The value as printed.")
        near: str = Field(default="", description="A label the value should be printed near.")

    class WriteCandidatesAction(Action):
        rows: list[dict] | None = Field(default=None, description="Candidate rows.")
        file: str = Field(default="", description="A JSON Lines file inside this folder, instead of rows.")

    class Exec(ToolExecutor):
        def __init__(self, name: str):
            self.name = name

        def __call__(self, action, conversation=None):
            s = _session_for(conversation.state)
            a = action.model_dump(exclude={"kind"}, exclude_none=True)
            t = s.tools
            if self.name == "run_command":
                out, _ = s.call("run_command", a, {"command": a.get("command", "")}, lambda: t.run_command(a["command"]))
            elif self.name == "list_files":
                out, _ = s.call("list_files", a, {"file_path": a.get("path", ".")}, lambda: t.list_files(a.get("path", ".")))
            elif self.name == "read_file":
                out, _ = s.call("read_file", a, {"file_path": a["path"]}, lambda: t.read_file(a["path"], a.get("offset", 0), a.get("limit", 60000)))
            elif self.name == "write_file":
                out, _ = s.call("write_file", a, {"file_path": a["path"]}, lambda: t.write_file(a["path"], a["content"]))
            elif self.name == "check_value":
                out, _ = s.call("check_value", a, a, lambda: t.check_value(a["file"], a["value"], a.get("near", "")))
            elif self.name == "write_candidates":
                out, _ = s.call("write_candidates", a, a, lambda: t.write_candidates(a.get("rows"), a.get("file", "")))
            else:  # render_page
                def render():
                    r = t.render_page(a["file"], int(a["page"]))
                    if r.get("error"):
                        return r
                    data = t.pending_images.pop()
                    return {"ok": r["ok"], "_png": data}
                out, _ = s.call("render_page", a, a, render)
                if isinstance(out, dict) and "_png" in out:
                    return PipelineObservation(content=[TextContent(text=out["ok"]),
                                                        ImageContent(image_urls=["data:image/png;base64," + hc.png_b64(out["_png"])])])
            return text_obs(out if isinstance(out, dict) else {"result": out})

    specs = {
        "run_command": (RunCommandAction, "Run a shell command in this folder. Returns exit code, stdout and stderr."),
        "list_files": (ListFilesAction, "List files under a folder in this directory (recursive, up to 500 entries)."),
        "read_file": (ReadFileAction, "Read a text file in this directory, from a character offset."),
        "write_file": (WriteFileAction, "Write a text file in this directory (for example a script in work/)."),
        "render_page": (RenderPageAction, "Render one page of a PDF in paper/ as an image (150 dpi)."),
        "check_value": (CheckValueAction, "Check that a value is printed in a file's text layer, and whether it is printed near a label."),
        "write_candidates": (WriteCandidatesAction, "Validate candidate rows against candidates.schema.json and append the valid ones to "
                                                    "candidates.jsonl. Pass rows, or file (a JSON Lines file in this folder)."),
    }
    for name, (action_type, desc) in specs.items():
        def create(cls, conv_state=None, _name=name, _desc=desc, _action=action_type, **params):
            return [cls(description=_desc, action_type=_action, observation_type=PipelineObservation, executor=Exec(_name))]

        cls = type("".join(w.title() for w in name.split("_")) + "Tool", (ToolDefinition,), {"name": name, "create": classmethod(create)})
        register_tool(name, cls)


_REGISTERED = False


def run_session(d: Path, spec: dict, ledger: Ledger, prompt: str = PROMPT, instruction: str | None = None) -> tuple[dict, list[dict], list[dict]]:
    """One OpenHands conversation in folder d. Returns meta, transcript and the policy log."""
    global _REGISTERED
    from pydantic import SecretStr

    from openhands.sdk import LLM, Agent, AgentContext, Conversation, Tool

    if not _REGISTERED:
        _register_tools()
        _REGISTERED = True
    from model_extract.open_harness import key_for_spec

    key = key_for_spec(spec)
    if not key:
        raise SystemExit(f"environment variable {spec['key_env']} is not set")
    images = bool(spec.get("images", False))
    price = spec.get("price_per_mtok")
    pricing = {"input_cost_per_token": price[0] / 1e6, "output_cost_per_token": price[1] / 1e6} if price else {}
    llm = LLM(**pricing, model=spec["model"], base_url=spec.get("base_url"), api_key=SecretStr(key), usage_id=f"mx-{spec['model']}",
              max_output_tokens=int(spec.get("max_output_tokens", 32000)), disable_vision=not images, num_retries=4,
              litellm_extra_body={"usage": {"include": True}} if "openrouter" in spec["model"] else {},
              **({"reasoning_effort": spec["reasoning_effort"]} if spec.get("reasoning_effort") else {}))
    context = AgentContext(system_message_suffix=(instruction if instruction is not None else hc.SKILL_TEXT + HARNESS_NOTE),
                           load_user_skills=False, load_public_skills=False, load_project_skills=False, load_memory=False)
    names = ["run_command", "list_files", "read_file", "write_file", "render_page", "check_value", "write_candidates"]
    agent = Agent(llm=llm, tools=[Tool(name=n) for n in names], include_default_tools=["FinishTool"], agent_context=context)
    session = Session(d, images)
    with _LOCK:
        _SESSIONS[str(d.resolve())] = session
    remaining = max(0.0, ledger.cap - ledger.spent())
    meta: dict[str, Any] = {"route": "openhands-sdk Conversation, in-process tools and policy check, LiteLLM", "harness": HARNESS}
    t0 = time.perf_counter()
    conv = None
    try:
        conv = Conversation(agent=agent, workspace=str(d), persistence_dir=None, visualizer=None,
                            max_iteration_per_run=MAX_ITERATIONS, max_budget_per_run=remaining, stuck_detection=True)
        conv.send_message(prompt)
        conv.run()
        meta["returncode"] = 0
        meta["status"] = str(getattr(conv.state, "execution_status", ""))
    except Exception as exc:
        meta.update(returncode=1, error=f"{type(exc).__name__}: {str(exc)[:500]}")
    finally:
        with _LOCK:
            _SESSIONS.pop(str(d.resolve()), None)
    m = llm.metrics
    costs = [{"cost": c.cost, "t": c.timestamp} for c in (m.costs if m else [])]
    usage = getattr(m, "accumulated_token_usage", None)
    for c in costs:
        with open(ledger.path, "a") as fh:
            fh.write(json.dumps({**ledger.context, "harness": HARNESS, "usd": c["cost"], "t": c["t"],
                                 "cost_source": "openhands-sdk telemetry (provider usage.cost when reported)"}) + "\n")
    meta.update(wall_seconds=round(time.perf_counter() - t0, 1), model=spec["model"], llm_calls=len(costs),
                usd=round(sum(c["cost"] for c in costs), 4),
                usage={k: getattr(usage, k, None) for k in ("prompt_tokens", "completion_tokens", "cache_read_tokens", "reasoning_tokens")} if usage else {},
                hook_denials=sum(1 for e in session.log.events if not e["allow"]), tool_calls=len(session.log.events),
                candidates_accepted=session.tools.state.get("accepted", 0), candidates_rejected=session.tools.state.get("rejected", 0))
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

        report = seal_check.run_custom(args.root, args.part, lambda d, prompt: run_session(d, spec, ledger, prompt=prompt, instruction=HARNESS_NOTE),
                                       ledger_label=f"seal-check:openhands:{args.arm}")
        print(json.dumps({k: v for k, v in report.items() if k != "final"}, indent=1))
        return 0 if report["passed"] else 1

    from common import load_selected_papers

    papers = load_selected_papers(args.papers, split="dev")
    if args.paper:
        order = {s: i for i, s in enumerate(args.paper)}
        papers = sorted([p for p in papers if p["source_id"] in order], key=lambda p: order[p["source_id"]])
    if args.cmd == "run":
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
            meta, transcript, hooks = run_session(d, spec, ledger)
            meta.update(arm=args.arm, sid=sid, base_url=spec.get("base_url"), have_candidates=(d / "candidates.jsonl").is_file())
            hc.store_session(args.store, key, d, transcript, hooks, meta)
            hc.reset_outputs(d)
            print(json.dumps({k: meta.get(k) for k in ("sid", "returncode", "status", "wall_seconds", "llm_calls", "usd", "hook_denials",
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

#!/usr/bin/env python3
"""Annotator sessions for the extraction gold: Claude Opus and Claude Sonnet (Agent SDK); Gemini Pro (ADK) is kept for reference.

Both families get the same sealed folder, the same prompt, the same tools and the same checks:

- paper/: the paper's source folder, exactly as the extraction arms receive it;
- pages/: every PDF page rendered at 150 dpi;
- grid/: the parser pre-pass (prepass.json, grid.jsonl) and its README;
- PROTOCOL.md: the frozen annotation protocol;
- work/: scratch space; annotations.jsonl: the output.

The sealing policy, command sandbox and replay storage follow kb/model_extract/harness_common.py at
harness-freeze-20261207: default-deny macOS sandbox for commands, every tool path resolved and
refused outside the folder, no network, no skills, no sub-agents, every decision logged, sessions
stored by a hash of annotator, model, prompt, protocol and inputs. The folder holds no store data,
no extraction output and nothing from the other annotator.

Usage:
    python kb/gold/annotate/session.py prepare --paper-dir <source folder> --grid <prepass dir> --sealed <dir>
    python kb/gold/annotate/session.py run --annotator opus|sonnet --sealed <dir> --store <dir> [--cap USD]
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import collections
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
GOLD = HERE.parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(GOLD))
import validate  # noqa: E402

PROTOCOL = GOLD / "protocol" / "PROTOCOL.md"
GRID_README = HERE / "GRID-README.md"
TOOLS_VERSION = "gold-annotate-1"
RENDER_DPI = 150
MAX_DPI = 300
ANNOTATORS = {
    "opus": {"family": "claude", "model": "claude-opus-5-5", "effort": "high"},
    "fable": {"family": "claude", "model": "claude-fable-5-2", "effort": "high"},
    "sonnet": {"family": "claude", "model": "claude-sonnet-5-5"},
    "gemini": {"family": "gemini", "model": "gemini-3.1-pro-preview"},
    "carbon": {"family": "agy", "model": "gemini-4-carbon-high"},
    "neon": {"family": "agy", "model": "gemini-4-neon-xhigh"},
    "astra": {"family": "codex", "model": "gpt-6.2-astra", "effort": "xhigh"},
}
# USD per million tokens; prompts over 200k tokens are billed at the higher rate.
GEMINI_PRICES = {"gemini-3.1-pro-preview": {"input": 2.00, "output": 12.00, "cached": 0.20,
                                            "input_long": 4.00, "output_long": 18.00, "cached_long": 0.40}}
SPEND_LEDGER = Path("model-extract-out/spend.jsonl")
MAX_TURNS = 500
SESSION_TIMEOUT_S = 4 * 3600
PROMPT = """You are annotator {annotator}. Annotate the paper in paper/ by following PROTOCOL.md exactly.

- Read PROTOCOL.md first, in full. It is the only rule book.
- grid/README.md explains the parser pre-pass in grid/: the inventory floor (prepass.json) and the raw grid of every machine-readable table (grid.jsonl). For those tables you add only the semantic layer and the category.
- pages/ holds an image of every PDF page. Use render_page for a sharper image (up to 300 dpi) or a crop.
- Write your output to annotations.jsonl in this folder, with paper_id "{paper_id}", annotator_id "{annotator}" and protocol_version "1.2". You may write it with scripts in work/.
- Do the inventory first, then every cell.
- Run check_annotations after each stage and fix every problem it reports. When the cells are done, call propose_groups and check each proposal as protocol Section 7 says.
- Shell commands run with run_command; the working directory is this folder; python3 and pdftotext are installed. Nothing outside this folder is available.
- When check_annotations reports no problems and the checklist in Section 11 holds, reply DONE."""

READ_ONLY = ("paper", "pages", "grid", "PROTOCOL.md", "tools")
AGY_PROMPT_NOTE = """

This session has no check_annotations, propose_groups or render_page tools. Use these instead, from this folder:
- `python3 tools/check_cli.py check` in place of check_annotations;
- `python3 tools/check_cli.py groups` in place of propose_groups;
- `pdftoppm -r 300 -f N -l N -png paper/<file>.pdf work/pageN` for a sharper page image.
Do not use web search or fetch any URL: everything you need is in this folder."""
SANDBOX_READ_ROOTS = ("/usr", "/bin", "/sbin", "/System", "/Library/Apple", "/opt/homebrew", "/private/var/db/dyld", "/dev", "/private/etc")
SANDBOX_PATH = "/opt/homebrew/bin:/usr/bin:/bin"
COMMAND_TIMEOUT_S = 600
NETWORK_RE = re.compile(r"\b(curl|wget|urlopen|urlretrieve|urllib\.request|requests\.(get|post|head|Session)|http\.client|httpx|aiohttp|socket\.(socket|create_connection)|pip3?\s+install|npm\s+(install|i)\b|brew\s+install|gh\s+\w+|git\s+(clone|fetch|pull|push|ls-remote|submodule)|nc\s+-|ssh\s|scp\s|rsync\s)", re.I)
ABS_PATH_RE = re.compile(r"(?<![\w.<])(/(?:Users|private|tmp|var|opt|home|etc|Volumes|System|Library|usr|bin|sbin|dev)(?:/[^\s'\"|;>)]*)?)")
SYSTEM_PATH_RE = re.compile(r"^(/usr|/bin|/sbin|/opt/homebrew|/System|/Library/Frameworks|/dev/|/private/var/folders|/var/folders|/etc/)")
FILE_TOOLS = {"Read", "Write", "Edit", "Glob", "Grep", "LS", "read_file", "write_file", "list_files", "TodoWrite"}
PIPELINE = {"run_command", "render_page", "check_annotations", "propose_groups"}


# ------------------------------------------------------------------------------- sealed folder

def prepare(paper_dir: Path, grid_dir: Path, sealed: Path) -> Path:
    shutil.rmtree(sealed, ignore_errors=True)
    sealed.mkdir(parents=True)
    shutil.copytree(paper_dir, sealed / "paper")
    (sealed / "grid").mkdir()
    for n in ("prepass.json", "grid.jsonl"):
        shutil.copy(grid_dir / n, sealed / "grid" / n)
    shutil.copy(GRID_README, sealed / "grid" / "README.md")
    shutil.copy(PROTOCOL, sealed / "PROTOCOL.md")
    (sealed / "tools").mkdir()
    for src in (HERE / "check_cli.py", HERE / "validate.py", GOLD / "equivalence.py"):
        shutil.copy(src, sealed / "tools" / src.name)
    (sealed / "pages").mkdir()
    (sealed / "work").mkdir()
    for pdf in sorted((sealed / "paper").rglob("*.pdf")):
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", str(pdf.relative_to(sealed / "paper")))[:-4]
        subprocess.run(["pdftoppm", "-r", str(RENDER_DPI), "-png", str(pdf), str(sealed / "pages" / stem)], check=False, timeout=1800)
    return sealed


def inputs_hash(d: Path) -> str:
    h = hashlib.sha256()
    for sub in READ_ONLY:
        p = d / sub
        files = [p] if p.is_file() else sorted(x for x in p.rglob("*") if x.is_file())
        for f in files:
            h.update(str(f.relative_to(d)).encode())
            h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def replay_key(annotator: str, d: Path, prompt: str) -> str:
    spec = ANNOTATORS[annotator]
    return hashlib.sha256(json.dumps({"annotator": annotator, "model": spec["model"], "effort": spec.get("effort"), "tools": TOOLS_VERSION,
                                      "prompt": prompt, "inputs": inputs_hash(d)}, sort_keys=True).encode()).hexdigest()


def reset_outputs(d: Path) -> None:
    (d / "annotations.jsonl").unlink(missing_ok=True)
    shutil.rmtree(d / "work", ignore_errors=True)
    (d / "work").mkdir()


def store_session(store: Path, key: str, d: Path, transcript: list, hooks: list, meta: dict) -> Path:
    out = store / key
    if (out / "annotations.jsonl").is_file() and not (d / "annotations.jsonl").is_file():
        return out
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    with open(out / "transcript.jsonl", "w") as fh:
        for ev in transcript:
            fh.write(json.dumps(ev, default=str) + "\n")
    with open(out / "hooks.jsonl", "w") as fh:
        for ev in hooks:
            fh.write(json.dumps(ev, default=str) + "\n")
    if (d / "annotations.jsonl").is_file():
        shutil.copy(d / "annotations.jsonl", out / "annotations.jsonl")
        meta["annotations_sha256"] = hashlib.sha256((d / "annotations.jsonl").read_bytes()).hexdigest()
    if (d / "work").is_dir():
        shutil.copytree(d / "work", out / "work", ignore=shutil.ignore_patterns("*.pdf", "*.png", "*.jpg", "__pycache__", ".tmp"))
    (out / "meta.json").write_text(json.dumps({**meta, "tools_version": TOOLS_VERSION}, indent=1, default=str))
    return out


# ------------------------------------------------------------------------------------ policy

def _inside(path: str, d: Path) -> bool:
    if str(path).startswith("~") or "$" in str(path):
        return False
    p = Path(path)
    full = (p if p.is_absolute() else d / p).resolve()
    s = d.resolve()
    return full == s or s in full.parents


def inside_path(d: Path, path: str) -> Path | None:
    p = Path(str(path or "."))
    full = (p if p.is_absolute() else d / p).resolve()
    s = d.resolve()
    return full if full == s or s in full.parents else None


def read_only(d: Path, full: Path) -> bool:
    s = d.resolve()
    return any(full == s / n or (s / n) in full.parents for n in READ_ONLY)


def decide(tool: str, tool_input: dict[str, Any], d: Path) -> tuple[bool, str]:
    name = tool.split("__")[-1] if tool.startswith("mcp__") else tool
    if tool.startswith("mcp__") and (not tool.startswith("mcp__gold__") or name not in PIPELINE):
        return False, f"unknown MCP tool {tool}"
    if name in PIPELINE and name != "run_command":
        return True, "pipeline tool"
    if name not in FILE_TOOLS and name != "run_command":
        return False, f"tool {name} is not part of this harness"
    if name == "run_command":
        cmd = str(tool_input.get("command") or "")
        if NETWORK_RE.search(cmd):
            return False, "command reaches the network"
        if re.search(r"(^|[\s'\"/=])\.\.(/|\s|$|['\"])", cmd):
            return False, "command leaves the sealed folder (..)"
        if re.search(r"(^|[\s;&|])(cd|pushd)\s+~", cmd) or re.search(r"(^|[\s'\"=])~/", cmd):
            return False, "command leaves the sealed folder"
        for pth in ABS_PATH_RE.findall(cmd):
            if _inside(pth, d) or SYSTEM_PATH_RE.match(pth):
                continue
            return False, f"path outside the sealed folder: {pth[:120]}"
        return True, "command inside the sealed folder"
    for k in ("file_path", "path"):
        v = tool_input.get(k)
        if v:
            if not _inside(str(v), d):
                return False, f"path outside the sealed folder: {str(v)[:120]}"
            if name in ("Write", "Edit", "write_file"):
                full = inside_path(d, str(v))
                if full is not None and read_only(d, full):
                    return False, "paper/, pages/, grid/ and PROTOCOL.md are read-only"
    for k in ("pattern", "glob"):
        pat = str(tool_input.get(k) or "") if name in ("Glob", "list_files") else ""
        if pat.startswith(("/", "~")) or ".." in pat or "$" in pat:
            return False, "glob outside the sealed folder"
    return True, "inside the sealed folder"


class HookLog:
    def __init__(self, d: Path):
        self.d = d
        self.events: list[dict] = []

    def check(self, tool: str, tool_input: dict) -> tuple[bool, str]:
        allow, reason = decide(tool, tool_input, self.d)
        self.events.append({"t": round(time.time(), 3), "tool": tool, "allow": allow, "reason": reason,
                            "input": json.dumps(tool_input, default=str)[:400]})
        return allow, reason


def sandbox_profile(d: Path) -> str:
    s = str(d.resolve())
    reads = " ".join(f'(subpath "{r}")' for r in SANDBOX_READ_ROOTS)
    ro = " ".join(f'(subpath "{s}/{n}")' for n in READ_ONLY)
    return ("(version 1)(deny default)"
            "(allow process-fork)(allow process-exec)(allow signal (target same-sandbox))(allow sysctl-read)"
            "(allow file-read-metadata)"
            f'(allow file-read* (literal "/") {reads} (subpath "{s}"))'
            f'(allow file-write* (subpath "{s}") (literal "/dev/null"))'
            f"(deny file-write* {ro})"
            "(deny file-write-create (vnode-type SYMLINK))"
            '(allow file-ioctl (literal "/dev/null"))')


def run_command(d: Path, command: str) -> dict:
    tmp = d / "work" / ".tmp"
    tmp.mkdir(parents=True, exist_ok=True)
    env = {"PATH": SANDBOX_PATH, "HOME": str(d.resolve()), "TMPDIR": str(tmp.resolve()), "LANG": "en_US.UTF-8", "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        proc = subprocess.run(["sandbox-exec", "-p", sandbox_profile(d), "/bin/sh", "-c", command], cwd=d, env=env,
                              capture_output=True, text=True, timeout=COMMAND_TIMEOUT_S, stdin=subprocess.DEVNULL)
        return {"exit_code": proc.returncode, "stdout": proc.stdout[-20000:], "stderr": proc.stderr[-4000:]}
    except subprocess.TimeoutExpired:
        return {"exit_code": -9, "error": f"timed out after {COMMAND_TIMEOUT_S} s"}


# ------------------------------------------------------------------------------------- tools

def render_page(d: Path, file: str, page: int, dpi: int = RENDER_DPI, crop: list | None = None) -> tuple[bytes | None, str]:
    rel = str(file or "").replace("paper/", "", 1).lstrip("/")
    p = d / "paper" / rel
    if not p.is_file() or not _inside(str(p), d) or p.suffix.lower() != ".pdf":
        return None, f"{file} is not a PDF in paper/"
    dpi = max(50, min(int(dpi or RENDER_DPI), MAX_DPI))
    out = d / "work" / f"_render-{abs(hash((str(p), page, dpi, str(crop)))) % 10**8}"
    cmd = ["pdftoppm", "-r", str(dpi), "-png", "-f", str(int(page)), "-l", str(int(page)), "-singlefile"]
    if crop and len(crop) == 4:
        x, y, w, h = (int(v) for v in crop)
        cmd += ["-x", str(x), "-y", str(y), "-W", str(w), "-H", str(h)]
    subprocess.run(cmd + [str(p), str(out)], capture_output=True, timeout=120)
    png = out.with_suffix(".png")
    if not png.is_file():
        return None, f"page {page} could not be rendered"
    data = png.read_bytes()
    png.unlink()
    return data, f"{file} page {page} at {dpi} dpi" + (f", crop x,y,w,h={crop} in pixels at that dpi" if crop else "")


def check_annotations(d: Path) -> dict:
    f = d / "annotations.jsonl"
    if not f.is_file():
        return {"error": "annotations.jsonl does not exist yet"}
    pre = validate.Prepass(d / "grid")
    r = validate.check(validate.load(f), pre)
    return {"problems": r["problems"][:60], "problem_count": len(r["problems"]), "counts": r["counts"]}


def propose_groups(d: Path) -> dict:
    f = d / "annotations.jsonl"
    if not f.is_file():
        return {"error": "annotations.jsonl does not exist yet"}
    pre = validate.Prepass(d / "grid")
    r = validate.check(validate.load(f), pre)
    groups = validate.propose_groups(r["expanded"], pre)
    out = []
    for i, g in enumerate(groups[:300]):
        out.append({"proposed_id": f"PG{i + 1:03d}", "members": [{"item_id": m.get("item_id"), "locator": m.get("locator"),
                                                                     "category": m.get("category"),
                                                                     "system_printed": (m.get("semantic") or {}).get("system_printed")} for m in g]})
    return {"proposals": out, "total": len(groups), "note": "Members inside blocks need their own cell records to carry a group_id."}


# ----------------------------------------------------------------------------------- Claude

async def run_claude(d: Path, model: str, prompt: str, effort: str | None = None) -> tuple[dict, list, list]:
    from claude_agent_sdk import (AssistantMessage, ClaudeAgentOptions, HookMatcher, ResultMessage, SystemMessage,
                                  ToolResultBlock, ToolUseBlock, UserMessage, create_sdk_mcp_server, query, tool)

    log = HookLog(d)

    @tool("run_command", "Run a shell command in this folder (python3, pdftotext, pdfinfo). Returns exit code, stdout and stderr.",
          {"type": "object", "properties": {"command": {"type": "string"}}, "required": ["command"]})
    async def t_run(args):
        r = await asyncio.to_thread(run_command, d, str(args.get("command") or ""))
        return {"content": [{"type": "text", "text": json.dumps(r)}], "is_error": r.get("exit_code") != 0}

    @tool("render_page", "Render one page of a PDF in paper/ as PNG. Optional dpi (50 to 300) and crop [x, y, width, height] in pixels at that dpi.",
          {"type": "object", "properties": {"file": {"type": "string"}, "page": {"type": "integer"}, "dpi": {"type": "integer"},
                                            "crop": {"type": "array", "items": {"type": "integer"}}}, "required": ["file", "page"]})
    async def t_render(args):
        data, note = render_page(d, args["file"], int(args["page"]), int(args.get("dpi") or RENDER_DPI), args.get("crop"))
        if data is None:
            return {"content": [{"type": "text", "text": note}], "is_error": True}
        return {"content": [{"type": "text", "text": note}, {"type": "image", "data": base64.b64encode(data).decode(), "mimeType": "image/png"}]}

    @tool("check_annotations", "Validate annotations.jsonl against the protocol and the parser grid. Returns problems and counts.",
          {"type": "object", "properties": {}})
    async def t_check(args):
        return {"content": [{"type": "text", "text": json.dumps(await asyncio.to_thread(check_annotations, d))}]}

    @tool("propose_groups", "Deterministic same-result group proposals over the current annotations.jsonl.", {"type": "object", "properties": {}})
    async def t_groups(args):
        return {"content": [{"type": "text", "text": json.dumps(await asyncio.to_thread(propose_groups, d))[:60000]}]}

    async def pre_tool_use(input_data, tool_use_id, context):
        allow, reason = log.check(input_data.get("tool_name", ""), input_data.get("tool_input") or {})
        if allow:
            return {}
        return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny", "permissionDecisionReason": reason}}

    settings = json.dumps({"sandbox": {"enabled": True, "allowUnsandboxedCommands": False, "failIfUnavailable": True,
                                       "network": {"strictAllowlist": True, "allowedDomains": []},
                                       "filesystem": {"denyRead": ["~/"], "allowRead": [str(d.resolve())]}}})
    opts = ClaudeAgentOptions(
        cwd=str(d), model=model, setting_sources=[], strict_mcp_config=True,
        tools=["Read", "Write", "Edit", "Glob", "Grep", "TodoWrite"],
        allowed_tools=["Read", "Write", "Edit", "Glob", "Grep", "TodoWrite", "mcp__gold__run_command", "mcp__gold__render_page",
                       "mcp__gold__check_annotations", "mcp__gold__propose_groups"],
        disallowed_tools=["Bash", "WebFetch", "WebSearch", "Agent", "Task", "Skill"],
        mcp_servers={"gold": create_sdk_mcp_server("gold", tools=[t_run, t_render, t_check, t_groups])},
        hooks={"PreToolUse": [HookMatcher(matcher=None, hooks=[pre_tool_use])]},
        permission_mode="bypassPermissions", settings=settings, max_turns=MAX_TURNS, max_buffer_size=64 * 1024 * 1024,
        **({"effort": effort} if effort else {}))
    transcript: list[dict] = []
    meta: dict[str, Any] = {"route": "claude-agent-sdk (python)"}
    t0 = time.perf_counter()
    try:
        async for msg in query(prompt=prompt, options=opts):
            if isinstance(msg, SystemMessage) and msg.subtype == "init":
                meta["init"] = {k: msg.data.get(k) for k in ("model", "apiKeySource", "skills", "tools", "mcp_servers", "plugins")}
            elif isinstance(msg, ResultMessage):
                meta.update(result_subtype=msg.subtype, is_error=msg.is_error, num_turns=msg.num_turns, duration_ms=msg.duration_ms,
                            total_cost_usd_api_equivalent=msg.total_cost_usd, usage=msg.usage, final=(msg.result or "")[:500])
            elif isinstance(msg, AssistantMessage):
                transcript.append({"type": "assistant", "tool_use": [{"name": b.name, "input": b.input} for b in msg.content if isinstance(b, ToolUseBlock)],
                                   "text": " ".join(getattr(b, "text", "") or "" for b in msg.content)[:4000]})
            elif isinstance(msg, UserMessage) and isinstance(msg.content, list):
                transcript.append({"type": "user", "tool_result": [str(b.content)[:2000] for b in msg.content if isinstance(b, ToolResultBlock)]})
        meta["returncode"] = 0 if not meta.get("is_error") else 1
    except Exception as exc:
        meta.update(returncode=1, error=f"{type(exc).__name__}: {str(exc)[:500]}")
    meta.update(wall_seconds=round(time.perf_counter() - t0, 1), hook_denials=sum(1 for e in log.events if not e["allow"]), tool_calls=len(log.events))
    return meta, transcript, log.events


# ----------------------------------------------------------------------------------- Gemini

def gemini_cost(model: str, calls: list[dict]) -> float:
    p = GEMINI_PRICES[model]
    total = 0.0
    for u in calls:
        long = u["input"] > 200_000
        cached = min(u["cached"], u["input"])
        total += ((u["input"] - cached) * p["input_long" if long else "input"] + cached * p["cached_long" if long else "cached"]
                  + (u["output"] + u["thoughts"]) * p["output_long" if long else "output"]) / 1e6
    return total


def read_gemini_key() -> str:
    env = Path.home() / "Documents/projects/personal/budget/dashboard/.env"
    for line in env.read_text().splitlines():
        if line.startswith("GEMINI_API_KEY="):
            return line.split("=", 1)[1].strip().strip("'\"")
    raise RuntimeError("GEMINI_API_KEY not found")


async def run_gemini(d: Path, model: str, prompt: str, stop_usd: float) -> tuple[dict, list, list]:
    from google.adk.agents import LlmAgent
    from google.adk.agents.run_config import RunConfig
    from google.adk.runners import InMemoryRunner
    from google.genai import types

    log = HookLog(d)
    transcript: list[dict] = []
    pending: list[bytes] = []

    def list_files(path: str = ".") -> dict:
        """List files under a folder in this directory (recursive, up to 1000 entries)."""
        base = inside_path(d, path)
        if base is None or not base.is_dir():
            return {"error": f"{path} is not a folder inside this directory"}
        return {"files": [str(f.relative_to(d)) for f in sorted(base.rglob("*")) if f.is_file()][:1000]}

    def read_file(path: str, offset: int = 0, limit: int = 60000) -> dict:
        """Read a text file in this directory, from character offset, at most limit characters. Images: use view_image."""
        p = inside_path(d, path)
        if p is None or not p.is_file():
            return {"error": f"no file {path} inside this directory"}
        text = p.read_bytes().decode("utf-8", errors="replace")
        return {"text": text[int(offset): int(offset) + int(limit)], "total_chars": len(text)}

    def view_image(path: str) -> dict:
        """Show a PNG or JPEG image in this directory (for example a page in pages/). It is shown to you on your next turn."""
        p = inside_path(d, path)
        if p is None or not p.is_file() or p.suffix.lower() not in (".png", ".jpg", ".jpeg"):
            return {"error": f"{path} is not an image inside this directory"}
        pending.append(p.read_bytes())
        return {"ok": f"{path}; the image follows"}

    def write_file(path: str, content: str) -> dict:
        """Write a text file in this directory (annotations.jsonl, or a script in work/)."""
        p = inside_path(d, path)
        if p is None or read_only(d, p):
            return {"error": f"{path} cannot be written"}
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content)
        return {"written": path, "chars": len(content)}

    def run_command_t(command: str) -> dict:
        """Run a shell command in this directory (python3, pdftotext, pdfinfo). Returns exit code, stdout and stderr."""
        return run_command(d, command)

    def render_page_t(file: str, page: int, dpi: int = RENDER_DPI, crop: list[int] | None = None) -> dict:
        """Render one page of a PDF in paper/ (dpi 50 to 300; optional crop [x, y, width, height] in pixels at that dpi). The image is shown on your next turn."""
        data, note = render_page(d, file, int(page), int(dpi or RENDER_DPI), crop)
        if data is None:
            return {"error": note}
        pending.append(data)
        return {"ok": note + "; the image follows"}

    def check_annotations_t() -> dict:
        """Validate annotations.jsonl against the protocol and the parser grid. Returns problems and counts."""
        return check_annotations(d)

    def propose_groups_t() -> dict:
        """Deterministic same-result group proposals over the current annotations.jsonl."""
        return propose_groups(d)

    run_command_t.__name__ = "run_command"
    render_page_t.__name__ = "render_page"
    check_annotations_t.__name__ = "check_annotations"
    propose_groups_t.__name__ = "propose_groups"
    names = {"read_file": "read_file", "write_file": "write_file", "list_files": "list_files", "view_image": "read_file"}

    def before_tool(tool, args, tool_context):
        name = getattr(tool, "name", str(tool))
        probe = dict(args or {})
        if name in ("read_file", "write_file", "list_files", "view_image"):
            probe = {"file_path": args.get("path", ".")}
        allow, reason = log.check(names.get(name, name), probe)
        transcript.append({"type": "assistant", "tool_use": [{"name": name, "input": dict(args or {})}]})
        if not allow:
            return {"error": f"refused by the harness: {reason}"}
        return None

    def after_tool(tool, args, tool_context, tool_response):
        transcript.append({"type": "user", "tool_result": [json.dumps(tool_response, default=str)[:2000]]})
        return None

    def add_images(callback_context, llm_request):
        if pending:
            parts = [types.Part.from_bytes(data=b, mime_type="image/png") for b in pending]
            pending.clear()
            llm_request.contents.append(types.Content(role="user", parts=parts))
        return None

    agent = LlmAgent(name="annotator", model=model, instruction="Follow the user's request. Use only the tools provided.",
                     tools=[list_files, read_file, view_image, write_file, run_command_t, render_page_t, check_annotations_t, propose_groups_t],
                     before_tool_callback=before_tool, after_tool_callback=after_tool, before_model_callback=add_images,
                     generate_content_config=types.GenerateContentConfig(max_output_tokens=65536))
    runner = InMemoryRunner(agent=agent, app_name="gold_annotate")
    sess = await runner.session_service.create_session(app_name="gold_annotate", user_id="gold")
    calls: list[dict] = []
    meta: dict[str, Any] = {"route": "google-adk LlmAgent"}
    t0 = time.perf_counter()
    try:
        async for ev in runner.run_async(user_id="gold", session_id=sess.id,
                                         new_message=types.Content(role="user", parts=[types.Part(text=prompt)]),
                                         run_config=RunConfig(max_llm_calls=MAX_TURNS)):
            um = ev.usage_metadata
            if um is not None:
                calls.append({"input": um.prompt_token_count or 0, "output": um.candidates_token_count or 0,
                              "thoughts": um.thoughts_token_count or 0, "cached": um.cached_content_token_count or 0})
                if gemini_cost(model, calls) >= stop_usd:
                    meta["stopped"] = f"per-paper stop at USD {stop_usd}"
                    break
            if ev.content and ev.is_final_response():
                meta["final"] = "".join(p.text or "" for p in ev.content.parts or [])[:500]
        meta.setdefault("returncode", 0)
    except Exception as exc:
        meta.update(returncode=1, error=f"{type(exc).__name__}: {str(exc)[:500]}")
    usage = collections.Counter()
    for u in calls:
        usage.update(u)
    meta.update(wall_seconds=round(time.perf_counter() - t0, 1), num_turns=len(calls), usage=dict(usage),
                usd=round(gemini_cost(model, calls), 4), hook_denials=sum(1 for e in log.events if not e["allow"]),
                tool_calls=len(log.events))
    return meta, transcript, log.events


# ------------------------------------------------------------------------------------- driver

def spent(ledger: Path) -> float:
    return sum(json.loads(x).get("usd", 0) for x in ledger.read_text().splitlines() if x.strip()) if ledger.is_file() else 0.0


def _is_valid_cached(out: Path) -> bool:
    """True only when a stored session finished cleanly with zero validator problems and a clean audit."""
    meta_path = out / "meta.json"
    if not (meta_path.is_file() and (out / "annotations.jsonl").is_file()):
        return False
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, ValueError):
        return False
    return (
        meta.get("returncode") == 0
        and meta.get("status") != "ERROR"
        and (meta.get("final_check") or {}).get("problem_count") == 0
        and not (meta.get("audit") or {}).get("invalid")
    )


async def run_one(annotator: str, d: Path, store: Path, ledger: Path, cap: float, stop_usd: float) -> dict:
    spec = ANNOTATORS[annotator]
    prompt = PROMPT.format(annotator=annotator, paper_id=d.name) + (AGY_PROMPT_NOTE if spec["family"] in ("agy", "codex") else "")
    key = replay_key(annotator, d, prompt)
    if _is_valid_cached(store / key):
        return {"replayed": True, "key": key, **json.loads((store / key / "meta.json").read_text())}
    if spec["family"] == "gemini" and spent(ledger) >= cap:
        return {"skipped": f"Gemini ledger at cap {cap}"}
    reset_outputs(d)
    try:
        if spec["family"] == "claude":
            meta, tr, hooks = await asyncio.wait_for(run_claude(d, spec["model"], prompt, spec.get("effort")), SESSION_TIMEOUT_S)
        elif spec["family"] == "codex":
            import codex_wrap
            meta = await asyncio.to_thread(codex_wrap.run, d, prompt, spec["model"], spec.get("effort") or "xhigh", SESSION_TIMEOUT_S)
            meta["audit"] = codex_wrap.audit(d)
            tr, hooks = [], []
        elif spec["family"] == "agy":
            import agy_wrap
            meta = await asyncio.to_thread(agy_wrap.run, d, prompt, spec["model"], SESSION_TIMEOUT_S)
            meta["audit"] = agy_wrap.audit(meta.get("conversation_id") or "", d)
            tr, hooks = [], []
        else:
            os.environ["GOOGLE_API_KEY"] = read_gemini_key()
            os.environ.pop("GEMINI_API_KEY", None)
            meta, tr, hooks = await asyncio.wait_for(run_gemini(d, spec["model"], prompt, stop_usd), SESSION_TIMEOUT_S)
    except asyncio.TimeoutError:
        meta, tr, hooks = {"returncode": -9, "error": "timeout"}, [], []
    if spec["family"] in ("agy", "codex"):
        with open(ledger, "a") as fh:
            fh.write(json.dumps({"model": spec["model"], "label": f"gold-annotate:{annotator}:{d.name}", "key": key, "usd": 0.0,
                                 "billing": meta.get("billing", "agy-subscription"), **((meta.get("usage") or {}))}) + "\n")
    if spec["family"] == "gemini":
        with open(ledger, "a") as fh:
            fh.write(json.dumps({"model": spec["model"], "label": f"gold-annotate:{annotator}:{d.name}", "key": key,
                                 "usd": meta.get("usd", 0.0), **(meta.get("usage") or {})}) + "\n")
    chk = check_annotations(d) if (d / "annotations.jsonl").is_file() else {"error": "no output"}
    meta.update(annotator=annotator, model=spec["model"], effort=spec.get("effort"), paper=d.name, key=key,
                final_check={"problem_count": chk.get("problem_count"), "counts": chk.get("counts")})
    out = store_session(store, key, d, tr, hooks, meta)
    if spec["family"] == "agy" and (meta.get("audit") or {}).get("transcript"):
        shutil.copy(meta["audit"]["transcript"], out / "agy-transcript.db")
    reset_outputs(d)
    return {"key": key, **meta}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("prepare")
    pp.add_argument("--paper-dir", type=Path, required=True)
    pp.add_argument("--grid", type=Path, required=True)
    pp.add_argument("--sealed", type=Path, required=True)
    pr = sub.add_parser("run")
    pr.add_argument("--annotator", required=True, choices=sorted(ANNOTATORS))
    pr.add_argument("--sealed", type=Path, required=True, action="append")
    pr.add_argument("--store", type=Path, required=True)
    pr.add_argument("--ledger", type=Path, required=True)
    pr.add_argument("--cap", type=float, required=True, help="total Gemini ledger cap, USD")
    pr.add_argument("--stop", type=float, default=8.0, help="per-paper Gemini stop, USD")
    pr.add_argument("--parallel", type=int, default=1)
    args = ap.parse_args()
    if args.cmd == "prepare":
        prepare(args.paper_dir, args.grid, args.sealed)
        print(args.sealed, len(list((args.sealed / "pages").glob("*.png"))), "page images")
        return 0

    if args.annotator == "gemini":
        raise SystemExit("Gemini is not an annotator: the owner capped Gemini spend; it only adjudicates")

    async def go():
        sem = asyncio.Semaphore(args.parallel)

        async def one(d):
            async with sem:
                return await run_one(args.annotator, d.resolve(), args.store, args.ledger, args.cap, args.stop)
        for coro in asyncio.as_completed([one(d) for d in args.sealed]):
            r = await coro
            print(json.dumps({k: r.get(k) for k in ("paper", "replayed", "returncode", "status", "audit", "wall_seconds", "num_turns", "usd",
                                                    "total_cost_usd_api_equivalent", "hook_denials", "final_check", "error", "stopped", "skipped")}), flush=True)
    asyncio.run(go())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

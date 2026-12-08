"""Run the Codex CLI (OpenAI, ChatGPT login) under a default-deny macOS sandbox for gold annotation.

macOS cannot nest seatbelt profiles, so codex runs with its own sandbox off
(--dangerously-bypass-approvals-and-sandbox) and this profile is the only boundary:
- reads: the sealed folder, system locations, the codex install, and the parts of ~/.codex codex
  needs to start and authenticate; not AGENTS.md, memories, skills, plugins, rules, earlier
  sessions or histories;
- writes: the sealed folder and codex's caches, logs and state databases;
- network: allowed, because the model runs remotely.
Config isolation: --ignore-user-config (no config.toml, so no MCP servers, notify hook or project
trust list), --ignore-rules, project docs off, --ephemeral (no session files). The JSON event stream
on stdout is the transcript, and audit() reads it. The environment is cleared, so no
OPENAI_API_KEY: codex uses the ChatGPT login in ~/.codex/auth.json, which is never copied or read here.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
from pathlib import Path

HOME = Path.home()
CODEX = Path(shutil.which("codex") or "/opt/homebrew/bin/codex").resolve()
CH = HOME / ".codex"
SYSTEM_READ = ("/usr", "/bin", "/sbin", "/System", "/Library/Apple", "/Library/Preferences", "/opt/homebrew", "/private/var/db",
               "/dev", "/private/etc", "/etc", "/var/folders", "/private/var/folders", "/Library/Keychains", "/System/Library", "/Library/Developer/CommandLineTools", "/System/Volumes/Preboot/Cryptexes")
PRIVATE = ("AGENTS.md", "memories", "memories_1.sqlite", "skills", "plugins", "rules", "sessions", "archived_sessions", "history.jsonl",
           "session_index.jsonl", "attachments", "generated_images", "worktrees", "transcription-history.jsonl", "dictation-history",
           "plans", "goals_1.sqlite", "visualizations", "computer-use", "browser", "automations", "thread_history_1.sqlite",
           "thread_history_1.sqlite-wal", "thread_history_1.sqlite-shm", "pets", "vendor_imports", "config.toml", "node_repl", "code-review-plugin")


def profile(sealed: Path) -> str:
    s = str(sealed.resolve())
    reads = " ".join(f'(subpath "{r}")' for r in SYSTEM_READ)
    deny = " ".join(f'(subpath "{CH / n}")' for n in PRIVATE)
    return ("(version 1)(deny default)"
            "(allow process-fork)(allow process-exec)(allow signal)(allow sysctl-read)(allow sysctl-write)"
            "(allow mach-lookup)(allow mach-register)(allow ipc-posix*)(allow iokit-open)(allow network*)(allow system-socket)"
            "(allow file-read-metadata)(allow file-ioctl)(allow pseudo-tty)"
            f'(allow file-read* (literal "/") {reads} (subpath "{CODEX.parent.parent}") (subpath "{CH}") (subpath "{s}"))'
            f"(deny file-read* {deny})"
            f'(allow file-write* (subpath "{s}") (subpath "{CH}") (literal "/dev/null") (literal "/dev/tty") (literal "/dev/ptmx") (regex #"^/dev/ttys[0-9]+$") (subpath "/private/var/folders") (subpath "/var/folders"))'
            f"(deny file-write* {deny} (literal \"{CH / 'auth.json'}\"))"
            f'(deny file-write* (subpath "{s}/paper") (subpath "{s}/pages") (subpath "{s}/grid") (literal "{s}/PROTOCOL.md") (subpath "{s}/tools"))')


def run(sealed: Path, prompt: str, model: str, effort: str = "xhigh", timeout_s: int = 3 * 3600) -> dict:
    env = {"HOME": str(HOME), "PATH": "/opt/homebrew/bin:/usr/bin:/bin", "LANG": "en_US.UTF-8",
           "TMPDIR": str((sealed / "work" / ".tmp").resolve()), "PYTHONDONTWRITEBYTECODE": "1", "CODEX_HOME": str(CH)}
    (sealed / "work" / ".tmp").mkdir(parents=True, exist_ok=True)
    assert "OPENAI_API_KEY" not in env
    cmd = ["sandbox-exec", "-p", profile(sealed), str(CODEX), "exec", "--json", "--ephemeral", "--ignore-user-config", "--ignore-rules",
           "--skip-git-repo-check", "--dangerously-bypass-approvals-and-sandbox", "-C", str(sealed.resolve()), "-m", model,
           "-c", f"model_reasoning_effort={json.dumps(effort)}", "-c", "project_doc_max_bytes=0", "-c", "mcp_servers={}",
           "-c", "tools.web_search=false", "-c", "web_search=\"disabled\"", "-"]
    t0 = time.perf_counter()
    try:
        proc = subprocess.run(cmd, cwd=sealed, env=env, input=prompt, capture_output=True, text=True, timeout=timeout_s)
        out, err, rc = proc.stdout, proc.stderr, proc.returncode
    except subprocess.TimeoutExpired as e:
        out, err, rc = (e.stdout or b"").decode() if isinstance(e.stdout, bytes) else (e.stdout or ""), "timeout", -9
    (sealed / "work" / "codex-events.jsonl").write_text(out)
    events = []
    for line in out.splitlines():
        try:
            events.append(json.loads(line))
        except json.JSONDecodeError:
            pass
    usage = {}
    final = ""
    for e in events:
        if e.get("type") == "turn.completed":
            usage = e.get("usage") or usage
        item = e.get("item") or {}
        if item.get("type") == "agent_message":
            final = item.get("text") or final
    return {"returncode": rc, "wall_seconds": round(time.perf_counter() - t0, 1), "usage": usage, "response": final[:2000],
            "events": len(events), "stderr_tail": err[-3000:], "billing": "chatgpt-subscription", "transcript": "work/codex-events.jsonl"}


WEB = re.compile(r"web_search|web\.run|open_url|browser|fetch_url", re.I)
NET_VERB = re.compile(r"\b(curl|wget|urlopen|urlretrieve|requests\.|http\.client|httpx|aiohttp|socket|fetch)\b", re.I)
URL = re.compile(r"https?://[^\s\"'<>\\]+")


def audit(sealed: Path, events_text: str | None = None) -> dict:
    """Web tool calls, network commands naming a URL, and command paths outside the folder."""
    text = events_text if events_text is not None else (sealed / "work" / "codex-events.jsonl").read_text()
    web, net, outside, loaded = [], [], [], []
    s = str(sealed.resolve())
    for line in text.splitlines():
        try:
            e = json.loads(line)
        except json.JSONDecodeError:
            continue
        item = e.get("item") or {}
        t = item.get("type") or e.get("type") or ""
        if WEB.search(t):
            web.append(t)
        if t == "mcp_tool_call":
            loaded.append(item.get("server") or "mcp")
        if t == "command_execution":
            c = str(item.get("command") or "")
            if URL.search(c) and NET_VERB.search(c):
                net.append(c[:300])
            if ".codex" in c or ".gemini" in c:
                net.append("touches agent state: " + c[:250])
            for p in re.findall(r"(/(?:Users|private|tmp|var|opt|home|Volumes)[^\s'\"|;>)]*)", c):
                if not p.startswith((s, "/opt/homebrew", "/usr")):
                    outside.append(p)
    reasons = (["web tool call"] if web else []) + (["network command naming a URL"] if net else []) + (["MCP tool call"] if loaded else [])
    return {"web_tool_calls": web[:20], "network_commands": net[:20], "mcp_calls": loaded[:20], "command_paths_outside": sorted(set(outside))[:30],
            "invalid": bool(reasons), "reasons": reasons}

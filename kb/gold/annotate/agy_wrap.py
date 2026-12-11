"""Run the Antigravity CLI (agy) under a default-deny macOS sandbox for gold annotation and adjudication.

agy cannot seal itself, so the whole process runs under sandbox-exec:
- reads: the sealed folder, system locations, the agy binary, and agy's own state under
  ~/.gemini, except its earlier conversations, brain, history, knowledge and summaries, and except
  ~/.gemini/.env (which holds an API key: without it agy cannot bill the API);
- writes: the sealed folder and agy's state directory;
- network: allowed, because the model runs remotely. The transcript audit (audit_agy) catches any
  web fetch of other sources.
The environment is cleared: no GEMINI_API_KEY or GOOGLE_API_KEY, so agy runs on the owner's
subscription login.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import time
from pathlib import Path

HOME = Path.home()
AGY = HOME / ".local/bin/agy"
GEM = HOME / ".gemini"
STATE = GEM / "antigravity-cli"
SYSTEM_READ = ("/usr", "/bin", "/sbin", "/System", "/Library/Apple", "/Library/Preferences", "/opt/homebrew", "/private/var/db",
               "/dev", "/private/etc", "/etc", "/var/folders", "/private/var/folders", "/Library/Keychains", "/System/Library")
# agy state it must not read back: other sessions' work.
# conversations/ and brain/ hold one entry per session: agy may open its own by its unguessable id,
# but may not list either directory, so it cannot find another session's files.
UNLISTABLE = ("conversations", "brain")
PRIVATE_STATE = ("history.jsonl", "knowledge", "annotations", "implicit", "scratch",
                 "conversation_summaries.db", "conversation_summaries.db-wal", "conversation_summaries.db-shm",
                 "jetbox_summaries_proto.pb", "persistent_terminals", "log")


def profile(sealed: Path) -> str:
    s = str(sealed.resolve())
    reads = " ".join(f'(subpath "{r}")' for r in SYSTEM_READ)
    deny_state = " ".join(f'(subpath "{STATE / n}")' if not n.endswith((".jsonl", ".db", ".pb", "-wal", "-shm")) else f'(literal "{STATE / n}")'
                          for n in PRIVATE_STATE)
    return ("(version 1)(deny default)"
            "(allow process-fork)(allow process-exec)(allow signal)(allow sysctl-read)(allow sysctl-write)"
            "(allow mach-lookup)(allow mach-register)(allow ipc-posix*)(allow iokit-open)(allow network*)(allow system-socket)"
            "(allow file-read-metadata)(allow file-ioctl)(allow pseudo-tty)"
            f'(allow file-read* (literal "/") {reads} (literal "{AGY}") (subpath "{GEM}") (subpath "{HOME}/Library/Keychains") (subpath "{s}"))'
            + "".join(f'(deny file-read-data (literal "{STATE / n}"))' for n in UNLISTABLE) +
            f'(deny file-read* (literal "{GEM / ".env"}") (subpath "{GEM / "antigravity-backup"}") (subpath "{GEM / "antigravity-browser-profile"}") {deny_state})'
            f'(allow file-write* (subpath "{s}") (subpath "{STATE}") (literal "/dev/null") (literal "/dev/tty") (literal "/dev/ptmx") (regex #"^/dev/ttys[0-9]+$") (subpath "/private/var/folders") (subpath "/var/folders"))'
            f'(deny file-write* (subpath "{s}/paper") (subpath "{s}/pages") (subpath "{s}/grid") (literal "{s}/PROTOCOL.md") (subpath "{s}/tools"))')


def run(sealed: Path, prompt: str, model: str, timeout_s: int = 3 * 3600) -> dict:
    env = {"HOME": str(HOME), "PATH": "/opt/homebrew/bin:/usr/bin:/bin", "LANG": "en_US.UTF-8",
           "TMPDIR": str((sealed / "work" / ".tmp").resolve()), "PYTHONDONTWRITEBYTECODE": "1"}
    (sealed / "work" / ".tmp").mkdir(parents=True, exist_ok=True)
    assert not any(k in env for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY"))
    t0 = time.perf_counter()
    proc = subprocess.run(["sandbox-exec", "-p", profile(sealed), str(AGY), "-p", prompt, "--model", model,
                           "--dangerously-skip-permissions", "--output-format", "json", "--print-timeout", f"{timeout_s}s"],
                          cwd=sealed, env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=timeout_s + 300)
    secs = round(time.perf_counter() - t0, 1)
    try:
        meta = json.loads(proc.stdout.strip().splitlines()[-1]) if proc.stdout.strip() else {}
    except (json.JSONDecodeError, IndexError):
        meta = {"unparsed": proc.stdout[-2000:]}
    meta.update(wall_seconds=secs, returncode=proc.returncode, stderr_tail=proc.stderr[-3000:], billing="agy-subscription")
    return meta


def transcript_path(conversation_id: str) -> Path | None:
    if not conversation_id:
        return None
    for p in (STATE / "conversations").glob(f"{conversation_id}*"):
        return p
    return None


FETCH_RE = re.compile(r"(https?://[^\s\"'<>\\]+)", re.I)
BAD_HOST = re.compile(r"github\.com|githubusercontent|rewire|doi\.org|ncbi\.nlm|europepmc|biorxiv|medrxiv|arxiv\.org|nature\.com|"
                      r"springer|elsevier|sciencedirect|oup\.com|academic\.oup|wiley|mdpi|frontiersin|plos|acs\.org|cell\.com|zenodo|figshare|pubmed", re.I)


WEB_TOOLS = re.compile(r"(read_url_content|read_url|search_web|web_search|web_fetch|fetch_and_analyze|open_browser_url|browser_[a-z_]+)")


NET_VERB = re.compile(r"\b(curl|wget|urlopen|urlretrieve|requests\.|http\.client|httpx|aiohttp|socket|fetch)\b", re.I)


def steps_text(db: Path) -> list[str]:
    import sqlite3
    con = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
    try:
        # step_type 14 is the user turn, which carries agy's permission list of every tool name.
        return [(r[0] or b"").decode("latin-1") for r in con.execute("select step_payload from steps where step_type != 14 order by idx")]
    finally:
        con.close()


def audit(conversation_id: str, sealed: Path) -> dict:
    """Tool calls in an agy transcript (the steps table, not the tool definitions). A web tool call,
    or a URL to a source host in any tool call, makes the paper invalid; paths outside the folder
    are listed."""
    p = transcript_path(conversation_id)
    if p is None or p.stat().st_size == 0:
        return {"transcript": None, "invalid": True, "reasons": ["transcript not found"]}
    steps = steps_text(p)
    web = [m.group(0) for t in steps for m in WEB_TOOLS.finditer(t)]
    # URLs inside files the session read (command output, file contents) are paper content, not
    # fetches. A fetch is a web tool call, or a command line that names a URL with a network verb.
    commands = [m for t in steps for m in re.findall(r'"CommandLine":"((?:[^"\\]|\\.)*)"', t)]
    urls = [c[:300] for c in commands if FETCH_RE.search(c) and NET_VERB.search(c)]
    tool_paths = [m for t in steps for m in re.findall(r'"(?:Path|AbsolutePath|path|file_path|Cwd|DirectoryPath)":"([^"]+)"', t)]
    own = str(STATE / "brain" / conversation_id)
    outside = sorted({x for x in tool_paths if x.startswith("/") and not x.startswith((str(sealed.resolve()), str(sealed), own))})
    reasons = (["web tool call"] if web else []) + (["network command naming a URL"] if urls else [])
    return {"transcript": str(p), "steps": len(steps), "web_tool_calls": web[:20], "source_urls": sorted(set(urls))[:20],
            "tool_paths_outside": outside[:30], "invalid": bool(reasons), "reasons": reasons}

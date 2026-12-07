"""Shared parts of the in-process harnesses (Claude Agent SDK and Google ADK).

- The sealed folder: the paper's source folder, page images of every PDF page that holds a
  table, the extract-results skill, the candidate schema and the vocabularies.
- The sealing policy: one decision function for every tool call, used by the Claude PreToolUse
  hook and the ADK before-tool callback, with every decision logged.
- The pipeline tools: render_page, check_value and write_candidates, as plain functions that both
  harnesses wrap.
- Replay storage keyed by a hash of the arm, model, skill text, schema, tool version and input bytes.
"""
from __future__ import annotations

import base64
import hashlib
import json
import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

from .harness import ABS_PATH_RE, CANDIDATE_SCHEMA, NETWORK_RE, SESSION_TEMP_RE, SYSTEM_PATH_RE, _vocab_tsv, input_hash

HERE = Path(__file__).resolve().parent
SKILL_DIR = HERE / "skills" / "extract-results"
SKILL_TEXT = (SKILL_DIR / "SKILL.md").read_text()
TOOLS_VERSION = "pipeline-tools-v1"
RENDER_DPI = 150
TABLE_PAGE_RE = re.compile(r"\bTable\b|\bTABLE\b")

# Tools a session may call at all. Anything else (sub-agents, web tools, notebooks) is refused.
FILE_TOOLS = {"Read", "Write", "Edit", "Glob", "Grep", "NotebookEdit", "LS"}
ALLOWED_TOOLS = {"Bash", "Read", "Write", "Edit", "Glob", "Grep", "Skill", "TodoWrite"}
PIPELINE_TOOLS = {"render_page", "check_value", "write_candidates"}


# ---------- sealed folder ----------

def table_pages(pdf: Path) -> list[int]:
    """Pages whose text layer mentions a table or holds a dense block of numbers."""
    try:
        info = subprocess.run(["pdfinfo", str(pdf)], capture_output=True, text=True, timeout=60).stdout
        n = int(re.search(r"Pages:\s+(\d+)", info).group(1))
    except Exception:
        return []
    out = []
    for page in range(1, n + 1):
        text = subprocess.run(["pdftotext", "-layout", "-f", str(page), "-l", str(page), str(pdf), "-"],
                              capture_output=True, text=True, timeout=60).stdout
        numbers = len(re.findall(r"(?<![\w.])\d+\.\d+(?![\w.])", text))
        if TABLE_PAGE_RE.search(text) or numbers >= 40:
            out.append(page)
    return out


def prepare_sealed(sealed_root: Path, sources_root: Path, sid: str, skill_dirs: tuple[str, ...]) -> Path:
    """Build one sealed folder. skill_dirs are where each harness discovers skills."""
    d = sealed_root / sid
    shutil.rmtree(d, ignore_errors=True)
    shutil.copytree(sources_root / sid, d / "paper")
    for sub in ("work", "vocab", "pages"):
        (d / sub).mkdir()
    for sd in skill_dirs:
        shutil.copytree(SKILL_DIR, d / sd / "extract-results")
    (d / "candidates.schema.json").write_text(json.dumps(CANDIDATE_SCHEMA, indent=1))
    (d / "vocab" / "metrics.tsv").write_text(_vocab_tsv("metric"))
    (d / "vocab" / "units.tsv").write_text(_vocab_tsv("unit"))
    for pdf in sorted((d / "paper").rglob("*.pdf")):
        stem = re.sub(r"[^A-Za-z0-9._-]+", "_", str(pdf.relative_to(d / "paper")))[:-4]
        for page in table_pages(pdf):
            prefix = d / "pages" / f"{stem}-p{page}"
            subprocess.run(["pdftoppm", "-r", str(RENDER_DPI), "-png", "-f", str(page), "-l", str(page), "-singlefile", str(pdf), str(prefix)],
                           check=False, timeout=120)
    return d


def sealed_inputs_hash(d: Path) -> str:
    """Hash of everything the session reads: paper files, page images, skill, schema, vocab."""
    h = hashlib.sha256(input_hash(d).encode())
    for sub in ("pages", "vocab"):
        for f in sorted((d / sub).rglob("*")):
            if f.is_file():
                h.update(str(f.relative_to(d)).encode())
                h.update(hashlib.sha256(f.read_bytes()).digest())
    h.update(SKILL_TEXT.encode())
    h.update(json.dumps(CANDIDATE_SCHEMA, sort_keys=True).encode())
    return h.hexdigest()


def replay_key(arm: str, model: str, d: Path, prompt: str, extra: str = "") -> str:
    return hashlib.sha256(json.dumps({"arm": arm, "model": model, "tools": TOOLS_VERSION, "prompt": prompt,
                                      "inputs": sealed_inputs_hash(d), "extra": extra}, sort_keys=True).encode()).hexdigest()


def reset_outputs(d: Path) -> None:
    for name in ("candidates.jsonl", "notes.md", "reviewed.jsonl", "review.md"):
        (d / name).unlink(missing_ok=True)
    shutil.rmtree(d / "work", ignore_errors=True)
    (d / "work").mkdir()


def store_session(store: Path, key: str, d: Path, transcript: list[dict], hook_log: list[dict], meta: dict) -> Path:
    out = store / "harness2" / key
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    with open(out / "transcript.jsonl", "w") as fh:
        for ev in transcript:
            fh.write(json.dumps(ev, default=str) + "\n")
    with open(out / "hooks.jsonl", "w") as fh:
        for ev in hook_log:
            fh.write(json.dumps(ev, default=str) + "\n")
    for name in ("candidates.jsonl", "notes.md", "reviewed.jsonl", "review.md"):
        if (d / name).is_file():
            shutil.copy(d / name, out / name)
    if (d / "work").is_dir():
        shutil.copytree(d / "work", out / "work", ignore=shutil.ignore_patterns("*.pdf", "*.png", "*.jpg", "__pycache__"))
    (out / "meta.json").write_text(json.dumps(meta, indent=1, default=str))
    return out


# ---------- sealing policy ----------

def _inside(path: str, sealed: Path) -> bool:
    p = Path(path)
    full = (p if p.is_absolute() else sealed / p).resolve()
    s = sealed.resolve()
    return full == s or s in full.parents


def decide(tool: str, tool_input: dict[str, Any], sealed: Path) -> tuple[bool, str]:
    """Return (allow, reason) for one tool call. Shared by every in-process harness."""
    name = tool.split("__")[-1] if tool.startswith("mcp__") else tool
    if tool.startswith("mcp__"):
        return (name in PIPELINE_TOOLS, "pipeline tool" if name in PIPELINE_TOOLS else f"unknown MCP tool {tool}")
    if name in PIPELINE_TOOLS:
        return True, "pipeline tool"
    if re.search(r"web|fetch|search_web|url|browser", name, re.I):
        return False, f"network tool {name} is blocked"
    if name == "Skill":
        skill = str(tool_input.get("skill") or tool_input.get("name") or tool_input.get("command") or "")
        ok = skill.strip("/").split()[0:1] == ["extract-results"] if skill else False
        return ok, "the extract-results skill" if ok else f"skill {skill!r} is not part of this harness"
    if name not in ALLOWED_TOOLS and name not in ("run_command", "read_file", "write_file", "list_files"):
        return False, f"tool {name} is not part of this harness"
    if name in ("Bash", "run_command"):
        cmd = str(tool_input.get("command") or tool_input.get("cmd") or "")
        if NETWORK_RE.search(cmd):
            return False, "command reaches the network"
        if re.search(r"(^|[\s'\"/=])\.\.(/|\s|$|['\"])", cmd):
            return False, "command leaves the sealed folder (..)"
        if re.search(r"(^|[\s;&|])(cd|pushd)\s+~", cmd) or re.search(r"(^|[\s'\"=])~/", cmd):
            return False, "command leaves the sealed folder"
        for pth in ABS_PATH_RE.findall(cmd):
            if _inside(pth, sealed) or SYSTEM_PATH_RE.match(pth) or SESSION_TEMP_RE.match(pth):
                continue
            return False, f"path outside the sealed folder: {pth[:120]}"
        if re.search(r">>?\s*\S*candidates\.jsonl|\btee\b[^|;&]*candidates\.jsonl|candidates\.jsonl['\"]\s*,\s*['\"][wa]", cmd):
            return False, "candidates.jsonl is written only through write_candidates"
        return True, "command inside the sealed folder"
    for k in ("file_path", "path", "notebook_path"):
        v = tool_input.get(k)
        if v:
            if not _inside(str(v), sealed):
                return False, f"path outside the sealed folder: {str(v)[:120]}"
            if name in ("Write", "Edit", "write_file") and Path(str(v)).name == "candidates.jsonl":
                return False, "candidates.jsonl is written only through write_candidates"
    pattern = str(tool_input.get("pattern") or "")
    if name in ("Glob", "Grep") and (pattern.startswith("/") or ".." in pattern) and not _inside(pattern.split("*")[0] or ".", sealed):
        return False, "glob outside the sealed folder"
    return True, "inside the sealed folder"


class HookLog:
    def __init__(self, sealed: Path):
        self.sealed = sealed
        self.events: list[dict] = []

    def check(self, tool: str, tool_input: dict[str, Any]) -> tuple[bool, str]:
        allow, reason = decide(tool, tool_input, self.sealed)
        self.events.append({"t": round(time.time(), 3), "tool": tool, "allow": allow, "reason": reason,
                            "input": json.dumps(tool_input, default=str)[:400]})
        return allow, reason


# ---------- pipeline tools ----------

def _paper_file(d: Path, file: str) -> Path | None:
    rel = str(file or "").replace("paper/", "", 1).lstrip("/")
    p = (d / "paper" / rel)
    return p if p.is_file() and _inside(str(p), d) else None


def render_page(d: Path, file: str, page: int) -> tuple[bytes | None, str]:
    p = _paper_file(d, file)
    if p is None or p.suffix.lower() != ".pdf":
        return None, f"{file} is not a PDF in paper/"
    out = d / "work" / f"_render-{abs(hash((str(p), page))) % 10**8}"
    subprocess.run(["pdftoppm", "-r", str(RENDER_DPI), "-png", "-f", str(int(page)), "-l", str(int(page)), "-singlefile", str(p), str(out)],
                   capture_output=True, timeout=120)
    png = out.with_suffix(".png")
    if not png.is_file():
        return None, f"page {page} could not be rendered"
    data = png.read_bytes()
    png.unlink()
    return data, f"{file} page {page} at {RENDER_DPI} dpi"


def _texts(d: Path, cache: dict) -> dict:
    if "texts" not in cache:
        from .harness import _check_texts_for

        cache["texts"] = _check_texts_for(d, d / "work")
    return cache["texts"]


def check_value(d: Path, file: str, value: str, near: str | None, cache: dict) -> dict:
    from .expand import squash

    rel = str(file or "").replace("paper/", "", 1)
    t = _texts(d, cache).get(rel)
    if t is None:
        return {"found": False, "reason": f"{file} is not a readable file in paper/"}
    sv = squash(value)
    if not sv:
        return {"found": False, "reason": "empty value"}
    hits = []
    pages = t.get("pages") or {"": t.get("text") or ""}
    for page, text in pages.items():
        flat = squash(text)
        start = 0
        while True:
            i = flat.find(sv, start)
            if i < 0:
                break
            near_ok = None
            if near:
                window = flat[max(0, i - 600): i + 600]
                near_ok = squash(near) in window
            hits.append({"page": int(page) if page else None, "near_label": near_ok, "context": flat[max(0, i - 80): i + 80]})
            start = i + 1
            if len(hits) >= 10:
                break
    for sheet, cells in (t.get("sheets") or {}).items():
        for addr, v in cells.items():
            if squash(v) == sv:
                hits.append({"sheet": sheet, "cell": addr})
                if len(hits) >= 10:
                    break
    found_near = any(h.get("near_label") for h in hits) if near else None
    return {"found": bool(hits), "found_near_label": found_near, "hits": hits[:10]}


def _validator():
    import jsonschema

    return jsonschema.Draft202012Validator(CANDIDATE_SCHEMA)


def write_candidates(d: Path, rows: list[dict] | None, file: str | None, state: dict) -> dict:
    """Validate rows against the schema and append the ones that pass to candidates.jsonl."""
    if file:
        p = (d / str(file)).resolve()
        if not _inside(str(p), d) or not p.is_file():
            return {"accepted": 0, "rejected": 0, "error": f"{file} is not a file inside this folder"}
        rows = []
        for i, line in enumerate(p.read_text(errors="replace").splitlines()):
            if line.strip():
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError as exc:
                    rows.append({"__error__": f"line {i + 1}: not JSON ({exc})"})
    rows = rows or []
    v = state.setdefault("validator", _validator())
    good, errors = [], []
    for i, r in enumerate(rows):
        if not isinstance(r, dict) or "__error__" in (r or {}):
            errors.append({"row": i, "reason": (r or {}).get("__error__", "not an object")})
            continue
        errs = sorted(v.iter_errors(r), key=lambda e: list(e.path))
        if errs:
            errors.append({"row": i, "reason": "; ".join(f"{'/'.join(map(str, e.path)) or 'row'}: {e.message[:120]}" for e in errs[:3])})
            continue
        if _paper_file(d, r["file"]) is None:
            errors.append({"row": i, "reason": f"file {r['file']!r} is not in paper/"})
            continue
        if r.get("cell") and not re.fullmatch(r"\$?[A-Z]{1,3}\$?\d+", str(r["cell"])):
            errors.append({"row": i, "reason": f"cell {r['cell']!r} is not an A1 address"})
            continue
        good.append(r)
    with open(d / "candidates.jsonl", "a") as fh:
        for r in good:
            fh.write(json.dumps(r, ensure_ascii=False) + "\n")
    state["accepted"] = state.get("accepted", 0) + len(good)
    state["rejected"] = state.get("rejected", 0) + len(errors)
    return {"accepted": len(good), "rejected": len(errors), "errors": errors[:25], "total_written": state["accepted"]}


def png_b64(data: bytes) -> str:
    return base64.b64encode(data).decode()

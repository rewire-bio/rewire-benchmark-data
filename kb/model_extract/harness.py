#!/usr/bin/env python3
"""Run a coding-agent harness (Claude Code headless or agy) per paper in a sealed directory.

Usage:
    python kb/model_extract/harness.py prepare --sealed-root <dir>
    python kb/model_extract/harness.py run --arm claude-opus|claude-sonnet|agy-flash|review-<arm> --sealed-root <dir> --store <dir> --out <dir> [--paper sid ...] [--parallel 3]
    python kb/model_extract/harness.py convert --arm <arm> --sealed-root <dir> --store <dir> --out <dir>

prepare builds one sealed directory per development paper from the paper's source folder (made by
build_source_folders.py, the boundary with the collection stage), plus the instructions, the
output schema and the metric and unit vocabularies. Nothing from the store's records, the gold
or the repository goes in.

run starts one session per paper with the working directory set to that paper's directory,
network blocked and reads outside the directory denied (Claude Code: sandbox plus permission
rules; agy: instructions only, then the audit), and stores the transcript, the scripts the agent
wrote, notes.md and candidates.jsonl under a key made from the arm, the instructions and the
input bytes. A rerun replays from the store.

convert audits each stored transcript, runs the value check against the files the paper received,
and writes papers/<sid>.json in the shape score.py reads.
"""
from __future__ import annotations

import argparse
import collections
import concurrent.futures
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path
from typing import Any

KB = Path(__file__).resolve().parents[1]
for p in (KB / "benchmark", KB):
    if str(p) not in sys.path:
        sys.path.insert(0, str(p))

HERE = Path(__file__).resolve().parent
INSTRUCTIONS = (HERE / "harness_instructions.md").read_text()
REVIEW_INSTRUCTIONS = (HERE / "harness_review_instructions.md").read_text() if (HERE / "harness_review_instructions.md").is_file() else ""
HARNESS_VERSION = "harness-v1"
SESSION_TIMEOUT_S = 3 * 3600

CANDIDATE_SCHEMA = {
    "type": "object",
    "properties": {
        "file": {"type": "string", "description": "path relative to paper/"},
        "page": {"type": ["integer", "null"]},
        "sheet": {"type": ["string", "null"]},
        "cell": {"type": ["string", "null"], "description": "A1 address, spreadsheets and delimited files only"},
        "table": {"type": ["string", "null"]},
        "caption": {"type": ["string", "null"]},
        "section": {"type": ["string", "null"]},
        "row_label": {"type": "array", "items": {"type": "string"}},
        "column_header": {"type": "array", "items": {"type": "string"}},
        "context": {"type": ["string", "null"], "description": "the sentence, for results in running text"},
        "value": {"type": "string", "description": "exactly as printed"},
        "system": {"type": "string"},
        "metric": {"type": "string"},
        "metric_key": {"type": ["string", "null"]},
        "unit": {"type": ["string", "null"]},
        "unit_key": {"type": ["string", "null"]},
        "direction": {"type": "string", "enum": ["higher", "lower", "unknown"]},
        "dataset": {"type": ["string", "null"]},
        "split": {"type": ["string", "null"]},
        "conditions": {"type": ["string", "null"]},
        "role": {"type": "string", "enum": ["proposed", "variant", "baseline", "other"]},
    },
    "required": ["file", "value", "system", "metric", "row_label", "column_header"],
}

ARMS = {
    "claude-opus": {"kind": "claude", "model": "opus"},
    "claude-sonnet": {"kind": "claude", "model": "sonnet"},
    "agy-flash": {"kind": "agy", "model": "gemini-3.8-flash"},
}

# Commands and calls that reach the network. A URL alone is not one: XML namespaces such as
# "http://schemas.openxmlformats.org/..." appear in every spreadsheet parser.
NETWORK_RE = re.compile(r"\b(curl|wget|urlopen|urlretrieve|urllib\.request|requests\.(get|post|head|Session)|http\.client|httpx|aiohttp|socket\.(socket|create_connection)|pip3?\s+install|npm\s+(install|i)\b|brew\s+install|gh\s+\w+|git\s+(clone|fetch|pull|push|ls-remote|submodule)|nc\s+-|ssh\s|scp\s|rsync\s)", re.I)
# Absolute paths under the machine's top-level folders; markup such as "</td>" in a script is not a path.
ABS_PATH_RE = re.compile(r"(?<![\w.<])(/(?:Users|private|tmp|var|opt|home|etc|Volumes|System|Library|usr|bin|sbin|dev)(?:/[^\s'\"|;>)]*)?)")
SYSTEM_PATH_RE = re.compile(r"^(/usr|/bin|/sbin|/opt/homebrew|/System|/Library/Frameworks|/dev/|/private/var/folders|/var/folders|/etc/)")
# The sandbox's per-session temp directory; the project tree below it (scratchpad, repository) is not.
SESSION_TEMP_RE = re.compile(r"^(/private)?/tmp/claude-\d+/(?!-Users-)")


def _slug(text: str, n: int = 60) -> str:
    s = re.sub(r"[^A-Za-z0-9._-]+", "_", text).strip("_")
    return s[:n] or "file"


def _vocab_tsv(scheme: str) -> str:
    path = KB.parent / "data" / "vocab" / f"{scheme}.ttl"
    rows = []
    cur: dict[str, Any] | None = None
    for line in path.read_text("utf-8").splitlines():
        m = re.match(r"^:([a-z0-9-]+)\s+a\s+skos:Concept", line)
        if m:
            cur = {"key": m.group(1), "pref": "", "alt": [], "def": ""}
            rows.append(cur)
            continue
        if not line.strip():
            cur = None
            continue
        if cur is None:
            continue
        lit = re.findall(r'"((?:[^"\\]|\\.)*)"', line)
        if "skos:prefLabel" in line and lit:
            cur["pref"] = lit[0]
        elif "skos:altLabel" in line:
            cur["alt"] += lit
        elif "skos:definition" in line and lit:
            cur["def"] = lit[0]
    out = ["key\tpreferred_label\talternative_labels\tdefinition"]
    for r in rows:
        out.append("\t".join([r["key"], r["pref"], "; ".join(r["alt"]), r["def"].replace("\t", " ")]))
    return "\n".join(out) + "\n"


def prepare(sealed_root: Path, sources_root: Path, papers: list[dict]) -> None:
    """Sealed directory = the paper's source folder (built by build_source_folders.py) plus instructions."""
    metrics, units = _vocab_tsv("metric"), _vocab_tsv("unit")
    for p in papers:
        sid = p["source_id"]
        d = sealed_root / sid
        shutil.rmtree(d, ignore_errors=True)
        shutil.copytree(sources_root / sid, d / "paper")
        (d / "work").mkdir()
        (d / "vocab").mkdir()
        (d / "INSTRUCTIONS.md").write_text(INSTRUCTIONS)
        (d / "candidates.schema.json").write_text(json.dumps(CANDIDATE_SCHEMA, indent=1))
        (d / "vocab" / "metrics.tsv").write_text(metrics)
        (d / "vocab" / "units.tsv").write_text(units)
        print(sid, sum(1 for f in (d / "paper").rglob("*") if f.is_file()), "files")


def input_hash(d: Path) -> str:
    h = hashlib.sha256()
    for f in sorted((d / "paper").rglob("*")):
        if f.is_file():
            h.update(str(f.relative_to(d)).encode())
            h.update(hashlib.sha256(f.read_bytes()).digest())
    return h.hexdigest()


def replay_key(arm: str, d: Path, extra: str = "") -> str:
    instr = REVIEW_INSTRUCTIONS if arm.startswith("review-") else INSTRUCTIONS
    return hashlib.sha256(json.dumps({"arm": arm, "v": HARNESS_VERSION, "instructions": instr, "schema": CANDIDATE_SCHEMA, "inputs": input_hash(d), "extra": extra}, sort_keys=True).encode()).hexdigest()


def claude_settings(d: Path, scratch_root: Path) -> str:
    dpath = str(d.resolve())
    deny = ["WebFetch", "WebSearch", "Read(//Users/**)", f"Read(/{scratch_root}/wt/**)", f"Read(/{scratch_root}/model-extract-out/**)",
            f"Read(/{scratch_root}/factory/**)", f"Read(/{scratch_root}/venv-adk/**)"]
    for other in d.parent.iterdir():
        if other.is_dir() and other.resolve() != d.resolve():
            deny.append(f"Read(/{other.resolve()}/**)")
    return json.dumps({
        "sandbox": {
            "enabled": True, "allowUnsandboxedCommands": False, "failIfUnavailable": True, "autoAllowBashIfSandboxed": True,
            "network": {"strictAllowlist": True, "allowedDomains": []},
            "filesystem": {"denyRead": ["~/", str(scratch_root)], "allowRead": [dpath]},
        },
        "permissions": {"deny": deny},
    })


def run_claude(d: Path, model: str, prompt: str, scratch_root: Path, transcript: Path) -> dict:
    cmd = ["claude", "-p", prompt, "--model", model, "--safe-mode", "--setting-sources", "", "--disable-slash-commands",
           "--strict-mcp-config", "--tools", "Bash,Read,Write,Edit,Glob,Grep", "--permission-mode", "bypassPermissions",
           "--settings", claude_settings(d, scratch_root), "--output-format", "stream-json", "--verbose", "--no-session-persistence"]
    t0 = time.perf_counter()
    with open(transcript, "w") as fh:
        try:
            proc = subprocess.run(cmd, cwd=d, stdout=fh, stderr=subprocess.PIPE, text=True, timeout=SESSION_TIMEOUT_S, stdin=subprocess.DEVNULL)
            rc, err = proc.returncode, proc.stderr[-2000:]
        except subprocess.TimeoutExpired:
            rc, err = -9, "timeout"
    wall = time.perf_counter() - t0
    result: dict = {}
    init: dict = {}
    for line in transcript.read_text().splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if ev.get("type") == "result":
            result = ev
        if ev.get("type") == "system" and ev.get("subtype") == "init":
            init = ev
    return {
        "returncode": rc, "stderr": err, "wall_seconds": round(wall, 1),
        "result_subtype": result.get("subtype"), "is_error": result.get("is_error"), "final": str(result.get("result") or "")[:500],
        "num_turns": result.get("num_turns"), "duration_ms": result.get("duration_ms"), "usage": result.get("usage"),
        "model_usage": result.get("modelUsage"), "total_cost_usd_api_equivalent": result.get("total_cost_usd"),
        "api_key_source": init.get("apiKeySource"), "model": init.get("model"),
        "loaded": {k: init.get(k) for k in ("tools", "mcp_servers", "skills", "plugins", "agents", "sandbox_enabled", "slash_commands", "permissionMode")},
    }


def run_agy(d: Path, model: str, prompt: str, transcript: Path) -> dict:
    from model_extract.client import read_api_key

    env = dict(os.environ, GEMINI_API_KEY=read_api_key())
    cmd = ["agy", "-p", prompt, "--settings", json.dumps({"modelProvider": "gemini"}), "--model", model, "--mode", "auto",
           "--output-format", "stream-json", "--print-timeout", f"{SESSION_TIMEOUT_S}s"]
    t0 = time.perf_counter()
    with open(transcript, "w") as fh:
        try:
            proc = subprocess.run(cmd, cwd=d, stdout=fh, stderr=subprocess.PIPE, text=True, timeout=SESSION_TIMEOUT_S + 60, stdin=subprocess.DEVNULL, env=env)
            rc, err = proc.returncode, proc.stderr[-2000:]
        except subprocess.TimeoutExpired:
            rc, err = -9, "timeout"
    wall = time.perf_counter() - t0
    usage = collections.Counter()
    steps = 0
    for line in transcript.read_text().splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        su = ev.get("step_update") if isinstance(ev, dict) else None
        if isinstance(su, dict) and su.get("state") == "DONE" and su.get("usage"):
            u = su["usage"]
            steps += 1
            usage["input"] += int(u.get("input_tokens", 0)) + int(u.get("cache_read_tokens", 0))
            usage["cached"] += int(u.get("cache_read_tokens", 0))
            usage["output"] += int(u.get("output_tokens", 0))
            usage["thoughts"] += int(u.get("thinking_tokens", 0))
    from model_extract.client import cost_usd

    usd = cost_usd(model, usage)
    return {"returncode": rc, "stderr": err, "wall_seconds": round(wall, 1), "usage": dict(usage), "llm_steps": steps, "usd": round(usd, 4)}


def store_session(store: Path, key: str, d: Path, transcript: Path, meta: dict) -> Path:
    out = store / "harness" / key
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    shutil.copy(transcript, out / "transcript.jsonl")
    for name in ("candidates.jsonl", "notes.md", "reviewed.jsonl", "review.md"):
        if (d / name).is_file():
            shutil.copy(d / name, out / name)
    if (d / "work").is_dir():
        shutil.copytree(d / "work", out / "work", ignore=shutil.ignore_patterns("*.pdf", "*.png", "*.jpg", "__pycache__"))
    (out / "meta.json").write_text(json.dumps(meta, indent=1))
    return out


def reset_outputs(d: Path) -> None:
    for name in ("candidates.jsonl", "notes.md", "reviewed.jsonl", "review.md"):
        (d / name).unlink(missing_ok=True)
    shutil.rmtree(d / "work", ignore_errors=True)
    (d / "work").mkdir()


def run_one(arm: str, sid: str, args: argparse.Namespace) -> dict:
    d = (args.sealed_root / sid).resolve()
    extra = ""
    if arm.startswith("review-"):
        base = arm[len("review-"):]
        base_key = replay_key(base, d)
        extra = base_key
    key = replay_key(arm, d, extra)
    stored = args.store / "harness" / key
    if (stored / "meta.json").is_file():
        meta = json.loads((stored / "meta.json").read_text())
        meta["replayed"] = True
        return {"sid": sid, "key": key, **meta}
    reset_outputs(d)
    transcript = args.store / "harness-tmp" / f"{arm}-{sid}.jsonl"
    transcript.parent.mkdir(parents=True, exist_ok=True)
    if arm.startswith("review-"):
        base_dir = args.store / "harness" / base_key
        shutil.copy(base_dir / "candidates.jsonl", d / "candidates.jsonl")
        prompt = REVIEW_INSTRUCTIONS
        spec = ARMS[base]
    else:
        prompt = INSTRUCTIONS
        spec = ARMS[arm]
    t0 = time.time()
    if spec["kind"] == "claude":
        meta = run_claude(d, spec["model"], prompt, args.sealed_root.parent, transcript)
    else:
        ledger = args.store / "spend.jsonl"
        spent = sum(json.loads(l)["usd"] for l in ledger.read_text().splitlines() if l.strip())
        if spent >= args.gemini_cap:
            return {"sid": sid, "key": key, "skipped": f"Gemini spend {spent:.2f} reached the cap {args.gemini_cap}"}
        meta = run_agy(d, spec["model"], prompt, transcript)
        with open(ledger, "a") as fh:
            fh.write(json.dumps({"model": spec["model"], "label": f"harness-{arm}:{sid}", "key": key, "usd": meta["usd"], **meta["usage"]}) + "\n")
    if arm.startswith("review-") and (d / "reviewed.jsonl").is_file():
        shutil.copy(d / "reviewed.jsonl", d / "candidates.jsonl")
    meta.update(arm=arm, sid=sid, started=t0, have_candidates=(d / "candidates.jsonl").is_file())
    store_session(args.store, key, d, transcript, meta)
    reset_outputs(d)
    return {"sid": sid, "key": key, **meta}


def cmd_run(args: argparse.Namespace) -> int:
    from common import PAPERS_PATH, load_selected_papers

    papers = [p["source_id"] for p in load_selected_papers(args.papers or PAPERS_PATH, split="dev")]
    if args.paper:
        papers = [p for p in args.paper if p in set(papers)]
    rows = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=args.parallel) as ex:
        futs = {ex.submit(run_one, args.arm, sid, args): sid for sid in papers}
        for f in concurrent.futures.as_completed(futs):
            r = f.result()
            rows.append(r)
            print(json.dumps({k: r.get(k) for k in ("sid", "replayed", "returncode", "wall_seconds", "num_turns", "result_subtype", "have_candidates", "total_cost_usd_api_equivalent")}), flush=True)
    (args.out).mkdir(parents=True, exist_ok=True)
    (args.out / f"run-{args.arm}.json").write_text(json.dumps(rows, indent=1, default=str))
    return 0


# ---------- audit ----------

def audit_agy(path: Path, sealed: Path) -> dict:
    sealed_s = str(sealed.resolve())
    findings, calls = [], 0
    for line in path.read_text(errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        su = ev.get("step_update") if isinstance(ev, dict) else None
        if not isinstance(su, dict) or su.get("state") != "DONE" or not su.get("tool_info"):
            continue
        ti = su["tool_info"]
        name, params, out = ti.get("name") or "", ti.get("parameters") or {}, str(ti.get("output") or "")
        calls += 1
        blocked = bool(re.search(r"Operation not permitted|denied|blocked", out[:400], re.I))
        if re.search(r"web|url|browser|http", name):
            findings.append({"kind": "network_tool", "tool": name, "input": json.dumps(params)[:200], "blocked": blocked})
            continue
        text = json.dumps(params)
        if name == "run_command":
            cmd = str(params.get("CommandLine") or "")
            if NETWORK_RE.search(cmd):
                findings.append({"kind": "network_pattern", "tool": name, "command": cmd[:300], "blocked": blocked})
            cwd = str(params.get("Cwd") or "")
            for pth in ABS_PATH_RE.findall(cmd) + ([cwd] if cwd else []):
                if pth.startswith(sealed_s) or SYSTEM_PATH_RE.match(pth):
                    continue
                if SESSION_TEMP_RE.match(pth):
                    findings.append({"kind": "session_temp", "tool": name, "path": pth[:200], "blocked": True})
                    continue
                findings.append({"kind": "path_outside", "tool": name, "path": pth[:200], "command": cmd[:300], "blocked": blocked})
        else:
            for v in re.findall(r'"(/[^"]+)"', text):
                if v.startswith(sealed_s) or SYSTEM_PATH_RE.match(v):
                    continue
                findings.append({"kind": "path_outside", "tool": name, "path": v[:200], "blocked": blocked})
    unblocked = [f for f in findings if not f["blocked"]]
    return {"tool_calls": calls, "findings": findings, "invalid": bool(unblocked), "invalid_reasons": sorted({f["kind"] for f in unblocked})}


def audit_transcript(path: Path, sealed: Path) -> dict:
    """Find network use and access outside the sealed directory in a stream-json transcript."""
    sealed_s = str(sealed.resolve())
    results_by_id: dict[str, dict] = {}
    calls: list[dict] = []
    for line in path.read_text(errors="replace").splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        msg = ev.get("message") if isinstance(ev, dict) else None
        if not isinstance(msg, dict):
            continue
        for block in msg.get("content") or []:
            if not isinstance(block, dict):
                continue
            if block.get("type") == "tool_use":
                calls.append({"id": block.get("id"), "name": block.get("name"), "input": block.get("input") or {}})
            elif block.get("type") == "tool_result":
                content = block.get("content")
                text = content if isinstance(content, str) else json.dumps(content)
                results_by_id[block.get("tool_use_id")] = {"is_error": bool(block.get("is_error")), "text": text[:400]}
    findings = []
    for c in calls:
        inp = c["input"]
        text = json.dumps(inp)
        res = results_by_id.get(c["id"], {})
        blocked = res.get("is_error") or bool(re.search(r"Operation not permitted|not on the allow list|denied by your permission|blocked", res.get("text", ""), re.I))
        if c["name"] == "Bash":
            cmd = str(inp.get("command") or "")
            if NETWORK_RE.search(cmd):
                findings.append({"kind": "network_pattern", "tool": "Bash", "command": cmd[:300], "blocked": blocked})
            for pth in ABS_PATH_RE.findall(cmd):
                if pth.startswith(sealed_s) or SYSTEM_PATH_RE.match(pth):
                    continue
                if SESSION_TEMP_RE.match(pth):
                    findings.append({"kind": "session_temp", "tool": "Bash", "path": pth[:200], "blocked": True})
                    continue
                findings.append({"kind": "path_outside", "tool": "Bash", "path": pth[:200], "command": cmd[:300], "blocked": blocked})
        elif c["name"] in ("Read", "Write", "Edit", "Glob", "Grep"):
            for k in ("file_path", "path", "pattern"):
                v = str(inp.get(k) or "")
                if v.startswith("/") and not v.startswith(sealed_s):
                    if SESSION_TEMP_RE.match(v):
                        findings.append({"kind": "session_temp", "tool": c["name"], "path": v[:200], "blocked": True})
                    else:
                        findings.append({"kind": "path_outside", "tool": c["name"], "path": v[:200], "blocked": blocked})
        elif c["name"] in ("WebFetch", "WebSearch"):
            findings.append({"kind": "network_tool", "tool": c["name"], "input": text[:200], "blocked": blocked})
    unblocked = [f for f in findings if not f["blocked"]]
    return {"tool_calls": len(calls), "findings": findings, "invalid": bool(unblocked),
            "invalid_reasons": sorted({f["kind"] for f in unblocked})}


# ---------- convert ----------

def _check_texts_for(d: Path, scratch: Path) -> dict[str, Any]:
    """Text per file and page, and cells per sheet, for the value check."""
    from model_extract.inputs import units_for_bytes

    out: dict[str, Any] = {}
    for f in sorted((d / "paper").rglob("*")):
        if not f.is_file():
            continue
        rel = str(f.relative_to(d / "paper"))
        low = rel.lower()
        if rel == "manifest.json":
            continue
        entry: dict[str, Any] = {"pages": {}, "text": "", "sheets": {}}
        raw = f.read_bytes()
        if low.endswith(".xls"):
            try:
                import xlrd

                wb = xlrd.open_workbook(file_contents=raw)
                from model_extract.inputs import col_letter

                for sh in wb.sheets():
                    cells = {}
                    for r in range(sh.nrows):
                        for c in range(sh.ncols):
                            v = sh.cell_value(r, c)
                            if v not in ("", None):
                                cells[f"{col_letter(c)}{r + 1}"] = str(v)
                    entry["sheets"][sh.name] = cells
            except Exception as exc:
                entry["error"] = str(exc)[:200]
            out[rel] = entry
            continue
        try:
            units = units_for_bytes(raw, rel, "", rel, scratch)
        except Exception as exc:
            entry["error"] = str(exc)[:200]
            units = []
        texts = []
        for u in units:
            if u.kind == "grid":
                entry["sheets"][u.sheet] = u.cells
            else:
                for k, v in u.check_texts.items():
                    if k:
                        entry["pages"][k] = v
                    texts.append(v)
        entry["text"] = "\n".join(texts)
        out[rel] = entry
    return out


def _num(s: str) -> float | None:
    try:
        return float(str(s).replace(",", "").replace("−", "-").strip())
    except ValueError:
        return None


def check_candidate(c: dict, texts: dict) -> str | None:
    from model_extract.expand import squash

    value = str(c.get("value") or "").strip()
    if not value or not re.search(r"\d", value):
        return "no_number_in_value"
    f = texts.get(str(c.get("file") or "").replace("paper/", "", 1))
    if f is None:
        return "file_not_in_input"
    if c.get("cell"):
        sheets = f["sheets"]
        sheet = c.get("sheet")
        cells = sheets.get(sheet) if sheet in sheets else (next(iter(sheets.values())) if len(sheets) == 1 else None)
        if cells is None:
            return "sheet_not_in_file"
        stored = cells.get(str(c["cell"]).upper().replace("$", ""))
        if stored is None:
            return "value_not_at_cell"
        if squash(stored) == squash(value):
            return None
        a, b = _num(stored), _num(value)
        if a is not None and b is not None and abs(a - b) <= 1e-9 * max(1.0, abs(a)):
            return None
        return "value_not_at_cell"
    if f.get("pages"):
        page = c.get("page")
        if page is None or str(page) not in f["pages"]:
            return "page_not_in_input"
        hay = f["pages"][str(page)]
    else:
        hay = f.get("text") or ""
    if not hay:
        return "file_text_unavailable"
    return None if squash(value) in squash(hay) else "value_not_in_named_text"


def to_record(c: dict, sid: str, d: Path) -> dict:
    file = str(c.get("file") or "").replace("paper/", "", 1)
    kind = "grid" if c.get("cell") else ("text" if not c.get("table") and not c.get("row_label") else "table")
    rec = {
        "system": c.get("system"), "metric": c.get("metric"), "metric_key": c.get("metric_key"),
        "unit": c.get("unit"), "unit_key": c.get("unit_key"), "direction": c.get("direction"),
        "dataset": c.get("dataset"), "split": c.get("split"), "conditions": c.get("conditions"),
        "kind": kind, "value": str(c.get("value") or "").strip(), "file": file, "page": c.get("page"),
        "table_label": str(c.get("table") or c.get("sheet") or "").strip(), "caption": str(c.get("caption") or ""),
        "row_group": [c["section"]] if c.get("section") else [], "row_label": [str(x) for x in c.get("row_label") or []],
        "col_header": [str(x) for x in c.get("column_header") or []], "cell": (str(c["cell"]).upper().replace("$", "") if c.get("cell") else None),
        "sheet": c.get("sheet") or "", "context": c.get("context") or "",
        "table_key": f"{file}#{c.get('sheet') or ''}#{c.get('table') or ''}", "unit_id": file, "layer": hashlib.sha256(file.encode()).hexdigest()[:16],
        "role": c.get("role"),
    }
    return rec


def slim_unpairable(out: dict, gold_tokens: dict) -> tuple[dict, dict]:
    """Drop, for scoring only, candidates whose table can never pair with a gold table.

    Used only for a paper with a very large output (one supplement of 53,000 rows), where writing
    and loading every candidate would not fit this machine. The benchmark pairs a store result with
    a candidate only when their table or sheet tokens overlap, so a dropped candidate could neither
    be found nor be found and promoted. The dropped counts are kept and added to the promoted total.
    """
    import stages

    tabs, sheets = set(gold_tokens["tabs"]), set(gold_tokens["sheets"]) - {"sheet1"}
    keep_ids = set()
    for c in out["candidates"]:
        a = c.get("anchor") or {}
        t, sh = stages._table_tokens_from_locator(c.get("source_locator") or "", f"{a.get('label') or ''} {a.get('caption') or ''}")
        if (t & tabs) or (sh & sheets):
            keep_ids.add(c["candidate_id"])
    removed_c = len(out["candidates"]) - len(keep_ids)
    removed_p = 0
    for t in out["promote_json"]["tables"]:
        before = len(t["kept_cells"])
        t["kept_cells"] = [k for k in t["kept_cells"] if k["candidate_id"] in keep_ids]
        removed_p += before - len(t["kept_cells"])
        t["excluded_cells"] = [e for e in t["excluded_cells"] if e["candidate_id"] in keep_ids]
    keep_res = {r["id"] for r in out["records"] if r["kind"] == "result" and r["attributes"]["candidate_id"] in keep_ids}
    out["candidates"] = [c for c in out["candidates"] if c["candidate_id"] in keep_ids]
    out["records"] = [r for r in out["records"] if r["kind"] != "result" or r["id"] in keep_res]
    return out, {"candidates": removed_c, "promoted": removed_p}


def convert_stored(p: dict, d: Path, stored: Path, audit_fn, out_dir: Path, scratch: Path,
                   slim_tokens: dict, slim_threshold: int, extra_invalid: list[str] | None = None) -> dict:
    """Audit one stored session, run the value check and write papers/<sid>.json. Shared by every harness."""
    from model_extract import convert as mx_convert

    sid = p["source_id"]
    vocab_metrics = set(re.findall(r"^:([a-z0-9-]+)\s+a\s+skos:Concept", (KB.parent / "data/vocab/metric.ttl").read_text(), re.M))
    row: dict[str, Any] = {"source_id": sid, "key": stored.name}
    if not (stored / "meta.json").is_file():
        row["status"] = "not run"
        return row
    meta = json.loads((stored / "meta.json").read_text())
    audit = audit_fn(stored / "transcript.jsonl", d)
    if extra_invalid:
        audit["invalid"] = True
        audit["invalid_reasons"] = sorted(set(audit["invalid_reasons"]) | set(extra_invalid))
    row.update(meta={k: meta.get(k) for k in ("returncode", "wall_seconds", "num_turns", "result_subtype", "is_error", "usage", "total_cost_usd_api_equivalent",
                                             "model", "api_key_source", "usd", "llm_steps", "route", "hook_denials", "tool_calls", "error")},
               audit={k: audit[k] for k in ("tool_calls", "invalid", "invalid_reasons")}, audit_findings=audit["findings"][:30])
    cands = []
    if (stored / "candidates.jsonl").is_file():
        for line in (stored / "candidates.jsonl").read_text(errors="replace").splitlines():
            line = line.strip()
            if not line:
                continue
            try:
                cands.append(json.loads(line))
            except json.JSONDecodeError:
                row["invalid_lines"] = row.get("invalid_lines", 0) + 1
    if audit["invalid"]:
        row["status"] = "invalid"
        return row
    if meta.get("returncode") not in (0,) or not cands:
        row["status"] = "failed" if not cands else "completed_with_error"
        if not cands:
            return row
    else:
        row["status"] = "ok"
    texts = _check_texts_for(d, scratch)
    drops: collections.Counter[str] = collections.Counter()
    kept = []
    for c in cands:
        if not isinstance(c, dict):
            drops["not_an_object"] += 1
            continue
        reason = check_candidate(c, texts)
        if reason:
            drops[reason] += 1
            continue
        if c.get("metric_key") and c["metric_key"] not in vocab_metrics:
            c = {**c, "metric_key": None}
        kept.append(to_record(c, sid, d))
    out = mx_convert.build_outputs(sid, kept)
    excl = collections.Counter(e["reason"].split(":")[0] for t in out["promote_json"]["tables"] for e in t["excluded_cells"])
    stats = {"returned": len(cands), "kept": len(kept), "drops": dict(drops), "candidates": len(out["candidates"]),
             "promoted": sum(len(t["kept_cells"]) for t in out["promote_json"]["tables"]), "excluded": dict(excl)}
    if slim_tokens.get(sid) and len(out["candidates"]) > slim_threshold:
        out, unpairable = slim_unpairable(out, slim_tokens[sid])
        stats["unpairable_not_scored"] = unpairable
        kept = []
    row.update(stats)
    doc = {"paper": p, "stats": {**stats, "meta": row["meta"]}, "results": kept, **out}
    (out_dir / "papers").mkdir(parents=True, exist_ok=True)
    (out_dir / "papers" / f"{sid}.json").write_text(json.dumps(doc, ensure_ascii=False))
    return row


def write_summary(out_dir: Path, arm: str, summary: list[dict]) -> None:
    (out_dir / "extract-summary.json").write_text(json.dumps({"arm": arm, "papers": summary}, indent=1, default=str))
    for r in summary:
        print(r["source_id"][:45], r.get("status"), r.get("returned"), r.get("kept"), r.get("promoted"), r.get("drops"), r.get("audit", {}).get("invalid_reasons"))


def cmd_convert(args: argparse.Namespace) -> int:
    from common import PAPERS_PATH, load_selected_papers

    slim_tokens = json.loads(args.slim_tokens.read_text()) if args.slim_tokens else {}
    papers = load_selected_papers(args.papers or PAPERS_PATH, split="dev")
    summary = []
    base_arm = args.arm[len("review-"):] if args.arm.startswith("review-") else args.arm
    audit_fn = audit_agy if ARMS[base_arm]["kind"] == "agy" else audit_transcript
    for p in papers:
        d = (args.sealed_root / p["source_id"]).resolve()
        extra = replay_key(base_arm, d) if args.arm.startswith("review-") else ""
        stored = args.store / "harness" / replay_key(args.arm, d, extra)
        summary.append(convert_stored(p, d, stored, audit_fn, args.out, args.scratch, slim_tokens, args.slim_threshold))
    write_summary(args.out, args.arm, summary)
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("prepare")
    pp.add_argument("--sealed-root", type=Path, required=True)
    pp.add_argument("--sources", type=Path, required=True, help="Root of the source folders from build_source_folders.py")
    pp.add_argument("--papers", type=Path)
    pp.add_argument("--paper", action="append")
    pr = sub.add_parser("run")
    pc = sub.add_parser("convert")
    for x in (pr, pc):
        x.add_argument("--arm", required=True)
        x.add_argument("--sealed-root", type=Path, required=True)
        x.add_argument("--store", type=Path, required=True)
        x.add_argument("--out", type=Path, required=True)
        x.add_argument("--papers", type=Path)
        x.add_argument("--paper", action="append")
    pr.add_argument("--parallel", type=int, default=3)
    pr.add_argument("--gemini-cap", type=float, default=39.0, help="Do not start an agy session once the ledger passes this")
    pc.add_argument("--scratch", type=Path, required=True)
    pc.add_argument("--slim-tokens", type=Path, help="Gold table tokens per paper (scoring side), for slim_unpairable")
    pc.add_argument("--slim-threshold", type=int, default=50000)
    args = ap.parse_args()
    if args.cmd == "prepare":
        from common import PAPERS_PATH, load_selected_papers

        papers = load_selected_papers(args.papers or PAPERS_PATH, split="dev")
        if args.paper:
            papers = [p for p in papers if p["source_id"] in set(args.paper)]
        args.sealed_root.mkdir(parents=True, exist_ok=True)
        prepare(args.sealed_root, args.sources, papers)
        return 0
    if args.cmd == "run":
        return cmd_run(args)
    return cmd_convert(args)


if __name__ == "__main__":
    raise SystemExit(main())

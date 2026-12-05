#!/usr/bin/env python3
"""Run a coding-agent harness (Claude Code headless or agy) per paper in a sealed directory.

Usage:
    python kb/model_extract/harness.py prepare --sealed-root <dir>
    python kb/model_extract/harness.py run --arm claude-opus|claude-sonnet|agy-flash|review-<arm> --sealed-root <dir> --store <dir> --out <dir> [--paper sid ...] [--parallel 3]
    python kb/model_extract/harness.py convert --arm <arm> --sealed-root <dir> --store <dir> --out <dir>

prepare builds one directory per development paper holding the paper's archived files and its
companions' files (resolved by source record and DOI, read from the archive cache), the
instructions, the output schema and the metric and unit vocabularies. Nothing from the store's
records, the gold or the repository goes in.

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

NETWORK_RE = re.compile(r"\b(curl|wget|git\s|gh\s|urllib|requests\.|http\.client|socket\.|httpx|aiohttp|pip\s+install|npm\s|brew\s)|https?://|github\.com|rewire", re.I)
# Absolute paths under the machine's top-level folders; markup such as "</td>" in a script is not a path.
ABS_PATH_RE = re.compile(r"(?<![\w.<])(/(?:Users|private|tmp|var|opt|home|etc|Volumes|System|Library|usr|bin|sbin|dev)(?:/[^\s'\"|;>)]*)?)")
SYSTEM_PATH_RE = re.compile(r"^(/usr|/bin|/sbin|/opt/homebrew|/System|/Library/Frameworks|/dev/|/private/var/folders|/var/folders|/tmp/claude|/etc/)")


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


def prepare(sealed_root: Path, companions_path: Path, papers: list[dict]) -> None:
    from common import cached_object_path, read_archive_bytes

    comp = json.loads(companions_path.read_text())
    metrics, units = _vocab_tsv("metric"), _vocab_tsv("unit")
    for p in papers:
        sid = p["source_id"]
        d = sealed_root / sid
        shutil.rmtree(d, ignore_errors=True)
        (d / "paper").mkdir(parents=True)
        (d / "work").mkdir()
        (d / "vocab").mkdir()
        manifest = []
        names: set[str] = set()
        for o in comp[sid]["objects"]:
            if not cached_object_path(o["sha256"]).exists():
                manifest.append({"sha256": o["sha256"], "status": "not in local archive cache", "origin": o["origin"]})
                continue
            raw = read_archive_bytes(o["sha256"])
            from common import extension_for_object

            ext = extension_for_object({"media_type": o["media_type"] or "", "origin": o["origin"] or ""}, raw)
            base = _slug(Path((o["origin"] or "").split("?")[0]).name or o["sha256"][:12])
            base = re.sub(r"\.(pdf|xml|html|htm|xlsx|xls|zip|csv|tsv)$", "", base, flags=re.I)
            name = f"{base}{ext}"
            while name in names:
                name = f"{base}-{o['sha256'][:6]}{ext}"
            names.add(name)
            if raw[:2] == b"PK" and ext not in (".xlsx",):
                target = d / "paper" / re.sub(r"\.[^.]+$", "", name)
                with zipfile.ZipFile(io.BytesIO(raw)) as zf:
                    for m in zf.infolist():
                        if m.is_dir() or m.filename.startswith("__MACOSX"):
                            continue
                        dest = target / m.filename
                        if not str(dest.resolve()).startswith(str(target.resolve())):
                            continue
                        dest.parent.mkdir(parents=True, exist_ok=True)
                        dest.write_bytes(zf.read(m))
                manifest.append({"sha256": o["sha256"], "status": "unpacked", "path": str(target.relative_to(d))})
            else:
                (d / "paper" / name).write_bytes(raw)
                manifest.append({"sha256": o["sha256"], "status": "copied", "path": f"paper/{name}"})
        (d / "INSTRUCTIONS.md").write_text(INSTRUCTIONS)
        (d / "candidates.schema.json").write_text(json.dumps(CANDIDATE_SCHEMA, indent=1))
        (d / "vocab" / "metrics.tsv").write_text(metrics)
        (d / "vocab" / "units.tsv").write_text(units)
        # Kept beside the sealed directory, not in it: the agent sees only the files themselves.
        (sealed_root / f"{sid}.manifest.json").write_text(json.dumps(manifest, indent=1))
        print(sid, sum(1 for m in manifest if m["status"] != "not in local archive cache"), "objects in,", sum(1 for m in manifest if m["status"] == "not in local archive cache"), "not cached")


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
    usage: dict = {}
    final = ""
    for line in transcript.read_text().splitlines():
        try:
            ev = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(ev, dict) and ev.get("usage"):
            usage = ev["usage"]
            final = str(ev.get("response") or ev.get("result") or "")[:500]
    return {"returncode": rc, "stderr": err, "wall_seconds": round(wall, 1), "usage": usage, "final": final}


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
        meta = run_agy(d, spec["model"], prompt, transcript)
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
        papers = [p for p in papers if p in set(args.paper)]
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
                findings.append({"kind": "path_outside", "tool": "Bash", "path": pth[:200], "command": cmd[:300], "blocked": blocked})
        elif c["name"] in ("Read", "Write", "Edit", "Glob", "Grep"):
            for k in ("file_path", "path", "pattern"):
                v = str(inp.get(k) or "")
                if v.startswith("/") and not v.startswith(sealed_s):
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


def cmd_convert(args: argparse.Namespace) -> int:
    from common import PAPERS_PATH, load_selected_papers
    from model_extract import convert as mx_convert

    vocab_metrics = set(re.findall(r"^:([a-z0-9-]+)\s+a\s+skos:Concept", (KB.parent / "data/vocab/metric.ttl").read_text(), re.M))
    papers = load_selected_papers(args.papers or PAPERS_PATH, split="dev")
    summary = []
    for p in papers:
        sid = p["source_id"]
        d = (args.sealed_root / sid).resolve()
        extra = replay_key(args.arm[len("review-"):], d) if args.arm.startswith("review-") else ""
        key = replay_key(args.arm, d, extra)
        stored = args.store / "harness" / key
        row: dict[str, Any] = {"source_id": sid, "key": key}
        if not (stored / "meta.json").is_file():
            row["status"] = "not run"
            summary.append(row)
            continue
        meta = json.loads((stored / "meta.json").read_text())
        audit = audit_transcript(stored / "transcript.jsonl", d)
        row.update(meta={k: meta.get(k) for k in ("returncode", "wall_seconds", "num_turns", "result_subtype", "is_error", "usage", "total_cost_usd_api_equivalent", "model", "api_key_source")},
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
                    row.setdefault("invalid_lines", 0)
                    row["invalid_lines"] += 1
        if audit["invalid"]:
            row["status"] = "invalid"
            summary.append(row)
            continue
        if meta.get("returncode") not in (0,) or not cands:
            row["status"] = "failed" if not cands else "completed_with_error"
            if not cands:
                summary.append(row)
                continue
        else:
            row["status"] = "ok"
        texts = _check_texts_for(d, args.scratch)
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
        row.update(stats)
        doc = {"paper": p, "stats": {**stats, "meta": row["meta"]}, "results": kept, **out}
        (args.out / "papers").mkdir(parents=True, exist_ok=True)
        (args.out / "papers" / f"{sid}.json").write_text(json.dumps(doc, ensure_ascii=False))
        summary.append(row)
    (args.out / "extract-summary.json").write_text(json.dumps({"arm": args.arm, "papers": summary}, indent=1, default=str))
    for r in summary:
        print(r["source_id"][:45], r.get("status"), r.get("returned"), r.get("kept"), r.get("promoted"), r.get("drops"), r.get("audit", {}).get("invalid_reasons"))
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    pp = sub.add_parser("prepare")
    pp.add_argument("--sealed-root", type=Path, required=True)
    pp.add_argument("--companions", type=Path, required=True)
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
    pc.add_argument("--scratch", type=Path, required=True)
    args = ap.parse_args()
    if args.cmd == "prepare":
        from common import PAPERS_PATH, load_selected_papers

        papers = load_selected_papers(args.papers or PAPERS_PATH, split="dev")
        if args.paper:
            papers = [p for p in papers if p["source_id"] in set(args.paper)]
        args.sealed_root.mkdir(parents=True, exist_ok=True)
        prepare(args.sealed_root, args.companions, papers)
        return 0
    if args.cmd == "run":
        return cmd_run(args)
    return cmd_convert(args)


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Blind two-family ruling on disputed gold cells (gold brief, "Adjudication", step 3).

The annotators are Claude Opus and Gemini 4 Carbon (agy). Every dispute goes to Claude Sonnet and to Gemini 4 Hydrogen (agy). Each sees the cell's context and two readings
labelled A and B in an order drawn from the dispute's hash, with formatting normalised and the
annotators' identities removed. A ruling stands only when both adjudicators choose the same
reading; otherwise the cell is unresolved. Calls are batched per table and stored by hash for replay.

Usage:
    python kb/gold/adjudicate.py --merge <merge dir> --sealed <sealed dir> --store <dir> --family claude|gemini --ledger <file> --cap USD
    python kb/gold/adjudicate.py rule --merge <merge dir>   # combine both families' answers
"""
from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import json
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE / "annotate"))
import validate  # noqa: E402

MODELS = {"claude": "claude-opus-5-5", "sonnet": "claude-sonnet-5-5", "gemini": "gemini-3.1-pro-preview", "hydrogen": "gemini-4-hydrogen-high"}
BATCH = 25
# The owner capped all Gemini spend at USD 100; above USD 98 on the ledger the extraction arms need the rest, so gold
# adjudication falls back to Opus and Sonnet (same-family, flagged).
TOTAL_CAP = 98.0
INSTRUCTIONS = """You are checking cells of a gold standard of numbers printed in a scientific paper. Two independent readings of each cell were made under the protocol below; they disagree. For each cell, decide which reading is correct under the protocol, using the paper's context and any page image given. Choose "A", "B" or "neither". Judge only what is printed and what the protocol says; do not prefer a reading for its style.

Reply with JSON only: {"rulings": [{"id": "...", "choice": "A" | "B" | "neither", "reason": "one short sentence"}]}

The protocol:
"""


def dispute_id(d: dict) -> str:
    c = d.get("opus") or d.get("carbon")
    return hashlib.sha256(json.dumps([c.get("locator"), c.get("sub_index"), sorted(d["fields"])], sort_keys=True, default=str).encode()).hexdigest()[:16]


def reading(c: dict | None, fields: list[str], pre) -> dict:
    if c is None:
        return {"present": False, "statement": "This is not a cell to record (no record)."}
    v, m = validate.value_of(c, pre)
    raw = c.get("raw") or {}
    s = c.get("semantic") or {}
    out = {"present": True, "value": v, "footnote_marker": m}
    if c.get("grid_source") != "parser":
        out.update(row_labels=raw.get("row_labels"), column_headers=raw.get("column_headers"))
    out.update(category=c.get("category"), metric_printed=s.get("metric_printed"), unit=s.get("unit"),
               system_printed=s.get("system_printed"), dataset_printed=s.get("dataset_printed"))
    if "presence" not in fields:
        keep = {"present", "value", "footnote_marker"} | set(fields) | ({"row_labels", "column_headers"} if "labels" in fields else set())
        out = {k: x for k, x in out.items() if k in keep}
    return out


def context(c: dict, pre, sealed: Path) -> dict:
    loc = c["locator"]
    ctx = {"file": loc.get("file"), "locator": {k: v for k, v in loc.items() if k not in ("text_layer_string",)}}
    if c.get("grid_source") == "parser":
        hit = pre.by_loc.get(json.dumps(loc, sort_keys=True))
        if hit:
            fid, pc = hit
            fl = pre.floor[fid]
            ctx.update(table=fl.get("label") or fl.get("sheet") or fl.get("table_id"), row_labels=pc["row_labels"],
                       column_headers=pc["column_headers"])
    elif loc["kind"] == "text":
        ctx["sentence"] = (c.get("raw") or {}).get("context")
    return ctx


def page_image(sealed: Path, file: str, page: int) -> bytes | None:
    out = sealed / "work" / f"_adj-{abs(hash((file, page))) % 10**8}"
    out.parent.mkdir(exist_ok=True)
    subprocess.run(["pdftoppm", "-r", "110", "-png", "-f", str(page), "-l", str(page), "-singlefile", str(sealed / "paper" / file), str(out)],
                   capture_output=True, timeout=120)
    png = out.with_suffix(".png")
    if png.is_file():
        data = png.read_bytes()
        png.unlink()
        return data
    return None


def build_batches(disputes: list[dict], pre, sealed: Path) -> list[dict]:
    groups = defaultdict(list)
    for d in disputes:
        c = d.get("opus") or d.get("carbon")
        loc = c["locator"]
        key = (loc.get("file"), loc.get("page") if loc["kind"] in ("pdf_table", "figure") else None,
               loc.get("sheet") or loc.get("table_id") or loc["kind"])
        groups[key].append(d)
    batches = []
    for key, ds in sorted(groups.items(), key=str):
        for i in range(0, len(ds), BATCH):
            items = []
            for d in ds[i:i + BATCH]:
                did = dispute_id(d)
                flip = int(did, 16) % 2 == 1
                ro, rg = reading(d.get("opus"), d["fields"], pre), reading(d.get("carbon"), d["fields"], pre)
                a, b = (rg, ro) if flip else (ro, rg)
                items.append({"id": did, "disputed": d["fields"], "context": context(d.get("opus") or d.get("carbon"), pre, sealed),
                              "A": a, "B": b, "_a_is": "carbon" if flip else "opus"})
            batches.append({"key": list(map(str, key)), "page": key[1], "file": key[0], "items": items})
    return batches


def prompt_text(protocol: str, batch: dict) -> str:
    public = [{k: v for k, v in it.items() if not k.startswith("_")} for it in batch["items"]]
    return INSTRUCTIONS + protocol + "\n\nThe cells:\n" + json.dumps(public, ensure_ascii=False, indent=1)


def parse(text: str) -> dict:
    t = text.strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1].rsplit("```", 1)[0]
    s, e = t.find("{"), t.rfind("}")
    try:
        return {r["id"]: r for r in json.loads(t[s:e + 1]).get("rulings", [])}
    except Exception:
        return {}


async def ask_claude(text: str, image: bytes | None, cwd: Path, model: str = MODELS["claude"]) -> tuple[str, dict]:
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, AssistantMessage, query

    content = []
    if image:
        content.append({"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": base64.b64encode(image).decode()}})
    content.append({"type": "text", "text": text})

    async def stream():
        yield {"type": "user", "message": {"role": "user", "content": content}, "parent_tool_use_id": None, "session_id": "adj"}
    opts = ClaudeAgentOptions(model=model, tools=[], setting_sources=[], strict_mcp_config=True, max_turns=1,
                              permission_mode="bypassPermissions", cwd=str(cwd))
    out, meta = "", {}
    async for msg in query(prompt=stream(), options=opts):
        if isinstance(msg, AssistantMessage):
            out += "".join(getattr(b, "text", "") or "" for b in msg.content)
        elif isinstance(msg, ResultMessage):
            meta = {"cost_usd_api_equivalent": msg.total_cost_usd, "duration_ms": msg.duration_ms, "result": (msg.result or "")}
    return (out or meta.get("result", "")), meta


def ask_gemini(text: str, image: bytes | None) -> tuple[str, dict]:
    from google import genai
    from google.genai import types
    from annotate.session import gemini_cost, read_gemini_key

    client = genai.Client(api_key=read_gemini_key(), http_options=types.HttpOptions(api_version="v1beta"))
    parts = ([types.Part.from_bytes(data=image, mime_type="image/png")] if image else []) + [types.Part(text=text)]
    r = client.models.generate_content(model=MODELS["gemini"], contents=[types.Content(role="user", parts=parts)],
                                       config=types.GenerateContentConfig(response_mime_type="application/json", max_output_tokens=32768))
    um = r.usage_metadata
    u = {"input": um.prompt_token_count or 0, "output": um.candidates_token_count or 0, "thoughts": um.thoughts_token_count or 0,
         "cached": um.cached_content_token_count or 0}
    return r.text or "", {"usage": u, "usd": round(gemini_cost(MODELS["gemini"], [u]), 5)}


def ask_agy(text: str, image: bytes | None, workdir: Path, model: str) -> tuple[str, dict]:
    """Gemini through the Antigravity subscription, under the same sandbox as the agy annotator."""
    import shutil
    from annotate import agy_wrap

    shutil.rmtree(workdir, ignore_errors=True)
    (workdir / "work").mkdir(parents=True)
    (workdir / "task.md").write_text(text)
    note = "Read task.md in this folder and do what it says."
    if image:
        (workdir / "page.png").write_bytes(image)
        note += " The page image page.png in this folder shows the page the cells are on."
    note += " Do not search the web or fetch any URL. Reply with the JSON only, as your final message."
    meta = agy_wrap.run(workdir, note, model, timeout_s=1800)
    meta["audit"] = agy_wrap.audit(meta.get("conversation_id") or "", workdir)
    return meta.get("response") or "", meta


def run_family(merge_dir: Path, sealed: Path, store: Path, family: str, ledger: Path, cap: float) -> None:
    pre = validate.Prepass(sealed / "grid")
    disputes = [json.loads(x) for x in (merge_dir / "disputes.jsonl").read_text().splitlines() if x.strip()]
    protocol = (HERE / "protocol" / "PROTOCOL.md").read_text()
    batches = build_batches(disputes, pre, sealed)
    (merge_dir / "batches.json").write_text(json.dumps(batches, ensure_ascii=False, indent=1))
    answers = {}
    for b in batches:
        text = prompt_text(protocol, b)
        image = page_image(sealed, b["file"], int(b["page"])) if b["page"] not in (None, "None") else None
        key = hashlib.sha256(json.dumps([family, MODELS[family], text, hashlib.sha256(image or b"").hexdigest()]).encode()).hexdigest()
        hit = store / f"{key}.json"
        if hit.is_file():
            rec = json.loads(hit.read_text())
        else:
            if family == "gemini":
                rows = [json.loads(x) for x in ledger.read_text().splitlines() if x.strip()]
                gold_spent = sum(r.get("usd", 0) for r in rows if str(r.get("label", "")).startswith("gold-"))
                total = sum(r.get("usd", 0) for r in rows)
                if gold_spent >= cap or total >= TOTAL_CAP:
                    raise SystemExit(f"Gemini stop: gold spend {gold_spent:.2f} (cap {cap}), ledger {total:.2f} (cap {TOTAL_CAP})")
            t0 = time.time()
            if family == "gemini":
                reply, meta = ask_gemini(text, image)
            elif family == "hydrogen":
                reply, meta = ask_agy(text, image, store / "agy-work" / key[:16], MODELS[family])
            else:
                reply, meta = asyncio.run(ask_claude(text, image, store / "empty", MODELS[family]))
            rec = {"family": family, "model": MODELS[family], "reply": reply, "meta": meta, "seconds": round(time.time() - t0, 1)}
            store.mkdir(parents=True, exist_ok=True)
            hit.write_text(json.dumps(rec, ensure_ascii=False))
            if family == "gemini":
                with open(ledger, "a") as fh:
                    fh.write(json.dumps({"model": MODELS[family], "label": f"gold-adjudicate:{merge_dir.name}", "key": key,
                                         "usd": meta.get("usd", 0), **meta.get("usage", {})}) + "\n")
        answers.update(parse(rec["reply"]))
    (merge_dir / f"answers-{family}.json").write_text(json.dumps(answers, ensure_ascii=False, indent=1))


def rule(merge_dir: Path) -> dict:
    batches = json.loads((merge_dir / "batches.json").read_text())
    def load(name):
        p = merge_dir / f"answers-{name}.json"
        return json.loads(p.read_text()) if p.is_file() else {}
    # The pair of record is Hydrogen (agy) and Sonnet. Earlier pilot answers (Opus, Gemini API) are kept for reference.
    ac, ag, asn = load("sonnet"), load("hydrogen"), {}
    log, stats = [], defaultdict(int)
    for b in batches:
        for it in b["items"]:
            c, g = (ac.get(it["id"]) or {}).get("choice"), (ag.get(it["id"]) or {}).get("choice")
            pair = "sonnet+hydrogen"
            if g is None and it["id"] in asn:
                g, pair = asn[it["id"]].get("choice"), "opus+sonnet (same family)"
            to_ann = {"A": it["_a_is"], "B": "carbon" if it["_a_is"] == "opus" else "opus"}
            ruling = to_ann.get(c) if c == g and c in ("A", "B") else None
            log.append({"id": it["id"], "fields": it["disputed"], "sonnet_choice": to_ann.get(c, c), "hydrogen_choice": to_ann.get(g, g),
                        "ruling": ruling or "unresolved", "method": "model", "adjudicators": pair})
            stats[f"pair {pair}"] += 1
            stats["rulings" if ruling else "unresolved"] += 1
            if c in ("A", "B"):
                stats["sonnet_n"] += 1
                stats["sonnet_with_opus (own family)"] += to_ann[c] == "opus"
                stats["sonnet_with_carbon"] += to_ann[c] == "carbon"
            if g in ("A", "B"):
                stats["hydrogen_n"] += 1
                stats["hydrogen_with_opus"] += to_ann[g] == "opus"
                stats["hydrogen_with_carbon (own family)"] += to_ann[g] == "carbon"
    (merge_dir / "rulings.jsonl").write_text("".join(json.dumps(x) + "\n" for x in log))
    return dict(stats)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("cmd", choices=("ask", "rule"))
    ap.add_argument("--merge", type=Path, required=True)
    ap.add_argument("--sealed", type=Path)
    ap.add_argument("--store", type=Path)
    ap.add_argument("--family", choices=sorted(MODELS), help="the pair of record is sonnet and hydrogen (agy subscription)")
    ap.add_argument("--ledger", type=Path)
    ap.add_argument("--cap", type=float, default=0.0)
    args = ap.parse_args()
    if args.cmd == "ask":
        (args.store / "empty").mkdir(parents=True, exist_ok=True)
        run_family(args.merge, args.sealed, args.store, args.family, args.ledger, args.cap)
    else:
        print(json.dumps(rule(args.merge)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

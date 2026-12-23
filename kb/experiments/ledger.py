#!/usr/bin/env python3
"""Experiment ledger for extraction arms scored against the dev gold.

An arm is a module in kb/experiments/arms with NAME, MODELS (pinned model ids, empty for a no-model
arm) and extract(folder, prepass_dir, config) -> prediction records (kb/gold/SCORER.md section 1).

`run` extracts every dev paper `repeats` times, scores each repeat with kb/gold/score.py, and
appends one entry to ledger.jsonl. An entry records what is needed to reproduce or distrust it: the
sha256 of the arm's code and config, of each prompt file it names, the gold manifest, the scorer
version, the pinned models, the source files of each paper, every repeat's per-paper scores, and the
cost. Predictions are cached by (arm fingerprint, paper source hash, repeat), so a rerun of an
unchanged arm on unchanged papers costs nothing and returns the same answer.

Headline measure: per-paper macro F1 on the primary set (kb/gold/AUDIT.md section 4), with recall by
kind beside it. `compare` gives the paired paper-level bootstrap between two entries.

    python kb/experiments/ledger.py run --arm pdf_rules --folders <dir> --prepass <dir> [--config k=v ...]
    python kb/experiments/ledger.py compare <entry id> <entry id>
    python kb/experiments/ledger.py show
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import importlib
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
GOLD = HERE.parent / "gold"
for p in (str(HERE), str(GOLD)):
    if p not in sys.path:  # pragma: no cover - depends on what was imported before
        sys.path.insert(0, p)
import llm  # noqa: E402
import score as gold_score  # noqa: E402

LEDGER = HERE / "ledger.jsonl"
KINDS = ("spreadsheet", "markup_table", "pdf_table", "text", "figure")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def fingerprint(arm_file: Path, config: dict, prompt_files: list[Path], part_files: tuple[Path, ...] = ()) -> dict:
    """Hashes that identify an arm: its code (with the code of the arms it is built from), its
    config, and each prompt it reads."""
    code = arm_file.read_bytes() + b"".join(p.read_bytes() for p in part_files)
    parts = {
        "code_sha256": sha256_bytes(code),
        "config_sha256": sha256_bytes(json.dumps(config, sort_keys=True).encode()),
        "prompts_sha256": {p.name: sha256_bytes(p.read_bytes()) for p in sorted(prompt_files)},
    }
    parts["arm_sha256"] = sha256_bytes(json.dumps(parts, sort_keys=True).encode())
    return parts


def folder_hash(folder: Path) -> str:
    """One hash over a paper's source files (manifest.json excluded: it is derived)."""
    h = hashlib.sha256()
    for path in sorted(p for p in folder.rglob("*") if p.is_file() and p.name != "manifest.json"):
        h.update(path.relative_to(folder).as_posix().encode())
        h.update(sha256_bytes(path.read_bytes()).encode())
    return h.hexdigest()


def load_gold(paper_dir: Path) -> tuple[list[dict], dict]:
    gold = [json.loads(x) for x in (paper_dir / "gold.jsonl").read_text().splitlines() if x.strip()]
    return gold, gold_score.load_items(paper_dir / "items.json")


def _f1(p, r):
    return 0.0 if not p or not r else 2 * p * r / (p + r)


def paper_scores(gold: list[dict], items: dict, preds: list[dict], tau: float) -> dict:
    """Primary-set recall, precision and F1 for one paper, and recall by kind.

    Recall by kind scores the predictions against that kind's gold cells alone, so a kind's figure
    does not depend on what the arm did elsewhere. Kinds with no resolved primary unit are left out.
    """
    full = gold_score.score_paper(gold, items, preds, tau)
    recall = gold_score._recall(full["units"], gold_score.PRIMARY, "weighted")[0]
    scored = full["matched"] + full["false_positives"]
    precision = full["matched_primary"] / scored if scored else None
    out = {
        "predictions": full["predictions"], "matched": full["matched"], "matched_primary": full["matched_primary"],
        "false_positives": full["false_positives"], "excluded": full["excluded"],
        "recall_primary": recall, "precision_primary": precision,
        "f1_primary": None if recall is None else _f1(precision, recall),
        "recall_by_kind": {},
    }
    for kind in KINDS:
        sub = [g for g in gold if g["kind"] == kind]
        if not sub:
            continue
        units = gold_score.score_paper(sub, items, preds, tau)["units"]
        prim = [u for u in units if u["category"] in gold_score.PRIMARY]
        if prim:
            out["recall_by_kind"][kind] = {"hit": sum(u["hit"] for u in prim), "units": len(prim)}
    return out


def macro(per_paper: dict, key: str) -> float | None:
    vals = [v[key] for v in per_paper.values() if v.get(key) is not None]
    return sum(vals) / len(vals) if vals else None


def kind_totals(per_paper: dict) -> dict:
    out = {}
    for kind in KINDS:
        rows = [v["recall_by_kind"][kind] for v in per_paper.values() if kind in v["recall_by_kind"]]
        if rows:
            hit, units = sum(r["hit"] for r in rows), sum(r["units"] for r in rows)
            out[kind] = {"hit": hit, "units": units, "micro": hit / units,
                         "macro": sum(r["hit"] / r["units"] for r in rows) / len(rows), "papers": len(rows)}
    return out


def summarise(repeats: list[dict]) -> dict:
    """Mean over repeats of the per-paper macro measures, the spread, and kind totals of repeat 1."""
    out = {}
    for key in ("f1_primary", "recall_primary", "precision_primary"):
        vals = [m for m in (macro(r, key) for r in repeats) if m is not None]
        out[key + "_macro"] = sum(vals) / len(vals) if vals else None
        out[key + "_macro_range"] = [min(vals), max(vals)] if vals else None
    out["recall_by_kind"] = kind_totals(repeats[0])
    return out


def mean_per_paper(entry: dict, key: str) -> dict:
    papers = entry["repeats"][0].keys()
    out = {}
    for p in papers:
        vals = [r[p][key] for r in entry["repeats"] if r[p].get(key) is not None]
        if vals:
            out[p] = sum(vals) / len(vals)
    return out


def compare(a: dict, b: dict, key: str = "f1_primary") -> dict:
    """Paired paper-level bootstrap of a minus b on per-paper means over repeats."""
    pa, pb = mean_per_paper(a, key), mean_per_paper(b, key)
    shared = sorted(set(pa) & set(pb))
    if not shared:
        raise SystemExit("no shared papers")
    diff = sum(pa[p] - pb[p] for p in shared) / len(shared)
    low, high = gold_score.bootstrap_diff(pa, pb)
    return {"a": a["id"], "b": b["id"], "measure": key, "papers": len(shared), "diff": diff, "ci95": [low, high],
            "separated": low > 0 or high < 0}


def read_ledger(path: Path = LEDGER) -> list[dict]:
    if not path.exists():
        return []
    return [json.loads(x) for x in path.read_text().splitlines() if x.strip()]


def append_entry(entry: dict, path: Path = LEDGER) -> None:
    if any(e["id"] == entry["id"] for e in read_ledger(path)):
        raise SystemExit(f"ledger already has entry {entry['id']}; entries are never rewritten")
    with path.open("a") as fh:
        fh.write(json.dumps(entry, sort_keys=True, ensure_ascii=False) + "\n")


def cached_extract(arm, folder: Path, prepass_dir: Path, config: dict, cache: Path, key: str,
                   session=None, repeat: int = 0) -> tuple[list[dict] | None, bool]:
    """A model arm (one with MODELS) is not cached here: its answers are cached per call in llm.py,
    so its checks on those answers can change without paying again."""
    if session is not None:
        return arm.extract(folder, prepass_dir, config, session=session, repeat=repeat), False
    path = cache / f"{key}.json"
    if path.exists():
        return json.loads(path.read_text()), True
    preds = arm.extract(folder, prepass_dir, config)
    if preds is None:
        return None, False
    cache.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(preds, ensure_ascii=False))
    return preds, False


def run(arm_name: str, config: dict, folders: Path, prepass: Path, gold_dir: Path, cache: Path,
        repeats: int, note: str, cap_usd: float = 0.0, today: str | None = None, client=None) -> dict:
    arm = importlib.import_module(f"arms.{arm_name}")
    models = list(config.get("models") or arm.MODELS)
    session = llm.Session(cache, cap_usd, client) if arm.MODELS else None
    prompts = [HERE / p for p in [getattr(arm, "PROMPT", None), *getattr(arm, "PROMPTS", ()), *config.get("prompt_files", [])] if p]
    fp = fingerprint(Path(arm.__file__), config, prompts, tuple(Path(m.__file__) for m in getattr(arm, "PARTS", ())))
    tau = json.loads((GOLD / "scorer-threshold.json").read_text())["tau"]
    papers = sorted(p.name for p in gold_dir.iterdir() if (p / "gold.jsonl").is_file())
    sources, runs, cache_hits = {}, [], 0
    for rep in range(repeats):
        per_paper = {}
        for paper in papers:
            gold, items = load_gold(gold_dir / paper)
            if not gold:
                continue  # a paper with no gold cells has nothing to score
            sources[paper] = sources.get(paper) or folder_hash(folders / paper)
            key = sha256_bytes(f"{fp['arm_sha256']}|{sources[paper]}|{rep}".encode())
            preds, hit = cached_extract(arm, folders / paper, prepass / paper, config, cache, key, session, rep)
            if preds is None:
                continue  # the arm has nothing for this paper (stored runs cover a subset)
            cache_hits += hit
            per_paper[paper] = paper_scores(gold, items, preds, tau)
        runs.append(per_paper)
    entry = {
        "arm": config.get("label") or arm.NAME, "module": arm_name, "config": config,
        "models": models, **fp,
        "gold_manifest_sha256": sha256_bytes((gold_dir / "manifest.json").read_bytes()),
        "scorer_version": gold_score.SPEC_VERSION, "tau": tau,
        "date": today or datetime.date.today().isoformat(), "note": note,
        "cost_usd": round(session.answers_cost, 4) if session else 0.0,
        "paid_now_usd": round(session.spent, 4) if session else 0.0,
        "model_calls": dict(session.calls) if session else {},
        "papers": len(runs[0]), "sources_sha256": {p: sources[p] for p in runs[0]}, "cache_hits": cache_hits,
        "repeats": runs, "summary": summarise(runs),
    }
    entry["id"] = f"{entry['arm']}-{fp['arm_sha256'][:10]}"
    return entry


def show(entries: list[dict]) -> str:
    kinds = ("spreadsheet", "markup_table", "pdf_table", "text", "figure")
    lines = ["| Entry | Date | Models | Runs | F1 | Recall | Precision | " + " | ".join(kinds) + " | Cost |",
             "|---|---|---|---:|---:|---:|---:|" + "---:|" * len(kinds) + "---:|"]
    def fmt(x):
        return "" if x is None else f"{x:.3f}"
    for e in entries:
        s = e["summary"]
        by = [fmt(s["recall_by_kind"].get(k, {}).get("micro")) for k in kinds]
        lines.append(f"| `{e['id']}` | {e['date']} | {', '.join(e['models']) or 'none'} | {len(e['repeats'])} | "
                     f"{fmt(s['f1_primary_macro'])} | {fmt(s['recall_primary_macro'])} | {fmt(s['precision_primary_macro'])} | "
                     + " | ".join(by) + f" | ${e['cost_usd']:.2f} |")
    return "\n".join(lines)


def parse_config(pairs: list[str]) -> dict:
    out = {}
    for pair in pairs:
        k, _, v = pair.partition("=")
        try:
            out[k] = json.loads(v)
        except json.JSONDecodeError:
            out[k] = v
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--arm", required=True)
    r.add_argument("--folders", required=True, type=Path)
    r.add_argument("--prepass", required=True, type=Path)
    r.add_argument("--gold", type=Path, default=GOLD / "dev")
    r.add_argument("--cache", type=Path, default=HERE / ".cache")
    r.add_argument("--repeats", type=int, default=1)
    r.add_argument("--config", nargs="*", default=[])
    r.add_argument("--note", default="")
    r.add_argument("--cap-usd", type=float, default=0.0, help="hard stop for paid model calls in this run")
    r.add_argument("--dry-run", action="store_true", help="score and print, do not append")
    c = sub.add_parser("compare")
    c.add_argument("a")
    c.add_argument("b")
    c.add_argument("--measure", default="f1_primary")
    sub.add_parser("show")
    args = ap.parse_args(argv)
    if args.cmd == "run":
        entry = run(args.arm, parse_config(args.config), args.folders, args.prepass, args.gold, args.cache,
                    args.repeats, args.note, cap_usd=args.cap_usd)
        if not args.dry_run:
            append_entry(entry)
        print(json.dumps({"id": entry["id"], **entry["summary"]}, indent=1))
    elif args.cmd == "compare":
        by_id = {e["id"]: e for e in read_ledger()}
        print(json.dumps(compare(by_id[args.a], by_id[args.b], args.measure), indent=1))
    else:
        print(show(read_ledger()))
    return 0


if __name__ == "__main__":
    sys.exit(main())

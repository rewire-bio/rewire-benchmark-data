#!/usr/bin/env python3
"""Score the record writer against the gold standard. No model call.

The gold says, for each table and spreadsheet cell, whether it is a result and which metric and
system the paper prints for it. For every gold result cell the extractor found, this reports:

- written: the share that became a result record, or the uncertainty of one (sd, se, CI columns);
  written specific leaves out results under the source-defined measure concept, and source-defined
  named is the share of those whose printed metric name is the gold's;
- metric agreement: of the written ones whose printed gold metric names a concept in the
  vocabulary, the share given that concept;
- system agreement: of the written ones, the share whose system label is the gold's printed system;
  system named counts as well a label that holds the gold's name as whole words.

Table cells are paired with extracted values by the gold scorer's own assignment (kb/gold/SCORER.md),
so text and figure values are not judged here.

    python kb/intake/eval.py --gold kb/gold/dev --preds <dir of <paper>.jsonl> [--out <file>]
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
for folder in (HERE, HERE.parent / "gold", HERE.parent / "experiments"):
    if str(folder) not in sys.path:  # pragma: no cover - depends on what was imported before
        sys.path.insert(0, str(folder))

import records  # noqa: E402
import score as gold_score  # noqa: E402

COUNTS = ("gold_results", "extracted", "written", "metric_judged", "metric_agree", "system_judged", "system_agree",
          "system_within", "specific", "source_defined", "source_defined_named", "system_created", "created_named")

CREATED = ("model", "method", "pipeline", "service")


def same(a: str, b: str) -> bool:
    """Two printed forms of one name: equal once case, spaces, punctuation and a final plural s are dropped."""
    a, b = (re.sub(r"[\W_]+", "", x.casefold()) for x in (a, b))
    return bool(a) and (a == b or a + "s" == b or a == b + "s")


def within(ours: str, gold: str) -> bool:
    """The gold's system name stands as whole words inside ours ("BLAST" in "Baseline BLAST"): the
    label carries its group heading with it."""
    words = lambda x: re.findall(r"[^\W_]+", x.casefold())  # noqa: E731
    a, b = words(ours), words(gold)
    return bool(b) and any(a[i:i + len(b)] == b for i in range(len(a) - len(b) + 1))


def systems_of(batch: list[dict]) -> dict[str, str]:
    """Result id to the reported name of its system."""
    by_id = {r["id"]: r for r in batch}
    out = {}
    for rec in batch:
        if rec["kind"] != "result":
            continue
        evaluation = by_id.get(next((l["target_id"] for l in rec["links"] if l["relation"] == "evaluation"), ""))
        config = by_id.get(next((l["target_id"] for l in (evaluation or {}).get("links", []) if l["relation"] == "system"), ""))
        if config:
            out[rec["id"]] = config["name"]
    return out


def pairs(gold: list[dict], items: dict, preds: list[dict], tau: float) -> dict[str, str]:
    """Gold cell id to the pred_id of the extracted value the scorer pairs it with: within a table
    first, then anywhere, as the scorer does."""
    cells = [gold_score.gold_cell(r) for r in gold if r["kind"] in ("spreadsheet", "markup_table", "pdf_table")]
    by_item: dict[str, list] = {}
    for c in cells:
        by_item.setdefault(c.item, []).append(c)
    taken: set = set()
    remaining, out = list(preds), {}
    for item, group in sorted(by_item.items()):
        got = gold_score.assign([p for p in remaining if p.get("table_ref") == item], group, taken, tau, "table", items)
        used = {id(m[0]) for m in got}
        remaining = [p for p in remaining if id(p) not in used]
        out.update({m[1].cell_id: m[0]["pred_id"] for m in got})
    for m in gold_score.assign(remaining, cells, taken, tau, "table", items):
        out.setdefault(m[1].cell_id, m[0]["pred_id"])
    return out


def score_paper(gold: list[dict], items: dict, preds: list[dict], built: dict, vocab, tau: float = 0.5,
                misses: list[dict] | None = None) -> dict[str, int]:
    """`built` is the writer's output: its records, and which spread values it attached to a result.
    `misses`, when given, gets one entry per judged cell the writer got wrong: {"cell", "what"
    (metric or system), "printed", "written", "gold", "labels" (the extracted labels of the value)}."""
    batch, attached = built["records"], built.get("uncertainty_of") or {}
    found = pairs(gold, items, preds, tau)
    written = {r["attributes"]["extraction_id"]: r for r in batch if r["kind"] == "result"}
    labels = {p["pred_id"]: [x for x in p.get("labels") or [] if x] for p in preds}
    system = systems_of(batch)
    n = dict.fromkeys(COUNTS, 0)
    for cell in gold:
        if cell.get("category") != "result" or cell["kind"] not in ("spreadsheet", "markup_table", "pdf_table"):
            continue
        n["gold_results"] += 1
        pred_id = found.get(cell["cell_id"])
        if pred_id is None:
            continue
        n["extracted"] += 1
        if pred_id in attached:
            n["written"] += 1  # kept as the uncertainty of the result beside it; no metric or system of its own
            continue
        rec = written.get(pred_id)
        if rec is None:
            continue
        n["written"] += 1
        sem = cell.get("semantic") or {}
        if rec["attributes"]["metric"] == records.SOURCE_DEFINED:
            n["source_defined"] += 1
            printed = next((q.split(": ", 1)[1] for q in rec["attributes"].get("metric_qualifier", "").split("; ")
                            if q.startswith("metric as printed: ")), "")
            gold_name = sem.get("metric_printed") or ""
            n["source_defined_named"] += same(printed, gold_name) or within(printed, gold_name) or within(gold_name, printed)
        else:
            n["specific"] += 1
        concept = sem.get("metric_concept") or vocab.named(sem.get("metric_printed") or "")[0]
        if concept and concept not in vocab.valid:
            concept = vocab.named(concept)[0] or concept  # the gold's older name for a concept: f1, auc-roc
        if concept:
            n["metric_judged"] += 1
            n["metric_agree"] += rec["attributes"]["metric"] == concept
            if misses is not None and rec["attributes"]["metric"] != concept:
                misses.append({"cell": cell["cell_id"], "what": "metric", "printed": sem.get("metric_printed") or "",
                               "written": rec["attributes"]["metric"], "gold": concept,
                               "labels": labels.get(pred_id, [])})
        if sem.get("system_printed"):
            n["system_judged"] += 1
            ours = system.get(rec["id"], "")
            n["system_agree"] += same(ours, sem["system_printed"])
            n["system_within"] += same(ours, sem["system_printed"]) or within(ours, sem["system_printed"])
            if misses is not None and not same(ours, sem["system_printed"]):
                misses.append({"cell": cell["cell_id"], "what": "system", "printed": sem["system_printed"],
                               "written": ours, "gold": sem["system_printed"],
                               "labels": labels.get(pred_id, [])})
    # Records the writer made for labels judged to name a system: how many the gold also names as one.
    named = [c["semantic"]["system_printed"] for c in gold if (c.get("semantic") or {}).get("system_printed")]
    for rec in batch:
        if rec["kind"] in CREATED and named:
            n["system_created"] += 1
            n["created_named"] += any(same(rec["name"], g) or within(rec["name"], g) or within(g, rec["name"]) for g in set(named))
    return n


def repository(gold: list[dict], preds: list[dict], vocab) -> dict[str, int]:
    """How the values read from the paper's own repository agree with the gold of the paper.

    A gold result cell printed with at least two decimals is paired with a repository value when
    exactly one rounds to it. For the pairs: whether the repository value's system label is the
    gold's system, and whether its metric is the gold's. `covered` over `gold_decimal` is the share
    of the paper's printed results the repository also holds."""
    from decimal import Decimal
    stored = []
    for p in preds:
        number = records.numeric(p["value"].strip())[0] if (p.get("file") or "").startswith("repository-") else None
        if number is not None:
            stored.append((Decimal(number), p))
    n = dict.fromkeys(("repository_values", "gold_decimal", "covered", "paired", "system_agree", "metric_judged", "metric_agree"), 0)
    n["repository_values"] = len(stored)
    for cell in gold:
        printed, percent = records.numeric(str(cell.get("printed_value") or "").strip())
        if cell.get("category") != "result" or printed is None or -Decimal(printed).as_tuple().exponent < 2:
            continue
        n["gold_decimal"] += 1
        twins = [p for number, p in stored if records.rounds_to(number, printed, True)]
        n["covered"] += bool(twins)
        if len(twins) != 1:
            continue
        n["paired"] += 1
        sem = cell.get("semantic") or {}
        ours = records.system_label(twins[0], vocab)
        n["system_agree"] += bool(sem.get("system_printed")) and (same(ours, sem["system_printed"]) or within(ours, sem["system_printed"]))
        concept = sem.get("metric_concept") or vocab.named(sem.get("metric_printed") or "")[0]
        if concept:
            n["metric_judged"] += 1
            n["metric_agree"] += vocab.metric(twins[0], twins[0].get("caption") or "")[0] == concept
    return n


def shares(n: dict[str, int]) -> dict[str, float | None]:
    def share(a, b):
        return round(n[a] / n[b], 4) if n[b] else None
    return {"written": share("written", "extracted"), "metric_agreement": share("metric_agree", "metric_judged"),
             "system_agreement": share("system_agree", "system_judged"),
            "system_named": share("system_within", "system_judged"),
            "written_specific": share("specific", "extracted"),
            "source_defined_named": share("source_defined_named", "source_defined"),
            "created_are_systems": share("created_named", "system_created")}


def run(gold_dir: Path, preds_dir: Path, vocab=None, build=None, systems=None) -> dict:
    """`build(paper, preds, source_id, doi)` returns the writer's output; the default links with the
    ranked matcher and, given `systems` (records.build's argument), makes records for new systems."""
    vocab = vocab or records.Vocab()
    if build is None:
        catalogue, matcher = records.catalogue_and_matcher()

        def build(paper, preds, source_id, doi):
            doc = {"work_id": f"doi:{doi}", "extractor_version": "eval", "records": preds}
            title = json.loads((gold_dir / paper / "metadata.json").read_text()).get("title") or ""
            return records.build(doc, source_id, title, catalogue, matcher, vocab, decide=getattr(catalogue, "decide", None),
                                 systems=systems)
    papers, total = {}, dict.fromkeys(COUNTS, 0)
    for folder in sorted(p for p in gold_dir.iterdir() if (p / "gold.jsonl").is_file()):
        preds_file = preds_dir / f"{folder.name}.jsonl"
        if not preds_file.is_file():
            continue
        meta = json.loads((folder / "metadata.json").read_text())
        gold = [json.loads(x) for x in (folder / "gold.jsonl").read_text().splitlines() if x.strip()]
        items = gold_score.load_items(folder / "items.json")
        preds = [json.loads(x) for x in preds_file.read_text().splitlines() if x.strip()]
        n = score_paper(gold, items, preds, build(folder.name, preds, meta["source_id"], meta["doi"]), vocab)
        papers[folder.name] = {**n, **shares(n)}
        for k in COUNTS:
            total[k] += n[k]
    scored = [p for p in papers.values() if p["written"] is not None]
    return {"papers": papers, "total": {**total, **shares(total)},
            "macro_written": round(sum(p["written"] for p in scored) / len(scored), 4) if scored else None}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--gold", required=True, type=Path)
    ap.add_argument("--preds", required=True, type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--cache", type=Path, help="model answer cache; with it, new systems are judged and created")
    ap.add_argument("--cap-usd", type=float, default=0.0)
    ap.add_argument("--repository", action="store_true", help="score repository values against the gold instead")
    args = ap.parse_args(argv)
    if args.repository:
        vocab, total = records.Vocab(), {}
        for folder in sorted(p for p in args.gold.iterdir() if (args.preds / f"{p.name}.jsonl").is_file()):
            gold = [json.loads(x) for x in (folder / "gold.jsonl").read_text().splitlines() if x.strip()]
            preds = [json.loads(x) for x in (args.preds / f"{folder.name}.jsonl").read_text().splitlines() if x.strip()]
            for k, v in repository(gold, preds, vocab).items():
                total[k] = total.get(k, 0) + v
        print(json.dumps(total))
        return 0
    judge = None
    if args.cache:
        import llm
        import systems
        session = llm.Session(args.cache, args.cap_usd)
        judge = lambda candidates, title: systems.judge(candidates, title, session)  # noqa: E731
    result = run(args.gold, args.preds, systems=judge)
    if args.out:
        args.out.write_text(json.dumps(result, indent=1) + "\n")
    print(json.dumps({"papers": len(result["papers"]), "macro_written": result["macro_written"], **result["total"]}))
    return 0


if __name__ == "__main__":
    sys.exit(main())

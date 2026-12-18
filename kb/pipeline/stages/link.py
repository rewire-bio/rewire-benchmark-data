"""Stage link: which model, benchmark and dataset record each extracted value belongs to.

Input: the extraction. Output: one decision per value, made by a matcher from kb/linking (default
`ranked`, no model) against the store's names, with this paper's own records hidden.

Eval, free: the share of values given a system. For a paper in the linking benchmark
(kb/linking/benchmark, built from the store's curated locators), the same matcher is scored on that
paper's items: found, wrong, duplicate and merged for each slot (kb/linking/README.md).
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import legacy
from kb.pipeline.contracts import EvalResult, Extraction, LinkDecision, Links, Work
from kb.pipeline.stage import Context, Stage

LINKING = legacy.KB / "linking"
SETS = ("dev", "test", "gold")


@cache
def catalogue() -> Any:  # pragma: no cover - reads the whole store; tests pass their own
    store = legacy.module("link_store").Store()
    cat = legacy.module("link_catalogue").Catalogue(store, store.reach())
    cat.store = store
    return cat


@cache
def benchmark_items() -> dict[str, list[dict[str, Any]]]:  # pragma: no cover - reads the benchmark files
    load = legacy.module("link_benchmark").load
    out: dict[str, list[dict[str, Any]]] = {}
    for name in SETS:
        for item in load(name):
            out.setdefault(item["paper"], []).append({**item, "set": name})
    return out


def store_paper(work: Work, cat: Any) -> str:
    """The store's paper id for this work: the paper of the main article's source record."""
    for role in ("article-xml", "article-pdf", "article-html"):
        for f in work.files:
            if f.role == role and f.source_ids:
                sid = sorted(f.source_ids)[0]
                return cat.store.paper_of.get(sid, sid)
    return work.work_id


def labels_of(rec: dict[str, Any]) -> list[str]:
    """What locates a value: the printed system of a text result, then the table labels."""
    out = [rec["system"]] if rec.get("system") else []
    return out + [x for x in rec.get("labels") or [] if x]


class LinkStage(Stage):
    name = "link"
    folder = "links"
    output = Links
    needs = ("extract",)

    def settings(self) -> dict[str, Any]:
        return {"matcher": "ranked"}

    def code_files(self) -> list[Path]:
        return [Path(__file__), *(LINKING / f for f in ("link_match.py", "link_catalogue.py", "link_store.py"))]

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Links:
        extraction = inputs["extract"]
        assert isinstance(extraction, Extraction)
        cat = ctx.settings.get("catalogue", catalogue)()
        matcher_name = self.settings()["matcher"]
        matcher = legacy.module("link_match").MATCHERS[matcher_name]
        paper = store_paper(work, cat)
        decisions = []
        for rec in extraction.records:
            r = rec.model_dump()
            labels = labels_of(r)
            item = {
                "labels": labels,
                "locator": " ".join(filter(None, [r.get("table_ref"), r.get("context")])),
                "paper": paper,
                "paper_title": work.title,
            }
            found = matcher(item, cat)
            decisions.append(
                LinkDecision(
                    pred_id=rec.pred_id, labels=labels, **{k: found.get(k) for k in ("system", "benchmark", "dataset")}
                )
            )
        return Links(work_id=work.work_id, paper=paper, matcher=matcher_name, decisions=decisions)

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Links)
        n = len(output.decisions)
        metrics: dict[str, float | int | None] = {
            "values": n,
            **{
                f"{slot}_linked": round(sum(getattr(d, slot) is not None for d in output.decisions) / n, 4)
                if n
                else None
                for slot in ("system", "benchmark", "dataset")
            },
        }
        items = ctx.settings.get("benchmark_items", benchmark_items)().get(output.paper, [])
        if not items:
            return EvalResult(status="measured", metrics=metrics, notes=["paper not in the linking benchmark"])
        score = legacy.module("link_score")
        cat = ctx.settings.get("catalogue", catalogue)()
        preds = score.predict(output.matcher, items, cat)
        per = score.per_paper(items, preds)
        for slot, papers in per.items():
            for measure, value in papers.get(output.paper, {}).items():
                metrics[f"key_{slot}_{measure}"] = round(value, 4)
        sets = sorted({i["set"] for i in items})
        return EvalResult(
            status="measured",
            metrics={**metrics, "key_items": len(items)},
            notes=[f"scored on {len(items)} linking benchmark items ({', '.join(sets)})"],
        )

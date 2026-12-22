"""Stage link: which model, benchmark and dataset record each extracted value belongs to.

Input: the extraction. Output: one decision per value, made by a matcher from kb/linking (default
`ranked`, no model) against the store's names, with this paper's own records hidden.

The environment variable PIPELINE_LINK_MATCHER=model makes the stage ask the model matcher
(kb/linking/link_model.py) which candidate each value's labels and table caption name. That costs
money, is charged to the run's budget and stops the run at its cap. The matcher is a setting, so the
stage version differs between the two and their outputs are stored apart.

Eval, free: the share of values given a system. For a paper in the linking benchmark
(kb/linking/benchmark, built from the store's curated locators), the same matcher is scored on that
paper's items: found, wrong, duplicate and merged for each slot (kb/linking/README.md). With the
model matcher the key is scored with `ranked`, so the eval stays
free; the model matcher's own score is kept by the linking-eval workflow in kb/linking/ledger.jsonl.
"""

from __future__ import annotations

import os
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import legacy, writer_rules
from kb.pipeline.contracts import EvalResult, Extraction, LinkDecision, Links, Work
from kb.pipeline.stage import Context, Stage, Stop

LINKING = legacy.KB / "linking"
SETS = ("dev", "test", "gold")
MATCHERS = ("ranked", "model")
FREE = "ranked"  # scores the benchmark key when the stage's own matcher costs money


def chosen_matcher() -> str:
    name = os.environ.get("PIPELINE_LINK_MATCHER") or "ranked"
    if name not in MATCHERS:
        raise ValueError(f"PIPELINE_LINK_MATCHER must be one of {', '.join(MATCHERS)}, not {name!r}")
    return name


def out_of_credit(error: Exception) -> bool:
    """The API refused the call because the account's spend limit is reached. No later call in this
    run can succeed, so the run stops as it does at its own cap and finished papers keep their outputs."""
    return "usage limits" in str(error) or "credit balance" in str(error)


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
        matcher = chosen_matcher()
        if matcher == "model":
            return {"matcher": matcher, "voters": legacy.module("link_model").voters()}
        return {"matcher": matcher}

    def code_files(self) -> list[Path]:
        files = ["link_match.py", "link_catalogue.py", "link_store.py"]
        if self.settings()["matcher"] == "model":
            files += ["link_model.py", "prompts/pick_system.md"]
        # The writer's rules are scored in this stage's eval (writer_rules.py), so a change to them
        # runs the stage again; its decisions do not depend on them.
        rules = [Path(writer_rules.__file__), legacy.KB / "intake/records.py", legacy.KB / "intake/eval.py"]
        return [Path(__file__), *(LINKING / f for f in files), *rules]

    def ask(self, items: list[dict[str, Any]], cat: Any, ctx: Context) -> dict[str, dict[str, Any]]:
        """The model matcher's choice for every value of one paper, charged to the run's budget."""
        llm = legacy.module("llm")
        make = ctx.settings.get(
            "session",
            lambda cap: llm.Session(
                ctx.settings.get("cache", legacy.KB / "experiments/.cache"), cap, fallback=llm.FALLBACK
            ),
        )
        session = make(ctx.budget.left)
        try:
            return legacy.module("link_model").match_paper(items, cat, cat.store.records, session)
        except llm.BudgetExceeded as stop:
            raise Stop(str(stop)) from stop
        except Exception as error:
            if not out_of_credit(error):
                raise
            raise Stop(f"the API account has no credit left: {error}") from error
        finally:
            ctx.budget.charge(session.spent)

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Links:
        extraction = inputs["extract"]
        assert isinstance(extraction, Extraction)
        cat = ctx.settings.get("catalogue", catalogue)()
        matcher_name = self.settings()["matcher"]
        paper = store_paper(work, cat)
        items = []
        for rec in extraction.records:
            r = rec.model_dump()
            items.append(
                {
                    "id": rec.pred_id,
                    "labels": labels_of(r),
                    "locator": " ".join(filter(None, [r.get("table_ref"), r.get("context")])),
                    "caption": r.get("caption") or "",
                    "paper": paper,
                    "paper_title": work.title,
                }
            )
        if matcher_name == "model":
            found = self.ask(items, cat, ctx) if items else {}
        else:
            matcher = legacy.module("link_match").MATCHERS[matcher_name]
            found = {item["id"]: matcher(item, cat) for item in items}
        decisions = [
            LinkDecision(
                pred_id=item["id"],
                labels=item["labels"],
                **{k: found[item["id"]].get(k) for k in ("system", "benchmark", "dataset")},
            )
            for item in items
        ]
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
        notes: list[str] = []
        extraction = inputs.get("extract")
        if isinstance(extraction, Extraction):
            rules = ctx.settings.get("writer_rules", writer_rules.score)
            try:
                found = dict(rules(work, extraction, ctx.settings.get("catalogue", catalogue)()))
                notes.extend(found.pop("notes", []))
                metrics.update(found)
            except Exception as error:  # a fault in the side score must not cost the stage its output
                notes.append(f"writer rules not scored: {type(error).__name__}: {error}"[:300])
        items = ctx.settings.get("benchmark_items", benchmark_items)().get(output.paper, [])
        if not items:
            return EvalResult(status="measured", metrics=metrics, notes=[*notes, "paper not in the linking benchmark"])
        score = legacy.module("link_score")
        cat = ctx.settings.get("catalogue", catalogue)()
        preds = score.predict(FREE if output.matcher == "model" else output.matcher, items, cat)
        per = score.per_paper(items, preds)
        for slot, papers in per.items():
            for measure, value in papers.get(output.paper, {}).items():
                metrics[f"key_{slot}_{measure}"] = round(value, 4)
        sets = sorted({i["set"] for i in items})
        return EvalResult(
            status="measured",
            metrics={**metrics, "key_items": len(items)},
            notes=[*notes, f"scored on {len(items)} linking benchmark items ({', '.join(sets)})"],
        )

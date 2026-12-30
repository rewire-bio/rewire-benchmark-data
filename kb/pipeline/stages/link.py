"""Stage link: which model, benchmark and dataset record each extracted value belongs to.

Input: the extraction and the source store. Output: one decision per value, made by a matcher from kb/linking (default
`ranked`, no model) against the store's names, with this paper's own records hidden.

The environment variable PIPELINE_LINK_MATCHER=model makes the stage ask the model matcher
(kb/linking/link_model.py) which candidate each value's labels and table caption name. That costs
money, is charged to the run's budget and stops the run at its cap. The matcher is a setting, so the
stage version differs between the two and their outputs are stored apart.

PIPELINE_LINK_CONTEXT=store adds what the source store prints around each value: the row and column
labels the extractor's own labels lack (a label printed once for a group of rows, the section a row
stands under) and, where the extractor gave no caption, the table's label, caption and footnotes.
The stage finds them through `structure.store.Index` from the value's address (`printed_at`) and
opens no source file. The default is `extractor`, the labels as extracted, until a logged round
shows that the store's context links more values. It is a setting too.

PIPELINE_LINK_MATCHER=resolve adds the two-step linker (kb/pipeline/agent/resolve.py) for the values
the ranked matcher leaves without a system, and for the links it made on thin grounds (`doubted`: a
record named only by words inside a label, or from a label outside the table's system column), which
stand unless the model reads another system: a model names each label's system from what the source
store prints around its table, with no candidates shown, then the paper's distinct names are matched
to records. PIPELINE_LINK_RESOLVE_MODEL names the model (default Haiku 5.5). Paid, inside the run's cap.

Eval, free: the share of values given a system. For a paper in the linking benchmark
(kb/linking/benchmark, built from the store's curated locators), the same matcher is scored on that
paper's items: found, wrong, duplicate and merged for each slot (kb/linking/README.md). With the
model matcher the key is scored with `ranked`, so the eval stays
free; the model matcher's own score is kept by the linking-eval workflow in kb/linking/ledger.jsonl.
"""

from __future__ import annotations

import os
import shutil
import tempfile
import threading
from collections import Counter
from functools import cache
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import headings, legacy, readings, writer_rules
from kb.pipeline.agent import cast as casting
from kb.pipeline.contracts import (
    Cast,
    EvalResult,
    ExtractedValue,
    Extraction,
    LinkDecision,
    Links,
    Reading,
    Structured,
    Work,
)
from kb.pipeline.stage import Context, Stage, Stop, out_of_credit
from kb.pipeline.stages.cast import setting as cast_setting
from kb.pipeline.structure import pdf
from kb.pipeline.structure.store import Index

LINKING = legacy.KB / "linking"
SETS = ("dev", "test", "gold")
MATCHERS = ("ranked", "fuzzy", "dense", "glinker", "model", "resolve")
AGENT = Path(__file__).resolve().parent.parent / "agent"
KNOWN = 30  # most of the paper's already linked systems offered to the two-step linker as candidates
RESOLVE_TOKENS = 32_000  # room for one reply of the two-step linker
RESOLVE_MODEL = "claude-haiku-5-5"  # the model the context probe scored the two-step linker with
WHOLE_NAME = 3  # the place a candidate has when a whole label is the record's name (link_match.candidates)
FREE = "ranked"  # scores the benchmark key when the stage's own matcher costs money


def chosen_matcher() -> str:
    name = os.environ.get("PIPELINE_LINK_MATCHER") or "ranked"
    if name not in MATCHERS:
        raise ValueError(f"PIPELINE_LINK_MATCHER must be one of {', '.join(MATCHERS)}, not {name!r}")
    return name


CONTEXTS = ("extractor", "store")


def chosen_context() -> str:
    name = os.environ.get("PIPELINE_LINK_CONTEXT") or "extractor"
    if name not in CONTEXTS:
        raise ValueError(f"PIPELINE_LINK_CONTEXT must be one of {', '.join(CONTEXTS)}, not {name!r}")
    return name


def around(rec: ExtractedValue, index: Index) -> tuple[list[str], str]:
    """What the store prints around a value: its row and column labels, and the table's caption.
    Nothing for a value with no address, or one that is not a table cell."""
    place = index.at(rec.printed_at) if rec.printed_at else None
    if place is None:
        return [], ""
    found = index.context(*place)
    caption = " ".join(x for x in (found["table"], found["caption"], found["footnotes"]) if x)
    return [*found["rows"], *found["columns"]], caption


def with_context(item: dict[str, Any], rec: ExtractedValue, index: Index) -> dict[str, Any]:
    """The item with the store's labels that it lacks, after its own, and a caption if it has none."""
    labels, caption = around(rec, index)
    have = {pdf.squash(x) for x in item["labels"]}
    more = []
    for label in labels:
        if pdf.squash(label) not in have:
            have.add(pdf.squash(label))
            more.append(label)
    return {**item, "labels": item["labels"] + more, "caption": item["caption"] or caption, "from_store": len(more)}


MADE = threading.local()  # the index folders this thread's paper made, removed when its run ends


def store_index(structured: Structured, ctx: Context) -> Index:
    """The paper's stored document as an index in a folder of its own, which `cleared` removes."""
    folder = ctx.workdir / "link-store"
    folder.mkdir(parents=True, exist_ok=True)
    made = Path(tempfile.mkdtemp(dir=folder))
    MADE.folders = [*getattr(MADE, "folders", []), made]
    return Index.of(headings.continued(structured.document), made)


def cleared() -> None:
    """Remove the index folders made for the paper just run: each is a copy of its document (some
    megabytes), and a round of runs left hundreds of them behind."""
    for made in getattr(MADE, "folders", []):
        shutil.rmtree(made, ignore_errors=True)
    MADE.folders = []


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


def reader() -> dict[str, str]:
    """The agent that reads tables, when the read stage is on: the stages that apply its readings
    carry it in their version, so an output made with readings is not taken for one made without."""
    from kb.pipeline.stages import read  # here: that module is imported after this one

    agent = read.chosen()
    return {"table_reading": ":".join(agent)} if agent else {}


def labels_of(rec: dict[str, Any]) -> list[str]:
    """What locates a value: the printed system of a text result, then the table labels."""
    out = [rec["system"]] if rec.get("system") else []
    return out + [x for x in rec.get("labels") or [] if x]


SURE_PLACE = 2  # a record named by a whole label or by the start of one
COLUMN_SHARE = 2 / 3
COLUMN_VALUES = 3


def squashed(text: str) -> str:
    return "".join(ch for ch in text.casefold() if ch.isalnum())


def says(named: str | None, record: dict) -> bool:
    """Whether a name the model read contains the record's name, or nothing was read at all."""
    if not named:
        return True
    names = (record.get("name"), (record.get("attributes") or {}).get("reported_name"))
    return any(squashed(name) in squashed(named) for name in names if name and squashed(name))


def doubted(items: list[dict], out: dict[str, dict], cat: Any) -> set[str]:
    """The values whose free link rests on thin grounds, so the model is asked about them too.

    Two grounds are thin. The record's name was found only as words inside a label or outside the labels
    ("AssayFormer (GenePT-PCA)" is not the method PCA). Or it was found in a label that is not where the
    value's table keeps its systems: when two thirds of a table's linked values take their system from one
    label place, a value linked from another place ("snv" beside the unknown "Union") is doubted."""
    match = legacy.module("link_match")
    place: dict[str, int | None] = {}
    votes: dict[tuple, Counter] = {}
    unsure = set()
    for item in items:
        system = (out.get(item["id"]) or {}).get("system")
        if not system:
            continue
        rank = next((r for r, entity, _ in match.candidates(item, cat, "system") if entity == system), None)
        label = match.system_label(item, cat, system)
        place[item["id"]] = item["labels"].index(label) if label else None
        if rank is None or rank[0] < SURE_PLACE:
            unsure.add(item["id"])
        elif label:
            votes.setdefault(match.table_of(item), Counter())[place[item["id"]]] += 1
    for item in items:
        tally = votes.get(match.table_of(item))
        if item["id"] not in place or item["id"] in unsure or not tally:
            continue
        column, most = tally.most_common(1)[0]
        if most >= COLUMN_VALUES and most >= COLUMN_SHARE * sum(tally.values()) and place[item["id"]] != column:
            unsure.add(item["id"])
    return unsure


class LinkStage(Stage):
    name = "link"
    folder = "links"
    output = Links
    needs = ("extract", "structure", "read", "cast")

    def settings(self) -> dict[str, Any]:
        matcher = chosen_matcher()
        # The default context is left out, so outputs made before the setting existed stay current.
        context = {"context": chosen_context()} if chosen_context() != CONTEXTS[0] else {}
        if matcher == "model":
            return {"matcher": matcher, "voters": legacy.module("link_model").voters(), **context, **self.model_route()}
        if matcher == "resolve":
            from kb.pipeline.agent import match_agent  # here, not at the top, as in `resolved`

            model = os.environ.get("PIPELINE_LINK_RESOLVE_MODEL") or RESOLVE_MODEL
            # The matching agent's part is left out when it is off, so outputs made without it stay current.
            return {
                "matcher": matcher,
                "model": model,
                **match_agent.setting(),
                **reader(),
                **cast_setting(),
                **self.model_route(),
            }
        return {"matcher": matcher, **context}

    def of_work(self, work: Work) -> Any:
        # the catalogue is built from the store's entity records, not from a stage: a corrected
        # record must not leave a stored link standing (rule P2)
        return {"entities": legacy.entities()}

    def code_files(self) -> list[Path]:
        files = ["link_match.py", "link_catalogue.py", "link_store.py"]
        if self.settings()["matcher"] == "model":
            files += ["link_model.py", "prompts/pick_system.md"]
        own = [AGENT / "resolve.py", AGENT / "context_probe.py"] if self.settings()["matcher"] == "resolve" else []
        if "match_agent" in self.settings():
            own += [AGENT / "match_agent.py", AGENT / "harness.py"]
        # The writer's rules are scored in this stage's eval (writer_rules.py), so a change to them
        # runs the stage again; its decisions do not depend on them.
        rules = [Path(writer_rules.__file__), legacy.KB / "intake/records.py", legacy.KB / "intake/eval.py"]
        own += [Path(readings.__file__), AGENT / "blocks.py"] if reader() else []
        own += [AGENT / "cast.py"] if cast_setting() else []
        return [Path(__file__), Path(headings.__file__), *own, *(LINKING / f for f in files), *rules]

    def paid(self, ctx: Context, work: Any) -> Any:
        """Run `work(session)` on a model session, charged to the run's budget, stopping at the cap."""
        llm = legacy.module("llm")
        make = ctx.settings.get(
            "session",
            lambda cap: llm.Session(
                ctx.settings.get("cache", legacy.KB / "experiments/.cache"), cap, fallback=llm.FALLBACK
            ),
        )
        session = make(ctx.budget.left)
        try:
            return work(session)
        except llm.BudgetExceeded as stop:
            raise Stop(str(stop)) from stop
        except Exception as error:
            if not out_of_credit(error):
                raise
            raise Stop(f"the API account has no credit left: {error}") from error
        finally:
            ctx.budget.charge(session.spent)

    def resolved(
        self, work: Work, extraction: Extraction, inputs: dict[str, BaseModel], items: list[dict], cat: Any, paper: str,
        ctx: Context,
    ) -> dict[str, dict[str, Any]]:  # fmt: skip
        """The ranked matcher's decision for each value, and the two-step linker's system where it found none."""
        structured = inputs["structure"]
        assert isinstance(structured, Structured)
        from kb.pipeline.agent import (
            match_agent,
            resolve,
        )  # here, not at the top: the probe imports e2e, which imports the stages

        index = store_index(structured, ctx)
        model = self.settings()["model"]
        ranked = legacy.module("link_match").MATCHERS[FREE]

        def work_on(session: Any) -> dict[str, dict]:
            def ask(prompt: str, text: str, schema: dict) -> dict | None:
                content = [{"type": "text", "text": text}]
                # 12,000 cut DeepSeek's replies short on long tables; a cut reply is paid for and gives nothing
                return session.ask(model, prompt, content, schema, 0, effort="low", max_tokens=RESOLVE_TOKENS)["data"]

            return resolve.resolve_paper(
                left,
                index,
                work.title or "",
                paper,
                cat,
                cat.store.records,
                ask,
                known,
                match_names,
                subjects,
                conditions,
                listed,
            )

        # With the matching agent on, step two can look in the knowledge graph (match_agent.py); the
        # agent draws on the run's one budget, as the metric agent does.
        on, match_names = match_agent.chosen(), None
        if on:
            cache = ctx.settings.get("agent_cache", legacy.KB / "experiments/.cache/agent")
            match_names = ctx.settings.get("match_agent", match_agent.matcher)(
                on, cache, ctx.budget.cap_usd, ctx.budget
            )

        # The free matcher's sure links are kept; the model is asked about the values it left unlinked and
        # about the links it made on thin grounds, which stand unless the model reads another system.
        out = {item["id"]: ranked(item, cat) for item in items}
        # A value a table reading gave a subject (kb/pipeline/readings.py) is linked like any other,
        # from the labels the extractor gave it, so the questions asked are the ones asked without a
        # reading. The reading adds two things. A record the free matcher found in a label the reading
        # does not call the subject (a dataset's name, a setting) is asked about; and of the names
        # step one read for a value's labels, the one read for the subject label is taken first.
        reading = inputs.get("read")
        told = (
            readings.applied(extraction, reading, headings.continued(structured.document))[0].records
            if isinstance(reading, Reading)
            else []
        )
        held = inputs.get("cast")
        if isinstance(held, Cast) and told:
            # the paper's cast moved some subjects to another label of the value: that label is the subject here too
            told = casting.applied(extraction.model_copy(update={"records": told}), held).records
        subjects = {
            rec.pred_id: rec.labels[0] if "member" in ((rec.model_extra or {}).get("cast") or {}) else rec.system
            for rec in told
            if readings.told(rec) and rec.system
        }
        named_by_reading = {pred_id: resolve.squash(subject) for pred_id, subject in subjects.items()}
        # the conditions a reading gave a value ("Protenix predicted complexes"), under its subject label
        conditions = {
            rec.pred_id: {named_by_reading[rec.pred_id]: given}
            for rec in told
            if rec.pred_id in named_by_reading
            and (given := [c for c in (readings.told(rec) or {}).get("conditions") or [] if c])
        }
        listed = frozenset(
            resolve.squash(n) for m in (held.members if isinstance(held, Cast) else []) for n in [m.name, *m.printed]
        )
        by_id = {item["id"]: item for item in items}
        for rec in told:
            # A condition the reading took from the caption or the text ("Davis dataset") is on no
            # label of the value, so the free matcher never saw it: where it names a benchmark or a
            # dataset outright, and the labels gave none, the value was measured on that one.
            said, item = readings.told(rec) or {}, by_id.get(rec.pred_id)
            own = {resolve.squash(x) for x in (item or {}).get("labels") or []}
            stated = [c for c in said.get("conditions") or [] if c and resolve.squash(c) not in own]
            if not item or not stated:
                continue
            for slot in ("benchmark", "dataset"):
                if out[rec.pred_id].get(slot):
                    continue
                sure = [
                    entity
                    for rank, entity, _ in legacy.module("link_match").candidates(
                        {**item, "labels": stated, "locator": "", "caption": ""}, cat, slot
                    )
                    if rank[0] >= SURE_PLACE
                ]
                if sure:
                    out[rec.pred_id] = {**out[rec.pred_id], slot: sure[0]}
        unsure = doubted(items, out, cat)
        match = legacy.module("link_match")
        for item in items:
            system = out[item["id"]].get("system")
            if system and item["id"] in named_by_reading:
                found_in = match.system_label(item, cat, system)
                # unless that label is the record's own name and nothing more ("CNN", "ESM-2"): a
                # known system named outright is surer than where a reading places the subject
                whole = any(
                    entity == system and text == found_in and rank[0] == WHOLE_NAME
                    for rank, entity, text in match.candidates(item, cat, "system")
                )
                # nor when the reading gave that very name as a condition of the value: the table
                # compares something else under it (scoring tools, on structures predicted by a model)
                at = resolve.squash(found_in or "")
                under = any(
                    at and at in resolve.squash(c)
                    for c in conditions.get(item["id"], {}).get(named_by_reading[item["id"]], [])
                )
                if at != named_by_reading[item["id"]] and (not whole or under):
                    unsure.add(item["id"])
        for pred_id, found in out.items():
            free = "no record matched by the free matcher" if not found.get("system") else "free match"
            out[pred_id] = {**found, "why": f"{free}, doubted" if pred_id in unsure else free}
            if pred_id in named_by_reading:
                out[pred_id]["why"] += "; the table reading said which label names the system"
        left = [
            rec for rec in extraction.records if rec.pred_id in unsure or not (out.get(rec.pred_id) or {}).get("system")
        ]
        linked = Counter(
            found["system"] for pred_id, found in out.items() if found.get("system") and pred_id not in unsure
        )
        known = tuple(system for system, _ in linked.most_common(KNOWN))
        named = self.paid(ctx, work_on) if left and items else {}
        for pred_id, found in named.items():
            if found.get("other_row"):
                # the only names the model read for its labels are another row's: a link made on
                # thin grounds does not stand on that (a CNN's rows matched to "DELFI")
                if pred_id in unsure:
                    out[pred_id] = {**out[pred_id], "system": None}
                    out[pred_id]["why"] += "; the model read only another row's names: link dropped"
                elif pred_id in out:
                    out[pred_id]["why"] += "; the model read only another row's names"
                continue
            if (
                pred_id in unsure
                and not found["system"]
                and not found.get("new")
                and says(found["named"], cat.store.records[out[pred_id]["system"]])
            ):
                out[pred_id]["why"] += (
                    f"; the model read {found['named']!r}, which holds the record's name: link stands"
                )
                continue  # the model read the same system under the paper's fuller name: the record stands
                # (not when step two looked and answered "new": "Fast-BWA" beside the row "BWA" is a
                # system of its own, and "deep forest" is not a record named "Forest")
            if pred_id in out and found["system"]:
                read = f"; the model read {found['named']!r} and step two matched a record"
                out[pred_id] = {**out[pred_id], "system": found["system"], "why": out[pred_id]["why"] + read}
            elif pred_id in out and found["named"]:
                read = f"; the model read {found['named']!r} and " + (
                    "step two answered new" if found.get("new") else "no record matched"
                )
                out[pred_id] = {**out[pred_id], "system": None, "why": out[pred_id]["why"] + read}
                # no record matched: the name the paper gives the system goes to the writer, which
                # would otherwise name a new system after the value's first label ("TF", "100M")
                out[pred_id] = {**out[pred_id], "named": found["named"], "quote": found.get("quote") or None}
            elif pred_id in out:
                out[pred_id]["why"] += "; the model read no name"
        return out

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Links:
        try:
            return self.linked(work, inputs, ctx)
        finally:
            cleared()

    def linked(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Links:
        extraction = inputs["extract"]
        assert isinstance(extraction, Extraction)
        structured = inputs.get("structure")
        if isinstance(structured, Structured):
            # a row printed under the row it varies gets that row's name (kb/pipeline/headings.py)
            extraction = headings.told_apart(extraction, headings.continued(structured.document))
        cat = ctx.settings.get("catalogue", catalogue)()
        matcher_name = self.settings()["matcher"]
        paper = store_paper(work, cat)
        context, index = chosen_context(), None
        if context == "store":
            structured = inputs["structure"]
            assert isinstance(structured, Structured)
            index = store_index(structured, ctx)
        mentions_out = inputs.get("mentions")
        abbrevs: dict[str, str] = {}
        if mentions_out is not None and hasattr(mentions_out, "mentions"):
            for m in mentions_out.mentions:
                if getattr(m, "by", None) == "abbreviation" and getattr(m, "long", None):
                    abbrevs.setdefault(m.text.casefold(), m.long)
        items = []
        for rec in extraction.records:
            r = rec.model_dump()
            raw_labels = labels_of(r)
            if abbrevs:
                expanded = [abbrevs[lbl.casefold()] for lbl in raw_labels if lbl.casefold() in abbrevs]
                raw_labels = list(dict.fromkeys([*raw_labels, *expanded]))
            item = {
                "id": rec.pred_id,
                "labels": raw_labels,
                "locator": " ".join(filter(None, [r.get("table_ref"), r.get("context")])),
                "caption": r.get("caption") or "",
                "paper": paper,
                "paper_title": work.title,
            }
            items.append(with_context(item, rec, index) if index else item)
        if matcher_name == "model":
            match = legacy.module("link_model").match_paper
            found = self.paid(ctx, lambda session: match(items, cat, cat.store.records, session)) if items else {}
        elif matcher_name == "resolve":
            found = self.resolved(work, extraction, inputs, items, cat, paper, ctx)
        else:
            matcher = legacy.module("link_match").MATCHERS[matcher_name]
            found = {item["id"]: matcher(item, cat) for item in items}
        decisions = [
            LinkDecision(
                pred_id=item["id"],
                labels=item["labels"],
                **{k: found[item["id"]].get(k) for k in ("system", "benchmark", "dataset", "named", "quote", "why")},
            )
            for item in items
        ]
        helped = sum(bool(item.get("from_store")) for item in items)
        return Links(
            work_id=work.work_id,
            paper=paper,
            matcher=matcher_name,
            context=context,
            values_with_store_labels=helped,
            decisions=decisions,
        )

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Links)
        n = len(output.decisions)
        metrics: dict[str, float | int | None] = {
            "values": n,
            "values_with_store_labels": output.values_with_store_labels,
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
            structured = inputs.get("structure")
            try:
                if rules is writer_rules.score and isinstance(structured, Structured):
                    found = dict(rules(work, extraction, ctx.settings.get("catalogue", catalogue)(),
                                       document=headings.continued(structured.document)))  # fmt: skip
                else:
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
        preds = score.predict(FREE if output.matcher != FREE else output.matcher, items, cat)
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

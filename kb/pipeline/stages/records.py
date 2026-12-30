"""Stage records: extracted values written as needs_review store records (kb/intake/records.py).

Input: the extraction and the links. Output: the record batch, the systems it could not place
(entity requests) and the metric names outside the vocabulary. The writer is owned by the intake
thread; until it is merged this stage runs as a stub.

The writer asks a matcher for each value's system, benchmark and dataset. It is given `ranked`,
which repeats what the link stage decided when that stage ran `ranked`. When the link stage ran
another matcher (the model), the writer is given that stage's system for each value instead.

Eval, free: every record passes the contract model; every result links to an evaluation in the
batch or the store; every record is needs_review; every result whose value has an address in the
source store carries that address in `locator`; and how many extracted values became results.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import arrows, data_records, directions, headings, legacy, readings
from kb.pipeline.agent import blocks, harness, step
from kb.pipeline.agent import cast as casting
from kb.pipeline.contracts import Cast, EvalResult, Extraction, Links, Reading, RecordBatch, Structured, Work
from kb.pipeline.stage import Context, Stage, Stop, out_of_credit
from kb.pipeline.stages import compare as compare_stage
from kb.pipeline.stages.cast import setting as cast_setting
from kb.pipeline.stages.link import catalogue, reader

WRITER = "intake/records.py"
WRITER_USD = 0.5  # the most the writer's own calls may cost a paper when the metric agent is on
METRICS = "linking/link_metric.py"
SYSTEMS = [legacy.KB / "intake/systems.py", legacy.KB / "intake/prompts/systems.md"]
RESULTS = [legacy.KB / "intake/results.py", legacy.KB / "intake/prompts/results.md"]
GATE = "PIPELINE_RESULTS_GATE"


DIRECTIONS = (
    "PIPELINE_DIRECTIONS"  # set to 0: the paper is not asked which way is better where the concept does not say
)
DATA_RECORDS = "PIPELINE_DATA_RECORDS"  # set to 1: the data the cast lists becomes dataset and benchmark records
RECORDS_MODELS = "PIPELINE_RECORDS_MODELS"  # set to off: run records stage 100% deterministically (no LLM calls)
RECORDS_MODEL = "PIPELINE_RECORDS_MODEL"  # optional model override for systems, results gate, and directions


def records_models_on(environ: dict[str, str] | None = None) -> bool:
    """Whether the records stage may invoke its one-call LLM helpers (results gate, systems judge,
    metric naming, directions). PIPELINE_RECORDS_MODELS=off runs deterministically."""
    return ((os.environ if environ is None else environ).get(RECORDS_MODELS) or "on").strip().lower() not in (
        "0",
        "off",
        "false",
    )


def records_model(environ: dict[str, str] | None = None) -> str | None:
    name = ((os.environ if environ is None else environ).get(RECORDS_MODEL) or "").strip()
    return name or None


def data_named(environ: dict[str, str] | None = None) -> bool:
    """Whether a value's evaluation links to a record of the data the paper's own list names
    (kb/pipeline/data_records.py): only when PIPELINE_DATA_RECORDS is set, and the cast lists data."""
    return ((os.environ if environ is None else environ).get(DATA_RECORDS) or "").strip().lower() not in (
        "",
        "0",
        "off",
        "false",
    )


def directed(environ: dict[str, str] | None = None) -> bool:
    """Whether a result whose concept gives no direction is asked of the paper (kb/pipeline/directions.py):
    yes, unless PIPELINE_DIRECTIONS is set to 0, off or false."""
    return ((os.environ if environ is None else environ).get(DIRECTIONS) or "1").strip().lower() not in (
        "0",
        "off",
        "false",
    )


def gated(environ: dict[str, str] | None = None) -> bool:
    """Whether each table and figure is asked if it holds benchmark results before its values are
    written (kb/intake/results.py): yes, unless PIPELINE_RESULTS_GATE is 0, off or false."""
    return ((os.environ if environ is None else environ).get(GATE) or "1").strip().lower() not in ("0", "off", "false")


def writer():
    return legacy.file(WRITER, "kb_intake_records")


def paper_files(work: Work) -> list[dict[str, Any]]:
    """The paper's files as the extractor lays them out: path and sha256."""
    return legacy.file("extractor/run.py", "kb_extractor_run").paper_files(work.model_dump())


def source_of(work: Work) -> str | None:
    """The source record that cites the paper: the main article's, else that of any other file of
    the work. An article fetched after its landing page was stored carries no source id of its own."""
    for role in ("article-xml", "article-pdf", "article-html"):
        for f in work.files:
            if f.role == role and f.source_ids:
                return sorted(f.source_ids)[0]
    others = sorted(s for f in work.files for s in f.source_ids or [])
    return others[0] if others else None


URLS = {
    "doi": "https://doi.org/{}",
    "arxiv": "https://arxiv.org/abs/{}",
    "pmc": "https://pmc.ncbi.nlm.nih.gov/articles/{}/",
    "acl": "https://aclanthology.org/{}/",
    "pmlr": "https://proceedings.mlr.press/{}.html",
}


def new_source(work: Work) -> dict[str, Any]:
    """A source record for a paper the store has never cited, so its results have a source to name.
    It says what the archive knows (the title, the address its id gives, the article file's hash)
    and is needs_review like every record of the batch."""
    scheme, _, rest = work.work_id.partition(":")
    article = next(
        (f for role in ("article-xml", "article-pdf", "article-html") for f in work.files if f.role == role), None
    )
    known = {
        **({"url": URLS[scheme].format(rest)} if scheme in URLS else {}),
        **({"doi": rest} if scheme == "doi" else {}),
        **({"artifact_sha256": article.sha256} if article else {}),
    }
    missing = [k for k in ("url", "version", "retrieved_at", "publication_status") if k not in known]
    return {
        "id": f"intake-{hashlib.sha256(work.work_id.encode()).hexdigest()[:12]}-source",
        "kind": "source",
        "name": (work.title or work.work_id)[:500],
        "description": f"{work.title or work.work_id}, as held in the archive under {work.work_id}."[:1000],
        "status": "needs_review",
        "facets": {},
        "source_ids": [],
        "links": [],
        "attributes": {
            **known,
            "source_locator": work.work_id,
            "promoted_by": "kb/pipeline/stages/records.py from the archive's work metadata",
            "missing_metadata": {k: {"reason": "unextracted"} for k in missing},
        },
    }


SURE_PLACE = 2  # as in the link stage: a record named by a whole label or by the start of one


def matcher_from(links: BaseModel | None, ranked: Any, candidates: Any = None) -> Any:
    """The matcher the writer calls for each value: `ranked`, with the system the link stage chose
    for that value when the link stage ran a matcher of its own. The writer's value carries labels
    the link stage did not see (what the reading says of the table), so `ranked` may find a
    benchmark or a dataset there that the link stage did not. With `candidates`
    (link_match.candidates), such a find stands only where a whole label or the start of one
    names it; a word inside a label, the locator or the title does not overrule the link stage."""
    if not isinstance(links, Links) or links.matcher == "ranked":
        return ranked
    chosen = {d.pred_id: d for d in links.decisions}

    def matcher(mention: dict[str, Any], cat: Any) -> dict[str, Any]:
        found = ranked(mention, cat)
        if mention["id"] not in chosen:
            return found
        decision = chosen[mention["id"]]
        # `system_name` is what the paper calls a system with no record: the writer names the new one by it
        named = (
            {"system_name": decision.named, "system_quote": decision.quote or ""}
            if decision.named and not decision.system
            else {}
        )
        for slot in ("benchmark", "dataset") if candidates else ():
            decided = getattr(decision, slot, None)
            if found.get(slot) and found[slot] != decided:
                place = next(
                    (rank[0] for rank, entity, _ in candidates(mention, cat, slot) if entity == found[slot]), 0
                )
                if place < SURE_PLACE:
                    found = {**found, slot: decided}
        return {**found, "system": decision.system, **named}

    return matcher


def place_of(record: Any) -> tuple[str, str] | None:
    """The table or figure a value was read from; None for a result stated in the text."""
    extra = record.model_extra or {}
    name = record.table_ref or extra.get("figure_id") or extra.get("caption") or extra.get("context") or ""
    return None if record.kind == "text" else (record.file or "", " ".join(str(name).split())[:200])


def alone(
    extraction: Extraction, links: BaseModel | None, cast: Cast, called: dict[str, str] | None = None
) -> tuple[Extraction, BaseModel | None]:
    """The paper's one own system, given to the tables and figures whose subjects are not systems.

    A paper that introduces one system and prints a figure of its sensitivity by cohort names the
    system nowhere in the figure: the rows are cohorts, the columns measures. Where the cast lists
    exactly one own system that is no variant of another, a table or figure is that system's when
    no value of it names any other (none holds a cast member, none has a name the link stage read,
    none is linked to another record) and something says what its subjects are: a label of it is
    one the cast refused as a system ("Training": a cohort), or the link stage put a value of it
    under the system's record by what the paper says. Such a value is written under the system, not
    as a configuration of it called "Training". The system's record is the one such values, or the
    values that name the system, were linked to, and only when the store calls it as the paper calls
    the system (`called`: record id to name); else the values are a new system of that name.
    A table of rows nobody named (bars of a figure with no legend, or refused only as "bar 1" to
    "bar 6") is left alone: the paper may compare several systems there.
    So is a table in which some row names a system."""
    own = [m for m in cast.members if m.own and not m.variant_of.strip()]
    if not isinstance(links, Links) or len(own) != 1:
        return extraction, links
    lead = own[0].name
    names = casting.Names(cast.members)
    decided = {d.pred_id: d for d in links.decisions}
    refused = refused_by(cast)

    def refused_label(record: Any) -> bool:
        """A label of the value, or the subject its reading took, is one the cast refused as a system."""
        return any(casting.squash(str(x)) in refused for x in [record.system or "", *record.labels] if x)

    def unnamed(record: Any) -> bool:
        """No label of the value holds a system of the cast, or its subject is no system."""
        return bool(((record.model_extra or {}).get("cast") or {}).get("outside")) or refused_label(record)

    def same_name(record_id: str) -> bool:
        stored, said = casting.squash((called or {}).get(record_id, "")), casting.squash(lead)
        return bool(stored) and (stored in said or said in stored)

    # the record the paper's values of this system were linked to: under its name or under a refused
    # label, and called in the store as the paper calls the system
    linked = {
        decided[r.pred_id].system
        for r in extraction.records
        if r.pred_id in decided
        and decided[r.pred_id].system
        and (lead in [names.held(str(x)) for x in r.labels] or refused_label(r))
    }
    agreeing = sorted(x for x in linked if same_name(x))
    record_id = agreeing[0] if len(agreeing) == 1 else None

    def nameless(record: Any) -> bool:
        d = decided.get(record.pred_id)
        if d is None or not unnamed(record) or named_in(d, refused):
            return False
        return not d.system or d.system == record_id

    # A refused label that differs from another label of its table or figure only in a number ("bar 1"
    # beside "bar 2" to "bar 6") counts places, not conditions: each may stand for a system the figure
    # does not name, and a table or figure that has one is left alone.
    def said_by(record: Any) -> set[str]:
        return {casting.squash(str(x)) for x in [record.system or "", *record.labels] if x}

    numbered: dict[tuple[tuple[str, str] | None, str], set[str]] = {}
    for record in extraction.records:
        for label in said_by(record):
            if label != (stem := label.rstrip("0123456789")):
                numbered.setdefault((place_of(record), stem), set()).add(label)

    def counted(record: Any) -> bool:
        place = place_of(record)
        return any(len(numbered.get((place, x.rstrip("0123456789")), ())) > 1 for x in said_by(record) & refused)

    def told(record: Any) -> bool:
        return bool(said_by(record) & refused) or bool(record_id and decided[record.pred_id].system == record_id)

    # a place is taken when every value is nameless, none is counted, and one says what the subjects are
    places: dict[tuple[str, str], list[bool]] = {}
    for record in extraction.records:
        if (place := place_of(record)) is not None:
            was = places.get(place, [True, False])
            free = was[0] and nameless(record) and not counted(record)
            places[place] = [free, was[1] or told(record)]
    taken = {r.pred_id for r in extraction.records if all(places.get(place_of(r) or ("", ""), [False]))}
    if not taken:
        return extraction, links
    why = "the table or figure names no system and its subjects are none; the paper's one own system"
    records = [
        r.model_copy(update={"system": lead, "labels": [lead, *r.labels], "cast": {"member": lead, "alone": True}})
        if r.pred_id in taken
        else r
        for r in extraction.records
    ]
    decisions = [
        d.model_copy(update={"system": record_id, "named": None if record_id else lead, "why": why})
        if d.pred_id in taken
        else d
        for d in links.decisions
    ]
    return extraction.model_copy(update={"records": records}), links.model_copy(update={"decisions": decisions})


def refused_by(cast: Cast | None) -> frozenset[str]:
    """The labels the cast's sessions took off the list of systems, each with a reason ("Training":
    a cohort, not a system), as compared with a name."""
    return frozenset(casting.squash(label) for label in (cast.not_systems if cast else {}))


def named_in(decision: Any, refused: frozenset[str]) -> bool:
    """Whether the link stage read a name for a value in the paper. A name that is a label the cast
    refused is no name: one question about one label read it as a system, and the session that
    listed the paper's systems, with the whole paper open, said what it is instead."""
    name = (decision.named or "").strip()
    return bool(name) and casting.squash(name) not in refused


def unlisted(
    extraction: Extraction, links: BaseModel | None, cast: Cast | None = None
) -> tuple[Extraction, list[dict[str, Any]]]:
    """The extraction without the values that would start a new system on a label nobody took for one.

    A value the cast marks `outside` has no label that names a system the paper evaluates. Where the
    link stage also found no record for it and read no name for it in the paper, the only thing left
    to write is a new system called by a label of the table ("Ranking", "current models", a setting):
    it is left out, and its fate says so. A value with a record or a read name is kept, whatever the
    cast says: the list misses systems, and a link or a name is evidence of its own."""
    if not isinstance(links, Links):
        return extraction, []
    refused = refused_by(cast)
    found = {d.pred_id: bool(d.system or named_in(d, refused)) for d in links.decisions}
    out = [
        r
        for r in extraction.records
        if ((r.model_extra or {}).get("cast") or {}).get("outside") and found.get(r.pred_id) is False
    ]
    if not out:
        return extraction, []
    gone = {r.pred_id for r in out}
    kept = [r for r in extraction.records if r.pred_id not in gone]
    return extraction.model_copy(update={"records": kept}), [
        {"pred_id": r.pred_id, "fate": "no_system_named"} for r in out
    ]


def wrong_addresses(results: list[Any], extraction: Extraction) -> int:
    """Results that do not carry the address extract gave their value (docs/spec, rule R6)."""
    given = {r.pred_id: r.printed_at.model_dump() if r.printed_at else None for r in extraction.records}
    return sum(
        (r.attributes.get("locator") or {}).get("address") != given.get(r.attributes.get("extraction_id"))
        for r in results
    )


class RecordsStage(Stage):
    name = "records"
    folder = "records"
    output = RecordBatch

    @property
    def needs(self) -> tuple[str, ...]:  # type: ignore[override]
        # the structured tables give a split table's later blocks their headings (kb/pipeline/headings.py),
        # and the store toolset hands the agent the same document
        return ("extract", "link", "structure", "read", "cast")

    def ready(self) -> str | None:
        return None if legacy.exists(WRITER) else "the record writer kb/intake/records.py is not merged yet (PR 688)"

    def settings(self) -> dict[str, Any]:
        # The metric agent's answers are stored apart from the one-call step's; unset, nothing changes.
        agent = step.chosen()
        models_on = records_models_on()
        rm = records_model()
        mm = (os.environ.get("PIPELINE_METRIC_MODEL") or "").strip() or None
        gate = {**({} if gated() else {"results_gate": "off"}), **reader(), **cast_setting()}
        gate = {**gate, **({"data_records": "on"} if data_named() else {})}
        gate = {**gate, **({"directions": "on"} if directed() else {})}
        if not models_on:
            gate["records_models"] = "off"
        if rm:
            gate["records_model"] = rm
        if mm:
            gate["metric_model"] = mm
        if not agent:
            return {**gate, **self.model_route()}
        store = {"metric_toolset": "store"} if step.toolset() == "store" else {}
        # The paper's code is read live from GitHub by the links the work's metadata and text give.
        code = {"metric_repositories": "github"} if step.repositories() else {}
        return {"metric_agent": ":".join(agent), **store, **code, **gate, **self.model_route()}

    def code_files(self) -> list[Path]:
        if not legacy.exists(WRITER):
            return []
        return [
            Path(__file__),
            Path(headings.__file__),
            Path(arrows.__file__),
            # how a table reading is applied, and which of its categories are written
            *([Path(readings.__file__), Path(blocks.__file__)] if reader() else []),
            # how a value is held against the paper's cast
            *([Path(casting.__file__)] if cast_setting() else []),
            *([Path(data_records.__file__), legacy.KB / compare_stage.CHECK] if data_named() else []),
            *([Path(directions.__file__), directions.PROMPT] if directed() else []),
            legacy.KB / WRITER,
            *SYSTEMS,
            *RESULTS,
            # the metric step's labels and vocabulary listing: a change there changes what is asked
            *([*step.CODE, legacy.KB / "linking/link_metric.py"] if step.chosen() else []),
        ]

    def of_work(self, work: Work) -> Any:
        # the entity records are read from the store, not from a stage, so they are part of the key (rule P2)
        return {"source": source_of(work), "entities": legacy.entities()}

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> RecordBatch:
        extraction = inputs["extract"]
        assert isinstance(extraction, Extraction)
        source_id = source_of(work)
        made = None
        if not source_id:
            # a paper the store has not seen: the batch brings its own source record
            made = new_source(work)
            source_id = made["id"]
        structured = inputs.get("structure")
        cat = ctx.settings.get("catalogue", catalogue)()
        not_results: list[dict[str, Any]] = []
        unnamed: list[dict[str, Any]] = []
        if isinstance(structured, Structured):
            placed = getattr(extraction, "files", None) or ctx.settings.get("paper_files", paper_files)(work)
            extraction = headings.headed(extraction, headings.continued(structured.document), placed)
            extraction = headings.told_apart(extraction, headings.continued(structured.document))
            extraction = arrows.tied(extraction, headings.continued(structured.document))
            extraction = headings.captioned(extraction, headings.continued(structured.document))
            reading = inputs.get("read")
            if isinstance(reading, Reading):
                # what each table's reading says of its values; the values it calls no result are left out
                extraction, not_results = readings.applied(extraction, reading, headings.continued(structured.document))
            cast = inputs.get("cast")
            if isinstance(cast, Cast):
                # the paper's systems, listed once: a read subject that names none gives way to a label that does
                extraction = casting.applied(extraction, cast)
                called = {key: str(record.get("name") or "") for key, record in cat.store.records.items()}
                extraction, alone_links = alone(extraction, inputs.get("link"), cast, called)
                inputs = {**inputs, **({"link": alone_links} if alone_links is not None else {})}
                extraction, unnamed = unlisted(extraction, inputs.get("link"), cast)
        w = ctx.settings.get("writer", writer)()
        named = None
        listed = inputs.get("cast")
        if data_named() and isinstance(listed, Cast) and listed.data:
            # the paper's own list of its data: each value's evaluation links to the record of what it names
            named = data_records.Named(
                listed.data,
                casting.measured_on(extraction, listed),
                cat,
                legacy.module("link_match").candidates,
                source_id,
                cat.store.records,
            )
        matcher = matcher_from(
            inputs.get("link"), legacy.module("link_match").MATCHERS["ranked"], legacy.module("link_match").candidates
        )
        title = made["name"] if made else (cat.store.records.get(source_id) or {}).get("name", "")
        vocab = ctx.settings.get("vocab") or w.Vocab()
        llm = legacy.module("llm")
        make = ctx.settings.get(
            "session",
            lambda cap: llm.Session(
                ctx.settings.get("cache", legacy.KB / "experiments/.cache"), cap, fallback=llm.FALLBACK
            ),
        )
        # with the agent, the writer's own calls are a few one-line questions; the agent's go through `take`
        session = make(ctx.budget.allow(WRITER_USD) if step.chosen() else ctx.budget.left)
        models_on = records_models_on()
        rm = records_model()
        judge = ctx.settings.get("systems")
        if judge is None and models_on:
            sys_judge = legacy.module("systems").judge
            judge = (lambda candidates, paper, sess: sys_judge(candidates, paper, sess, rm)) if rm else sys_judge
        name = ctx.settings.get("metrics")
        if name is None and models_on and legacy.exists(METRICS):
            name = legacy.module("link_metric").decide
        metrics = (lambda headings: name(headings, "model", vocab, session, {source_id: title})) if name else None
        agent = step.chosen()
        runner = None
        if agent:
            cache = ctx.settings.get("agent_cache", legacy.KB / "experiments/.cache/agent")
            runner = ctx.settings.get("agent_runner", step.runner)(*agent, cache, ctx.budget.cap_usd)
            runner.purse = ctx.budget  # its calls draw on the run's budget one by one, not on a share
            read = ctx.settings.get("read_object", lambda sha: None)
            document = (
                headings.continued(structured.document)
                if isinstance(structured, Structured) and step.toolset() == "store"
                else None
            )
            get = ctx.settings.get("github_get", step.github()) if step.repositories() else None
            tables = (
                headings.continued(structured.document)
                if isinstance(structured, Structured) and document is None
                else None
            )
            metrics = step.metrics(work, read, runner, vocab, {source_id: title}, document, get, tables)
        doc = extraction.model_dump()
        left_out: list[dict[str, Any]] = not_results
        try:
            if models_on and gated():
                gate = legacy.file("intake/results.py", "kb_intake_results")
                # a table that was read as a whole has had this question answered, block by block
                asked = [r for r in doc["records"] if not r.get("reading")]
                res_judge = ctx.settings.get("results")
                if res_judge is None:
                    res_judge = (lambda p, t, s: gate.judge(p, t, s, rm)) if rm else gate.judge
                held = res_judge(asked, title, session)
                left_out = left_out + [
                    {"pred_id": r["pred_id"], "fate": "not_a_result", "holds": held[gate.group_of(r)]}
                    for r in asked
                    if gate.group_of(r) in held
                ]
                doc["records"] = [r for r in doc["records"] if r.get("reading") or gate.group_of(r) not in held]
            out: dict[str, Any] = w.build(
                doc,
                source_id,
                title,
                cat,
                matcher,
                vocab,
                None,
                decide=legacy.module("link_match").decisions,
                reuse=ctx.settings.get("reuse_evaluations"),
                systems=(lambda candidates, paper: judge(candidates, paper, session)) if judge else None,
                metrics=metrics,
                **({"data": named.of} if named else {}),
            )
            if models_on and directed():
                # a proportion or a ratio has no direction of its own: the paper's is asked for
                ask = ctx.settings.get("directions")
                if ask is None:
                    ask = (lambda r, e, t, s: directions.asked(r, e, t, s, rm)) if rm else directions.asked
                out["records"], gained = ask(out["records"], doc["records"], title, session)
                out["counts"] = {**out["counts"], **({"direction_from_paper": gained} if gained else {})}
        except (llm.BudgetExceeded, harness.BudgetExceeded) as stop:
            raise Stop(str(stop)) from stop
        except Exception as error:
            if not out_of_credit(error):
                raise
            raise Stop(f"the API account has no credit left: {error}") from error
        finally:
            settled = getattr(runner, "settled", 0.0) if runner else 0.0
            ctx.budget.own(settled)
            ctx.budget.charge(session.spent + (runner.spent if runner else 0.0) - settled)
        mixes: list[dict[str, Any]] = []
        if named:
            # a reviewed evaluation of the store keeps one target, whatever the list says of its data
            old, pins = ctx.settings.get("current", compare_stage.current)()
            moved = ctx.settings.get("check", compare_stage.check)().compare_paper(
                work.work_id, out["records"], old=old, pins=pins
            )["moved_to"]
            out["records"], mixes = data_records.kept_whole(out["records"], moved, old.records)
            brought = data_records.used(out["records"], named.records, w.WRITER)
            out["records"] = [*out["records"], *brought]
            # only the records a written evaluation rests on are made
            copies = named.second_copies(brought)
            out["counts"] = {
                **out["counts"],
                **named.summary(),
                "data_made": len(brought),
                "data_made_named_as_stored": len(copies),
                "pinned_mixes_data": len(mixes),
            }
            # a made record the store may already hold under a longer name: for a person to join
            out["entity_requests"] = [*out["entity_requests"], *copies]
        held = {r.pred_id: (r.model_extra or {}).get("cast") for r in extraction.records}
        # a fate carries what the cast changed or refused, not the mark of a label it simply holds
        held = {k: v for k, v in held.items() if v and ("member" in v or v.get("outside"))}
        return RecordBatch(
            work_id=work.work_id,
            records=[*([made] if made else []), *out["records"]],
            entity_requests=out["entity_requests"],
            metric_requests=out["metric_requests"],
            counts={
                **out["counts"],
                "not_a_result": len(left_out),
                **({"no_system_named": len(unnamed)} if unnamed else {}),
                **(
                    {
                        "subject_from_cast": sum("member" in v for v in held.values()),
                        "outside_cast": sum(bool(v.get("outside")) for v in held.values()),
                    }
                    if held
                    else {}
                ),
            },
            pinned_mixes_data=mixes,
            # what the cast said of a value goes with its fate, for a person reading a run
            fates=[
                {**f, "cast": held[f["pred_id"]]} if f.get("pred_id") in held else f
                for f in [*left_out, *unnamed, *out.get("fates", [])]
            ],
        )

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, RecordBatch)
        extraction = inputs["extract"]
        assert isinstance(extraction, Extraction)
        ids = {r.id for r in output.records}
        cat = ctx.settings.get("catalogue", catalogue)()
        known = cat.store.records
        results = [r for r in output.records if r.kind == "result"]
        dangling = sum(
            1 for r in output.records for link in r.links if link.target_id not in ids and link.target_id not in known
        )
        orphan = sum(1 for r in results if not any(link.relation == "evaluation" for link in r.links))
        not_review = sum(r.status != "needs_review" for r in output.records)
        n_values = len(extraction.records)
        metrics: dict[str, float | int | None] = {
            "records": len(output.records),
            "results": len(results),
            "kept_share": round(len(results) / n_values, 4) if n_values else None,
            "dangling_links": dangling,
            "results_without_evaluation": orphan,
            "not_needs_review": not_review,
            "with_address": sum("address" in (r.attributes.get("locator") or {}) for r in results),
            "wrong_address": wrong_addresses(results, extraction),
            "entity_requests": len(output.entity_requests),
            "metric_requests": len(output.metric_requests),
            "system_linked": output.counts.get("system_linked"),
            # an evaluation whose data, or a whole above it, is in neither the batch nor the store
            "evaluations_without_whole": len(
                data_records.without_whole([r.model_dump() for r in output.records], known)
            ),
            **{k: output.counts[k] for k in data_records.REPORTED if k in output.counts},
        }
        problems = [
            m
            for m in (
                "dangling_links",
                "results_without_evaluation",
                "not_needs_review",
                "wrong_address",
                "evaluations_without_whole",
            )
            if metrics[m]
        ]
        return EvalResult(
            status="fail" if problems else "pass", metrics=metrics, notes=[f"{m}: {metrics[m]}" for m in problems]
        )

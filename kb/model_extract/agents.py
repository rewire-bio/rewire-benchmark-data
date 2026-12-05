"""Google ADK workflow: fixed steps per paper, papers in parallel.

Each paper is a SequentialAgent of four custom steps (prepare, extract, check, convert); the
papers run under one ParallelAgent. The model is called inside the extract step; it never
chooses steps. Heavy data (page images, sheets) stays on a per-paper job object, not in session
state.
"""
from __future__ import annotations

import asyncio
import collections
import dataclasses
import json
import time
import warnings
from pathlib import Path
from typing import Any, AsyncGenerator

from google.adk.agents import BaseAgent, ParallelAgent, SequentialAgent
from google.adk.agents.invocation_context import InvocationContext
from google.adk.events import Event
from google.adk.runners import InMemoryRunner
from google.genai import types

from common import detect_fetch_refused, read_archive_bytes  # noqa: E402

from .client import Extractor, SpendCapReached, TruncatedAnswer
from .convert import build_outputs
from .expand import expand_and_check
from .inputs import Unit, units_for_bytes
from . import prompts, twostep

warnings.filterwarnings("ignore", category=DeprecationWarning, module=r".*adk.*")
warnings.filterwarnings("ignore", message=r".*(SequentialAgent|ParallelAgent) is deprecated.*")


@dataclasses.dataclass
class PaperJob:
    paper: dict[str, Any]
    scratch: Path
    out_dir: Path
    extractor: Extractor
    # Two-step mode: the read step's extractor (the structure step uses `extractor`).
    reader: Extractor | None = None
    mode: str = "single"
    paper_text: str = ""
    two_kept: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    two_drops: collections.Counter = dataclasses.field(default_factory=collections.Counter)
    two_returned: int = 0
    units: list[Unit] = dataclasses.field(default_factory=list)
    answers: list[tuple[Unit, dict[str, Any]]] = dataclasses.field(default_factory=list)
    kept: list[dict[str, Any]] = dataclasses.field(default_factory=list)
    stats: dict[str, Any] = dataclasses.field(default_factory=lambda: {
        "calls": 0, "replayed": 0, "input_tokens": 0, "output_tokens": 0, "thought_tokens": 0,
        "model_seconds": 0.0, "returned": 0, "kept": 0, "drops": {}, "failures": [], "refused": None,
    })


def _event(agent: BaseAgent, ctx: InvocationContext, text: str) -> Event:
    return Event(author=agent.name, invocation_id=ctx.invocation_id,
                 content=types.Content(role="model", parts=[types.Part(text=text)]))


class PrepareStep(BaseAgent):
    job: Any = None

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        job: PaperJob = self.job
        p = job.paper
        raw = read_archive_bytes(p["archive_key"])
        if raw is None:
            job.stats["refused"] = "cache_missing"
        else:
            refused = detect_fetch_refused({"media_type": p.get("media_type", ""), "origin": p.get("origin", "")}, raw)
            if refused:
                job.stats["refused"] = refused
            else:
                job.units = await asyncio.to_thread(
                    units_for_bytes, raw, p["source_id"], p["archive_key"], p["source_id"], job.scratch
                )
                job.paper_text = "\n".join(
                    t for u in job.units if u.kind == "table" and (u.images or "/prose" in u.unit_id)
                    for t in u.check_texts.values()
                )
        yield _event(self, ctx, f"{p['source_id']}: {len(job.units)} units")


def _split_pages(unit: Unit) -> list[Unit]:
    pages = list(unit.check_texts)
    out = []
    for i, pg in enumerate(pages):
        head = unit.text.split("\n\n", 1)[0].split("\n")[0]
        out.append(dataclasses.replace(
            unit,
            unit_id=f"{unit.unit_id}/p{pg}",
            text=f"{head}\nPage {pg}. One image of the page follows, then its text layer. Read tables from the image; use the text layer to copy values exactly.\n\n=== Page {pg} text layer ===\n{unit.check_texts[pg]}",
            images=[unit.images[i]],
            check_texts={pg: unit.check_texts[pg]},
        ))
    return out


def _account(job: PaperJob, res: Any, role: str) -> None:
    st = job.stats
    st["calls"] += 0 if res.replayed else 1
    st["replayed"] += 1 if res.replayed else 0
    st["input_tokens"] += res.usage["input"]
    st["output_tokens"] += res.usage["output"]
    st["thought_tokens"] += res.usage["thoughts"]
    st["model_seconds"] += res.seconds
    by = st.setdefault("by_step", {})
    b = by.setdefault(role, {"calls": 0, "input": 0, "output": 0, "thoughts": 0, "cached": 0})
    b["calls"] += 1
    for k in ("input", "output", "thoughts", "cached"):
        b[k] += res.usage.get(k, 0)
    st.setdefault("answer_keys", []).append(res.key)


class ExtractStep(BaseAgent):
    job: Any = None

    async def _guarded(self, coro_fn, unit: Unit, what: str):
        job: PaperJob = self.job
        try:
            return await coro_fn()
        except SpendCapReached as exc:
            job.stats["failures"].append(f"spend_cap: {exc}")
        except TruncatedAnswer as exc:
            job.stats["failures"].append(f"{what}: {exc}")
        except Exception as exc:
            job.stats["failures"].append(f"{what} {unit.unit_id}: {type(exc).__name__}: {str(exc)[:300]}")
        return None

    async def _two(self, unit: Unit) -> None:
        """Read then structure, for PDF page groups and markup tables; one flat call for text."""
        job: PaperJob = self.job
        sid = job.paper["source_id"]
        if unit.kind == "grid":
            res = await self._guarded(lambda: job.extractor.call("grid", unit.text, [], f"{sid}:{unit.unit_id}:grid",
                                                                 system=prompts.GRID_SYSTEM_PROMPT_V2, schema=prompts.GRID_SCHEMA), unit, "grid")
            if res is not None:
                _account(job, res, "grid")
                job.answers.append((unit, res.answer))
            return
        st = job.stats
        if "/prose" in unit.unit_id or unit.images:
            text_only = unit.text if "/prose" in unit.unit_id else "\n\n".join(f"=== Page {p} ===\n{t}" for p, t in unit.check_texts.items())
            res = await self._guarded(lambda: job.extractor.call("text", f"File: {unit.file}\n\n{text_only}", [], f"{sid}:{unit.unit_id}:text",
                                                                 system=twostep.TEXT_SYSTEM_PROMPT, schema=twostep.TEXT_SCHEMA), unit, "text")
            if res is not None:
                _account(job, res, "text")
                recs = twostep.expand_text(unit, res.answer)
                job.two_returned += len(recs)
                job.two_kept += twostep.check_records(unit, recs, job.two_drops)
            if "/prose" in unit.unit_id:
                return
        reader = job.reader or job.extractor
        res = await self._guarded(lambda: reader.call("read", unit.text, unit.images, f"{sid}:{unit.unit_id}:read",
                                                      system=twostep.READ_SYSTEM_PROMPT, schema=twostep.READ_SCHEMA), unit, "read")
        if res is None:
            return
        _account(job, res, "read")
        tables = [t for t in res.answer.get("tables") or [] if any(not b.get("section") for b in t.get("body") or [])]
        st["tables_transcribed"] = st.get("tables_transcribed", 0) + len(tables)

        async def structure_chunk(t_i: int, tbl: dict[str, Any], rows: list[int], k: int) -> list[dict[str, Any]]:
            cites = twostep.citing_sentences(str(tbl.get("label") or ""), job.paper_text)
            text = (f"File: {unit.file}\nPage: {tbl.get('page')}\n\n{twostep.render_transcript(tbl, rows)}\n\n"
                    f"Sentences citing this table:\n" + ("\n".join(f"- {c}" for c in cites) or "(none found)"))
            r2 = await self._guarded(lambda: job.extractor.call("structure", text, [], f"{sid}:{unit.unit_id}:t{t_i}:c{k}:structure",
                                                                system=twostep.STRUCT_SYSTEM_PROMPT, schema=twostep.STRUCT_SCHEMA), unit, "structure")
            if r2 is None:
                return []
            _account(job, r2, "structure")
            recs = twostep.expand_structured(unit, tbl, t_i, r2.answer, job.two_drops, rows=set(rows))
            job.two_returned += len(recs)
            return twostep.check_records(unit, recs, job.two_drops)

        async def structure(t_i: int, tbl: dict[str, Any]) -> None:
            parts = await asyncio.gather(*(structure_chunk(t_i, tbl, rows, k) for k, rows in enumerate(twostep.row_chunks(tbl))))
            kept = [x for p in parts for x in p]
            job.two_kept += kept
            if not kept:
                st["tables_without_results"] = st.get("tables_without_results", 0) + 1

        await asyncio.gather(*(structure(i, t) for i, t in enumerate(tables)))

    async def _one(self, unit: Unit) -> None:
        job: PaperJob = self.job
        try:
            res = await job.extractor.call(unit.kind, unit.text, unit.images, f"{job.paper['source_id']}:{unit.unit_id}")
        except TruncatedAnswer as exc:
            if unit.images and len(unit.check_texts) > 1:
                await asyncio.gather(*(self._one(u) for u in _split_pages(unit)))
            else:
                job.stats["failures"].append(str(exc))
            return
        except SpendCapReached as exc:
            job.stats["failures"].append(f"spend_cap: {exc}")
            return
        except Exception as exc:  # recorded, the paper continues with its other units
            job.stats["failures"].append(f"{unit.unit_id}: {type(exc).__name__}: {str(exc)[:300]}")
            return
        _account(job, res, "grid" if unit.kind == "grid" else "single")
        job.answers.append((unit, res.answer))

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        job: PaperJob = self.job
        step = self._two if job.mode == "two" else self._one
        await asyncio.gather(*(step(u) for u in job.units))
        yield _event(self, ctx, f"{job.paper['source_id']}: {len(job.answers)} answers")


class CheckStep(BaseAgent):
    job: Any = None

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        job: PaperJob = self.job
        drops: collections.Counter[str] = collections.Counter()
        returned = 0
        for unit, answer in sorted(job.answers, key=lambda ua: ua[0].unit_id):
            kept, d, n = expand_and_check(unit, answer)
            job.kept += kept
            drops.update(d)
            returned += n
        job.kept += job.two_kept
        drops.update(job.two_drops)
        returned += job.two_returned + sum(v for k, v in job.two_drops.items() if k in ("malformed_cell", "index_out_of_range", "value_not_at_transcript_cell"))
        job.stats.update(returned=returned, kept=len(job.kept), drops=dict(drops))
        yield _event(self, ctx, f"{job.paper['source_id']}: kept {len(job.kept)} of {returned}")


class ConvertStep(BaseAgent):
    job: Any = None

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        job: PaperJob = self.job
        out = build_outputs(job.paper["source_id"], job.kept)
        job.stats["candidates"] = len(out["candidates"])
        job.stats["promoted"] = sum(len(t["kept_cells"]) for t in out["promote_json"]["tables"])
        doc = {"paper": job.paper, "stats": job.stats, "results": job.kept, **out}
        path = job.out_dir / "papers" / f"{job.paper['source_id']}.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(doc, ensure_ascii=False))
        yield _event(self, ctx, f"{job.paper['source_id']}: {job.stats['promoted']} promoted")


async def run_papers(papers: list[dict[str, Any]], extractor: Extractor, scratch: Path, out_dir: Path,
                     mode: str = "single", reader: Extractor | None = None) -> list[PaperJob]:
    jobs = [PaperJob(paper=p, scratch=scratch, out_dir=out_dir, extractor=extractor, mode=mode, reader=reader) for p in papers]
    seqs = [
        SequentialAgent(
            name=f"paper_{i}",
            sub_agents=[
                PrepareStep(name=f"paper_{i}_prepare", job=job),
                ExtractStep(name=f"paper_{i}_extract", job=job),
                CheckStep(name=f"paper_{i}_check", job=job),
                ConvertStep(name=f"paper_{i}_convert", job=job),
            ],
        )
        for i, job in enumerate(jobs)
    ]
    root = ParallelAgent(name="papers", sub_agents=seqs)
    runner = InMemoryRunner(agent=root, app_name="model_extract")
    session = await runner.session_service.create_session(app_name="model_extract", user_id="bench")
    msg = types.Content(role="user", parts=[types.Part(text="extract")])
    t0 = time.perf_counter()
    async for ev in runner.run_async(user_id="bench", session_id=session.id, new_message=msg):
        if ev.content and ev.content.parts and ev.content.parts[0].text:
            print(f"[{time.perf_counter() - t0:7.1f}s] {ev.content.parts[0].text}", flush=True)
    return jobs

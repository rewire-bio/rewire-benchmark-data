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

warnings.filterwarnings("ignore", category=DeprecationWarning, module=r".*adk.*")
warnings.filterwarnings("ignore", message=r".*(SequentialAgent|ParallelAgent) is deprecated.*")


@dataclasses.dataclass
class PaperJob:
    paper: dict[str, Any]
    scratch: Path
    out_dir: Path
    extractor: Extractor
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


class ExtractStep(BaseAgent):
    job: Any = None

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
        st = job.stats
        st["calls"] += 0 if res.replayed else 1
        st["replayed"] += 1 if res.replayed else 0
        st["input_tokens"] += res.usage["input"]
        st["output_tokens"] += res.usage["output"]
        st["thought_tokens"] += res.usage["thoughts"]
        st["model_seconds"] += res.seconds
        st.setdefault("answer_keys", []).append(res.key)
        job.answers.append((unit, res.answer))

    async def _run_async_impl(self, ctx: InvocationContext) -> AsyncGenerator[Event, None]:
        job: PaperJob = self.job
        await asyncio.gather(*(self._one(u) for u in job.units))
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


async def run_papers(papers: list[dict[str, Any]], extractor: Extractor, scratch: Path, out_dir: Path) -> list[PaperJob]:
    jobs = [PaperJob(paper=p, scratch=scratch, out_dir=out_dir, extractor=extractor) for p in papers]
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

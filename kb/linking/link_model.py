"""Model step of the matcher: the no-model matcher proposes, a pinned model picks.

For each paper, mentions that share the same candidates found in the same labels are one question.
The model sees the paper's title, up to three of those mentions as printed, and each candidate's
name, kind and description, and answers with one candidate or "new". A mention with no candidate
is new without a call. A mention that carries its table's caption (an extraction does, the
benchmark's store items do not) shows it, and the systems the caption names are offered too. The benchmark and dataset come from the no-model matcher.

Calls go through kb/experiments/llm.py: pinned model id, answers cached by content, a hard cap.
"""
from __future__ import annotations

import os
import sys
import time
from collections import Counter, defaultdict
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "experiments"))
import llm  # noqa: E402
from link_catalogue import Catalogue  # noqa: E402
from link_match import candidates, loose, paper_pool, ranked  # noqa: E402

MODEL = "claude-opus-5-5"
EFFORT = "medium"
MAX_TOKENS = 6000
MAX_CANDIDATES = 6
QUESTIONS_PER_CALL = 30
WHY = {0: "named in the file locator", -2: "abbreviation of a label word", -3: "label spelled nearly like its name, or a label word without its version number",
       -4: "named in the paper's title"}
POOLED = "named in other rows of this paper"
CAPTIONED = "named in the table's caption"
CAPTION_CHARS, CAPTION_CANDIDATES = 400, 4
CAPTION_NOTE = ("A question may show the caption of the result's table. A label can be a short form of a system the "
                "caption or another row names in full (\"HS\" under a caption on DRAGEN HS); pick that system when the "
                "caption makes it plain, and \"new\" when it does not.")
PROMPT = (HERE / "prompts/pick_system.md")
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["answers"],
    "properties": {"answers": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["question", "choice"],
        "properties": {"question": {"type": "integer"}, "choice": {"type": "string"}}}}},
}


def shown(item: dict) -> str:
    return " | ".join(item["labels"]) if item["labels"] else item["locator"]


def offered(items: list[dict], catalogue: Catalogue) -> dict[str, list[tuple[str, str, str]]]:
    """For each item of one paper, the candidates shown to the model: (entity, how found, where)."""
    pool = paper_pool(items, catalogue, "system")
    out = {}
    for item in items:
        found = candidates(item, catalogue, "system")[:MAX_CANDIDATES]
        found += [c for c in loose(item, catalogue, "system") if c[1] not in {e for _, e, _ in found}]
        rows = [(entity, WHY.get(rank[0], "named in the labels"), text) for rank, entity, text in found]
        if rows or item["labels"]:  # a bare address gives the model nothing to judge the paper's systems by
            rows += [(entity, POOLED, "") for entity in pool if entity not in {e for e, _, _ in rows}]
        rows += [(entity, CAPTIONED, "") for entity in in_caption(item, catalogue) if entity not in {e for e, _, _ in rows}]
        out[item["id"]] = rows
    return out


def in_caption(item: dict, catalogue: Catalogue) -> list[str]:
    """Systems the caption of the item's table names, for extractions that carry one."""
    caption = (item.get("caption") or "").strip()
    if not caption:
        return []
    as_label = {**item, "labels": [caption[:CAPTION_CHARS]], "locator": ""}
    found = candidates(as_label, catalogue, "system") + loose(as_label, catalogue, "system", limit=CAPTION_CANDIDATES)
    return list(dict.fromkeys(entity for _, entity, _ in found))[:CAPTION_CANDIDATES]


def questions(items: list[dict], catalogue: Catalogue) -> tuple[list[dict], dict[str, int | None]]:
    """The questions for one paper, and for each item the question that answers it (None: no candidate)."""
    asked: dict[tuple, dict] = {}
    of_item: dict[str, int | None] = {}
    shown_to = offered(items, catalogue)
    for item in items:
        found = shown_to[item["id"]]
        if not found:
            of_item[item["id"]] = None
            continue
        key = tuple(sorted((entity, text) for entity, _, text in found))
        if all(why in (POOLED, CAPTIONED) for _, why, _ in found):  # nothing of its own matched: its labels are the question
            key += (shown(item),)
        caption = (item.get("caption") or "").strip()[:CAPTION_CHARS]
        if caption:
            key += (caption,)
        q = asked.setdefault(key, {"number": len(asked) + 1, "candidates": [e for e, _, _ in found],
                                    "why": [why for _, why, _ in found], "examples": [], "caption": caption})
        if len(q["examples"]) < 3 and shown(item) not in q["examples"]:
            q["examples"].append(shown(item))
        of_item[item["id"]] = q["number"]
    return list(asked.values()), of_item


def render(title: str, batch: list[dict], records: dict) -> str:
    lines = [f"Paper: {title}", ""]
    if any(q.get("caption") for q in batch):
        lines[1:1] = [CAPTION_NOTE]
    for q in batch:
        lines.append(f"Question {q['number']}")
        lines += [f"  result located by: {e}" for e in q["examples"]]
        if q.get("caption"):
            lines.append(f"  table caption: {q['caption']}")
        for n, entity in enumerate(q["candidates"], 1):
            rec = records[entity]
            lines.append(f"  c{n} [{q['why'][n - 1]}]: {rec['name']} ({rec['kind']}). {(rec.get('description') or '')[:220]}")
        lines.append("")
    return "\n".join(lines)


def ask_patiently(session: llm.Session, system: str, content: list[dict], waits: int = 40, pause: float = 30.0,
                  sleep=time.sleep, schema: dict | None = None, max_tokens: int = MAX_TOKENS, model: str = MODEL) -> dict:
    """One call, waiting when the key is busy. Other workflows share the key, and the API refuses a
    call with a rate-limit error while they hold its connections. A refused call costs nothing."""
    for attempt in range(waits + 1):
        try:
            return session.ask(model, system, content, schema or SCHEMA, 0, effort=EFFORT, max_tokens=max_tokens)
        except Exception as error:  # the SDK's RateLimitError, named here so tests need no SDK
            if type(error).__name__ != "RateLimitError" or attempt == waits:
                raise
            sleep(pause)
    raise AssertionError("unreachable")


def voters() -> list[str]:
    """The models asked each question: PIPELINE_LINK_VOTERS (comma-separated model ids), else MODEL
    alone. With more than one, the answer most of them give wins (a tie goes to the first listed)."""
    named = [m.strip() for m in os.environ.get("PIPELINE_LINK_VOTERS", "").split(",") if m.strip()]
    return named or [MODEL]


def vote(answers: list[str | None]) -> str | None:
    """The commonest answer, "new" (None) counting as one; a tie goes to the earliest voter's."""
    counts = Counter(answers)
    best = max(counts.values())
    return next(a for a in answers if counts[a] == best)


def match_paper(items: list[dict], catalogue: Catalogue, records: dict, session: llm.Session,
                models: list[str] | None = None) -> dict[str, dict]:
    asked, of_item = questions(items, catalogue)
    picked: dict[int, str | None] = {}
    system = PROMPT.read_text()
    models = models or voters()
    for start in range(0, len(asked), QUESTIONS_PER_CALL):
        batch = asked[start:start + QUESTIONS_PER_CALL]
        content = [{"type": "text", "text": render(items[0]["paper_title"], batch, records)}]
        by_number = {q["number"]: q for q in batch}
        ballots: dict[int, list[str | None]] = defaultdict(list)
        for model in models:
            answer = ask_patiently(session, system, content, model=model)
            given: dict[int, str | None] = {}
            for a in (answer["data"] or {}).get("answers", []):
                q = by_number.get(a["question"])
                choice = a["choice"].strip().lower()
                if q and choice.startswith("c") and choice[1:].isdigit() and 1 <= int(choice[1:]) <= len(q["candidates"]):
                    given[q["number"]] = q["candidates"][int(choice[1:]) - 1]
                elif q:
                    given[q["number"]] = None
            for number, choice in given.items():
                ballots[number].append(choice)
        for number, answers in ballots.items():
            picked[number] = vote(answers)
    out = {}
    for item in items:
        base = ranked(item, catalogue)
        number = of_item[item["id"]]
        # A question the model did not answer (failed call, cut off) falls back to "new": no link is made.
        out[item["id"]] = {**base, "system": picked.get(number) if number else None}
    return out


def match_all(items: list[dict], catalogue: Catalogue, records: dict, session: llm.Session) -> dict[str, dict]:
    """Answers paper by paper. At the spend cap it stops and returns the papers it finished."""
    by_paper: dict[str, list[dict]] = defaultdict(list)
    for item in items:
        by_paper[item["paper"]].append(item)
    out: dict[str, dict] = {}
    for paper in sorted(by_paper):
        try:
            out.update(match_paper(by_paper[paper], catalogue, records, session))
        except llm.BudgetExceeded as stop:  # the papers answered so far are still a fair sample: the order is by id
            print(f"stopped at the spend cap after {len({i['paper'] for i in items if i['id'] in out})} of {len(by_paper)} papers: {stop}")
            break
    return out

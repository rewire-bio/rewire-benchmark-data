"""The metric step as an agent: which labels of a paper name a metric, read with the paper at hand.

The fixed-prompt step (kb/linking/link_metric.py, matcher `model`) reads a paper's labels, captions
and title in one call. Its misses are mostly short forms the paper defines in its own text ("EF",
"EP-B"), which it never sees. This agent gets the same prompt and vocabulary, plus tools:

- `search_paper(text)`: passages of the paper's full text that contain a phrase
- `find_concepts(query)`: vocabulary concepts whose names contain the query's words
- `submit(answers)`: the answer, by label number and concept number (or "none")

Headings then take the metric of their nearest named label, as the fixed step does, and the writer's
rules decide where the agent named none. `decide` has the interface of link_metric.decide.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from kb.pipeline import legacy
from kb.pipeline.agent.harness import BudgetExceeded, Runner, Task, graph_version
from kb.pipeline.agent.paper import READING_NOTE, VIEW_NOTE, Paper, Vision, reading_tools
from kb.pipeline.agent.tools import CALL_COST, RESULT_CHARS, TOKEN_SCALE, Transcript, tokens, workspace_tools
from kb.pipeline.agent.workspace import Workspace

ARTICLE_SUFFIX = {"article-xml": ".xml", "article-html": ".html", "article-pdf": ".pdf"}
PASSAGE = 500  # characters shown around each hit
MAX_HITS = 8
MAX_CONCEPTS = 15

AGENT_NOTE = """
You can read the paper. Before you answer a short form, a symbol or a heading that is not plainly a
metric name, search the paper's text for it (search_paper) and read how the paper defines it. Search
for the short form itself and, where it helps, for words of its expansion. You have a limited number
of turns: make several searches in one turn (call search_paper for each phrase at once), and do not
search for labels that plainly name a metric or plainly do not. find_concepts searches the
vocabulary by name. When you have decided, call submit with every label that names a metric (you may
call submit more than once; a later answer for a label replaces an earlier one). A label you leave
out is read as not a metric. Answer with concept numbers, for example "k12", or "none" where the
label names a metric that no concept fits. Submit the labels you are sure of early, then search for
the rest and submit those. Do not stop before you have called submit.
"""


NUDGE = (
    "You have not recorded any answer: only the submit tool records one. Call submit now with every "
    "label that names a metric and its concept number (k12) or none, from what you have read."
)


WORKSPACE_NOTE = """
You work inside this paper's workspace: its sections, tables (as grids with footnotes), PDF pages,
supplementary data files and the code of the repositories it links, each with a locator. Work in
this order:
1. Find where the labels come from: call find with a few of the labels and words of the caption, then
   open the table or data file. contents lists everything in the workspace.
2. For each label that names a metric, settle which concept it is from what the paper prints: the
   table's caption and footnotes, the header cells, the methods section, or the code that computes it.
   Use rows on large data files.
3. Call record with the label number, the concept number (k12), the locator you opened and the exact
   words printed there that settle it (a footnote, a sentence, a header cell, a line of code). An
   answer whose words are not printed at that locator is refused: open the right place and record
   again. Answer "none" (no locator needed) for a label that names a metric no concept fits.{none}
Leave out labels that name a method, dataset, subset or setting. Make independent tool calls in the
same turn. Record the labels you are sure of early, and do not stop before you have recorded them.
When a tool says the context is full, call record at once: nothing else works after that.
"""
NONE_NOTE = """
   Before "none", call find_concepts for the label by its words and by what it means (a "median (eV)"
   column of errors is a median absolute error); record refuses "none" until you have."""
TWEAKS = ("page-tables", "none-check", "quote-moves", "candidates", "context-labels", "near-labels", "nearest-first")
NEAR_LABELS = 2  # with the near-labels tweak, only each heading's two labels nearest its value are asked
# Always on since 22 Dec: 39 wins, 0 losses on the gold set (rounds.md).
GENERIC_NOTE = """
Generic concepts: a label that gives a share or percentage of items (for example "Ess. (%)",
"Shortfall (%)", "% of genes") and no more specific concept fits is "proportion"; a number of
items is "count". Answer those concepts rather than "none" or leaving the label out.
A more specific concept fits more often than the label shows. The share of the items there are to find
that a method found (the fraction of all hits, positives or relevant items it recovered) is "recall";
the share of the items a method picked that are right is "precision". Read how the paper or its code
computes the value before answering "proportion": when the text gives only a name ("fraction of
hits"), find its definition, in the methods or in a code file, and cite that.
A metric taken at an operating point or under a condition (accuracy at 95% specificity as
"test_acc_95spe", F1 at a threshold, a score on a split or over the top k) is the concept of that
exact variant when the vocabulary has one, and otherwise its base metric: accuracy, F1 score. The
condition is recorded elsewhere. Answer "none" only when no base metric fits either.
"""
CONTEXT_NOTE = """
Some labels give only a subset, split, category or statistic (for example "Missense", "split 1",
"mean"), and the metric of their values is printed elsewhere: in the caption, an axis title, a column
group or the methods. For such a label, open the table or figure, and if every value under it is in
one metric, record that metric, quoting where it is printed. If its values are in different metrics,
leave it out.
"""
# Shown only to a session whose items are all questions about what a table's numbers measure
# (`whole`, `under`). Without it the agent held such an item to the rule for labels, answered "it is
# a description of a table, not the name of a metric" and opened nothing.
MEASURED_NOTE = """
Every item below is a question, not a label: what do those numbers measure? The rule to leave out
labels that name a method, dataset, subset or setting does not apply to these items. The table's
own headings name data, tasks, benchmarks or settings, and the paper says elsewhere which metric it
reports there: in the caption or a footnote, in a sentence of the text ("we report accuracy on
..."), in a table that lists each dataset or task with its metric, or in the code. For each item:
open the table, then search the text for the words of its headings and for words such as "metric",
"report", "measure" and "evaluate", and follow a pointer to another table. Record the metric with
the place and the exact words that state it. Leave an item out when the paper nowhere says what
those numbers measure, or when the numbers the item covers are in different metrics.
"""
CANDIDATES = 5  # vocabulary concepts shown under each label with the candidates tweak


def _grams(text: str) -> set[str]:
    flat = " " + re.sub(r"[^a-z0-9]+", " ", text.lower()).strip() + " "
    return {flat[i : i + 3] for i in range(len(flat) - 2)}


def candidates(label: str, listing: str, k: int = CANDIDATES) -> list[str]:
    """The `k` vocabulary lines whose names and printed names are closest to `label` (character
    trigram Dice against the best of the line's names), best first: retrieve, then let the agent rerank."""
    want = _grams(label)
    scored = []
    for line in listing.splitlines():
        parts = [p.strip() for p in line.split("|")]
        if len(parts) < 3:
            continue
        names = [parts[1].replace("-", " "), *[n for n in parts[2].split(";") if n.strip()]]
        best = max((2 * len(want & g) / (len(want) + len(g)) for g in map(_grams, names) if g), default=0.0)
        scored.append((-best, line))
    return [line for _, line in sorted(scored)[:k]]  # tool and instruction changes under trial (rounds.md)


WORKSPACE_NUDGE = (
    "You have not recorded any answer: only the record tool records one. Record now every label that "
    "names a metric, with its concept number, the locator you opened and the exact words there."
)
# the record of a list of labels that needed no session: every label had its answer
ANSWERED_BEFORE = {
    "answers": [], "calls": [], "cost_usd": 0.0, "turns": 0, "stop": "answered before", "cached": True,
    "is_error": False,
}  # fmt: skip
SESSION_LABELS = 25  # labels asked in one agent session
AGAIN_LABELS = 8  # labels a session skipped are asked again this many at a time
READING_SHARE = 0.7  # of the context left after the prompt, for tool results and the model's turns
# (tools.CALL_COST); the rest is headroom for the final record turn and estimate error


def reading_budget(context: int | None, system: str, prompt: str) -> int | None:
    """Tokens one session may add after its prompt inside a `context`-token window (None: no limit)."""
    if context is None:
        return None
    return max(0, int((context - tokens(system) - tokens(prompt)) * READING_SHARE))


def article_text(files: list[tuple[str, bytes]]) -> str:
    """Plain text of a paper from its article files [(role, bytes)]: markup first, else the PDF."""
    arm = legacy.file("experiments/arms/text_results.py", "text_results_arm")
    ordered = sorted(files, key=lambda f: list(ARTICLE_SUFFIX).index(f[0]) if f[0] in ARTICLE_SUFFIX else 9)
    for role, data in ordered:
        if role not in ARTICLE_SUFFIX:
            continue
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / f"article{ARTICLE_SUFFIX[role]}"
            path.write_bytes(data)
            try:
                text = arm.article_text(path)
            except Exception:  # an unreadable file: try the next one
                continue
        if len(text.split()) > 200:
            return text
    return ""


def passages(text: str, phrase: str) -> list[str]:
    """Up to MAX_HITS passages of `text` around `phrase`; a phrase of up to 5 characters must stand as a word."""
    phrase = phrase.strip()
    if not phrase or not text:
        return []
    escaped = re.escape(phrase)
    pattern = rf"(?<![A-Za-z0-9]){escaped}(?![A-Za-z0-9])" if len(phrase) <= 5 else escaped
    flags = 0 if len(phrase) <= 5 else re.IGNORECASE
    out: list[str] = []
    last = -PASSAGE
    for hit in re.finditer(pattern, text, flags):
        if hit.start() - last < PASSAGE // 2:
            continue
        last = hit.start()
        start = max(0, hit.start() - PASSAGE // 2)
        out.append(re.sub(r"\s+", " ", text[start : hit.end() + PASSAGE // 2]).strip())
        if len(out) == MAX_HITS:
            break
    return out


def concept_lines(listing: str, query: str) -> list[str]:
    words = [w for w in re.findall(r"[a-z0-9]+", query.lower()) if len(w) > 1]
    if not words:
        return []
    scored = []
    for line in listing.splitlines():
        low = line.lower()
        score = sum(w in low for w in words)
        if score:
            scored.append((-score, line))
    return [line for _, line in sorted(scored)[:MAX_CONCEPTS]]


def tools(text: str, listing: str, concepts: list[str], asked: list[str], answers: list[dict]) -> list[Any]:
    from claude_agent_sdk import tool

    def reply(lines: list[str]) -> dict:
        return {"content": [{"type": "text", "text": "\n".join(lines)}]}

    @tool(
        "search_paper",
        "Passages of the paper's full text that contain a phrase (case kept for short forms).",
        {"text": str},
    )
    async def search_paper(args: dict) -> dict:
        if not text:
            return reply(["The paper's text is not available. Decide from the labels, captions and title."])
        found = passages(text, str(args.get("text", "")))
        return reply([f"[{n}] {p}" for n, p in enumerate(found, 1)] or ["No passage contains that phrase."])

    @tool("find_concepts", "Vocabulary concepts whose name or printed names contain the query's words.", {"query": str})
    async def find_concepts(args: dict) -> dict:
        return reply(concept_lines(listing, str(args.get("query", ""))) or ["No concept matches."])

    schema = {
        "type": "object",
        "required": ["answers"],
        "properties": {
            "answers": {
                "type": "array",
                "items": {
                    "type": "object",
                    "required": ["label", "concept"],
                    "properties": {"label": {"type": "integer"}, "concept": {"type": "string"}},
                },
            }
        },
    }

    @tool(
        "submit",
        "Record the concept of each label that names a metric: label number, concept number (k12) or none.",
        schema,
    )
    async def submit(args: dict) -> dict:
        kept, bad = 0, []
        for a in args.get("answers") or []:
            label, concept = a.get("label"), str(a.get("concept", "")).strip()
            if not isinstance(label, int) or not 1 <= label <= len(asked) or read_concept(concept, concepts) is False:
                bad.append(f"{label}: {concept}")
                continue
            answers.append({"label": label, "concept": concept})
            kept += 1
        if not args.get("answers"):
            # A submit with no labels is an answer too: no label names a metric. Label 0 marks it.
            answers.append({"label": 0, "concept": "none"})
        lines = [f"Recorded {kept} answers."]
        if bad:
            lines.append("Not recorded (no such label or concept): " + "; ".join(bad[:20]))
        return reply(lines)

    return [search_paper, find_concepts, submit]


def read_concept(answer: str, concepts: list[str]) -> str | bool | None:
    """The concept an answer names: "k12" by number, or a concept by its name; None for "none";
    False when it names nothing."""
    key = answer.strip().lower()
    if key in ("none", ""):
        return None
    if key.startswith("k") and key[1:].isdigit():
        number = int(key[1:])
        return concepts[number - 1] if 1 <= number <= len(concepts) else False
    return next((c for c in concepts if c.lower() == key), False)


@dataclass
class Reading:
    """What the agent may read of one paper beyond a text search."""

    paper: Paper
    vision: Vision | None = None
    images: bool = False  # the agent model itself takes images (view_page)

    def key(self) -> str:
        return f"{self.vision.model if self.vision else 'no-vision'}:{'images' if self.images else 'text'}"


def paper_task(
    title: str,
    headings: list[dict],
    vocab: Any,
    text: str,
    labels: list[str] | None = None,
    reading: Reading | None = None,
    tweaks: frozenset[str] = frozenset(),
) -> tuple[Task, list[str], list[str]]:
    """The task for one paper, or for `labels`, one batch of its labels. With `reading`, the agent
    can also list figures and tables, read sections and ask an image model about PDF pages."""
    lm = legacy.module("link_metric")
    listing, concepts = lm.render_vocabulary(vocab)
    note = AGENT_NOTE
    if reading is not None:
        note += READING_NOTE.format(view=VIEW_NOTE if reading.images else "")
    note += GENERIC_NOTE
    system = lm.PROMPT.read_text() + note + "\n" + listing
    captions = sorted({h.get("caption") or "" for h in headings} - {""})[:20]
    asked = labels if labels is not None else lm.paper_labels(headings)
    prompt = "\n".join(
        [
            f"Paper: {title}",
            *(f"Caption: {c[:400]}" for c in captions),
            f"The paper's full text is {'available to search_paper' if text else 'not available'}.",
            "",
            "Labels:",
            *(f"{n}. {label}" for n, label in enumerate(asked, 1)),
        ]
    )
    answers: list[dict] = []
    extra: dict[str, Any] = {"text_sha": hashlib.sha256(text.encode()).hexdigest() if text else ""}
    if tweaks:
        extra["tweaks"] = sorted(tweaks)
    side: list[float] = []
    given = tools(text, listing, concepts, asked, answers)
    if reading is not None:
        given += reading_tools(reading.paper, reading.vision, side, reading.images)
        extra["reading"] = reading.key()
    task = Task(system, prompt, given, answers, extra, NUDGE, side)
    return task, asked, concepts


KG_SERVER = "kg"
KG_TOOLS = ("find_entity", "search", "describe_resource")
KG_NOTE = """

You can also read the knowledge graph these results go into, with find_entity (a record by its name),
search (records by topic) and describe_resource (everything stated about one record). Use it to read a
metric concept's definition, or to see how the database names a measure of this kind. Answer from the
paper: the graph may already hold results of this paper, and those are not evidence for a label."""


def knowledge_graph(environ: dict[str, str] | None = None) -> dict[str, Any] | None:
    """The knowledge graph's MCP server (rdf-kg-mcp over stdio) when PIPELINE_METRIC_KG=1 and
    PIPELINE_KG_BUNDLE names a bundle. The bundle alone does not switch it on: the linker's matching
    agent uses the same bundle, and the metric sessions' stored answers were made without the graph."""
    environ = os.environ if environ is None else environ
    bundle = environ.get("PIPELINE_KG_BUNDLE", "").strip()
    if not bundle or environ.get("PIPELINE_METRIC_KG", "").strip() not in ("1", "true", "on"):
        return None
    return {"type": "stdio", "command": environ.get("KG_MCP_COMMAND", "rdf-kg-mcp"), "args": ["serve", bundle]}


def sessions(headings: list[dict], depth: int | None = None) -> list[list[str]]:
    """The labels of one paper split into agent sessions: one per table caption where captions are
    known, at most SESSION_LABELS labels each. With `depth`, only each heading's `depth` labels
    nearest its value are asked: row labels of a whole table (genes, variants, datasets) rarely
    name a metric and would fill most sessions."""
    lm = legacy.module("link_metric")
    by_caption: dict[str, list[dict]] = defaultdict(list)
    for heading in headings:
        if depth is not None:
            heading = {**heading, "labels": heading["labels"][-depth:]}
        by_caption[heading.get("caption") or ""].append(heading)
    out: list[list[str]] = []
    seen: set[str] = set()
    for caption in sorted(by_caption):
        labels = [label for label in lm.paper_labels(by_caption[caption]) if label not in seen]
        seen.update(labels)
        out += [labels[i : i + SESSION_LABELS] for i in range(0, len(labels), SESSION_LABELS)]
    return out


def workspace_task(
    title: str,
    headings: list[dict],
    vocab: Any,
    space: Workspace,
    labels: list[str],
    vision: Vision | None = None,
    context: int | None = None,
    tweaks: frozenset[str] = frozenset(),
    vote: int = 0,
) -> tuple[Task, list[str], list[str]]:
    """One session over `labels` of one paper, inside its workspace; every answer must cite a quote."""
    lm = legacy.module("link_metric")
    listing, concepts = lm.render_vocabulary(vocab)
    note = WORKSPACE_NOTE.format(none=NONE_NOTE if "none-check" in tweaks else "")
    if "context-labels" in tweaks:
        note += CONTEXT_NOTE
    note += GENERIC_NOTE
    if labels and all(label.startswith(QUESTION) for label in labels):
        note += MEASURED_NOTE
    system = lm.PROMPT.read_text() + note + "\n" + listing
    asked = set(labels)
    captions = sorted(
        {h.get("caption") or "" for h in headings if set(h["labels"]) & asked or whole(h) in asked or under(h) in asked}
        - {""}
    )[:5]
    prompt = "\n".join(
        [
            f"Paper: {title}",
            *(f"Caption: {c[:400]}" for c in captions),
            "",
            "Labels:",
            *(
                f"{n}. {label}"
                + (
                    "".join(f"\n   candidate: {c}" for c in candidates(label, listing))
                    if "candidates" in tweaks
                    else ""
                )
                for n, label in enumerate(labels, 1)
            ),
        ]
    )
    answers: list[dict] = []
    side: list[float] = []
    transcript = Transcript()
    budget = reading_budget(context, system, prompt)
    given = workspace_tools(space, labels, concepts, listing, answers, vision, side, transcript, budget, tweaks)
    extra = {"workspace": space.key(), "vision": vision.model if vision else None}
    if tweaks:
        extra["tweaks"] = sorted(tweaks)
    if vote:  # another independent run of the same session, for majority voting
        extra["vote"] = vote
    if budget is not None:  # a change to the budget's rules must not replay answers made under the old ones
        extra["budget"] = [budget, READING_SHARE, TOKEN_SCALE, CALL_COST, RESULT_CHARS]
    task = Task(
        system, prompt, given, answers, extra, WORKSPACE_NUDGE, side, transcript, empty_ok=True, answer_tool="record",
        # the second pass keeps the reading tools, on its short turn limit: record refuses a place
        # never opened, and the agent that found one (or has yet to find it) needs find and open
        nudge_tools=[t.name for t in given if t.name != "record"],
    )  # fmt: skip
    graph = knowledge_graph()
    if graph:
        task.system += KG_NOTE
        task.servers, task.server_tools = {KG_SERVER: graph}, [f"mcp__{KG_SERVER}__{t}" for t in KG_TOOLS]
        task.extra["kg"] = [graph_version(graph["args"][-1]), *KG_TOOLS]
    return task, labels, concepts


def label_key(runner: Runner, task: Task, title: str, label: str, captions: list[str]) -> str:
    """What one label's answer rests on, apart from the labels asked beside it: the model, the
    instructions, the paper's workspace and settings, and the captions of the tables that print it."""
    body = {
        "provider": runner.provider,
        "model": runner.model,
        "effort": runner.effort,
        "system": task.system,
        # the reading budget follows the length of the list the label was asked in
        "extra": {k: v for k, v in task.extra.items() if k != "budget"},
        "title": title,
        "label": label,
        "captions": captions,
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


class Named:
    """The answers a paper's labels have had, one small file per label, beside the stored sessions.

    A session's key holds every label asked in it, and which labels share a session follows from
    all the paper's values: drop one figure and the lists move up, so nearly every session of the
    paper is a new question and some answers come back different (24 of 27 sessions on one paper
    when a chart of 20 values was dropped). A label already answered is therefore not asked again
    when only its neighbours changed. The first concept given stands. A label the session passed
    over or answered "none" has no standing answer and is asked again: "none" is also what a session
    says when it did not look, and kept, it would leave a heading unnamed for good."""

    def __init__(self, runner: Runner, title: str, headings: list[dict]) -> None:
        self.runner, self.title = runner, title
        self.captions: dict[str, set[str]] = defaultdict(set)
        for heading in headings:
            for label in [*(x.strip() for x in heading["labels"]), whole(heading), under(heading)]:
                self.captions[label].add(heading.get("caption") or "")

    def path(self, task: Task, label: str) -> Path:
        key = label_key(self.runner, task, self.title, label, sorted(self.captions.get(label, ())))
        return self.runner.cache / "llm" / f"label-{key}.json"

    def known(self, task: Task, labels: list[str]) -> dict[str, str | None]:
        paths = {label: self.path(task, label) for label in labels}
        held = {label: json.loads(p.read_text())["concept"] for label, p in paths.items() if p.exists()}
        return {label: concept for label, concept in held.items() if concept}

    def keep(self, task: Task, ballot: dict[str, str | None]) -> None:
        for label, concept in ballot.items():
            path = self.path(task, label)
            if concept and label not in self.known(task, [label]):
                path.parent.mkdir(parents=True, exist_ok=True)
                part = path.with_name(f"{path.name}.{uuid.uuid4().hex}.part")
                part.write_text(json.dumps({"label": label, "concept": concept}, ensure_ascii=False))
                os.replace(part, path)


def merged(records: list[dict]) -> dict:
    """One record for the batches of a paper: costs, turns, calls and usage summed."""
    usage: dict[str, float] = {}
    for r in records:
        for k, v in (r.get("usage") or {}).items():
            usage[k] = usage.get(k, 0) + v
    return {
        "answers": [a for r in records for a in r["answers"]],
        "calls": [c for r in records for c in r["calls"]],
        "cost_usd": round(sum(r["cost_usd"] for r in records), 6),
        "side_cost_usd": round(sum(r.get("side_cost_usd") or 0.0 for r in records), 6),
        "turns": sum(r.get("turns") or 0 for r in records),
        "passes": sum(r.get("passes") or 1 for r in records),
        "stop": records[-1]["stop"],
        "cached": all(r.get("cached") for r in records),
        "usage": usage,
        "batches": len(records),
        "transcript": [e for r in records for e in r.get("transcript") or []],
    }


def name_labels(
    title: str,
    headings: list[dict],
    vocab: Any,
    text: str,
    runner: Runner,
    reading: Reading | None = None,
    space: Workspace | None = None,
    vision: Vision | None = None,
    tweaks: frozenset[str] = frozenset(),
    votes: int = 1,
    workers: int = 1,
    ceiling: float | None = None,
) -> tuple[dict | None, dict]:
    """{label: concept or None} for one paper, and the run record; None when a batch gave no answer.
    A paper's labels are asked in batches of link_metric.LABELS_PER_CALL, one agent run each, as the
    fixed step does: one run over hundreds of labels answers only some of them. In a workspace,
    `votes` > 1 runs each session that many times and keeps an answer only where more than half of
    the runs gave it (majority voting, as in self-consistency). `workers` > 1 runs that many workspace
    sessions at once; answers do not depend on it. `ceiling` is the most one paper's workspace sessions
    may cost in this run: once it is paid, the sessions not yet started are not asked and their labels
    stay unnamed (stored answers cost nothing, so a later run goes further)."""
    lm = legacy.module("link_metric")
    paid: list[float] = []
    if space is not None:
        batches = sessions(headings, NEAR_LABELS if "near-labels" in tweaks else None)
    else:
        labels = lm.paper_labels(headings)
        batches = [labels[i : i + lm.LABELS_PER_CALL] for i in range(0, max(len(labels), 1), lm.LABELS_PER_CALL)]
    out: dict[str, str | None] = {}
    records: list[dict] = []
    if space is not None:
        named = Named(runner, title, headings)

        def ask(n: int, of: int, batch: list[str]) -> tuple[list[dict], dict[str, str | None]]:
            done, ballots = [], []
            if ceiling is not None and sum(paid) >= ceiling:
                print(
                    f"session {n}/{of}: {len(batch)} labels not asked, the paper's ${ceiling:.2f} is paid", flush=True
                )
                return done, {}
            for vote in range(votes):
                task, asked, concepts = workspace_task(
                    title, headings, vocab, space, batch, vision, runner.context, tweaks, vote
                )
                known: dict[str, str | None] = {}
                if votes == 1 and not runner.held(task).exists():
                    # a new list of labels: the ones answered in an earlier list keep that answer
                    known = named.known(task, batch)
                    left = [label for label in batch if label not in known]
                    if known:
                        print(f"session {n}/{of}: {len(known)} of {len(batch)} labels answered before", flush=True)
                    if not left:
                        done.append({**ANSWERED_BEFORE})
                        ballots.append(known)
                        continue
                    if known:
                        task, asked, concepts = workspace_task(
                            title, headings, vocab, space, left, vision, runner.context, tweaks, vote
                        )
                record = runner.run(task)
                done.append(record)
                ballot = answered(record, asked, concepts)
                if votes == 1:
                    named.keep(task, ballot)
                ballots.append({**known, **ballot})
                cost = 0.0 if record.get("cached") else record["cost_usd"]
                paid.append(cost)
                print(f"session {n}/{of}: {len(batch)} labels, {record['stop']}, ${cost:.3f}", flush=True)
            return done, majority(ballots)

        def ask_all(given: list[list[str]]) -> dict[str, str | None]:
            got: dict[str, str | None] = {}
            with ThreadPoolExecutor(max_workers=max(workers, 1)) as pool:
                numbers = range(1, len(given) + 1)
                for done, ballot in pool.map(ask, numbers, [len(given)] * len(given), given):
                    records.extend(done)
                    got.update(ballot)
            return got

        if "nearest-first" in tweaks:
            out.update(nearest_first(headings, ask_all, lambda heading: not lm.writer(heading, vocab)["metric"]))
        else:
            out.update(ask_all(batches))
        batches = []
    for batch in batches:  # text and paper tools, one batch after another
        task, asked, concepts = paper_task(title, headings, vocab, text, batch, reading, tweaks)
        record = runner.run(task)
        records.append(record)
        if not record["answers"]:
            return None, merged(records)
        out.update(answered(record, asked, concepts))
    if not any(r["answers"] for r in records) and (space is None or all(r["is_error"] for r in records)):
        return None, merged(records)
    return out, merged(records)


def summary(label: str) -> bool:
    """A label the writer reads as a summary, a split, a range or a printed value ("mean", "split 2",
    "(0.1, 1]"), which names a metric only when nothing else in its heading does."""
    return bool(legacy.file("intake/records.py", "kb_intake_records").NOT_A_NAME.match(label))


def at_depth(headings: list[dict], named: dict[str, str | None], depth: int, last: bool) -> dict[str, list[str]]:
    """{caption: labels, most used first} of the labels `depth` places from the value in the headings
    that no nearer label has named, leaving out labels already asked. Summary labels are left out
    until the `last` round, which asks every label not yet asked in the headings still unnamed."""
    counts: dict[str, Counter] = defaultdict(Counter)
    for heading in headings:
        labels = [label.strip() for label in heading["labels"]]
        if last:
            asked = [] if nearest({"labels": labels}, named) else labels
        elif len(labels) < depth or nearest({"labels": labels[len(labels) - depth + 1 :]}, named):
            continue
        else:
            asked = [labels[-depth]] if not summary(labels[-depth]) else []
        for label in asked:
            # one character is a row or panel mark, unless it is a letter in the place nearest the
            # value, where a table prints its measure ("r", by its caption Spearman's)
            letter = depth == 1 and not last and len(label) == 1 and label.isalpha()
            if (1 < len(label) <= 80 or letter) and label not in named:
                counts[heading.get("caption") or ""][label] += 1
    out: dict[str, list[str]] = {}
    seen: set[str] = set()
    for caption, count in sorted(counts.items()):  # a label of two tables is asked once
        labels = sorted(set(count) - seen, key=lambda label: (-count[label], label))
        seen.update(labels)
        if labels:
            out[caption] = labels
    return out


WHOLE_CHARS = 120
# a column of a test statistic or a sample size beside the scores is not what the table measures
STATISTIC = re.compile(r"(?:[tpnzq]|df|se|sd|std|sem|ci|[tpqz][- ]?(?:val(?:ue)?|stat(?:istic)?)s?)$", re.I)
WHOLE_TABLES = 4  # a session shows at most five captions


QUESTION = "the numbers "


def under(heading: dict) -> str:
    """The label that asks what the numbers under one heading of a table measure, or "" where the
    table has no caption or the heading nearest the value is a number, a summary or a statistic.
    A table of scores by benchmark prints one benchmark over each column and no metric anywhere:
    the columns are in different metrics, so the table as a whole has no answer, and each column's
    metric is in the text ("we report accuracy on MMLU")."""
    caption = " ".join((heading.get("caption") or "").split())
    last = heading["labels"][-1].strip() if heading["labels"] else ""
    if not caption or not 1 < len(last) <= 80 or summary(last) or STATISTIC.match(last):
        return ""
    return f'{QUESTION}under "{last}" in the table captioned "{caption[:WHOLE_CHARS]}"'


def whole(heading: dict) -> str:
    """The label that asks what all the numbers of a heading's table measure, or "" for a table
    with no caption. A table of scores by number of shots prints "1 | 2 | 5 | 10" over its columns
    and datasets over those: no label names the metric, which the paper gives in its text."""
    caption = " ".join((heading.get("caption") or "").split())
    return f'{QUESTION}of the table captioned "{caption[:WHOLE_CHARS]}"' if caption else ""


def nearest_first(headings: list[dict], ask_all: Any, lost: Any = None) -> dict[str, str | None]:
    """Name a paper's labels from the value outwards. A heading takes the metric of its nearest
    named label, so a label further out is asked only for the headings no nearer label named: in a
    table of genes by metrics, the metric columns are asked and the gene rows never are. Labels in
    one place of one table are one kind of thing: its most used SESSION_LABELS are asked first, and
    the rest only if one of those names a metric. A summary label ("mean" under "test_auroc") is
    asked last, and only where no other label named the heading: asked on its own, the agent gives
    it the paper's main metric. `ask_all(batches)` gives {label: concept or None}.

    A session that names a metric for some of its labels and says nothing of others has skipped
    them (two answers for 25 labels, "Frac. hits (%)" not among them): those are asked once more,
    a few at a time. A session that named nothing is left: its labels are not metrics.

    Last, for the headings no label named and `lost(heading)` says would be left without a metric,
    the table itself is asked once (`whole`), a few tables to a session; and where that names
    nothing, what the numbers under each of its headings measure (`under`)."""

    def skipped(batches: list[list[str]], got: dict[str, str | None]) -> list[list[str]]:
        left = [x for batch in batches if any(got.get(y) for y in batch) for x in batch if x not in got]
        return [left[i : i + AGAIN_LABELS] for i in range(0, len(left), AGAIN_LABELS)]

    named: dict[str, str | None] = {}
    deepest = max((len(h["labels"]) for h in headings), default=0)
    for depth in range(1, deepest + 2):
        tables = at_depth(headings, named, depth, last=depth > deepest)
        first = {caption: labels[:SESSION_LABELS] for caption, labels in tables.items()}
        got = ask_all(list(first.values()))
        if again := skipped(list(first.values()), got):
            got.update(ask_all(again))
        rest: list[list[str]] = []
        for caption, labels in tables.items():
            more = labels[SESSION_LABELS:]
            if any(got.get(label) for label in first[caption]):
                rest += [more[i : i + SESSION_LABELS] for i in range(0, len(more), SESSION_LABELS)]
        more = ask_all(rest)
        got.update(more)
        if again := skipped(rest, more):
            got.update(ask_all(again))
        named.update({label: got.get(label) for labels in tables.values() for label in labels})
    if lost is not None:
        left = [h for h in headings if not nearest(h, named) and whole(h) and lost(h)]
        asked = list(dict.fromkeys(whole(h) for h in left))
        got = ask_all([asked[i : i + WHOLE_TABLES] for i in range(0, len(asked), WHOLE_TABLES)])
        named.update({label: got.get(label) for label in asked})
        # a table the paper gives no one metric: each of its headings is asked, one table to a session
        left = [h for h in left if not named.get(whole(h)) and under(h)]
        by_table: dict[str, dict[str, None]] = defaultdict(dict)
        for heading in left:
            by_table[whole(heading)][under(heading)] = None
        tables = {table: list(asked) for table, asked in by_table.items()}
        if tables:
            got = ask_all([labels[:SESSION_LABELS] for labels in tables.values()])
            # the headings past a session's worth are asked only where the first ones had an answer
            rest = [x[SESSION_LABELS:] for x in tables.values() if any(got.get(y) for y in x[:SESSION_LABELS])]
            more = [x[i : i + SESSION_LABELS] for x in rest for i in range(0, len(x), SESSION_LABELS)]
            got.update(ask_all(more) if more else {})
            named.update({label: got.get(label) for labels in tables.values() for label in labels})
    return named


def answered(record: dict, asked: list[str], concepts: list[str]) -> dict[str, str | None]:
    """{label: concept id, or None for "none"} from one run's answers; a later answer replaces an earlier one."""
    out: dict[str, str | None] = {}
    for a in record["answers"]:
        concept = read_concept(a["concept"], concepts)
        if 1 <= a["label"] <= len(asked) and concept is not False:
            out[asked[a["label"] - 1]] = concept
    return out


def majority(ballots: list[dict[str, str | None]]) -> dict[str, str | None]:
    """The answer more than half of the ballots gave for each label; a label without one is left out.
    One ballot is returned as it is."""
    if len(ballots) == 1:
        return dict(ballots[0])
    out: dict[str, str | None] = {}
    for label in sorted({label for b in ballots for label in b}):
        (answer, n), *_ = Counter(b[label] for b in ballots if label in b).most_common(1)
        if n * 2 > len(ballots):
            out[label] = answer
    return out


def nearest(heading: dict, named: dict[str, str | None]) -> str | None:
    """The heading's nearest label that the agent named a concept for. A label it left out ("mean",
    "split 2") passes the heading on to the next one ("test_auroc")."""
    return next((label.strip() for label in reversed(heading["labels"]) if named.get(label.strip())), None)


def decide(
    headings: list[dict],
    vocab: Any,
    runner: Runner,
    texts: dict[str, str],
    titles: dict[str, str] | None = None,
    readings: dict[str, Reading] | None = None,
    spaces: dict[str, Workspace] | None = None,
    vision: Vision | None = None,
    on_paper: Any = None,
    tweaks: frozenset[str] = frozenset(),
    votes: int = 1,
    strict: bool = False,
    workers: int = 1,
    ceiling: float | None = None,
) -> tuple[dict[str, dict], list[dict]]:
    """link_metric.decide with the agent as matcher. Also returns one run record per paper.
    `readings` gives the papers whose agent also gets the reading tools. `on_paper(record)` is called
    as each paper finishes, so a long run that is stopped keeps what it did. With `strict`, the spend
    cap stops the call instead of leaving the paper to the writer's rules."""
    lm = legacy.module("link_metric")
    by_paper: dict[str, list[dict]] = defaultdict(list)
    for heading in headings:
        by_paper[heading["paper"]].append(heading)
    out: dict[str, dict] = {}
    records: list[dict] = []
    for paper in sorted(by_paper):
        try:
            named, record = name_labels(
                (titles or {}).get(paper, ""),
                by_paper[paper],
                vocab,
                texts.get(paper, ""),
                runner,
                (readings or {}).get(paper),
                (spaces or {}).get(paper),
                vision,
                tweaks,
                votes,
                workers,
                ceiling,
            )
        except BudgetExceeded as stop:  # papers with stored answers after this one still replay
            if strict:
                raise
            print(f"left out at the spend cap: {paper}: {stop}")
            continue
        records.append(
            {
                "paper": paper,
                **{k: record.get(k) for k in ("cost_usd", "turns", "stop", "cached", "usage", "passes", "batches")},
                "side_cost_usd": record.get("side_cost_usd", 0.0),
                "searches": sum(c["tool"] == "search_paper" for c in record["calls"]),
                "tools": dict(Counter(c["tool"] for c in record["calls"])),
                "queries": [c["input"].get("text") for c in record["calls"] if c["tool"] == "search_paper"][:12],
                "text": bool(texts.get(paper)),
                "refused": sum(
                    e["output"].count("label ")
                    for e in record.get("transcript") or []
                    if e["tool"] == "record" and "Refused:" in e["output"]
                ),
                "transcript": record.get("transcript") or [],
            }
        )
        if on_paper is not None:
            on_paper(records[-1])
        if named is None:
            print(f"no answer ({record['stop']}): {paper}")
            continue
        for heading in by_paper[paper]:
            hit = nearest(heading, named)
            got = {"metric": named[hit], "by": "agent"} if hit and named[hit] else lm.writer(heading, vocab)
            last = heading["labels"][-1].strip() if heading["labels"] else ""
            # what the paper says the table's numbers measure
            if not got["metric"] and named.get(whole(heading)) and not STATISTIC.match(last):
                got = {"metric": named[whole(heading)], "by": "agent"}
            elif not got["metric"] and named.get(under(heading)):
                got = {"metric": named[under(heading)], "by": "agent"}
            direction = vocab.directions.get(got["metric"]) if got["metric"] else None
            out[heading["id"]] = {**got, "direction": direction if direction in ("higher", "lower") else None}
    return out, records

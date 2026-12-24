"""The two-step linker: name each value's system from the paper, then match the names to records.

Step one reads. For each table of the paper, the model is shown what the source store prints there
(caption, footnotes, the head of the table, sentences that mention the table or define a label) and
each label the table's values carry, and says which base system the label stands for, or none (a
metric, a dataset, an item). No candidate record is shown, so the answer comes from the paper and
not from a list. A label is asked once per table, so the cost grows with the table's headings and
not with its cells.

Step two matches. The paper's distinct system names are matched to the store's records, forty
names to a call: a record, or "new".

The link stage gives it only the values its free matcher could not link, so a link the free matcher
already makes is kept and the model is paid only for what is left.

Everything shown comes through `structure.store.Index`, from the address the extract stage put on
the value; no source file is opened. The prompts and the matching step are those of the context
probe (context_probe.py), which scored this design on the dev gold: 0.869 with Haiku 5.5 against
0.771 for labels alone (kb/pipeline/agent/ledger-context.jsonl).

    decisions = resolve_paper(values, index, title, paper, catalogue, records, ask)
    # {pred_id: {"system": record id or None, "named": the system's name as read, "quote": ...}}
"""

from __future__ import annotations

import re
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from typing import Any

from kb.pipeline.agent import context_probe as probe
from kb.pipeline.contracts import ExtractedValue
from kb.pipeline.structure.store import Index

PER_CALL = 25
HEAD_ROWS = 6
CAPTION_CHARS, SENTENCE_CHARS, GRID_CHARS = 1200, 420, 3000
MENTIONS, DEFINED, LABELS = 4, 2, 12
ASKED_PER_TABLE = 75
MATCHED_PER_CALL = 40
AT_ONCE = 6

Ask = Any  # (prompt, text, schema) -> the model's answer as a dict, or None


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[: limit - 3] + "..."


def table_text(index: Index, table: str, labels: list[str]) -> str:
    """What the store prints about one table: its caption and footnotes, the head of its grid, the
    sentences that mention it, and for the shortest labels a sentence that holds each."""
    found = next(t for t in index.tables() if t["id"] == table)
    lines = [f"Table: {found['label']}"]
    if found["caption"] or found["footnotes"]:
        lines.append("Caption: " + cut(" ".join(filter(None, [found["caption"], found["footnotes"]])), CAPTION_CHARS))
    rows: dict[int, list[str]] = defaultdict(list)
    for cell in index.cells(table):
        if cell["row"] <= HEAD_ROWS:
            rows[cell["row"]].append(cell["text"])
    grid = "\n".join(" | ".join(rows[r]) for r in sorted(rows))
    lines += ["First rows:", cut(grid, GRID_CHARS)]
    said = index.find(found["label"], MENTIONS) if found["label"] else []
    if said:
        lines += ["The paper on this table:", *(f"- {cut(p['text'], SENTENCE_CHARS)}" for p in said)]
    shown = {p["id"] for p in said}
    defined = []
    for label in sorted({x for x in labels if 0 < len(x.split()) <= 3}, key=lambda x: (len(x), x))[:LABELS]:
        for p in index.find(label, DEFINED):
            if p["id"] not in shown:
                shown.add(p["id"])
                defined.append(f"- {label}: {cut(p['text'], SENTENCE_CHARS)}")
    if defined:
        lines += ["Where the paper uses a label:", *defined]
    return "\n".join(lines)


def where_of(index: Index, key: tuple[str, str], batch: list[tuple[str, list[ExtractedValue]]]) -> str:
    """The table some names were read in, with its caption: what the paper measures there. Step two
    judges a record by it ("Random" in a table of genes picked each round is random selection)."""
    if key[0] == "store":
        found = next(t for t in index.tables() if t["id"] == key[1])
        label, caption = found["label"], found["caption"]
    else:
        label = key[1]
        caption = next((c for _, held in batch for v in held if (c := getattr(v, "caption", None))), "")
    return cut(" ".join(str(x) for x in (label, caption) if x), CAPTION_CHARS)


def labels_of(value: ExtractedValue) -> list[str]:
    return [x for x in ([value.system] if value.system else []) + list(value.labels) if x]


def label_of(batch: list, answer: dict) -> str:
    return batch[answer["question"] - 1][0]


def lent(answer: dict) -> list[str]:
    """The labels beside the question's example value that the answer's system name comes from.

    A question is asked once for a label, with one value that carries it as the example. For a
    column label ("split 1") the model names the system of the example's row ("RhoMax"), and that
    answer then stood for every value of the column, the "BLASSO" row included. Such an answer is
    about the example's row, not about the label."""
    name = squash(answer.get("system") or "")
    return [x for x in answer.get("beside") or [] if name and states(x, name)]


def states(label: str, name: str) -> bool:
    """Whether a label holds a (squashed) system name as whole words."""
    return f" {name} " in f" {squash(label)} "


def squash(text: str) -> str:
    return " ".join(re.sub(r"[^a-z0-9+]+", " ", text.lower()).split())


CODE = re.compile(r"[A-Za-z]{0,2}\d{1,3}")


def bare_code(name: str, record: dict) -> bool:
    """Whether a name is a bare code (a letter or two and a number, or a number: "C5", "X5", "12")
    that the record matched to it carries in none of its names. Step two matches a name to a record
    the words do not find ("Union" to a majority vote), which is its purpose, but a bare code names
    a fold, a class or a row, and a record chosen for it is a guess: "C5", the fifth fold of a
    cross-validation, was matched to DELFI."""
    if not CODE.fullmatch(name.strip()):
        return False
    attributes = record.get("attributes") or {}
    names = [record.get("name"), attributes.get("reported_name"), *(attributes.get("aliases") or [])]
    return not any(states(str(x), squash(name)) for x in names if x)


def applies(answer: dict | None, value: ExtractedValue) -> bool:
    """Whether a label's answer names a system for this value: it does, unless the name was read
    from a label of the example value, and this value neither carries that label nor states the name."""
    if not answer or not answer["system"]:
        return False
    from_row = lent(answer)
    if not from_row:
        return True
    name = squash(answer["system"])
    # the value is on that row, or its own label states the same name ("ASSAYFORMER with SVD
    # initialization" under an answer read from "ASSAYFORMER with BPMF initialization")
    return any(x in from_row or states(x, name) for x in labels_of(value))


def table_of(value: ExtractedValue, index: Index) -> tuple[str, str]:
    place = index.at(value.printed_at) if value.printed_at else None
    return ("store", place[0]) if place else ("extractor", value.table_ref or "")


def grouped(values: list[ExtractedValue], tables: dict[str, tuple[str, str]]) -> dict[tuple[str, str], dict]:
    """Values by table, then by each label they carry. A table is the one the store holds the value
    in, or else the table the extractor named, or else none; a label is one question however many
    values carry it, so a table of a thousand rows under five tools asks about five tools."""
    groups: dict[tuple[str, str], dict[str, list[ExtractedValue]]] = defaultdict(lambda: defaultdict(list))
    for value in values:
        for label in labels_of(value):
            groups[tables[value.pred_id]][label].append(value)
    return groups


def read_systems(groups: dict, index: Index, title: str, ask: Ask) -> dict[tuple[tuple[str, str], str], dict]:
    """Step one. (table, label) to {"system", "change", "quote"} as the model read it from the paper,
    and "where", the table it was read in.
    In each table the labels most values carry are asked, up to ASKED_PER_TABLE: a label on a
    handful of values in a long table is an item of the benchmark (a gene, a sample), not a system."""

    def text_of(key: tuple[str, str], batch: list[tuple[str, list[ExtractedValue]]]) -> str:
        lines = [f"Paper: {title}", ""]
        if key[0] == "store":
            lines += [table_text(index, key[1], [label for label, _ in batch]), ""]
        elif key[1]:
            caption = next((c for _, held in batch for v in held if (c := getattr(v, "caption", None))), "")
            lines += [
                f"Table: {key[1]}",
                *([f"Caption: {cut(str(caption), CAPTION_CHARS)}"] if caption else []),
                "",
            ]
        for n, (label, held) in enumerate(batch, 1):
            with_it = " | ".join(x for x in labels_of(held[0]) if x != label)
            lines += [f"Question {n}: {label}", f"  a value printed there: {held[0].value}"]
            if with_it:
                lines.append(f"  its other labels: {with_it}")
            said = getattr(held[0], "context", None)
            if said and key[0] != "store":
                lines.append(f"  sentence: {cut(str(said), SENTENCE_CHARS)}")
        return "\n".join(lines)

    calls = []
    for key, labels in groups.items():
        asked = sorted(labels.items(), key=lambda kv: -len(kv[1]))[:ASKED_PER_TABLE]
        calls += [(key, asked[start : start + PER_CALL]) for start in range(0, len(asked), PER_CALL)]
    read: dict[tuple[tuple[str, str], str], dict] = {}
    while calls:
        texts = [text_of(key, batch) for key, batch in calls]  # here: the store is read from one thread
        with ThreadPoolExecutor(AT_ONCE) as pool:  # the calls do not depend on each other
            answered = list(pool.map(lambda text: ask(probe.READ_PROMPT, text, probe.READ_SCHEMA), texts))
        again = []
        for (key, batch), data in zip(calls, answered, strict=True):
            if data is None and len(batch) > 1:
                # a reply cut at its length limit comes back as no data, and is stored as that: the
                # batch is asked again as two halves, down to one question
                again += [(key, batch[: len(batch) // 2]), (key, batch[len(batch) // 2 :])]
            for answer in (data or {}).get("answers", []):
                if 1 <= answer["question"] <= len(batch):
                    read[key, batch[answer["question"] - 1][0]] = {
                        **{k: probe.clean(answer.get(k) or "") for k in ("system", "change", "quote")},
                        "where": where_of(index, key, batch),
                        "beside": [
                            x for x in labels_of(batch[answer["question"] - 1][1][0]) if x != label_of(batch, answer)
                        ],
                    }
        calls = again
    return read


def match_systems(
    read: dict, paper: str, title: str, catalogue: Any, records: dict, ask: Ask, known: tuple[str, ...] = (),
    match_names: Any = None,
) -> None:  # fmt: skip
    """Step two. Each distinct name gets a record or "new", MATCHED_PER_CALL names to a call, and
    every answer that gave the name takes it as its "choice". `match_names` stands in for the
    one-call step with the same contract: the agent that can look in the knowledge graph
    (match_agent.py)."""
    match_names = match_names or probe.match_names
    names = list(dict.fromkeys(a["system"].lower() for a in read.values() if a["system"]))

    def match(some: list[str]) -> None:
        held = [a for a in read.values() if a["system"].lower() in set(some)]
        answered = match_names(dict(enumerate(held)), paper, title, catalogue, records, ask, known)
        if not answered and len(some) > 1:  # a reply cut at its length limit: ask for half as many names
            match(some[: len(some) // 2])
            match(some[len(some) // 2 :])

    for start in range(0, len(names), MATCHED_PER_CALL):
        match(names[start : start + MATCHED_PER_CALL])


def resolve_paper(
    values: list[ExtractedValue], index: Index, title: str, paper: str, catalogue: Any, records: dict, ask: Ask,
    known: tuple[str, ...] = (), match_names: Any = None,
) -> dict[str, dict[str, Any]]:  # fmt: skip
    """`known` are the records other values of the paper are already linked to. A name search finds
    a record by its name, and a row called "Union" is not found under "Majority-vote consensus", so
    the paper's known systems are offered for every name."""
    tables = {value.pred_id: table_of(value, index) for value in values}
    read = read_systems(grouped(values, tables), index, title, ask)
    match_systems(read, paper, title, catalogue, records, ask, known, match_names)
    out: dict[str, dict[str, Any]] = {}
    for value in values:
        named = (read.get((tables[value.pred_id], label)) for label in labels_of(value))
        named = list(named)
        answer = next((a for a in named if applies(a, value)), None)  # the first label that names a system for it
        if not answer and any(a and a["system"] for a in named):
            # every name read for its labels belongs to another row: the model was asked and named
            # no system for this value, which the link stage needs to know of a link it doubts
            out[value.pred_id] = {"system": None, "named": "", "new": False, "quote": "", "other_row": True}
        if answer:
            choice = answer.get("choice")
            if choice not in (None, "new") and bare_code(answer["system"], records.get(choice) or {}):
                choice = "new"  # a fold or class code ("C5") matched to a record that nowhere carries it
            out[value.pred_id] = {
                "system": choice if choice not in (None, "new") else None,
                "named": answer["system"],
                "new": choice == "new",
                "quote": answer["quote"],
            }
    return out


def link_subjects(
    values: list[ExtractedValue], title: str, paper: str, catalogue: Any, records: dict, ask: Ask,
    known: tuple[str, ...] = (), match_names: Any = None,
) -> dict[str, dict[str, Any]]:  # fmt: skip
    """The same answer as `resolve_paper` for values whose system a table reading named
    (kb/pipeline/readings.py): step one is the reading, so only step two is asked, once per name."""
    read: dict[str, dict] = {}
    for value in values:
        said = (value.model_extra or {}).get("reading") or {}
        read.setdefault(
            value.system.lower(), {"system": value.system, "change": "", "quote": said.get("evidence") or ""}
        )
    match_systems(read, paper, title, catalogue, records, ask, known, match_names)
    out: dict[str, dict[str, Any]] = {}
    for value in values:
        answer = read[value.system.lower()]
        choice = answer.get("choice")
        if choice not in (None, "new") and bare_code(answer["system"], records.get(choice) or {}):
            choice = "new"
        out[value.pred_id] = {
            "system": choice if choice not in (None, "new") else None,
            "named": answer["system"],
            "new": choice == "new",
            "quote": answer["quote"],
        }
    return out

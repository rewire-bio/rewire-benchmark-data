"""The two-step linker: name each value's system from the paper, then match the names to records.

Step one reads. For each table of the paper, the model is shown what the source store prints there
(caption, footnotes, the head of the table, sentences that mention the table or define a label) and
the distinct label sets of the table's values, and names the base system of each. No candidate
record is shown, so the answer comes from the paper and not from a list.

Step two matches. The paper's distinct system names are matched to the store's records in one call:
a record, or "new".

Everything shown comes through `structure.store.Index`, from the address the extract stage put on
the value; no source file is opened. The prompts and the matching step are those of the context
probe (context_probe.py), which scored this design on the dev gold: 0.869 with Haiku 5.5 against
0.771 for labels alone (kb/pipeline/agent/ledger-context.jsonl).

    decisions = resolve_paper(values, index, title, paper, catalogue, records, ask)
    # {pred_id: {"system": record id or None, "named": the system's name as read, "quote": ...}}
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from kb.pipeline.agent import context_probe as probe
from kb.pipeline.contracts import ExtractedValue
from kb.pipeline.structure.store import Index

PER_CALL = 25
HEAD_ROWS = 6
CAPTION_CHARS, SENTENCE_CHARS, GRID_CHARS = 1200, 420, 3000
MENTIONS, DEFINED, LABELS = 4, 2, 12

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
    for label in sorted({x for x in labels if 0 < len(x.split()) <= 3}, key=len)[:LABELS]:
        for p in index.find(label, DEFINED):
            if p["id"] not in shown:
                shown.add(p["id"])
                defined.append(f"- {label}: {cut(p['text'], SENTENCE_CHARS)}")
    if defined:
        lines += ["Where the paper uses a label:", *defined]
    return "\n".join(lines)


def grouped(values: list[ExtractedValue], index: Index) -> dict[str, dict[tuple[str, ...], list[ExtractedValue]]]:
    """Values by the table the store holds them in ("" when a value has no cell there), then by
    their labels: values with the same labels are one question."""
    groups: dict[str, dict[tuple[str, ...], list[ExtractedValue]]] = defaultdict(lambda: defaultdict(list))
    for value in values:
        place = index.at(value.printed_at) if value.printed_at else None
        labels = tuple(x for x in ([value.system] if value.system else []) + list(value.labels) if x)
        if labels:
            groups[place[0] if place else ""][labels].append(value)
    return groups


def read_systems(groups: dict, index: Index, title: str, ask: Ask) -> dict[str, dict]:
    """Step one. pred_id to {"system", "change", "quote"} as the model read them from the paper."""
    read: dict[str, dict] = {}
    for table, questions in groups.items():
        asked = list(questions.items())
        for start in range(0, len(asked), PER_CALL):
            batch = asked[start : start + PER_CALL]
            lines = [f"Paper: {title}", ""]
            if table:
                lines += [table_text(index, table, [x for labels, _ in batch for x in labels]), ""]
            for n, (labels, held) in enumerate(batch, 1):
                lines += [f"Question {n}: " + " | ".join(labels), f"  a value printed there: {held[0].value}"]
                said = getattr(held[0], "context", None)
                if said and not table:
                    lines.append(f"  sentence: {cut(str(said), SENTENCE_CHARS)}")
            data = ask(probe.READ_PROMPT, "\n".join(lines), probe.READ_SCHEMA)
            for answer in (data or {}).get("answers", []):
                if 1 <= answer["question"] <= len(batch):
                    said = {k: probe.clean(answer.get(k) or "") for k in ("system", "change", "quote")}
                    for value in batch[answer["question"] - 1][1]:
                        read[value.pred_id] = dict(said)
    return read


def resolve_paper(
    values: list[ExtractedValue], index: Index, title: str, paper: str, catalogue: Any, records: dict, ask: Ask
) -> dict[str, dict[str, Any]]:
    read = read_systems(grouped(values, index), index, title, ask)
    numbered = dict(enumerate(read.values()))
    probe.match_names(numbered, paper, title, catalogue, records, ask)  # step two: sets "choice" on each
    out = {}
    for pred_id, answer in read.items():
        choice = answer.get("choice")
        out[pred_id] = {
            "system": choice if choice not in (None, "new") else None,
            "named": answer["system"],
            "new": choice == "new",
            "quote": answer["quote"],
        }
    return out

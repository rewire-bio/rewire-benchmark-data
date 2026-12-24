"""Whether a table or figure of a paper holds benchmark results, asked before its values are written.

The extractor reads every number a table or figure prints. Many are not results: sample counts,
patients at risk, gene scores from a portal screenshot, a README's file list. In the first batch
of random papers 30 of 150 written results checked by hand were of this kind. One question per
table or figure (its caption and a sample of its values with their labels) decides for all of its
values; text results are not asked about. An unanswered question keeps the values.
"""
from __future__ import annotations

from pathlib import Path

MODEL = "claude-haiku-5-5"
PROMPT = Path(__file__).parent / "prompts" / "results.md"
SHOWN = 15  # values of a table or figure shown in its question
ASKED = ("table", "figure")
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["results", "holds"],
    "properties": {"results": {"type": "boolean"},
                   "holds": {"type": "string", "description": "what the values are, in a few words"}},
}


def group_of(pred: dict) -> tuple[str, str] | None:
    """The table or figure a value was read from, or None for a text result, which is not asked about.
    A table in markup has a reference; a figure has its number; a table read from a PDF page has
    neither, and is known by its caption (all of a file's values with no caption are one group)."""
    if pred.get("kind") not in ASKED:
        return None
    name = pred.get("table_ref") or pred.get("figure_id") or pred.get("caption") or pred.get("context") or ""
    return (pred.get("file") or "", " ".join(str(name).split())[:200])


def question(title: str, name: str, kind: str, caption: str, preds: list[dict]) -> str:
    step = max(1, len(preds) // SHOWN)
    lines = [f"Paper title: {title or 'not known'}", f"{kind.capitalize()}: {name}",
             f"Caption: {caption or 'not read'}", "", f"Values ({len(preds)} read; some shown):"]
    for pred in preds[::step][:SHOWN]:
        labels = " | ".join(x for x in pred.get("labels") or [] if x) or "no labels"
        lines.append(f"- {labels}: {pred['value']}")
    return "\n".join(lines)


def judge(preds: list[dict], title: str, session, model: str = MODEL) -> dict[tuple[str, str], str]:
    """{(file, table or figure): what it holds} for the tables and figures that hold no results."""
    groups: dict[tuple[str, str], list[dict]] = {}
    for pred in preds:
        key = group_of(pred)
        if key is not None:
            groups.setdefault(key, []).append(pred)
    system = PROMPT.read_text("utf-8")
    out: dict[tuple[str, str], str] = {}
    for key, members in sorted(groups.items()):
        # a chart's caption is carried apart from the values' own (`figure_caption`): it says what the chart
        # shows, not what each value measures, so only this question reads it
        told = [m.get("caption") or m.get("figure_caption") or m.get("context") for m in members]
        caption = next((c for c in told if c), "")
        text = question(title, key[1] or "not named", members[0]["kind"], caption, members)
        answer = session.ask(model, system, [{"type": "text", "text": text}], SCHEMA, 0, effort="low", max_tokens=2000)
        data = answer["data"] or {}
        if data.get("results") is False:
            out[key] = str(data.get("holds") or "")[:200]
    return out

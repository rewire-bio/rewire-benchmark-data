"""Which way is better, for a measure whose concept does not say.

The vocabulary gives most concepts a direction (accuracy is higher, an error is lower). A few say
only what kind of number it is: a proportion, a ratio, a slope. For those the direction is the
paper's ("fraction of hits recovered", "share of reads unassigned"), and without one a result can
never be compared with another (kb/compare/compare.py `ready`). An arrow printed in the heading is
read by the writer; this asks, once per paper, about the headings left with none: one question per
heading of a table or figure, answered from the heading, the caption and what the table's reading
said it holds. Only an answer of higher or lower that quotes words it was shown is kept.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

PROMPT = Path(__file__).with_suffix(".md")
MODEL = "claude-haiku-5-5"
SETTLED = ("higher", "lower")
BY_DESIGN = ("source-defined-measure", "count")  # as kb/compare/compare.py: never compared, so never asked
PER_CALL = 30
CAPTION_CHARS = 600
SCHEMA = {
    "type": "object",
    "properties": {
        "answers": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "integer"},
                    "direction": {"type": "string", "enum": ["higher", "lower", "neither"]},
                    "quote": {"type": "string"},
                },
                "required": ["question", "direction", "quote"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["answers"],
    "additionalProperties": False,
}


def squash(text: str) -> str:
    return "".join(text.split()).casefold()


def heading_of(pred: dict[str, Any]) -> str:
    """The words a value's measure is printed under: its metric label, else its last column label."""
    return str(pred.get("metric") or ["", *(pred.get("column_labels") or [])][-1] or "").strip()


def shown(pred: dict[str, Any]) -> str:
    said = (pred.get("reading") or {}).get("what") or ""
    return " ".join(str(pred.get("caption") or pred.get("context") or said or "").split())[:CAPTION_CHARS]


def open_questions(records: list[dict[str, Any]], preds: dict[str, dict[str, Any]]) -> dict[tuple, list[dict]]:
    """The results with no direction, by (file, table or figure, heading, concept)."""
    groups: dict[tuple, list[dict]] = {}
    for record in records:
        a = record.get("attributes") or {}
        pred = preds.get(a.get("extraction_id") or "")
        if record.get("kind") != "result" or a.get("metric_direction") in SETTLED or a.get("metric") in BY_DESIGN:
            continue
        if pred is None or not heading_of(pred):
            continue
        place = pred.get("table_ref") or pred.get("figure_id") or shown(pred)[:200]
        groups.setdefault((pred.get("file") or "", str(place), heading_of(pred), a["metric"]), []).append(record)
    return groups


def question(title: str, batch: list[tuple[tuple, dict[str, Any]]]) -> str:
    lines = [f"Paper: {title}", ""]
    for n, ((_, _, heading, concept), pred) in enumerate(batch, 1):
        lines += [f"Question {n}: {heading}", f"  filed as: {concept}"]
        if text := shown(pred):
            lines.append(f"  table or figure: {text}")
        labels = " | ".join(str(x) for x in pred.get("labels") or [])
        lines.append(f"  a value printed there: {pred.get('value')}" + (f" (labels: {labels})" if labels else ""))
    return "\n".join(lines)


def asked(
    records: list[dict[str, Any]], extraction: list[dict[str, Any]], title: str, session: Any, model: str = MODEL
) -> tuple[list[dict[str, Any]], int]:
    """The records with the direction the paper gives each open heading, and how many results gained one."""
    preds = {p["pred_id"]: p for p in extraction}
    groups = open_questions(records, preds)
    if not groups:
        return records, 0
    keys = sorted(groups)
    example = {key: preds[groups[key][0]["attributes"]["extraction_id"]] for key in keys}
    settled: dict[str, str] = {}
    for start in range(0, len(keys), PER_CALL):
        batch = [(key, example[key]) for key in keys[start : start + PER_CALL]]
        text = question(title, batch)
        answer = session.ask(
            model, PROMPT.read_text("utf-8"), [{"type": "text", "text": text}], SCHEMA, 0, effort="low", max_tokens=4000
        )
        for row in (answer.get("data") or {}).get("answers", []):
            said = squash(row.get("quote") or "")
            if 1 <= row["question"] <= len(batch) and row["direction"] in SETTLED and said and said in squash(text):
                for record in groups[batch[row["question"] - 1][0]]:
                    settled[record["id"]] = row["direction"]
    out = [
        {**r, "attributes": {**r["attributes"], "metric_direction": settled[r["id"]]}} if r.get("id") in settled else r
        for r in records
    ]
    return out, len(settled)

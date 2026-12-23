"""Which unlinked labels of a paper name a system.

The record writer finds a label beside each value in the place where a table names what was
evaluated. Many such labels are tissues, chromosomes, settings or splits. A label with no record in
the catalogue becomes a model, method, pipeline or service record only when a model, shown the
paper's title and where the label was printed, says it names one.
"""

from __future__ import annotations

from pathlib import Path

MODEL = "claude-haiku-5-5"
KINDS = ("model", "method", "pipeline", "service")
BATCH = 80  # labels in one question
PROMPT = Path(__file__).parent / "prompts" / "systems.md"
SCHEMA = {
    "type": "object", "additionalProperties": False, "required": ["labels"],
    "properties": {"labels": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["label", "is_system", "kind"],
        "properties": {"label": {"type": "string"}, "is_system": {"type": "boolean"},
                       "kind": {"type": "string", "enum": [*KINDS, "none"]}}}}},
}


def question(title: str, batch: list[dict]) -> str:
    lines = [f"Paper title: {title or 'not known'}", "", "Labels:"]
    for item in batch:
        lines.append(f"- label: {item['name']}")
        for where in item.get("where") or []:
            lines.append(f"  printed at: {where}")
        if item.get("beside"):
            lines.append(f"  other labels of the same values: {'; '.join(item['beside'])}")
        if item.get("read"):
            lines.append(f"  a reader of the table took this for the system of these values, from the paper's words: {item['read']}")
    return "\n".join(lines)


def judge(candidates: list[dict], title: str, session, model: str = MODEL) -> dict[str, str]:
    """{label: kind} for the candidates ({"name", "where", "beside"}) that name a system."""
    system = PROMPT.read_text("utf-8")
    kinds: dict[str, str] = {}
    ordered = sorted(candidates, key=lambda c: c["name"])
    for start in range(0, len(ordered), BATCH):
        batch = ordered[start:start + BATCH]
        asked = {c["name"] for c in batch}
        answer = session.ask(model, system, [{"type": "text", "text": question(title, batch)}], SCHEMA, 0,
                             effort="low", max_tokens=16000)
        for row in (answer["data"] or {}).get("labels", []):
            if row["label"] in asked and row["is_system"] and row.get("kind") in KINDS:
                kinds[row["label"]] = row["kind"]
    return kinds

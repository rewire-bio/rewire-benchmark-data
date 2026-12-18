"""Bring evaluation `comparison` objects to the contract's one shape, as a reviewed changes file.

docs/record-contract.md gives `comparison` nine fields, null when unknown. Older batches wrote two,
four, five or seven. A missing field and a null one mean the same to every reader (an unknown field
blocks automatic comparison either way), so filling them changes no meaning, only the shape.

The output is a changes file for `npm run records -- change <review> <batch-dir> --changes <file>`:
one line per changed record with the whole record, the digest it was based on and its new digest.
Records a use-case judgement pins are left out unless `include_pinned` is set, because a change to
a pinned `comparison` withholds the judgement until `npm run use-cases:repin` records it.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator

from kb.format.check import ASSESSMENT_KINDS, COMPARISON_FIELDS
from kb.format.store import record_sha256


def _assessment(record: dict) -> str | None:
    targets = [link["target_id"] for link in record.get("links") or [] if link.get("relation") == "assessment"]
    return targets[0] if len(targets) == 1 else None


def normal_comparison(record: dict, kinds: dict[str, str]) -> dict:
    """Every one of the nine fields: present ones in their place, missing ones appended as null.

    A `protocol_id` that names no record is replaced by the evaluation's assessment link, when
    that link names a protocol, task or benchmark (four MFASS v2 evaluations lost the prefix of
    `rewire-mfass-v2`). Any other value is kept as it is.
    """
    comparison = record["attributes"]["comparison"]
    out = dict(comparison)
    for field in COMPARISON_FIELDS:
        out.setdefault(field, None)
    protocol = out["protocol_id"]
    assessment = _assessment(record)
    if protocol is not None and protocol not in kinds and kinds.get(assessment or "") in ASSESSMENT_KINDS:
        out["protocol_id"] = assessment
    return out


def changes(records: Iterable[dict], pinned: set[str], include_pinned: bool = False) -> Iterator[dict]:
    """A change line for each evaluation whose `comparison` is not in the contract's shape, in id order."""
    records = list(records)
    kinds = {r["id"]: r["kind"] for r in records}
    for record in sorted(records, key=lambda r: r["id"]):
        comparison = record.get("attributes", {}).get("comparison")
        if record.get("kind") != "evaluation" or not isinstance(comparison, dict):
            continue
        if record["id"] in pinned and not include_pinned:
            continue
        normal = normal_comparison(record, kinds)
        if normal == comparison:
            continue
        attributes = {**record["attributes"], "comparison": normal}
        changed = {**record, "attributes": attributes}
        yield {
            "id": record["id"],
            "base_sha256": record_sha256(record),
            "sha256": record_sha256(changed),
            "record": changed,
        }

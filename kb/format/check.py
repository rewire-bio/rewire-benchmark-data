"""Format rules for store records that `npm run records -- check` does not cover.

The TypeScript store check validates the schema, the attribute registry, vocabularies, file
placement, order and provenance. These rules cover the shape of the fields that comparisons rely
on, and are written so the Python pipeline can run them on a record batch before it is added:

  comparison.missing   an evaluation's `comparison` lacks one of the nine fields (null when unknown)
  comparison.unknown   `comparison` holds a key that is neither one of the nine nor `subset`
  comparison.protocol  `comparison.protocol_id` does not name a protocol, task or benchmark record
  evaluation.links     an evaluation without exactly one `system`, `assessment` and `data` link
  result.links         a result without exactly one `evaluation` link
  result.core          a result without one of its core attributes
  result.numeric       `numeric_value` is neither a decimal string nor null
  missing.both         a field has a value and also a reason in `missing_metadata`
  metric.source_defined  a result with metric `source-defined-measure` (a metric the paper defines
                       itself) whose `metric_qualifier` does not start "metric as printed:"
  description.boilerplate  a new result whose description is one of the stock sentences

The whole store is checked against a baseline of counts (a ratchet): a count may fall, never rise.
A batch of new records is checked strictly: any finding fails.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass

COMPARISON_FIELDS = (
    "protocol_id",
    "dataset_version",
    "split",
    "population",
    "inputs",
    "adaptation",
    "metric_implementation",
    "aggregation",
    "budget",
)
COMPARISON_OPTIONAL = ("subset",)
# What `comparison.protocol_id` may name: the assessment, at the level the evaluation was recorded.
ASSESSMENT_KINDS = frozenset({"protocol", "task", "benchmark"})
RESULT_CORE = ("printed_value", "numeric_value", "metric", "metric_direction", "unit", "source_locator")
DECIMAL = re.compile(r"^[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?$")
BOILERPLATE = frozenset(
    {
        "Reported measurement transcribed from the pinned source. Not independently reproduced.",
        "Author-reported score transcribed from the paper's comparison table. Source checked; "
        "not independently reproduced.",
        "Reported value transcribed from the pinned source. Not independently reproduced.",
        "Published comparison value; source checked, not independently reproduced.",
    }
)
RULES = (
    "comparison.missing",
    "comparison.unknown",
    "comparison.protocol",
    "evaluation.links",
    "result.links",
    "result.core",
    "result.numeric",
    "missing.both",
    "metric.source_defined",
    "description.boilerplate",
)
SOURCE_DEFINED = "source-defined-measure"
PRINTED_PREFIX = "metric as printed:"


@dataclass(frozen=True)
class Finding:
    rule: str
    record_id: str
    detail: str


def _count(links: list[dict], relation: str) -> int:
    return sum(1 for link in links if link.get("relation") == relation)


def check_record(record: dict, kinds: dict[str, str], new: bool = False) -> list[Finding]:
    """Findings for one record. `kinds` maps every known record id to its kind."""
    rid, kind = record["id"], record["kind"]
    attrs = record.get("attributes") or {}
    links = record.get("links") or []
    out: list[Finding] = []

    def add(rule: str, detail: str) -> None:
        out.append(Finding(rule, rid, detail))

    missing = attrs.get("missing_metadata") or {}
    for field in sorted(missing):
        if attrs.get(field) is not None:
            add("missing.both", field)

    if kind == "evaluation":
        comparison = attrs.get("comparison")
        if not isinstance(comparison, dict):
            comparison = {}
        absent = [f for f in COMPARISON_FIELDS if f not in comparison]
        if absent:
            add("comparison.missing", ",".join(absent))
        unknown = sorted(set(comparison) - set(COMPARISON_FIELDS) - set(COMPARISON_OPTIONAL))
        if unknown:
            add("comparison.unknown", ",".join(unknown))
        protocol = comparison.get("protocol_id")
        if protocol is not None and kinds.get(protocol) not in ASSESSMENT_KINDS:
            add("comparison.protocol", f"{protocol} is {kinds.get(protocol, 'missing')}")
        wrong = [r for r in ("system", "assessment", "data") if _count(links, r) != 1]
        if wrong:
            add("evaluation.links", ",".join(wrong))

    if kind == "result":
        if _count(links, "evaluation") != 1:
            add("result.links", f"{_count(links, 'evaluation')} evaluation links")
        absent = [f for f in RESULT_CORE if f not in attrs]
        if absent:
            add("result.core", ",".join(absent))
        value = attrs.get("numeric_value")
        if value is not None and not (isinstance(value, str) and DECIMAL.match(value)):
            add("result.numeric", repr(value))
        qualifier = attrs.get("metric_qualifier")
        if attrs.get("metric") == SOURCE_DEFINED and not (
            isinstance(qualifier, str) and qualifier.startswith(PRINTED_PREFIX)
        ):
            add("metric.source_defined", repr(qualifier))
        if new and record.get("description") in BOILERPLATE:
            add("description.boilerplate", record["description"])
    return out


def check_records(records: Iterable[dict], kinds: dict[str, str], new: bool = False) -> list[Finding]:
    return [finding for record in records for finding in check_record(record, kinds, new)]


def counts(findings: Iterable[Finding]) -> dict[str, int]:
    tally = Counter(f.rule for f in findings)
    return {rule: tally.get(rule, 0) for rule in RULES}


def ratchet(current: dict[str, int], baseline: dict[str, int]) -> list[str]:
    """Rules whose count rose above the baseline."""
    return [
        f"{rule}: {current.get(rule, 0)} > baseline {baseline.get(rule, 0)}"
        for rule in RULES
        if current.get(rule, 0) > baseline.get(rule, 0)
    ]

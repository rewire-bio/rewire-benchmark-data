"""Rule R12: the reviewed spellings of a benchmark or a whole resource match any paper's list, which
is safe only while they are unique and the record is not itself a cut of something."""

from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from kb.pipeline.data_records import normal

ROOT = Path(__file__).resolve().parents[3]


def whole(record: dict) -> bool:
    marked = (record.get("attributes") or {}).get("whole_resource") is True
    return record.get("kind") == "benchmark" or (record.get("kind") == "dataset" and marked)


def shared(records: list[dict]) -> dict[str, list[str]]:
    """Normalised names and printed names that more than one benchmark or whole-resource dataset holds."""
    held: dict[str, set[str]] = defaultdict(set)
    for record in filter(whole, records):
        for name in [record.get("name"), *((record.get("attributes") or {}).get("printed_names") or [])]:
            if name:
                held[normal(name)].add(record["id"])
    return {name: sorted(ids) for name, ids in held.items() if len(ids) > 1}


def cuts(records: list[dict]) -> list[str]:
    """Whole-resource datasets that are a part of something or name a split: a cut is not a whole."""
    return sorted(
        r["id"]
        for r in records
        if r.get("kind") == "dataset"
        and whole(r)
        and ((r.get("attributes") or {}).get("split") or any(x["relation"] == "part_of" for x in r.get("links") or []))
    )


def stored(name: str) -> list[dict]:
    return [json.loads(line) for line in (ROOT / f"data/entities/{name}.jsonl").read_text().splitlines() if line]


def test_no_two_benchmarks_share_a_name_or_a_printed_name():
    one = {"id": "b1", "kind": "benchmark", "name": "BEND"}
    two = {"id": "b2", "kind": "benchmark", "name": "BEND 2.0", "attributes": {"printed_names": ["bend"]}}
    assert shared([one, two]) == {normal("BEND"): ["b1", "b2"]} and shared([one, {**two, "attributes": {}}]) == {}
    # a whole-resource dataset counts with the benchmarks; any other dataset may share a name
    data = {"id": "d1", "kind": "dataset", "name": "Bend", "attributes": {"whole_resource": True}}
    assert shared([one, data]) == {"bend": ["b1", "d1"]} and shared([one, {**data, "attributes": {}}]) == {}
    assert shared([*stored("benchmarks"), *stored("datasets")]) == {}


def test_a_whole_resource_is_not_a_part_or_a_split():
    data = {"id": "d1", "kind": "dataset", "name": "ClinVar", "attributes": {"whole_resource": True}}
    part = {**data, "id": "d2", "links": [{"relation": "part_of", "target_id": "d1"}]}
    split = {**data, "id": "d3", "attributes": {"whole_resource": True, "split": "test"}}
    plain = {"id": "d4", "kind": "dataset", "name": "A cut", "links": [{"relation": "part_of", "target_id": "d1"}]}
    assert cuts([data, part, split, plain]) == ["d2", "d3"]
    assert cuts(stored("datasets")) == []

"""Rule R12: a benchmark's reviewed spellings match any paper's list, which is safe only while they are unique."""
from __future__ import annotations

import json
import sys
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

from kb.pipeline.data_records import normal  # noqa: E402


def shared(records: list[dict]) -> dict[str, list[str]]:
    """Normalised names and printed names that more than one benchmark record holds."""
    held: dict[str, set[str]] = defaultdict(set)
    for record in records:
        if record.get("kind") == "benchmark":
            for name in [record.get("name"), *((record.get("attributes") or {}).get("printed_names") or [])]:
                if name:
                    held[normal(name)].add(record["id"])
    return {name: sorted(ids) for name, ids in held.items() if len(ids) > 1}


def test_no_two_benchmarks_share_a_name_or_a_printed_name():
    one = {"id": "b1", "kind": "benchmark", "name": "BEND"}
    two = {"id": "b2", "kind": "benchmark", "name": "BEND 2.0", "attributes": {"printed_names": ["bend"]}}
    assert shared([one, two]) == {normal("BEND"): ["b1", "b2"]} and shared([one, {**two, "attributes": {}}]) == {}
    stored = [json.loads(line) for line in (ROOT / "data/entities/benchmarks.jsonl").read_text().splitlines() if line]
    assert shared(stored) == {}

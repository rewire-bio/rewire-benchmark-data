"""Read the canonical record store and the judgement pins, without the TypeScript tools.

The store layout is described in scripts/omics/records.ts: one JSONL file per entity kind under
data/entities/, evidence kinds sharded under data/evidence/<kind>s/<hex>.jsonl, one provenance line
per record under data/provenance/records/<hex>.jsonl. Every line is one record.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Iterator
from decimal import Decimal
from pathlib import Path


def store_files(root: Path) -> list[Path]:
    """Every record file: entity files, then each evidence kind's shards, in a fixed order."""
    files = sorted((root / "data" / "entities").glob("*.jsonl"))
    files += sorted((root / "data" / "evidence").glob("*/*.jsonl"))
    return files


def read_jsonl(path: Path) -> Iterator[tuple[str, dict]]:
    """Each non-empty line of a JSONL file, raw and parsed."""
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.rstrip("\n")
            if line.strip():
                yield line, json.loads(line)


def read_store(root: Path) -> dict[str, dict]:
    """Every record in the store, by id."""
    return {record["id"]: record for path in store_files(root) for _, record in read_jsonl(path)}


def pinned_ids(records: Iterable[dict]) -> set[str]:
    """Ids of records a use-case judgement pins (`attributes.pins` on claims and use-case records).

    A change to a pinned field withholds the judgement until it is repinned, so migrations leave
    these records alone unless they are repinned in the same reviewed change.
    """
    pinned: set[str] = set()
    for record in records:
        for pin in record.get("attributes", {}).get("pins") or []:
            pinned.add(pin["record_id"])
    return pinned


def js_number(value: float) -> str:
    """A float as JavaScript's Number#toString writes it (ECMA-262 Number::toString).

    Both languages print the shortest digits that round-trip; they differ in where they switch to
    exponent form and how they write it (Python `2e-05`, JavaScript `0.00002`).
    """
    if value != value or value in (float("inf"), float("-inf")):
        return "null"  # JSON.stringify writes NaN and infinities as null
    if value == 0:
        return "0"
    sign = "-" if value < 0 else ""
    digits_tuple = Decimal(repr(abs(value))).normalize().as_tuple()
    digits = "".join(map(str, digits_tuple.digits))
    k = len(digits)
    n = k + int(digits_tuple.exponent)
    if k <= n <= 21:
        body = digits + "0" * (n - k)
    elif 0 < n <= 21:
        body = f"{digits[:n]}.{digits[n:]}"
    elif -6 < n <= 0:
        body = "0." + "0" * (-n) + digits
    else:
        e = n - 1
        mantissa = digits[0] + (f".{digits[1:]}" if k > 1 else "")
        body = f"{mantissa}e{'+' if e > 0 else '-'}{abs(e)}"
    return sign + body


def serialise(value: object) -> str:
    """A value as JSON.stringify writes it: no spaces, keys in input order, JavaScript numbers.

    The store's provenance digest is the SHA-256 of these bytes, so they must match exactly.
    """
    if isinstance(value, dict):
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{serialise(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ",".join(serialise(v) for v in value) + "]"
    if isinstance(value, float):
        return js_number(value)
    return json.dumps(value, ensure_ascii=False)


def record_sha256(record: dict) -> str:
    """The provenance digest of a record (recordSha256 in scripts/omics/records.ts)."""
    return hashlib.sha256(serialise(record).encode("utf-8")).hexdigest()

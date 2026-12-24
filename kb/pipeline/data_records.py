"""Records for the data a paper reports its results on (rules R9 to R11 of docs/spec/archive-and-data.md).

The cast stage lists a paper's benchmarks, datasets and their named parts once (`Cast.data`), and
`cast.measured_on` says which of them each value was measured on. Here each listed entry becomes
one record: the store's own where the store knows the entry by a name the paper prints, a new one
otherwise. A new record's id comes from what the entry is, never from where a paper printed it,
so two papers that name the same dataset write the same record:

    benchmark, dataset   intake-<kind>-<hash of kind, normalised name, version>
    named part           intake-subset-<hash of the parent's record id, normalised part name>

The writer (kb/intake/records.py) asks `Named.of` for each value and links the value's evaluation
to the most specific data record, in place of the subset it otherwise makes per protocol.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Callable
from typing import Any

from kb.pipeline.contracts import DataSource

WHOLE_NAME = 3  # link_match's rank of a known name that is the whole of a label
KINDS = {"benchmark": "benchmark", "dataset": "dataset", "part": "dataset_subset"}
DATA_KINDS = ("dataset", "dataset_subset")
PRINTED_AS = (
    "reported_name",
    "source_dataset_label",
)  # stored attributes that hold a record's name as its paper prints it
# what a run reports of its data list (rule R10)
REPORTED = (
    "data_entries",
    "data_linked",
    "data_made",
    "data_made_named_as_stored",
    "values_on_named_data",
    "values_on_a_benchmark_only",
    "values_unnamed",
)


def normal(name: str) -> str:
    """A name as its lower-case words and numbers: "CAMEO-2022 " and "cameo 2022" are one name."""
    return " ".join(re.findall(r"[a-z0-9]+", name.casefold()))


def short(*parts: str) -> str:
    return hashlib.sha256("\u0000".join(parts).encode()).hexdigest()[:12]


def entry_id(kind: str, name: str, version: str = "") -> str:
    """The id of a benchmark or dataset the pipeline writes (rule R10)."""
    return f"intake-{kind}-{short(kind, normal(name), normal(version))}"


def part_id(parent: str, name: str) -> str:
    """The id of a named part: its parent's record and its own name (rule R10)."""
    return f"intake-subset-{short(parent, normal(name))}"


class Named:
    """The records of one paper's data list, made as values ask for them.

    `candidates(item, catalogue, slot)` is link_match.candidates. `known` holds the store's
    records by id, so that a record another paper already wrote under the same id is added to
    and not written over."""

    def __init__(
        self,
        data: list[DataSource],
        on: dict[str, list[str]],
        catalogue: Any,
        candidates: Callable[..., list],
        source_id: str,
        known: dict[str, dict] | None = None,
    ):
        self.entries = {d.name: d for d in data}
        self.on = on
        self.catalogue = catalogue
        self.candidates = candidates
        self.source_id = source_id
        self.known = known or {}
        self.resolved: dict[str, tuple[str, str]] = {}  # entry name to (record id, record kind)
        self.records: dict[str, dict] = {}  # the records made, by id
        self.linked: set[str] = set()  # entries the store already holds
        self.above: dict[str, set[str]] | None = None  # stored data record to the records it belongs to
        self.names: list[tuple[bool, str, dict]] | None = None  # the store's data and benchmark names, read once
        self.counts = {"values_on_named_data": 0, "values_on_a_benchmark_only": 0, "values_unnamed": 0}

    def stored(self, entry: DataSource, within: str | None = None) -> str | None:
        """The store's record of an entry: one whose name is the whole of a name the paper prints.
        A part is matched by its own name only: its short spellings ("Stability", "test") mean
        that part inside its whole, and something else in the store at large. The paper's own
        records count, unlike in the link stage: a record it wrote before is the same data."""
        slot = "benchmark" if entry.kind == "benchmark" else "dataset"
        printed = [] if entry.kind == "part" else entry.printed
        item = {"labels": [entry.name, *printed], "locator": "", "paper_title": "", "paper": ""}
        # the store's kind stands where the paper's list calls a stored dataset a benchmark, or the reverse
        other = [] if entry.kind == "part" else ["dataset" if slot == "benchmark" else "benchmark"]
        wanted = {normal(x) for x in item["labels"]}
        for place in [slot, *other]:
            for rank, entity, _ in self.candidates(item, self.catalogue, place):
                # the catalogue also knows a record by its name as printed: that is held to the scope below
                if rank[0] < WHOLE_NAME:
                    continue
                stored = self.catalogue.store.records[entity]
                if normal(stored.get("name") or "") in wanted or self.in_scope(stored, within):
                    return entity
        # A stored record under the name it holds as printed (rule R12). A data record is often one
        # paper's or one benchmark's cut of the data, so its printed name matches only for a paper
        # that is a source of the record, or where the list places the name under what the record
        # belongs to. A benchmark's `printed_names`, and those of a dataset marked as a whole
        # resource, are reviewed spellings of the thing itself and stand in any paper's list.
        for record_id in sorted(self.known):
            record = self.known[record_id]
            if record.get("kind") not in ((slot,) if slot == "benchmark" else DATA_KINDS):
                continue
            attributes = record.get("attributes") or {}
            reviewed = {normal(x) for x in attributes.get("printed_names") or []}
            whole = record["kind"] == "benchmark" or (
                record["kind"] == "dataset" and attributes.get("whole_resource") is True and entry.kind == "dataset"
            )
            if whole and wanted & reviewed:
                return record_id
            held = {normal(attributes[k]) for k in PRINTED_AS if isinstance(attributes.get(k), str)}
            if wanted & (held | reviewed) and self.in_scope(record, within):
                return record_id
        return None

    def in_scope(self, record: dict, within: str | None) -> bool:
        """Whether a stored record's printed name may stand for a name on this paper's list: the
        paper is a source of the record, or the list places the name under `within`, a record the
        stored one belongs to (its own part_of or used_in, or what its stored evaluations are
        assessed on, and the benchmark that is part of)."""
        if self.source_id in (record.get("source_ids") or ()):
            return True
        if not within:
            return False
        if self.above is None:
            self.above = {}
            for r in self.known.values():
                if r.get("kind") in DATA_KINDS:
                    wholes = [x["target_id"] for x in r.get("links") or [] if x["relation"] in ("part_of", "used_in")]
                    self.above.setdefault(r["id"], set()).update(wholes)
                elif r.get("kind") == "evaluation" and (data := target(r, "data")) and (on := target(r, "assessment")):
                    over = [
                        x["target_id"]
                        for x in (self.known.get(on) or {}).get("links") or []
                        if x["relation"] == "part_of"
                    ]
                    self.above.setdefault(data, set()).update([on, *over])
        return within in self.above.get(record["id"], ())

    def also_stored(self, record: dict) -> list[dict]:
        """The store's records of the same group whose name holds this made record's name as whole
        words, or begins with it written together ("CAMEO2022, 183 proteins"): likely the same
        data under a longer name. The writer does not guess; a person joins them."""
        if self.names is None:
            self.names = [
                (r.get("kind") == "benchmark", f" {normal(r.get('name') or '')} ", r)
                for r in self.known.values()
                if r.get("kind") in ("benchmark", *DATA_KINDS)
            ]
        name = normal(record["name"])
        joined = name.replace(" ", "")
        return [
            {"made": record["id"], "name": record["name"], "stored": other["id"], "stored_name": other.get("name")}
            for benchmark, stored, other in self.names
            if benchmark == (record["kind"] == "benchmark")
            and other["id"] != record["id"]
            and (f" {name} " in stored or (len(joined) >= 4 and stored.replace(" ", "").startswith(joined)))
        ]

    def second_copies(self, made: list[dict], limit: int = 5) -> list[dict]:
        """For the run report: each made record the store may already hold, with up to `limit` such records."""
        out = []
        for record in made:
            pairs = self.also_stored(record)
            if pairs:
                out.append(
                    {
                        "kind": record["kind"],
                        "name": record["name"],
                        "made": record["id"],
                        "why": "the store holds this name inside the name of another record",
                        "stored": [{"id": p["stored"], "name": p["stored_name"]} for p in pairs[:limit]],
                    }
                )
        return out

    def record(self, name: str, seen: frozenset[str] = frozenset()) -> tuple[str, str]:
        """The record of a listed name, as (id, kind): matched in the store first, else made, its
        whole before it. A parent the list does not hold is a dataset of that name."""
        if name in self.resolved:
            return self.resolved[name]
        entry = self.entries.get(name) or DataSource(name=name, kind="dataset")
        kind = KINDS.get(entry.kind, "dataset")
        whole = entry.part_of.strip() if kind == "dataset_subset" else ""
        above = self.record(whole, seen | {name}) if whole and whole != name and whole not in seen else None
        found = self.stored(entry, above[0] if above else None)
        if found:
            self.linked.add(name)
            kind = self.known[found]["kind"] if found in self.known else self.catalogue.store.records[found]["kind"]
            self.resolved[name] = (found, kind)
            return self.resolved[name]
        links: list[dict] = []
        if above:
            parent, parent_kind = above
            record_id = part_id(parent, entry.name)
            # a part belongs to data of its own group (rule R9); under a benchmark it is data used
            # in it, which keeps a benchmark made here public as long as the part is (rule R11)
            links = [{"relation": "part_of" if parent_kind in DATA_KINDS else "used_in", "target_id": parent}]
        else:
            # a part whose whole the paper does not name stands as a dataset of its own
            kind = "dataset" if kind == "dataset_subset" else kind
            record_id = entry_id(kind, entry.name, entry.version)
        self.records[record_id] = self.written(record_id, kind, entry, links)
        self.resolved[name] = (record_id, kind)
        return self.resolved[name]

    def written(self, record_id: str, kind: str, entry: DataSource, links: list[dict]) -> dict:
        before = self.known.get(record_id)
        if before:
            # another paper wrote this record: this paper adds itself and the spellings it prints
            attributes = dict(before.get("attributes") or {})
            spelled = list(dict.fromkeys([*(attributes.get("printed_names") or []), *entry.printed]))
            if spelled:
                attributes["printed_names"] = spelled
            sources = list(dict.fromkeys([*(before.get("source_ids") or []), self.source_id]))
            return {**before, "source_ids": sources, "attributes": attributes}
        what = entry.what.strip().rstrip(".")
        described = f"{what}." if what else f"Named in {self.source_id} as data its results were measured on."
        cited = entry.citation.strip()
        missing = {} if cited else {"citation": {"reason": "unreported"}}
        if kind == "dataset":
            missing["accession"] = {"reason": "unextracted"}
        return {
            "id": record_id,
            "kind": kind,
            "name": entry.name[:500],
            "description": described[:500],
            "status": "needs_review",
            "facets": {},
            "source_ids": [self.source_id],
            "links": links,
            "attributes": {
                **({"printed_names": list(dict.fromkeys(entry.printed))} if entry.printed else {}),
                **({"citation": cited[:500]} if cited else {}),
                "introduced_by_source": bool(entry.own),
                **({"version": entry.version[:100]} if entry.version else {}),
                "missing_metadata": missing,
            },
        }

    def of(self, pred: dict) -> dict | None:
        """What a value was measured on: {"data": the most specific data record or None,
        "benchmark": a benchmark it names or None, "subset" or "split": the part's name, "version":
        the version the paper prints, "within": the data records above it}. None when
        the list names nothing for the value."""
        names = self.on.get(pred["pred_id"]) or []
        if not names:
            self.counts["values_unnamed"] += 1
            return None
        found = [(name, *self.record(name)) for name in names]
        data = next(((name, rid, kind) for name, rid, kind in found if kind in DATA_KINDS), None)
        benchmark = next((rid for _, rid, kind in found if kind == "benchmark"), None)
        self.counts["values_on_named_data" if data else "values_on_a_benchmark_only"] += 1
        part = self.entries.get(data[0]) if data and data[2] == "dataset_subset" else None
        divides = part.name if part and part.split else None
        if divides:
            # a value named on a division and on other data is measured on that data, under that
            # division: "random split" says how the data was cut, the other name says which data
            above, at = set(), part
            while at and at.part_of and at.part_of not in above:
                above.add(at.part_of)
                at = self.entries.get(at.part_of)
            other = (
                (n, r, k)
                for n, r, k in found
                if k in DATA_KINDS and n not in above and not getattr(self.entries.get(n), "split", False)
            )
            data = next(other, data)
        versions = [
            v for name, _, kind in found if kind in DATA_KINDS and (v := getattr(self.entries.get(name), "version", ""))
        ]
        return {
            "data": data[1] if data else None,
            "benchmark": benchmark,
            # a part that divides its whole is the split of the comparison, any other part its subset
            "subset": data[0] if data and data[2] == "dataset_subset" and data[0] != divides else None,
            "split": divides,
            "version": versions[0] if versions else None,
            # the data records the named one lies within: a dataset the link stage found among them agrees
            "within": [rid for _, rid, kind in found if kind in DATA_KINDS and (not data or rid != data[1])],
        }

    def summary(self) -> dict[str, int]:
        """What a run reports: entries linked to a store record, records made, values left unnamed."""
        return {
            "data_entries": len(self.entries),
            "data_linked": len(self.linked),
            "data_made": len(self.records),
            # made records the store holds under the same name inside a longer one: likely second copies
            "data_made_named_as_stored": sum(bool(self.also_stored(r)) for r in self.records.values()),
            **self.counts,
        }


def target(record: dict, relation: str) -> str | None:
    return next((x["target_id"] for x in record.get("links") or [] if x["relation"] == relation), None)


def kept_whole(
    records: list[dict], moved_to: dict[str, list[str]], stored: dict[str, dict]
) -> tuple[list[dict], list[dict]]:
    """A reviewed evaluation of the store keeps one target (rule R10). `moved_to` gives, for each
    pinned evaluation of the paper, the rebuilt results its results were found as
    (kb/compare/compare.py). Where those sit under evaluations of one system and one assessment
    that differ only in the data the paper's list named, they go under one evaluation again, on
    the data the stored evaluation links; `subset`, `split` and `dataset_version` stay only if all
    of them had the same. What the list said is not thrown away: each such evaluation is returned as
    {"evaluation", "data": {data record: results on it}} for the compare report."""
    by_id = {r["id"]: r for r in records}
    mixes: list[dict] = []
    for old_id, results in sorted(moved_to.items()):
        found = [by_id[r] for r in dict.fromkeys(results) if r in by_id and target(by_id[r], "evaluation") in by_id]
        under = list(dict.fromkeys(target(r, "evaluation") for r in found))
        evaluations = [by_id[e] for e in under]
        same = {(target(e, "system"), target(e, "assessment")) for e in evaluations}
        held = target(stored.get(old_id) or {}, "data")
        if len({target(e, "data") for e in evaluations}) < 2 or len(same) != 1 or not held:
            continue
        on: dict[str, int] = {}
        for r in found:
            data = str(target(by_id[target(r, "evaluation")], "data"))
            on[data] = on.get(data, 0) + 1
        first = evaluations[0]
        whole_id = f"{first['id'].rsplit('-', 1)[0]}-{short(*map(str, next(iter(same))), held)}"
        # what the list printed of the data stays only where every one of them had the same
        before = [(e.get("attributes") or {}).get("comparison", {}) for e in evaluations]
        comparison = dict(before[0])
        for field in ("subset", "split", "dataset_version"):
            if len({c.get(field) for c in before}) > 1:
                comparison[field] = None
        if comparison.get("subset") is None:
            comparison.pop("subset", None)
        by_id[whole_id] = {
            **first,
            "id": whole_id,
            "links": [
                x if x["relation"] != "data" else {"relation": "data", "target_id": held} for x in first["links"]
            ],
            "attributes": {**(first.get("attributes") or {}), "comparison": comparison},
        }
        for r in found:
            moved = [
                x if x["relation"] != "evaluation" else {"relation": "evaluation", "target_id": whole_id}
                for x in r["links"]
            ]
            by_id[r["id"]] = {**r, "links": moved}
        mixes.append({"evaluation": old_id, "data": dict(sorted(on.items()))})
    if not mixes:
        return records, []
    left = {target(r, "evaluation") for r in by_id.values() if r["kind"] == "result"}
    return [r for r in by_id.values() if r["kind"] != "evaluation" or r["id"] in left], mixes


def used(records: list[dict], made: dict[str, dict], writer: str) -> list[dict]:
    """The made records a batch rests on: those its records link to, and the wholes above them."""
    todo = [x["target_id"] for r in records for x in r.get("links") or []]
    out: dict[str, dict] = {}
    while todo:
        cur = todo.pop()
        if cur in made and cur not in out:
            record = made[cur]
            attributes = {"promoted_by": f"{writer} from the paper's list of its data", **record["attributes"]}
            out[cur] = {**record, "attributes": attributes}
            todo += [x["target_id"] for x in record["links"]]
    return [out[k] for k in sorted(out)]


def without_whole(records: list[dict], known: dict[str, dict]) -> list[str]:
    """Evaluations of a batch whose data rests on a record that is neither in the batch nor in the
    store: the data record itself, or a whole above it. Such an evaluation would fall out of the
    public set with the part (rule R11), so a batch must have none."""
    by_id = {r["id"]: r for r in records}
    out = []
    for record in records:
        if record["kind"] != "evaluation":
            continue
        todo = [x["target_id"] for x in record.get("links") or [] if x["relation"] == "data"]
        seen: set[str] = set()
        while todo:
            cur = todo.pop()
            if cur not in by_id and cur not in known:
                out.append(record["id"])
                break
            if cur not in seen:
                seen.add(cur)
                todo += [
                    x["target_id"]
                    for x in (by_id.get(cur) or {}).get("links") or []
                    if x["relation"] in ("part_of", "used_in")
                ]
    return out

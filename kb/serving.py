"""Write the prepared release SQLite file from kb.sqlite and release metadata.

Usage:
  python3 kb/serving.py --db kb/build/kb.sqlite --release-dir public/omics/releases/<id> --discrepancies <file> --out <file>

Produces the same contract 3.5 SQLite schema and row contents as
scripts/serving/sqlite.ts, reading records from kb.sqlite and release-bound
artifacts (manifest.json, use-cases.json, research-*.json, audit-*.json) from
--release-dir.
"""
from __future__ import annotations

import argparse
import base64
import gzip
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import time
import unicodedata
from collections import defaultdict
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote

KB_DIR = Path(__file__).resolve().parent
sys.path.insert(0, str(KB_DIR))
from discrepancies import js_string  # noqa: E402
from migrate import COLUMNS, TABLE_OF  # noqa: E402
from queries import public_ids  # noqa: E402

PREPARED_CONTRACT_VERSION = "3.5"

ENTITY_KINDS = (
    "model", "method", "configuration", "pipeline", "service",
    "benchmark", "task", "protocol", "evaluator",
    "dataset", "dataset_subset", "baseline", "evaluation",
    "result", "source", "claim", "use_case",
)
ENTITY_KIND_RANK = {k: i for i, k in enumerate(ENTITY_KINDS)}
MODEL_SUBJECT_KINDS = frozenset({"model", "method", "configuration", "pipeline", "service"})
BENCHMARK_SUBJECT_KINDS = frozenset({"benchmark", "task", "protocol", "evaluator"})
DATASET_SUBJECT_KINDS = frozenset({"dataset", "dataset_subset"})

REFERENCE_STRIP_KEYS = frozenset({
    "profile", "comparison_panels", "run_guide", "run_recipes",
    "benchmark_research", "checkpoints", "benchmark_tasks",
})

EVIDENCE_SOURCE_FIELDS = (
    "source_title", "source_url", "source_doi", "source_version", "artifact_url",
    "artifact_sha256", "hash_scope", "artifact_format", "artifact_member",
    "source_concerns", "retrieved_at",
)
EVIDENCE_DERIVED_FIELDS = frozenset({
    "row_id", "release_id", "record_id", "record_kind", "record_name",
    "record_status", "value", *EVIDENCE_SOURCE_FIELDS,
})
EVIDENCE_COLUMNS = [
    "row_id", "release_id", "record_id", "record_kind", "record_name",
    "field_path", "property", "value", "value_json", "evidence_scope",
    "review_status", "record_status", "evidence_origin", "claim_id",
    "claimed_value_json", "claim_record_status", "source_id", "source_title",
    "source_url", "source_doi", "source_version", "source_locator",
    "artifact_url", "artifact_sha256", "hash_scope", "artifact_format",
    "artifact_member", "locator_scope", "source_concerns", "retrieved_at",
    "review_method", "review_date", "review_note",
    "extraction_artifact_url", "extraction_artifact_sha256",
]
EVIDENCE_STORED = [c for c in EVIDENCE_COLUMNS if c not in EVIDENCE_DERIVED_FIELDS]

# Ordering for Intl.Collator("en", { numeric: true }) punctuation/symbol primary weights.
_PUNCT_ORDER = " _-‐‑–—,;:!?.。·'’\"()[]{}@*/\\&#%†‡′`^→↑↓∆+×<=>|~−∗≤≥⋆$"
_PUNCT_RANK = {c: i for i, c in enumerate(_PUNCT_ORDER)}

_MISSING_TEXT_RE = re.compile(r"^(unknown|unreported|unextracted|unavailable|not[ _](reported|applicable|yet_extracted).*)$")
_ADMIN_FIELD_RE = re.compile(
    r"^(id|kind|status|facets|source_ids)(\.|$)|"
    r"^attributes\.(legacy_|historical_|missing_metadata|metadata_review_scope|review|scope_decision|entity_classification)"
)
_FACT_PATH_RE = re.compile(r"\.profile\.facts\.\d+\.value$")

_JSON_STR = json.encoder.encode_basestring


def _js_dict_items(val: dict[str, Any]) -> Any:
    if not any(k and "0" <= k[0] <= "9" for k in val):
        return val.items()
    indices: list[tuple[int, str, Any]] = []
    rest: list[tuple[str, Any]] = []
    for k, v in val.items():
        if k == "0":
            indices.append((0, k, v))
        elif k and "1" <= k[0] <= "9" and k.isascii() and k.isdigit() and (n := int(k)) < 4294967295:
            indices.append((n, k, v))
        else:
            rest.append((k, v))
    if not indices:
        return val.items()
    indices.sort(key=lambda item: item[0])
    return [(k, v) for _, k, v in indices] + rest


MAX_SAFE_INTEGER = 2**53 - 1


class UnsafeIntegerError(ValueError):
    """An integer JavaScript cannot hold exactly; the TypeScript builder would print it rounded."""


def js_dumps(val: Any) -> str:
    """Serialize to compact JSON matching JavaScript JSON.stringify key order and number formatting."""
    t = type(val)
    if t is str:
        return _JSON_STR(val)
    if t is int:
        if -MAX_SAFE_INTEGER <= val <= MAX_SAFE_INTEGER:
            return str(val)
        raise UnsafeIntegerError(f"integer {val} is beyond 2^53 - 1, which JavaScript cannot hold exactly")
    if t is bool:
        return "true" if val else "false"
    if val is None:
        return "null"
    if t is float:
        # JSON.stringify writes NaN and both infinities as null.
        if math.isnan(val) or math.isinf(val):
            return "null"
        return js_string(val)
    if t is dict:
        if not val:
            return "{}"
        return "{" + ",".join(f"{_JSON_STR(k)}:{js_dumps(v)}" for k, v in _js_dict_items(val)) + "}"
    if t is list:
        if not val:
            return "[]"
        return "[" + ",".join(js_dumps(v) for v in val) + "]"
    return json.dumps(val, ensure_ascii=False, separators=(",", ":"))


def js_text(val: Any) -> str:
    """Match evidence-table.ts / serving-codec.ts text() helper."""
    if isinstance(val, str):
        return val
    if val is None:
        return ""
    return js_dumps(val)


def gz_json(val: Any) -> bytes:
    return gzip.compress(js_dumps(val).encode("utf-8"), compresslevel=9, mtime=0)


def gz_raw(text: str) -> bytes:
    return gzip.compress(text.encode("utf-8"), compresslevel=9, mtime=0)


def _utf16_key(s: str) -> bytes:
    return s.encode("utf-16-be")


def _canonical_json_sort(val: Any) -> str:
    """Match evidence-table.ts canonical() which recursively sorts dict keys with JS sort()."""
    if isinstance(val, list):
        return "[" + ",".join(_canonical_json_sort(x) for x in val) + "]"
    if isinstance(val, dict):
        keys = sorted(val.keys(), key=_utf16_key)
        return "{" + ",".join(f"{_JSON_STR(k)}:{_canonical_json_sort(val[k])}" for k in keys) + "}"
    if val is None:
        return "null"
    return js_dumps(val)


def _use_case_canonical(val: Any) -> Any:
    if isinstance(val, list):
        return [_use_case_canonical(x) for x in val]
    if isinstance(val, dict):
        return {k: _use_case_canonical(val[k]) for k in sorted(val.keys(), key=locale_key_simple)}
    return val


def _use_case_hash(val: Any) -> str:
    return hashlib.sha256(js_dumps(_use_case_canonical(val)).encode("utf-8")).hexdigest()


def _b64url(text: str) -> str:
    return base64.urlsafe_b64encode(text.encode("utf-8")).decode("ascii").rstrip("=")


def encode_uri_component(s: str) -> str:
    return quote(s, safe="-_.!~*'()")


@lru_cache(maxsize=200_000)
def _char_uca(ch: str) -> tuple[tuple[int, int], tuple[int, int]]:
    cat = unicodedata.category(ch)
    if ch in _PUNCT_RANK:
        return (1, _PUNCT_RANK[ch]), (0, ord(ch))
    if cat[0] in ("Z", "P", "S"):
        return (1, len(_PUNCT_RANK) + ord(ch)), (0, ord(ch))
    lower = ch.lower()
    group = 3 if "a" <= lower <= "z" else 4
    return (group, ord(lower)), (0 if ch.islower() else 1, ord(ch))


@lru_cache(maxsize=100_000)
def locale_key_simple(s: str) -> tuple:
    """Match Intl.Collator('en') without numeric collation (localeCompare)."""
    norm = unicodedata.normalize("NFKD", s)
    primary: list[tuple[int, int]] = []
    secondary: list[tuple[int, ...]] = []
    tertiary: list[tuple[int, int]] = []
    for ch in norm:
        if unicodedata.combining(ch):
            if secondary:
                secondary[-1] = secondary[-1] + (ord(ch),)
            continue
        if "0" <= ch <= "9":
            primary.append((2, int(ch)))
            secondary.append(())
            tertiary.append((0, ord(ch)))
            continue
        p, t = _char_uca(ch)
        primary.append(p)
        secondary.append(())
        tertiary.append(t)
    return (primary, secondary, tertiary)


@lru_cache(maxsize=100_000)
def collator_key_numeric(s: str) -> tuple:
    """Match new Intl.Collator('en', { numeric: true })."""
    norm = unicodedata.normalize("NFKD", s)
    primary: list[tuple[int, int]] = []
    secondary: list[tuple[int, ...]] = []
    tertiary: list[tuple[int, int]] = []
    i = 0
    n = len(norm)
    while i < n:
        ch = norm[i]
        if unicodedata.combining(ch):
            if secondary:
                secondary[-1] = secondary[-1] + (ord(ch),)
            i += 1
            continue
        if "0" <= ch <= "9":
            j = i
            while j < n and "0" <= norm[j] <= "9":
                j += 1
            primary.append((2, int(norm[i:j])))
            secondary.append(())
            tertiary.append((0, -(j - i)))
            i = j
            continue
        i += 1
        p, t = _char_uca(ch)
        primary.append(p)
        secondary.append(())
        tertiary.append(t)
    return (primary, secondary, tertiary)


def record_reference(rec: dict[str, Any]) -> dict[str, Any]:
    attrs = rec["attributes"]
    if not any(k in attrs for k in REFERENCE_STRIP_KEYS):
        return rec
    return {**rec, "attributes": {k: v for k, v in attrs.items() if k not in REFERENCE_STRIP_KEYS}}


def load_public_records(db_path: Path) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
    db = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
    try:
        raw_rows = db.execute(
            "SELECT id, kind, name, description, status, facets, attribute_order, extra, top_extra FROM record"
        ).fetchall()
        sources_rows = db.execute("SELECT record_id, source_id FROM record_source ORDER BY record_id, position").fetchall()
        links_rows = db.execute("SELECT from_id, relation, to_id, extra FROM link ORDER BY from_id, position").fetchall()

        pub = public_ids(
            [(r[0], r[1], r[2], r[4]) for r in raw_rows],
            sources_rows,
            [(r[0], r[1], r[2]) for r in links_rows],
        )

        sources_by_id: dict[str, list[str]] = defaultdict(list)
        for rid, sid in sources_rows:
            if rid in pub:
                sources_by_id[rid].append(sid)

        links_by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for fid, rel, tid, extra in links_rows:
            if fid in pub:
                link: dict[str, Any] = {"relation": rel, "target_id": tid}
                if extra:
                    link.update(json.loads(extra))
                links_by_id[fid].append(link)

        typed_by_id: dict[str, dict[str, Any]] = {}
        for table, cols in COLUMNS.items():
            col_names = ", ".join(c for _, c, _ in cols)
            for row in db.execute(f"SELECT id, {col_names} FROM {table}"):
                rid = row[0]
                if rid not in pub:
                    continue
                d: dict[str, Any] = {}
                for (attr, _, _), val in zip(cols, row[1:]):
                    if val is not None:
                        d[attr] = json.loads(val[1:]) if isinstance(val, str) and val.startswith("\x00") else val
                typed_by_id[rid] = d
    finally:
        db.close()

    records: list[dict[str, Any]] = []
    for rid, kind, name, desc, status, facets, order_json, extra_json, top_extra_json in raw_rows:
        if rid not in pub:
            continue
        values = json.loads(extra_json)
        values.update(typed_by_id[rid])
        rec: dict[str, Any] = {"id": rid, "kind": kind}
        if name is not None:
            rec["name"] = name
        if desc is not None:
            rec["description"] = desc
        if status is not None:
            rec["status"] = status
        if facets is not None:
            rec["facets"] = json.loads(facets)
        rec["source_ids"] = sources_by_id.get(rid, [])
        rec["links"] = links_by_id.get(rid, [])
        rec["attributes"] = {k: values[k] for k in json.loads(order_json)}
        if top_extra_json:
            rec.update(json.loads(top_extra_json))
        records.append(rec)

    records.sort(key=lambda r: r["id"])
    for rec in records:
        check_safe_integers(rec["id"], rec)
    by_id = {r["id"]: r for r in records}
    return records, by_id


def check_safe_integers(record_id: str, val: Any, path: str = "") -> None:
    """Refuse a record holding an integer JavaScript would round, naming the record and field."""
    t = type(val)
    if t is int:
        if not -MAX_SAFE_INTEGER <= val <= MAX_SAFE_INTEGER:
            raise UnsafeIntegerError(
                f"Record {record_id} has integer {val} at {path or '(top level)'}, beyond 2^53 - 1; "
                "JavaScript cannot hold it exactly, so store it as a string"
            )
    elif t is dict:
        for k, v in val.items():
            check_safe_integers(record_id, v, f"{path}.{k}" if path else k)
    elif t is list:
        for i, v in enumerate(val):
            check_safe_integers(record_id, v, f"{path}.{i}" if path else str(i))


def _concern_entries(source: dict[str, Any] | None) -> list[dict[str, Any]]:
    if not source:
        return []
    val = source["attributes"].get("evidence_concerns")
    if not isinstance(val, list):
        return []
    out: list[dict[str, Any]] = []
    for e in val:
        if isinstance(e, str):
            if e.strip():
                out.append({"message": e})
        elif isinstance(e, dict):
            out.append(e)
    return out


def _concern_scope(entry: dict[str, Any]) -> list[str] | None:
    applies = entry.get("applies_to")
    if isinstance(applies, list) and applies:
        return [str(x) for x in applies]
    return None


def source_wide_concern(source: dict[str, Any] | None) -> bool:
    return any(_concern_scope(e) is None for e in _concern_entries(source))


def concern_targets(records: list[dict[str, Any]]) -> set[str]:
    ids: set[str] = set()
    for r in records:
        if r["kind"] == "source":
            for e in _concern_entries(r):
                for tid in _concern_scope(e) or ():
                    ids.add(tid)
    return ids


def evidence_path(
    result: dict[str, Any] | None,
    evaluation: dict[str, Any] | None,
    assessments: list[dict[str, Any] | None],
) -> list[str]:
    out: list[str] = []
    if result:
        out.append(result["id"])
    if evaluation:
        out.append(evaluation["id"])
        for l in evaluation["links"]:
            if l["relation"] in ("system", "assessment", "data"):
                out.append(l["target_id"])
    for a in assessments:
        if a:
            for l in a["links"]:
                if l["relation"] == "part_of":
                    out.append(l["target_id"])
    return out


def _profile_sources(value: Any) -> list[str]:
    if isinstance(value, list):
        out: list[str] = []
        for child in value:
            out.extend(_profile_sources(child))
        return out
    if not isinstance(value, dict):
        return []
    out = []
    for key, child in value.items():
        if key in ("source_ids", "summary_source_ids") and isinstance(child, list):
            for sid in child:
                if isinstance(sid, str):
                    out.append(sid)
        else:
            out.extend(_profile_sources(child))
    return out


class CatalogueEngine:
    """Python reproduction of shared/omics/catalogue-query.ts outputs needed by the serving file."""

    def __init__(self, records: list[dict[str, Any]], by_id: dict[str, dict[str, Any]], release_id: str) -> None:
        self.records = records
        self.by_id = by_id
        self.release_id = release_id
        self.concerned = concern_targets(records)

        self.reverse: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for rec in records:
            for link in rec["links"]:
                self.reverse[link["target_id"]].append({"relation": link["relation"], "record": rec})

        self.association_claims: set[str] = set()
        for rec in records:
            if (
                rec["kind"] == "claim"
                and rec["status"] in ("source_checked", "reproduced")
                and rec["source_ids"]
                and bool(rec["attributes"].get("source_locator"))
            ):
                field = str(rec["attributes"].get("field"))
                for link in rec["links"]:
                    if link["relation"] == "subject":
                        self.association_claims.add(f"{link['target_id']}|{field}")

        self.rows: list[dict[str, Any]] = []
        self.rows_by_id: dict[str, dict[str, Any]] = {}
        for rec in records:
            if rec["kind"] != "result":
                continue
            ev_list = self.linked(rec, "evaluation")
            evaluation = ev_list[0] if ev_list else None
            subjects = self.linked(evaluation, "system")
            assessments = self.linked(evaluation, "assessment")
            datasets = self.linked(evaluation, "data")
            row = {
                "result": rec,
                "evaluation": evaluation,
                "models": subjects,
                "benchmarks": assessments,
                "methods": [r for r in subjects if r["kind"] == "method"],
                "configurations": [r for r in subjects if r["kind"] == "configuration"],
                "pipelines": [r for r in subjects if r["kind"] == "pipeline"],
                "services": [r for r in subjects if r["kind"] == "service"],
                "tasks": [r for r in assessments if r["kind"] == "task"],
                "protocols": [r for r in assessments if r["kind"] == "protocol"],
                "evaluators": [r for r in assessments if r["kind"] == "evaluator"],
                "datasets": datasets,
                "dataset_subsets": [r for r in datasets if r["kind"] == "dataset_subset"],
                "sources": self.sources_for(rec, evaluation),
                "origin": str((evaluation["attributes"].get("origin") if evaluation else None) or "unreported"),
                "review_status": rec["status"],
            }
            self.rows.append(row)
            self.rows_by_id[rec["id"]] = row

        self.visible_records = [
            r for r in records
            if not any(l["relation"] == "alias_of" and self.verified_association(r, l) for l in r["links"])
        ]

        self.row_index: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in self.rows:
            ev = row["evaluation"]
            direct: list[str] = [row["result"]["id"]]
            if ev:
                direct.append(ev["id"])
            direct.extend(r["id"] for r in row["models"])
            direct.extend(r["id"] for r in row["benchmarks"])
            direct.extend(r["id"] for r in row["datasets"])
            direct.extend(r["id"] for r in self.linked(ev, "baseline"))
            seen_anc: set[str] = set()
            for did in direct:
                self._collect_ancestors(did, seen_anc, 0)
            for aid in seen_anc:
                self.row_index[aid].append(row)

        alias_neighbors: dict[str, set[str]] = defaultdict(set)
        for rec in records:
            for link in rec["links"]:
                if link["relation"] == "alias_of" and self.verified_association(rec, link):
                    alias_neighbors[rec["id"]].add(link["target_id"])
                    alias_neighbors[link["target_id"]].add(rec["id"])
        visited_aliases: set[str] = set()
        for aid in alias_neighbors:
            if aid in visited_aliases:
                continue
            component: list[str] = []
            pending = [aid]
            while pending:
                cur = pending.pop()
                if cur in visited_aliases:
                    continue
                visited_aliases.add(cur)
                component.append(cur)
                pending.extend(alias_neighbors[cur])
            merged: dict[str, dict[str, Any]] = {}
            for member in component:
                for row in self.row_index.get(member, ()):
                    merged[row["result"]["id"]] = row
            shared = sorted(merged.values(), key=lambda r: r["result"]["id"])
            for member in component:
                self.row_index[member] = shared

    def linked(self, rec: dict[str, Any] | None, relation: str) -> list[dict[str, Any]]:
        if not rec:
            return []
        out = []
        for l in rec["links"]:
            if l["relation"] == relation:
                t = self.by_id.get(l["target_id"])
                if t is not None:
                    out.append(t)
        return out

    def sources_for(self, *items: dict[str, Any] | None) -> list[dict[str, Any]]:
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for item in items:
            if not item:
                continue
            attrs = item["attributes"]
            candidates = list(item["source_ids"])
            if "profile" in attrs:
                candidates.extend(_profile_sources(attrs["profile"]))
            if "run_guide" in attrs:
                candidates.extend(_profile_sources(attrs["run_guide"]))
            for sid in candidates:
                if sid in seen:
                    continue
                seen.add(sid)
                src = self.by_id.get(sid)
                if src and src["kind"] == "source":
                    out.append(src)
        return out

    def verified_association(self, rec: dict[str, Any], link: dict[str, Any]) -> bool:
        target = self.by_id.get(link["target_id"])
        if not target:
            return False
        if f"{rec['id']}|links:{link['relation']}:{link['target_id']}" not in self.association_claims:
            return False
        rel = link["relation"]
        if rel == "alias_of":
            return rec["kind"] in MODEL_SUBJECT_KINDS and rec["kind"] == target["kind"]
        if rel in ("family", "variant_of", "configuration_of"):
            return rec["kind"] in MODEL_SUBJECT_KINDS and target["kind"] in MODEL_SUBJECT_KINDS
        if rel in ("part_of", "evaluates_task"):
            return (rec["kind"] in BENCHMARK_SUBJECT_KINDS or rec["kind"] == "evaluation") and target["kind"] in BENCHMARK_SUBJECT_KINDS
        return False

    def _collect_ancestors(self, rid: str, seen: set[str], depth: int) -> None:
        if rid in seen:
            return
        seen.add(rid)
        rec = self.by_id.get(rid)
        if not rec:
            return
        for link in rec["links"]:
            if link["relation"] == "evaluates_task" and depth > 0:
                continue
            if self.verified_association(rec, link):
                self._collect_ancestors(link["target_id"], seen, depth + 1)

    def ancestors(self, rid: str) -> set[str]:
        seen: set[str] = set()
        self._collect_ancestors(rid, seen, 0)
        return seen

    def identity_members(self, rid: str) -> set[str]:
        identity_rels = ("configuration_of", "variant_of", "family", "alias_of", "part_of")
        seen = {rid}
        pending = [rid]
        while pending:
            target = self.by_id.get(pending.pop())
            if not target:
                continue
            tkind = target["kind"]
            for item in self.reverse.get(target["id"], ()):
                rel = item["relation"]
                rec = item["record"]
                if rec["id"] in seen or rel not in identity_rels:
                    continue
                rkind = rec["kind"]
                if rel == "part_of":
                    ok = rkind in BENCHMARK_SUBJECT_KINDS and tkind in BENCHMARK_SUBJECT_KINDS
                elif rel == "alias_of":
                    ok = rkind == tkind
                else:
                    ok = rkind in MODEL_SUBJECT_KINDS and tkind in MODEL_SUBJECT_KINDS
                if ok:
                    seen.add(rec["id"])
                    pending.append(rec["id"])
        return seen

    def resolve_comparisons(self, owner: dict[str, Any]) -> list[dict[str, Any]]:
        panels = owner["attributes"].get("comparison_panels")
        if panels is None:
            return []
        out: list[dict[str, Any]] = []
        for p in panels:
            protocol = self.by_id[p["protocol_id"]]
            dataset = self.by_id[p["dataset_id"]]
            sources = [self.by_id[sid] for sid in p["source_ids"]]
            rows = [self.rows_by_id[rid] for rid in p["result_ids"]]
            out.append({**p, "rows": rows, "sources": sources, "protocol": protocol, "dataset": dataset})
        return out

    def comparisons(self, rid: str) -> list[dict[str, Any]]:
        rec = self.by_id.get(rid)
        if not rec:
            return []
        child_panels: list[dict[str, Any]] = []
        if rec["kind"] in BENCHMARK_SUBJECT_KINDS:
            for r in self.visible_records:
                if (
                    r["id"] != rid
                    and r["kind"] in BENCHMARK_SUBJECT_KINDS
                    and "comparison_panels" in r["attributes"]
                    and rid in self.ancestors(r["id"])
                ):
                    child_panels.extend(self.resolve_comparisons(r))
        unique: dict[str, dict[str, Any]] = {}
        for panel in [*self.resolve_comparisons(rec), *child_panels]:
            if panel["id"] not in unique:
                unique[panel["id"]] = panel
        return list(unique.values())


class RecordEncoder:
    """Python equivalent of createRecordEncoder in shared/omics/serving-codec.ts."""

    def __init__(self, records: list[dict[str, Any]]) -> None:
        self.by_id = {r["id"]: r for r in records}
        self.full_by_obj_id = {id(r): r["id"] for r in records}
        self.ref_by_id = {r["id"]: record_reference(r) for r in records}
        self.full_json: dict[str, str] = {}
        self.ref_json: dict[str, str] = {}

    def _get_full(self, rid: str) -> str:
        val = self.full_json.get(rid)
        if val is None:
            val = js_dumps(self.by_id[rid])
            self.full_json[rid] = val
        return val

    def _get_ref(self, rid: str) -> str:
        val = self.ref_json.get(rid)
        if val is None:
            val = js_dumps(self.ref_by_id[rid])
            self.ref_json[rid] = val
        return val

    def encode(self, value: Any) -> Any:
        t = type(value)
        if t is list:
            return [self.encode(v) for v in value]
        if t is not dict:
            return value
        oid = id(value)
        if oid in self.full_by_obj_id:
            return {"$r": self.full_by_obj_id[oid]}
        rid = value.get("id")
        if isinstance(rid, str) and isinstance(value.get("kind"), str) and rid in self.by_id:
            text = js_dumps(value)
            if text == self._get_full(rid):
                return {"$r": rid}
            if text == self._get_ref(rid):
                return {"$ref": rid}
        return {k: self.encode(v) for k, v in value.items()}

    def encode_record(self, rec: dict[str, Any]) -> dict[str, str]:
        return {"$r": rec["id"]}

    def encode_ref(self, rec: dict[str, Any]) -> dict[str, str]:
        if not any(k in rec["attributes"] for k in REFERENCE_STRIP_KEYS):
            return {"$r": rec["id"]}
        return {"$ref": rec["id"]}


def compact_result(row: dict[str, Any], ref_by_id: dict[str, dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, list):
            out[k] = [ref_by_id[item["id"]] for item in v]
        elif isinstance(v, dict):
            out[k] = ref_by_id[v["id"]]
        else:
            out[k] = v
    return out


def compact_result_encoded(row: dict[str, Any], enc: RecordEncoder) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, list):
            out[k] = [enc.encode_ref(item) for item in v]
        elif isinstance(v, dict):
            out[k] = enc.encode_ref(v)
        else:
            out[k] = v
    return out


def encode_detail(engine: CatalogueEngine, rec: dict[str, Any], enc: RecordEncoder) -> dict[str, Any]:
    rid = rec["id"]
    direct = [
        {"relation": l["relation"], "record": enc.encode_ref(engine.by_id[l["target_id"]])}
        for l in rec["links"]
        if l["target_id"] in engine.by_id
    ]
    reverse = [
        {"relation": item["relation"], "record": enc.encode_ref(item["record"])}
        for item in engine.reverse.get(rid, ())
    ]
    sources = [enc.encode_ref(s) for s in engine.sources_for(rec, *engine.linked(rec, "evaluation"))]
    published = engine.comparisons(rid)

    def compact_panel(panel: dict[str, Any]) -> dict[str, Any]:
        return {
            **panel,
            "rows": [compact_result_encoded(r, enc) for r in panel["rows"]],
            "protocol": enc.encode_ref(panel["protocol"]),
            "dataset": enc.encode_ref(panel["dataset"]),
            "sources": [enc.encode_ref(s) for s in panel["sources"]],
        }

    comparison_options = [
        {
            "id": p["id"],
            "title": p["title"],
            "metric": p["metric"],
            "protocol": enc.encode_ref(p["protocol"]),
            "dataset": enc.encode_ref(p["dataset"]),
            "context": p["context"],
            "source_ids": p["source_ids"],
            "sources": [enc.encode_ref(s) for s in p["sources"]],
        }
        for p in published
    ]
    return {
        "release_id": engine.release_id,
        "record": enc.encode_record(rec),
        "direct": direct,
        "reverse": reverse,
        "sources": sources,
        "published_comparisons": [compact_panel(p) for p in published],
        "comparison_options": comparison_options,
        "aggregate_comparisons": [],
    }


def encode_result_row(row: dict[str, Any], enc: RecordEncoder) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in row.items():
        if isinstance(v, list):
            out[k] = [enc.encode_record(item) for item in v]
        elif isinstance(v, dict):
            out[k] = enc.encode_record(v)
        else:
            out[k] = v
    return out


def build_evidence_and_summary(
    engine: CatalogueEngine,
) -> tuple[list[tuple[str, bytes]], dict[str, dict[str, str]], dict[str, Any]]:
    by_id = engine.by_id
    claims_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for rec in engine.records:
        if rec["kind"] == "claim":
            field_text = js_text(rec["attributes"].get("field"))
            for link in rec["links"]:
                if link["relation"] == "subject":
                    claims_map[f"{link['target_id']}:{field_text}"].append(rec)

    source_fields_cache: dict[str, dict[str, str]] = {}

    def get_source_fields(source_id: str) -> dict[str, str]:
        cached = source_fields_cache.get(source_id)
        if cached is not None:
            return cached
        src = by_id.get(source_id) if source_id else None
        if source_id and (not src or src["kind"] != "source"):
            raise ValueError(f"Unresolved evidence source: {source_id}")
        attrs = src["attributes"] if src else {}
        hash_scope = js_text(attrs.get("hash_scope"))
        if not hash_scope:
            if source_id == "rewire-mfass-v2-source":
                hash_scope = "Local imported data/benchmark-runs/mfass-v2.json; not the upstream repository or result-file hash"
            else:
                hash_scope = js_text(attrs.get("extraction_method")) or "Hash scope not separately documented; inspect source record"
        fields = {
            "source_title": src["name"] if src else "",
            "source_url": js_text(attrs.get("url")),
            "source_doi": js_text(attrs.get("doi")),
            "source_version": js_text(attrs.get("version")),
            "artifact_url": js_text(attrs.get("artifact_url")),
            "artifact_sha256": js_text(attrs.get("artifact_sha256")),
            "hash_scope": hash_scope,
            "artifact_format": js_text(attrs.get("artifact_format")),
            "artifact_member": js_text(attrs.get("artifact_member") if "artifact_member" in attrs else attrs.get("archive_member")),
            "source_concerns": js_text(attrs.get("evidence_concerns")),
            "retrieved_at": js_text(attrs.get("artifact_retrieved_at") if "artifact_retrieved_at" in attrs else attrs.get("retrieved_at")),
        }
        source_fields_cache[source_id] = fields
        return fields

    evidence_sources: dict[str, dict[str, str]] = {}
    total_rows = 0
    by_scope: dict[str, int] = {}
    facts: dict[str, str] = {}
    packed_rows_out: list[tuple[str, bytes]] = []

    col_idx = {c: i for i, c in enumerate(EVIDENCE_STORED)}
    fp_i = col_idx["field_path"]
    cid_i = col_idx["claim_id"]
    sid_i = col_idx["source_id"]

    # Order of EVIDENCE_STORED:
    # field_path, property, value_json, evidence_scope, review_status, evidence_origin,
    # claim_id, claimed_value_json, claim_record_status, source_id, source_locator,
    # locator_scope, review_method, review_date, review_note,
    # extraction_artifact_url, extraction_artifact_sha256

    for rec in engine.records:
        rid = rec["id"]
        rkind = rec["kind"]
        rstatus = rec["status"]
        rsources = rec["source_ids"]
        rattrs = rec["attributes"]

        evaluation = None
        if rkind == "result":
            ev_target = next((l["target_id"] for l in rec["links"] if l["relation"] == "evaluation"), "")
            evaluation = by_id.get(ev_target)
        elif rkind == "evaluation":
            evaluation = rec
        origin = js_text(evaluation["attributes"].get("origin") if evaluation else None)

        stored_rows: list[tuple[str, list[str]]] = []

        def add_row(
            field_path: str,
            label: str,
            value: Any,
            ids: list[str] | None = None,
            locator: str = "",
            scope: str = "record_context",
            status: str = "not_individually_reviewed",
            review: dict[str, Any] | None = None,
            claim_id: str = "",
            claimed_value: Any = ...,
            claim_status: str = "",
        ) -> None:
            rev = review or {}
            uniq_ids = sorted(set(ids or ()))
            target_ids = uniq_ids if uniq_ids else [""]
            val_json = js_dumps(None if value is None else value)
            claimed_json = js_dumps(claimed_value) if (claim_id and claimed_value is not ...) else ""
            loc_scope = "shared_claim_locator" if len(uniq_ids) > 1 else "single_source_locator"
            rev_method = js_text(rev.get("method"))
            rev_date = js_text(rev.get("reviewed_at") if "reviewed_at" in rev and rev.get("reviewed_at") else rev.get("date"))
            rev_note = js_text(rev.get("notes") if "notes" in rev and rev.get("notes") else rev.get("note"))
            ext_url = js_text(rev.get("retrieval_url"))
            ext_sha = js_text(rev.get("artifact_sha256"))
            for sid in target_ids:
                if sid not in evidence_sources:
                    evidence_sources[sid] = get_source_fields(sid)
                sort_suffix = f"{encode_uri_component(field_path)}:{encode_uri_component(claim_id)}:{encode_uri_component(sid)}"
                stored_rows.append((
                    sort_suffix,
                    [
                        field_path, label, val_json, scope, status, origin,
                        claim_id, claimed_json, claim_status, sid, locator,
                        loc_scope, rev_method, rev_date, rev_note, ext_url, ext_sha,
                    ],
                ))

        def handle_field(field_path: str, value: Any, label: str | None = None) -> None:
            if label is None:
                label = field_path
            linked_claims = claims_map.get(f"{rid}:{field_path}")
            if linked_claims:
                for claim in linked_claims:
                    cattrs = claim["attributes"]
                    has_val = "value" in cattrs
                    claimed = cattrs["value"] if has_val else cattrs.get("target_id")
                    # Match JS: claimed !== undefined && claim.source_ids.length > 0 && !!text(claim.attributes.source_locator)
                    has_claimed = ("value" in cattrs) or ("target_id" in cattrs)
                    resolved = has_claimed and bool(claim["source_ids"]) and bool(js_text(cattrs.get("source_locator")))
                    matches = resolved and _canonical_json_sort(claimed) == _canonical_json_sort(value)
                    merged_review: dict[str, Any] = {}
                    if (
                        matches
                        and rkind == "result"
                        and field_path == "attributes.printed_value"
                        and all(sid in rsources for sid in claim["source_ids"])
                        and js_text(cattrs.get("source_locator")) == js_text(rattrs.get("source_locator"))
                    ):
                        if isinstance(rattrs.get("review"), dict):
                            merged_review.update(rattrs["review"])
                    if isinstance(cattrs.get("review"), dict):
                        merged_review.update(cattrs["review"])
                    add_row(
                        field_path=field_path,
                        label=label,
                        value=value,
                        ids=claim["source_ids"],
                        locator=js_text(cattrs.get("source_locator")),
                        scope="individual_claim",
                        status=claim["status"] if matches else ("unresolved_claim" if not resolved else "conflicting_claim"),
                        review=merged_review,
                        claim_id=claim["id"],
                        claimed_value=claimed if has_claimed else ...,
                        claim_status=claim["status"],
                    )
                return

            if rkind == "result" and field_path == "attributes.printed_value":
                add_row(
                    field_path=field_path,
                    label="Computed by Rewire from source data" if rattrs.get("derivation") else "Reported result",
                    value=value,
                    ids=rsources,
                    locator=js_text(rattrs.get("source_locator")),
                    scope="individual_claim",
                    status=rstatus,
                    review=rattrs.get("review") if isinstance(rattrs.get("review"), dict) else None,
                )
                return

            admin = bool(_ADMIN_FIELD_RE.search(field_path))
            source_meta = rkind == "source"
            is_missing = (
                value is None
                or value == ""
                or (isinstance(value, str) and bool(_MISSING_TEXT_RE.match(value)))
            )
            add_row(
                field_path=field_path,
                label=label,
                value=value,
                ids=[rid] if source_meta else ([] if admin else rsources),
                scope="source_metadata" if source_meta else ("catalogue_metadata" if admin else "record_context"),
                status="catalogued" if (admin or source_meta) else ("missing_or_unspecified" if is_missing else "not_individually_reviewed"),
                locator="" if (admin or source_meta) else js_text(rattrs.get("source_locator")),
            )

        def flatten(value: Any, path: str) -> None:
            if isinstance(value, dict) and value:
                for key in sorted(value.keys(), key=_utf16_key):
                    flatten(value[key], f"{path}.{key}")
            else:
                handle_field(path, value)

        for key in ("id", "kind", "name", "description", "status", "facets", "source_ids"):
            flatten(rec[key], key)
        for link in rec["links"]:
            flatten_label = f"Relationship: {link['relation'].replace('_', ' ')}"
            handle_field(f"links:{link['relation']}:{link['target_id']}", link["target_id"], flatten_label)
        for key in sorted(rattrs.keys()):
            if key != "profile":
                flatten(rattrs[key], f"attributes.{key}")

        guide = rattrs.get("run_guide")
        if isinstance(guide, dict) and isinstance(guide.get("steps"), list):
            greview = dict(guide.get("review") or {})
            greview["note"] = "Official instructions checked; commands have not been executed and do not establish reproduction."
            for i, step in enumerate(guide["steps"]):
                if isinstance(step, dict) and "shell" in step and "title" in step:
                    add_row(
                        field_path=f"attributes.run_guide.steps.{i}.shell",
                        label=f"Run commands: {step['title']}",
                        value=step["shell"],
                        ids=step.get("source_ids"),
                        locator=step.get("source_locator", ""),
                        scope="individual_claim",
                        status="source_checked",
                        review=greview,
                    )

        recipes = rattrs.get("run_recipes")
        if isinstance(recipes, list):
            for recipe_index, recipe in enumerate(recipes):
                if not isinstance(recipe, dict):
                    continue
                for rkey in ("summary", "inputs", "outputs", "requirements", "limitations"):
                    if rkey in recipe:
                        add_row(
                            field_path=f"attributes.run_recipes.{recipe_index}.{rkey}",
                            label=f"Run recipe: {rkey}",
                            value=recipe[rkey],
                            ids=recipe.get("source_ids"),
                            locator=recipe.get("source_locator", ""),
                            scope="individual_claim",
                            status="source_checked",
                            review={
                                "method": "implementation_review",
                                "note": "Recipe metadata reviewed against pinned sources; not experimental reproduction.",
                            },
                        )
                for i, inst in enumerate(recipe.get("instructions") or ()):
                    add_row(
                        field_path=f"attributes.run_recipes.{recipe_index}.instructions.{i}.code",
                        label=f"Run recipe: {inst['title']}",
                        value=inst["code"],
                        ids=inst.get("source_ids"),
                        locator=inst.get("source_locator", ""),
                        scope="individual_claim",
                        status="source_checked",
                        review={
                            "method": "implementation_review",
                            "note": f"Execution status: {inst['status']}. Execution receipts apply only to their stated scope; not experimental reproduction.",
                        },
                    )

        repro = rattrs.get("reproduction")
        if isinstance(repro, dict):
            add_row(
                field_path="attributes.reproduction",
                label="Recipe applicability",
                value=repro,
                ids=repro.get("source_ids"),
                locator=repro.get("source_locator", ""),
                scope="individual_claim",
                status="source_checked",
                review={
                    "method": "implementation_review",
                    "note": "Exact protocol applicability review only; no scientific status upgrade.",
                },
            )

        profile = rattrs.get("profile")
        if isinstance(profile, dict):
            preview = profile.get("review")
            add_row(
                field_path="attributes.profile.summary",
                label="Introduction",
                value=profile.get("summary"),
                ids=profile.get("summary_source_ids"),
                locator=profile.get("summary_source_locator") or "",
                scope="individual_claim",
                status="source_checked" if profile.get("summary_source_ids") else "not_individually_reviewed",
                review=preview,
            )
            for i, fact in enumerate(profile.get("facts") or ()):
                add_row(
                    field_path=f"attributes.profile.facts.{i}.value",
                    label=fact["label"],
                    value=fact["value"],
                    ids=fact.get("source_ids"),
                    locator=fact.get("source_locator", ""),
                    scope="individual_claim",
                    status=fact.get("status") or "not_individually_reviewed",
                    review=preview,
                )
            for i, section in enumerate(profile.get("sections") or ()):
                add_row(
                    field_path=f"attributes.profile.sections.{i}.body",
                    label=section["title"],
                    value=section["body"],
                    ids=section.get("source_ids"),
                    locator=section.get("source_locator", ""),
                    scope="individual_claim",
                    status="source_checked",
                    review=preview,
                )
            for pkey in ("strengths", "limitations"):
                plabel = "Strength" if pkey == "strengths" else "Limitation"
                for i, claim in enumerate(profile.get(pkey) or ()):
                    add_row(
                        field_path=f"attributes.profile.{pkey}.{i}.text",
                        label=plabel,
                        value=claim["text"],
                        ids=claim.get("source_ids"),
                        locator=claim.get("source_locator", ""),
                        scope="individual_claim",
                        status="source_checked",
                        review=preview,
                    )
            diagram = profile.get("diagram")
            if isinstance(diagram, dict):
                for dkey in ("title", "steps", "caption"):
                    add_row(
                        field_path=f"attributes.profile.diagram.{dkey}",
                        label=f"Diagram {dkey}",
                        value=diagram[dkey],
                        ids=diagram.get("source_ids"),
                        locator=diagram.get("source_locator", ""),
                        scope="individual_claim",
                        status="source_checked",
                        review=preview,
                    )
            for mkey in ("coverage", "gaps", "review"):
                add_row(
                    field_path=f"attributes.profile.{mkey}",
                    label=f"Profile {mkey}",
                    value=profile[mkey],
                    scope="catalogue_metadata",
                    status="catalogued",
                )

        if not stored_rows:
            continue

        stored_rows.sort(key=lambda item: locale_key_simple(item[0]))
        rows_only = [item[1] for item in stored_rows]
        total_rows += len(rows_only)
        for r in rows_only:
            scope = r[3]
            by_scope[scope] = by_scope.get(scope, 0) + 1
            if _FACT_PATH_RE.search(r[fp_i]):
                facts[f"{rid}:{r[fp_i]}"] = r[4]

        packed = {"columns": EVIDENCE_COLUMNS, "stored": EVIDENCE_STORED, "rows": rows_only}
        packed_rows_out.append((rid, gz_json(packed)))

    facts_by_status: dict[str, int] = {}
    for st in facts.values():
        facts_by_status[st] = facts_by_status.get(st, 0) + 1
    summary = {
        "rows": total_rows,
        "by_scope": by_scope,
        "facts": len(facts),
        "facts_by_status": facts_by_status,
    }
    sorted_sources = {k: evidence_sources[k] for k in sorted(evidence_sources, key=_utf16_key)}
    return packed_rows_out, sorted_sources, summary


def build_source_records(engine: CatalogueEngine) -> list[tuple[str, str, int, int, bytes]]:
    records = engine.records
    source_ids = {r["id"] for r in records if r["kind"] == "source"}
    citing: dict[str, list[dict[str, Any]]] = defaultdict(list)
    row_sources = {row["result"]["id"]: row["sources"] for row in engine.rows}

    def add(sid: str, rec: dict[str, Any], seen: set[str]) -> None:
        if sid == rec["id"] or sid in seen:
            return
        seen.add(sid)
        citing[sid].append(rec)

    def walk(value: Any, seen: set[str], rec: dict[str, Any]) -> None:
        if isinstance(value, str):
            if value in source_ids:
                add(value, rec, seen)
        elif isinstance(value, list):
            for item in value:
                walk(item, seen, rec)
        elif isinstance(value, dict):
            for item in value.values():
                walk(item, seen, rec)

    for rec in records:
        seen: set[str] = set()
        walk(rec["source_ids"], seen, rec)
        for link in rec["links"]:
            walk(link["target_id"], seen, rec)
        walk(rec["attributes"], seen, rec)
        for src in row_sources.get(rec["id"], ()):
            add(src["id"], rec, seen)

    eval_of = {row["result"]["id"]: row["evaluation"] for row in engine.rows}

    def result_key(rec: dict[str, Any]) -> tuple:
        ev = eval_of.get(rec["id"])
        ev_name = ev["name"] if ev else ""
        ev_id = ev["id"] if ev else ""
        attrs = rec["attributes"]
        metric = str(attrs.get("metric") if attrs.get("metric") is not None else "")
        qual = str(attrs.get("metric_qualifier") if attrs.get("metric_qualifier") is not None else "")
        return (collator_key_numeric(ev_name), ev_id, collator_key_numeric(metric), collator_key_numeric(qual), rec["id"])

    def name_key(rec: dict[str, Any]) -> tuple:
        return (collator_key_numeric(rec["name"]), rec["id"])

    out: list[tuple[str, str, int, int, bytes]] = []
    for sid in sorted(citing.keys(), key=_utf16_key):
        items = citing[sid]
        kinds = sorted({r["kind"] for r in items}, key=lambda k: (ENTITY_KIND_RANK.get(k, len(ENTITY_KINDS)), k))
        for pos, kind in enumerate(kinds):
            group = [r for r in items if r["kind"] == kind]
            group.sort(key=result_key if kind == "result" else name_key)
            ids = [r["id"] for r in group]
            out.append((sid, kind, pos, len(ids), gz_json(ids)))
    return out


def build_home_summary(engine: CatalogueEngine) -> dict[str, Any]:
    def tally(pick) -> list[dict[str, Any]]:
        counts: dict[str, int] = {}
        for rec in engine.records:
            for key in pick(rec):
                counts[key] = counts.get(key, 0) + 1
        ordered = sorted(counts.items(), key=lambda kv: -kv[1])
        return [{"label": k, "value": v} for k, v in ordered]

    coverage = []
    for rec in engine.records:
        if rec["kind"] != "benchmark":
            continue
        rows = engine.row_index.get(rec["id"], ())
        eval_keys = {r["evaluation"]["attributes"].get("evaluation_group_id") if isinstance(r["evaluation"]["attributes"].get("evaluation_group_id"), str) else r["evaluation"]["id"] for r in rows if r["evaluation"]}
        coverage.append({
            "id": rec["id"],
            "name": rec["name"],
            "evaluations": len(eval_keys),
            "results": len(rows),
        })
    coverage.sort(key=lambda item: (-item["results"], item["id"]))
    return {
        "records": len(engine.records),
        "external": sum(1 for r in engine.records if r["kind"] == "result" and r["status"] == "source_checked"),
        "own": sum(1 for r in engine.records if r["kind"] == "result" and r["status"] == "reproduced"),
        "kinds": tally(lambda r: [r["kind"]]),
        "areas": tally(lambda r: r["facets"].get("areas") or [])[:10],
        "coverage": [{"name": e["name"], "evaluations": e["evaluations"]} for e in coverage],
        "covered": sum(1 for e in coverage if e["evaluations"] > 0),
        "benchmarks": len(coverage),
    }


def build_association_keys(records: list[dict[str, Any]]) -> list[str]:
    keys: set[str] = set()
    for item in records:
        if (
            item["kind"] == "claim"
            and item["status"] in ("source_checked", "reproduced")
            and item["source_ids"]
            and bool(item["attributes"].get("source_locator"))
        ):
            field = str(item["attributes"].get("field"))
            for link in item["links"]:
                if link["relation"] == "subject":
                    keys.add(f"{link['target_id']}|{field}")
    return sorted(keys, key=_utf16_key)


def build_release_json(engine: CatalogueEngine, schema_version: str, released_at: str, coverage: Any) -> dict[str, Any]:
    areas = sorted({area for r in engine.records for area in (r["facets"].get("areas") or ())}, key=_utf16_key)
    statuses = sorted({r["status"] for r in engine.records}, key=_utf16_key)
    counts: dict[str, int] = {}
    visible_counts: dict[str, int] = defaultdict(int)
    for r in engine.visible_records:
        visible_counts[r["kind"]] += 1
    for r in engine.records:
        k = r["kind"]
        if k not in counts:
            counts[k] = visible_counts.get(k, 0)
    return {
        "release_id": engine.release_id,
        "schema_version": schema_version,
        "released_at": released_at,
        "coverage": coverage,
        "record_count": len(engine.records),
        "facets": {
            "areas": areas,
            "statuses": statuses,
            "counts": counts,
        },
    }


_MEASURED_BASELINES: dict[str, dict[str, dict[str, Any]]] = {
    "rewire-mfass-v2": {
        "null": {
            "evaluation": "rewire-local-20260921-evaluation-mfass-prior",
            "locator": "Reviewed baseline-runs-2026-09-22: MFASS training-prior report metrics, canonical split and coverage; fixed tie-break, not ranking ability",
        },
        "conventional": {
            "evaluation": "rewire-evaluation-baseline-kmer-position-v2",
            "locator": "benchmarks/mfass/results/baseline-kmer-position-v2.json at bee9133b83f3aedaf2bbb9013f1875515845607e; existing release results and corrected split-v2",
        },
    },
    "rewire-protocol-flip2-rhomax-by-wild-type-v1": {
        "null": {
            "evaluation": "rewire-local-20260920-evaluation-flip2-train-mean",
            "locator": "Pinned local-runs-2026-09-20 report: FLIP2 train-mean metrics, coverage and protocol_results",
        },
        "conventional": {
            "evaluation": "rewire-local-20260920-evaluation-flip2-composition",
            "also": ["rewire-local-20260921-evaluation-composition22"],
            "locator": "Reviewed local-runs-2026-09-20 and baseline-runs-2026-09-22 reports: 40-feature and 22-feature FLIP2 composition metrics, coverage and protocol_results",
        },
    },
    "rewire-protocol-proteingym-amfr-random-v13": {
        "null": {
            "evaluation": "rewire-local-20260921-evaluation-proteingym-random",
            "locator": "Reviewed baseline-runs-2026-09-22: ProteinGym AMFR seed-0 random report metrics and coverage; one assay and one seed, not full-track coverage or a chance interval",
        },
    },
    "rewire-protocol-mrnabench-designed-mrl-v1": {
        "null": {
            "evaluation": "rewire-local-20260920-evaluation-mrnabench-train-mean",
            "locator": "Pinned local-runs-2026-09-20 report: mRNABench train-mean metrics, coverage and protocol_results",
        },
        "conventional": {
            "evaluation": "rewire-local-20260920-evaluation-mrnabench-composition",
            "locator": "Pinned local-runs-2026-09-20 report: mRNABench composition metrics, coverage and protocol_results",
        },
    },
}


def _candidate_rule(protocol: dict[str, Any]) -> tuple[str, str]:
    text = f"{protocol['name']} {protocol['description']}".lower()
    if re.search(r"zero.shot", text):
        return (
            "Protocol-valid seeded random ranking; no fitting on assay labels",
            "Established label-free reference with explicitly permitted sequence/MSA inputs",
        )
    if re.search(r"batch|integration|scib", text):
        return (
            "Unintegrated representation using protocol preprocessing",
            "Protocol-specific conventional integration method",
        )
    if re.search(r"perturb|virtual cell", text):
        return (
            "No-change prediction under matched control conditions",
            "Training-only mean-effect or linear prediction",
        )
    if re.search(r"rna.*structur|rna.*fold", text):
        return (
            "Protocol-valid structural control",
            "Thermodynamic folding with protocol-compatible input constraints",
        )
    if re.search(r"beeline|network inference", text):
        return (
            "Seeded random network with matched node universe and density",
            "Upstream statistical network inference reference",
        )
    if re.search(r"petab|mechanistic|metabolic", text):
        return (
            "Protocol-defined reference parameterisation",
            "Established solver with matched constraints and initialisation",
        )
    if re.search(r"casp|capri|plinder|posebuster|proteinbench|docking|co.fold|structure", text):
        return (
            "Protocol-specific valid geometric or structural control",
            "Upstream conventional structural reference with matched templates and cutoffs",
        )
    if re.search(r"cami|microb|metagenom", text):
        return (
            "Protocol-valid abundance or assignment control",
            "Conventional reference-database method with pinned taxonomy/database",
        )
    if re.search(r"classif|mfass|splice|cafa", text):
        return (
            "Training-set class prior where supervised fitting is permitted",
            "Regularised classifier on simple permitted features, or protocol's conventional reference",
        )
    if re.search(r"regress|flip|mrnabench|mrl|rhomax|fitness", text):
        return (
            "Training-set mean where supervised fitting is permitted",
            "Simple features with train-only ridge regression",
        )
    return (
        "Select a task-valid null control after reviewing inputs and metric",
        "Select an upstream conventional reference after reviewing the full protocol",
    )


def build_baseline_audit(records: list[dict[str, Any]], by_id: dict[str, dict[str, Any]], release_id: str, released_at: str) -> dict[str, Any]:
    """Python reproduction of lib/baseline-coverage.ts buildBaselineAudit."""
    accepted = lambda r: r["status"] in ("source_checked", "reproduced")
    evaluations = [r for r in records if r["kind"] == "evaluation"]
    results_by_eval: dict[str, list[dict[str, Any]]] = defaultdict(list)
    evals_by_subject: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for ev in evaluations:
        for l in ev["links"]:
            evals_by_subject[l["target_id"]].append(ev)
    for res in records:
        if res["kind"] == "result" and accepted(res):
            for l in res["links"]:
                if l["relation"] == "evaluation":
                    results_by_eval[l["target_id"]].append(res)

    suites = [r for r in records if r["kind"] == "benchmark"]
    suite_ids = {s["id"] for s in suites}

    def parent_suites(rec: dict[str, Any], seen: set[str] | None = None) -> list[str]:
        if seen is None:
            seen = set()
        if rec["id"] in seen:
            return []
        seen.add(rec["id"])
        found: set[str] = set()
        for l in rec["links"]:
            if l["relation"] != "part_of":
                continue
            tid = l["target_id"]
            target = by_id.get(tid)
            if tid in suite_ids:
                found.add(tid)
            elif target and target["kind"] in ("protocol", "task", "evaluator"):
                found.update(parent_suites(target, seen))
        return sorted(found, key=_utf16_key)

    protocols_rows: list[dict[str, Any]] = []
    for protocol in records:
        if protocol["kind"] != "protocol":
            continue
        parents = parent_suites(protocol)
        candidates = _candidate_rule(protocol)
        related = evals_by_subject.get(protocol["id"], [])
        dataset_ids = sorted({
            l["target_id"]
            for ev in related
            for l in ev["links"]
            if (by_id.get(l["target_id"]) or {}).get("kind") in ("dataset", "dataset_subset")
        }, key=_utf16_key)
        recipe_ids = sorted({
            recipe["id"]
            for recipe in (protocol["attributes"].get("run_recipes") if isinstance(protocol["attributes"].get("run_recipes"), list) else ())
            if isinstance(recipe, dict) and isinstance(recipe.get("id"), str)
        }, key=_utf16_key)

        eligible_related = [ev for ev in related if accepted(ev) and results_by_eval.get(ev["id"])]
        origins = sorted({str(ev["attributes"].get("origin") or "unreported") for ev in eligible_related}, key=_utf16_key)
        pub_by_origin = {
            origin: sorted([ev["id"] for ev in eligible_related if str(ev["attributes"].get("origin") or "unreported") == origin], key=_utf16_key)
            for origin in origins
        }

        for idx, role in enumerate(("null", "conventional")):
            proposed = _MEASURED_BASELINES.get(protocol["id"], {}).get(role)
            mapping = proposed if (proposed and proposed["evaluation"] in by_id) else None
            evaluation = by_id.get(mapping["evaluation"]) if mapping else None
            matched = [ev for eid in ([mapping["evaluation"], *mapping.get("also", [])] if mapping else []) if (ev := by_id.get(eid))]
            results = [res for ev in matched for res in results_by_eval.get(ev["id"], [])]
            historical = protocol["status"] == "superseded"
            model_names = sorted({
                t["name"]
                for ev in matched
                for l in ev["links"]
                if (t := by_id.get(l["target_id"])) and t["kind"] in MODEL_SUBJECT_KINDS
            }, key=_utf16_key)
            protocols_rows.append({
                "protocol_id": protocol["id"],
                "protocol_name": protocol["name"],
                "protocol_status": protocol["status"],
                "suite_ids": parents,
                "role": role,
                "status": "historical" if historical else ("measured" if evaluation else "selection_required"),
                "candidate": "; ".join(model_names) if model_names else candidates[idx],
                "candidate_basis": "reviewed_evaluation" if evaluation else "editorial_selection_rule",
                "selection_review": "existing_release_evidence" if evaluation else "not_reviewed",
                "blocker": (
                    "Superseded protocol: retain history; do not start new runs."
                    if historical
                    else (None if evaluation else "Protocol-specific applicability, permitted inputs, access, split, evaluator and execution requirements need review before implementation or execution.")
                ),
                "evaluation_ids": sorted([ev["id"] for ev in matched], key=_utf16_key),
                "result_ids": sorted({r["id"] for r in results}, key=_utf16_key),
                "dataset_ids": dataset_ids,
                "source_ids": sorted({sid for ev in matched for sid in ev["source_ids"]} | {sid for r in results for sid in r["source_ids"]}, key=_utf16_key) if evaluation else [],
                "source_locator": mapping["locator"] if mapping else None,
                "context_source_ids": sorted(set(protocol["source_ids"]), key=_utf16_key),
                "execution_scope": str(evaluation["attributes"].get("execution_scope") or "Recorded evaluation only; consult coverage and source artifacts") if evaluation else None,
                "resource_estimate": None,
                "recipe_ids": recipe_ids,
                "published_evaluations_by_origin": pub_by_origin,
            })

    claims = [
        r for r in records
        if r["kind"] == "claim"
        and accepted(r)
        and isinstance(r["attributes"].get("source_locator"), str)
        and r["source_ids"]
    ]
    claims_by_subject_field: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for c in claims:
        field = c["attributes"].get("field")
        if isinstance(field, str):
            for l in c["links"]:
                if l["relation"] == "subject":
                    claims_by_subject_field[f"{l['target_id']}|{field}"].append(c)

    assoc_rels = ("family", "variant_of", "configuration_of", "alias_of", "uses_model")
    models_rows: list[dict[str, Any]] = []
    for rec in records:
        if rec["kind"] not in MODEL_SUBJECT_KINDS:
            continue
        own_evals = evals_by_subject.get(rec["id"], [])
        own_rewire = [
            ev for ev in own_evals
            if accepted(ev) and ev["attributes"].get("origin") == "rewire_run" and results_by_eval.get(ev["id"])
        ]
        associations = []
        for l in rec["links"]:
            if l["relation"] in assoc_rels:
                matched_claims = claims_by_subject_field.get(f"{rec['id']}|links:{l['relation']}:{l['target_id']}")
                if matched_claims:
                    associations.append({
                        "relation": l["relation"],
                        "target_id": l["target_id"],
                        "claim_id": matched_claims[0]["id"],
                    })
        profile = rec["attributes"].get("profile")
        facts = profile.get("facts") if isinstance(profile, dict) and isinstance(profile.get("facts"), list) else []
        access_reqs = [
            f"{f['label']}: {f['value']} [{f.get('status') or 'unreported'}]"
            for f in facts
            if re.search(r"access|licen[cs]e|weights", f["label"], re.I)
        ]
        ver = rec["attributes"].get("version")
        models_rows.append({
            "record_id": rec["id"],
            "name": rec["name"],
            "kind": rec["kind"],
            "record_status": rec["status"],
            "declared_version": ver if isinstance(ver, str) else None,
            "checkpoint_identity_status": "requires_review",
            "decision": "historical" if rec["status"] == "superseded" else ("existing_rewire_evaluation" if own_rewire else "compatibility_review_required"),
            "review_note": "Exact-record inventory. Names do not prove checkpoint identity or compatibility. Family, variant and pipeline links do not transfer results. Access facts retain their original review status; resources and submission status require separate checks.",
            "verified_associations": associations,
            "evaluation_ids": sorted({r["id"] for r in own_evals}, key=_utf16_key),
            "rewire_evaluation_ids": sorted({r["id"] for r in own_rewire}, key=_utf16_key),
            "evaluated_protocol_ids": sorted({
                l["target_id"]
                for ev in own_evals
                for l in ev["links"]
                if (by_id.get(l["target_id"]) or {}).get("kind") == "protocol"
            }, key=_utf16_key),
            "proposed_test_ids": sorted({l["target_id"] for l in rec["links"] if l["relation"] == "applicable_to"}, key=_utf16_key),
            "result_ids": sorted({r["id"] for ev in own_evals for r in results_by_eval.get(ev["id"], ())}, key=_utf16_key),
            "source_ids": sorted(
                set(rec["source_ids"]) | {sid for a in associations for sid in (by_id.get(a["claim_id"]) or {}).get("source_ids", ())},
                key=_utf16_key,
            ),
            "access_requirements": access_reqs,
            "resource_estimate": None,
            "submission_status": "not_recorded_in_public_catalogue",
        })

    rows_by_suite: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in protocols_rows:
        for sid in row["suite_ids"]:
            rows_by_suite[sid].append(row)

    suite_coverage = []
    for suite in suites:
        srows = rows_by_suite.get(suite["id"], [])
        active = [r for r in srows if r["status"] != "historical"]
        measured_count = sum(1 for r in active if r["status"] == "measured")
        suite_coverage.append({
            "id": suite["id"],
            "name": suite["name"],
            "protocol_ids": sorted({r["protocol_id"] for r in srows}, key=_utf16_key),
            "measured_roles": measured_count,
            "required_roles": len(active),
            "status": "protocol_inventory_required" if not srows else ("both_roles_measured" if active and measured_count == len(active) else "incomplete"),
        })

    return {
        "schema_version": "1.1",
        "release_id": release_id,
        "release_date": released_at,
        "interpretation": "Machine-derived coverage inventory with editorial selection suggestions. Context sources do not validate baseline choices. Measured links reuse accepted exact evaluations in this release, not new execution or independent review. No name-based deduplication or inferred suite membership. Private submission state is deliberately absent.",
        "protocols": protocols_rows,
        "suites": suite_coverage,
        "models": models_rows,
        "counts": {
            "protocols": len(protocols_rows) // 2,
            "suites": len(suites),
            "model_records": sum(1 for m in models_rows if m["kind"] == "model"),
            "exact_model_method_configuration_records": len(models_rows),
            "measured_roles": sum(1 for p in protocols_rows if p["status"] == "measured"),
            "selection_required_roles": sum(1 for p in protocols_rows if p["status"] == "selection_required"),
            "historical_roles": sum(1 for p in protocols_rows if p["status"] == "historical"),
            "protocols_without_explicit_suite": sum(1 for p in protocols_rows if not p["suite_ids"]) // 2,
            "models_with_rewire_evaluations": sum(1 for m in models_rows if m["rewire_evaluation_ids"]),
        },
    }


def build_list_entries(engine: CatalogueEngine, readiness: list[dict[str, Any]]) -> list[dict[str, Any]]:
    readiness_by_id = {item["record_id"]: item for item in readiness}

    def eval_keys(items: list[dict[str, Any]]) -> int:
        seen = set()
        for row in items:
            ev = row["evaluation"]
            if ev:
                gid = ev["attributes"].get("evaluation_group_id")
                seen.add(gid if isinstance(gid, str) else ev["id"])
        return len(seen)

    out: list[dict[str, Any]] = []
    for rec in engine.visible_records:
        rid = rec["id"]
        linked_rows = engine.row_index.get(rid, [])
        with_linked: dict[str, dict[str, Any]] = {row["result"]["id"]: row for row in linked_rows}
        for member in engine.identity_members(rid):
            for row in engine.row_index.get(member, ()):
                with_linked[row["result"]["id"]] = row
        ready = readiness_by_id.get(rid)
        row_origins: list[str] = []
        seen_origins: set[str] = set()
        for row in linked_rows:
            orig = row["origin"]
            if orig not in seen_origins:
                seen_origins.add(orig)
                row_origins.append(orig)
        src_label = rec["attributes"].get("source_label")
        label_str = src_label if isinstance(src_label, str) and src_label else ""
        search_parts = [rid, rec["name"], rec["description"]]
        for vals in rec["facets"].values():
            search_parts.extend(vals)
        search_parts.append(label_str)
        slim_attrs = {"origin": rec["attributes"]["origin"]} if "origin" in rec["attributes"] else {}
        out.append({
            "record": {
                "id": rid,
                "kind": rec["kind"],
                "status": rec["status"],
                "facets": rec["facets"],
                "attributes": slim_attrs,
            },
            "search_text": " ".join(search_parts).lower(),
            "ready": {k: (v.get("ready") is True) for k, v in ready["capabilities"].items()} if ready else {},
            "row_origins": row_origins,
            "evaluation_count": eval_keys(linked_rows),
            "result_count": len(linked_rows),
            "linked_evaluation_count": eval_keys(list(with_linked.values())),
            "linked_result_count": len(with_linked),
        })
    return out


def build_use_cases(
    engine: CatalogueEngine,
    artifact: dict[str, Any] | None,
    enc: RecordEncoder,
) -> tuple[dict[str, Any], list[tuple[str, str, bytes]]]:
    release_id = engine.release_id
    input_sha256 = artifact["input_sha256"] if artifact else None
    entries = artifact["use_cases"] if artifact else []
    by_id = engine.by_id
    concerned = engine.concerned

    checked = lambda r: r["status"] in ("source_checked", "reproduced")
    inactive = lambda r: r["status"] in ("disputed", "excluded", "superseded")
    clean_source = lambda r: bool(r and r["kind"] == "source" and checked(r) and not source_wide_concern(r))

    claims_map: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in engine.records:
        if r["kind"] == "claim":
            field = r["attributes"].get("field")
            for l in r["links"]:
                if l["relation"] == "subject":
                    claims_map[f"{l['target_id']}|{field}"].append(r)

    def reviewed_association(subject: dict[str, Any], relation: str, target_id: str) -> bool:
        if not any(l["relation"] == relation and l["target_id"] == target_id for l in subject["links"]):
            return False
        for claim in claims_map.get(f"{subject['id']}|links:{relation}:{target_id}", ()):
            loc = claim["attributes"].get("source_locator")
            if (
                checked(claim)
                and claim["attributes"].get("value") == target_id
                and claim["source_ids"]
                and isinstance(loc, str)
                and loc.strip()
                and all(clean_source(by_id.get(s)) for s in claim["source_ids"])
                and claim["id"] not in concerned
            ):
                return True
        return False

    def source_records_for(citations: list[dict[str, Any]]) -> list[dict[str, Any]]:
        seen: set[str] = set()
        out: list[dict[str, Any]] = []
        for c in citations:
            sid = c["source_id"]
            if sid in seen:
                continue
            seen.add(sid)
            r = by_id.get(sid)
            if r:
                out.append(record_reference(r))
        return out

    entries_by_id = {u["id"]: u for u in entries}
    mappings_by_case: dict[str, list[dict[str, Any]]] = defaultdict(list)
    backlinks: dict[str, list[dict[str, Any]]] = defaultdict(list)
    results_by_eval: list[tuple[str, list[dict[str, Any]]]] = []

    for m in (artifact.get("mappings") if artifact else ()):
        live = m["lifecycle"] == "active" and m.get("relevance") in ("direct", "proxy")
        protocol = by_id.get(m["protocol_id"]) if m.get("protocol_id") else None
        task = by_id.get(m["task_id"]) if m.get("task_id") else None
        evaluations: list[dict[str, Any]] = []
        raw_configs_by_eval: list[tuple[str, list[dict[str, Any]]]] = []
        if live:
            for eid in m["evaluation_ids"]:
                ev = by_id[eid]
                configs_raw = [
                    by_id[l["target_id"]]
                    for l in ev["links"]
                    if l["relation"] == "system" and l["target_id"] in by_id and by_id[l["target_id"]]["kind"] == "configuration"
                ]
                raw_configs_by_eval.append((eid, configs_raw))
                res_rows = [
                    row for row in engine.row_index.get(eid, ())
                    if row["evaluation"] and row["evaluation"]["id"] == eid and checked(row["result"])
                ]
                encoded_rows = [compact_result_encoded(row, enc) for row in res_rows]
                key = f"{m['id']}|{eid}"
                results_by_eval.append((key, encoded_rows))
                scope_val = {
                    "kind": "use-case-evaluation-results",
                    "release_id": release_id,
                    "input_sha256": input_sha256,
                    "mapping_id": m["id"],
                    "evaluation_id": eid,
                }
                scope_hash = _use_case_hash(scope_val)
                preview_items: list[dict[str, Any]] = []
                total_bytes = 0
                idx = 0
                while idx < len(res_rows) and len(preview_items) < 10:
                    item_bytes = len(js_dumps(compact_result(res_rows[idx], enc.ref_by_id)).encode("utf-8"))
                    if item_bytes > 60_000:
                        raise ValueError(f"Use-case evaluation results page item of {item_bytes} bytes exceeds 60000")
                    if preview_items and total_bytes + item_bytes > 60_000:
                        break
                    preview_items.append(encoded_rows[idx])
                    total_bytes += item_bytes
                    idx += 1
                next_cursor = _b64url(js_dumps({"scope": scope_hash, "offset": idx})) if idx < len(res_rows) else None
                evaluations.append({
                    "evaluation": enc.encode_ref(ev),
                    "configurations": [enc.encode_ref(c) for c in configs_raw],
                    "results": preview_items,
                    "results_total": len(res_rows),
                    "results_next_cursor": next_cursor,
                })

        resolved = {
            **m,
            "protocol": enc.encode_ref(protocol) if protocol else None,
            "task": enc.encode_ref(task) if task else None,
            "evaluations": evaluations,
            "sources": [enc.encode_ref(s) for s in source_records_for(m["citations"])],
        }
        mappings_by_case[m["use_case_id"]].append(resolved)
        if not live:
            continue

        uc_entry = entries_by_id[m["use_case_id"]]
        configs_by_target: dict[str, set[str]] = {}

        def support(tid: str, cids: list[str]) -> None:
            s = configs_by_target.get(tid)
            if s is None:
                s = set()
                configs_by_target[tid] = s
            s.update(cids)

        all_cids = list(dict.fromkeys(c["id"] for _, clist in raw_configs_by_eval for c in clist))
        support(m["protocol_id"], all_cids)
        if m.get("task_id"):
            support(m["task_id"], all_cids)
        for eid, clist in raw_configs_by_eval:
            support(eid, [c["id"] for c in clist])
        for _, clist in raw_configs_by_eval:
            for c in clist:
                support(c["id"], [c["id"]])
                for l in c["links"]:
                    if l["relation"] in ("family", "variant_of", "configuration_of", "alias_of") and reviewed_association(c, l["relation"], l["target_id"]):
                        parent = by_id.get(l["target_id"])
                        if parent and parent["kind"] in MODEL_SUBJECT_KINDS and not inactive(parent):
                            support(parent["id"], [c["id"]])
        if protocol:
            for l in protocol["links"]:
                if l["relation"] == "part_of" and reviewed_association(protocol, l["relation"], l["target_id"]):
                    parent = by_id.get(l["target_id"])
                    if parent and parent["kind"] == "benchmark" and not inactive(parent):
                        support(parent["id"], all_cids)
        for tid, cids in configs_by_target.items():
            backlinks[tid].append({
                "use_case_id": uc_entry["id"],
                "slug": uc_entry["slug"],
                "title": uc_entry["title"],
                "mapping_id": m["id"],
                "configuration_ids": sorted(cids, key=_utf16_key),
            })

    base = {
        "release_id": release_id,
        "input_sha256": input_sha256,
        "entries": entries,
        "backlinks": [[k, v] for k, v in backlinks.items()],
    }
    entry_rows: list[tuple[str, str, bytes]] = []
    for k, v in mappings_by_case.items():
        entry_rows.append(("mappings", k, gz_json(v)))
    for k, v in results_by_eval:
        entry_rows.append(("results", k, gz_json(v)))
    for entry in entries:
        srcs = [enc.encode_ref(s) for s in source_records_for(entry["citations"])]
        entry_rows.append(("sources", entry["id"], gz_json(srcs)))
    return base, entry_rows


def _disc_text(val: Any) -> str | None:
    if val is None or val == "":
        return None
    return str(val)


def _disc_texts(val: Any) -> list[str]:
    if isinstance(val, list):
        return [str(x) for x in val]
    return [str(val)] if val else []


def normalise_discrepancies(raw: dict[str, Any]) -> dict[str, Any]:
    """Match normaliseDiscrepancies in shared/omics/discrepancies.ts."""
    settled_states = ("explained", "confirmed-error", "false-positive")
    severities = ("high", "medium", "low")

    def make_action(a: dict[str, Any], fallback_state: str) -> dict[str, Any]:
        date_val = a["date"] if a.get("date") is not None else a.get("reported_on")
        return {
            "revision": int(a["revision"] if a.get("revision") is not None else 1),
            "claim_id": _disc_text(a.get("claim_id")),
            "action": _disc_text(a.get("action")),
            "state": _disc_text(a.get("state")) or fallback_state,
            "date": _disc_text(date_val),
            "rationale": _disc_text(a.get("rationale")),
            "investigation_url": _disc_text(a.get("investigation_url")),
            "report_url": _disc_text(a.get("report_url")),
            "upstream_response": _disc_text(a.get("upstream_response")),
            "awaiting": _disc_text(a.get("awaiting")),
            "expected_by": _disc_text(a.get("expected_by")),
            "next_check": _disc_text(a.get("next_check")),
            "resolved_by": _disc_texts(a.get("resolved_by")),
        }

    items = []
    for d in raw.get("discrepancies") or ():
        state = _disc_text(d.get("review_state") if d.get("review_state") is not None else d.get("state")) or "open"
        if isinstance(d.get("actions"), list):
            actions = sorted((make_action(a, state) for a in d["actions"]), key=lambda x: x["revision"])
        elif d.get("review_claim"):
            actions = [make_action({**(d.get("resolution") or {}), "claim_id": d["review_claim"], "state": state}, state)]
        else:
            actions = []
        items.append({
            "id": str(d["id"]),
            "previous_ids": _disc_texts(d.get("previous_ids")),
            "resolved": d.get("resolved") is True,
            "rule": _disc_text(d.get("rule")) or "",
            "label": str(d.get("label") if d.get("label") is not None else d["id"]),
            "summary": str(d.get("summary") if d.get("summary") is not None else ""),
            "severity": str(d["severity"]),
            "scope": str(d.get("scope") if d.get("scope") is not None else ""),
            "identity_basis": str(d.get("identity_basis") if d.get("identity_basis") is not None else ""),
            "listing": _disc_text(d.get("listing")) or "public",
            "variant_mismatch": d.get("variant_mismatch") is True,
            "unlinked_protocols": _disc_texts(d.get("unlinked_protocols")),
            "state": state,
            "settled": state in settled_states,
            "systems": _disc_texts(d.get("systems")),
            "consensus_higher": _disc_text(d.get("consensus_higher")),
            "reference_system": _disc_text(d.get("reference_system")),
            "outlier_sources": _disc_texts(d.get("outlier_sources")),
            "consensus_sources": _disc_texts(d.get("consensus_sources")),
            "outlier_results": _disc_texts(d.get("outlier_results")),
            "consensus_results": _disc_texts(d.get("consensus_results")),
            "party_sources": _disc_texts(d.get("party_sources")),
            "party_results": _disc_texts(d.get("party_results")),
            "numbers": d.get("numbers") if d.get("numbers") is not None else {},
            "studies": d.get("studies") if isinstance(d.get("studies"), list) else [],
            "actions": actions,
        })

    def sev_idx(s: str) -> int:
        return severities.index(s) if s in severities else -1

    items.sort(key=lambda d: (1 if d["resolved"] else 0, sev_idx(d["severity"]), locale_key_simple(d["rule"]), locale_key_simple(d["id"])))
    exc = raw.get("excluded")
    return {
        "release_id": str(raw["release_id"]),
        "schema_version": int(raw.get("schema_version") if raw.get("schema_version") is not None else 1),
        "rules": raw.get("rules") if raw.get("rules") is not None else {},
        "excluded": {"disputed": int(exc.get("disputed") or 0), "concern": int(exc.get("concern") or 0)} if isinstance(exc, dict) else None,
        "discrepancies": items,
    }


def summarise_discrepancy(d: dict[str, Any]) -> dict[str, Any]:
    last = d["actions"][-1] if d["actions"] else None
    return {
        "id": d["id"],
        "resolved": d.get("resolved") is True,
        "rule": d["rule"],
        "label": d["label"],
        "summary": d["summary"],
        "severity": d["severity"],
        "scope": d["scope"],
        "listing": d["listing"],
        "state": d["state"],
        "settled": d["settled"],
        "systems": d["systems"],
        "actions": len(d["actions"]),
        "last_action_date": last["date"] if last else None,
        "next_check": last["next_check"] if last else None,
    }


def _read_release_inputs(release_dir: Path) -> dict[str, Any]:
    manifest_file = release_dir / "manifest.json"
    catalogue_file = release_dir / "catalogue.json"
    if manifest_file.exists():
        manifest = json.loads(manifest_file.read_text("utf-8"))
        release_id = manifest["release_id"]
        schema_version = manifest["schema_version"]
        released_at = manifest["released_at"]
        coverage = manifest["coverage"]
        catalogue_sha256 = manifest["catalogue_sha256"]
    elif catalogue_file.exists():
        cat_bytes = catalogue_file.read_bytes()
        cat = json.loads(cat_bytes.decode("utf-8"))
        release_id = cat["release_id"]
        schema_version = cat["schema_version"]
        released_at = cat["released_at"]
        coverage = cat["coverage"]
        catalogue_sha256 = hashlib.sha256(cat_bytes).hexdigest()
    else:
        raise FileNotFoundError(f"Release dir {release_dir} lacks manifest.json and catalogue.json")

    use_cases_file = release_dir / "use-cases.json"
    use_cases = json.loads(use_cases_file.read_text("utf-8")) if use_cases_file.exists() else None

    manifests_file = release_dir / "research-manifests.json"
    investigations_file = release_dir / "research-investigations.json"
    readiness_file = release_dir / "research-readiness.json"
    if manifests_file.exists() and investigations_file.exists() and readiness_file.exists():
        manifests = json.loads(manifests_file.read_text("utf-8"))["items"]
        investigations = json.loads(investigations_file.read_text("utf-8"))["items"]
        readiness = json.loads(readiness_file.read_text("utf-8"))["items"]
        research = {
            "schema_version": "1.0",
            "manifests": manifests,
            "investigations": investigations,
            "readiness": readiness,
        }
    else:
        readiness = None
        research = {"schema_version": "1.0", "manifests": [], "investigations": []}

    audit_index_file = release_dir / "audit-index.json"
    if audit_index_file.exists():
        chunks = {}
        for p in sorted(release_dir.iterdir()):
            m = re.fullmatch(r"audit-checks-(\d{6})\.json", p.name)
            if m:
                chunks[m.group(1)] = json.loads(p.read_text("utf-8"))
        audit = {
            "index": json.loads(audit_index_file.read_text("utf-8")),
            "runs": json.loads((release_dir / "audit-runs.json").read_text("utf-8")),
            "resolutions": json.loads((release_dir / "audit-resolutions.json").read_text("utf-8")),
            "chunks": chunks,
        }
    else:
        audit = {"index": [], "runs": [], "resolutions": [], "chunks": {}}

    return {
        "release_id": release_id,
        "schema_version": schema_version,
        "released_at": released_at,
        "coverage": coverage,
        "catalogue_sha256": catalogue_sha256,
        "use_cases": use_cases,
        "readiness": readiness,
        "research": research,
        "audit": audit,
    }


def _fallback_readiness(records: list[dict[str, Any]], by_id: dict[str, dict[str, Any]], release_id: str) -> list[dict[str, Any]]:
    required_checks = {
        "replay": ["artifact_hashes", "join_integrity", "score_semantics", "metric_replay"],
        "analysis": ["artifact_hashes", "join_integrity", "score_semantics", "metric_replay", "annotations", "dependence"],
        "local_run": ["artifact_hashes", "join_integrity", "score_semantics", "recipe_pinned", "resource_estimate"],
        "validation": ["artifact_hashes", "join_integrity", "score_semantics", "independent_validation", "overlap_checked"],
    }

    def source_evidence(rec: dict[str, Any]) -> list[str]:
        sids: set[str] = set()
        seen: set[str] = set()

        def nested(val: Any) -> None:
            if isinstance(val, list):
                for child in val:
                    nested(child)
                return
            if not isinstance(val, dict):
                return
            for k, child in val.items():
                if k in ("source_ids", "summary_source_ids") and isinstance(child, list):
                    for sid in child:
                        if isinstance(sid, str) and (by_id.get(sid) or {}).get("kind") == "source":
                            sids.add(sid)
                elif k == "source_id" and isinstance(child, str) and (by_id.get(child) or {}).get("kind") == "source":
                    sids.add(child)
                else:
                    nested(child)

        def visit(item: dict[str, Any], depth: int) -> None:
            if item["id"] in seen or depth > 4:
                return
            seen.add(item["id"])
            for sid in item["source_ids"]:
                if (by_id.get(sid) or {}).get("kind") == "source":
                    sids.add(sid)
            nested(item["attributes"])
            for l in item["links"]:
                target = by_id.get(l["target_id"])
                if target and target["kind"] in ("source", "dataset", "dataset_subset", "protocol", "benchmark", "evaluator", "task"):
                    if target["kind"] == "source":
                        sids.add(target["id"])
                    else:
                        visit(target, depth + 1)

        visit(rec, 0)
        return sorted(sids, key=_utf16_key)

    out = []
    for rec in records:
        if rec["kind"] not in ("dataset", "dataset_subset", "evaluation"):
            continue
        inactive = rec["status"] in ("superseded", "disputed")
        caps = {}
        for cap, reqs in required_checks.items():
            caps[cap] = {
                "ready": False,
                "blockers": ["The scientific record is disputed or superseded."] if inactive else [
                    "No verified artifact manifest is linked to this exact record.",
                    *[f"{c.replace('_', ' ')}: verification is missing" for c in reqs],
                ],
                "evidence": [],
                "verified_at": None,
            }
        out.append({
            "record_id": rec["id"],
            "kind": rec["kind"],
            "name": rec["name"],
            "release_id": release_id,
            "manifest_ids": [],
            "evidence_source_ids": source_evidence(rec),
            "verified_at": None,
            "capabilities": caps,
            "limitations": [],
            "artifact_availability": "unrecorded",
        })
    return out


def generator_sha256() -> str:
    files = [KB_DIR / "serving.py", KB_DIR / "migrate.py", KB_DIR / "queries.py", KB_DIR / "discrepancies.py"]
    joined = "\n".join(p.read_text("utf-8") for p in files)
    return hashlib.sha256(joined.encode("utf-8")).hexdigest()


def build_serving_sqlite(
    db_path: Path,
    release_dir: Path,
    discrepancies_path: Path | None,
    out_path: Path,
) -> dict[str, int]:
    started = time.time()
    rel = _read_release_inputs(release_dir)
    release_id = rel["release_id"]
    records, by_id = load_public_records(db_path)
    engine = CatalogueEngine(records, by_id, release_id)
    enc = RecordEncoder(records)

    readiness = rel["readiness"] if rel["readiness"] is not None else _fallback_readiness(records, by_id, release_id)

    discrepancies_data = None
    if discrepancies_path is not None:
        if not discrepancies_path.exists():
            raise FileNotFoundError(f"Discrepancies file not found: {discrepancies_path}")
        raw_disc = json.loads(discrepancies_path.read_text("utf-8"))
        found = normalise_discrepancies(raw_disc)
        if found["release_id"] != release_id:
            raise ValueError(f"Discrepancies are for {found['release_id']}, not {release_id}")
        discrepancies_data = found

    out_path.parent.mkdir(parents=True, exist_ok=True)
    if out_path.exists():
        out_path.unlink()
    db = sqlite3.connect(out_path)
    db.executescript(
        """
        PRAGMA page_size = 8192; PRAGMA journal_mode = OFF; PRAGMA synchronous = OFF;
        CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL) WITHOUT ROWID;
        CREATE TABLE blobs (key TEXT PRIMARY KEY, value BLOB NOT NULL);
        CREATE TABLE records (id TEXT PRIMARY KEY, kind TEXT NOT NULL, status TEXT NOT NULL, gz BLOB NOT NULL, depth_tier INTEGER);
        CREATE INDEX records_kind ON records (kind, id);
        CREATE INDEX records_depth_tier ON records (depth_tier, kind, id) WHERE depth_tier IS NOT NULL;
        CREATE TABLE details (id TEXT PRIMARY KEY, gz BLOB NOT NULL);
        CREATE TABLE result_rows (result_id TEXT PRIMARY KEY, gz BLOB NOT NULL);
        CREATE TABLE result_index (record_id TEXT NOT NULL, pos INTEGER NOT NULL, result_id TEXT NOT NULL, PRIMARY KEY (record_id, pos)) WITHOUT ROWID;
        CREATE TABLE evidence (record_id TEXT PRIMARY KEY, gz BLOB NOT NULL);
        CREATE TABLE audit_checks (record_id TEXT PRIMARY KEY, gz BLOB NOT NULL);
        CREATE TABLE use_case_entries (section TEXT NOT NULL, key TEXT NOT NULL, gz BLOB NOT NULL, PRIMARY KEY (section, key)) WITHOUT ROWID;
        CREATE TABLE source_records (source_id TEXT NOT NULL, kind TEXT NOT NULL, pos INTEGER NOT NULL, count INTEGER NOT NULL, gz BLOB NOT NULL, PRIMARY KEY (source_id, pos)) WITHOUT ROWID;
        CREATE TABLE discrepancies (id TEXT PRIMARY KEY, pos INTEGER NOT NULL, rule TEXT NOT NULL, severity TEXT NOT NULL, scope TEXT NOT NULL, listing TEXT NOT NULL, state TEXT NOT NULL, settled INTEGER NOT NULL, gz BLOB NOT NULL) WITHOUT ROWID;
        CREATE TABLE discrepancy_results (result_id TEXT NOT NULL, discrepancy_id TEXT NOT NULL, role TEXT NOT NULL, PRIMARY KEY (result_id, discrepancy_id)) WITHOUT ROWID;
        CREATE TABLE discrepancy_systems (system_id TEXT NOT NULL, discrepancy_id TEXT NOT NULL, PRIMARY KEY (system_id, discrepancy_id)) WITHOUT ROWID;
        CREATE TABLE discrepancy_actions (discrepancy_id TEXT NOT NULL, revision INTEGER NOT NULL, action TEXT, state TEXT NOT NULL, date TEXT, next_check TEXT, gz BLOB NOT NULL, PRIMARY KEY (discrepancy_id, revision)) WITHOUT ROWID;
        CREATE TABLE discrepancy_aliases (previous_id TEXT PRIMARY KEY, discrepancy_id TEXT NOT NULL) WITHOUT ROWID;
        """
    )

    counts = {
        "records": 0,
        "details": 0,
        "result_rows": 0,
        "result_index": 0,
        "evidence": 0,
        "use_case_entries": 0,
        "source_records": 0,
        "discrepancies": 0,
        "discrepancy_actions": 0,
    }

    db.execute("BEGIN")

    rec_rows = []
    detail_rows = []
    idx_rows = []
    for rec in records:
        rid = rec["id"]
        dt = rec["attributes"].get("depth_tier")
        tier = dt if (type(dt) is int or (isinstance(dt, float) and dt.is_integer())) else None
        if isinstance(tier, float):
            tier = int(tier)
        rec_rows.append((rid, rec["kind"], rec["status"], gz_json(rec), tier))
        counts["records"] += 1

        detail = encode_detail(engine, rec, enc)
        detail_rows.append((rid, gz_json(detail)))
        counts["details"] += 1

        r_list = engine.row_index.get(rid, ())
        for pos, rrow in enumerate(r_list):
            idx_rows.append((rid, pos, rrow["result"]["id"]))
        counts["result_index"] += len(r_list)

    db.executemany("INSERT INTO records VALUES (?, ?, ?, ?, ?)", rec_rows)
    db.executemany("INSERT INTO details VALUES (?, ?)", detail_rows)
    db.executemany("INSERT INTO result_index VALUES (?, ?, ?)", idx_rows)
    del rec_rows, detail_rows, idx_rows

    ev_rows, evidence_sources, ev_summary = build_evidence_and_summary(engine)
    db.executemany("INSERT INTO evidence VALUES (?, ?)", ev_rows)
    counts["evidence"] = len(ev_rows)
    del ev_rows

    rr_rows = []
    seen_rr: set[str] = set()
    for row in engine.rows:
        res_id = row["result"]["id"]
        if res_id in seen_rr:
            continue
        seen_rr.add(res_id)
        rr_rows.append((res_id, gz_json(encode_result_row(row, enc))))
    db.executemany("INSERT INTO result_rows VALUES (?, ?)", rr_rows)
    counts["result_rows"] = len(rr_rows)
    del rr_rows

    sr_rows = build_source_records(engine)
    db.executemany("INSERT INTO source_records VALUES (?, ?, ?, ?, ?)", sr_rows)
    counts["source_records"] = sum(r[3] for r in sr_rows)
    del sr_rows

    uc_base, uc_entries = build_use_cases(engine, rel["use_cases"], enc)
    db.executemany("INSERT INTO use_case_entries VALUES (?, ?, ?)", uc_entries)
    counts["use_case_entries"] = len(uc_entries)
    del uc_entries

    blobs: dict[str, bytes] = {
        "evidence_sources": gz_json(evidence_sources),
        "list_entries": gz_json(build_list_entries(engine, readiness)),
        "home_summary": gz_json(build_home_summary(engine)),
        "baseline_audit": gz_json(build_baseline_audit(records, by_id, release_id, rel["released_at"])),
        "evidence_summary": gz_json(ev_summary),
        "association_keys": gz_json(build_association_keys(records)),
        "audit": gz_json({"index": rel["audit"]["index"], "runs": rel["audit"]["runs"], "resolutions": rel["audit"]["resolutions"]}),
        "readiness": gz_json(readiness),
        "research": gz_json(rel["research"]),
        "inactive_assessment_dataset_ids": gz_json(sorted(
            [
                r["id"] for r in records
                if (r["kind"] in BENCHMARK_SUBJECT_KINDS or r["kind"] in DATASET_SUBJECT_KINDS)
                and r["status"] in ("superseded", "disputed", "excluded")
            ],
            key=_utf16_key,
        )),
        "concern_target_ids": gz_json(sorted(engine.concerned, key=_utf16_key)),
        "use_case_base": gz_json(uc_base),
    }

    audit_check_rows = []
    for row in rel["audit"]["index"]:
        checks = [
            check
            for cid in row["chunk_ids"]
            for check in rel["audit"]["chunks"].get(cid, ())
            if check["record_id"] == row["record_id"]
        ]
        audit_check_rows.append((row["record_id"], gz_json(checks)))
    if audit_check_rows:
        db.executemany("INSERT INTO audit_checks VALUES (?, ?)", audit_check_rows)

    if discrepancies_data:
        disc_rows = []
        disc_res_rows = []
        disc_sys_rows = []
        disc_act_rows = []
        disc_alias_rows = []
        for pos, d in enumerate(discrepancies_data["discrepancies"]):
            disc_rows.append((
                d["id"], pos, d["rule"], d["severity"], d["scope"],
                d["listing"], d["state"], 1 if d["settled"] else 0, gz_json(d),
            ))
            counts["discrepancies"] += 1
            for rid in d["outlier_results"]:
                disc_res_rows.append((rid, d["id"], "outlier"))
            for rid in d["consensus_results"]:
                disc_res_rows.append((rid, d["id"], "consensus"))
            for rid in d["party_results"]:
                disc_res_rows.append((rid, d["id"], "party"))
            for sid in d["systems"]:
                disc_sys_rows.append((sid, d["id"]))
            for a in d["actions"]:
                disc_act_rows.append((d["id"], a["revision"], a["action"], a["state"], a["date"], a["next_check"], gz_json(a)))
                counts["discrepancy_actions"] += 1
            for prev in d["previous_ids"]:
                disc_alias_rows.append((prev, d["id"]))
        db.executemany("INSERT INTO discrepancies VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)", disc_rows)
        db.executemany("INSERT OR IGNORE INTO discrepancy_results VALUES (?, ?, ?)", disc_res_rows)
        db.executemany("INSERT OR IGNORE INTO discrepancy_systems VALUES (?, ?)", disc_sys_rows)
        db.executemany("INSERT INTO discrepancy_actions VALUES (?, ?, ?, ?, ?, ?, ?)", disc_act_rows)
        db.executemany("INSERT INTO discrepancy_aliases VALUES (?, ?)", disc_alias_rows)
        blobs["discrepancy_index"] = gz_json({
            "rules": discrepancies_data["rules"],
            "excluded": discrepancies_data["excluded"],
            "schema_version": discrepancies_data["schema_version"],
            "entries": [summarise_discrepancy(d) for d in discrepancies_data["discrepancies"]],
        })

    db.executemany("INSERT INTO blobs VALUES (?, ?)", list(blobs.items()))
    del blobs

    metadata = {
        "serving_contract_version": PREPARED_CONTRACT_VERSION,
        "record_schema_version": rel["schema_version"],
        "release_id": release_id,
        "released_at": rel["released_at"],
        "catalogue_sha256": rel["catalogue_sha256"],
        "generator_sha256": generator_sha256(),
        "release_json": js_dumps(build_release_json(engine, rel["schema_version"], rel["released_at"], rel["coverage"])),
        "counts_json": js_dumps(counts),
    }
    db.executemany("INSERT INTO meta VALUES (?, ?)", sorted(metadata.items()))
    db.execute("COMMIT")
    db.execute("VACUUM")
    db.close()

    receipt = write_receipt(out_path, release_id, metadata["generator_sha256"], counts, discrepancies_path)
    print(f"Prepared {release_id}: {receipt['bytes'] / 1e6:.0f} MB in {time.time() - started:.0f} s, sha256 {receipt['sha256']}")
    return counts


def write_receipt(
    out_path: Path,
    release_id: str,
    generator: str,
    counts: dict[str, int],
    discrepancies_path: Path | None,
) -> dict[str, Any]:
    """Write the receipt scripts/serving/sqlite.ts writes, with the same fields in the same order.

    serving:publish, next.mjs pending and kg-release.yml read it beside the file, and the
    website's lock pins `file` and `sha256`.
    """
    digest = hashlib.sha256()
    size = 0
    with out_path.open("rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
            size += len(block)
    receipt: dict[str, Any] = {
        "serving_contract_version": PREPARED_CONTRACT_VERSION,
        "release_id": release_id,
        "file": out_path.name,
        "bytes": size,
        "sha256": digest.hexdigest(),
        "generator_sha256": generator,
        "counts": counts,
    }
    if discrepancies_path is not None:
        receipt["discrepancies_sha256"] = hashlib.sha256(discrepancies_path.read_bytes()).hexdigest()
    out_path.with_suffix(".json").write_text(json.dumps(receipt, indent=2, ensure_ascii=False) + "\n", "utf-8")
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--db", type=Path, default=Path("kb/build/kb.sqlite"))
    parser.add_argument("--release-dir", type=Path, required=True)
    parser.add_argument("--discrepancies", type=Path, default=None)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    build_serving_sqlite(args.db, args.release_dir, args.discrepancies, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())

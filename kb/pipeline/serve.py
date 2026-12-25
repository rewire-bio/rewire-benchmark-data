"""`pipeline serve`: everything the pipeline has stored for a paper, served over the Model Context Protocol.

A run stores one envelope per paper and stage under `<root>/derived/<stage>/<version>/`. This serves
that tree read-only, so an agent or a program asks for derived data instead of opening files:

    overview        each stage, what its output holds and how many papers have one
    papers          the papers with stored outputs, by id or title, and which stages each has
    paper           one paper: its files and, per stage, the version, status, eval and what it holds
    output          the stored output of one stage for one paper, or the part at a path, lists paged
    values          each value extracted from a paper beside its link decision and what became of it
    source_tables   the tables of a paper's source store   (the same store the pipeline's agents read)
    source_table    one table as a numbered grid
    source_cells    the cells of a table that print some text, each with its address
    source_cell     one cell with its caption, headings, row labels and address
    source_find     passages of a paper's prose that hold some words, each with its address
    search          a name across every paper: who prints it, as what, and in which stage's output
    rows            the rows a schema file's tables were filled with, across papers (kb/pipeline/schema.py)
    corpus_names    the names counted over every paper's mentions, most papers first, with or without a record
    corpus_name     one name: its spellings, long forms, papers, printed sentences, records and near names
    corpus_together the names printed in the same passage, caption or table as a name

The stages are taken from `kb.pipeline.stages.served` (the default list, and the rows a run given
`--schema` wrote), so a stage added to the pipeline is served without a change here (specification,
rule P12). `Derived` holds the logic and returns plain data;
`build_server` wraps it as MCP tools.

Extracted data may be public (Tim, 24 December 2026), so the server may listen on any host. The
text of archived files is the one thing that stays private (rule L3): on a host other machines can
reach, the source store (the structure stage and the `source_` tools) is left out (rule P13).
"""

from __future__ import annotations

import gzip
import ipaddress
import json
import sqlite3
import tempfile
import threading
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from pathlib import Path
from typing import Any

from kb.pipeline import corpus_db
from kb.pipeline.contracts import Envelope, Mentions
from kb.pipeline.mentions import Names
from kb.pipeline.stage import Stage
from kb.pipeline.stages import mentions as mentions_stage
from kb.pipeline.stages import served as served_stages
from kb.pipeline.store import INDEX_FILE, VERSION_FILE, Store
from kb.pipeline.structure import store as source_store
from kb.pipeline.structure.model import Document

MAX_CHARS = 40_000  # an answer longer than this as JSON is replaced by its outline
PAGE = 50
MAX_PAGE = 500
INDEXES_KEPT = 8  # search databases of source stores kept in memory at once
ENVELOPES_KEPT = 8
SOURCE = "structure"  # the stage whose output is the text of archived files
SEARCH_ROWS = 5000  # matching names read before they are grouped
QUOTE = (160, 120)  # characters of a passage kept before and after a name
QUOTES = 5  # places of a name quoted in one answer


class NotServed(Exception):
    """The caller asked for something the root does not hold; the message says what it does hold."""


def holds(model: type) -> str:
    """What a stage's output holds, in the words of its contract."""
    return " ".join((model.__doc__ or "").split())


def step(value: Any, key: str) -> Any:
    """One step of a JSON Pointer (RFC 6901) into a value."""
    key = key.replace("~1", "/").replace("~0", "~")
    if isinstance(value, dict) and key in value:
        return value[key]
    if isinstance(value, list) and key.isdigit() and int(key) < len(value):
        return value[int(key)]
    has = f"keys {', '.join(sorted(value))}" if isinstance(value, dict) else f"{len(value)} items"
    raise NotServed(f"nothing at {key!r}: " + (has if isinstance(value, dict | list) else "it is a single value"))


def outline(value: Any, depth: int = 3) -> Any:
    """The shape of a value too long to send: keys, and for a list its length and its first item's shape."""
    if isinstance(value, dict):
        return {k: outline(v, depth - 1) for k, v in value.items()} if depth else f"object, {len(value)} keys"
    if isinstance(value, list):
        first = {"first": outline(value[0], depth - 1)} if value and depth else {}
        return {"items": len(value), **first}
    if isinstance(value, str) and len(value) > 80:
        return f"text, {len(value)} characters"
    return value


def page_of(rows: list, limit: int, offset: int) -> tuple[list, dict[str, int]]:
    limit, offset = min(max(1, limit), MAX_PAGE), max(0, offset)
    return rows[offset : offset + limit], {"total": len(rows), "offset": offset, "limit": limit}


def counts(payload: dict[str, Any]) -> dict[str, int]:
    """How many items each list of a payload holds, one level down as well (`document.tables`)."""
    out = {}
    for key, value in payload.items():
        if isinstance(value, list):
            out[key] = len(value)
        elif isinstance(value, dict):
            out.update({f"{key}.{k}": len(v) for k, v in value.items() if isinstance(v, list)})
    return out


# ------------------------------------------------------------------------- names, for search across papers


def _mentions(payload: dict) -> Iterator[tuple[str, str]]:
    for m in payload.get("mentions", []):
        if m.get("role") != "references":
            yield m.get("kind") or m.get("by") or "name", m.get("text", "")


def _extract(payload: dict) -> Iterator[tuple[str, str]]:
    for record in payload.get("records", []):
        yield from (("label", label) for label in record.get("labels") or [])
        yield from ((kind, record.get(kind) or "") for kind in ("system", "metric", "dataset"))


def _cast(payload: dict) -> Iterator[tuple[str, str]]:
    for member in payload.get("members", []):
        yield from (("system", name) for name in [member.get("name", ""), *member.get("printed", [])])
    for data in payload.get("data", []):
        yield from ((data.get("kind") or "dataset", name) for name in [data.get("name", ""), *data.get("printed", [])])


def _links(payload: dict) -> Iterator[tuple[str, str]]:
    for decision in payload.get("decisions", []):
        yield "named system", decision.get("named") or ""
        yield from ((f"{slot} record", decision.get(slot) or "") for slot in ("system", "benchmark", "dataset"))


def _records(payload: dict) -> Iterator[tuple[str, str]]:
    for record in payload.get("records", []):
        if record.get("kind") not in ("result", "evaluation"):  # those are named after the others
            yield record.get("kind", "record"), record.get("name", "")


# The names each stage's output prints, as (kind, text). A stage that is not here adds none to
# `search`; its output is still served whole by `output`.
def _rows(payload: dict) -> Iterator[tuple[str, str]]:
    for row in payload.get("rows", []):
        for field, value in row.get("fields", {}).items():
            text = value.get("value", "")
            if any(ch.isalpha() for ch in text) and not text[:1].isdigit():
                yield f"{row.get('table', 'row')}.{field}", text


NAMES: dict[str, Callable[[dict], Iterable[tuple[str, str]]]] = {
    "rows": _rows,
    "mentions": _mentions,
    "extract": _extract,
    "cast": _cast,
    "link": _links,
    "records": _records,
}


def read_text(path: Path) -> str | None:
    """A stored file's text, also when it was gzipped to save room (`<name>.gz`). None when it is not held."""
    if path.is_file():
        return path.read_text()
    packed = path.with_name(path.name + ".gz")
    return gzip.decompress(packed.read_bytes()).decode() if packed.is_file() else None


class MemoryIndex(source_store.Index):
    """A source store's search database held in memory, so serving many papers fills no disk. It is
    written to a temporary file once and read back, because the store's own writer writes a file."""

    def __init__(self, doc: Document):
        with tempfile.TemporaryDirectory(prefix="pipeline-serve-") as folder:
            data = source_store.write_index(doc, Path(folder) / "index.sqlite").read_bytes()
        self.db = sqlite3.connect(":memory:", check_same_thread=False)
        self.db.deserialize(data)
        self.read = {}


class Derived:
    """Read-only access to the stage outputs stored under one root."""

    def __init__(
        self,
        root: Path,
        stages: list[Stage] | None = None,
        text: bool = True,
        record_names: Callable[[], Names] = mentions_stage.record_names,
    ):
        """`text` False leaves out the source store, which holds what archived files print.
        `record_names` gives the spellings the store's records hold, for the corpus counts."""
        self.record_names = record_names
        self._corpus: tuple[Any, sqlite3.Connection] | None = None
        self.root, self.store, self.text = Path(root), Store(Path(root)), text
        found = stages if stages is not None else served_stages()
        self.stages = {s.name: s for s in found if text or s.name != SOURCE}
        self.lock = threading.RLock()
        self._listed: tuple[Any, dict[str, dict[str, list[dict]]]] | None = None
        self._titles: tuple[Any, dict[str, str]] | None = None
        self._names: tuple[Any, sqlite3.Connection] | None = None
        self._envelopes: OrderedDict[Path, Envelope] = OrderedDict()
        self._indexes: OrderedDict[tuple[str, str], MemoryIndex] = OrderedDict()

    # ------------------------------------------------------------------------------- what is stored

    def _folders(self) -> list[tuple[str, Path]]:
        out = []
        for name, stage in self.stages.items():
            base = self.root / "derived" / stage.folder
            out += [(name, p) for p in sorted(base.iterdir()) if p.is_dir()] if base.is_dir() else []
        return out

    def _signature(self, stage: str = "") -> tuple:
        """Changes when a run writes an output, so a server over a root that is still being written
        stays current. With `stage`, only that stage's folders are watched."""
        seen = []
        for name, folder in self._folders():
            if stage and name != stage:
                continue
            index = next((p for p in (folder / INDEX_FILE, folder / (INDEX_FILE + ".gz")) if p.is_file()), folder)
            stat = index.stat()
            seen.append((str(folder), stat.st_mtime_ns, stat.st_size, folder.stat().st_mtime_ns))
        return tuple(seen)

    def listing(self) -> dict[str, dict[str, list[dict]]]:
        """stage -> work id -> its stored outputs (version, status, created_at), newest first."""
        with self.lock:
            signature = self._signature()
            if self._listed and self._listed[0] == signature:
                return self._listed[1]
            out: dict[str, dict[str, list[dict]]] = {name: {} for name in self.stages}
            for name, folder in self._folders():
                rows: dict[str, dict] = {}
                listed: set[str] = set()
                for line in (read_text(folder / INDEX_FILE) or "").splitlines():
                    row = json.loads(line)
                    rows[row["work_id"]] = row  # a later line replaces an earlier one
                    listed.add(row.get("file", ""))
                # An index can be short: each machine that fills a folder appends to its own copy, and
                # folders from before the index have none. An output it does not name is read itself.
                names = {p.name.removesuffix(".gz") for p in folder.glob("*.json*")} - {VERSION_FILE, INDEX_FILE}
                for file in sorted(n for n in names - listed if n.endswith(".json")):
                    head = json.loads(read_text(folder / file) or "{}")
                    if "work_id" in head and "created_at" in head:  # another kind of file is not an output
                        rows.setdefault(
                            head["work_id"], {k: head.get(k, "") for k in ("work_id", "status", "created_at")}
                        )
                for work_id, row in rows.items():
                    kept = {"version": folder.name, "status": row.get("status", ""), "created_at": row["created_at"]}
                    out[name].setdefault(work_id, []).append(kept)
            for works in out.values():
                for found in works.values():
                    found.sort(key=lambda r: (r["status"] == "ok", r["created_at"]), reverse=True)
            self._listed = (signature, out)
            return out

    def work_id(self, given: str) -> str:
        """The stored id of a paper named in any letter case."""
        known = {w for works in self.listing().values() for w in works}
        by_lower = {w.lower(): w for w in known}
        if given.strip().lower() not in by_lower:
            raise NotServed(f"no stored output for {given!r}. Call papers to find the id of a paper.")
        return by_lower[given.strip().lower()]

    def stage(self, name: str) -> Stage:
        if name not in self.stages:
            raise NotServed(f"no stage named {name!r}; stages are {', '.join(self.stages)}")
        return self.stages[name]

    def envelope(self, work_id: str, stage: str, version: str = "") -> Envelope | None:
        """The stored output of a stage for a paper: the newest that ended ok, or the version asked for."""
        folder = self.stage(stage).folder
        found = self.listing()[stage].get(work_id, [])
        if version:
            found = [r for r in found if r["version"] == version]
            if not found:
                raise NotServed(f"{stage} has no version {version} for {work_id}")
        if not found:
            return None
        path = self.store.path(folder, found[0]["version"], work_id)
        with self.lock:
            if path not in self._envelopes:
                text = read_text(path) or read_text(self.store.legacy_path(folder, found[0]["version"], work_id))
                if text is None:
                    raise NotServed(
                        f"the {stage} output of {work_id} at {found[0]['version']} is listed but its file is gone"
                    )
                self._envelopes[path] = Envelope.model_validate_json(text)
                while len(self._envelopes) > ENVELOPES_KEPT:
                    self._envelopes.popitem(last=False)
            self._envelopes.move_to_end(path)
            return self._envelopes[path]

    def outputs(self, work_id: str, stage: str) -> list[Envelope]:
        """The stored outputs of a stage that stand for a paper now. One for every stage but `rows`,
        whose versions differ by schema: there, the newest that ended ok of each schema."""
        if stage != "rows":
            env = self.envelope(work_id, stage)
            return [env] if env else []
        kept: dict[str, Envelope] = {}
        for stored in self.listing().get(stage, {}).get(work_id, []):
            env = self.envelope(work_id, stage, stored["version"]) if stored["status"] == "ok" else None
            if env is not None:
                kept.setdefault(env.payload.get("schema_name", ""), env)
        return list(kept.values())

    def needed(self, work_id: str, stage: str, version: str = "") -> Envelope:
        env = self.envelope(work_id, stage, version)
        if env is None:
            have = [s for s, works in self.listing().items() if work_id in works]
            raise NotServed(f"{work_id} has no stored {stage} output; it has {', '.join(have)}")
        return env

    def titles(self) -> dict[str, str]:
        """Each paper's title, from its archive output."""
        with self.lock:
            signature = self._signature()
            if not self._titles or self._titles[0] != signature:
                found = {}
                for work_id in self.listing().get("archive", {}):
                    env = self.envelope(work_id, "archive")
                    found[work_id] = str(((env.payload if env else {}).get("work") or {}).get("title") or "")
                self._titles = (signature, found)
            return self._titles[1]

    # ---------------------------------------------------------------------------------------- tools

    def overview(self) -> dict[str, Any]:
        listing = self.listing()
        stages = []
        for name, stage in self.stages.items():
            works = listing[name]
            stages.append({
                "stage": name,
                "holds": holds(stage.output),
                "papers": len(works),
                "versions": len({r["version"] for found in works.values() for r in found}),
                "newest": max((found[0]["created_at"] for found in works.values()), default=None),
            })  # fmt: skip
        base = self.root / "derived"
        served = {s.folder for s in self.stages.values()}
        other = sorted(p.name for p in base.iterdir() if p.is_dir() and p.name not in served) if base.is_dir() else []
        return {
            "root": str(self.root),
            "papers": len({w for works in listing.values() for w in works}),
            "stages": stages,
            "folders_not_served": other,
        }

    def papers(self, query: str = "", stage: str = "", limit: int = PAGE, offset: int = 0) -> dict[str, Any]:
        listing, titles = self.listing(), self.titles()
        if stage:
            self.stage(stage)
        words = query.lower().split()
        rows = []
        for work_id in sorted({w for works in listing.values() for w in works}):
            have = [name for name, works in listing.items() if work_id in works]
            text = f"{work_id} {titles.get(work_id, '')}".lower()
            if all(w in text for w in words) and (not stage or stage in have):
                rows.append({"work_id": work_id, "title": titles.get(work_id, ""), "stages": have})
        shown, paging = page_of(rows, limit, offset)
        return {"papers": shown, **paging}

    def paper(self, work_id: str) -> dict[str, Any]:
        work_id = self.work_id(work_id)
        stages = []
        for name in self.stages:
            found = self.listing()[name].get(work_id, [])
            env = self.envelope(work_id, name)
            if env is None:
                continue
            stages.append({
                "stage": name,
                "version": env.version,
                "status": env.status,
                "reason": env.reason,
                "created_at": env.created_at,
                "cost_usd": env.cost_usd,
                # an eval is scored against answer keys, so it is shown on this machine only
                "eval": env.eval.model_dump() if env.eval and self.text else None,
                "holds": counts(env.payload),
                "other_versions": [r["version"] for r in found if r["version"] != env.version],
            })  # fmt: skip
        archived = self.envelope(work_id, "archive") if "archive" in self.stages else None
        work = (archived.payload if archived else {}).get("work") or {}
        return {
            "work_id": work_id,
            "title": work.get("title", ""),
            "kind": work.get("kind", ""),
            "files": [{k: f.get(k) for k in ("sha256", "role", "media_type", "bytes")} for f in work.get("files", [])],
            "code_repositories": work.get("code_repositories", []),
            "stages": stages,
        }

    def output(self, work_id: str, stage: str, path: str = "", limit: int = PAGE, offset: int = 0,
               version: str = "") -> dict[str, Any]:  # fmt: skip
        work_id = self.work_id(work_id)
        env = self.needed(work_id, stage, version)
        value: Any = env.payload
        for key in [k for k in path.strip("/").split("/") if path.strip("/")]:
            value = step(value, key)
        out: dict[str, Any] = {
            "work_id": work_id,
            "stage": stage,
            "version": env.version,
            "status": env.status,
            "created_at": env.created_at,
            "inputs": [i.model_dump() for i in env.inputs],
            "path": "/" + path.strip("/"),
        }
        if isinstance(value, list):
            value, paging = page_of(value, limit, offset)
            out.update(paging)
        if len(json.dumps(value)) > MAX_CHARS:
            out["too_long"] = "Only the shape is shown. Ask for a part with path, or fewer items with limit."
            out["outline"] = outline(value)
        else:
            out["value"] = value
        return out

    def values(self, work_id: str, text: str = "", table: str = "", limit: int = PAGE, offset: int = 0
               ) -> dict[str, Any]:  # fmt: skip
        work_id = self.work_id(work_id)
        extraction = self.needed(work_id, "extract").payload
        links, batch = self.envelope(work_id, "link"), self.envelope(work_id, "records")
        decided = {d["pred_id"]: d for d in (links.payload if links else {}).get("decisions", [])}
        fates = {f["pred_id"]: f for f in (batch.payload if batch else {}).get("fates", []) if "pred_id" in f}
        want = text.lower().strip()
        rows = []
        for record in extraction.get("records", []):
            printed = [record.get("value", ""), *(record.get("labels") or [])]
            if want and not any(want in str(p).lower() for p in printed):
                continue
            if table and record.get("table_ref") != table:
                continue
            link, fate = decided.get(record["pred_id"]), fates.get(record["pred_id"])
            rows.append({
                **{k: record.get(k) for k in ("pred_id", "value", "kind", "table_ref", "labels", "printed_at")},
                "as_extracted": {k: record[k] for k in ("system", "metric", "dataset", "unit") if record.get(k)},
                "link": {k: v for k, v in link.items() if k not in ("pred_id", "labels") and v} if link else None,
                "fate": {k: v for k, v in fate.items() if k != "pred_id"} if fate else None,
            })  # fmt: skip
        shown, paging = page_of(rows, limit, offset)
        return {
            "work_id": work_id,
            "values": shown,
            **paging,
            "linked": links is not None,
            "written": batch is not None,
        }

    def rows(
        self, schema: str = "", table: str = "", work_id: str = "", text: str = "", limit: int = PAGE, offset: int = 0
    ) -> dict[str, Any]:
        """The rows of a schema's tables across papers: each paper's newest stored rows of each
        schema. With no table, what there is: each schema, its tables and how many rows and papers."""
        listing = self.listing().get("rows", {})
        works = [self.work_id(work_id)] if work_id else sorted(listing)
        found: list[dict[str, Any]] = []
        for work in works:
            for env in self.outputs(work, "rows"):
                name = env.payload.get("schema_name", "")
                for n, row in enumerate(env.payload.get("rows", [])):
                    fields = row.get("fields", {})
                    found.append({
                        "work_id": work,
                        "schema": name,
                        "table": row.get("table", ""),
                        "row": n,
                        "version": env.version,
                        "source_table": row.get("source_table", ""),
                        "fields": {f: v.get("value", "") for f, v in fields.items()},
                        "not_from_a_cell": {f: v["origin"] for f, v in fields.items() if v.get("origin")},
                        "given_as_text": {f: v.get("quoted_in") for f, v in fields.items() if v.get("given")},
                    })  # fmt: skip
        found = [r for r in found if not schema or r["schema"] == schema]
        if not table:
            by: dict[str, dict[str, Any]] = {}
            for row in found:
                entry = by.setdefault(row["schema"], {"schema": row["schema"], "tables": {}, "papers": set()})
                entry["tables"][row["table"]] = entry["tables"].get(row["table"], 0) + 1
                entry["papers"].add(row["work_id"])
            return {"schemas": [{**e, "papers": len(e["papers"])} for _, e in sorted(by.items())]}
        words = text.lower().split()
        kept = [
            r
            for r in found
            if r["table"] == table and all(any(w in str(v).lower() for v in r["fields"].values()) for w in words)
        ]
        shown, paging = page_of(kept, min(max(1, limit), MAX_PAGE), max(0, offset))
        return {"rows": shown, **paging}

    # --------------------------------------------------------------------------------- source store

    def index(self, work_id: str) -> source_store.Index:
        """The search database of a paper's source store, built from its stored document and kept in
        memory with a few others. One connection serves every call, so callers hold `lock`."""
        if not self.text:
            raise NotServed("the text of archived files is not served here; the extracted data is")
        env = self.needed(work_id, SOURCE)
        key = (env.version, work_id)
        with self.lock:
            if key not in self._indexes:
                self._indexes[key] = MemoryIndex(Document.model_validate(env.payload["document"]))
                while len(self._indexes) > INDEXES_KEPT:
                    self._indexes.popitem(last=False)[1].db.close()
            self._indexes.move_to_end(key)
            return self._indexes[key]

    def source_tables(self, work_id: str, query: str = "") -> dict[str, Any]:
        work_id = self.work_id(work_id)
        tables = self.index(work_id).tables(query)
        return {"work_id": work_id, "tables": [{**t, "caption": t["caption"][:400]} for t in tables]}

    def source_table(self, work_id: str, table: str, start: int = 1, rows: int = 60) -> dict[str, Any]:
        from kb.pipeline.agent.store_tools import StoreTools

        work_id = self.work_id(work_id)
        tools = StoreTools(self.index(work_id))
        return {"work_id": work_id, "table": table, "grid": tools.table(table, max(1, start), min(max(1, rows), 200))}

    def source_cells(self, work_id: str, table: str, text: str) -> dict[str, Any]:
        work_id = self.work_id(work_id)
        want = " ".join(text.split()).lower()
        cells = [c for c in self.index(work_id).cells(table) if want and want in " ".join(c["text"].split()).lower()]
        return {
            "work_id": work_id,
            "cells": [
                {"ref": f"{table}!r{c['row']}c{c['col']}", "text": c["text"], "address": c["address"].model_dump()}
                for c in cells[:MAX_PAGE]
            ],
            "total": len(cells),
        }

    def source_cell(self, work_id: str, ref: str) -> dict[str, Any]:
        work_id = self.work_id(work_id)
        found = source_store.REF.fullmatch(ref.strip())
        if not found or not found.group("row"):
            raise NotServed(f"{ref} is not a cell. A cell is written like t3!r4c2.")
        try:
            seen = self.index(work_id).context(found.group("table"), int(found.group("row")), int(found.group("col")))
        except KeyError as error:
            raise NotServed(str(error.args[0])) from error
        return {"work_id": work_id, "ref": ref.strip(), **seen, "address": seen["address"].model_dump()}

    def source_find(self, work_id: str, query: str, limit: int = 8) -> dict[str, Any]:
        work_id = self.work_id(work_id)
        hits = self.index(work_id).find(query, min(max(1, limit), 50))
        return {"work_id": work_id, "passages": [{**h, "address": h["address"].model_dump()} for h in hits]}

    # ---------------------------------------------------------------------------- across all papers

    def names(self) -> sqlite3.Connection:
        """Every name a stage's output prints, by paper, in one search table. Built on first use and
        again when the root has changed."""
        with self.lock:
            signature = self._signature()
            if self._names and self._names[0] == signature:
                return self._names[1]
            db = sqlite3.connect(":memory:", check_same_thread=False)
            db.execute("create virtual table name using fts5(text, kind unindexed, stage unindexed, work unindexed)")
            for stage, read in NAMES.items():
                for work_id in sorted(self.listing().get(stage, {})):
                    seen = {
                        (kind, " ".join(text.split()))
                        for env in self.outputs(work_id, stage)
                        for kind, text in read(env.payload)
                        if text.strip()
                    }
                    db.executemany(
                        "insert into name values(?,?,?,?)", [(t, k, stage, work_id) for k, t in sorted(seen)]
                    )
            db.commit()
            self._names = (signature, db)
            return db

    def search(self, text: str, stage: str = "", limit: int = 20, offset: int = 0) -> dict[str, Any]:
        if stage and stage not in NAMES:
            raise NotServed(f"search reads the names of {', '.join(NAMES)}; {stage!r} is not one of them")
        match = source_store.phrase(text)
        if not match:
            raise NotServed("give some words to search for")
        with self.lock:
            sql = "select text, kind, stage, work from name where name match ?" + (" and stage = ?" if stage else "")
            found = self.names().execute(
                sql + " order by rank limit ?", (match, *([stage] if stage else []), SEARCH_ROWS)
            )
            rows = found.fetchall()
        grouped: dict[tuple[str, str], dict[str, Any]] = {}
        for name, kind, where, work in rows:
            entry = grouped.setdefault(
                (name.lower(), kind), {"name": name, "kind": kind, "stages": set(), "papers": set()}
            )
            entry["stages"].add(where)
            entry["papers"].add(work)
        ranked = sorted(grouped.values(), key=lambda e: (-len(e["papers"]), len(e["name"]), e["name"], e["kind"]))
        shown, paging = page_of(ranked, limit, offset)
        return {
            "names": [
                {"name": e["name"], "kind": e["kind"], "stages": sorted(e["stages"]), "papers": len(e["papers"]),
                 "work_ids": sorted(e["papers"])[:25]}
                for e in shown
            ],
            **paging,
            "cut": len(rows) == SEARCH_ROWS,
        }  # fmt: skip

    # ------------------------------------------------------------- the names of the whole archive

    def corpus(self) -> sqlite3.Connection:
        """Every paper's mentions as one database (kb/pipeline/corpus_db.py). Built on first use and
        again when a mentions output has been written: the outputs of other stages do not change it."""
        with self.lock:
            signature = self._signature("mentions")
            if self._corpus and self._corpus[0] == signature:
                return self._corpus[1]
            papers = []
            for work_id in sorted(self.listing().get("mentions", {})):
                papers.append((work_id, Mentions.model_validate(self.needed(work_id, "mentions").payload)))
            db = corpus_db.build(papers, self.record_names())
            self._corpus = (signature, db)
            return db

    def corpus_names(self, text: str = "", kind: str = "", record: str = "", min_papers: int = 2,
                     limit: int = PAGE, offset: int = 0, proper: bool = False) -> dict[str, Any]:  # fmt: skip
        if record not in ("", "with", "without"):
            raise NotServed('record is "with", "without" or empty')
        limit, offset = min(max(1, limit), MAX_PAGE), max(0, offset)
        return corpus_db.names(self.corpus(), text, kind, record, max(1, min_papers), limit, offset, proper)

    def printed(self, work_id: str, place: str, text: str) -> str | None:
        """The words around a name where a paper prints it, when the paper's text is served."""
        if not self.text or SOURCE not in self.stages:
            return None
        env = self.envelope(work_id, SOURCE) if work_id in self.listing().get(SOURCE, {}) else None
        if env is None:
            return None
        passage = next((p["text"] for p in env.payload["document"].get("passages", []) if p.get("id") == place), None)
        at = passage.find(text) if passage else -1
        if at < 0:
            return None
        return passage[max(0, at - QUOTE[0]) : at + len(text) + QUOTE[1]].strip()

    def corpus_name(self, name: str) -> dict[str, Any]:
        found = corpus_db.name(self.corpus(), name)
        if found is None:
            raise NotServed(f"no paper's mentions print {name!r}; corpus_names lists the names there are")
        for place in found["places"][:QUOTES]:
            quote = self.printed(place["work_id"], place["place"], place["text"])
            if quote:
                place["printed"] = quote
        return found

    def corpus_together(self, name: str, kind: str = "", limit: int = 25) -> dict[str, Any]:
        found = corpus_db.together(self.corpus(), name, kind, min(max(1, limit), MAX_PAGE))
        if found is None:
            raise NotServed(f"no paper's mentions print {name!r}; corpus_names lists the names there are")
        return found


INSTRUCTIONS = """Everything the paper-to-database pipeline has stored for each paper: what its source files print
(tables and prose, each with an address into the archived file), the values extracted, the names
found, the table readings, the paper's systems and data, the link decisions and the records written.

These are the pipeline's own outputs, as it stored them; a record's `status` says how far it has got.

Suggested order: overview for what is stored; papers to find a paper's id; paper for what each stage
holds for it; values for its extracted values with their links; output for any stage's stored output
(walk into it with path); search for a name across all papers; corpus_names, corpus_name and
corpus_together for the names counted over the whole archive. Where the server offers them,
source_tables, source_table, source_cell and source_find read what the paper itself prints."""


def loopback(host: str) -> bool:
    """Whether a host name or address reaches this machine only."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def build_server(derived: Derived) -> Any:
    """The MCP server over a root. Every tool only reads."""
    from mcp.server.mcpserver import MCPServer
    from mcp.server.mcpserver.exceptions import ToolError
    from mcp.types import ToolAnnotations

    server = MCPServer(name="rewire-pipeline", version="1", instructions=INSTRUCTIONS)
    read_only = ToolAnnotations(
        read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False
    )

    def served(call: Callable[..., dict[str, Any]], *args: Any) -> dict[str, Any]:
        try:
            with derived.lock:  # one call at a time: the search databases are single connections
                return call(*args)
        except NotServed as error:
            raise ToolError(str(error)) from error

    @server.tool(annotations=read_only)
    def overview() -> dict[str, Any]:
        """Each pipeline stage, what its stored output holds, how many papers have one, and the
        folders under the root that are not stage outputs."""
        return served(derived.overview)

    @server.tool(annotations=read_only)
    def papers(query: str = "", stage: str = "", limit: int = PAGE, offset: int = 0) -> dict[str, Any]:
        """The papers with stored outputs: id, title and the stages each has. query words must all be
        in the id or title; stage keeps the papers that have that stage's output."""
        return served(derived.papers, query, stage, limit, offset)

    @server.tool(annotations=read_only)
    def paper(work_id: str) -> dict[str, Any]:
        """One paper: its archived files and code links and, for each stage, the version, status,
        eval and how many items each list of its output holds."""
        return served(derived.paper, work_id)

    @server.tool(annotations=read_only)
    def output(
        work_id: str, stage: str, path: str = "", limit: int = PAGE, offset: int = 0, version: str = ""
    ) -> dict[str, Any]:
        """The stored output of one stage for one paper (the newest that ended ok, or a version).
        path is a JSON Pointer into it, such as /tables/0/blocks. A list is paged with limit and
        offset. A part too long to send comes back as its outline: go deeper with path."""
        return served(derived.output, work_id, stage, path, limit, offset, version)

    @server.tool(annotations=read_only)
    def values(work_id: str, text: str = "", table: str = "", limit: int = PAGE, offset: int = 0) -> dict[str, Any]:
        """Each value extracted from a paper, with its labels and address, the record the linker
        chose for it (system, benchmark, dataset) and what the records stage did with it. text keeps
        values whose printed value or a label holds it; table keeps one table (the extractor's
        table_ref)."""
        return served(derived.values, work_id, text, table, limit, offset)

    @server.tool(annotations=read_only)
    def search(text: str, stage: str = "", limit: int = 20, offset: int = 0) -> dict[str, Any]:
        """A name across every paper: the systems, datasets, benchmarks, metrics and labels that the
        mentions, extract, cast, link and records outputs print, with how many papers print each and
        which. All words must match. stage keeps one stage's names. The first call reads every
        paper's outputs and can take a while on a large root."""
        return served(derived.search, text, stage, limit, offset)

    @server.tool(annotations=read_only)
    def rows(
        schema: str = "", table: str = "", work_id: str = "", text: str = "", limit: int = PAGE, offset: int = 0
    ) -> dict[str, Any]:
        """The rows that a schema file's tables were filled with from papers (a run given --schema).
        With no table: each schema, its tables and how many rows and papers each has. With a table:
        its rows across papers, each field as printed; text keeps rows where every word is in some
        field; work_id keeps one paper. not_from_a_cell names the fields read from a figure or text of the
        extraction; given_as_text names the fields the reader copied from the paper's text, each with the
        passage or table that prints it (a row read from running text has every field there).
        The address of each value is in the stored output: output(work_id, "rows")."""
        return served(derived.rows, schema, table, work_id, text, limit, offset)

    @server.tool(annotations=read_only)
    def corpus_names(
        text: str = "",
        kind: str = "",
        record: str = "",
        min_papers: int = 2,
        limit: int = PAGE,
        offset: int = 0,
        proper: bool = False,
    ) -> dict[str, Any]:
        """The names a span tagger marked, counted over every paper, most papers first. Spellings
        that differ in case, spacing or punctuation are one name, and so are a short form and its
        long form where papers define one. text keeps names whose spelling holds it; kind is system,
        dataset, metric or task; record "without" keeps names no stored record holds, "with" the
        others; proper keeps names printed with a capital or a digit, leaving out common words such as
        "training set"."""
        return served(derived.corpus_names, text, kind, record, min_papers, limit, offset, proper)

    @server.tool(annotations=read_only)
    def corpus_name(name: str) -> dict[str, Any]:
        """One name across the archive: each spelling and who found it, the long forms papers give
        it, the kinds it was tagged as, the papers, some places with the words around it, the
        records that hold it, and the names and records spelled nearly the same. Read this before
        proposing a record: near_names shows second spellings and near_records what the store has."""
        return served(derived.corpus_name, name)

    @server.tool(annotations=read_only)
    def corpus_together(name: str, kind: str = "", limit: int = 25) -> dict[str, Any]:
        """The names printed in the same passage, caption or table as a name, by how many papers
        print the two together: for a system, the datasets and metrics it is reported with."""
        return served(derived.corpus_together, name, kind, limit)

    if derived.text:
        _source_tools(server, derived, served, read_only)
    return server


def _source_tools(server: Any, derived: Derived, served: Callable[..., dict[str, Any]], read_only: Any) -> None:
    @server.tool(annotations=read_only)
    def source_tables(work_id: str, query: str = "") -> dict[str, Any]:
        """The tables a paper's files print: id (t3), label, caption, size and how each was read.
        query words must all be in the label, caption or footnotes."""
        return served(derived.source_tables, work_id, query)

    @server.tool(annotations=read_only)
    def source_table(work_id: str, table: str, start: int = 1, rows: int = 60) -> dict[str, Any]:
        """One table as a grid with numbered rows (r) and columns (c), from row start."""
        return served(derived.source_table, work_id, table, start, rows)

    @server.tool(annotations=read_only)
    def source_cells(work_id: str, table: str, text: str) -> dict[str, Any]:
        """The cells of a table that print some text, as references like t3!r4c2, each with the
        address of the place in the archived file."""
        return served(derived.source_cells, work_id, table, text)

    @server.tool(annotations=read_only)
    def source_cell(work_id: str, ref: str) -> dict[str, Any]:
        """One cell (t3!r4c2): what it prints, its table's caption and footnotes, the headings above
        it, the labels in its row, and its address in the archived file."""
        return served(derived.source_cell, work_id, ref)

    @server.tool(annotations=read_only)
    def source_find(work_id: str, query: str, limit: int = 8) -> dict[str, Any]:
        """Passages of a paper's prose that hold every word of the query, best first, each with its
        section and its address in the archived file."""
        return served(derived.source_find, work_id, query, limit)


def serve(root: Path, transport: str = "stdio", host: str = "127.0.0.1", port: int = 8765) -> int:
    """Run the server until it is stopped. On a host other machines can reach it serves the
    extracted data and leaves out the text of archived files (specification, rule P13)."""
    server = build_server(Derived(root, text=transport == "stdio" or loopback(host)))
    if transport == "stdio":
        server.run("stdio")
    else:
        server.run("streamable-http", host=host, port=port)
    return 0

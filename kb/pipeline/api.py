"""The read API over the archive, the corpus and the derived data, and its HTTP form.

Three layers, one API (specification, section 8.1.1):

    archive     what the bucket index says is archived: works, their files, roles, licences and
                code links, and the works merged or withdrawn (`Archive`, from `index/`)
    corpus      what each archived file prints, with addresses (`Derived`, the source store)
    derived     every stage's stored output and the counts over all papers (`Derived`)

`operations` is the API: each operation is a function with typed parameters that returns plain
data. Nothing else reads the folders. Two thin layers sit on it and add nothing of their own:

    HTTP    GET /api lists the operations; GET /api/<operation>?<parameter>=<value> calls one (`routes`)
    MCP     one tool for each operation, with the same name, parameters and description
            (`kb.pipeline.serve.build_server`)

An operation is private when it returns what archived files print (rule L3). Private operations
are offered only on this machine (rule P13); the rest may be served to anyone.
"""

from __future__ import annotations

import inspect
import json
from collections import Counter
from collections.abc import Callable
from pathlib import Path
from typing import Any

from kb.pipeline.serve import MAX_PAGE, PAGE, Derived, NotServed, page_of
from kb.pipeline.tables import Tables

Operation = Callable[..., dict[str, Any]]
WORK_FIELDS = ("work_id", "kind", "title", "year", "roles", "licences", "flags")


def read_jsonl(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()] if path.is_file() else []


class Archive:
    """Read-only access to the bucket index (specification, section 5): what the archive holds.
    It reads `index/` only, never the archived files, so all of it may be served to anyone."""

    def __init__(self, index: Path | None):
        self.index = Path(index) if index else None
        self._read: tuple[Any, dict[str, Any]] | None = None

    def _held(self) -> dict[str, Any]:
        """The index, read again when a build has replaced it."""
        if self.index is None or not (self.index / "works.jsonl").is_file():
            raise NotServed("this server was started without the bucket index (pipeline serve --index <folder>)")
        stat = (self.index / "works.jsonl").stat()
        seen = (stat.st_mtime_ns, stat.st_size)
        if self._read is None or self._read[0] != seen:
            files: dict[str, list[dict]] = {}
            for row in read_jsonl(self.index / "files.jsonl"):
                files.setdefault(row["work_id"], []).append(row)
            report = self.index / "report.json"
            self._read = (seen, {
                "works": {w["work_id"]: w for w in read_jsonl(self.index / "works.jsonl")},
                "files": files,
                "merged": {m["work_id"]: m for m in read_jsonl(self.index / "merged.jsonl")},
                "withdrawn": read_jsonl(self.index / "withdrawn.jsonl"),
                "report": json.loads(report.read_text()) if report.is_file() else {},
            })  # fmt: skip
        return self._read[1]

    def overview(self) -> dict[str, Any]:
        held = self._held()
        files = [f for rows in held["files"].values() for f in rows]
        return {
            "works": len(held["works"]),
            "works_by_kind": dict(Counter(w.get("kind") or "" for w in held["works"].values()).most_common()),
            "works_with_code_links": sum(1 for w in held["works"].values() if w.get("code_repositories")),
            "files": len(files),
            "files_by_role": dict(Counter(f.get("role") or "" for f in files).most_common()),
            "bytes": sum(f.get("bytes") or 0 for f in files),
            "merged_works": len(held["merged"]),
            "withdrawn_files": len(held["withdrawn"]),
            "last_build": held["report"],
        }

    def works(
        self,
        query: str = "",
        kind: str = "",
        role: str = "",
        year: int = 0,
        code: bool = False,
        limit: int = PAGE,
        offset: int = 0,
    ) -> dict[str, Any]:
        held = self._held()
        words = query.lower().split()
        found = []
        for work in held["works"].values():
            text = f"{work['work_id']} {work.get('title') or ''}".lower()
            if (
                all(word in text for word in words)
                and (not kind or work.get("kind") == kind)
                and (not role or role in (work.get("roles") or []))
                and (not year or work.get("year") == year)
                and (not code or work.get("code_repositories"))
            ):
                found.append({
                    **{k: work.get(k) for k in WORK_FIELDS},
                    "files": len(held["files"].get(work["work_id"], [])),
                    "code_repositories": len(work.get("code_repositories") or []),
                })  # fmt: skip
        found.sort(key=lambda w: w["work_id"])
        rows, page = page_of(found, limit, offset)
        return {**page, "works": rows}

    def work_id(self, given: str) -> tuple[str, str]:
        """The id the archive holds a work under, and the merged-away id it was asked by, if any
        (rule A36). Case is ignored, as a DOI's is."""
        held = self._held()
        ids = {i.lower(): i for i in held["works"]}
        merged = {i.lower(): (i, m["into"].lower()) for i, m in held["merged"].items()}
        wanted = given.strip().lower()
        if wanted in ids:
            return ids[wanted], ""
        if wanted in merged and merged[wanted][1] in ids:
            return ids[merged[wanted][1]], merged[wanted][0]
        raise NotServed(f"the archive holds no work {given!r}; archive_works finds a work's id")

    def work(self, work_id: str) -> dict[str, Any]:
        held = self._held()
        found, asked_as = self.work_id(work_id)
        work = held["works"][found]
        return {
            **work,
            **({"asked_as": asked_as, "merged": held["merged"][asked_as]} if asked_as else {}),
            "files": held["files"].get(found, []),
            "withdrawn_files": [w for w in held["withdrawn"] if w.get("work_id") == found],
        }

    def files(
        self,
        work_id: str = "",
        role: str = "",
        sha256: str = "",
        media_type: str = "",
        limit: int = PAGE,
        offset: int = 0,
    ) -> dict[str, Any]:
        held = self._held()
        of = [self.work_id(work_id)[0]] if work_id else sorted(held["files"])
        found = [
            f
            for work in of
            for f in held["files"].get(work, [])
            if (not role or f.get("role") == role)
            and (not sha256 or f.get("sha256") == sha256.lower())
            and (not media_type or f.get("media_type") == media_type)
        ]
        rows, page = page_of(found, limit, offset)
        return {**page, "files": rows}


def operations(derived: Derived, archive: Archive, tables: Tables | None = None) -> dict[str, Operation]:
    """Every operation of the API by name. One call runs at a time: the search databases are single
    connections. The operations that return what archived files print are left out when `derived`
    was opened without the text (rule P13)."""
    found: dict[str, Operation] = {}
    tables = tables or Tables(derived.root)

    def operation(call: Operation) -> Operation:
        found[call.__name__] = call
        return call

    def served(call: Callable[..., dict[str, Any]], *args: Any) -> dict[str, Any]:
        with derived.lock:
            return call(*args)

    # ------------------------------------------------------------------------------- the archive

    @operation
    def archive_overview() -> dict[str, Any]:
        """What the archive holds, from the bucket index: works by kind, files by role, bytes, how
        many works carry links to code, how many were merged or had files withdrawn, and what the
        last build did."""
        return served(archive.overview)

    @operation
    def archive_works(
        query: str = "", kind: str = "", role: str = "", year: int = 0, code: bool = False,
        limit: int = PAGE, offset: int = 0,
    ) -> dict[str, Any]:  # fmt: skip
        """The archived works: id, kind, title, year, the roles of their files, licences and flags.
        query words must all be in the id or title; kind, year and role (a file role the work holds,
        such as article-xml) keep the works that match; code keeps works with links to code."""
        return served(archive.works, query, kind, role, year, code, limit, offset)

    @operation
    def archive_work(work_id: str) -> dict[str, Any]:
        """One archived work as the index holds it: its metadata, links to code, the ids of works
        merged into it, each file (sha256, name, archive path, role, media type, bytes, origin,
        licence) and the files withdrawn from it. An id that was merged away answers with the work
        that stays and says so in asked_as."""
        return served(archive.work, work_id)

    @operation
    def archive_files(
        work_id: str = "", role: str = "", sha256: str = "", media_type: str = "", limit: int = PAGE, offset: int = 0
    ) -> dict[str, Any]:
        """The archived files, each with its work, archive path, role, media type, bytes, origin and
        licence. work_id keeps one work's files, role one role, media_type one type, and sha256 finds
        every work that holds a file."""
        return served(archive.files, work_id, role, sha256, media_type, limit, offset)

    # ------------------------------------------------------------------------- the derived data

    @operation
    def overview() -> dict[str, Any]:
        """Each pipeline stage, what its stored output holds, how many papers have one, and the
        folders under the root that are not stage outputs."""
        return served(derived.overview)

    @operation
    def papers(query: str = "", stage: str = "", limit: int = PAGE, offset: int = 0) -> dict[str, Any]:
        """The papers with stored outputs: id, title and the stages each has. query words must all be
        in the id or title; stage keeps the papers that have that stage's output."""
        return served(derived.papers, query, stage, limit, offset)

    @operation
    def paper(work_id: str) -> dict[str, Any]:
        """One paper: its archived files and code links and, for each stage, the version, status,
        eval and how many items each list of its output holds."""
        return served(derived.paper, work_id)

    @operation
    def output(
        work_id: str, stage: str, path: str = "", limit: int = PAGE, offset: int = 0, version: str = ""
    ) -> dict[str, Any]:
        """The stored output of one stage for one paper (the newest that ended ok, or a version).
        path is a JSON Pointer into it, such as /tables/0/blocks. A list is paged with limit and
        offset. A part too long to send comes back as its outline: go deeper with path."""
        return served(derived.output, work_id, stage, path, limit, offset, version)

    @operation
    def values(work_id: str, text: str = "", table: str = "", limit: int = PAGE, offset: int = 0) -> dict[str, Any]:
        """Each value extracted from a paper, with its labels and address, the record the linker
        chose for it (system, benchmark, dataset) and what the records stage did with it. text keeps
        values whose printed value or a label holds it; table keeps one table (the extractor's
        table_ref)."""
        return served(derived.values, work_id, text, table, limit, offset)

    @operation
    def search(text: str, stage: str = "", limit: int = 20, offset: int = 0) -> dict[str, Any]:
        """A name across every paper: the systems, datasets, benchmarks, metrics and labels that the
        mentions, extract, cast, link and records outputs print, with how many papers print each and
        which. All words must match. stage keeps one stage's names. The first call reads every
        paper's outputs and can take a while on a large root."""
        return served(derived.search, text, stage, limit, offset)

    @operation
    def rows(
        schema: str = "",
        table: str = "",
        work_id: str = "",
        text: str = "",
        limit: int = PAGE,
        offset: int = 0,
        stored: bool = False,
        schema_sha256: str = "",
    ) -> dict[str, Any]:
        """The rows that a schema file's tables were filled with from papers (a run given --schema).
        With no table: each schema file, its sha256, its tables, how many rows it has and the ids of
        the papers that have rows of it; schema_sha256 keeps one schema file, since two can share a
        name. With a table:
        its rows across papers, each field as printed; text keeps rows where every word is in some
        field; work_id keeps one paper. not_from_a_cell names the fields read from a figure or text of the
        extraction; given_as_text names the fields the reader copied from the paper's text, each with the
        passage or table that prints it (a row read from running text has every field there).
        stored adds each field as it is stored: its value, its address in the archived file, its
        origin and the place that quotes it."""
        return served(derived.rows, schema, table, work_id, text, limit, offset, stored, schema_sha256)

    @operation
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

    @operation
    def corpus_name(name: str) -> dict[str, Any]:
        """One name across the archive: each spelling and who found it, the long forms papers give
        it, the kinds it was tagged as, the papers, some places with the words around it, the
        records that hold it, and the names and records spelled nearly the same. Read this before
        proposing a record: near_names shows second spellings and near_records what the store has."""
        return served(derived.corpus_name, name)

    @operation
    def corpus_together(name: str, kind: str = "", limit: int = 25) -> dict[str, Any]:
        """The names printed in the same passage, caption or table as a name, by how many papers
        print the two together: for a system, the datasets and metrics it is reported with."""
        return served(derived.corpus_together, name, kind, limit)

    @operation
    def same_as(name: str, kind: str = "", limit: int = 20) -> dict[str, Any]:
        """The other printed names that are the same thing as a name, each with the record that
        holds both (when one does), a score from 0 to 1, one line of evidence and how many papers
        print it: a record's other names, a short form or long form papers define, a second
        spelling, the same name written with a noun after it ("ClinVar database"). kind (dataset,
        benchmark, task, system or method, metric) keeps records of that kind; any other word is
        ignored. A name no paper prints gives an empty list. Show the evidence with a pair you
        join; a score is not a judgement."""
        return served(derived.same_as, name, kind, limit)

    # ------------------------------------------- every paper's tables at once (kb/pipeline/tables.py)

    @operation
    def tables_overview() -> dict[str, Any]:
        """The table files beside each paper's stored outputs (value, link, fate, record, mention,
        reading, member, data, comparison, row, paper): for each table, its columns, how many files
        and rows it has over all papers and how many papers have it. They hold each work's current
        output of each stage."""
        return served(tables.overview)

    @operation
    def table_rows(table: str, work_id: str = "", text: str = "", limit: int = PAGE, offset: int = 0) -> dict[str, Any]:
        """Rows of one of those tables across every paper, read from the papers' own files: work_id
        keeps one paper, text the rows where some field holds it. A list or object field is JSON text."""
        return served(tables.rows, table, work_id, text, limit, offset)

    if not derived.text:
        return found

    @operation
    def query(sql: str, limit: int = PAGE) -> dict[str, Any]:
        """One SELECT statement (DuckDB SQL) over those tables, for a question no other operation
        answers: joins and counts across papers, such as
        select dataset_printed, count(distinct work_id) from value group by 1 order by 2 desc.
        Each table is a view named as in tables_overview; every column is text. At most 2,000 rows."""
        return served(tables.query, sql, limit)

    # ----------------------------------------------------------- the corpus: private (rule L3)

    @operation
    def source_tables(work_id: str, query: str = "") -> dict[str, Any]:
        """The tables a paper's files print: id (t3), label, caption, size and how each was read.
        query words must all be in the label, caption or footnotes."""
        return served(derived.source_tables, work_id, query)

    @operation
    def source_table(work_id: str, table: str, start: int = 1, rows: int = 60) -> dict[str, Any]:
        """One table as a grid with numbered rows (r) and columns (c), from row start."""
        return served(derived.source_table, work_id, table, start, rows)

    @operation
    def source_cells(work_id: str, table: str, text: str) -> dict[str, Any]:
        """The cells of a table that print some text, as references like t3!r4c2, each with the
        address of the place in the archived file."""
        return served(derived.source_cells, work_id, table, text)

    @operation
    def source_cell(work_id: str, ref: str) -> dict[str, Any]:
        """One cell (t3!r4c2): what it prints, its table's caption and footnotes, the headings above
        it, the labels in its row, and its address in the archived file."""
        return served(derived.source_cell, work_id, ref)

    @operation
    def source_find(work_id: str, query: str, limit: int = 8) -> dict[str, Any]:
        """Passages of a paper's prose that hold every word of the query, best first, each with its
        section and its address in the archived file."""
        return served(derived.source_find, work_id, query, limit)

    return found


TYPES: dict[Any, str] = {"str": "string", "int": "integer", "bool": "boolean"}


def described(found: dict[str, Operation]) -> list[dict[str, Any]]:
    """Each operation as a caller needs it: name, what it answers and its parameters."""
    out = []
    for name, call in found.items():
        parameters = [
            {
                "name": p.name,
                "type": TYPES[str(p.annotation)],
                **({"required": True} if p.default is p.empty else {"default": p.default}),
            }
            for p in inspect.signature(call).parameters.values()
        ]
        doc = " ".join((call.__doc__ or "").split())
        out.append({"name": name, "path": f"/api/{name}", "description": doc, "parameters": parameters})
    return out


def typed(name: str, kind: str, value: str) -> Any:
    """A query-string value as the parameter's type."""
    if kind == "integer":
        try:
            return int(value)
        except ValueError:
            raise NotServed(f"{name} must be a whole number, not {value!r}") from None
    if kind == "boolean":
        if value.lower() not in ("true", "false", "1", "0"):
            raise NotServed(f"{name} must be true or false, not {value!r}")
        return value.lower() in ("true", "1")
    return value


def answer(found: dict[str, Operation], name: str, given: dict[str, str]) -> tuple[int, dict[str, Any]]:
    """The HTTP status and body for one call of an operation with query-string parameters."""
    if name not in found:
        return 404, {"error": f"no operation named {name!r}", "operations": sorted(found)}
    parameters = {p["name"]: p for p in next(d for d in described(found) if d["name"] == name)["parameters"]}
    try:
        unknown = sorted(set(given) - set(parameters))
        if unknown:
            raise NotServed(f"{name} takes no parameter {unknown[0]!r}; it takes {', '.join(parameters) or 'none'}")
        missing = [p for p, spec in parameters.items() if spec.get("required") and p not in given]
        if missing:
            raise NotServed(f"{name} needs {missing[0]}")
        return 200, found[name](**{k: typed(k, parameters[k]["type"], v) for k, v in given.items()})
    except NotServed as error:
        return 400, {"error": str(error)}


ABOUT = (
    "Read-only API over the archive (the bucket index), the corpus (what each archived file prints) "
    "and the data derived from it. Call GET /api/<operation> with the parameters as a query string. "
    f"A list is paged with limit (at most {MAX_PAGE}) and offset. The same operations are the tools of "
    "the MCP server at /mcp."
)


def routes(server: Any, found: dict[str, Operation]) -> None:
    """Add the HTTP form of the API to the server that also serves MCP: the same operations,
    nothing more."""
    from starlette.requests import Request
    from starlette.responses import JSONResponse

    @server.custom_route("/api", methods=["GET"])
    async def listed(request: Request) -> JSONResponse:
        return JSONResponse({"about": ABOUT, "operations": described(found)})

    @server.custom_route("/api/{name}", methods=["GET"])
    async def called(request: Request) -> JSONResponse:
        status, body = answer(found, request.path_params["name"], dict(request.query_params))
        return JSONResponse(body, status_code=status)

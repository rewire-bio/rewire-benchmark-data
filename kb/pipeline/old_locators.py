"""Which stored results can be given an exact address, from the prose locator they carry (gap G11).

    uv run python -m kb.pipeline.old_locators plan --index <dir> --keys <out.tsv>
    uv run python -m kb.pipeline.old_locators run --index <dir> --objects <dir> --out <dir>

Results stored before records held an address say where their value is in words: "Additional file 1,
sheet 'TableS6' cell E10, row 'Pancreas (8k)', column 'Harmony'". `run` reads each source's files
into the store (kb/pipeline/structure) and looks for the value there. It changes no record: it
writes `addresses.jsonl`, one proposed address per result, and `report.json`, the counts.

A result is `confirmed` only when one cell prints its value and the locator's own words agree:
the cell it names, or its table number, or a label it quotes that stands in the cell's row, column
or caption. A value printed once with nothing to confirm it is counted as `value only` and gets no
address, because a number can be printed once by chance.

No model is called. PDF tables are not read, so results from a PDF alone are counted, not placed.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

from kb.pipeline import works as works_of
from kb.pipeline.contracts import Work, WorkFile
from kb.pipeline.stage import ROOT
from kb.pipeline.structure import read, store
from kb.pipeline.structure.locate import Locator, same, squash
from kb.pipeline.structure.model import Address, Cell, Table

RESULTS = ROOT / "data/evidence/results"
MAX_BYTES = 15_000_000  # a larger file is counted as not read
SLOW = 30.0  # seconds after which a work is named in the log
SHEET = re.compile(
    r"sheet\s+['\"\u2018\u201c]([^'\"\u2019\u201d]+)['\"\u2019\u201d]|([^\s;,/]+)!(?=\$?[A-Z]+\$?\d)", re.I
)
CELL = re.compile(r"(?:\bcells?\s+|!)([A-Z]{1,3}[1-9]\d*)\b(?!:)")
QUOTED = re.compile(r"['\"\u2018\u201c]([^'\"\u2018\u2019\u201c\u201d]{2,})['\"\u2019\u201d]")
TABLE = re.compile(r"\btable\s*\.?\s*(s?\d+[a-z]?)\b", re.I)

CONFIRMED = ("named cell", "words agree")
NOT_READ = "none of the source's files is read by the store"
NOWHERE = "no cell prints the value"
WITH_PDF = "no cell prints the value, and the work also holds a PDF"
CUT = "no cell prints the value, and a table of the work was cut at the size limit"
IN_PDF = "the source is a PDF, whose tables this report does not read"
SEVERAL = "several cells fit"
VALUE_ONLY = "value only"
ELSEWHERE = "the named cell prints something else"


def hints(text: str) -> dict:
    sheet = SHEET.search(text)
    name = (sheet.group(1) or sheet.group(2)) if sheet else None
    return {
        "sheet": name,
        "cell": m.group(1) if (m := CELL.search(text)) else None,
        "tables": {t.lower() for t in TABLE.findall(text)},
        "labels": sorted({squash(q) for q in QUOTED.findall(text) if q != name and squash(q)}),
    }


def on_sheet(cell: Cell, sheet: str | None) -> bool:
    return not sheet or cell.address.kind != "sheet-cell" or cell.address.value.startswith(f"'{sheet}'!")


def parts(locator: Locator, shas: Iterable[str]) -> list[tuple[str, str | None]]:
    """The files, and the members of archives, that hold tables."""
    if not hasattr(locator, "parts"):
        locator.parts = sorted({k[:2] for k in locator.by_text}, key=str)  # type: ignore[attr-defined]
    return [p for p in locator.parts if p[0] in shas]  # type: ignore[attr-defined]


def place(value: str, text: str, shas: Iterable[str], locator: Locator) -> tuple[Address | None, str]:
    """The address of a result's value, and how it was found or why it was not."""
    held = set(shas) & locator.files
    if not held:
        return None, NOT_READ
    want = hints(text)
    if want["cell"]:
        letters, row = re.fullmatch(r"([A-Z]+)(\d+)", want["cell"]).groups()  # type: ignore[union-attr]
        at = (int(row), read.column_number(letters))
        there = [
            c
            for part in parts(locator, held)
            for _, c in locator.by_place.get((*part, *at), [])
            if c.address.kind in ("sheet-cell", "csv-cell") and on_sheet(c, want["sheet"])
        ]
        fits = [c for c in there if same(value, c.text)]
        if len(fits) == 1:
            return fits[0].address, "named cell"
        if there:
            return None, SEVERAL if fits else ELSEWHERE
    prints = [
        (t, c)
        for part in parts(locator, held)
        for t, c in locator.by_text.get((*part, squash(value)), [])
        if on_sheet(c, want["sheet"])
    ]
    if not prints:
        return None, NOWHERE
    scored = [(agreement(want, t, c, locator), c) for t, c in prints]
    best = max(s for s, _ in scored)
    top = [c for s, c in scored if s == best]
    if len(top) > 1:
        return None, SEVERAL
    return (top[0].address, "words agree") if best else (None, VALUE_ONLY)


def agreement(want: dict, table: Table, cell: Cell, locator: Locator) -> int:
    around = locator.around(table, cell)
    numbers = {t.lower() for t in TABLE.findall(f"{table.label} {table.caption}")}
    return sum(label in around for label in want["labels"]) + bool(want["tables"] & numbers)


def results(folder: Path = RESULTS) -> dict[str, list[dict]]:
    """Results with a locator and no address yet, by their first source record."""
    out = defaultdict(list)
    for path in sorted(folder.rglob("*.jsonl")):
        for r in works_of.read_jsonl(path):
            a = r["attributes"]
            if r["kind"] == "result" and r["source_ids"] and not (a.get("locator") or {}).get("address"):
                out[r["source_ids"][0]].append(
                    {"id": r["id"], "value": str(a.get("printed_value") or ""), "text": a.get("source_locator") or ""}
                )
    return dict(out)


Job = tuple[Work, list[WorkFile], dict[str, list[dict]]]


def jobs(works: list[Work], by_source: dict[str, list[dict]]) -> list[Job]:
    """Each work with results: the files to read, and its results by source record."""
    out = []
    for w in works:
        mine = {s: by_source[s] for s in sorted({s for f in w.files for s in f.source_ids or []}) if s in by_source}
        files = [f for f in w.files if (f.bytes or 0) <= MAX_BYTES]
        if mine:
            out.append((w, files, mine))
    return out


def one(job: Job, get: Callable[[str], bytes | None]) -> list[dict]:
    """A row per result of one work. A result is looked for in the files of its own source record,
    then in the work's other files (a supplement is often filed under another record)."""
    work, files, mine = job
    held = [(f.sha256, f.role, f.sha256[:12], data) for f in files if (data := get(f.sha256)) is not None]
    # Without a table reader the store takes only prose from a PDF, and parsing it is most of the time.
    pdfs = {sha for sha, _, _, data in held if data.startswith(b"%PDF")}
    held = [h for h in held if h[0] not in pdfs]
    document = store.build(work.work_id, held)
    locator = Locator(document)
    cut = any("not read: the table has" in why for why in document.unread.values())
    data_of, cache = {sha: data for sha, _, _, data in held}, {}
    rows = []
    for source, items in mine.items():
        own = [f.sha256 for f in files if source in (f.source_ids or [])]
        for r in items:
            found, how = place(r["value"], r["text"], own, locator)
            if found is None and how in (NOT_READ, NOWHERE):
                found, how = place(r["value"], r["text"], [f.sha256 for f in files], locator)
            if found and read.resolve(found, data_of[found.file], found.file[:12], cache) != found.exact:
                found, how = None, "the address does not lead back to the text"
            if how == NOT_READ and pdfs & set(own):
                how = IN_PDF
            elif how == NOWHERE and (pdfs or cut):  # where the value may be printed instead
                how = WITH_PDF if pdfs else CUT
            address = found.model_dump(exclude_none=True) if found else None
            rows.append({"id": r["id"], "work_id": work.work_id, "how": how, "address": address})
    return rows


def once(rows: list[dict]) -> list[dict]:
    """One row per result: a source record filed under two works is read twice, and the row that
    found an address is the one kept."""
    best: dict[str, dict] = {}
    for r in rows:
        if r["id"] not in best or (r["address"] and not best[r["id"]]["address"]):
            best[r["id"]] = r
    return list(best.values())


def report(rows: list[dict], total: int) -> dict:
    how = Counter(r["how"] for r in rows)
    confirmed = sum(how[k] for k in CONFIRMED)
    kinds = Counter(r["address"]["kind"] for r in rows if r["address"])
    return {
        "results": total,
        "confirmed": confirmed,
        "confirmed_share": round(confirmed / total, 4) if total else None,
        "outcome": {**dict(how.most_common()), "the source has no file in the archive": total - len(rows)},
        "address_kinds": dict(kinds.most_common()),
        "works": len({r["work_id"] for r in rows}),
    }


class Reader:
    """Reads an object from a folder; a class so that a worker process can be handed it."""

    def __init__(self, folder: Path):
        self.folder = folder  # only the path: a worker process is sent a copy of this object

    def __call__(self, job: Job) -> list[dict]:
        started = time.monotonic()
        try:
            return one(job, works_of.object_reader(self.folder, missing))
        except Exception as error:  # one unreadable work is counted, and does not end the report
            how = f"the work could not be read: {type(error).__name__}"
            ids = [r["id"] for items in job[2].values() for r in items]
            return [{"id": i, "work_id": job[0].work_id, "how": how, "address": None} for i in ids]
        finally:
            took = time.monotonic() - started
            if took >= SLOW:  # the log of a run that does not finish must say where the time went
                n = sum(len(v) for v in job[2].values())
                print(f"{job[0].work_id}: {took:.0f} s, {len(job[1])} files, {n} results", file=sys.stderr, flush=True)


def missing(sha: str) -> None:
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("command", choices=("plan", "run"))
    ap.add_argument("--index", type=Path, required=True)
    ap.add_argument("--keys", type=Path)
    ap.add_argument("--objects", type=Path)
    ap.add_argument("--out", type=Path)
    ap.add_argument("--workers", type=int, default=1)
    args = ap.parse_args(argv)
    by_source = results()
    todo = jobs(works_of.from_index(args.index, works_of.from_repository()), by_source)
    if args.command == "plan":
        paths = {f.sha256: f.path for _, files, _ in todo for f in files}
        args.keys.write_text("".join(f"{sha}\t{path}\n" for sha, path in sorted(paths.items())))
        print(f"{len(todo)} works, {len(paths)} files")
        return 0
    reader = Reader(args.objects)
    if args.workers > 1:  # pragma: no cover - the same calls in other processes
        # No max_tasks_per_child: on Python 3.12 a pool that replaces its workers stops for good
        # after a few hundred tasks, which held the first real runs until their time limit.
        with ProcessPoolExecutor(args.workers) as pool:
            rows = [r for part in pool.map(reader, todo) for r in part]
    else:
        rows = [r for job in todo for r in reader(job)]
    rows = once(rows)
    out = report(rows, sum(len(v) for v in by_source.values()))
    args.out.mkdir(parents=True, exist_ok=True)
    placed = [r for r in rows if r["address"]]
    (args.out / "addresses.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in placed))
    every = [{"id": r["id"], "work_id": r["work_id"], "how": r["how"]} for r in rows]
    (args.out / "outcomes.jsonl").write_text("".join(json.dumps(r, sort_keys=True) + "\n" for r in every))
    (args.out / "report.json").write_text(json.dumps(out, indent=1) + "\n")
    print(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    sys.exit(main())

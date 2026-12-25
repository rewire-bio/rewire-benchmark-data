"""Builds the linking benchmark from the record store.

One item is one distinct mention in one paper: the words that locate a result (its source locator
and the quoted row and column labels in it), with the canonical system, benchmark and dataset the
store gives that result. For each slot the item also says whether the entity is known without this
paper ("existing": another paper's results belong to it, or it has a source outside this paper) or
only through it ("new"). A matcher is always asked with this paper's own records hidden, so
"existing" means it should find the record and "new" means it should say there is none.

A second set, the gold set, takes the same truth for the dev gold papers but uses as input what
the extractor sees: the row labels, column headers and caption of the gold cell.

    python3 kb/linking/link_benchmark.py            # rewrite kb/linking/benchmark/*.jsonl.gz and manifest.json
    python3 kb/linking/link_benchmark.py --check    # fail if the committed files differ from a rebuild
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import json
import re
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from link_store import SLOTS, Store, norm  # noqa: E402

HERE = Path(__file__).resolve().parent
OUT = HERE / "benchmark"
GOLD = HERE.parent / "gold/dev"
QUOTED = re.compile(r"""'([^']{2,80})'|"([^"]{2,80})"|“([^”]{2,80})”""")
TEST_SHARE = 0.3


def labels(locator: str) -> list[str]:
    return [next(g for g in m.groups() if g) for m in QUOTED.finditer(locator)]


def split_of(paper: str, dev_papers: set[str], parts: set[str] | None = None) -> str:
    """Fixed by the paper id, so a paper never moves. Dev gold papers are always dev. A paper made
    of several earlier groups (`Store.parts`) is test only when every one of them was, so nothing
    that was ever a development paper can turn up in the test set."""
    def one(name: str) -> str:
        if name in dev_papers:
            return "dev"
        return "test" if hashlib.sha256(name.encode()).digest()[0] < 256 * TEST_SHARE else "dev"
    return "test" if all(one(p) == "test" for p in (parts or {paper})) else "dev"


def known_elsewhere(store: Store, reach: dict[str, set[str]]) -> dict[str, set[str]]:
    """For each canonical entity, every paper (or source outside any paper) that supports it."""
    out: dict[str, set[str]] = {entity: set(papers) for entity, papers in reach.items()}
    for rec in store.records.values():
        entity = store.same.get(rec["id"])
        if entity in out:
            out[entity] |= store.supporters(rec)
    return out


def status(entity: str | None, paper: str, support: dict[str, set[str]]) -> str:
    if entity is None:
        return "unknown"
    return "existing" if support[entity] - {paper} else "new"


def title(store: Store, paper: str) -> str:
    rec = store.records.get(paper) or {}
    return rec.get("name") or ""


def store_items(store: Store, support: dict[str, set[str]], dev_papers: set[str]) -> list[dict]:
    seen: set[tuple] = set()
    items = []
    for result in sorted(store.results, key=lambda r: r["id"]):
        paper = store.paper(result)
        locator = (result.get("attributes") or {}).get("source_locator") or ""
        if not paper or not locator:
            continue
        truth = store.truth(result)
        if not any(truth.values()):
            continue
        found = labels(locator)
        key = (paper, tuple(found) if found else re.sub(r"\d+", "0", locator), tuple(truth[s] for s in SLOTS))
        if key in seen:
            continue
        seen.add(key)
        items.append({
            "id": "L" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:12], "paper": paper,
            "split": split_of(paper, dev_papers, store.parts(paper)), "paper_title": title(store, paper), "locator": locator,
            "labels": found, "truth": truth, "status": {s: status(truth[s], paper, support) for s in SLOTS},
        })
    return items


def gold_items(store: Store, support: dict[str, set[str]], gold_dir: Path = GOLD) -> list[dict]:
    """Dev gold cells joined to store results of the same paper by printed value. A value printed
    more than once is joined to the cell whose labels appear most in the locator, and dropped on a tie."""
    by_paper: dict[str, list[dict]] = defaultdict(list)
    for result in store.results:
        by_paper[store.paper(result)].append(result)
    items, seen = [], set()
    for folder in sorted(p for p in gold_dir.iterdir() if p.is_dir()):
        source = json.loads((folder / "metadata.json").read_text())["source_id"]
        paper = store.paper_of.get(source)
        cells: dict[str, list[dict]] = defaultdict(list)
        for line in (folder / "gold.jsonl").read_text().splitlines():
            cell = json.loads(line)
            if (cell.get("semantic") or {}).get("is_result"):
                cells[cell["printed_value"].strip()].append(cell)
        for result in sorted(by_paper.get(paper, []), key=lambda r: r["id"]):
            a = result["attributes"]
            options = cells.get((a.get("printed_value") or "").strip(), [])
            locator = (a.get("source_locator") or "").lower()
            ranked = sorted(((sum(l.lower() in locator for l in cell_labels(c)), i) for i, c in enumerate(options)), reverse=True)
            if not ranked or ranked[0][0] == 0 or (len(ranked) > 1 and ranked[0][0] == ranked[1][0]):
                continue
            cell = options[ranked[0][1]]
            truth = store.truth(result)
            found = cell_labels(cell)
            key = (paper, tuple(found), cell.get("caption"), tuple(truth[s] for s in SLOTS))
            if key in seen or not any(truth.values()):
                continue
            seen.add(key)
            items.append({
                "id": "G" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:12], "paper": paper, "split": "dev",
                "paper_title": title(store, paper), "locator": cell.get("caption") or "", "labels": found,
                "truth": truth, "status": {s: status(truth[s], paper, support) for s in SLOTS},
            })
    return items


def squash(text: str) -> str:
    return norm(text).replace(" ", "")


def system_names(store: Store, rec: dict | None) -> set[str]:
    """Every name a system record goes by, with those of the records it is an alias or configuration of."""
    out: set[str] = set()
    for _ in range(6):
        if rec is None:
            break
        a = rec.get("attributes") or {}
        for name in [rec.get("name"), a.get("reported_configuration"), *(a.get("aliases") or [])]:
            if name and len(squash(name)) > 2:
                out.add(squash(name))
        rec = store.link(rec, "alias_of") or store.link(rec, "configuration_of")
    return out


VOCAB = HERE.parents[1] / "data/vocab/metric.ttl"


def close_metrics(path: Path = VOCAB) -> dict[str, set[str]]:
    """Metric concepts the vocabulary says are close to one another (skos:closeMatch between
    two of its own concepts): a heading alone cannot tell them apart, so a score counts either."""
    out: dict[str, set[str]] = defaultdict(set)
    concept = None
    for line in path.read_text("utf-8").splitlines() if path.is_file() else []:
        start = re.match(r":(\S+) a ", line)
        concept = start.group(1) if start else concept
        match = re.match(r"\s+skos:closeMatch :(\S+) [;.]", line)
        if match and concept:
            out[concept].add(match.group(1))
            out[match.group(1)].add(concept)
    return dict(out)


def other_metric(cell: dict, metric: str | None, close: dict[str, set[str]]) -> bool:
    """Whether the gold names a metric concept for the cell that is neither `metric` nor close to it."""
    concept = (cell.get("semantic") or {}).get("metric_concept")
    return bool(concept and metric) and concept != metric and concept not in close.get(metric, set())


SHEET = re.compile(r"\bsheet '([^']+)'")
NAME = 40  # a longer heading is a caption
FILE = re.compile(r"[\w.\-]+\.(?:tsv|csv|xlsx|xls|txt|json)\b")


NUMBERED = re.compile(r"\b(supp(?:lementary|l?\.?)?\s+|extended\s+data\s+)?(table|fig(?:ure|\.)?)\s*(s?\d+)", re.I)


def numbered(text: str) -> set[tuple[str, str]]:
    """The tables and figures a text names by number: "Supplementary Table 2" and "Table S2" are
    ("table", "s2"), "Fig. 3" is ("figure", "3")."""
    out = set()
    for extra, kind, number in NUMBERED.findall(text or ""):
        number = number.lower()
        own = "s" + number if extra.lower().startswith("supp") and not number.startswith("s") else number
        out.add(("table" if kind.lower() == "table" else "figure", ("e" if extra.lower().startswith("ext") else "") + own))
    return out


def other_place(cell: dict, locator: str) -> bool:
    """Whether a result was read somewhere else than the gold cell and is not the cell's measurement
    printed twice. The result's locator names a sheet or a data file; the gold cell is in another
    sheet, another file, or the text. Or the locator names a table or figure by its number, and
    the cell's own sheet, figure or caption names a different one ("Supplementary Table 2" for a
    cell of the sheet "Figure 3"), and the gold gives the cell no measure at all (no metric
    concept, and no printed one or "unreported"): a cell with a measure is a repeat whose headings
    may be worded differently, and is kept. A paper does print one measurement in two places, under the
    same row and column names, and that cell is kept: the locator must hold one of the cell's row
    labels and one of its column headings. An equal number under other names is chance."""
    at = cell.get("locator") or {}
    if not at or not (cell.get("row_labels") and cell.get("column_headers")):
        return False  # a value in the text has no row and column to compare
    sheet, files = SHEET.search(locator), FILE.findall(locator)
    apart = bool(sheet) and squash(sheet.group(1)) != squash(at.get("sheet") or "")
    apart = apart or (bool(files) and Path(at.get("file") or "").name not in files)
    there = numbered(locator)
    here = numbered(" ; ".join(str(x) for x in (at.get("sheet"), at.get("figure_id"), cell.get("caption")) if x))
    # a repeat in another table or figure often shortens a heading, so there the names are asked
    # for only where the gold found no measure stated for the cell
    said = cell.get("semantic") or {}
    unmeasured = not said.get("metric_concept") and squash(said.get("metric_printed") or "") in ("", "unreported")
    apart = apart or (unmeasured and bool(there) and bool(here) and not there & here)
    if not apart:
        return False
    said = squash(locator)
    quoted = [q for q in map(squash, re.findall(r"'([^']+)'", locator)) if len(q) > 1]

    def held(labels: list[str]) -> bool:
        # the label is in the locator, or holds a name the locator quotes ("G7_HG008_F1" for column 'F1');
        # a caption carried as a heading is no name
        short = [x for x in map(squash, labels) if 1 < len(x) <= NAME]
        return any(x in said or any(q in x for q in quoted) for x in short)

    return not (held(cell.get("row_labels")) and held(cell.get("column_headers")))


def cell_truth(store: Store, cells: list[dict], paper: str, support: dict[str, set[str]]) -> dict[str, dict]:
    """The system the store gives each gold cell of one paper: {cell id: {"system", "status"}}.

    A store result is joined to a cell with its printed value in two ways: the cell whose labels
    appear most in the result's locator (as gold_items), and every such cell one of whose labels
    is a name of the result's system, or holds one, or is held in one (the gold's own
    `system_printed` counts as a label here). The name wins where the two ways differ; a cell
    that names, or failing that places, give two systems is left out, and so is a cell whose
    `system_printed` is no name of the system its value was joined to. A result is not joined to a
    cell the gold gives another metric concept (one not close to the result's). `status` says whether another paper supports the
    system (`existing`) or only this one (`new`: a rebuild is right to make its own record).
    `metric`, `direction` and `unit` are the store's for that cell, when its results there agree;
    `metric_close` lists the concepts the vocabulary calls close to that metric, to be counted as it.
    """
    close = close_metrics()
    by_value: dict[str, list[dict]] = defaultdict(list)
    for cell in cells:
        by_value[str(cell.get("printed_value", "")).strip()].append(cell)
    placed: dict[str, set[str]] = defaultdict(set)
    named: dict[str, set[str]] = defaultdict(set)
    measures: dict[tuple[str, str], set[tuple]] = defaultdict(set)
    known: dict[str, set[str]] = defaultdict(set)  # the names of each system the paper has results for
    for result in sorted((r for r in store.results if store.paper(r) == paper), key=lambda r: r["id"]):
        system = store.truth(result)["system"]
        if system is None:
            continue
        a = result.get("attributes") or {}
        options = by_value.get(str(a.get("printed_value") or "").strip(), [])
        locator = (a.get("source_locator") or "").lower()
        measure = (a.get("metric"), a.get("metric_direction"), a.get("unit"))
        # A cell the gold gives another metric is not this result's: equal printed values of one
        # system ("0.85" as its F1 in one table and its precision in another) are common.
        options = [c for c in options if not other_metric(c, a.get("metric"), close)]
        # Nor is a cell in another sheet or file than the one the result says it was read from, unless
        # it prints the same row and column: small counts ("1", "14") print in many places.
        options = [c for c in options if not other_place(c, a.get("source_locator") or "")]
        ranked = sorted(((sum(l.lower() in locator for l in cell_labels(c)), i) for i, c in enumerate(options)), reverse=True)
        if ranked and ranked[0][0] and (len(ranked) == 1 or ranked[0][0] != ranked[1][0]):
            placed[options[ranked[0][1]]["cell_id"]].add(system)
            measures[(options[ranked[0][1]]["cell_id"], system)].add(measure)
        evaluation = store.link(result, "evaluation")
        names = system_names(store, store.link(evaluation, "system") if evaluation else None)
        known[system].update(names)
        for cell in options:
            printed = (cell.get("semantic") or {}).get("system_printed")
            labels_ = [squash(l) for l in [*cell_labels(cell), *([printed] if printed else [])]]
            if any(len(l) > 2 and any(l in n or n in l for n in names) for l in labels_):
                named[cell["cell_id"]].add(system)
                measures[(cell["cell_id"], system)].add(measure)
    # The system's name on the cell is the stronger sign: two values that agree by chance sit in
    # places a locator cannot tell apart.
    found = {cell: named.get(cell) or placed[cell] for cell in {*named, *placed}}
    printed_system = {c["cell_id"]: squash((c.get("semantic") or {}).get("system_printed") or "") for c in cells}
    out = {}
    for cell, systems in found.items():
        if len(systems) != 1:
            continue
        system = next(iter(systems))
        if elsewhere(printed_system.get(cell), system, known):
            continue  # joined by value on a cell the gold says is another of the paper's systems
        out[cell] = {"system": system, "status": status(system, paper, support)}
        if len(measures[(cell, system)]) == 1:  # what the store measures there, when its results agree
            out[cell].update(zip(("metric", "direction", "unit"), next(iter(measures[(cell, system)]))))
            if out[cell]["metric"] in close:
                out[cell]["metric_close"] = sorted(close[out[cell]["metric"]])
    return out


def elsewhere(printed: str | None, system: str, known: dict[str, set[str]]) -> bool:
    """Whether the system a gold cell prints is not `system` by any of its names."""
    if not printed or len(printed) <= 2:
        return False
    return not any(printed in n or n in printed for n in known.get(system, set()))


def cell_labels(cell: dict) -> list[str]:
    return [l for l in (cell.get("row_labels") or []) + (cell.get("column_headers") or []) if l and len(l) > 1]


def build(store: Store, gold_dir: Path = GOLD) -> dict[str, list[dict]]:
    support = known_elsewhere(store, store.reach())
    dev_papers = set()
    if gold_dir.is_dir():
        for folder in gold_dir.iterdir():
            if folder.is_dir():
                dev_papers.add(store.paper_of.get(json.loads((folder / "metadata.json").read_text())["source_id"]))
    items = store_items(store, support, dev_papers)
    return {
        "dev": [i for i in items if i["split"] == "dev"],
        "test": [i for i in items if i["split"] == "test"],
        "gold": gold_items(store, support, gold_dir) if gold_dir.is_dir() else [],
    }


def dump(items: list[dict]) -> bytes:
    text = "".join(json.dumps(i, sort_keys=True, ensure_ascii=False) + "\n" for i in items)
    return gzip.compress(text.encode(), mtime=0)


def load(name: str, folder: Path = OUT) -> list[dict]:
    return [json.loads(l) for l in gzip.decompress((folder / f"{name}.jsonl.gz").read_bytes()).decode().splitlines()]


def manifest(sets: dict[str, list[dict]], blobs: dict[str, bytes]) -> dict:
    out = {}
    for name, items in sets.items():
        counts = Counter((slot, i["status"][slot]) for i in items for slot in SLOTS)
        out[name] = {
            "items": len(items), "papers": len({i["paper"] for i in items}),
            "sha256": hashlib.sha256(blobs[name]).hexdigest(),
            "slots": {slot: {st: counts[(slot, st)] for st in ("existing", "new", "unknown")} for slot in SLOTS},
        }
    return out


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args(argv)
    sets = build(Store())
    blobs = {name: dump(items) for name, items in sets.items()}
    text = json.dumps(manifest(sets, blobs), indent=1, sort_keys=True) + "\n"
    if args.check:
        same = (OUT / "manifest.json").is_file() and (OUT / "manifest.json").read_text() == text
        print("benchmark matches the store" if same else "benchmark differs from a rebuild")
        return 0 if same else 1
    OUT.mkdir(exist_ok=True)
    for name, blob in blobs.items():
        (OUT / f"{name}.jsonl.gz").write_bytes(blob)
    (OUT / "manifest.json").write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

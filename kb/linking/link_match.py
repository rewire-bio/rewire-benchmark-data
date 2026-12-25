"""Matchers: given a mention, name the existing record for each slot, or None for "no such record".

A matcher is a function (item, catalogue) -> {slot: entity id or None}. It may read the item's
locator, labels and paper title, never its truth or status. MATCHERS lists them by name.
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from link_catalogue import SLOT_KINDS, Catalogue, norm, tokens  # noqa: E402
from link_store import CITATION  # noqa: E402

SIMILAR = 0.6

STOP = {"model", "method", "baseline", "random", "base", "large", "small", "ours", "average", "mean", "all",
        "test", "train", "validation", "human", "mouse", "table", "figure", "data", "dataset", "benchmark"}


# A label longer than this many words is a sentence (a caption or a title row taken as a header),
# not a name; systems named in it rank below every other place, and below what `ranked` accepts.
PROSE_WORDS = 12
PROSE = -5


def always_new(item: dict, catalogue: Catalogue) -> dict:
    return dict.fromkeys(SLOT_KINDS)


def exact_label(item: dict, catalogue: Catalogue) -> dict:
    """A slot is linked when one whole label is exactly a known name."""
    out = {}
    for slot in SLOT_KINDS:
        hits = {}
        for label in item["labels"]:
            hits.update(catalogue.lookup(slot, norm(label), item["paper"]))
        out[slot] = best(hits)
    return out


def best(hits: dict[str, int]) -> str | None:
    return max(sorted(hits), key=lambda e: hits[e]) if hits else None


def cut_version(words: list[str], start: int, end: int) -> bool:
    """The words start..end break a version number: "claude sonnet 4" out of "claude sonnet 4 6"
    (Sonnet-4.6) names another release, so it is no match."""
    return (end < len(words) and words[end - 1].isdigit() and words[end].isdigit()) or (
        start > 0 and words[start].isdigit() and words[start - 1].isdigit())


def spans(words: list[str], longest: int):
    for size in range(min(longest, len(words)), 0, -1):
        for start in range(len(words) - size + 1):
            yield size, " ".join(words[start:start + size])


def phrase(item: dict, catalogue: Catalogue, title: bool = True, min_chars: int = 3) -> dict:
    """The longest known name found anywhere in the labels and locator; for the benchmark and
    dataset, which a cell's labels seldom name, also in the paper title."""
    texts = item["labels"] + [item["locator"]]
    out = {}
    for slot in SLOT_KINDS:
        found: tuple[int, dict] | None = None
        for text in texts + ([item["paper_title"]] if title and slot != "system" else []):
            for size, name in spans(tokens(text), catalogue.longest[slot]):
                if found and size < found[0]:
                    break
                if len(name) < min_chars or name in STOP or name.isdigit():
                    continue
                hits = catalogue.lookup(slot, name, item["paper"])
                if hits:
                    merged = dict(found[1]) if found and found[0] == size else {}
                    merged.update(hits)
                    found = (size, merged)
        out[slot] = best(found[1]) if found else None
    return out


JOINED = re.compile(r"\s*[+&/,]\s*|\s+(?:and|with)\s+", re.I)


def combined(label: str, catalogue: Catalogue, paper: str) -> bool:
    """Whether a label joins the names of two or more known systems ("FreeBayes-Strelka-Pindel",
    "ICEBERG + FLARE"): an ensemble or a pipeline of them, which is none of its parts. A name with
    a hyphen of its own ("DNABERT-2") is read as one part."""
    known: list[set[str]] = []
    for chunk in JOINED.split(label):
        pieces = chunk.split("-")
        start = 0
        while start < len(pieces):
            for end in range(len(pieces), start, -1):  # the longest run of pieces that is a known name
                name = " ".join(tokens("-".join(pieces[start:end])))
                hits = len(name) >= 3 and name not in STOP and (
                    catalogue.lookup("system", name, paper) or catalogue.lookup_squashed("system", name, paper))
                if hits:
                    if not any(set(hits) & other for other in known):
                        known.append(set(hits))
                    start = end - 1
                    break
            start += 1
    return len(known) >= 2


def part_of_a_name(text: str, name: str) -> bool:
    """Whether every place `text` prints the words of `name` has them joined by a hyphen or an
    underscore to more of a name ("ProtBERT-BFD", "Pubchem-Sim", "x_Uniprot_selection.csv"): the
    words are then a piece of another name, a model trained on the data or a file called after
    it, and say nothing of the data a value was measured on. Printed apart at least once
    ("on the BFD set"), the name stands."""
    printed = re.compile(r"(?<![a-z0-9])" + r"[^a-z0-9]+".join(map(re.escape, name.split())) + r"(?![a-z0-9])")
    low = CITATION.sub(" ", text).lower()
    places = list(printed.finditer(low))
    return bool(places) and all(
        re.search(r"[a-z0-9][-_]$", low[: m.start()]) or re.match(r"[-_][a-z0-9]", low[m.end() :]) for m in places
    )


def candidates(item: dict, catalogue: Catalogue, slot: str) -> list[tuple[tuple, str, str]]:
    """Every known name found for a slot, best first: (rank, entity, where it was found). Where a
    name is found decides its rank: a whole label (3) beats the start of a label (2), which beats
    words inside a label (1), which beats the locator (0) and, for the benchmark and dataset, the
    paper title (-1). Longer names and entities more papers use break ties. Names are also
    compared with spaces and punctuation removed, so "RNA-ERNIE" finds "RNAErnie". A label that
    joins several known systems (`combined`) names a system only as a whole, and a benchmark or
    dataset whose name is only a piece of another name (`part_of_a_name`) is not found there."""
    places = [(PROSE if len(tokens(l)) > PROSE_WORDS else 3, l) for l in item["labels"]] + [(0, item["locator"])]
    if slot != "system":
        places.append((-1, item["paper_title"]))
    found: dict[str, tuple[tuple, str]] = {}
    prose: dict[str, set[str]] = {}
    for base, text in places:
        words = tokens(text)
        whole_only = slot == "system" and base == 3 and combined(text, catalogue, item["paper"])
        for size in range(min(catalogue.longest[slot], len(words)), 0, -1):
            for start in range(len(words) - size + 1):
                name = " ".join(words[start:start + size])
                if len(name) < 3 or name in STOP or name.isdigit() or cut_version(words, start, start + size):
                    continue
                hits = catalogue.lookup(slot, name, item["paper"]) or catalogue.lookup_squashed(slot, name, item["paper"])
                place = base if base <= 0 else (3 if size == len(words) else 2 if start == 0 else 1)
                if whole_only and place < 3:
                    continue
                if slot != "system" and place < 3 and hits and part_of_a_name(text, name):
                    continue
                if base == PROSE:
                    prose.setdefault(text, set()).update(hits)
                for entity, support in hits.items():
                    rank = (place, size, support)
                    if entity not in found or rank > found[entity][0]:
                        found[entity] = (rank, text)
    # A sentence that names one system places it as the locator does; one that names several
    # (a caption listing the methods compared) says nothing about which a value belongs to.
    for entity, (rank, text) in list(found.items()):
        if rank[0] == PROSE and len(prose[text]) == 1:
            found[entity] = ((0, *rank[1:]), text)
    return sorted(((rank, entity, text) for entity, (rank, text) in found.items()), key=lambda c: (c[0], c[1]), reverse=True)


def loose(item: dict, catalogue: Catalogue, slot: str, limit: int = 5) -> list[tuple[tuple, str, str]]:
    """Weaker candidates for a reader that can judge them, ranked below every candidate of
    `candidates` and never used by a no-model matcher. In order: an entity whose name abbreviates
    to a word of a label (-2), one named by a label word without its trailing version digits, as
    "MetaPhlAn3" names MetaPhlAn, or by a label spelled nearly like its name, as "Unirep_evotune"
    is nearly "Unirep evotuned", or one whose name without its version is a label word, as
    "kraken" names Kraken2 (-3), and one named in the paper's title, since a paper's tables
    often leave its own method unnamed (-4)."""
    found: dict[str, tuple[tuple, str]] = {}

    def offer(hits: dict[str, int], place: int, size: int, text: str) -> None:
        for entity, support in hits.items():
            rank = (place, size, support)
            if entity not in found or rank > found[entity][0]:
                found[entity] = (rank, text)

    for label in item["labels"]:
        for word in tokens(label):
            if len(word) < 2 or word in STOP or word.isdigit():
                continue
            offer(catalogue.lookup_short(slot, word, item["paper"]), -2, len(word), label)
            offer(catalogue.lookup_stem(slot, word, item["paper"]), -3, len(word), label)
            stem = word.rstrip("0123456789")
            if stem != word and len(stem) >= 5:
                offer(catalogue.lookup(slot, stem, item["paper"]), -3, len(stem), label)
        for entity, score in catalogue.lookup_similar(slot, norm(label), item["paper"], SIMILAR).items():
            rank = (-3, score, 0)
            if entity not in found or rank > found[entity][0]:
                found[entity] = (rank, label)
    words = tokens(item["paper_title"])
    for size in range(min(catalogue.longest[slot], len(words)), 0, -1):
        for start in range(len(words) - size + 1):
            name = " ".join(words[start:start + size])
            if len(name) >= 3 and name not in STOP and not name.isdigit():
                offer(catalogue.lookup(slot, name, item["paper"]), -4, size, item["paper_title"])
    return sorted(((rank, entity, text) for entity, (rank, text) in found.items()), key=lambda c: (c[0], c[1]), reverse=True)[:limit]


def paper_pool(items: list[dict], catalogue: Catalogue, slot: str, limit: int = 3) -> list[str]:
    """The entities a paper's mentions name most often in their labels. A table that leaves the
    system out of some rows usually means one the paper names elsewhere, so these are offered as
    last candidates for every mention of the paper."""
    counts: dict[str, int] = {}
    for item in items:
        for rank, entity, _ in candidates(item, catalogue, slot)[:1]:
            if rank[0] >= 1:
                counts[entity] = counts.get(entity, 0) + 1
    return sorted(counts, key=lambda e: (-counts[e], e))[:limit]


def system_label(item: dict, catalogue: Catalogue, entity: str | None) -> str | None:
    """The label of a mention that names this system: the one the best candidate for the entity was
    found in. None when the entity is None or was found outside the labels (file locator, title,
    the paper's other rows)."""
    if not entity:
        return None
    for _, found, text in candidates(item, catalogue, "system") + loose(item, catalogue, "system", limit=20):
        if found == entity and text in item["labels"]:
            return text
    return None


TABLE_PART = re.compile(r"^(.*?\b(?:table|figure) [^;]*)(?:;|$)")


def table_of(item: dict) -> tuple:
    """Mentions that sit in one table and are laid out alike: same paper, same table and the same
    number of labels. The table is the locator up to the end of its table or figure part
    ("file a.pdf; table Table 4", with the row and column parts that follow left out), or up to
    its first comma where it has no such part ("Table 4, row 2", a sheet name)."""
    part = TABLE_PART.match(item["locator"])
    return item["paper"], (part.group(1) if part else item["locator"].split(",")[0]).strip(), len(item["labels"])


def decisions(items: list[dict], predictions: dict[str, dict], catalogue: Catalogue) -> dict[str, dict]:
    """For the record writer: per mention id, the system record a matcher chose and which of the
    mention's labels names it, so the writer need not guess the system label from its position.
    A mention with no record chosen (a system new to the database) takes the label at the place
    where most linked mentions of its table hold theirs; `by` says which rule gave the label
    ("record", "position" or None) and `whole` whether that label is the record's name alone."""
    out = {}
    places: dict[tuple, dict[int, int]] = {}
    for item in items:
        if item["id"] not in predictions:
            continue
        entity = predictions[item["id"]]["system"]
        label = system_label(item, catalogue, entity)
        # whether the label is the record's name and nothing more ("BLAST", not "BLAST ρ")
        # (names are compared by their letters and digits, which leaves a Greek letter out: so are the labels here)
        whole = bool(label) and re.sub(r"[\W_]+", "", label.casefold()) == "".join(tokens(label)) and any(
            e == entity and text == label and rank[0] == 3 for rank, e, text in candidates(item, catalogue, "system"))
        out[item["id"]] = {"system": entity, "system_label": label, "by": "record" if label else None, **({"whole": True} if whole else {})}
        if label:
            votes = places.setdefault(table_of(item), {})
            votes[item["labels"].index(label)] = votes.get(item["labels"].index(label), 0) + 1
    for item in items:
        votes = places.get(table_of(item))
        if item["id"] in out and out[item["id"]]["system_label"] is None and votes:
            place = max(votes, key=lambda k: (votes[k], -k))
            out[item["id"]].update(system_label=item["labels"][place], by="position")
    return out


def ranked(item: dict, catalogue: Catalogue, least: int = -1) -> dict:
    """The best candidate for each slot. `least` is the weakest place a system may be taken from."""
    out = {}
    for slot in SLOT_KINDS:
        found = [c for c in candidates(item, catalogue, slot) if slot != "system" or c[0][0] >= least]
        out[slot] = found[0][1] if found else None
    return out


def whole_label(item: dict, catalogue: Catalogue) -> dict:
    return ranked(item, catalogue, least=3)


def label_start(item: dict, catalogue: Catalogue) -> dict:
    return ranked(item, catalogue, least=2)


MATCHERS = {"whole-label": whole_label, "label-start": label_start, "always-new": always_new, "exact-label": exact_label, "phrase": phrase, "ranked": ranked}

from link_library import MATCHERS as LIBRARY  # noqa: E402

MATCHERS.update(LIBRARY)

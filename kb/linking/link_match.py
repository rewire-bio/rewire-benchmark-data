"""Matchers: given a mention, name the existing record for each slot, or None for "no such record".

A matcher is a function (item, catalogue) -> {slot: entity id or None}. It may read the item's
locator, labels and paper title, never its truth or status. MATCHERS lists them by name.
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from link_catalogue import SLOT_KINDS, Catalogue, norm, tokens  # noqa: E402

STOP = {"model", "method", "baseline", "random", "base", "large", "small", "ours", "average", "mean", "all",
        "test", "train", "validation", "human", "mouse", "table", "figure", "data", "dataset", "benchmark"}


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


def ranked(item: dict, catalogue: Catalogue, least: int = -1) -> dict:
    """Like phrase, but where a name is found decides: a whole label beats the start of a label,
    which beats words inside a label, which beats the locator. Names are also compared with
    spaces and punctuation removed, so "RNA-ERNIE" finds "RNAErnie". The benchmark and dataset
    also look in the paper title, last. `least` is the weakest place a system may be taken from."""
    out = {}
    for slot in SLOT_KINDS:
        choice: tuple | None = None
        places = [(3, l) for l in item["labels"]] + [(0, item["locator"])]
        if slot != "system":
            places.append((-1, item["paper_title"]))
        for base, text in places:
            words = tokens(text)
            for size in range(min(catalogue.longest[slot], len(words)), 0, -1):
                for start in range(len(words) - size + 1):
                    name = " ".join(words[start:start + size])
                    if len(name) < 3 or name in STOP or name.isdigit():
                        continue
                    hits = catalogue.lookup(slot, name, item["paper"]) or catalogue.lookup_squashed(slot, name, item["paper"])
                    if not hits:
                        continue
                    place = base if base <= 0 else (3 if size == len(words) else 2 if start == 0 else 1)
                    if place < least and slot == "system":
                        continue
                    entity = best(hits)
                    rank = (place, size, hits[entity])
                    if choice is None or rank > choice[0]:
                        choice = (rank, entity)
        out[slot] = choice[1] if choice else None
    return out


def phrase_no_title(item: dict, catalogue: Catalogue) -> dict:
    return phrase(item, catalogue, title=False)


def whole_label(item: dict, catalogue: Catalogue) -> dict:
    return ranked(item, catalogue, least=3)


def label_start(item: dict, catalogue: Catalogue) -> dict:
    return ranked(item, catalogue, least=2)


MATCHERS = {"whole-label": whole_label, "label-start": label_start, "always-new": always_new, "exact-label": exact_label, "phrase": phrase, "phrase-no-title": phrase_no_title, "ranked": ranked}

"""Matchers made from libraries, scored on the same benchmark as the hand-written ones.

    fuzzy   RapidFuzz: each label against every known name of the slot, by edit similarity
    dense   fastembed (a sentence embedding model): each label against every known name, by cosine
    glinker GLinker (entity linking built on GLiNER): the labels read as one text against the
            slot's entities, each with its other names

fuzzy and dense link a slot to the entity of the closest name another paper supplies, when it is
close enough; the cut-offs were chosen on the dev set. glinker links to the best-scored entity
another paper supplies a name for. Neither library is a requirement of the package:
they are imported when the matcher is asked for.
"""

from __future__ import annotations

import sys
from functools import cache
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from link_catalogue import SLOT_KINDS, Catalogue
from link_store import norm

FUZZY_CUT = 90.0
DENSE_CUT = 0.90
DENSE_MODEL = "BAAI/bge-small-en-v1.5"
_keys: dict[tuple[int, str], list[str]] = {}
_vectors: dict[tuple[int, str], object] = {}


def keys(catalogue: Catalogue, slot: str) -> list[str]:
    at = (id(catalogue), slot)
    if at not in _keys:
        _keys[at] = sorted(catalogue.names[slot])
    return _keys[at]


def pick(scored, catalogue: Catalogue, slot: str, paper: str) -> str | None:
    """The entity of the best-scored name that another paper supplies; most papers wins a tie."""
    for _, key in sorted(scored, reverse=True):
        hits = catalogue.lookup(slot, key, paper)
        if hits:
            return max(sorted(hits), key=lambda e: hits[e])
    return None


def fuzzy(item: dict, catalogue: Catalogue, cut: float = FUZZY_CUT) -> dict:
    from rapidfuzz import fuzz, process

    out = {}
    for slot in SLOT_KINDS:
        scored = []
        for label in {norm(x) for x in item["labels"]} - {""}:
            if len(label) < 3:
                continue
            found = process.extract(label, keys(catalogue, slot), scorer=fuzz.ratio, score_cutoff=cut, limit=5)
            scored += [(score, key) for key, score, _ in found]
        out[slot] = pick(scored, catalogue, slot, item["paper"])
    return out


@cache
def embedder(model: str = DENSE_MODEL):
    from fastembed import TextEmbedding

    return TextEmbedding(model)


@cache
def embedded(text: str):
    import numpy as np

    v = np.asarray(next(iter(embedder().embed([text]))), dtype="float32")
    return v / (np.linalg.norm(v) or 1.0)


def name_vectors(catalogue: Catalogue, slot: str):
    import numpy as np

    at = (id(catalogue), slot)
    if at not in _vectors:
        m = np.asarray(list(embedder().embed(keys(catalogue, slot), batch_size=256)), dtype="float32")
        _vectors[at] = m / np.linalg.norm(m, axis=1, keepdims=True)
    return _vectors[at]


def dense(item: dict, catalogue: Catalogue, cut: float = DENSE_CUT) -> dict:
    import numpy as np

    out = {}
    for slot in SLOT_KINDS:
        names, scored = keys(catalogue, slot), []
        for label in {norm(x) for x in item["labels"]} - {""}:
            if len(label) < 3:
                continue
            sims = name_vectors(catalogue, slot) @ embedded(label)
            for i in np.argsort(-sims)[:5]:
                if sims[i] >= cut:
                    scored.append((float(sims[i]), names[i]))
        out[slot] = pick(scored, catalogue, slot, item["paper"])
    return out


GLINKER_MODEL = "knowledgator/gliner-linker-base-v1.0"
GLINKER_CUT = 0.5
_linkers: dict[tuple[int, str], tuple] = {}


def linker(catalogue: Catalogue, slot: str) -> tuple:
    """One GLinker pipeline over a slot's entities, with the papers that supply each entity a name."""
    at = (id(catalogue), slot)
    if at not in _linkers:
        from glinker import ProcessorFactory

        names: dict[str, set[str]] = {}
        papers: dict[str, set[str]] = {}
        for key, entities in catalogue.names[slot].items():
            for entity, supplied in entities.items():
                names.setdefault(entity, set()).add(key)
                papers.setdefault(entity, set()).update(supplied)
        entities = [
            {
                "entity_id": e,
                "label": catalogue.name_of.get(e) or min(names[e]),
                "aliases": sorted(names[e]),
                "entity_type": slot,
            }
            for e in sorted(names)
        ]
        made = ProcessorFactory.create_simple(model_name=GLINKER_MODEL, threshold=GLINKER_CUT, entities=entities)
        _linkers[at] = (made, papers, {})
    return _linkers[at]


def flat(found) -> list:
    """The linked mentions of a result, whether it holds one list or one list for each text."""
    out = []
    for one in found or []:
        out += flat(one) if isinstance(one, (list, tuple)) else [one]
    return out


def glinker(item: dict, catalogue: Catalogue) -> dict:
    text = "; ".join(x for x in item["labels"] if x.strip())
    out = {}
    for slot in SLOT_KINDS:
        made, papers, seen = linker(catalogue, slot)
        if text and text not in seen:
            result = made.execute({"texts": [text]}).get("l0_result")
            seen[text] = [
                (float(m.linked_entity.confidence), str(m.linked_entity.entity_id))
                for m in flat(getattr(result, "entities", None))
                if getattr(m, "linked_entity", None)
            ]
        scored = [(score, e) for score, e in seen.get(text, []) if papers.get(e, set()) - {item["paper"]}]
        out[slot] = max(scored)[1] if scored else None
    return out


MATCHERS = {"fuzzy": fuzzy, "dense": dense, "glinker": glinker}

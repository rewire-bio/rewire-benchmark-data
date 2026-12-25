import sys
import types
from pathlib import Path

import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import link_library as library
import link_match as match
from link_catalogue import Catalogue
from test_linking import make_store


@pytest.fixture(autouse=True)
def forget():
    """The matchers keep what they made for a catalogue by its id, which a later test's catalogue can reuse."""
    for kept in (library._keys, library._vectors, library._linkers):
        kept.clear()
    library.embedder.cache_clear()
    library.embedded.cache_clear()


def item(paper, *labels):
    return {"paper": paper, "labels": list(labels), "locator": "", "paper_title": ""}


def letters(text):
    v = np.zeros(26, dtype="float32")
    for ch in text.lower():
        if "a" <= ch <= "z":
            v[ord(ch) - 97] += 1
    return v


def fake_rapidfuzz(monkeypatch):
    def extract(label, choices, scorer, score_cutoff, limit):
        scored = [(c, scorer(label, c), i) for i, c in enumerate(choices)]
        return sorted((s for s in scored if s[1] >= score_cutoff), key=lambda s: -s[1])[:limit]

    def ratio(a, b):
        return 100.0 if a == b else 95.0 if a.replace(" ", "") == b.replace(" ", "") else 0.0

    module = types.SimpleNamespace(
        fuzz=types.SimpleNamespace(ratio=ratio), process=types.SimpleNamespace(extract=extract)
    )
    monkeypatch.setitem(sys.modules, "rapidfuzz", module)


def test_fuzzy_links_the_closest_name_another_paper_supplies(tmp_path, monkeypatch):
    fake_rapidfuzz(monkeypatch)
    cat = Catalogue(make_store(tmp_path), make_store(tmp_path).reach())
    assert match.MATCHERS["fuzzy"] is library.fuzzy
    assert library.fuzzy(item("src-a", "DNABERT-2", "x", ""), cat)["system"] == "m-dnabert2"
    assert library.fuzzy(item("src-a", "dnabert 2 117m"), cat)["system"] == "m-dnabert2"
    # a name only this paper supplies is hidden from it, and nothing near is no link
    assert library.fuzzy(item("src-a", "NewNet"), cat)["system"] is None
    assert library.fuzzy(item("src-b", "something else"), cat) == {"system": None, "benchmark": None, "dataset": None}
    assert library.keys(cat, "system") is library.keys(cat, "system")


def test_dense_links_by_the_cosine_of_the_names_vectors(tmp_path, monkeypatch):
    class TextEmbedding:
        def __init__(self, model):
            self.model = model

        def embed(self, texts, batch_size=0):
            return (letters(t) + 1e-3 for t in texts)

    monkeypatch.setitem(sys.modules, "fastembed", types.SimpleNamespace(TextEmbedding=TextEmbedding))
    store = make_store(tmp_path)
    cat = Catalogue(store, store.reach())
    assert library.dense(item("src-a", "DNABERT 2", "x"), cat)["system"] == "m-dnabert2"
    assert library.dense(item("src-a", "NewNet"), cat)["system"] is None
    assert library.dense(item("src-b", "zzzz qqqq"), cat)["system"] is None


def test_glinker_links_the_best_scored_entity_another_paper_names(tmp_path, monkeypatch):
    made = []

    class Pipeline:
        def __init__(self, entities):
            self.entities, self.asked = entities, []

        def execute(self, given):
            (text,) = given["texts"]
            self.asked.append(text)
            linked = [
                types.SimpleNamespace(
                    linked_entity=types.SimpleNamespace(
                        confidence=0.9 if e["label"] == "NewNet" else 0.6, entity_id=e["entity_id"]
                    )
                )
                for e in self.entities
                if any(alias in text.lower() for alias in e["aliases"])
            ]
            return {"l0_result": types.SimpleNamespace(entities=[[*linked, types.SimpleNamespace(linked_entity=None)]])}

    def create_simple(model_name, threshold, entities):
        made.append(Pipeline(entities))
        return made[-1]

    factory = types.SimpleNamespace(create_simple=create_simple)
    monkeypatch.setitem(sys.modules, "glinker", types.SimpleNamespace(ProcessorFactory=factory))
    store = make_store(tmp_path)
    cat = Catalogue(store, store.reach())
    text = item("src-a", "NewNet", "DNABERT 2")
    # NewNet scores higher but only this paper names it
    assert library.glinker(text, cat)["system"] == "m-dnabert2"
    assert library.glinker(text, cat)["system"] == "m-dnabert2" and len(made) == 3  # one pipeline for each slot
    assert sum(len(p.asked) for p in made) == 3  # a text is asked once for each slot
    assert library.glinker(item("src-b", " "), cat) == {"system": None, "benchmark": None, "dataset": None}
    assert library.flat(None) == [] and library.flat([[1], 2]) == [1, 2]

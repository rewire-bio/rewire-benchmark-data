from __future__ import annotations

import hashlib

import pytest

from kb.pipeline import mentions
from kb.pipeline.contracts import Mentions
from kb.pipeline.stages import mentions as stage_module

from .conftest import make_work
from .test_stages import stored

RECORDS = [
    {"id": "m-evo", "kind": "model", "name": "Evo"},
    {"id": "m-nt", "kind": "model", "name": "Nucleotide Transformer", "attributes": {"reported_name": "NT-v2"}},
    {"id": "b-nt", "kind": "baseline", "name": "Nucleotide Transformer"},
    {"id": "d-nt", "kind": "dataset", "name": "Nucleotide Transformer"},
    {"id": "d-long", "kind": "dataset", "name": "a set of variants chosen from one study in 2020"},
    {"id": "m-gone", "kind": "model", "name": "Gone", "status": "excluded"},
    {"id": "m-num", "kind": "model", "name": "42"},
]
TURTLE = ':auroc a skos:Concept ;\n  skos:prefLabel "AUROC"@en ;\n  skos:altLabel "area under the ROC curve"@en .\n'
NAMES = mentions.names(RECORDS, mentions.metric_labels(TURTLE))

PAPER = b"""<article><body><sec><title>Results</title>
<p>We compare the Nucleotide Transformer (NT) with Evo. The area under the ROC curve was higher for evo-like models.</p>
<p>Smith, J. A., Jones, B. et al. Evo: a genome model. Nature 12, 100-110 (2020). doi:10.1/abc. Lee, K. C., 2021.</p>
</sec>
<table-wrap id="t1"><label>Table 1</label><caption><p>AUROC of each model.</p></caption>
<table><thead><tr><th>Model</th><th>AUROC</th></tr></thead>
<tbody><tr><td>Evo</td><td>0.91</td></tr><tr><td>NT-v2</td><td>0.80</td></tr></tbody></table></table-wrap>
</body></article>"""
DOCUMENT = stored((hashlib.sha256(PAPER).hexdigest(), PAPER))["structure"].document


def test_names_hold_what_a_paper_may_print():
    assert set(NAMES["nucleotidetransformer"]) == {("m-nt", "system"), ("b-nt", "system"), ("d-nt", "dataset")}
    assert NAMES["ntv2"] == {("m-nt", "system"): "NT-v2"} and NAMES["auroc"] == {("metric:auroc", "metric"): "AUROC"}
    assert "gone" not in NAMES and "42" not in NAMES and not any("variants" in key for key in NAMES)
    assert mentions.doubled(NAMES) == [
        {"name": "Nucleotide Transformer", "kind": "system", "records": ["b-nt", "m-nt"]}
    ]


def test_match_takes_the_longest_name_and_keeps_a_one_word_names_capitals():
    text = "The nucleotide transformer beats Evo. An evo run; area under the ROC curve."
    found = [(text[a:b], sorted(r for r, _ in records)) for a, b, _, records in mentions.match(text, NAMES)]
    assert found == [
        ("nucleotide transformer", ["b-nt", "d-nt", "m-nt"]),
        ("Evo", ["m-evo"]),
        ("area under the ROC curve", ["metric:auroc"]),
    ]


@pytest.mark.parametrize(
    ("text", "pairs"),
    [
        (
            "the Nucleotide Transformer (NT) and a convolutional neural network (CNN)",
            [("NT", "Nucleotide Transformer"), ("CNN", "convolutional neural network")],
        ),
        ("mean squared error (M.S.E)", [("M.S.E", "mean squared error")]),
        ("as shown before (see) and in the figure (Fig)", [("Fig", "figure")]),
        ("something else (XYZ)", []),
        ("AUC (AUC)", []),
    ],
)
def test_abbreviations(text, pairs):
    assert mentions.abbreviations(text) == pairs


def test_reference_lists_are_told_from_prose():
    entry = "Smith, J. A., Jones, B. et al. Evo: a genome model. Nature 12, 100-110 (2020). doi:10.1/abc."
    assert mentions.reference_like(entry)
    assert not mentions.reference_like(
        "In 2020 we trained Evo on 100-110 genomes and compared it with the other models in detail."
    )
    assert not mentions.reference_like("Nature 2020")


def test_chunks_keep_offsets():
    text = "one two three  four five"
    assert [(at, piece) for at, piece in mentions.chunks(text, 2)] == [(0, "one two"), (8, "three  four"), (20, "five")]
    assert all(text[at : at + len(piece)] == piece for at, piece in mentions.chunks(text, 2))


def test_chunks_are_bounded_in_characters_and_leave_out_what_is_not_a_word():
    # a printed sequence is one "word" of thousands of the tagger's tokens: it ends a piece and is in none
    text = "the gene " + "ACGT" * 500 + " was cut  here"
    assert list(mentions.chunks(text)) == [(0, "the gene"), (2010, "was cut  here")]
    assert list(mentions.chunks("ACGT" * 500)) == []
    # many words of ordinary length are still cut by characters
    text = " ".join(["abcdefghi"] * 30)
    pieces = list(mentions.chunks(text, chars=100))
    assert [len(p) for _, p in pieces] == [99, 99, 99] and all(text[at : at + len(p)] == p for at, p in pieces)


def tagger(texts):
    """Marks every "Evo" as a system and every "models" as a task."""
    out = []
    for text in texts:
        spans = [(i, i + 3, "system", 0.9) for i in range(len(text)) if text.startswith("Evo", i)]
        spans += [(i, i + 6, "task", 0.61234) for i in range(len(text)) if text.startswith("models", i)]
        out.append(spans)
    return out


def test_find_says_where_each_name_is_printed():
    rows = mentions.find(DOCUMENT, NAMES, tagger, batch=1)
    table = DOCUMENT.tables[0].id
    body, reference, caption = (p.id for p in DOCUMENT.passages)
    by_record = {(m.place, m.row, m.col, m.role, m.text) for m in rows if m.by == "record"}
    assert by_record == {
        (body, 0, 0, "body", "Nucleotide Transformer"),
        (body, 0, 0, "body", "Evo"),
        (body, 0, 0, "body", "area under the ROC curve"),
        (reference, 0, 0, "references", "Evo"),
        (caption, 0, 0, "body", "AUROC"),
        (table, 1, 2, "label", "AUROC"),
        (table, 2, 1, "label", "Evo"),
        (table, 3, 1, "label", "NT-v2"),
    }
    first = next(m for m in rows if m.by == "record" and m.text == "Nucleotide Transformer")
    assert first.kind == "" and first.records == ["b-nt", "d-nt", "m-nt"]
    text = DOCUMENT.passages[0].text
    assert text[first.start : first.end] == "Nucleotide Transformer"
    assert [(m.text, m.long, m.place) for m in rows if m.by == "abbreviation"] == [
        ("NT", "Nucleotide Transformer", body)
    ]
    tagged = [m for m in rows if m.by == "tagger"]
    assert {(m.place, m.text, m.kind, m.score) for m in tagged} == {
        (body, "Evo", "system", 0.9),
        (body, "models", "task", 0.612),
    }
    assert all(text[m.start : m.end] == m.text for m in tagged)  # reference lists and labels are not tagged
    assert not [m for m in mentions.find(DOCUMENT, NAMES) if m.by == "tagger"]
    # a tagger is given the first pieces only, and the rest are counted
    pieces = mentions.untagged(DOCUMENT, most=0)
    assert pieces >= 2 and mentions.untagged(DOCUMENT) == 0 and mentions.untagged(DOCUMENT, most=1) == pieces - 1
    assert not [m for m in mentions.find(DOCUMENT, NAMES, tagger, most=0) if m.by == "tagger"]
    assert [m for m in mentions.find(DOCUMENT, NAMES, tagger, most=0) if m.by == "record"]


def test_a_section_named_references_is_a_reference_list():
    sectioned = DOCUMENT.model_copy(
        update={"passages": [DOCUMENT.passages[0].model_copy(update={"section": "References"})]}
    )
    assert {role for _, _, _, role, _ in mentions.places(sectioned)} >= {"references"}
    assert "body" not in {role for _, _, _, role, _ in mentions.places(sectioned)}
    # with no passage for it, the caption is given under its table
    assert (DOCUMENT.tables[0].id, 0, 0, "caption", "AUROC of each model.") in set(mentions.places(sectioned))


def test_stage_is_free_without_a_tagger(ctx, monkeypatch):
    monkeypatch.delenv(stage_module.ENV, raising=False)
    monkeypatch.setattr(stage_module, "record_names", lambda: NAMES)
    stage = stage_module.MentionsStage()
    ctx.settings["mention_names"] = lambda: NAMES
    out = stage.run(make_work(), {"structure": stored((hashlib.sha256(PAPER).hexdigest(), PAPER))["structure"]}, ctx)
    assert isinstance(out, Mentions) and out.tagger == "" and out.names == stage_module.names_hash(NAMES)
    assert stage.needs == ("structure",) and stage.settings() == {} and stage.cost(out) == 0.0
    assert stage.of_work(make_work()) == {"names": out.names}
    assert {f.name for f in stage.code_files()} == {"mentions.py"} and len(stage.code_files()) == 2
    ev = stage.evaluate(make_work(), out, {}, ctx)
    assert ev.status == "measured" and ev.metrics["records_printed"] == 5 and ev.metrics["abbreviations"] == 1
    assert ev.metrics["tagger_mentions"] is None and ev.metrics["tagger_in_references_share"] is None


def test_stage_runs_the_named_tagger(ctx, monkeypatch):
    monkeypatch.setenv(stage_module.ENV, "gliner:some/model")
    stage = stage_module.MentionsStage()
    asked = []
    ctx.settings.update(mention_names=lambda: NAMES, tagger=lambda model: asked.append(model) or tagger)
    out = stage.run(make_work(), {"structure": stored((hashlib.sha256(PAPER).hexdigest(), PAPER))["structure"]}, ctx)
    assert asked == ["some/model"] and out.tagger == "gliner:some/model"
    assert stage.settings()["tagger"] == "gliner:some/model" and stage.settings()["threshold"] == 0.5
    ev = stage.evaluate(make_work(), out, {}, ctx)
    assert ev.metrics["tagger_mentions"] == 2 and ev.metrics["tagged_names"] == 2
    assert ev.metrics["tagger_in_references_share"] == 0.0
    with_tagger = stage.version()
    monkeypatch.delenv(stage_module.ENV)
    assert stage.version() != with_tagger


@pytest.mark.parametrize("value", ["gliner", "gliner:", "spacy:model"])
def test_a_tagger_is_named_as_library_and_model(value):
    with pytest.raises(ValueError, match="PIPELINE_TAGGER"):
        stage_module.chosen({stage_module.ENV: value})
    assert stage_module.chosen({}) is None and stage_module.chosen({stage_module.ENV: "gliner:a/b"}) == (
        "gliner",
        "a/b",
    )

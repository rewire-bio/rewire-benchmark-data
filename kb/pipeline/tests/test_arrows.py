"""The paper's printed direction, carried to the tables that print none (kb/pipeline/arrows.py)."""

from __future__ import annotations

from kb.pipeline import arrows
from kb.pipeline.contracts import ExtractedValue, Extraction
from kb.pipeline.structure.model import Address, Document, Parser, Passage, Table

SHA = "a" * 64


def value(pred_id: str, column: str | None, **more) -> ExtractedValue:
    extra = {"column_labels": [column], "row_labels": ["Net"]} if column else {}
    return ExtractedValue(pred_id=pred_id, kind="table", value="1.0", labels=["Net", column or ""], **extra, **more)


def paper(*records: ExtractedValue) -> Extraction:
    return Extraction(work_id="doi:10.1/x", extractor_version="v1", records=list(records))


def store(*texts: str, caption: str = "") -> Document:
    at = Address(file=SHA, kind="text-line", value="1", exact="x")
    tables = [Table(id="t1", caption=caption, rows=1, cols=1, cells=[], address=at)] if caption else []
    passages = [Passage(id=f"p{n}", text=t, address=at) for n, t in enumerate(texts)]
    return Document(
        work_id="doi:10.1/x", parser=Parser(name="t", version="1"), files=[], tables=tables, passages=passages
    )


def directions(doc: Extraction) -> dict[str, str | None]:
    return {r.pred_id: (r.model_extra or {}).get("printed_direction") for r in doc.records}


def test_a_heading_gets_the_direction_its_short_form_prints_in_another_table():
    doc = paper(
        value("a", "SF (%)(↓)"), value("b", "Shortfall (%)"), value("c", "Frac. hits (%)"), value("d", "nAUC (%)(↑)")
    )
    got = arrows.tied(doc, store("Metrics: fraction of hits found (FH), shortfall (SF) and area (nAUC; normalised)."))
    assert directions(got) == {"a": None, "b": "lower", "c": None, "d": None}
    assert got.records[1].labels == ["Net", "Shortfall (%)"]


def test_the_same_heading_without_its_arrow_gets_the_direction_from_a_caption_or_none_needed():
    doc = paper(value("a", "KS ↓"), value("b", "KS"), value("c", None, metric="KS"), value("d", None))
    assert directions(arrows.tied(doc, store(caption="Scores."))) == {"a": None, "b": "lower", "c": "lower", "d": None}


def test_nothing_is_tied_without_a_single_printed_direction():
    plain = paper(value("a", "Shortfall (%)"))
    assert arrows.tied(plain, store("shortfall (SF)")) is plain
    both = paper(value("a", "SF ↓"), value("b", "SF ↑"), value("c", "SF"), value("d", "↓"), value("e", "Other"))
    assert arrows.tied(both, store("shortfall (SF)")) is both
    assert arrows.arrow("↑↓") is None and arrows.arrow("x ⬆") == "higher"


def test_a_short_name_or_two_directions_for_one_phrase_ties_nothing():
    doc = paper(value("a", "SF ↓"), value("b", "HR ↑"), value("c", "Shortfall"), value("d", "of"))
    got = arrows.tied(doc, store("the shortfall (SF) is low", "a shortfall (HR) too", "share of (SF)"))
    assert directions(got) == {"a": None, "b": None, "c": None, "d": None}

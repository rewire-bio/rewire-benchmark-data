from __future__ import annotations

import json

from kb.pipeline import e2e, legacy
from kb.pipeline.contracts import Extraction, RecordBatch

from .conftest import make_work


class FakeStore:
    def __init__(self):
        self.records = {
            "m-bert": {"id": "m-bert"},
            "m-wrong": {"id": "m-wrong"},
            "m-fam": {"id": "m-fam", "name": "Own"},
            "m-own": {"id": "m-own", "name": "Own-Net", "attributes": {"reported_name": "ON 2"}},
        }
        self.results = [
            {"id": "s1", "attributes": {"printed_value": "0.91", "source_locator": "table 1 BERT AUC"}, "_t": "m-bert"},
            {"id": "s2", "attributes": {"printed_value": "0.80", "source_locator": "table 1 CNN AUC"}, "_t": "m-cnn"},
            {"id": "s3", "attributes": {"printed_value": "0.70", "source_locator": "nothing shared"}, "_t": "m-x"},
            {"id": "s4", "attributes": {"printed_value": "0.91"}, "_t": "other", "paper": "elsewhere"},
        ]
        self.paper_of = {"src-gold": "paper-x"}

    def paper(self, r):
        return r.get("paper", "paper-x")

    def truth(self, r):
        return {"system": r["_t"]}

    def link(self, rec, relation):
        for link in rec.get("links") or []:
            if link["relation"] == relation:
                return self.records.get(link["target_id"])
        return None

    def system(self, rec):
        return rec["id"] if rec else None


def cell(cid, value, rows, cols, cat="result"):
    return {
        "cell_id": cid,
        "item": "t1",
        "kind": "markup_table",
        "address": cid,
        "printed_value": value,
        "row_labels": rows,
        "column_headers": cols,
        "category": cat,
        "semantic": {},
    }


GOLD = [
    cell("a", "0.91", ["BERT"], ["AUC"]),
    cell("b", "0.80", ["CNN"], ["AUC"]),
    cell("c", "0.70", ["X"], ["F1"]),
    cell("d", "12", ["n"], ["count"], cat="sample-size"),
]


def pred(pid, value, labels):
    return {"pred_id": pid, "kind": "table", "table_ref": "t1", "value": value, "labels": labels, "file": "f.xml"}


EXTRACTION = Extraction(
    work_id="doi:10.1/x",
    extractor_version="v",
    records=[pred("p1", "0.91", ["BERT", "AUC"]), pred("p2", "0.80", ["CNN", "AUC"])],
)
BATCH = RecordBatch(
    work_id="doi:10.1/x",
    records=[
        {
            "id": "ev1",
            "kind": "evaluation",
            "name": "e",
            "status": "needs_review",
            "links": [{"relation": "system", "target_id": "m-bert"}],
        },
        {
            "id": "ev2",
            "kind": "evaluation",
            "name": "e",
            "status": "needs_review",
            "links": [{"relation": "system", "target_id": "m-wrong"}],
        },
        {
            "id": "r1",
            "kind": "result",
            "name": "r",
            "status": "needs_review",
            "attributes": {"extraction_id": "p1", "metric": "auc"},
            "links": [{"relation": "evaluation", "target_id": "ev1"}],
        },
        {
            "id": "r2",
            "kind": "result",
            "name": "r",
            "status": "needs_review",
            "attributes": {"extraction_id": "p2"},
            "links": [{"relation": "evaluation", "target_id": "ev2"}],
        },
    ],
)


def items():
    item = legacy.module("score").Item
    return {"t1": item("t1", "markup_table", "transcribed", None, 1.0)}


def ready(view, results):
    return {"ready": 1}


AUC = {"metric": "auc", "direction": "higher"}
TRUTHS = {
    "a": {"system": "m-bert", "status": "existing", **AUC},
    "b": {"system": "m-cnn", "status": "existing", **AUC},
}


def trace(batch=BATCH, extraction=EXTRACTION, truths=TRUTHS, ok=ready):
    return e2e.trace_paper(make_work(), extraction, batch, GOLD, items(), FakeStore(), ok, {}, truths)


def test_a_cell_counts_only_when_every_stage_got_it_right():
    counts = trace()
    losses = counts.pop("losses")
    assert losses["linked"]["n"] == 1 and losses["linked"]["examples"][0]["got_system"] == "m-wrong"
    assert counts == {
        "cells": 2,
        "extracted": 2,
        "recorded": 2,
        "linked": 1,
        "metric": 1,
        "ready": 1,
        "undirected": 0,
        "all_cells": 3,
        "all_extracted": 2,
        "all_recorded": 2,
        "printed_twice": 0,
        "set_aside": 0,
    }
    not_ready = trace(ok=lambda v, r: {"ready": 0, "lacking": {"unit": 1, "origin": 0}})
    assert not_ready["ready"] == 0 and not_ready["linked"] == 1
    assert not_ready["losses"]["ready"]["examples"][0]["lacking"] == ["unit"]
    unrecorded = trace(batch=RecordBatch(work_id="w", records=BATCH.records[:2]))
    assert unrecorded["extracted"] == 2 and unrecorded["recorded"] == 0 and unrecorded["all_recorded"] == 0


def test_cells_the_store_has_no_system_for_are_counted_apart():
    extraction = Extraction(
        work_id="doi:10.1/x", extractor_version="v", records=[*EXTRACTION.records, pred("p3", "0.70", ["X", "F1"])]
    )
    r3 = {
        "id": "r3",
        "kind": "result",
        "name": "r",
        "status": "needs_review",
        "attributes": {"extraction_id": "p3"},
        "links": [{"relation": "evaluation", "target_id": "ev1"}],
    }
    counts = trace(batch=RecordBatch(work_id="w", records=[*BATCH.records, r3]), extraction=extraction)
    assert counts["all_extracted"] == counts["all_recorded"] == 3
    assert counts["cells"] == counts["recorded"] == 2 and counts["linked"] == 1


def new_system(cid, parent=None, name="Own Net + retinal"):
    links = [{"relation": "configuration_of", "target_id": parent}] if parent else []
    return {"id": cid, "kind": "configuration", "name": name, "status": "needs_review", "links": links}


def test_a_system_only_this_paper_supports_is_right_when_the_writer_made_a_new_one():
    truths = {"a": {"system": "m-own", "status": "new", **AUC}}

    def batch(system, extra):
        ev = {
            "id": "ev1",
            "kind": "evaluation",
            "name": "e",
            "status": "needs_review",
            "links": [{"relation": "system", "target_id": system}],
        }
        return RecordBatch(work_id="w", records=[ev, *extra, BATCH.records[2]])

    assert trace(batch("c-new", [new_system("c-new")]), truths=truths)["linked"] == 1
    # under a record the store already holds, the new system's own name must say what it is
    # and the store's name for the new system holds the family's ("Own-Net" under "Own")
    assert trace(batch("c-new", [new_system("c-new", "m-fam")]), truths=truths)["linked"] == 1
    assert trace(batch("c-new", [new_system("c-new", "m-fam", "- hit labels")]), truths=truths)["linked"] == 0
    assert trace(batch("c-new", [new_system("c-new", "m-bert")]), truths=truths)["linked"] == 0
    made_parent = [new_system("c-new", "m-made"), new_system("m-made")]
    assert trace(batch("c-new", made_parent), truths=truths)["linked"] == 1
    assert trace(batch("m-bert", []), truths=truths)["linked"] == 0
    # A made system must carry one of the store's names for it, or its made parent must.
    assert trace(batch("c-new", [new_system("c-new", name="- hit labels")]), truths=truths)["linked"] == 0
    assert trace(batch("c-new", [new_system("c-new", name="ON 2 (fine-tuned)")]), truths=truths)["linked"] == 1
    assert trace(batch("c-new", [new_system("c-new", name="Own")]), truths=truths)["linked"] == 1
    assert trace(batch("c-new", [new_system("c-new", name="2")]), truths=truths)["linked"] == 0
    named_parent = [new_system("c-new", "m-made", name="split 4"), new_system("m-made", name="Own Net")]
    assert trace(batch("c-new", named_parent), truths=truths)["linked"] == 1
    unnamed = {"a": {**truths["a"], "system": "m-unknown"}}
    assert trace(batch("c-new", [new_system("c-new", name="anything")]), truths=unnamed)["linked"] == 0
    no_system = RecordBatch(work_id="w", records=[{**BATCH.records[0].model_dump(), "links": []}, BATCH.records[2]])
    assert trace(no_system, truths=truths)["recorded"] == 1 and trace(no_system, truths=truths)["linked"] == 0


def test_summarise_gives_shares_overall_and_per_paper():
    p = {"cells": 4, "extracted": 4, "recorded": 2, "linked": 2, "metric": 2, "ready": 1, "undirected": 0}
    out = e2e.summarise(
        {
            "p": {**p, "all_cells": 10, "all_extracted": 8, "all_recorded": 5},
            "q": dict.fromkeys(e2e.COUNTS, 0),
        }
    )
    assert out["e2e"] == out["ready_share"] == 0.25 and out["recorded_per_paper"] == 0.5 and out["papers"] == 2
    assert out["all_extracted_share"] == 0.8 and out["all_recorded_share"] == 0.5 and out["not_in_store"] == 6
    assert e2e.summarise({"q": dict.fromkeys(e2e.COUNTS, 0)})["e2e"] is None


def test_score_runs_over_the_gold_papers_that_reached_records(tmp_path, monkeypatch):
    paper = tmp_path / "p1"
    paper.mkdir()
    (paper / "metadata.json").write_text(json.dumps({"paper_id": "p1", "doi": "10.1/X", "source_id": "src-gold"}))
    ledger = legacy.module("ledger")
    monkeypatch.setattr(ledger, "load_gold", lambda d: (GOLD, items()))
    monkeypatch.setattr(e2e, "gold_paths", lambda p: {})
    e2e.gold_papers.cache_clear()
    outputs = {"extract": EXTRACTION, "records": BATCH}
    asked = []

    def truths(store, rows, paper):
        asked.append(paper)
        return TRUTHS

    got = e2e.score(
        [make_work(), make_work("doi:10.1/other"), make_work("github:o/r")],
        lambda stage, work: outputs[stage] if work.work_id == "doi:10.1/x" else None,
        ready=ready,
        store=FakeStore(),
        gold_dir=tmp_path,
        truths=truths,
    )
    e2e.gold_papers.cache_clear()
    assert got["papers"] == 1 and got["e2e"] == 0.5 and got["per_paper"]["doi:10.1/x"]["all_cells"] == 3
    assert asked == ["paper-x"]
    assert e2e.score([make_work()], lambda s, w: None, ready=ready, store=FakeStore(), gold_dir=tmp_path) is None


def test_a_cell_needs_the_stores_metric_and_only_directed_cells_are_scored():
    wrong_metric = {**TRUTHS, "a": {**TRUTHS["a"], "metric": "f1"}}
    assert trace(truths=wrong_metric)["linked"] == 1 and trace(truths=wrong_metric)["metric"] == 0
    close = {**TRUTHS, "a": {**TRUTHS["a"], "metric": "f1", "metric_close": ["auc"]}}
    assert trace(truths=close)["metric"] == 1
    undirected = {**TRUTHS, "a": {**TRUTHS["a"], "direction": None}}
    counts = trace(truths=undirected)
    assert counts["cells"] == 1 and counts["undirected"] == 1 and counts["all_cells"] == 3
    assert e2e.summarise({"p": counts})["not_in_store"] == 1


def test_losses_count_every_cell_and_keep_a_few_examples(monkeypatch):
    monkeypatch.setattr(e2e, "LOSSES_KEPT", 2)
    losses = {}
    for i in range(3):
        e2e.lose(losses, "metric", {"cell": i})
    assert losses == {"metric": {"n": 3, "examples": [{"cell": 0}, {"cell": 1}]}}
    wrong_metric = {**TRUTHS, "a": {**TRUTHS["a"], "metric": "f1"}}
    assert trace(truths=wrong_metric)["losses"]["metric"]["examples"][0]["truth_metric"] == "f1"


def test_a_cell_the_gold_leaves_unresolved_is_not_scored():
    rows = [{"cell_id": "a", "category": "result"}, {"cell_id": "b", "category": "result", "unresolved": True},
            {"cell_id": "c", "category": "no such category"}]  # fmt: skip
    assert [r["cell_id"] for r in e2e.primary(rows)] == ["a"]


def test_the_system_the_gold_prints_counts_where_the_store_names_the_cell_otherwise(monkeypatch):
    gold = [{**GOLD[0], "semantic": {"system_printed": "RF"}}, *GOLD[1:]]
    ev = {"id": "ev1", "kind": "evaluation", "name": "e", "status": "needs_review"}
    ev["links"] = [{"relation": "system", "target_id": "c-rf"}]

    def linked(name, truths=TRUTHS, rows=gold):
        records = [ev, new_system("c-rf", name=name), BATCH.records[2]]
        batch = RecordBatch(work_id="w", records=records)
        return e2e.trace_paper(make_work(), EXTRACTION, batch, rows, items(), FakeStore(), ready, {}, truths)["linked"]

    assert linked("RF") == 1 and linked("rf") == 1 and linked("RF + DNN") == 0
    # where the store's own record goes by the printed name, only that record is right
    own = {"a": {"system": "m-own", "status": "existing", **AUC}}
    assert linked("Own Net", own, [{**GOLD[0], "semantic": {"system_printed": "Own Net"}}, *GOLD[1:]]) == 0
    monkeypatch.setenv("PIPELINE_SCORE_STORE_GRAIN", "1")
    assert linked("RF") == 0


def test_a_measurement_printed_in_a_figure_and_a_table_is_counted_once(monkeypatch):
    said = {"system_printed": "BERT", "dataset_printed": "test", "metric_concept": "auc"}
    twin = {**GOLD[0], "cell_id": "a2", "item": "f1", "kind": "figure", "semantic": said}
    gold = [{**GOLD[0], "semantic": said}, twin, *GOLD[1:]]
    truths = {**TRUTHS, "a2": TRUTHS["a"]}

    def counts(rows):
        return e2e.trace_paper(make_work(), EXTRACTION, BATCH, rows, items(), FakeStore(), ready, {}, truths)

    once = counts(gold)
    assert once["printed_twice"] == 1 and once["cells"] == 2 and once["all_cells"] == 4
    assert once["extracted"] == 2 and once["ready"] == 1  # the copy that got furthest is the one kept
    assert once["all_extracted"] == 2  # pre-twin extraction recall keeps missed copies visible
    # two tables that print it are two measurements, and a cell with no system printed is no twin
    assert counts([gold[0], {**twin, "kind": "markup_table"}, *GOLD[1:]])["printed_twice"] == 0
    assert counts([gold[0], {**twin, "kind": None, "locator": {"kind": "figure"}}, *GOLD[1:]])["printed_twice"] == 1
    assert counts([GOLD[0], {**twin, "semantic": {}}, *GOLD[1:]])["printed_twice"] == 0
    monkeypatch.setenv("PIPELINE_SCORE_STORE_GRAIN", "1")
    every = counts(gold)
    assert every["printed_twice"] == 0 and every["cells"] == 3 and every["extracted"] == 2


def test_the_measure_the_gold_prints_counts_and_a_result_not_compared_by_design_is_set_aside(monkeypatch):
    # the store says the cell is a recall; the paper and the gold print accuracy, and so did the run
    truths = {**TRUTHS, "a": {**TRUTHS["a"], "metric": "recall"}}
    records = [r.model_dump() for r in BATCH.records]
    records[2] = {**records[2], "attributes": {**records[2]["attributes"], "metric": "accuracy"}}
    batch = RecordBatch(work_id="w", records=records)
    printed = [{**GOLD[0], "semantic": {"metric_printed": "Acc."}}, *GOLD[1:]]
    named = [{**GOLD[0], "semantic": {"metric_concept": "accuracy"}}, *GOLD[1:]]
    vocabulary = {"Acc.": {"accuracy"}, "F1": {"f1-score"}}.get

    def metric(rows, concept=None):
        counts = e2e.trace_paper(make_work(), EXTRACTION, batch, rows, items(), FakeStore(), ready, {}, truths, concept)
        return counts["metric"]

    assert metric(GOLD) == 0 and metric(printed) == 0  # no measure printed; no vocabulary to read it with
    assert metric(printed, vocabulary) == 1 and metric(named) == 1
    assert metric([{**GOLD[0], "semantic": {"metric_printed": "F1"}}, *GOLD[1:]], vocabulary) == 0
    # a result right up to the last step and lacking nothing is noted as set_aside without shrinking the denominator
    aside = trace(ok=lambda view, results: {"ready": 0, "lacking": {"unit": 0}})
    assert (aside["set_aside"], aside["cells"], aside["metric"], aside["ready"]) == (1, 2, 1, 0)
    assert "ready" in aside["losses"]
    monkeypatch.setenv("PIPELINE_SCORE_STORE_MEASURE", "1")
    assert metric(printed, vocabulary) == 0
    before = trace(ok=lambda view, results: {"ready": 0, "lacking": {"unit": 0}})
    assert (before["set_aside"], before["cells"], before["metric"], before["ready"]) == (0, 2, 1, 0)


def test_the_measures_a_printed_name_holds_are_read_with_the_vocabulary():
    w = legacy.file("intake/records.py", "kb_intake_records")
    vocab = w.Vocab()
    assert e2e.measures(vocab, "accurracy") == {"accuracy"}  # the sheet's own misspelling
    assert e2e.measures(vocab, "Accuracy at | 50% Pairs") == {"accuracy"}
    assert "pearson-correlation" in e2e.measures(vocab, "Pearson Correlations of tumor-only vs tumor-normal estimates")
    assert e2e.measures(vocab, "Precision and Recall") == set()  # ambiguous multi-metric phrase does not match either
    assert e2e.measures(vocab, "F1 scores") == {"f1-score"} and e2e.measures(vocab, "L2 AUROC") == {"auroc"}
    assert e2e.measures(vocab, "unreported") == set() and e2e.measures(vocab, "Epitope Recovery Records (%)") == set()
    assert e2e.measures(vocab, "AUROC") == {"auroc"}


def test_a_value_folded_into_its_duplicate_is_recorded_by_the_result_that_stands_for_it(monkeypatch):
    # the figure's reading of 0.91 (p0) is the one the gold cell pairs with; the writer kept the table's (p1, r1)
    figure = {**pred("p0", "0.91", ["BERT", "AUC"]), "kind": "figure", "table_ref": None, "figure_id": "f1"}
    read = Extraction(work_id="doi:10.1/x", extractor_version="v", records=[figure, pred("p2", "0.80", ["CNN", "AUC"])])
    batch = BATCH.model_copy(update={"fates": [{"pred_id": "p0", "fate": "duplicate", "result": "r1"}]})

    def counts(batch):
        return e2e.trace_paper(make_work(), read, batch, GOLD, items(), FakeStore(), ready, {}, TRUTHS)

    lost, stood = counts(BATCH), counts(batch)
    assert (lost["extracted"], lost["recorded"]) == (2, 1) and (stood["recorded"], stood["ready"]) == (2, 1)
    # a fate that names no standing result, or is no duplicate, records nothing
    assert (
        counts(BATCH.model_copy(update={"fates": [{"pred_id": "p0", "fate": "duplicate", "result": "gone"}]})) == lost
    )
    assert (
        counts(BATCH.model_copy(update={"fates": [{"pred_id": "p0", "fate": "not_numeric", "result": "r1"}]})) == lost
    )
    monkeypatch.setenv("PIPELINE_SCORE_STORE_GRAIN", "1")
    assert counts(batch)["recorded"] == 1

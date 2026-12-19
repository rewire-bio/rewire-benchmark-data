from __future__ import annotations

import json

from kb.pipeline import e2e, legacy
from kb.pipeline.contracts import Extraction, RecordBatch

from .conftest import make_work


class FakeStore:
    def __init__(self):
        self.records = {"m-bert": {"id": "m-bert"}, "m-wrong": {"id": "m-wrong"}}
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
            "attributes": {"extraction_id": "p1"},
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


def test_a_cell_counts_only_when_every_stage_got_it_right():
    counts = e2e.trace_paper(make_work(), EXTRACTION, BATCH, GOLD, items(), FakeStore(), ready, {}, "paper-x")
    assert counts == {
        "cells": 3,
        "no_truth": 1,
        "checked": 2,
        "agree": 1,
        "extracted": 2,
        "recorded": 2,
        "linked": 1,
        "ready": 1,
    }
    not_ready = e2e.trace_paper(
        make_work(), EXTRACTION, BATCH, GOLD, items(), FakeStore(), lambda v, r: {"ready": 0}, {}, "paper-x"
    )
    assert not_ready["ready"] == 0 and not_ready["linked"] == 1
    unrecorded = e2e.trace_paper(
        make_work(),
        EXTRACTION,
        RecordBatch(work_id="w", records=BATCH.records[:2]),
        GOLD,
        items(),
        FakeStore(),
        ready,
        {},
        "paper-x",
    )
    assert unrecorded["extracted"] == 2 and unrecorded["recorded"] == 0


def test_truth_join_skips_ties_and_values_without_shared_labels():
    store = FakeStore()
    store.results.append({"id": "s5", "attributes": {"printed_value": "0.5", "source_locator": "A"}, "_t": "z"})
    rows = [*GOLD, cell("e", "0.5", ["A"], []), cell("f", "0.5", ["A"], [])]
    assert e2e.truth_by_cell(store, rows, "paper-x") == {"a": "m-bert", "b": "m-cnn"}


def test_summarise_gives_shares_overall_and_per_paper():
    out = e2e.summarise(
        {
            "p": {"cells": 4, "no_truth": 0, "extracted": 4, "recorded": 2, "linked": 2, "ready": 1},
            "q": {"cells": 0, "no_truth": 0, "extracted": 0, "recorded": 0, "linked": 0, "ready": 0},
        }
    )
    assert out["e2e"] == out["ready_share"] == 0.25 and out["recorded_per_paper"] == 0.5 and out["papers"] == 2
    assert out["linked_agree_share"] is None
    assert e2e.summarise({"q": {k: 0 for k in e2e.COUNTS}})["e2e"] is None
    checked = {**dict.fromkeys(e2e.COUNTS, 1), "checked": 4, "agree": 3}
    assert e2e.summarise({"p": checked})["linked_agree_share"] == 0.75


def test_score_runs_over_the_gold_papers_that_reached_records(tmp_path, monkeypatch):
    paper = tmp_path / "p1"
    paper.mkdir()
    (paper / "metadata.json").write_text(json.dumps({"paper_id": "p1", "doi": "10.1/X", "source_id": "src-gold"}))
    ledger = legacy.module("ledger")
    monkeypatch.setattr(ledger, "load_gold", lambda d: (GOLD, items()))
    monkeypatch.setattr(e2e, "gold_paths", lambda p: {})
    e2e.gold_papers.cache_clear()
    outputs = {"extract": EXTRACTION, "records": BATCH}
    got = e2e.score(
        [make_work(), make_work("doi:10.1/other"), make_work("github:o/r")],
        lambda stage, work: outputs[stage] if work.work_id == "doi:10.1/x" else None,
        ready=ready,
        store=FakeStore(),
        gold_dir=tmp_path,
    )
    e2e.gold_papers.cache_clear()
    assert got["papers"] == 1 and got["e2e"] == round(1 / 3, 4) and got["per_paper"]["doi:10.1/x"]["cells"] == 3
    assert e2e.score([make_work()], lambda s, w: None, ready=ready, store=FakeStore(), gold_dir=tmp_path) is None


def test_a_cell_the_store_does_not_hold_counts_as_linked_when_it_has_a_system():
    extraction = Extraction(
        work_id="doi:10.1/x", extractor_version="v", records=[*EXTRACTION.records, pred("p3", "0.70", ["X", "F1"])]
    )

    def batch(system_links):
        records = [
            {"id": "ev3", "kind": "evaluation", "name": "e", "status": "needs_review", "links": system_links},
            {
                "id": "r3",
                "kind": "result",
                "name": "r",
                "status": "needs_review",
                "attributes": {"extraction_id": "p3"},
                "links": [{"relation": "evaluation", "target_id": "ev3"}],
            },
        ]
        return RecordBatch(work_id="doi:10.1/x", records=[*BATCH.records, *records])

    def trace(b):
        return e2e.trace_paper(make_work(), extraction, b, GOLD, items(), FakeStore(), ready, {}, "paper-x")

    named = trace(batch([{"relation": "system", "target_id": "m-bert"}]))
    assert named["extracted"] == 3 and named["checked"] == 2 and named["linked"] == 2
    unnamed = trace(batch([]))
    assert unnamed["recorded"] == 3 and unnamed["linked"] == 1

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import link_metric as metric  # noqa: E402
import link_model  # noqa: E402
from test_linking import make_store  # noqa: E402


class Vocab:
    """The part of the record writer's vocabulary the step reads."""
    valid = {"mcc", "auroc", "mean-absolute-error", "source-defined-measure"}
    metrics = {"mcc": ["mcc"], "matthews correlation": ["mcc"], "auroc": ["auroc"], "mae": ["mean-absolute-error"]}
    directions = {"mcc": "higher", "auroc": "higher", "mean-absolute-error": "lower"}

    def heading(self, text):
        return (self.metrics.get(text.casefold().strip()) or [None])[0]

    def metric(self, pred, caption=""):
        for label in reversed(pred["labels"]):
            if label.casefold() in self.metrics:
                return self.metrics[label.casefold()][0], "label", label
        return (("auroc", "caption", "") if "AUROC" in caption else (None, "", ""))


class Session:
    def __init__(self, answers, fail=None):
        self.answers, self.fail, self.asked = list(answers), fail, []
        self.spent, self.answers_cost, self.calls = 0.0, 0.0, {"paid": 0}

    def ask(self, model, system, content, schema, seed, effort=None, max_tokens=None):
        self.asked.append((system, content[0]["text"]))
        if self.fail:
            raise self.fail
        self.calls["paid"] += 1
        data = self.answers.pop(0)
        return {"data": data, "stop_reason": "end_turn" if data is not None else "refusal"}


def store_with_metrics(tmp_path):
    store = make_store(tmp_path)
    measured = {"r-a1": ("mcc", "higher"), "r-a1b": ("mcc", "higher"), "r-a2": ("mcc", "higher"), "r-b1": ("made-up", None)}
    for r in store.results:
        r["attributes"].update(metric=measured[r["id"]][0], metric_direction=measured[r["id"]][1], unit="unitless")
    return store


def test_items_ask_once_per_paper_labels_and_metric_the_vocabulary_holds(tmp_path):
    store = store_with_metrics(tmp_path)
    got = metric.items(store, Vocab.valid, set())
    assert [(i["labels"], i["truth"]["metric"]) for i in got] == [(["DNABERT-2", "MCC"], "mcc"), (["NewNet", "MCC"], "mcc")]
    assert "truth" not in metric.blind(got[0]) and {i["split"] for i in got} <= {"dev", "test"}
    (tmp_path / "gold" / "p1").mkdir(parents=True)
    (tmp_path / "gold" / "p1" / "metadata.json").write_text(json.dumps({"source_id": "src-a"}))
    assert metric.dev_gold_papers(store, tmp_path / "gold") == {"src-a"}
    assert metric.dev_gold_papers(store, tmp_path / "missing") == set()


def test_writer_rules_and_the_score():
    headings = [
        {"id": "h1", "paper": "p", "labels": ["NewNet", "MCC"], "caption": ""},
        {"id": "h2", "paper": "p", "labels": ["NewNet", "median"], "caption": "AUROC on the test set"},
        {"id": "h3", "paper": "q", "labels": ["NewNet", "EF"], "caption": ""},
    ]
    got = metric.decide(headings, "writer", Vocab())
    assert got["h1"] == {"metric": "mcc", "by": "label", "direction": "higher"}
    assert got["h2"]["metric"] == "auroc" and got["h3"] == {"metric": None, "by": None, "direction": None}
    assert metric.decide(headings, "none", Vocab())["h1"]["metric"] is None
    truths = {"h1": ("mcc", "higher"), "h2": ("mcc", "higher"), "h3": ("auroc", "higher")}
    questions = [{**h, "truth": {"metric": truths[h["id"]][0], "direction": truths[h["id"]][1]}} for h in headings]
    papers = metric.per_paper(questions, got)
    assert papers["p"] == {"found": 0.5, "wrong": 0.5, "none": 0.0, "direction": 0.5} and papers["q"]["none"] == 1.0
    assert metric.summarise(papers)["found"]["mean"] == 0.25


def test_the_model_names_labels_once_per_paper_and_the_rules_fill_in():
    headings = [
        {"id": "h1", "paper": "p", "labels": ["NewNet", "median"], "caption": "Mean Nanometer Loss"},
        {"id": "h2", "paper": "p", "labels": ["NewNet", "MCC"], "caption": ""},
        {"id": "h3", "paper": "p", "labels": ["NewNet", "odd score", "x" * 90], "caption": ""},
        {"id": "h4", "paper": "q", "labels": ["B", "EF"], "caption": ""},
    ]
    listing, concepts = metric.render_vocabulary(Vocab())
    assert concepts == ["auroc", "mcc", "mean-absolute-error"] and "k3 | mean-absolute-error | mae | lower" in listing
    labels = metric.paper_labels(headings[:3])
    assert labels[0] == "NewNet" and "x" * 90 not in labels
    # one character: kept as a letter in the place nearest the value ("r"), dropped anywhere else
    marks = [{"labels": ["A", "tool", "r"]}, {"labels": ["tool", "1"]}]
    assert metric.paper_labels(marks) == ["tool", "r"]
    answer = {"answers": [{"label": labels.index("median") + 1, "concept": "k3"}, {"label": labels.index("odd score") + 1, "concept": "none"},
                          {"label": 99, "concept": "k1"}]}
    session = Session([answer, None])
    got = metric.decide(headings, "model", Vocab(), session, {"p": "A paper"})
    assert got["h1"] == {"metric": "mean-absolute-error", "by": "model", "direction": "lower"}
    assert got["h2"]["by"] == "label" and got["h3"]["metric"] is None  # rules fill in; a metric with no concept stays unnamed
    assert "h4" not in got  # a lost answer leaves the paper undecided
    assert "Paper: A paper" in session.asked[0][1] and "Caption: Mean Nanometer Loss" in session.asked[0][1]
    assert "Sentences of the paper" not in session.asked[0][1]
    told = [{**headings[0], "context": ["We report the median absolute error.", " ", "We report the median absolute error."]},
            {**headings[1], "context": "MCC is the Matthews correlation."}]
    session = Session([{"answers": []}])
    metric.decide(told, "model", Vocab(), session, {})
    assert session.asked[0][1].count("- We report the median absolute error.") == 1 and "- MCC is the Matthews correlation." in session.asked[0][1]
    with pytest.raises(link_model.llm.BudgetExceeded):  # no paper named: the caller hears of it
        metric.decide(headings, "model", Vocab(), Session([], fail=link_model.llm.BudgetExceeded("cap")), {})

    class Capped(Session):
        def ask(self, *args, **kwargs):
            self.fail = link_model.llm.BudgetExceeded("cap") if self.calls["paid"] else None
            return super().ask(*args, **kwargs)

    partly = metric.decide(headings, "model", Vocab(), Capped([{"answers": []}]), {})
    assert set(partly) == {"h1", "h2", "h3"}  # the paper finished before the cap is kept


def test_main_scores_and_records(tmp_path, capsys):
    store = store_with_metrics(tmp_path)
    ledger = tmp_path / "ledger.jsonl"
    split = metric.items(store, Vocab.valid, set())[0]["split"]
    assert metric.main(["--set", split, "--show-errors", "3", "--record", "first", "--ledger", str(ledger)], store, Vocab()) == 0
    entry = json.loads(ledger.read_text())
    assert entry["metric"]["found"]["mean"] == 1.0 and entry["questions"] == 2 and entry["note"] == "first"
    session = Session([{"answers": []}])
    assert metric.main(["--set", split, "--matcher", "model", "--papers", "1", "--show-errors", "3", "--ledger", str(ledger)], store, Vocab(), session) == 0
    out = capsys.readouterr().out
    assert "spend: paid $0.00" in out and "LEDGER " in out
    assert metric.main(["--set", split, "--matcher", "none", "--show-errors", "2", "--ledger", str(ledger)], store, Vocab()) == 0
    assert "decided=None stored=mcc" in capsys.readouterr().out


def test_gold_cells_ask_with_their_caption_and_without_the_system_label(tmp_path, capsys):
    store = store_with_metrics(tmp_path)
    for r in store.results:
        r["attributes"]["printed_value"] = {"r-a1": "0.71", "r-a2": "0.80"}.get(r["id"], "9")
    folder = tmp_path / "gold" / "p1"
    folder.mkdir(parents=True)
    (folder / "metadata.json").write_text(json.dumps({"source_id": "src-a"}))
    cells = [
        {"cell_id": "c1", "printed_value": "0.80", "row_labels": ["NewNet"], "column_headers": ["median"],
         "caption": "Matthews correlation", "semantic": {"system_printed": "NewNet"}},
        {"cell_id": "c2", "printed_value": "0.80", "row_labels": ["NewNet"], "column_headers": ["median"],
         "caption": "Matthews correlation", "semantic": {"system_printed": "NewNet"}},
        {"cell_id": "c3", "printed_value": "0.33", "row_labels": ["Other"], "column_headers": ["MCC"]},
    ]
    (folder / "gold.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cells))
    got = metric.gold_items(store, Vocab.valid, tmp_path / "gold")
    assert [(i["labels"], i["caption"], i["truth"]["metric"], i["split"]) for i in got] == [(["median"], "Matthews correlation", "mcc", "gold")]
    assert metric.gold_items(store, Vocab.valid, tmp_path / "missing") == []
    cells[0]["semantic"]["metric_printed"] = cells[1]["semantic"]["metric_printed"] = "AUROC"  # the join gave another metric's value
    (folder / "gold.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cells))
    assert metric.gold_items(store, Vocab.valid, tmp_path / "gold", Vocab().heading) == []
    for c in cells[:2]:
        c["semantic"]["metric_printed"] = "MCC"
    (folder / "gold.jsonl").write_text("".join(json.dumps(c) + "\n" for c in cells))
    assert metric.main(["--set", "gold", "--ledger", str(tmp_path / "l.jsonl")], store, Vocab(), gold_dir=tmp_path / "gold") == 0
    assert "none      1.000" in capsys.readouterr().out


def test_model_takes_the_nearest_label_it_gave_a_concept_by_number_or_name():
    headings = [{"id": "h1", "paper": "p", "labels": ["(0.1, 1]", "test_auc", "mean"], "caption": ""}]
    labels = metric.paper_labels(headings)
    answer = {"answers": [{"label": labels.index("test_auc") + 1, "concept": " AUROC "}, {"label": labels.index("mean") + 1, "concept": "none"}]}
    got = metric.decide(headings, "model", Vocab(), Session([answer]), {})
    assert got["h1"] == {"metric": "auroc", "by": "model", "direction": "higher"}


def test_a_close_concept_counts_as_the_stored_one():
    questions = [{"id": "q", "paper": "p", "truth": {"metric": "hit-ef", "direction": "higher"}}]
    decided = {"q": {"metric": "ef", "direction": "higher"}}
    assert metric.per_paper(questions, decided, {"hit-ef": {"ef"}})["p"]["found"] == 1.0
    assert metric.per_paper(questions, decided, {})["p"]["wrong"] == 1.0
    assert metric.per_paper(questions, decided)["p"]["wrong"] == 1.0  # the real vocabulary knows neither name

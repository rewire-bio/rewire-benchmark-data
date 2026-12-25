"""The paper's own direction for a measure whose concept gives none (kb/pipeline/directions.py)."""

from kb.pipeline import directions


def result(rid, pred, metric="proportion", direction="unknown", kind="result"):
    return {
        "id": rid,
        "kind": kind,
        "attributes": {"extraction_id": pred, "metric": metric, "metric_direction": direction},
    }


PREDS = [
    {"pred_id": "a", "value": "11.7", "file": "s.pdf", "figure_id": "Figure 5", "metric": "Frac. hits (%)",
     "labels": ["Metabolism", "ToolA"], "caption": "Fraction of known hits recovered; higher is better."},
    {"pred_id": "b", "value": "5.1", "file": "s.pdf", "figure_id": "Figure 5", "metric": "Frac. hits (%)",
     "labels": ["Immune"]},
    {"pred_id": "c", "value": "0.3", "file": "t.csv", "table_ref": "T1", "column_labels": ["tool", "prevalence"],
     "reading": {"what": "share of samples with the variant"}},
    {"pred_id": "d", "value": "9", "file": "t.csv", "table_ref": "T1", "metric": "n"},
    {"pred_id": "e", "value": "1", "file": "t.csv", "table_ref": "T1"},
]  # fmt: skip


class Session:
    def __init__(self, answers):
        self.answers, self.texts = answers, []

    def ask(self, model, system, content, schema, repeat, effort, max_tokens):
        self.texts.append(content[0]["text"])
        return {"data": {"answers": self.answers} if self.answers is not None else None}


def test_the_paper_is_asked_once_for_each_heading_left_without_a_direction():
    records = [
        result("r1", "a"), result("r2", "b"), result("r3", "c"),
        result("r4", "d", metric="count"),  # never compared: not asked
        result("r5", "a", metric="accuracy", direction="higher"),  # settled by its concept
        result("r6", "e"),  # no heading to ask about
        result("r7", "missing"),
        {"id": "ev", "kind": "evaluation", "attributes": {}},
    ]  # fmt: skip
    session = Session([
        {"question": 1, "direction": "higher", "quote": "higher is better"},
        {"question": 2, "direction": "neither", "quote": ""},
        {"question": 9, "direction": "lower", "quote": "prevalence"},
    ])  # fmt: skip
    out, gained = directions.asked(records, PREDS, "A paper", session)
    by = {r["id"]: r["attributes"].get("metric_direction") for r in out}
    # both values under the figure's heading take the one answer; the prevalence stays open
    assert gained == 2 and by["r1"] == by["r2"] == "higher" and by["r3"] == "unknown" and by["r6"] == "unknown"
    assert len(session.texts) == 1 and session.texts[0].count("Question ") == 2
    assert (
        "Question 1: Frac. hits (%)\n  filed as: proportion\n  table or figure: Fraction of known hits"
        in session.texts[0]
    )
    assert "  a value printed there: 11.7 (labels: Metabolism | ToolA)" in session.texts[0]
    assert "Question 2: prevalence" in session.texts[0] and "share of samples with the variant" in session.texts[0]
    assert "a value printed there: 0.3\n" in session.texts[0] + "\n"


def test_an_answer_that_quotes_nothing_it_was_shown_is_not_kept():
    records = [result("r1", "a")]
    for answers in ([{"question": 1, "direction": "lower", "quote": "lower is better"}],
                    [{"question": 1, "direction": "higher", "quote": ""}], None):  # fmt: skip
        out, gained = directions.asked(records, PREDS, "A paper", Session(answers))
        assert gained == 0 and out == records
    # nothing open: nothing is asked
    silent = Session([])
    assert directions.asked([result("r5", "a", direction="lower")], PREDS, "A paper", silent) == (
        [result("r5", "a", direction="lower")], 0) and silent.texts == []  # fmt: skip


def test_a_long_list_of_headings_is_asked_in_parts(monkeypatch):
    monkeypatch.setattr(directions, "PER_CALL", 1)
    session = Session([{"question": 1, "direction": "neither", "quote": ""}])
    directions.asked([result("r1", "a"), result("r3", "c")], PREDS, "A paper", session)
    assert len(session.texts) == 2
    # a heading with no caption or reading is asked with its value alone
    bare = Session([])
    directions.asked([result("r2", "b")], PREDS, "A paper", bare)
    assert "table or figure" not in bare.texts[0]

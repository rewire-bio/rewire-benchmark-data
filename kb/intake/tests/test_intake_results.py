import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import results  # noqa: E402


class Session:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def ask(self, model, system, content, schema, repeat, effort="high", max_tokens=0):
        self.asked.append(content[0]["text"])
        return {"data": self.answers.pop(0)}


def value(pred, kind, ref, labels, file="a.xml", caption=""):
    return {"pred_id": pred, "kind": kind, "value": "0.5", "file": file, "table_ref": ref, "labels": labels,
            "caption": caption}


def test_judge_names_the_tables_and_figures_that_hold_no_results():
    preds = [
        value("p1", "table", "T1", ["ours", "AUROC"], caption="Table 1. Performance"),
        value("p2", "table", "T1", ["baseline", "AUROC"]),
        value("p3", "figure", "F2", ["BRCA1", ""], caption="Fig 2. Dependency scores"),
        value("p4", "table", "T3", ["cohort", "n"]),
        value("p5", "table", "T4", []),
        value("p6", "text", None, []),
        {**value("p7", "figure", None, ["x"], file="c.pdf"), "figure_id": "Figure 3", "figure_caption": "Fig. 3 | A heatmap."},
        {**value("p8", "table", None, ["y"], file="c.pdf"), "context": "Table 2.  Cohort\nsizes"},
        value("p9", "table", None, ["z"], file="c.pdf"),
        *[value(f"q{n}", "table", "T9", [f"row {n}"], file="b.pdf") for n in range(40)],
    ]
    session = Session([{"results": False, "holds": "gene scores"}, {"results": True, "holds": "scores"},
                       {"results": False}, None, {"results": True, "holds": ""},
                       {"results": False, "holds": "nothing named"}, {"results": True}, {"results": False, "holds": "sizes"}])
    held = results.judge(preds, "A paper", session)
    assert held == {("a.xml", "F2"): "gene scores", ("a.xml", "T3"): "", ("c.pdf", ""): "nothing named",
                    ("c.pdf", "Table 2. Cohort sizes"): "sizes"}
    assert len(session.asked) == 8 and "Table: not named" in session.asked[5]
    assert "Caption: Fig. 3 | A heatmap." in session.asked[6]
    assert "Figure: Figure 3" in session.asked[6] and "Caption: Table 2.  Cohort\nsizes" in session.asked[7]
    assert "Caption: Table 1. Performance" in session.asked[1] and "- baseline | AUROC: 0.5" in session.asked[1]
    assert session.asked[0].startswith("Paper title: A paper\nFigure: F2") and "- BRCA1: 0.5" in session.asked[0]
    assert "Caption: not read" in session.asked[2] and "- no labels: 0.5" in session.asked[3]
    assert session.asked[4].count("\n- ") == results.SHOWN and "Values (40 read" in session.asked[4]
    assert results.group_of(preds[5]) is None and results.group_of(preds[6]) == ("c.pdf", "Figure 3")
    assert results.judge([], "", Session([])) == {} and "not known" in results.question("", "T", "table", "", [])

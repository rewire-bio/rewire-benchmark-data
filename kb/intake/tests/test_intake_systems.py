import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))

import systems  # noqa: E402


class Session:
    def __init__(self, answers):
        self.answers, self.asked = answers, []

    def ask(self, model, system, content, schema, repeat, effort="high", max_tokens=0):
        self.asked.append((model, content[0]["text"]))
        return {"data": self.answers.pop(0)}


def test_judge_keeps_only_asked_labels_that_name_a_system(monkeypatch):
    monkeypatch.setattr(systems, "BATCH", 2)
    session = Session([
        {"labels": [{"label": "Breast", "is_system": False, "kind": "none"},
                    {"label": "AssayNet", "is_system": True, "kind": "model"}]},
        {"labels": [{"label": "chr1", "is_system": True, "kind": "none"},
                    {"label": "Invented", "is_system": True, "kind": "model"}]},
        None,
    ])
    candidates = [{"name": "chr1", "where": ["file a.xlsx; row chr1"], "beside": ["AUROC"]}, {"name": "Breast", "where": []},
                  {"name": "AssayNet", "where": []}, {"name": "Zeta", "where": []}, {"name": "last", "where": []}]
    assert systems.judge(candidates, "A paper", session) == {"AssayNet": "model"}
    assert len(session.asked) == 3 and session.asked[0][0] == systems.MODEL
    text = session.asked[1][1]
    assert "Paper title: A paper" in text and "printed at: file a.xlsx; row chr1" in text
    assert "other labels of the same values: AUROC" in text
    assert "Paper title: not known" in systems.question("", [])
    asked = systems.question("T", [{"name": "RhoMax", "read": "RhoMax, our model"}, {"name": "Breast"}])
    assert asked.count("took this for the system") == 1 and "from the paper's words: RhoMax, our model" in asked

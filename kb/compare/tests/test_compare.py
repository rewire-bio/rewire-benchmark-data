import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import compare  # noqa: E402


def store(root: Path, value: str, with_result: bool = True, parent: bool = True) -> Path:
    files = {
        "entities/models.jsonl": [{"id": "m1", "kind": "model", "name": "M one", "links": []}],
        "entities/configurations.jsonl": [{"id": "c1", "kind": "configuration", "name": "M one, tuned",
                                           "links": [{"relation": "configuration_of", "target_id": "m1"}] if parent else []}],
        "entities/protocols.jsonl": [{"id": "p1", "kind": "protocol", "name": "P", "links": []}],
        "entities/sources.jsonl": [{"id": "s1", "kind": "source", "name": "S", "links": [],
                                    "attributes": {"doi": "10.1/ABC", "url": "https://doi.org/10.1/abc"}}],
        "entities/datasets.jsonl": [{"id": "d1", "kind": "dataset", "name": "D", "links": []}],
        "evidence/evaluations/0.jsonl": [{"id": "e1", "kind": "evaluation", "attributes": {"origin": "author_reported"},
                                          "links": [{"relation": "system", "target_id": "c1"},
                                                    {"relation": "assessment", "target_id": "p1"},
                                                    {"relation": "data", "target_id": "d1"}]}],
        "evidence/results/0.jsonl": [{"id": "r1", "kind": "result", "status": "source_checked", "source_ids": ["s1"],
                                      "links": [{"relation": "evaluation", "target_id": "e1"}],
                                      "attributes": {"metric": "auroc", "metric_direction": "higher", "unit": "ratio",
                                                     "printed_value": value}}] if with_result else [],
        "evidence/claims/0.jsonl": [{"id": "j1", "kind": "claim", "status": "source_checked",
                                     "attributes": {"field": "links:assessed_by:p1", "reviewed_evaluations": ["e1"]}}],
    }
    for name, rows in files.items():
        path = root / "data" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    return root


def test_a_store_reproduces_its_own_pinned_results(tmp_path):
    report = compare.compare(store(tmp_path / "a", "0.91"), tmp_path / "a")
    assert report["pinned"] == {"evaluations": 1, "results": 1, "reproduced": 1, "changed": 0, "missing": 0,
                                "papers": {"s1": {"reproduced": 1}}}
    assert report["ready_new"]["share"] == 1.0


def test_a_changed_value_and_a_missing_result_are_reported(tmp_path):
    old = store(tmp_path / "old", "0.91")
    assert compare.compare(old, store(tmp_path / "changed", "0.19"))["pinned"]["changed"] == 1
    assert compare.compare(old, store(tmp_path / "gone", "0.91", with_result=False))["pinned"]["missing"] == 1


def test_a_configuration_with_no_model_is_not_ready(tmp_path):
    report = compare.compare(store(tmp_path / "a", "0.91", parent=False), tmp_path / "a")
    assert report["ready_new"]["ready"] == 0 and report["ready_new"]["lacking"]["system"] == 1


def test_one_paper_is_compared_by_its_work_id(tmp_path):
    from link_store import Store
    old = Store(store(tmp_path / "old", "0.91"))
    pins = compare.pinned_evaluations(tmp_path / "old")
    same = [r for r in old.results] + [old.records["e1"]]
    report = compare.compare_paper("doi:10.1/abc", same, old, pins)
    assert report["pinned"] == {"reproduced": 1, "changed": 0, "missing": 0} and report["comparison_ready"] == 1.0
    assert compare.compare_paper("doi:10.1/abc", [], old, pins)["pinned"]["missing"] == 1
    assert compare.compare_paper("doi:10.9/other", [], old, pins)["pinned"] == {"reproduced": 0, "changed": 0, "missing": 0}
    assert compare.compare_paper("s1", same, old, pins)["pinned"]["reproduced"] == 1


def test_the_command_exits_1_when_a_pinned_result_changed(tmp_path, monkeypatch, capsys):
    old, new = store(tmp_path / "old", "0.91"), store(tmp_path / "new", "0.19")
    out = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["compare.py", "--old", str(old), "--new", str(new), "--json", str(out)])
    assert compare.main() == 1 and json.loads(out.read_text())["pinned"]["changed"] == 1
    monkeypatch.setattr(sys, "argv", ["compare.py", "--old", str(old), "--new", str(old)])
    assert compare.main() == 0 and "1 reproduced" in capsys.readouterr().out

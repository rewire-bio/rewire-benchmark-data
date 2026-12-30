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
    assert report["pinned"] == {"evaluations": 1, "results": 1, "reproduced": 1, "moved": 0, "changed": 0, "missing": 0,
                                "papers": {"s1": {"reproduced": 1}}, "repin": {}, "moved_to": {}}
    assert report["ready_new"]["share"] == 1.0


def test_a_changed_value_and_a_missing_result_are_reported(tmp_path):
    old = store(tmp_path / "old", "0.91")
    assert compare.compare(old, store(tmp_path / "changed", "0.19"))["pinned"]["changed"] == 1
    assert compare.compare(old, store(tmp_path / "gone", "0.91", with_result=False))["pinned"]["missing"] == 1


def test_a_configuration_with_no_model_is_not_ready(tmp_path):
    report = compare.compare(store(tmp_path / "a", "0.91", parent=False), tmp_path / "a")
    assert report["ready_new"]["ready"] == 0 and report["ready_new"]["lacking"]["system"] == 1


def test_by_design_metric_still_reports_other_missing_fields(tmp_path):
    from link_store import Store

    s = Store(store(tmp_path / "a", "10", parent=False))
    s.results[0]["attributes"]["metric"] = "count"
    s.results[0]["attributes"]["metric_direction"] = None
    s.results[0]["attributes"]["unit"] = None
    out = compare.ready(s)
    assert out["not_comparable"] == 1 and out["comparable"] == 0
    assert out["lacking"]["system"] == 1 and out["lacking"]["unit"] == 1 and out["lacking"]["direction"] == 0


def test_one_paper_is_compared_by_its_work_id(tmp_path):
    from link_store import Store
    old = Store(store(tmp_path / "old", "0.91"))
    pins = compare.pinned_evaluations(tmp_path / "old")
    same = [r for r in old.results] + [old.records["e1"]]
    report = compare.compare_paper("doi:10.1/abc", same, old, pins)
    assert report["pinned"] == {"reproduced": 1, "moved": 0, "changed": 0, "missing": 0} and report["comparison_ready"] == 1.0
    assert report["repin"] == {}
    assert compare.compare_paper("doi:10.1/abc", [], old, pins)["pinned"]["missing"] == 1
    assert compare.compare_paper("doi:10.9/other", [], old, pins)["pinned"] == {"reproduced": 0, "moved": 0, "changed": 0, "missing": 0}
    assert compare.compare_paper("s1", same, old, pins)["pinned"]["reproduced"] == 1


def test_the_command_exits_1_when_a_pinned_result_changed(tmp_path, monkeypatch, capsys):
    old, new = store(tmp_path / "old", "0.91"), store(tmp_path / "new", "0.19")
    out = tmp_path / "report.json"
    monkeypatch.setattr(sys, "argv", ["compare.py", "--old", str(old), "--new", str(new), "--json", str(out)])
    assert compare.main() == 1 and json.loads(out.read_text())["pinned"]["changed"] == 1
    monkeypatch.setattr(sys, "argv", ["compare.py", "--old", str(old), "--new", str(old)])
    assert compare.main() == 0 and "1 reproduced" in capsys.readouterr().out


def rebuilt(value: str, parent: str = "m1") -> list[dict]:
    """What the record writer makes for the same table cell: its own configuration, protocol, evaluation and result ids."""
    return [
        {"id": "intake-c", "kind": "configuration", "name": "M one, tuned", "links": [{"relation": "configuration_of", "target_id": parent}]},
        {"id": "intake-p", "kind": "protocol", "name": "Table 2", "links": []},
        {"id": "intake-e", "kind": "evaluation", "attributes": {"origin": "author_reported"},
         "links": [{"relation": "system", "target_id": "intake-c"}, {"relation": "assessment", "target_id": "intake-p"}]},
        {"id": "intake-r", "kind": "result", "status": "needs_review", "source_ids": ["s1"],
         "links": [{"relation": "evaluation", "target_id": "intake-e"}], "attributes": {"metric": "auroc", "printed_value": value}},
    ]


def test_a_value_rebuilt_under_new_ids_is_moved_and_its_pin_can_follow(tmp_path):
    from link_store import Store
    old = Store(store(tmp_path / "old", "0.91"))
    pins = compare.pinned_evaluations(tmp_path / "old")
    report = compare.compare_paper("doi:10.1/abc", rebuilt("0.910"), old, pins)
    assert report["pinned"] == {"reproduced": 0, "moved": 1, "changed": 0, "missing": 0}
    assert report["repin"] == {"e1": "intake-e"} and report["moved_to"] == {"e1": ["intake-r"]}
    assert compare.compare_paper("doi:10.1/abc", rebuilt("0.19"), old, pins)["pinned"]["missing"] == 1
    # the system got a new record in the rebuild: the same value under the same name still moves
    renamed = rebuilt("0.91", parent="no-such-model")
    assert compare.compare_paper("doi:10.1/abc", renamed, old, pins)["pinned"]["moved"] == 1
    renamed[0]["name"] = "Another tool"
    assert compare.compare_paper("doi:10.1/abc", renamed, old, pins)["pinned"]["missing"] == 1


def test_printed_values_match_as_numbers_but_a_percentage_is_not_a_ratio():
    assert compare.same_value("0.91", " 0.91 ") and compare.same_value("1,200", "1200") and compare.same_value("91%", "91.0%")
    assert not compare.same_value("91%", "91") and not compare.same_value("n/a", "0.9") and not compare.same_value(None, "1")


def test_a_measure_with_no_direction_by_design_is_not_counted_as_lacking_one():
    class Empty:
        records: dict = {}

        def link(self, *_):
            return None

        def system(self, _):
            return None

    got = compare.ready(Empty(), [
        {"id": "r1", "attributes": {"metric": "count"}},
        {"id": "r2", "attributes": {"metric": "source-defined-measure"}},
        {"id": "r3", "attributes": {"metric": "auroc"}},
    ])
    assert (got["results"], got["comparable"], got["not_comparable"]) == (3, 1, 2)
    assert got["lacking"]["direction"] == 1 and got["share"] == 0.0 and got["share_of_all"] == 0.0
    assert compare.ready(Empty(), [{"id": "r1", "attributes": {"metric": "count"}}])["share"] is None


def test_a_result_that_was_never_reviewed_is_not_counted_as_pinned(tmp_path):
    old = store(tmp_path / "old", "0.91")
    path = old / "data/evidence/results/0.jsonl"
    draft = {**json.loads(path.read_text()), "id": "r2", "status": "needs_review"}
    path.write_text(path.read_text() + json.dumps(draft) + "\n")
    assert compare.compare(old, old)["pinned"]["results"] == 1


def test_a_number_printed_twice_follows_the_rest_of_its_evaluation(tmp_path):
    from link_store import Store
    old = Store(store(tmp_path / "old", "0.91"))
    pins = compare.pinned_evaluations(tmp_path / "old")
    twice = rebuilt("0.91")
    evaluation, result = twice[-2], twice[-1]
    # the same value under a second rebuilt evaluation whose id sorts first, and a second pinned result only the first holds
    other = [{**evaluation, "id": "intake-a"}, {**result, "id": "intake-a-r", "links": [{"relation": "evaluation", "target_id": "intake-a"}]}]
    more = {**result, "id": "intake-r2", "attributes": {"metric": "auroc", "printed_value": "0.55"}}
    old.results.append({**old.results[0], "id": "r2", "attributes": {**old.results[0]["attributes"], "printed_value": "0.55"}})
    report = compare.compare_paper("doi:10.1/abc", [*twice, *other, more], old, pins)
    assert report["pinned"]["moved"] == 2 and report["repin"] == {"e1": "intake-e"}
    assert report["moved_to"] == {"e1": ["intake-r", "intake-r2"]}


def test_a_number_found_only_under_another_metric_does_not_choose_where_a_pin_moves(tmp_path):
    from link_store import Store
    old = Store(store(tmp_path / "old", "0.91"))
    pins = compare.pinned_evaluations(tmp_path / "old")
    old.results.append({**old.results[0], "id": "r2", "attributes": {**old.results[0]["attributes"], "metric": "likelihood-ratio", "printed_value": "1"}})
    new = rebuilt("0.91")
    evaluation, result = new[-2], new[-1]
    # the rebuild holds a 1 only as a count under another evaluation: the value is there, the result is not
    count = {**result, "id": "intake-b-r", "links": [{"relation": "evaluation", "target_id": "intake-b"}],
             "attributes": {"metric": "count", "printed_value": "1"}}
    report = compare.compare_paper("doi:10.1/abc", [*new, {**evaluation, "id": "intake-b"}, count], old, pins)
    assert report["pinned"]["moved"] == 2
    assert report["repin"] == {"e1": "intake-e"} and report["moved_to"] == {"e1": ["intake-r"]}
    # found by its number alone and nothing else to go by, the result still moves there (a metric can be renamed)
    old.results.pop(0)
    alone = compare.compare_paper("doi:10.1/abc", [*rebuilt("0.5"), {**evaluation, "id": "intake-b"}, count], old, pins)
    assert alone["repin"] == {"e1": "intake-b"} and alone["moved_to"] == {"e1": ["intake-b-r"]}
    # the same number under two rebuilt evaluations with nothing to choose between them: the pin stays
    twin = {**count, "id": "intake-c-r", "links": [{"relation": "evaluation", "target_id": "intake-c2"}]}
    tied = [*rebuilt("0.5"), {**evaluation, "id": "intake-b"}, {**evaluation, "id": "intake-c2"}, count, twin]
    assert compare.compare_paper("doi:10.1/abc", tied, old, pins)["repin"] == {}


def test_two_pinned_evaluations_share_a_rebuilt_one_only_when_found_with_their_metric(tmp_path):
    from link_store import Store
    old = Store(store(tmp_path / "old", "0.91"))
    old.records["e2"] = {**old.records["e1"], "id": "e2"}
    old.results.append({**old.results[0], "id": "r2", "links": [{"relation": "evaluation", "target_id": "e2"}]})
    # the rebuild keeps as one evaluation what the store keeps as two: both pins move to it
    report = compare.compare_paper("doi:10.1/abc", rebuilt("0.91"), old, {"e1", "e2"})
    assert report["pinned"]["moved"] == 2 and report["repin"] == {"e1": "intake-e", "e2": "intake-e"}
    # found by the number alone, two pins on one evaluation say nothing
    for r in old.results:
        r["attributes"] = {**r["attributes"], "metric": "likelihood-ratio"}
    report = compare.compare_paper("doi:10.1/abc", rebuilt("0.91"), old, {"e1", "e2"})
    assert report["pinned"]["moved"] == 2 and report["repin"] == {}

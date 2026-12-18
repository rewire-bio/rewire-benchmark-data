import json
from pathlib import Path

import pytest

from kb.format import check, cli, export, normalise, store

NINE = dict.fromkeys(check.COMPARISON_FIELDS)


def rec(rid, kind, links=(), status="source_checked", description="", **attributes):
    return {
        "id": rid,
        "kind": kind,
        "name": rid,
        "description": description,
        "status": status,
        "facets": {},
        "source_ids": [],
        "links": [{"relation": r, "target_id": t} for r, t in links],
        "attributes": attributes,
    }


def evaluation(rid, comparison, assessment="p1"):
    return rec(rid, "evaluation", [("system", "m1"), ("assessment", assessment), ("data", "d1")], comparison=comparison)


def result(rid, **extra):
    attrs = {
        "printed_value": "0.5",
        "numeric_value": "0.5",
        "metric": "auroc",
        "metric_direction": "higher",
        "unit": "unitless",
        "source_locator": "Table 1",
    }
    attrs.update(extra)
    return rec(rid, "result", [("evaluation", "e1")], **attrs)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """A small store: entity files and sharded evidence, as the TypeScript tools lay it out."""
    entities = tmp_path / "data" / "entities"
    entities.mkdir(parents=True)
    (entities / "protocols.jsonl").write_text(
        "\n".join(json.dumps(r) for r in [rec("p1", "protocol"), rec("t1", "task")]) + "\n"
    )
    (entities / "models.jsonl").write_text(json.dumps(rec("m1", "model")) + "\n\n")
    evaluations = tmp_path / "data" / "evidence" / "evaluations"
    evaluations.mkdir(parents=True)
    rows = [
        evaluation("e1", {"protocol_id": "p1", "metric_implementation": "x"}),
        evaluation("e2", {**NINE, "protocol_id": "p1"}),
        evaluation("e3", {"protocol_id": "gone"}, assessment="t1"),
        evaluation("e4", {"protocol_id": "p1"}),
    ]
    (evaluations / "0.jsonl").write_text("\n".join(store.serialise(r) for r in rows) + "\n")
    results = tmp_path / "data" / "evidence" / "results"
    results.mkdir(parents=True)
    (results / "0.jsonl").write_text(store.serialise(result("r1", learning_rate=0.00002)) + "\n")
    claims = tmp_path / "data" / "evidence" / "claims"
    claims.mkdir(parents=True)
    claim = rec("c1", "claim", pins=[{"record_id": "e4", "fields": [], "sha256": "x"}])
    (claims / "0.jsonl").write_text(store.serialise(claim) + "\n")
    return tmp_path


# ------------------------------------------------------------------------------------------- store


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (0.00002, "0.00002"),
        (2e-7, "2e-7"),
        (1.5e-7, "1.5e-7"),
        (0.0, "0"),
        (-0.5, "-0.5"),
        (64.0, "64"),
        (1e21, "1e+21"),
        (1.5e22, "1.5e+22"),
        (123456789012345680000.0, "123456789012345680000"),
        (0.000001, "0.000001"),
        (12.25, "12.25"),
        (float("nan"), "null"),
        (float("inf"), "null"),
    ],
)
def test_js_number(value, text):
    assert store.js_number(value) == text


def test_serialise_matches_json_stringify():
    value = {"b": [1, 2.5, None, True, "é\n"], "a": {"x": 1e-7}}
    assert store.serialise(value) == '{"b":[1,2.5,null,true,"é\\n"],"a":{"x":1e-7}}'


def test_read_store_and_pins(root):
    records = store.read_store(root)
    assert set(records) == {"p1", "t1", "m1", "e1", "e2", "e3", "e4", "r1", "c1"}
    assert store.pinned_ids(records.values()) == {"e4"}
    assert store.record_sha256(records["r1"]) == store.record_sha256(json.loads(store.serialise(records["r1"])))


# ------------------------------------------------------------------------------------------- check


def test_check_record_rules():
    kinds = {"p1": "protocol", "t1": "task", "m1": "model"}
    found = check.check_record(evaluation("e", {"protocol_id": "zz", "extra": 1}), kinds)
    assert [f.rule for f in found] == ["comparison.missing", "comparison.unknown", "comparison.protocol"]
    assert found[2].detail == "zz is missing"
    assert check.check_record(evaluation("e", {**NINE, "protocol_id": "t1", "subset": "s"}), kinds) == []
    assert check.check_record(evaluation("e", {**NINE, "protocol_id": None}), kinds) == []
    bad_links = rec("e", "evaluation", [("system", "m1")], comparison="not a dict")
    rules = [f.rule for f in check.check_record(bad_links, kinds)]
    assert rules == ["comparison.missing", "evaluation.links"]


def test_check_result_rules():
    assert check.check_record(result("r"), {}) == []
    assert check.check_record(result("r", numeric_value="+16.0"), {}) == []
    assert check.check_record(result("r", numeric_value=None), {}) == []
    found = check.check_record(result("r", numeric_value=0.5), {})
    assert [f.rule for f in found] == ["result.numeric"]
    found = check.check_record(result("r", numeric_value="about 3"), {})
    assert found[0].detail == "'about 3'"
    bare = rec("r", "result", missing_metadata={"unit": {"reason": "unreported"}}, unit="unitless")
    rules = [f.rule for f in check.check_record(bare, {})]
    assert rules == ["missing.both", "result.links", "result.core"]


def test_source_defined_measure_needs_printed_name():
    ok = result("r", metric="source-defined-measure", metric_qualifier="metric as printed: SNR gain")
    assert check.check_record(ok, {}) == []
    for bad in ("SNR gain", None):
        extra = {"metric_qualifier": bad} if bad else {}
        r = result("r", metric="source-defined-measure", **extra)
        assert [f.rule for f in check.check_record(r, {})] == ["metric.source_defined"]


def test_boilerplate_only_for_new_records():
    stock = next(iter(check.BOILERPLATE))
    r = result("r")
    r["description"] = stock
    assert check.check_record(r, {}) == []
    assert [f.rule for f in check.check_record(r, {}, new=True)] == ["description.boilerplate"]


def test_counts_and_ratchet():
    findings = [check.Finding("result.core", "a", ""), check.Finding("result.core", "b", "")]
    current = check.counts(findings)
    assert current["result.core"] == 2 and current["result.links"] == 0
    assert check.ratchet(current, {"result.core": 2}) == []
    assert check.ratchet(current, {"result.core": 1}) == ["result.core: 2 > baseline 1"]


# --------------------------------------------------------------------------------------- normalise


def test_normalise_changes(root):
    records = store.read_store(root)
    lines = list(normalise.changes(records.values(), store.pinned_ids(records.values())))
    assert [line["id"] for line in lines] == ["e1", "e3"]
    e1 = lines[0]["record"]["attributes"]["comparison"]
    assert list(e1)[:2] == ["protocol_id", "metric_implementation"]
    assert set(e1) == set(check.COMPARISON_FIELDS) and e1["split"] is None and e1["metric_implementation"] == "x"
    assert lines[1]["record"]["attributes"]["comparison"]["protocol_id"] == "t1"
    assert lines[0]["base_sha256"] == store.record_sha256(records["e1"])
    assert lines[0]["sha256"] == store.record_sha256(lines[0]["record"])
    assert records["e1"]["attributes"]["comparison"] == {"protocol_id": "p1", "metric_implementation": "x"}
    with_pinned = list(normalise.changes(records.values(), {"e4"}, include_pinned=True))
    assert [line["id"] for line in with_pinned] == ["e1", "e3", "e4"]


def test_protocol_kept_when_assessment_is_not_an_assessment():
    e = evaluation("e", {**NINE, "protocol_id": "gone"}, assessment="m1")
    assert normalise.normal_comparison(e, {"m1": "model"})["protocol_id"] == "gone"


def test_normalise_skips_non_dict_comparison():
    e = evaluation("e", None)
    assert list(normalise.changes([e, rec("m", "model")], set())) == []


# ------------------------------------------------------------------------------------------ export


def test_rows(root):
    tables = export.rows(root)
    assert len(tables["records"]) == 9
    e3 = next(r for r in tables["evaluations"] if r["id"] == "e3")
    assert e3["assessment_id"] == "t1" and e3["comparison_split"] is None and e3["origin"] is None
    r1 = tables["results"][0]
    assert r1["numeric_float"] == 0.5 and r1["evaluation_id"] == "e1"
    assert json.loads(r1["line"])["attributes"]["learning_rate"] == 0.00002


def test_write_parquet(root, tmp_path):
    pq = pytest.importorskip("pyarrow.parquet")
    out = tmp_path / "out"
    assert export.write_parquet(root, out) == {"records": 9, "evaluations": 4, "results": 1}
    table = pq.read_table(out / "results.parquet")
    assert table.column("numeric_value").to_pylist() == ["0.5"]
    empty = tmp_path / "empty"
    (empty / "data" / "entities").mkdir(parents=True)
    assert export.write_parquet(empty, tmp_path / "out2") == {"records": 0, "evaluations": 0, "results": 0}


# --------------------------------------------------------------------------------------------- cli


def test_cli_check_and_baseline(root, tmp_path, capsys):
    baseline = tmp_path / "baseline.json"
    assert cli.main(["check", "--root", str(root), "--baseline", str(baseline), "--write-baseline"]) == 0
    assert json.loads(baseline.read_text())["comparison.missing"] == 3
    assert cli.main(["check", "--root", str(root), "--baseline", str(baseline)]) == 0
    baseline.write_text(json.dumps({"comparison.missing": 1}))
    assert cli.main(["check", "--root", str(root), "--baseline", str(baseline)]) == 1
    assert "rose: comparison.missing" in capsys.readouterr().err
    assert cli.main(["check", "--root", str(root), "--baseline", str(tmp_path / "none.json")]) == 1


def test_cli_batch(root, tmp_path, capsys):
    good = tmp_path / "good.jsonl"
    good.write_text(store.serialise(evaluation("n1", {**NINE, "protocol_id": "p1"})) + "\n")
    assert cli.main(["batch", str(good), "--root", str(root)]) == 0
    envelope = tmp_path / "paper.json"
    envelope.write_text(json.dumps({"payload": {"records": [evaluation("n2", {"protocol_id": "p1"})]}}))
    assert cli.main(["batch", str(envelope), "--root", str(root)]) == 1
    assert "comparison.missing\tn2" in capsys.readouterr().out
    bare = tmp_path / "bare.json"
    bare.write_text(json.dumps({"records": []}))
    assert cli.main(["batch", str(bare), "--root", str(root)]) == 0


def test_cli_normalise_and_parquet(root, tmp_path, capsys):
    out = tmp_path / "x" / "changes.jsonl"
    assert cli.main(["normalise", "--root", str(root), "--out", str(out)]) == 0
    assert len(out.read_text().splitlines()) == 2
    pytest.importorskip("pyarrow")
    assert cli.main(["parquet", "--root", str(root), "--out", str(tmp_path / "pq")]) == 0
    assert '"results": 1' in capsys.readouterr().out

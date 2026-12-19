import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import link_trace  # noqa: E402


def docs():
    extraction = {"payload": {"records": [
        {"pred_id": "v1", "labels": ["Model A", "EF"], "caption": "Table 1"},
        {"pred_id": "v2", "labels": ["Model A", "Acc"], "context": "Table 2"},
        {"pred_id": "v3", "labels": ["n"]},
    ]}}
    batch = {"records": [
        {"id": "m", "kind": "model", "name": "Model A", "links": []},
        {"id": "c", "kind": "configuration", "name": "Model A cfg", "links": [{"relation": "configuration_of", "target_id": "m"}]},
        {"id": "e1", "kind": "evaluation", "links": [{"relation": "system", "target_id": "c"}]},
        {"id": "e2", "kind": "evaluation", "links": [{"relation": "system", "target_id": "elsewhere"}]},
        {"id": "r1", "kind": "result", "links": [{"relation": "evaluation", "target_id": "e1"}],
         "attributes": {"extraction_id": "v1", "metric": "source-defined-measure", "metric_direction": "unknown"}},
        {"id": "r2", "kind": "result", "links": [{"relation": "evaluation", "target_id": "e2"}],
         "attributes": {"extraction_id": "v2", "metric": "accuracy", "metric_direction": "higher"}},
    ], "metric_requests": [{"label": "EF"}]}
    return extraction, batch


def test_trace_counts_metric_and_system_per_heading():
    got = link_trace.trace(*docs())
    assert got["values"] == 3 and got["results"] == 2
    assert got["metrics"][("EF", "Table 1", "source-defined-measure", "unknown")] == 1
    assert got["metrics"][("Acc", "Table 2", "accuracy", "higher")] == 1
    assert got["systems"][("Model A", "Model A cfg", "m")] == 1
    assert got["systems"][("Model A", "elsewhere", None)] == 1
    assert got["unwritten"] == {"n": 1}


def test_main_prints_each_view(tmp_path, capsys):
    extraction, batch = docs()
    (tmp_path / "e.json").write_text(json.dumps(extraction))
    (tmp_path / "r.json").write_text(json.dumps(batch))
    assert link_trace.main([str(tmp_path / "e.json"), str(tmp_path / "r.json"), "--show", "5"]) == 0
    out = capsys.readouterr().out
    assert "TRACE r: 3 values, 2 results" in out and "-- systems" in out and '"label": "EF"' in out

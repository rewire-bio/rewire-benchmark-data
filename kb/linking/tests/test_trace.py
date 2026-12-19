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


class Writer:
    @staticmethod
    def numeric(printed):
        return (printed if printed.replace(".", "").isdigit() else None, False)

    @staticmethod
    def spread_of(value):
        return ("standard_deviation", "value") if value.get("spread") else None

    @staticmethod
    def heading_of(value, caption, paper):
        return {"id": "|".join(value["labels"]) + caption, "paper": paper, "labels": value["labels"], "caption": caption}

    @staticmethod
    def defining_text(heading, sentences):
        return [s for s in sentences if heading["labels"][-1] in s]


class Vocab:
    @staticmethod
    def metric(value, caption=""):
        return ("accuracy", "label", "Acc") if "Acc" in value["labels"] else (None, "", "")


def test_unnamed_headings_are_the_ones_the_writer_sends():
    extraction = {"records": [
        {"kind": "table", "value": "4.1", "labels": ["A", "EF"], "caption": "Enrichment"},
        {"kind": "table", "value": "4.3", "labels": ["A", "EF"], "caption": "Enrichment"},
        {"kind": "table", "value": "0.9", "labels": ["A", "Acc"]},
        {"kind": "table", "value": "0.1", "labels": ["A", "sd"], "spread": True},
        {"kind": "table", "value": "n/a", "labels": ["A", "odd"]},
        {"kind": "text", "value": "x", "labels": [], "context": "The enrichment factor (EF) is high."},
    ]}
    got = link_trace.unnamed(extraction, Writer, Vocab, "p")
    assert [(h["labels"], h["caption"], h["context"]) for h in got] == [(["A", "EF"], "Enrichment", ["The enrichment factor (EF) is high."])]

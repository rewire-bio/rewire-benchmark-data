import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import adapt_pipeline
import outside_score as score
import scoring
from outside_sets import enzyme, gwas, metalead


def write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def jsonl(rows) -> str:
    return "".join(json.dumps(r) + "\n" for r in rows)


@pytest.fixture
def keys(tmp_path, monkeypatch):
    m, e, g = tmp_path / "metalead", tmp_path / "enzyme", tmp_path / "gwas"
    tdms = [
        {"Result": 91.2, "Metric": "F1", "Test-Dataset": "CoNLL 2003 (CoNLL03)", "Notes": "Table 2 - row a"},
        {"Result": 0.5, "Metric": "Accuracy", "Test-Dataset": "English test", "Notes": ""},
        {"Result": 77.0, "Metric": "Unknown metric", "Test-Dataset": "SQuAD", "Notes": None},
    ]
    write(
        m / "dataset/annotations/metalead_annotations.json",
        json.dumps({"p1.pdf": {"TDMs": tdms}, "p2.pdf": {"TDMs": tdms[:1]}}),
    )
    write(m / "split.json", json.dumps({"dev": ["p1.pdf"], "test": ["p2.pdf"]}))
    row = {
        "substrate": "Octanoyl-CoA (C8:0)",
        "km": "0.25",
        "kcat": "0.003333",
        "km_kcat": "NA",
        "commentary[mutant]": "R31I/T32G",
    }
    write(
        e / "gold-dev/e1.jsonl",
        jsonl([{"fields": row}, {"fields": {"substrate": "ATP", "km": "1.5", "commentary[mutant]": "WT"}}]),
    )
    write(e / "gold/e2.jsonl", jsonl([{"fields": {"substrate": "ATP", "km_kcat": "450"}}]))
    write(e / "split.json", json.dumps({"dev": ["e1", "e0"], "test": ["e2"]}))
    assoc = [
        {
            "snp_allele": [{"rs_id": "rs123456"}],
            "pvalue_mantissa": 4,
            "pvalue_exponent": -22,
            "beta": "0.0919 unit increase",
        },
        {"snp_allele": [{"rs_id": "rs777777"}], "pvalue_mantissa": 1, "pvalue_exponent": -8, "or_value": "1.25"},
        {"snp_allele": [{"rs_id": "chr1:5"}], "pvalue_mantissa": 2, "pvalue_exponent": -9},
        {"snp_allele": [], "pvalue_mantissa": 2, "pvalue_exponent": -9, "beta": "increase"},
    ]
    write(g / "gold/g1.json", json.dumps(assoc))
    write(g / "gold/g2.json", json.dumps(assoc[:1]))
    write(g / "papers/g1/article.xml", "<p>rs123456 and RS777777</p>")
    write(g / "split.json", json.dumps({"dev": ["g1"], "test": ["g2"]}))
    conf = write(
        tmp_path / "bench.json", json.dumps({"metalead": str(m), "enzyme": str(e), "gwas": str(g), "other": "x"})
    )
    monkeypatch.setenv("OUTSIDE_BENCH", str(conf))
    return tmp_path


def test_metalead_matchers():
    assert metalead.number("1,234.5 (best)") == 1234.5 and metalead.number("n/a") is None
    assert metalead.same(0.912, 91.2) and metalead.same(91.2, 0.912) and not metalead.same(None, 1)
    assert metalead.named("metric", "F1", "F-score") and not metalead.named("metric", "Unknown metric", "F1")
    assert metalead.named("dataset", "CoNLL 2003 (CoNLL03)", "conll-03 test") and not metalead.named(
        "dataset", "SQuAD", "CoNLL"
    )
    assert not metalead.named("dataset", "English test", "anything")
    assert metalead.table_no("Tab. 3") == "3" and metalead.table_no(None) is None
    assert metalead.cells({"fields": {"value": "3.5"}}) == [("value", 3.5)]


def test_enzyme_matchers():
    assert enzyme.number("0.20±0.01") == 0.2 and enzyme.number("1.5 \u00d7 10^\u22123") == 0.0015
    assert enzyme.number(None) is None
    assert enzyme.number("high") is None
    assert (
        enzyme.same(0.2, 0.003333) and enzyme.same(250, 0.25) and not enzyme.same(7, 0.25) and not enzyme.same(None, 1)
    )
    assert enzyme.named("constant", "km", "K_{M} (mM)") and not enzyme.named("constant", "km", "k_{cat}/K_{M}")
    assert enzyme.named("constant", "km_kcat", "catalytic efficiency") and enzyme.named(
        "constant", "kcat", "k_{cat} (s-1)"
    )
    assert (
        enzyme.named("variant", "WT", "")
        and enzyme.named("variant", "R31I/T32G", "r31i t32g")
        and not enzyme.named("variant", "R31I", "wt")
    )
    assert enzyme.named("substrate", "Octanoyl-CoA (C8:0)", "octanoyl-coa") and not enzyme.named(
        "substrate", "ATP", "GTP"
    )
    assert enzyme.table_no("Table 4") == "4" and enzyme.table_no("") is None
    assert enzyme.cells({"fields": {"value": "2"}}) == [("value", 2.0)]
    assert enzyme.cells({"fields": {"km": "1", "kcat": "", "km_kcat": "3"}}) == [("km", 1.0), ("km_kcat", 3.0)]


def test_gwas_matchers():
    assert gwas.same("rs1", "rs1") and not gwas.same(None, None)
    assert gwas.table_no("Table 1") == "1" and gwas.table_no(None) is None
    assert gwas.named("p_value", (4, -22), "3.7 \u00d7 10^{\u201322}") and gwas.named("p_value", (4, -22), "4.4E-22")
    assert gwas.named("p_value", (1, -8), "9.6e-9") and gwas.named("p_value", (3, -5), "p = 0.00003")
    assert gwas.named("p_value", (2, -9), "23 x 10-10") and not gwas.named("p_value", (4, -22), "0.5")
    assert (
        gwas.named("effect", None, "")
        and gwas.named("effect", 0.0919, "beta 0.09")
        and gwas.named("effect", 1.25, "OR 0.80")
    )
    assert not gwas.named("effect", 1.25, "n = 12, 0, 3.77") and not gwas.named("effect", 0.0919, "0.9")
    rows = [
        {
            "fields": {"value": "0.09", "metric": "beta ; rs123456"},
            "raw": "3.7e-22",
            "context": "Table 1",
            "stage": "written",
        },
        {"fields": {"value": "5"}, "raw": "rs123456 rs777777"},
        {"fields": {"value": "5"}, "raw": "no variant"},
        {"fields": {"rsid": "rs777777", "p_value": "1e-8"}},
    ]
    out = gwas.prepare(rows)
    assert [r["fields"]["rsid"] for r in out] == ["rs777777", "rs123456"] and "0.09" in out[1]["labels"]
    assert gwas.cells(out[1]) == [("rsid", "rs123456")] and gwas.cells({"fields": {"rsid": "chr1:5"}}) == [
        ("rsid", "chr1:5")
    ]
    assert gwas.cells({"fields": {}}) == []


def test_keys_and_splits(keys):
    assert metalead.papers(keys / "metalead", "all") == ["p1", "p2"] and metalead.papers(keys / "metalead", "dev") == [
        "p1"
    ]
    assert [g["table"] for g in metalead.gold(keys / "metalead", "p1")] == ["2", None, None]
    assert [(g["field"], g["number"]) for g in enzyme.gold(keys / "enzyme", "e1")] == [
        ("km", 0.25),
        ("kcat", 0.003333),
        ("km", 1.5),
    ]
    assert len(enzyme.gold(keys / "enzyme", "e2")) == 1 and enzyme.gold(keys / "enzyme", "none") == []
    assert enzyme.papers(keys / "enzyme", "test") == ["e2"] and gwas.papers(keys / "gwas", "dev") == ["g1"]
    g1 = gwas.gold(keys / "gwas", "g1")
    assert (
        [g["in_files"] for g in g1] == [True, True, False, False]
        and g1[3]["number"] is None
        and g1[1]["names"]["effect"] == 1.25
    )
    assert g1[3]["names"]["effect"] is None and gwas.gold(keys / "gwas", "g2")[0]["in_files"] is False


def test_score_paper_steps():
    targets = [
        {"field": "value", "number": 91.2, "names": {"metric": "F1", "dataset": "SQuAD"}, "table": "2"},
        {"field": "value", "number": 50.0, "names": {"metric": "Accuracy", "dataset": "SQuAD"}, "table": None},
        {"field": "value", "number": 3.0, "names": {"metric": "F1", "dataset": "SQuAD"}, "table": None},
    ]
    rows = [
        {"fields": {"value": "91.2"}, "stage": "extracted", "fate": "not_a_result", "context": "Table 9"},
        {
            "fields": {"value": "91.2", "metric": "F1", "test_dataset": "squad"},
            "labels": "dev",
            "context": "Table 2",
            "fate": "written",
        },
        {"fields": {"value": "50.0", "method": "accuracy on SQuAD"}, "kind": "text"},
        {"fields": {"value": "none"}},
    ]
    c, detail = scoring.score_paper(metalead, targets, rows)
    assert (c["extracted"], c["recorded"], c["metric"], c["dataset"], c["all"]) == (2, 2, 2, 2, 2)
    assert (c["written"], c["written_matched"], c["written_cited"], c["written_cited_matched"], c["values"]) == (
        2,
        2,
        1,
        1,
        4,
    )
    assert detail[2][1] == {"extracted": False, "recorded": False, "metric": False, "dataset": False, "all": False}
    c, detail = scoring.score_paper(metalead, targets[:1], rows[:1])
    assert (c["extracted"], c["recorded"], c["all"], detail[0][1]["fate"]) == (1, 0, 0, "not_a_result")
    key = [
        {"field": "km", "number": 0.25, "names": {"constant": "km", "substrate": "ATP", "variant": "WT"}, "table": None}
    ]
    c, _ = scoring.score_paper(
        enzyme, key, [{"fields": {"kcat": "0.25", "substrate": "ATP"}}, {"fields": {"km": "250", "substrate": "ATP"}}]
    )
    assert (c["extracted"], c["constant"], c["all"]) == (1, 1, 1)


def test_score_command(keys, capsys):
    pred = keys / "pred"
    write(
        pred / "metalead/p1.jsonl",
        jsonl(
            [
                {"fields": {"value": "91.2", "metric": "F1", "test_dataset": "conll03"}, "context": "Table 2"},
                {"fields": {"value": "0.5", "metric": "acc", "test_dataset": "x"}, "stage": "extracted"},
            ]
        ),
    )
    write(
        pred / "enzyme/enzyme_e1-abc.jsonl",
        jsonl(
            [
                {"fields": {"km": "0.25 mM", "substrate": "octanoyl-CoA", "commentary_mutant": "R31I/T32G"}},
                {"fields": {"km": "1.5", "substrate": "GTP"}},
            ]
        ),
    )
    write(pred / "gwas/g1.jsonl", jsonl([{"fields": {"rsid": "rs123456", "p_value": "4e-22", "beta": "0.09"}}]) + "\n")
    score.main(["--pred", str(pred), "--detail"])
    out = capsys.readouterr().out
    assert "| all | 1 of 3 | 0.333 | 0.333 |" in out and "tables the key cites: 1 of 1" in out
    assert (
        "enzyme dev: 1 papers scored, 1 without predictions ['e0']" in out
        and "| variant | 2 of 3 |" in out
        and "substrate not named: 1.5" in out
    )
    assert "Only the 2 targets printed in the files" in out and "not extracted: rsid rs777777" in out
    assert "effect not named" not in out
    assert not (keys / "test-runs.jsonl").exists()
    score.main(["--pred", str(pred), "--sets", "metalead,gwas", "--split", "test", "--label", "check"])
    out = capsys.readouterr().out
    assert "metalead test: 0 papers scored, 1 without predictions" in out and "| all | 0 of 0 | n/a | 0.000 |" in out
    log = json.loads((keys / "test-runs.jsonl").read_text())
    assert log["label"] == "check" and [r["set"] for r in log["results"]] == ["metalead", "gwas"]
    with pytest.raises(SystemExit):
        score.main(["--pred", str(pred), "--split", "test", "--detail"])


def test_score_skips_a_paper_with_no_key(keys, capsys):
    write(keys / "pred/enzyme/e0.jsonl", jsonl([{"fields": {"km": "1"}}]))
    score.main(["--pred", str(keys / "pred"), "--sets", "enzyme"])
    assert "enzyme dev: 0 papers scored, 1 without predictions" in capsys.readouterr().out


def envelope(status, payload):
    return json.dumps({"status": status, "payload": payload})


def test_adapt_pipeline(tmp_path, capsys):
    root = tmp_path / "root"
    values = [
        {
            "pred_id": "a",
            "value": "91.2",
            "kind": "table",
            "labels": ["F1"],
            "metric": "F1",
            "dataset": None,
            "context": "Table 2",
            "caption": "c",
        },
        {"pred_id": "b", "value": "7", "kind": "text", "labels": []},
        {"pred_id": "c", "value": "8", "kind": "table"},
    ]
    write(root / "derived/extract/v1/metalead_p1-aaaa.json", envelope("ok", {"records": values}))
    write(root / "derived/extract/v0/metalead_p1-bbbb.json", envelope("failed", {}))
    write(root / "derived/extract/v1/metalead_p2-aaaa.json", envelope("failed", {}))
    records = [
        {
            "id": "r1",
            "attributes": {
                "metric": "f1",
                "metric_qualifier": "micro",
                "locator": {"row_labels": ["BERT"], "column_labels": ["F1"]},
            },
        },
        {"id": "e1", "name": "Data of Table 2", "links": [{"target_id": "d1"}, {"target_id": "missing"}]},
        {"id": "d1", "name": "CoNLL 2003"},
        {"id": "r2", "attributes": {}},
    ]
    fates = [
        {"pred_id": "a", "fate": "written", "result": "r1", "evaluation": "e1", "metric_label": "F1"},
        {"pred_id": "b", "fate": "not_a_result"},
        {"pred_id": "c", "fate": "written", "result": "r2"},
    ]
    write(root / "derived/records/v1/metalead_p1-aaaa.json", envelope("ok", {"records": records, "fates": fates}))
    adapt_pipeline.main(["metalead", str(root), str(tmp_path / "pred")])
    assert "1 papers written" in capsys.readouterr().out
    rows = [json.loads(line) for line in (tmp_path / "pred/metalead/p1.jsonl").read_text().splitlines()]
    assert [r["stage"] for r in rows] == ["written", "extracted", "written"] and rows[1]["fate"] == "not_a_result"
    assert rows[0]["fields"]["metric"] == "f1 ; micro ; F1" and "CoNLL 2003" in rows[0]["fields"]["test_dataset"]
    assert rows[0]["raw"] == "F1 ; F1 ; " and rows[2]["fields"]["metric"] == ""
    assert adapt_pipeline.rows(str(root), "metalead", "p2") is None


def test_gwas_p_value_printed_as_zero_is_skipped():
    assert gwas.pvalues("0.000 and 0.002") == [(2.0, -3)]


def test_strict_outside_matchers():
    # Enzyme WT target rejects explicit mutation strings.
    assert enzyme.named("variant", "WT", "wild-type") is True
    assert enzyme.named("variant", "WT", "D154N") is False
    # Enzyme unit-aware matching enforces extracted unit fields when recognized.
    assert enzyme.unit_factor("km", "nM") == 1e-6
    assert enzyme.unit_factor("km", "µM") == 1e-3
    assert enzyme.unit_factor("km", "mM") == 1.0
    assert enzyme.unit_factor("km", "M") == 1e3
    assert enzyme.unit_factor("kcat", "min-1") == 1.0 / 60.0
    assert enzyme.unit_factor("kcat", "s-1") == 1.0
    assert enzyme.unit_factor("km", "unknown") is None
    assert enzyme.unit_factor("km_kcat", "1/(mM s)") is None
    assert enzyme.match("km", 250.0, 0.25, {"fields": {"unit_km": "uM"}}) is True
    assert enzyme.match("km", 250.0, 0.25, {"fields": {"unit_km": "mM"}}) is False
    assert enzyme.match("km", 250.0, 0.25, {"fields": {}}) is True
    # MetaLead rejects bare single letters, non-4 BLEU, missing acc, and short-dataset substrings.
    assert metalead.named("Metric", "unused", "x") is False
    assert metalead.metric_named("Custom-Metric", "custom metric") is True
    assert metalead.metric_named("Precision", "p = 0.01") is False
    assert metalead.metric_named("Recall", "r = 0.8") is False
    assert metalead.metric_named("F1", "f = 3") is False
    assert metalead.metric_named("BLEU-4", "BLEU-2") is False
    assert metalead.metric_named("Sent-Accuracy", "sentence length") is False
    assert metalead.metric_named("Sent-Accuracy", "sentence accuracy") is True
    assert metalead.dataset_named("MR", "amr corpus") is False
    assert metalead.dataset_named("MR", "MR test") is True
    assert metalead.dataset_named("news", "newstest") is False
    assert metalead.dataset_named("wiki", "wikitext") is False
    assert metalead.dataset_named("squad2", "squad2.0") is True
    # GWAS 0- and 1-decimal effect sizes match properly; effect_size slot checked directly.
    assert gwas.effect_matches(2.0, "OR = 2") is True
    assert gwas.effect_matches(2.0, "OR = 0.5") is True
    assert gwas.effect_matches(1.5, "OR = 1.5") is True
    assert gwas.effect_matches(1.05, "OR = 1.1") is True
    assert gwas.effect_matches(1.05, "OR = 0.9") is False
    assert gwas.effect_matches(1.5, "OR = 0") is False
    assert gwas.effect_matches(1.5, "OR = 3.2") is False
    assert gwas.effect_matches(2.0, "beta = 1.0") is False
    assert gwas.effect_matches(0.5, "OR = 2") is False
    g_target = {"field": "rsid", "number": "rs1", "names": {"effect": 1.5}}
    assert (
        scoring.named(
            gwas, {"fields": {"rsid": "rs1", "effect_size": "1.5"}, "labels": "9.9"}, "rsid", "effect", g_target
        )
        is True
    )
    assert (
        scoring.named(
            gwas, {"fields": {"rsid": "rs1", "effect_size": "9.9"}, "labels": "1.5"}, "rsid", "effect", g_target
        )
        is False
    )

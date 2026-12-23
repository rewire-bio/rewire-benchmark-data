import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(HERE), str(HERE.parent / "gold")]
import eval as writer_eval  # noqa: E402
import records  # noqa: E402


def cell(cid, address, value, metric, system, category="result"):
    return {"cell_id": cid, "item": "a.xml#t1", "kind": "markup_table", "address": address, "printed_value": value,
            "locator": {"kind": "markup_table", "file": "a.xml", "table_id": "t1"}, "marker": None, "category": category,
            "semantic": {"is_result": True, "metric_printed": metric, "metric_concept": None, "system_printed": system},
            "group_id": None, "unresolved": False, "row_labels": [system], "column_headers": [metric], "stored": None}


def pred(pid, address, value, row, col):
    return {"pred_id": pid, "kind": "table", "file": "a.xml", "table_ref": "a.xml#t1", "address": address, "value": value,
            "labels": [row, col], "row_labels": [row], "column_labels": [col], "context": None, "figure_id": None,
            "panel": None, "metric": None, "system": None}


GOLD = [cell("c1", "r1c1", "0.91", "AUROC", "Net"), cell("c2", "r1c2", "0.02", "SD", "Net"),
        cell("c3", "r2c1", "0.80", "AUROC", "BLAST"), cell("c4", "r2c3", "7", "Vendi", "BLAST"),
        cell("c6", "r2c4", "3", "Hits in 2019", "BLAST"),
        cell("c5", "r3c1", "12", "n", "Net", category="count-or-descriptive")]
PREDS = [pred("p1", "r1c1", "0.91", "Net", "AUROC"), pred("p2", "r1c2", "0.02", "Net", "SD"),
         pred("p3", "r2c1", "0.80", "Baseline BLAST", "AUROC"), pred("p4", "r2c3", "7", "Baseline BLAST", "Vendi"),
         pred("p5", "r2c4", "3", "Baseline BLAST", "2019")]


class Catalogue:
    pass


def build(paper, preds, source_id, doi):
    doc = {"work_id": f"doi:{doi}", "extractor_version": "t", "records": preds}
    return records.build(doc, source_id, "", Catalogue(), lambda q, c: {}, records.Vocab())


def test_names_of_one_system():
    assert writer_eval.same("Tool scores", "tool score") and writer_eval.same("Model-A", "model a") and not writer_eval.same("", "") and not writer_eval.same("A", "B")
    assert writer_eval.within("Baseline BLAST", "BLAST") and not writer_eval.within("BLASTN", "BLAST")
    assert not writer_eval.within("x", "")


def test_writer_is_scored_on_gold_result_cells(tmp_path, capsys, monkeypatch):
    gold = tmp_path / "gold" / "p1"
    gold.mkdir(parents=True)
    (gold / "gold.jsonl").write_text("".join(json.dumps(c) + "\n" for c in GOLD))
    (gold / "items.json").write_text(json.dumps({"a.xml#t1": {"kind": "markup_table", "status": "transcribed"}}))
    (gold / "metadata.json").write_text(json.dumps({"source_id": "src-x", "doi": "10.1/x"}))
    (tmp_path / "gold" / "p2").mkdir()
    (tmp_path / "gold" / "p2" / "gold.jsonl").write_text("")
    preds = tmp_path / "preds"
    preds.mkdir()
    (preds / "p1.jsonl").write_text("".join(json.dumps(p) + "\n" for p in PREDS))
    out = writer_eval.run(tmp_path / "gold", preds, records.Vocab(), build)
    total = out["total"]
    assert total["gold_results"] == 5 and total["extracted"] == 5
    assert total["written"] == 0.8  # two AUROC results, the SD attached to one, and Vendi as source-defined
    assert total["written_specific"] == 0.4 and total["source_defined"] == 1 and total["source_defined_named"] == 1.0
    assert total["metric_agreement"] == 1.0 and total["system_agreement"] == 0.3333 and total["system_named"] == 1.0
    assert list(out["papers"]) == ["p1"] and out["macro_written"] == 0.8
    monkeypatch.setattr(records, "catalogue_and_matcher", lambda: (Catalogue(), lambda q, c: {}))
    assert writer_eval.main(["--gold", str(tmp_path / "gold"), "--preds", str(preds), "--out", str(tmp_path / "o.json")]) == 0
    assert json.loads(capsys.readouterr().out)["written"] == 0.8 and (tmp_path / "o.json").is_file()
    import systems
    monkeypatch.setattr(systems, "judge", lambda candidates, title, session: {c["name"]: "model" for c in candidates[:2]})
    assert writer_eval.main(["--gold", str(tmp_path / "gold"), "--preds", str(preds), "--cache", str(tmp_path / "c")]) == 0
    judged = json.loads(capsys.readouterr().out)
    assert judged["system_created"] == 2 and judged["created_are_systems"] in (0.5, 1.0)


def test_repository_values_are_scored_against_the_gold(tmp_path, capsys):
    def stored(pid, value, row, col, file="repository-0/results.csv"):
        return {**pred(pid, "B2", value, row, col), "file": file}
    gold = [cell("c1", "r1c1", "0.91", "AUROC", "Net"), cell("c2", "r2c1", "0.80", "AUROC", "BLAST"),
            cell("c3", "r3c1", "12", "n", "Net"), cell("c4", "r4c1", "0.55", "AUROC", "Other")]
    preds = [stored("q1", "0.9127", "Net", "AUROC"), stored("q2", "0.8011", "Tool", "F1"), stored("q3", "0.8049", "X", "F1"),
             stored("q4", "0.5512", "Other", "AUROC", file="article.xml"), stored("q5", "n/a", "Net", "AUROC")]
    got = writer_eval.repository(gold, preds, records.Vocab())
    assert got == {"repository_values": 3, "gold_decimal": 3, "covered": 2, "paired": 1, "system_agree": 1,
                   "metric_judged": 1, "metric_agree": 1}
    folder = tmp_path / "gold" / "p1"
    folder.mkdir(parents=True)
    (folder / "gold.jsonl").write_text("".join(json.dumps(c) + "\n" for c in gold))
    (tmp_path / "p1.jsonl").write_text("".join(json.dumps(p) + "\n" for p in preds))
    assert writer_eval.main(["--gold", str(tmp_path / "gold"), "--preds", str(tmp_path), "--repository"]) == 0
    assert json.loads(capsys.readouterr().out)["paired"] == 1


def test_score_paper_lists_the_cells_the_writer_got_wrong():
    items = {"a.xml#t1": {"kind": "markup_table", "status": "transcribed"}}
    built = build("p1", PREDS, "src-x", "10.1/x")
    misses = []
    vocab = records.Vocab()
    wrong = [{**c, "semantic": {**c["semantic"], "metric_concept": "recall"}} if c["cell_id"] == "c1" else c for c in GOLD]
    writer_eval.score_paper(wrong, items, PREDS, built, vocab, misses=misses)
    assert {(m["cell"], m["what"], m["written"]) for m in misses} == {
        ("c1", "metric", "auroc"), ("c3", "system", "Baseline BLAST"), ("c4", "system", "Baseline BLAST")}
    assert misses[0]["labels"] == ["Net", "AUROC"]
    old_name = [{**c, "semantic": {**c["semantic"], "metric_concept": "auc-roc"}} if c["cell_id"] == "c1" else c for c in GOLD]
    assert writer_eval.score_paper(old_name, items, PREDS, built, vocab)["metric_agree"] == writer_eval.score_paper(
        GOLD, items, PREDS, built, vocab)["metric_agree"]
    assert writer_eval.score_paper(GOLD, items, PREDS, built, vocab) == writer_eval.score_paper(GOLD, items, PREDS, built, vocab, misses=[])


def test_a_value_read_from_another_table_is_paired_last_and_an_unread_cell_is_only_counted():
    items = {"a.xml#t1": {"kind": "markup_table", "status": "transcribed"}}
    elsewhere = [{**PREDS[0], "table_ref": "a.xml#t9"}]
    assert writer_eval.pairs(GOLD[:2], items, elsewhere, 0.5) == {"c1": "p1"}
    built = build("p1", elsewhere, "src-x", "10.1/x")
    n = writer_eval.score_paper(GOLD[:2], items, elsewhere, built, records.Vocab())
    assert (n["gold_results"], n["extracted"]) == (2, 1)

import importlib.util
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
spec = importlib.util.spec_from_file_location("intake_run", HERE / "run.py")
run = importlib.util.module_from_spec(spec)
spec.loader.exec_module(run)


class Store:
    records = {"src-a": {"name": "Paper A"}}


class Catalogue:
    store = Store()


def work(work_id, source_ids=("src-a",), role="article-pdf"):
    return {"work_id": work_id, "kind": "paper",
            "files": [{"role": role, "sha256": "ab" * 32, "media_type": "application/pdf", "source_ids": list(source_ids)}]}


def value(pid):
    return {"pred_id": pid, "kind": "table", "file": "article-pdf-0.pdf", "table_ref": None, "address": None,
            "value": "0.9", "labels": ["Net", "AUROC"], "context": "Table 1", "figure_id": None, "panel": None,
            "metric": None, "system": "Net"}


def setup(tmp_path, monkeypatch, works, cached=False):
    (tmp_path / "works.jsonl").write_text("".join(json.dumps(w) + "\n" for w in works))
    monkeypatch.setattr(run.records, "catalogue_and_matcher", lambda name="ranked": (Catalogue(), lambda q, c: {}))
    monkeypatch.setattr(run.extractor, "version", lambda: "v1")
    monkeypatch.setattr(run.systems, "judge", lambda candidates, title, session: {})
    monkeypatch.setattr(run.extractor.sources, "release_object", lambda sha: b"%PDF" if cached else None)
    monkeypatch.setattr(run.extractor.sources, "build_folder", lambda folder, paper, read: folder.mkdir(parents=True))
    return ["--works", str(tmp_path / "works.jsonl"), "--out", str(tmp_path / "out")]


def test_stored_extraction_becomes_a_batch_folder(tmp_path, monkeypatch, capsys):
    args = setup(tmp_path, monkeypatch, [work("doi:10.1/a"), work("doi:10.1/b", source_ids=())], cached=True)
    ext = tmp_path / "ext"
    ext.mkdir()
    doc = {"work_id": "doi:10.1/a", "extractor_version": "v1", "cost_usd": 0.4, "records": [value("p1")]}
    (ext / "doi_10.1_a.json").write_text(json.dumps(doc))
    assert run.main(args + ["--extractions", str(ext)]) == 0
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert summary["written"] == 1 and summary["stored_extraction"] == 1 and summary["no_source"] == 1
    assert summary["spent_usd"] == 0.0
    folder = tmp_path / "out/doi_10.1_a"
    receipt = json.loads((folder / "receipt.json").read_text())
    assert receipt["cost_usd"] == 0.4 and receipt["counts"]["written"] == 1
    assert len((folder / "batch.jsonl").read_text().splitlines()) == 5
    assert json.loads((folder / "entity-requests.json").read_text())[0]["name"] == "Net"
    assert (tmp_path / "out/.work/doi_10.1_a").is_dir()


def test_fresh_extraction_missing_files_and_the_cap(tmp_path, monkeypatch, capsys):
    works = [work("doi:10.1/a"), work("doi:10.1/b"), work("doi:10.1/c"), work("doi:10.1/d")]
    args = setup(tmp_path, monkeypatch, works)

    class Session:
        spent = 1.234

        def __init__(self, cache, cap, fallback=None):
            self.cap = cap

    def extract(w, workdir, session, get=None):
        if w["work_id"].endswith("/a"):
            return {"work_id": w["work_id"], "extractor_version": "v1", "cost_usd": 1.2, "records": [value("p1")]}
        if w["work_id"].endswith("/b"):
            return None
        raise run.extractor.llm.BudgetExceeded("cap reached")

    monkeypatch.setattr(run.extractor.llm, "Session", Session)
    monkeypatch.setattr(run.extractor, "extract", extract)
    assert run.main(args + ["--cap-usd", "2"]) == 0
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert summary == {"extractor_version": "v1", "written": 1, "stored_extraction": 0, "extracted": 1, "no_source": 0,
                       "files_missing": 1, "stopped_at_cap": 1, "spent_usd": 1.23}
    assert not (tmp_path / "out/doi_10.1_d").exists()


def test_paper_source_prefers_the_article():
    w = {"files": [{"role": "supplement", "source_ids": ["s"]}, {"role": "article-pdf", "source_ids": ["b", "a"]}]}
    assert run.paper_source(w) == "a"
    assert run.paper_source({"files": [{"role": "supplement", "source_ids": ["s"]}]}) is None


def test_cap_reached_while_judging_systems_stops_the_run(tmp_path, monkeypatch, capsys):
    args = setup(tmp_path, monkeypatch, [work("doi:10.1/a")], cached=True)
    ext = tmp_path / "ext"
    ext.mkdir()
    doc = {"work_id": "doi:10.1/a", "extractor_version": "v1", "cost_usd": 0.4, "records": [value("p1")]}
    (ext / "doi_10.1_a.json").write_text(json.dumps(doc))

    def over(candidates, title, session):
        raise run.extractor.llm.BudgetExceeded("the cap is spent")

    monkeypatch.setattr(run.systems, "judge", over)
    assert run.main(args + ["--extractions", str(ext)]) == 0
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert summary["stopped_at_cap"] == 1 and summary["written"] == 0

import hashlib
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run  # noqa: E402

XML = b"""<article><body><p>Model A reached an AUROC of 0.91.</p>
<table-wrap id="t1"><label>Table 1</label><table><thead><tr><th>Model</th><th>AUROC</th></tr></thead>
<tbody><tr><td>A</td><td>0.91</td></tr><tr><td>B</td><td>0.80</td></tr></tbody></table></table-wrap></body></article>"""
SHA = hashlib.sha256(XML).hexdigest()


class Session:
    answers_cost = 0.0

    def __init__(self):
        self.calls = {"cached": 0, "paid": 0, "failed": 0}

    def ask(self, model, system, content, schema, repeat, effort="high", max_tokens=0):
        self.calls["paid"] += 1
        self.answers_cost += 0.01
        if "columns" in schema["properties"]:
            return {"data": {"columns": [{"column": "1", "role": "result", "metric": "AUROC", "unit": ""}]}}
        return {"data": None}


def work(files):
    return {"work_id": "doi:10.1/x", "kind": "paper", "files": files}


def f(role, media="application/xml", sha=SHA):
    return {"role": role, "media_type": media, "sha256": sha, "source_ids": ["s1"]}


def test_version_is_stable_and_names_the_output():
    assert run.version() == run.version() and len(run.version()) == 12
    assert run.slug("doi:10.1038/s41467-025-64972-0") == "doi_10.1038_s41467-025-64972-0"


def test_paper_files_takes_articles_and_supplements_only():
    files = run.paper_files(work([f("landing-page", "text/html", "l"), f("article-xml"), f("supplement", "application/zip", "z"),
                                  f("article-pdf", "application/pdf", "p")]))
    assert [(x["path"], x["role"]) for x in files] == [
        ("article-pdf-0.pdf", "main article"), ("article-xml-1.xml", "main article"), ("supplement-2/", "supplement")]
    assert files[2]["unpacked_from_zip"] is True


def test_pending_skips_done_papers_and_papers_without_full_text():
    works = [work([f("article-xml")]), {"work_id": "doi:10.1/b", "kind": "paper", "files": [f("metadata")]},
             {"work_id": "doi:10.1/a", "kind": "paper", "files": [f("article-pdf")]},
             {"work_id": "github:o/r", "kind": "repository", "files": [f("article-xml")]}]
    assert [w["work_id"] for w in run.pending(works, set())] == ["doi:10.1/a", "doi:10.1/x"]
    assert [w["work_id"] for w in run.pending(works, {"doi_10.1_a"})] == ["doi:10.1/x"]
    assert [w["work_id"] for w in run.pending(works, set(), ["doi:10.1/a"])] == ["doi:10.1/a"]


def test_extract_reads_a_paper_end_to_end(tmp_path):
    session = Session()
    doc = run.extract(work([f("article-xml")]), tmp_path, session, read_object=lambda sha: XML if sha == SHA else None)
    assert doc["work_id"] == "doi:10.1/x" and doc["extractor_version"] == run.version() and doc["sources"] == [SHA]
    assert doc["model_calls"]["paid"] == session.calls["paid"] >= 2 and doc["cost_usd"] > 0
    values = sorted(r["value"] for r in doc["records"] if r["pred_id"].startswith("column-roles:"))
    assert values == ["0.80", "0.91"]
    assert run.extract(work([f("article-xml", sha="missing")]), tmp_path, session, read_object=lambda sha: None) is None


def test_manifests_writes_one_file_per_paper(tmp_path):
    works = tmp_path / "works.jsonl"
    works.write_text(json.dumps(work([f("article-xml")])) + "\n"
                     + json.dumps({"work_id": "repo:x", "kind": "repository", "files": []}) + "\n")
    assert run.main(["--works", str(works), "--manifests", str(tmp_path / "m")]) == 0
    written = sorted(p.relative_to(tmp_path / "m").as_posix() for p in (tmp_path / "m").rglob("*.json"))
    assert written == ["doi_10.1_x/manifest.json"]
    assert json.loads((tmp_path / "m" / written[0]).read_text())["work_id"] == "doi:10.1/x"

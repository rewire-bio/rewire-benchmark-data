import hashlib
import io
import json

import pytest
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import run  # noqa: E402

XML = b"""<article><body><p>Model A reached an AUROC of 0.91.</p>
<table-wrap id="t1"><label>Table 1</label><table><thead><tr><th>Model</th><th>AUROC</th></tr></thead>
<tbody><tr><td>A</td><td>0.91</td></tr><tr><td>B</td><td>0.80</td></tr></tbody></table></table-wrap></body></article>"""
SHA = hashlib.sha256(XML).hexdigest()


class Session:
    answers_cost = 0.0
    columns = ("1",)

    def __init__(self):
        self.calls = {"cached": 0, "paid": 0, "failed": 0}

    def ask(self, model, system, content, schema, repeat, effort="high", max_tokens=0):
        self.calls["paid"] += 1
        self.answers_cost += 0.01
        if "columns" in schema["properties"]:
            return {"data": {"columns": [{"column": c, "role": "result", "metric": "AUROC", "unit": ""} for c in self.columns]}}
        return {"data": None}


def work(files):
    return {"work_id": "doi:10.1/x", "kind": "paper", "files": files}


def f(role, media="application/xml", sha=SHA):
    return {"role": role, "media_type": media, "sha256": sha, "source_ids": ["s1"]}


def test_version_is_stable_and_names_the_output():
    assert run.version() == run.version() and len(run.version()) == 12
    assert run.slug("doi:10.1038/s41467-025-64972-0") == "doi_10.1038_s41467-025-64972-0"


def test_paper_files_reads_one_form_of_the_article_and_every_supplement():
    files = run.paper_files(work([f("landing-page", "text/html", "l"), f("article-xml"), f("supplement", "application/zip", "z"),
                                  f("article-pdf", "application/pdf", "p")]))
    assert [(x["path"], x["role"]) for x in files] == [
        ("article-pdf-0.pdf", "article figures"), ("article-xml-1.xml", "main article"), ("supplement-2/", "supplement")]
    assert files[2]["unpacked_from_zip"] is True
    # files the archive took out of that zip (section 4.6 of the specification) change nothing here
    member = {**f("supplement", "text/csv", "a"), "unpacked_from": {"sha256": "z", "member": "t.csv"}}
    again = run.paper_files(work([f("landing-page", "text/html", "l"), f("article-xml"), member,
                                  f("supplement", "application/zip", "z"), f("article-pdf", "application/pdf", "p")]))
    assert again == files
    # once the zip is withdrawn (section 4.8) its members are the supplements that are read
    alone = run.paper_files(work([f("article-xml"), member]))
    assert [(x["path"], x["role"]) for x in alone] == [("article-xml-0.xml", "main article"), ("supplement-1/t.csv", "supplement")]
    # they keep the folder the zip had and their paths in it, so names still say what a file is
    deep = {**f("supplement", "application/pdf", "b"), "unpacked_from": {"sha256": "z", "member": "figures/Figure4.pdf"}}
    out = {**f("supplement", "text/csv", "c"), "unpacked_from": {"sha256": "z", "member": "../x.csv"}}
    gone = run.paper_files(work([f("landing-page", "text/html", "l"), f("article-xml"), member, deep, out,
                                 f("article-pdf", "application/pdf", "p")]))
    assert [x["path"] for x in gone] == ["article-pdf-0.pdf", "article-xml-1.xml", "supplement-2.csv",
                                         "supplement-3/figures/Figure4.pdf", "supplement-3/t.csv"]
    assert run.earlier_paths(work([f("article-xml"), member]))[member["sha256"]] == "supplement-1.csv"


def test_article_forms_prefers_markup_unless_it_is_too_small_to_be_the_article():
    xml, small = {**f("article-xml", sha="x"), "bytes": 90_000}, {**f("article-xml", sha="s"), "bytes": 9_000}
    html = {**f("article-html", "text/html", "h"), "bytes": 50_000}
    pdf, pdf2 = f("article-pdf", "application/pdf", "p"), f("article-pdf", "application/pdf", "q")
    assert run.article_forms([pdf, small, xml, html]) == [xml]
    assert run.article_forms([pdf, small, html]) == [html]
    assert run.article_forms([pdf, pdf2, small]) == [pdf, pdf2]
    assert run.article_forms([small]) == [small]


def test_untyped_supplement_takes_its_type_from_the_origin_name():
    untyped = {**f("supplement", "application/octet-stream", "o"), "origin": "https://x.org/esm/art%3A10/MOESM6_ESM.xlsx?download=1"}
    assert run.extension(untyped) == "xlsx"
    assert run.extension({**untyped, "origin": "https://x.org/a/macro.XLSM"}) == "xlsx"
    assert run.extension({**untyped, "origin": "https://x.org/a/notes.docx"}) == "bin"
    assert run.extension(f("supplement", "application/octet-stream", "o")) == "bin"
    assert run.extension(f("supplement", "text/csv; charset=utf-8")) == "csv"


def test_data_files_are_read_and_untyped_files_are_typed_from_their_bytes():
    files = run.paper_files(work([f("article-xml"), f("other", "binary/octet-stream", "d"), f("metadata", "application/json", "m")]))
    assert [x["path"] for x in files] == ["article-xml-0.xml", "other-1.bin"]
    def zipped(name):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as z:
            z.writestr(name, "x")
        return buf.getvalue()
    assert run.sniffed(b"%PDF-1.7 ...") == "pdf" and run.sniffed(zipped("xl/workbook.xml")) == "xlsx"
    assert run.sniffed(zipped("data/xl/workbook.xml")) == "zip" and run.sniffed(b"plain") is None
    assert run.sniffed(b"PK not a zip") is None
    assert run.placed(files[1], "zip") == {**files[1], "path": "other-1/", "unpacked_from_zip": True}
    # a workbook recorded as a zip is placed as a workbook, a real archive stays a folder
    packed = run.placed(files[1], "zip")
    assert run.typed(packed, lambda sha: zipped("xl/workbook.xml")) == {**files[1], "path": "other-1.xlsx"}
    assert run.typed(packed, lambda sha: zipped("data/a.csv")) == packed
    assert run.typed(files[1], lambda sha: b"%PDF-1.7")["path"] == "other-1.pdf"
    assert run.typed(files[0], lambda sha: pytest.fail("a typed file is not read")) == files[0]


def test_a_pdf_beside_markup_is_read_for_tables_the_markup_holds_as_pictures():
    files = run.paper_files(work([f("article-xml", sha="x"), f("article-pdf", "application/pdf", "p")]))
    assert [x["role"] for x in files] == ["article figures", "main article"]
    pictured = b"<article><table-wrap id='t1'><label>Table 1</label><graphic href='t1.tif'/></table-wrap></article>"
    cells = b"<table-wrap><table><tr><td>1</td></tr></table><table-wrap-foot><p>n</p></table-wrap-foot></table-wrap>"
    assert run.pictured_tables(pictured) == ["Table 1"] and not run.pictured_tables(cells) and not run.pictured_tables(b"<p/>")
    read = run.with_table_pages(files, lambda sha: pictured + cells)
    assert [x["role"] for x in read] == ["article figures and tables", "main article"]
    assert read[0]["tables"] == ["Table 1"] and "tables" not in read[1]  # the pictured table alone is read from the PDF
    numbered = b"<table-wrap><label>1</label><graphic/></table-wrap><table-wrap><label>S2.</label><graphic/></table-wrap>"
    assert run.pictured_tables(numbered) == ["Table 1", "Table S2."]
    unnamed = b"<table-wrap><label><bold>Scores</bold> by model</label><graphic/></table-wrap><table-wrap><graphic/></table-wrap>"
    assert run.pictured_tables(unnamed) == ["Scores by model", ""]
    whole = run.with_table_pages(files, lambda sha: unnamed)  # no telling which page table it is: all are read
    assert whole[0]["role"] == "article figures and tables" and "tables" not in whole[0]
    assert run.with_table_pages(files, lambda sha: cells) == files
    assert run.with_table_pages(files[1:], lambda sha: pytest.fail("no PDF is kept")) == files[1:]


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
    assert doc["files"] == [{"sha256": SHA, "path": "article-xml-0.xml"}]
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


def test_paper_files_carry_the_path_each_file_had_before():
    files = run.paper_files(work([f("article-xml"), f("article-html", "text/html", "h"), f("supplement", "text/csv", "c")]))
    assert [(x["path"], x["earlier_path"]) for x in files] == [
        ("article-xml-0.xml", "article-xml-1.xml"), ("supplement-1.csv", "supplement-2.csv")]


def test_command_extracts_pending_papers_and_stops_at_the_cap(tmp_path, monkeypatch, capsys):
    works = tmp_path / "works.jsonl"
    missing = {"work_id": "doi:10.1/a", "kind": "paper", "files": [f("article-xml", sha="missing")]}
    works.write_text(json.dumps(work([f("article-xml")])) + "\n" + json.dumps(missing) + "\n")
    session = Session()
    session.spent = 0.0
    monkeypatch.setattr(run.llm, "Session", lambda cache, cap, fallback=None: session)
    monkeypatch.setattr(run.sources, "release_object", lambda sha: XML if sha == SHA else None)
    monkeypatch.setattr(run.extract, "__defaults__", (run.sources.release_object, None))
    assert run.main(["--works", str(works), "--out", str(tmp_path / "out"), "--list-sources", str(tmp_path / "ids")]) == 0
    assert (tmp_path / "ids").read_text() == "s1\n"
    assert run.main(["--works", str(works), "--out", str(tmp_path / "out")]) == 0
    doc = json.loads((tmp_path / "out" / run.version() / "doi_10.1_x.json").read_text())
    assert len(doc["records"]) >= 2
    summary = json.loads(capsys.readouterr().out.splitlines()[-1])
    assert summary["extracted"] == 1 and summary["files_missing"] == 1 and summary["stopped_at_cap"] == 0

    def over(*a, **k):
        raise run.llm.BudgetExceeded("cap reached")
    session.ask = over
    done = tmp_path / "done"
    done.write_text("doi_10.1_a\n")
    (tmp_path / "out" / run.version() / "doi_10.1_x.json").unlink()
    assert run.main(["--works", str(works), "--out", str(tmp_path / "out"), "--done", str(done)]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["stopped_at_cap"] == 1
    assert run.main(["--version"]) == 0


def test_untyped_file_is_typed_from_its_bytes_when_the_paper_is_read(tmp_path):
    untyped = f("supplement", "application/octet-stream", hashlib.sha256(b"%PDF-1.4").hexdigest())
    seen = {}

    def build(folder, paper, read):
        seen["paths"] = [x["path"] for x in paper["files"]]
        raise RuntimeError("stop after the folder is laid out")
    real, run.sources.build_folder = run.sources.build_folder, build
    try:
        run.extract(work([f("article-xml"), untyped]), tmp_path, Session(), read_object=lambda sha: XML if sha == SHA else b"%PDF-1.4")
    except RuntimeError:
        pass
    finally:
        run.sources.build_folder = real
    assert seen["paths"] == ["article-xml-0.xml", "supplement-1.pdf"]


def test_result_files_of_the_papers_own_repository_are_extracted_with_their_origin(tmp_path):
    api, raw = "https://api.github.com/repos/lab/tool", "https://raw.githubusercontent.com/lab/tool/abc"
    tree = {"tree": [{"path": "results/scores.csv", "type": "blob", "size": 30}]}
    pages = {f"{api}/commits/HEAD": json.dumps({"sha": "abc"}).encode(),
             f"{api}/git/trees/abc?recursive=1": json.dumps(tree).encode(),
             f"{raw}/results/scores.csv": b"Model,AUROC\nA,0.93\nB,0.81\n"}
    paper = {**work([f("article-xml")]), "code_repositories": [
        {"url": "https://github.com/lab/tool", "relation": "own"}, {"url": "https://github.com/other/lib", "relation": "mentioned"},
        {"url": "https://github.com/lab/gone", "relation": "own"}]}
    session = Session()
    session.columns = ("1", "B")  # the markup table's second column, and column B of the repository's sheet
    doc = run.extract(paper, tmp_path, session, read_object=lambda sha: XML if sha == SHA else None, get=pages.get)
    gone, tool = "https://github.com/lab/gone", "https://github.com/lab/tool"
    assert doc["repositories"] == [{"url": gone, "repository": gone, "commit": None, "files": 0},
                                   {"url": tool, "repository": tool, "commit": "abc", "files": 1, "truncated": False}]
    assert run.repositories_read(doc, paper) and not run.repositories_read(doc, {**paper, "code_repositories": []})
    assert not run.repositories_read({}, paper) and run.repositories_read({}, work([]))
    pinned = {**paper, "code_repositories": [{"url": tool, "relation": "own", "commit": "abc"}]}
    only_raw = {k: v for k, v in pages.items() if "commits/HEAD" not in k}
    again = run.extract(pinned, tmp_path / "c", session, read_object=lambda sha: XML if sha == SHA else None, get=only_raw.get)
    assert again["repositories"][0]["commit"] == "abc" and again["repositories"][0]["files"] == 1
    assert doc["sources"] == [SHA]
    [from_repo] = [x for x in doc["files"] if "origin" in x]
    assert from_repo["path"] == "repository-1/results/scores.csv" and from_repo["origin"] == f"{raw}/results/scores.csv"
    values = sorted(r["value"] for r in doc["records"] if r["file"].startswith("repository-1/"))
    assert values == ["0.81", "0.93"]
    without = run.extract(paper, tmp_path / "b", Session(), read_object=lambda sha: XML if sha == SHA else None)
    assert without["repositories"] == [] and all("origin" not in x for x in without["files"])


def test_repository_paths_that_leave_the_folder_are_dropped(monkeypatch):
    monkeypatch.setattr(run.repo, "plan", lambda url, get, commit=None: {"repository": url, "commit": "c", "paths": [], "truncated": False})
    monkeypatch.setattr(run.repo, "files", lambda planned, get: [{"path": "../x.csv", "origin": "o", "bytes": b"a,b\n"},
                                                                 {"path": "ok.csv", "origin": "o", "bytes": b"a,b\n"}])
    entries, read, blobs = run.repository_files({"code_repositories": [{"url": "https://github.com/a/b", "relation": "own"}]}, None)
    assert [e["path"] for e in entries] == ["repository-0/ok.csv"] and len(blobs) == 1 and read[0]["files"] == 2


def test_github_get_asks_only_github(monkeypatch):
    asked = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b"ok"

    def urlopen(request, timeout):
        asked.append((request.full_url, request.get_header("Authorization")))
        if "fail" in request.full_url:
            raise run.repo.urllib.error.URLError("down")
        if "gone" in request.full_url or "limited" in request.full_url:
            code = 404 if "gone" in request.full_url else 403
            raise run.repo.urllib.error.HTTPError(request.full_url, code, "no", {}, None)
        return Response()
    monkeypatch.setattr(run.repo.urllib.request, "urlopen", urlopen)
    monkeypatch.setenv("GITHUB_TOKEN", "t")
    assert run.repo.github_get("https://example.org/x") is None and asked == []
    assert run.repo.github_get("https://api.github.com/repos/a/b") == b"ok"
    assert run.repo.github_get("https://raw.githubusercontent.com/a/b/c/f.csv") == b"ok"
    assert run.repo.github_get("https://api.github.com/repos/a/gone") is None
    for url in ("https://api.github.com/fail", "https://api.github.com/limited"):
        with pytest.raises(run.repo.Unavailable):
            run.repo.github_get(url)
    assert [a[1] for a in asked] == ["Bearer t", None, "Bearer t", "Bearer t", "Bearer t"]

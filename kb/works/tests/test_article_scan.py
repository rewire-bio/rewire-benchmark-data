"""article_scan.py: consent pages, thin markup and article PDFs filed as `other`."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import article_scan  # noqa: E402

ARTICLE = "<html><body><script>var cookie = 1;</script><p>" + "result " * 1600 + "doi 10.1/good</p></body></html>"
CONSENT = "<html><body><p>" + "We use cookies. Accept all or manage preferences with our partners. " * 150 + "</p></body></html>"
THIN_XML = "<article><body><p>" + "word " * 40 + "</p></body></article>"
GOOD_XML = "<article><body><p>" + "word " * 1600 + "</p></body></article>"
TITLE = "A long title of seven words here"


def row(work_id, name, role, media="text/html"):
    return {"work_id": work_id, "name": name, "path": f"archive/{work_id[4:].replace('/', '_')}/{name}", "role": role,
            "media_type": media, "sha256": "ab" * 32, "bytes": 10, "origin": "https://x.org/" + name}  # fmt: skip


@pytest.fixture
def archive(tmp_path):
    works = [{"work_id": f"doi:10.1/{n}", "kind": "paper", "title": TITLE} for n in ("good", "wall", "stub", "twice")]
    works += [{"work_id": "url:x.org/page", "kind": "page", "title": None}, {"work_id": "pmc:PMC1", "kind": "paper", "title": "Short"}]
    files = [
        row("doi:10.1/good", "article.html", "article-html"),
        row("doi:10.1/wall", "article.html", "article-html"),
        row("doi:10.1/wall", "article.xml", "article-xml", "application/xml"),
        row("doi:10.1/wall", "article.pdf", "article-pdf", "application/pdf"),
        row("doi:10.1/stub", "article.xml", "article-xml", "application/xml"),
        row("doi:10.1/twice", "article.xml", "article-xml", "application/xml"),
        row("doi:10.1/twice", "other/abc.pdf", "other", "application/octet-stream"),
        row("doi:10.1/twice", "other/poster.pdf", "other", "application/pdf"),
        row("doi:10.1/twice", "other/table.csv", "other", "text/csv"),
        row("doi:10.1/twice", "other/gone.pdf", "other", "application/pdf"),
        row("pmc:PMC1", "other/short.pdf", "other", "application/pdf"),
        {**row("doi:10.1/good", "page.html", "article-html"), "work_id": "url:x.org/page"},
    ]
    content = {"good/article.html": ARTICLE, "wall/article.html": CONSENT, "wall/article.xml": THIN_XML, "stub/article.xml": THIN_XML,
               "twice/article.xml": GOOD_XML, "twice/other/abc.pdf": "pdf: " + TITLE.upper(), "twice/other/poster.pdf": "pdf: a poster",
               "PMC1/other/short.pdf": "pdf: Short"}  # fmt: skip
    for name, text in content.items():
        path = tmp_path / "archive" / ("10.1_" + name if not name.startswith("PMC1") else name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (tmp_path / "index").mkdir()
    (tmp_path / "index/works.jsonl").write_text("".join(json.dumps(w) + "\n" for w in works))
    (tmp_path / "index/files.jsonl").write_text("".join(json.dumps(f) + "\n" for f in files) + "\n")
    return tmp_path


def pdf_text(raw):
    return raw.decode()


def test_the_three_faults_are_found_and_sound_files_pass(archive):
    report = article_scan.scan(archive / "index", archive, pdf_text)
    found = {(r["work_id"], r["name"]): r["verdict"] for r in report["faults"]}
    assert found == {
        ("doi:10.1/wall", "article.html"): "consent-page",
        ("doi:10.1/wall", "article.xml"): "thin",
        ("doi:10.1/stub", "article.xml"): "thin",
        # the article's own PDF under `other`, known by the title on its first pages
        ("doi:10.1/twice", "other/abc.pdf"): "article-as-other",
    }
    assert report["files_read"] == 8 and report["not_read"] == 1
    # every markup file of the paper fails and it holds a PDF: a reader that prefers markup gets nothing
    assert report["read_the_pdf"] == ["doi:10.1/wall"]
    wall = next(r for r in report["faults"] if r["verdict"] == "consent-page")
    assert wall["consent_per_thousand"] >= article_scan.CONSENT_PER_THOUSAND and wall["origin"] == "https://x.org/article.html"


def test_a_consent_page_that_names_the_paper_still_fails_and_a_banner_on_an_article_passes():
    # the consent page of doi:10.1038/s41467-024-48018-5 names the DOI in its address
    assert article_scan.check_html((CONSENT + "<p>doi 10.1/wall</p>").encode())[0] == "consent-page"
    banner = "<p>We use cookies. Accept all.</p><p>" + "result " * 2000 + "informed consent was given</p>"
    assert article_scan.check_html(banner.encode())[0] == "ok"
    assert article_scan.check_html(b"<p>10.1/wall but short</p>")[0] == "thin"
    # a short title is no proof, and a work filed without a DOI is known by its title alone
    assert not article_scan.names_the_work({"work_id": "pmc:PMC1", "title": "Short"}, "Short")
    assert article_scan.names_the_work({"work_id": "pmc:PMC1", "title": TITLE}, "a LONG title, of seven words here.")


def test_the_command_lists_keys_and_faults(archive, capsys, monkeypatch):
    assert article_scan.main(["--index", str(archive / "index"), "--keys"]) == 0
    keys = capsys.readouterr().out.split()
    assert len(keys) == 9 and "archive/10.1_twice/other/table.csv" not in keys and "archive/10.1_wall/article.pdf" not in keys
    monkeypatch.setattr(article_scan.scan, "__defaults__", (pdf_text,))
    assert article_scan.main(["--index", str(archive / "index"), "--archive", str(archive)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split("\t")[:4] == ["thin", "doi:10.1/stub", "article-xml", "article.xml"]
    assert "read-the-pdf\tdoi:10.1/wall" in lines
    assert json.loads(lines[-1]) == {"article-as-other": 1, "consent-page": 1, "files_read": 8, "not_read": 1, "read-the-pdf": 1, "thin": 2}
    with pytest.raises(SystemExit):
        article_scan.main(["--index", str(archive / "index")])


def test_a_preprint_held_as_the_article_is_listed_where_a_paper_holds_several_article_pdfs(tmp_path):
    works = [{"work_id": "doi:10.1038/j1", "kind": "paper", "title": TITLE}, {"work_id": "doi:10.1101/2024.01.01.1", "kind": "paper", "title": TITLE}]
    files = [row("doi:10.1038/j1", "article.pdf", "article-pdf", "application/pdf"),
             row("doi:10.1038/j1", "article-2.pdf", "article-pdf", "application/pdf"),
             row("doi:10.1101/2024.01.01.1", "article.pdf", "article-pdf", "application/pdf")]  # fmt: skip
    for f, text in zip(files, ("Nature Thing https://doi.org/10.1038/j1.", "bioRxiv preprint doi: https://doi.org/10.1101/2024.05.10.592927; this version", "")):
        path = tmp_path / f["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    (tmp_path / "index").mkdir()
    (tmp_path / "index/works.jsonl").write_text("".join(json.dumps(w) + "\n" for w in works))
    (tmp_path / "index/files.jsonl").write_text("".join(json.dumps(f) + "\n" for f in files))
    # a single article PDF is not read; of the two, the one that prints a preprint's DOI is listed with it
    report = article_scan.scan(tmp_path / "index", tmp_path, pdf_text)
    assert report["files_read"] == 2
    assert [(r["verdict"], r["name"], r["doi_seen"]) for r in report["faults"]] == [("preprint-as-article", "article-2.pdf", "10.1101/2024.05.10.592927")]
    # a preprint's own DOI, with or without a version, is not a second paper
    own = article_scan.preprint_doi
    assert own("doi 10.1101/2024.01.01.1v2 and 10.1101/2024.01.01.1", "doi:10.1101/2024.01.01.1") is None
    assert own("see 10.1038/other and 10.48550/arXiv.2401.00001.", "doi:10.1038/j1") == "10.48550/arxiv.2401.00001"

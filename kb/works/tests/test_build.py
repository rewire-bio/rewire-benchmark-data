import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import build  # noqa: E402


def src(sid, **attrs):
    return {"id": sid, "kind": "source", "name": f"title {sid}", "status": "discovered", "attributes": attrs}


def obj(sha, origin, media, sources, mirrors=(), licence="CC BY 4.0"):
    return {"sha256": sha, "origin": origin, "media_type": media, "bytes": 10, "source_ids": list(sources),
            "store": "r2", "mirrors": list(mirrors), "observed_licence": licence, "archive_tier": "t0-public",
            "visibility": "public", "first_seen_at": "2026-12-01T00:00:00Z"}


def test_work_key_groups_versions_and_kinds():
    k = build.work_key
    assert k({"doi": "10.1101/2024.01.02.123456v2"}) == k({"url": "https://www.biorxiv.org/content/10.1101/2024.01.02.123456v1.full.pdf"})
    assert k({"doi": "https://doi.org/10.1038/S41586-026-1"}) == ("paper", "doi:10.1038/s41586-026-1")
    assert k({"doi": "10.48550/arXiv.2401.01234"}) == k({"url": "https://arxiv.org/abs/2401.01234v3"}) == ("paper", "arxiv:2401.01234")
    assert k({"url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC123/"}) == ("paper", "pmc:PMC123")
    assert k({"url": "https://github.com/Org/Repo/blob/main/x.py"}) == k({"url": "https://raw.githubusercontent.com/org/repo/abc/y"})
    assert k({"url": "https://huggingface.co/datasets/a/B/tree/main"}) == ("repository", "huggingface:datasets/a/b")
    assert k({"url": "https://Example.org/board/"}) == ("other", "url:example.org/board")


def test_file_roles():
    role = lambda origin, media: build.file_role({"origin": origin, "media_type": media}, "paper")
    assert role("https://www.ebi.ac.uk/x/PMC1/fullTextXML", "application/xml") == "article-xml"
    assert role("https://eutils/efetch.fcgi?db=pubmed&id=1", "text/xml") == "abstract"
    assert role("https://www.nature.com/articles/s1.pdf?error=cookies_not_supported", "application/pdf") == "article-pdf"
    assert role("https://static-content.springer.com/esm/x_MOESM1_ESM.pdf", "application/pdf") == "supplement"
    assert role("https://arxiv.org/abs/2401.01234", "text/html") == "landing-page"
    assert role("https://arxiv.org/html/2401.01234v1", "text/html") == "article-html"
    assert role("https://www.biorxiv.org/content/10.1101/2024.01.02.123456v1", "text/html") == "landing-page"
    assert role("https://www.ebi.ac.uk/search?x", "application/json") == "metadata"
    assert build.file_role({"origin": "https://github.com/a/b", "media_type": "text/html"}, "repository") == "file"


def test_build_lists_versions_files_and_flags():
    sources = [src("a-v1", doi="10.1101/2024.01.02.123456v1"), src("a-v2", doi="10.1101/2024.01.02.123456v2", artifact_sha256="s2"),
               src("b", url="https://arxiv.org/abs/2401.01234"), src("c", url="https://github.com/o/r")]
    objects = {o["sha256"]: o for o in [
        obj("s1", "https://www.biorxiv.org/content/10.1101/2024.01.02.123456v1.full.pdf", "application/pdf", ["a-v1"], ["github-release"]),
        obj("s2", "https://www.biorxiv.org/x.xml", "application/xml", [], licence=None),
        obj("s3", "https://arxiv.org/abs/2401.01234", "text/html", ["b"], ["github-release"])]}
    works = {w["work_id"]: w for w in build.build(sources, objects)}
    a = works["doi:10.1101/2024.01.02.123456"]
    assert [v["source_id"] for v in a["versions"]] == ["a-v1", "a-v2"] and all(v["stored"] for v in a["versions"])
    assert [(f["sha256"], f["role"], f["copies"]) for f in a["files"]] == [
        ("s1", "article-pdf", ["r2", "github-release"]), ("s2", "article-xml", ["r2"])]
    assert a["flags"] == ["licence-missing", "single-copy"]
    assert works["arxiv:2401.01234"]["flags"] == ["no-full-text", "landing-page-stored"]
    assert works["github:o/r"]["flags"] == ["source-record-without-file"] and works["github:o/r"]["kind"] == "repository"
    rep = build.report(list(works.values()), "x")
    assert rep["by_kind"]["paper"]["works"] == 2 and rep["paper_full_text"] == {"article-pdf+article-xml": 1, "none": 1}
    assert rep["papers_with_several_source_records"] == 1


def test_check_detects_a_stale_report(tmp_path, monkeypatch):
    (tmp_path / "data/entities").mkdir(parents=True)
    (tmp_path / "data/archive/objects").mkdir(parents=True)
    (tmp_path / build.SOURCES).write_text(json.dumps(src("c", url="https://github.com/o/r")) + "\n")
    (tmp_path / build.OBJECTS / "0.jsonl").write_text("")
    monkeypatch.setattr(sys, "argv", ["build.py", "--root", str(tmp_path), "--check"])
    assert build.main() == 1
    monkeypatch.setattr(sys, "argv", ["build.py", "--root", str(tmp_path)])
    assert build.main() == 0
    monkeypatch.setattr(sys, "argv", ["build.py", "--root", str(tmp_path), "--check"])
    assert build.main() == 0
    (tmp_path / build.SOURCES).write_text(json.dumps(src("d", url="https://github.com/o/z")) + "\n")
    assert build.main() == 1


def test_check_bytes_tells_articles_from_thin_files():
    import check_bytes
    body = "<p>" + "word " * 1600 + "</p>"
    assert check_bytes.check_xml(f"<article><front>x</front><body>{body}</body></article>".encode())[0] == "ok"
    assert check_bytes.check_xml(b"<article><front>" + b"abstract " * 2000 + b"</front></article>") == ("thin", 0)
    assert check_bytes.check_html(f"<html><script>{'x ' * 3000}</script><p>Sign in</p></html>".encode()) == ("thin", 2)
    assert check_bytes.check_html(f"<html>{body}</html>".encode())[0] == "ok"
    assert check_bytes.check_pdf(b"<html>cookies</html>") == ("not-a-pdf", 0)
    assert check_bytes.check_pdf(b"%PDF-1.4 broken") == ("unreadable", 0)
    works = [{"work_id": "doi:10.1/a", "kind": "paper", "files": [
        {"sha256": "x", "role": "article-xml", "origin": "o"}, {"sha256": "y", "role": "article-html", "origin": "o"},
        {"sha256": "z", "role": "supplement", "origin": "o"}]}]
    got = check_bytes.run(works, lambda f: b"<body>short</body>" if f["sha256"] == "x" else None)
    assert got["counts"] == {"article-html not-available": 1, "article-xml thin": 1}
    assert [p["sha256"] for p in got["problems"]] == ["x"]


def test_collect_pdfs_lists_xml_only_papers_and_stores_real_pdfs(tmp_path):
    import collect_pdfs
    assert collect_pdfs.pmcid_of("https://www.ebi.ac.uk/europepmc/webservices/rest/PMC12/fullTextXML") == "PMC12"
    assert collect_pdfs.pmcid_of("https://eutils.ncbi.nlm.nih.gov/entrez/eutils/efetch.fcgi?db=pmc&id=345&rettype=xml") == "PMC345"
    assert collect_pdfs.pmcid_of("https://www.biorxiv.org/content/x.xml") is None
    f = lambda role, origin: {"role": role, "origin": origin, "sha256": role + origin, "source_ids": ["s1"]}
    xml = f("article-xml", "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC12/fullTextXML")
    works = [{"work_id": "a", "kind": "paper", "files": [xml]},
             {"work_id": "b", "kind": "paper", "files": [xml, f("article-pdf", "https://x/y.pdf")]},
             {"work_id": "c", "kind": "paper", "files": [f("article-xml", "https://www.biorxiv.org/content/x.xml")]},
             {"work_id": "d", "kind": "repository", "files": [xml]}]
    papers = collect_pdfs.candidates(works)
    assert [(p["work_id"], p["pmcid"], p["source_id"]) for p in papers] == [("a", "PMC12", "s1")]
    listing = lambda *keys: "".join(f"<Key>{k}</Key>" for k in keys).encode()

    def fetch(url):
        if "prefix=PMC12." in url:  # two versions: the later one is taken
            return 200, "application/xml", listing("PMC12.1/PMC12.1.pdf", "PMC12.2/PMC12.2.pdf", "PMC12.2/s1.pdf")
        if "prefix=PMC99." in url:
            return 200, "application/xml", listing("PMC99.1/PMC99.1.pdf")
        if "prefix=" in url:
            return 200, "application/xml", listing()
        return (200, "application/pdf", b"%PDF-1.7 x") if "PMC12" in url else (200, "text/html", b"<html>")

    assert collect_pdfs.pdf_url("PMC12", fetch).endswith("/PMC12.2/PMC12.2.pdf")
    three = papers + [{**papers[0], "work_id": "e", "pmcid": "PMC99"}, {**papers[0], "work_id": "g", "pmcid": "PMC7"}]
    stored = []
    store = lambda path, paper, status, root: stored.append((path.name, paper["url"])) or True
    counts = collect_pdfs.collect(three, tmp_path / "out", fetch=fetch, store=store, delay=0)
    assert counts == {"papers": 3, "stored": 1, "not_in_bucket": 1, "not_a_pdf": 1, "adopt_failed": 0}
    assert stored == [("PMC12.pdf", collect_pdfs.BUCKET + "/PMC12.2/PMC12.2.pdf")]
    assert collect_pdfs.collect(papers, tmp_path / "out", fetch=fetch, store=lambda *a: False, delay=0)["adopt_failed"] == 1

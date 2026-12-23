import argparse
import hashlib
import io
import json
import sys
import tempfile
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kb.archive_agent import supplement_truth as st  # noqa: E402
from kb.tests.archive_fixtures import FakeWeb  # noqa: E402

OA = st.OA
JATS = b"""<?xml version='1.0'?>
<article xmlns:xlink="http://www.w3.org/1999/xlink"><front><article-meta>
<title-group><article-title>Gene models</article-title></title-group></article-meta></front>
<body><sec sec-type="data-availability"><title>Data availability</title>
<p>Code at <ext-link xlink:href="https://github.com/lab/tool">GitHub</ext-link>.</p></sec></body>
<back><supplementary-material xlink:href="media-1.xlsx"><label>Table S1</label>
<media xlink:href="media-1.xlsx"/></supplementary-material>
<supplementary-material><media xlink:href="media-2.pdf"/></supplementary-material></back></article>"""
XLSX = b"PK" + b"x" * 500
PDF2 = b"%PDF-1.4 supp two" + b"y" * 500


def sha(b):
    return hashlib.sha256(b).hexdigest()


def bundle(members: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in members.items():
            z.writestr(name, data)
        z.writestr("dir/", "")
    return buf.getvalue()


BUNDLE = bundle({"PMC1/media-1.xlsx": XLSX, "PMC1/PMC1_Fig1.jpg": b"img"})
IDCONV = "https://pmc.ncbi.nlm.nih.gov/tools/idconv/api/v1/articles/?format=json&ids="


def routes():
    return {
        IDCONV + "10.1234%2Fpaper": {"records": [{"doi": "10.1234/paper", "pmcid": "PMC1"}]},
        f"{OA}/?list-type=2&prefix=PMC1.": b"<Key>PMC1.1/PMC1.1.json</Key><Key>PMC1.2/PMC1.2.json</Key>",
        f"{OA}/PMC1.2/PMC1.2.json": {"xml_url": "s3://pmc-oa-opendata/PMC1.2/PMC1.2.xml",
                                     "media_urls": ["s3://pmc-oa-opendata/PMC1.2/media-1.xlsx?x=1",
                                                    "s3://pmc-oa-opendata/PMC1.2/media-2.pdf"],
                                     "license_code": "CC BY"},
        f"{OA}/PMC1.2/PMC1.2.xml": JATS,
        f"{OA}/PMC1.2/media-1.xlsx": (200, "application/vnd.ms-excel", XLSX),
        f"{OA}/PMC1.2/media-2.pdf": (200, "application/pdf", PDF2),
        "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC1/supplementaryFiles": (200, "application/zip", BUNDLE),
        "https://doi.org/10.1234/paper": (200, "text/html", b"""<html>
            <a href="https://static-content.springer.com/esm/x/MediaObjects/media-1.xlsx">S1</a>
            <h2>Data availability</h2><a href="https://zenodo.org/records/9">z</a></html>"""),
        "https://static-content.springer.com/esm/x/MediaObjects/media-1.xlsx": (200, "application/vnd.ms-excel", XLSX),
    }


class TestSources(unittest.TestCase):
    def test_ids_for(self):
        web = FakeWeb(routes())
        self.assertEqual(st.ids_for("doi:10.1234/paper", web.get_json),
                         {"doi": "10.1234/paper", "pmcid": "PMC1", "arxiv": None})
        self.assertEqual(st.ids_for("arxiv:2401.00001")["arxiv"], "2401.00001")

    def test_pmc_oa_and_bundle(self):
        web = FakeWeb(routes())
        oa = st.pmc_oa("PMC1", web.get)
        self.assertEqual([f["url"] for f in oa["files"]], [f"{OA}/PMC1.2/media-1.xlsx", f"{OA}/PMC1.2/media-2.pdf"])
        self.assertEqual(oa["licence"], "CC BY")
        self.assertEqual(st.pmc_oa("PMC9", web.get)["status"], "not in OA bucket")
        with tempfile.TemporaryDirectory() as tmp:
            b = st.europepmc_bundle("PMC1", web.get, Path(tmp))
            self.assertEqual(sorted(m["name"] for m in b["members"]), ["PMC1_Fig1.jpg", "media-1.xlsx"])
            self.assertEqual([p.name for p in Path(tmp).iterdir()], [sha(XLSX)])
        self.assertEqual(st.europepmc_bundle("PMC9", web.get)["status"], "none")

    def test_bad_xml(self):
        self.assertEqual(st.jats_supplements(b"<bad"), [])
        self.assertEqual(st.jats_data_links(b"<bad"), [])

    def test_preprint_pages(self):
        page = (200, "text/html", b'<a href="/content/biorxiv/early/2024/01/02/1.1/DC1/embed/media-1.xlsx">S1</a>')
        web = FakeWeb({"https://doi.org/10.1101/2024.01.02.000001": (200, "text/html", b"<html></html>"),
                       "https://www.biorxiv.org/content/10.1101/2024.01.02.000001.supplementary-material": page})
        pub = st.publisher_page("10.1101/2024.01.02.000001", web.get)
        self.assertEqual(pub["preprint_page"]["status"], "ok")
        self.assertEqual(len(pub["files"]), 1)
        st.PREPRINT_PAGES["doi:10.1101/x"] = {"base": "https://b/x", "files": [["https://b/m.pdf", 200, 5, "abc"]],
                                              "data": ["https://github.com/a"]}
        try:
            seen = st.rxiv_supplements("https://b/x", None, "10.1101/x")
        finally:
            st.PREPRINT_PAGES.clear()
        self.assertEqual(seen["files"][0]["sha256"], "abc")

    def test_fetch_file(self):
        web = FakeWeb({"https://a/f.xlsx": (200, "application/x", XLSX),
                       "https://a/page": (200, "text/html", b"<html><body>landing</body></html>"),
                       "https://a/blocked": (403, "text/html", b"denied")})
        with tempfile.TemporaryDirectory() as tmp:
            got = st.fetch_file("https://a/f.xlsx", Path(tmp), web.get)
            self.assertEqual((got["fetch"], got["sha256"]), ("ok", sha(XLSX)))
        self.assertEqual(st.fetch_file("https://a/page", None, web.get)["fetch"], "html page, not a file")
        self.assertEqual(st.fetch_file("https://a/blocked", None, web.get)["fetch"], "blocked")


class TestHarvest(unittest.TestCase):
    PAPER = {"work_id": "doi:10.1234/paper", "split": "dev", "title": "Gene models",
             "files": [{"role": "article-pdf", "sha256": "p"}, {"role": "supplement", "sha256": sha(XLSX)}]}

    def harvest(self, extra=None):
        web = FakeWeb(routes() | (extra or {}))
        objs = {sha(XLSX): {"origin": f"{OA}/PMC1.2/media-1.xlsx", "bytes": len(XLSX), "media_type": "x"}}
        return st.harvest_one(self.PAPER, objs, None, web.get, web.get_json)

    def test_merges_sources_and_marks_the_archive(self):
        row = self.harvest()
        self.assertEqual(sorted(s["name"] for s in row["supplements"]), ["media-1.xlsx", "media-2.pdf"])
        s1 = next(s for s in row["supplements"] if s["name"] == "media-1.xlsx")
        self.assertEqual(s1["archived"], "exact")
        self.assertEqual(sorted(s1["via"]), ["pmc-oa", "publisher"])
        self.assertEqual(row["missing"], ["media-2.pdf"])
        self.assertIn("https://zenodo.org/records/9", row["data_links"])

    def test_bundle_members_stand_in_without_the_oa_xml(self):
        row = self.harvest({f"{OA}/?list-type=2&prefix=PMC1.": b""})
        self.assertIn("europepmc-bundle", next(s for s in row["supplements"] if s["name"] == "media-1.xlsx")["via"])

    def test_arxiv_paper(self):
        web = FakeWeb({"https://arxiv.org/abs/2401.1": (200, "text/html", b'<a href="/src/2401.1/anc/d.csv">d</a>'),
                       "https://arxiv.org/src/2401.1/anc/d.csv": (200, "text/csv", b"a,b\n" * 50)})
        row = st.harvest_one({"work_id": "arxiv:2401.1", "split": "test", "title": "t", "files": []}, {}, None,
                             web.get, web.get_json)
        self.assertEqual(row["sources"]["arxiv"], "ok")
        self.assertEqual(row["supplements"][0]["fetch"], "ok")

    def test_bundle_matching_and_recheck(self):
        epmc = {"sha256": "z", "bytes": 10, "members": [{"name": "media-3.csv", "sha256": "m3"}]}
        sups = [{"name": "media-3.csv", "sha256": None}, {"name": "old.xlsx", "sha256": "q"}]
        archived = [{"sha256": "b", "origin": "https://www.ebi.ac.uk/x/PMC1/supplementaryFiles", "bytes": 10},
                    {"sha256": "o", "origin": "https://pub/old.xlsx", "bytes": 1}]
        st.match_archive(sups, archived, "PMC1", epmc)
        self.assertEqual([s["archived"] for s in sups], ["in archived Europe PMC bundle", "same name, other bytes"])
        row = {"ids": {"pmcid": "PMC1"}, "sources": {"europepmc-bundle": "http 500"}, "supplements": sups,
               "archive_supplements": archived, "missing": []}
        self.assertEqual(st.recheck_bundles([row], FakeWeb(routes()).get), 1)
        self.assertEqual(row["sources"]["europepmc-bundle"], "ok")
        self.assertEqual(st.recheck_bundles([row | {"sources": {"europepmc-bundle": "x"}}], FakeWeb({}).get), 0)

    def test_a_blocked_copy_gives_way_to_one_that_downloads(self):
        row = self.harvest({f"{OA}/PMC1.2/media-1.xlsx": (403, "text/html", b"denied")})
        s1 = next(s for s in row["supplements"] if s["name"] == "media-1.xlsx")
        self.assertEqual((s1["fetch"], sorted(s1["via"])), ("ok", ["pmc-oa", "publisher"]))
        self.assertEqual(st.jats_supplements(b""), [])

    def test_a_preprint_reports_its_supplement_page(self):
        doi = "10.1101/2024.01.02.000001"
        page = (200, "text/html", b'<a href="/content/biorxiv/early/2024/01/02/1.1/DC1/embed/media-1.xlsx">S1</a>')
        web = FakeWeb({f"https://doi.org/{doi}": (200, "text/html", b"<html></html>"),
                       f"https://www.biorxiv.org/content/{doi}.supplementary-material": page})
        row = st.harvest_one({"work_id": f"doi:{doi}", "split": "dev", "title": "t", "files": []}, {}, None,
                             web.get, web.get_json)
        self.assertEqual(row["sources"]["preprint-supplement-page"], "ok")

    def test_a_row_without_a_pmc_id_is_not_rechecked(self):
        row = {"ids": {"pmcid": None}, "sources": {}, "supplements": [], "archive_supplements": [], "missing": []}
        self.assertEqual(st.recheck_bundles([row], FakeWeb({}).get), 0)

    def test_fill_report_and_main(self):
        row = self.harvest()
        row["supplements"].append({"name": "gone.csv", "urls": ["https://a/gone.csv"], "sha256": "nope", "archived": None})
        row["missing"].append("gone.csv")
        with tempfile.TemporaryDirectory() as tmp:
            done = st.fill([row], Path(tmp), "2026-12-18", "t", FakeWeb(routes()).get)
            self.assertEqual(done[0]["uploaded"], 1)
            self.assertEqual(done[0]["failed"][0]["reason"], "fetch failed")
            self.assertEqual(st.fill([row], Path(tmp), "2026-12-18", "t", FakeWeb(routes()).get, limit=0), [])
            truth = Path(tmp, "truth.jsonl")
            truth.write_text(json.dumps(row) + "\n")
            with redirect_stdout(io.StringIO()) as out:
                st.main(["report", "--truth", str(truth)])
            self.assertIn("dev: 1 papers", out.getvalue())
            with mock.patch.object(st, "fill", return_value=[{"uploaded": 1, "failed": []}]), redirect_stdout(io.StringIO()):
                st.main(["fill", "--truth", str(truth), "--out", tmp])
            self.assertTrue(Path(tmp, "fill.jsonl").exists())
            self.assertEqual(st.load_reference(truth)["doi:10.1234/paper"]["title"], "Gene models")
            self.assertEqual(st.load_reference(Path(tmp, "none.jsonl")), {})

    def test_cmd_harvest_resumes(self):
        with tempfile.TemporaryDirectory() as tmp:
            papers = Path(tmp, "papers.jsonl")
            papers.write_text(json.dumps(self.PAPER) + "\n" + json.dumps(self.PAPER | {"work_id": "doi:10.1/b"}) + "\n")
            Path(tmp, "out").mkdir()
            Path(tmp, "out", "harvest.jsonl").write_text(json.dumps({"work_id": "doi:10.1/b"}) + "\n")
            pages = Path(tmp, "pages.jsonl")
            pages.write_text(json.dumps({"work_id": "doi:10.1101/z", "base": "b", "files": []}) + "\n")
            fake = {"work_id": "doi:10.1234/paper", "supplements": [], "archive_supplements": [], "missing": [],
                    "data_links": [], "sources": {}}
            with mock.patch.object(st, "harvest_one", return_value=fake) as h, \
                 mock.patch.object(st, "archive_objects", return_value={}), redirect_stdout(io.StringIO()):
                st.main(["harvest", "--papers", str(papers), "--out", str(Path(tmp, "out")),
                         "--preprint-pages", str(pages)])
            st.PREPRINT_PAGES.clear()
            self.assertEqual(h.call_count, 1)
            args = argparse.Namespace(papers=str(papers), only=["doi:10.1/none"], limit=1, out=str(Path(tmp, "o2")),
                                      preprint_pages=None)
            with mock.patch.object(st, "archive_objects", return_value={}):
                st.cmd_harvest(args)

    def test_archive_objects_reads_the_store(self):
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "0.jsonl").write_text(json.dumps({"sha256": "a", "origin": "o"}) + "\n")
            with mock.patch.object(st, "OBJECTS", Path(tmp)):
                self.assertEqual(st.archive_objects()["a"]["origin"], "o")


if __name__ == "__main__":
    unittest.main()

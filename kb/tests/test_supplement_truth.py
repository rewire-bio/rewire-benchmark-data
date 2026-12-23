import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kb.archive_agent import supplement_truth as st  # noqa: E402

JATS = b"""<?xml version='1.0'?><article xmlns:xlink="http://www.w3.org/1999/xlink"><body>
<sec><title>Methods</title><p>See <ext-link xlink:href="https://github.com/org/tool">code</ext-link>.</p></sec>
<sec sec-type="data-availability"><title>Data availability</title><p>Reads at
<ext-link xlink:href="https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE1">GEO</ext-link> and https://example.org/data.</p></sec>
</body><back><ref-list><ref><ext-link xlink:href="https://github.com/other/cited">x</ext-link></ref></ref-list>
<sec><title>Supplementary Material</title>
<supplementary-material id="s1"><label>Table S1</label><media xlink:href="table_s1.xlsx"/></supplementary-material>
<supplementary-material id="s2" xlink:href="notes.pdf"><caption><p>Notes</p></caption></supplementary-material>
</sec></back></article>"""


def zip_of(files: dict) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for name, data in files.items():
            z.writestr(name, data)
    return buf.getvalue()


class FakeGet:
    def __init__(self, pages: dict):
        self.pages = pages
        self.calls = []

    def __call__(self, url, **kw):
        self.calls.append(url)
        for prefix, (status, ctype, body) in self.pages.items():
            if url.startswith(prefix):
                return status, ctype, body, url
        return 404, None, b"", url


class TestParsing(unittest.TestCase):
    def test_jats_supplements_and_data_links(self):
        self.assertEqual(st.jats_supplements(JATS), [("table_s1.xlsx", "Table S1"), ("notes.pdf", "Notes")])
        links = st.jats_data_links(JATS)
        self.assertIn("https://github.com/org/tool", links)  # a data host outside the references
        self.assertIn("https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE1", links)
        self.assertIn("https://example.org/data", links)  # any link in an availability statement
        self.assertNotIn("https://github.com/other/cited", links)
        self.assertEqual(st.jats_supplements(b"not xml"), [])
        self.assertEqual(st.jats_data_links(b""), [])

    def test_page_links(self):
        page = ('<a href="https://static-content.springer.com/esm/art%3A10.1038%2Fx/MediaObjects/41467_MOESM1_ESM.pdf">S1</a>'
                '<a href="/content/biorxiv/early/2025/06/18/2025.06.14.659707/DC1/embed/media-1.pdf?download=true">m</a>'
                '<a href="https://ars.els-cdn.com/content/image/1-s2.0-S1-gr1.jpg">fig</a>'
                '<h2>Data availability</h2><p>At <a href="https://zenodo.org/records/1">Zenodo</a> and '
                '<a href="https://www.nature.com/articles/y">paper</a></p>')
        files, data = st.page_links(page, "https://www.biorxiv.org/content/10.1101/x")
        self.assertEqual(len(files), 2)
        self.assertTrue(files[1].startswith("https://www.biorxiv.org/content/biorxiv/early/"))
        self.assertEqual(data, ["https://zenodo.org/records/1"])

    def test_status_and_names(self):
        self.assertEqual(st.page_status(200, b"<html>ok</html>"), "ok")
        self.assertEqual(st.page_status(200, b"<div class='g-recaptcha'>"), "blocked")
        self.assertEqual(st.page_status(403, b""), "blocked")
        self.assertEqual(st.page_status(None, b""), "no answer")
        self.assertEqual(st.norm_name("https://x.org/a/Table%20S1.XLSX?download=1"), "table s1.xlsx")
        self.assertTrue(st.FIGURE.search("41467_2020_20573_Fig5_HTML.jpg"))
        self.assertFalse(st.FIGURE.search("41467_2020_20573_MOESM1_ESM.pdf"))


class TestHarvest(unittest.TestCase):
    def test_pmc_paper_against_archived_bundle(self):
        s1, notes = b"PK-table-s1-bytes", b"%PDF-1.4 notes"
        bundle = zip_of({"table_s1.xlsx": s1, "notes.pdf": notes, "x_Fig1_HTML.jpg": b"img"})
        meta = {"xml_url": "s3://pmc-oa-opendata/PMC1.2/PMC1.2.xml?md5=a",
                "media_urls": ["s3://pmc-oa-opendata/PMC1.2/table_s1.xlsx?md5=b",
                               "s3://pmc-oa-opendata/PMC1.2/notes.pdf?md5=c"]}
        get = FakeGet({
            f"{st.OA}/?list-type": (200, "application/xml", b"<Key>PMC1.1/PMC1.1.json</Key><Key>PMC1.2/PMC1.2.json</Key>"),
            f"{st.OA}/PMC1.2/PMC1.2.json": (200, "application/json", json.dumps(meta).encode()),
            f"{st.OA}/PMC1.2/PMC1.2.xml": (200, "application/xml", JATS),
            f"{st.OA}/PMC1.2/table_s1.xlsx": (200, "application/octet-stream", s1),
            f"{st.OA}/PMC1.2/notes.pdf": (200, "application/pdf", notes),
            "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC1/supplementaryFiles": (200, "application/zip", bundle),
            "https://doi.org/10.1/x": (403, None, b""),
        })
        get_json = lambda url, **kw: {"records": [{"doi": "10.1/x", "pmcid": "PMC1"}]}
        objs = {"aa": {"sha256": "aa", "bytes": len(bundle), "media_type": "application/zip",
                       "origin": "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC1/supplementaryFiles"}}
        paper = {"work_id": "pmc:PMC1", "split": "dev", "title": "T", "files": [{"role": "supplement", "sha256": "aa"}]}
        with tempfile.TemporaryDirectory() as d:
            row = st.harvest_one(paper, objs, Path(d), get=get, get_json=get_json)
            self.assertTrue((Path(d) / st.sha256(s1)).exists())
        self.assertEqual(row["sources"]["pmc-oa"], "ok")
        self.assertEqual(row["sources"]["publisher"], "blocked")
        self.assertEqual([s["name"] for s in row["supplements"]], ["table_s1.xlsx", "notes.pdf"])
        self.assertEqual({s["archived"] for s in row["supplements"]}, {"in archived Europe PMC bundle"})
        self.assertEqual(row["missing"], [])
        self.assertTrue(row["archive_supplements"][0]["bundle_matches_today"])

    def test_publisher_files_missing_from_archive(self):
        esm = "https://static-content.springer.com/esm/art%3A10.2%2Fy/MediaObjects/y_MOESM1_ESM.xlsx"
        page = f'<a href="{esm}">Supplementary Data 1</a>'.encode()
        get = FakeGet({"https://doi.org/10.2/y": (200, "text/html", page), esm: (200, "application/vnd.ms-excel", b"xlsx")})
        get_json = lambda url, **kw: {"records": [{"doi": "10.2/y"}]}
        paper = {"work_id": "doi:10.2/y", "split": "test", "title": "T", "files": []}
        row = st.harvest_one(paper, {}, None, get=get, get_json=get_json)
        self.assertEqual(row["missing"], ["y_moesm1_esm.xlsx"])
        self.assertEqual(row["supplements"][0]["sha256"], st.sha256(b"xlsx"))

    def test_arxiv_ancillary(self):
        get = FakeGet({"https://arxiv.org/abs/2401.1": (200, "text/html", b'<a href="/src/2401.1v2/anc/data.csv">d</a>')})
        row = st.harvest_one({"work_id": "arxiv:2401.1", "split": "dev", "title": "T", "files": []}, {}, None,
                             get=get, get_json=lambda *a, **k: None)
        self.assertEqual(row["supplements"][0]["urls"], ["https://arxiv.org/src/2401.1v2/anc/data.csv"])


class TestScoreAndFill(unittest.TestCase):
    REF = {"work_id": "doi:10.2/y", "title": "T", "licence": "CC BY", "missing": ["b.xlsx"],
           "europepmc_bundle": {"members": [{"name": "c.docx"}]},
           "supplements": [
               {"name": "a.pdf", "urls": ["https://x.org/a.pdf"], "sha256": "s-a", "archived": "exact"},
               {"name": "b.xlsx", "urls": ["https://x.org/b.xlsx"], "sha256": st.sha256(b"B"), "archived": None},
               {"name": "c.docx", "urls": [], "sha256": "s-c", "archived": "in archived Europe PMC bundle"}]}

    def test_score(self):
        self.assertEqual(st.score(None, []), {})
        got = st.score(self.REF, [{"sha256": "s-a", "url": "https://mirror/a-copy"},
                                  {"sha256": "zz", "url": "https://other.org/files/B.XLSX"},
                                  {"sha256": "yy", "url": "https://other.org/unrelated.png"}])
        self.assertEqual(got, {"verified_supplements": 3, "verified_matched": 2, "verified_extra": 1})
        bundle = st.score(self.REF, [{"sha256": "q", "url": "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC1/supplementaryFiles"}])
        self.assertEqual(bundle["verified_matched"], 1)
        self.assertEqual(bundle["verified_extra"], 0)

    def test_fill_writes_verified_files_only(self):
        get = FakeGet({"https://x.org/b.xlsx": (200, "application/octet-stream", b"B")})
        bad = dict(self.REF, work_id="doi:10.3/z", supplements=[dict(self.REF["supplements"][1], sha256="other")])
        with tempfile.TemporaryDirectory() as d:
            res = st.fill([self.REF, bad, dict(self.REF, missing=[])], Path(d), "2026-12-18", "7", get=get)
            up = Path(d) / "inbox" / "2026-12-18" / "supp-7-0"
            meta = json.loads((up / "upload.json").read_text())
            self.assertEqual(meta["work_id"], "doi:10.2/y")
            self.assertEqual([f["name"] for f in meta["files"]], ["01-b.xlsx"])
            self.assertEqual((up / "01-b.xlsx").read_bytes(), b"B")
            self.assertEqual(meta["files"][0]["role_hint"], "supplement")
            self.assertFalse((Path(d) / "inbox" / "2026-12-18" / "supp-7-1").exists())
        self.assertEqual([(r["uploaded"], len(r["failed"])) for r in res], [(1, 0), (0, 1)])
        self.assertEqual(res[1]["failed"][0]["reason"], "bytes differ from the reference")


if __name__ == "__main__":
    unittest.main()

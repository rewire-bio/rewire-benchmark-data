import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kb.archive_agent import agent, bench, net, browser, check, ids, llm, resolve, sources  # noqa: E402
from kb.archive_agent import eval as agent_eval  # noqa: E402

XML_ARTICLE = ("<?xml version='1.0'?><article><front><article-title>Gene models</article-title></front><body>"
               + "word " * 1600 + "</body></article>").encode()
LANDING = b"<!DOCTYPE html><html><head><title>Just a moment...</title></head><body>cf-chl captcha</body></html>"


class FakeLLM:
    def __init__(self, replies):
        self.replies, self.spent_usd, self.calls, self.available, self.model = list(replies), 0.0, 0, True, "fake"
        self.disabled_reason = None

    def ask_json(self, system, user):
        self.calls += 1
        self.spent_usd += 0.001
        return self.replies.pop(0) if self.replies else {"action": "done"}

    def web_search(self, query, max_results=8):
        self.calls += 1
        return list(getattr(self, "found", []))


class TestIds(unittest.TestCase):
    def test_parse_request(self):
        p = ids.parse_request
        self.assertEqual(p("https://doi.org/10.1038/S41586-026-1.")["work_id"], "doi:10.1038/s41586-026-1")
        self.assertEqual(p("10.1101/2024.01.02.123456v2")["work_id"], "doi:10.1101/2024.01.02.123456")
        self.assertEqual(p("https://www.biorxiv.org/content/10.64898/2026.10.08.757673v1.full.pdf")["work_id"],
                         "doi:10.64898/2026.10.08.757673")
        self.assertEqual(p("10.48550/arXiv.2401.01234")["work_id"], "arxiv:2401.01234")
        self.assertEqual(p("arXiv:2401.01234v3")["work_id"], "arxiv:2401.01234")
        self.assertEqual(p("2401.01234")["work_id"], "arxiv:2401.01234")
        self.assertEqual(p("pmc12345678")["work_id"], "pmc:PMC12345678")
        self.assertEqual(p("Evo 2: genome modelling across all domains of life")["kind"], "title")

    def test_title_similarity(self):
        self.assertEqual(ids.title_similarity("The <i>Evo</i> model!", "the evo model"), 1.0)
        self.assertEqual(ids.title_similarity("", "x"), 0.0)
        self.assertGreater(ids.title_similarity("Evo 2: genome modeling and design across all domains of life",
                                                "Genome modelling and design across all domains of life with Evo 2"), 0.9)
        self.assertEqual(ids.title_similarity("Optimising tumour colour", "optimizing tumor color"), 1.0)


class TestResolve(unittest.TestCase):
    hits = [
        {"title": "Genome language models for splicing", "doi": "10.1101/2025.01.01.111111", "via": "crossref"},
        {"title": "Genome Language Models for Splicing.", "arxiv": "2501.01234", "doi": "10.48550/arxiv.2501.01234", "via": "arxiv"},
        {"title": "Genome language models for splicing", "pmcid": "PMC999", "via": "europepmc"},
        {"title": "Protein language models for folding", "doi": "10.1/other", "via": "crossref"},
    ]

    def test_merge_pools_ids_and_prefers_the_journal_doi(self):
        recs = resolve.merge(self.hits)
        self.assertEqual(len(recs), 2)
        r = recs[0]
        self.assertEqual((r["doi"], r["arxiv"], r["pmcid"]), ("10.1101/2025.01.01.111111", "2501.01234", "PMC999"))
        self.assertEqual(r["work_id"], "doi:10.1101/2025.01.01.111111")

    def test_choose(self):
        recs = resolve.merge(self.hits)
        rec, how = resolve.choose("Genome language models for splicing", recs)
        self.assertEqual(rec["work_id"], "doi:10.1101/2025.01.01.111111")
        self.assertIn("title match", how)
        self.assertIsNone(resolve.choose("Something unrelated entirely", recs)[0])
        close = [{"title": "Splicing models A", "work_id": "doi:a"}, {"title": "Splicing models B", "work_id": "doi:b"}]
        rec, how = resolve.choose("Splicing models", close, FakeLLM([{"choice": 1, "why": "authors"}]))
        self.assertEqual(rec["work_id"], "doi:b")
        self.assertIsNone(resolve.choose("Splicing models", close, FakeLLM([{"choice": None}]))[0])
        self.assertIsNone(resolve.choose("Splicing models", close)[0])

    def test_journal_doi_beats_preprint_and_supplement_dois_are_dropped(self):
        recs = resolve.merge([
            {"title": "Design of antibodies", "doi": "10.1101/2024.03.14.585103", "via": "crossref"},
            {"title": "Design of antibodies", "doi": "10.1038/s41586-025-09721-5", "via": "openalex"},
            {"title": "Screening benchmarks", "doi": "10.1021/acs.jcim.2c01569.s001", "pmcid": "PMC1", "via": "openalex"}])
        self.assertEqual([r["work_id"] for r in recs], ["doi:10.1038/s41586-025-09721-5", "pmc:PMC1"])

    def test_merge_keeps_each_hits_ids_together(self):
        t = "Evaluation of gene prioritization methods"
        recs = resolve.merge([
            {"title": t, "doi": "10.1093/bib/bbac188", "type": "journal-article", "year": 2022, "via": "crossref"},
            {"title": t, "doi": "10.1093/bib/bbac019", "type": "journal-article", "year": 2022, "via": "crossref"},
            {"title": t, "doi": "10.1093/bib/bbac019", "pmcid": "PMC8921623", "via": "openalex"},
            {"title": t, "doi": "10.1093/bib/bbac188", "pmcid": "PMC9487604", "via": "openalex"}])
        self.assertEqual(sorted((r["doi"], r["pmcid"]) for r in recs),
                         [("10.1093/bib/bbac019", "PMC8921623"), ("10.1093/bib/bbac188", "PMC9487604")])

    def test_merge_prefers_the_article_over_a_talk_and_keeps_aliases(self):
        t = "Critical Assessment of Metagenome Interpretation: the second round of challenges"
        recs = resolve.merge([
            {"title": t, "doi": "10.52843/cassyni.c3q222", "type": "other", "via": "crossref"},
            {"title": t, "doi": "10.1038/s41592-022-01431-4", "pmcid": "PMC9007738", "type": "article", "via": "openalex"},
            {"title": t, "doi": "10.1101/2021.07.12.451567", "via": "europepmc"}])
        self.assertEqual(len(recs), 1)
        r = recs[0]
        self.assertEqual((r["work_id"], r["pmcid"]), ("doi:10.1038/s41592-022-01431-4", "PMC9007738"))
        self.assertEqual(r["aliases"], ["doi:10.1101/2021.07.12.451567", "doi:10.52843/cassyni.c3q222", "pmc:PMC9007738"])

    def test_merge_joins_hits_with_one_doi_and_different_titles(self):
        recs = resolve.merge([
            {"title": "Understanding DNA with byte-level models", "doi": "10.1093/bioadv/vbae117", "via": "crossref"},
            {"title": "Understanding the natural language of DNA with byte-level models", "doi": "10.1093/bioadv/vbae117",
             "pmcid": "PMC11341122", "via": "openalex"}])
        self.assertEqual(len(recs), 1)
        rec, how = resolve.choose("Understanding the natural language of DNA with byte-level models", recs)
        self.assertEqual(rec["pmcid"], "PMC11341122")
        self.assertIn("1.00", how)

    def test_dashes_do_not_join_words(self):
        self.assertEqual(ids.norm_title("Robust deep learning\u2013based design"), "robust deep learning based design")

    def test_elife_versions_are_one_work(self):
        self.assertEqual(ids.work_id_for_doi("10.7554/eLife.107454.3"), "doi:10.7554/elife.107454")
        self.assertEqual(ids.work_id_for_doi("10.21203/rs.3.rs-8622051/v1"), "doi:10.21203/rs.3.rs-8622051")

    def test_pmcid_from_ncbi_id_converter(self):
        def gj(url):
            self.assertTrue(url.startswith(resolve.IDCONV))
            return {"records": [{"doi": "10.1093/bioadv/vbae117", "pmcid": "PMC11341122"}]}
        rec = resolve.add_pmcid({"doi": "10.1093/bioadv/vbae117", "work_id": "doi:10.1093/bioadv/vbae117"}, gj)
        self.assertEqual((rec["pmcid"], rec["aliases"]), ("PMC11341122", ["pmc:PMC11341122"]))
        self.assertNotIn("pmcid", resolve.add_pmcid({"doi": "10.1101/2024.01.01.1", "work_id": "x"},
                                                    lambda u: self.fail("no lookup for a preprint")))

    def test_pmc_id(self):
        self.assertEqual(resolve.pmc_id("13128491"), "PMC13128491")
        self.assertEqual(resolve.pmc_id("https://www.ncbi.nlm.nih.gov/pmc/articles/123456"), "PMC123456")
        self.assertEqual(resolve.pmc_id("pmc9848389"), "PMC9848389")
        self.assertIsNone(resolve.pmc_id(None))

    def test_shared_browser_starts_once(self):
        started = []

        class B:
            def __enter__(self):
                started.append(1)
                return self

            def __exit__(self, *e):
                started.append(-1)

            def new_paper(self):
                started.append(0)
        sb = browser.SharedBrowser(B)
        for _ in range(3):
            with sb() as b:
                self.assertIsInstance(b, B)
        sb.close()
        self.assertEqual(started, [1, 0, 0, -1])

    def test_proceedings_ids_are_requests_of_their_own(self):
        p = ids.parse_request
        self.assertEqual(p("2020.emnlp-main.523")["work_id"], "acl:2020.emnlp-main.523")
        self.assertEqual(p("d18-1523"), {"kind": "acl", "value": "D18-1523", "work_id": "acl:D18-1523"})
        self.assertEqual(p("https://aclanthology.org/P02-1040/")["work_id"], "acl:P02-1040")
        self.assertEqual(p("https://aclanthology.org/2021.acl-long.5.pdf")["work_id"], "acl:2021.acl-long.5")
        self.assertEqual(p("acl:P19-1001")["work_id"], "acl:P19-1001")
        self.assertEqual(p("V119/Chen20j"), {"kind": "pmlr", "value": "v119/chen20j", "work_id": "pmlr:v119/chen20j"})
        self.assertEqual(p("https://proceedings.mlr.press/v37/ioffe15.html")["work_id"], "pmlr:v37/ioffe15")
        self.assertEqual(p("pmlr:v37/ioffe15")["work_id"], "pmlr:v37/ioffe15")
        self.assertEqual(p("http://proceedings.mlr.press/v37/ioffe15.pdf")["work_id"], "pmlr:v37/ioffe15")
        self.assertEqual(p("proceedings.mlr.press/v37/ioffe15/ioffe15.pdf")["work_id"], "pmlr:v37/ioffe15")
        for title in ("A title with D18-1523 inside", "Attention v2/all you need", "10.18653/v1/D18-1523", "proceedings.mlr.press/v119/chen20j/extra/stuff"):
            self.assertNotIn(p(title)["kind"], ("acl", "pmlr"))

    def test_a_proceedings_id_takes_its_title_and_file_from_its_page(self):
        acl = b"<meta content=\"Bleu: a Method &amp; more\" name=citation_title><meta name=other content=x>" \
              b"<meta name='citation_doi' content='10.3115/1073083.1073135'>" \
              b"<meta content=\"http://aclanthology.org/P02-1040.pdf\" name=citation_pdf_url>"
        asked = []

        def get(url, **_):
            asked.append(url)
            return (200, "text/html", acl, url) if "aclanthology" in url else (404, None, b"", url)
        rec, how = resolve.resolve("P02-1040", get_json=lambda url: None, get=get)
        self.assertEqual((rec["work_id"], rec["title"], how), ("doi:10.3115/1073083.1073135", "Bleu: a Method & more", "id given (acl)"))
        self.assertEqual((asked, resolve.work_id(rec)), (["https://aclanthology.org/P02-1040/"], "doi:10.3115/1073083.1073135"))
        self.assertEqual(agent.start_url(rec), "https://doi.org/10.3115/1073083.1073135")
        self.assertEqual(agent.start_url({"acl": "P02-1040"}), "https://aclanthology.org/P02-1040/")
        self.assertEqual(rec["aliases"], ["acl:P02-1040"])
        self.assertEqual(rec["doi"], "10.3115/1073083.1073135")
        found = sources.proceedings(rec)
        self.assertEqual((found[0]["url"], found[0]["via"], found[0]["role_hint"]),
                         ("https://aclanthology.org/P02-1040.pdf", "acl-anthology", "article-pdf"))
        rec, _ = resolve.resolve("v37/ioffe15", get_json=lambda url: None, get=get)  # its page did not answer
        self.assertEqual((rec["work_id"], rec["title"], rec.get("pdf_url")), ("pmlr:v37/ioffe15", "", None))
        self.assertEqual(sources.proceedings(rec)[0]["url"], "https://proceedings.mlr.press/v37/ioffe15/ioffe15.pdf")
        self.assertEqual(agent.start_url(rec), "https://proceedings.mlr.press/v37/ioffe15.html")
        self.assertEqual(sources.proceedings({"acl": "D18-1523"})[0]["url"], "https://aclanthology.org/D18-1523.pdf")
        self.assertEqual(sources.proceedings({"doi": "10.1/x"}), [])
        self.assertEqual(resolve.work_id({"acl": "D18-1523", "doi": "10.18653/v1/d18-1523"}), "doi:10.18653/v1/d18-1523")
        self.assertEqual(resolve.work_id({"acl": "P02-1040"}), "acl:P02-1040")

    def test_lookup_ids_fills_the_pmcid(self):
        def gj(url):
            return {"resultList": {"result": [{"title": "T", "doi": "10.1234/x", "pmcid": "PMC1", "pubYear": "2025"}]}}
        rec, how = resolve.resolve("doi:10.1234/X", get_json=gj)
        self.assertEqual((rec["work_id"], rec["pmcid"], rec["title"]), ("doi:10.1234/x", "PMC1", "T"))


class TestSources(unittest.TestCase):
    def test_candidates_in_order(self):
        def gj(url):
            if "europepmc" in url:
                return {"resultList": {"result": [{"pmcid": "PMC7", "license": "cc by"}]}}
            if "api.biorxiv.org/details/biorxiv" in url:
                return {"collection": [{"version": "1"}, {"version": "2", "license": "cc_by", "jatsxml": "https://x/j.xml"}]}
            return None
        c = sources.candidates({"doi": "10.1101/2025.01.01.111111", "work_id": "doi:10.1101/2025.01.01.111111"}, get_json=gj)
        self.assertEqual([x["via"] for x in c], ["europepmc"] * 3 + ["biorxiv"] * 2)
        self.assertTrue(c[4]["url"].endswith("10.1101/2025.01.01.111111v2.full.pdf"))
        self.assertEqual(sources.arxiv({"arxiv": "2501.1", "work_id": "doi:10.1234/x"})[0]["role_hint"], "preprint")

    def test_pmc_open_access_bucket_comes_first(self):
        def gj(url):
            if "europepmc" in url:
                return {"resultList": {"result": [{"pmcid": "PMC7", "license": "cc by"}]}}
            if url.endswith("PMC7.1/PMC7.1.json") or url.endswith("PMC7.2/PMC7.2.json"):
                v = url.rsplit(".", 2)[1]
                return {"version": int(v), "license_code": "CC BY",
                        "xml_url": f"s3://pmc-oa-opendata/PMC7.{v}/PMC7.{v}.xml?md5=a",
                        "pdf_url": f"s3://pmc-oa-opendata/PMC7.{v}/PMC7.{v}.pdf?md5=b",
                        "media_urls": [f"s3://pmc-oa-opendata/PMC7.{v}/s1.docx?md5=c", f"s3://pmc-oa-opendata/PMC7.{v}/f1.jpg?md5=d"]}
            return None
        c = sources.europepmc({"doi": "10.1234/x"}, get_json=gj)
        self.assertEqual([(x["via"], x["role_hint"]) for x in c[:3]],
                         [("pmc-oa", "article-xml"), ("pmc-oa", "article-pdf"), ("pmc-oa", "supplement")])
        self.assertEqual(c[2]["url"], "https://pmc-oa-opendata.s3.amazonaws.com/PMC7.2/s1.docx")
        self.assertEqual(c[0]["licence"], "CC BY")
        self.assertEqual(len(c), 6)

    def test_zenodo(self):
        gj = lambda url: {"metadata": {"license": {"id": "cc-by-4.0"}}, "files": [{"key": "p.pdf", "links": {"self": "https://z/p.pdf"}}]}
        self.assertEqual(sources.zenodo({"doi": "10.5281/zenodo.5"}, get_json=gj)[0]["role_hint"], "article-pdf")


class TestPreprintSupplements(unittest.TestCase):
    def test_supplements_from_the_jats_xml(self):
        xml = (b'<article><supplementary-material position="float" hwp:id="DC1"><label>Figures</label>'
               b'<media xlink:href="supplements/688590_file02.pdf" position="float" hwp:id="media-1"/></supplementary-material>'
               b'<supplementary-material hwp:id="DC3"><media xlink:href="supplements/688590_file04.xlsx" hwp:id="media-3"/>'
               b'</supplementary-material></article>')
        got = sources.preprint_supplements(
            xml, "https://www.biorxiv.org/content/early/2025/11/27/2025.11.27.688590.source.xml")
        self.assertEqual([c["url"] for c in got], [
            "https://www.biorxiv.org/content/biorxiv/early/2025/11/27/2025.11.27.688590/DC1/embed/media-1.pdf?download=true",
            "https://www.biorxiv.org/content/biorxiv/early/2025/11/27/2025.11.27.688590/DC3/embed/media-3.xlsx?download=true"])
        self.assertEqual(sources.preprint_supplements(xml, "https://example.org/x.xml"), [])


class TestAliasSupplements(unittest.TestCase):
    def test_open_sources_takes_supplements_from_a_preprint_alias(self):
        jats = "https://www.medrxiv.org/content/early/2026/01/30/2026.01.27.1.source.xml"
        xml = XML_ARTICLE.replace(b"</body>", b'</body><supplementary-material hwp:id="DC1"><media xlink:href="s/f.xlsx" hwp:id="media-1"/></supplementary-material>')

        def gj(url):
            if "api.biorxiv.org/details/medrxiv/10.64898/2026.01.27.1" in url:
                return {"collection": [{"version": "1", "jatsxml": jats}]}
            return None

        def get(url, **kw):
            if url == jats:
                return 200, "text/xml", xml, url
            if "DC1/embed/media-1.xlsx" in url:
                return 200, "application/zip", b"PK\x03\x04" + b"z" * 2000, url
            return 404, None, b"", url

        rec = {"work_id": "doi:10.21203/rs.3.rs-1", "doi": "10.21203/rs.3.rs-1", "aliases": ["doi:10.64898/2026.01.27.1"]}
        files, log = agent.open_sources(rec, get=get, get_json=gj)
        self.assertEqual([f["role"] for f in files], ["supplement"])
        self.assertIn("medrxiv/early/2026/01/30/2026.01.27.1/DC1/embed/media-1.xlsx", files[0]["url"])


class TestRound5(unittest.TestCase):
    def test_supplement_images_are_kept_and_page_figures_dropped(self):
        meta = {"version": 1, "pdf_url": "s3://pmc-oa-opendata/PMC1.1/a.pdf", "media_urls": [
            "s3://pmc-oa-opendata/PMC1.1/EMS1-supplement-3.jpg", "s3://pmc-oa-opendata/PMC1.1/figs1_bbae697.jpeg",
            "s3://pmc-oa-opendata/PMC1.1/x_Fig1_HTML.webp", "s3://pmc-oa-opendata/PMC1.1/x_Fig10_ESM.webp",
            "s3://pmc-oa-opendata/PMC1.1/gr1.jpg", "s3://pmc-oa-opendata/PMC1.1/t1.xlsx"]}
        got = sources.pmc_oa("PMC1", lambda u: meta if u.endswith("PMC1.1.json") else None)
        self.assertEqual([c["url"].rsplit("/", 1)[-1] for c in got if c["role_hint"] == "supplement"],
                         ["EMS1-supplement-3.jpg", "figs1_bbae697.jpeg", "t1.xlsx"])

    def test_earliest_journal_article_leads_and_an_exact_title_survives_a_doubting_model(self):
        t = "Evaluation of gene prioritization methods"
        recs = resolve.merge([
            {"title": t, "doi": "10.1093/bib/bbac188", "type": "journal-article", "year": 2022, "date": "2022-05-20", "via": "crossref"},
            {"title": t, "doi": "10.1093/bib/bbac019", "type": "journal-article", "year": 2022, "date": "2022-02-04", "via": "crossref"}])
        self.assertEqual(recs[0]["doi"], "10.1093/bib/bbac019")
        rec, how = resolve.choose(t, recs, FakeLLM([{"choice": None, "why": "two records"}]))
        self.assertEqual(rec["doi"], "10.1093/bib/bbac019")
        self.assertIn("model declined", how)

    def test_europepmc_bundle_skipped_when_the_bucket_gave_supplements(self):
        rec = {"work_id": "pmc:PMC1", "pmcid": "PMC1"}
        meta = {"version": 1, "xml_url": "s3://pmc-oa-opendata/PMC1.1/a.xml", "media_urls": ["s3://pmc-oa-opendata/PMC1.1/t1.xlsx"]}

        def gj(url):
            return meta if url.endswith("PMC1.1.json") else None

        def get(url, **kw):
            if url.endswith("a.xml"):
                return 200, "text/xml", XML_ARTICLE, url
            return 200, "application/zip", b"PK\x03\x04" + url.encode() + b"z" * 2000, url
        files, log = agent.open_sources(rec, get=get, get_json=gj)
        self.assertEqual([f["via"] for f in files if f["role"] == "supplement"], ["pmc-oa"])
        self.assertFalse(any("supplementaryFiles" in e["url"] for e in log))


class TestDeepDyve(unittest.TestCase):
    def test_lookup_takes_the_exact_doi_and_waits_on_429(self):
        import io
        import urllib.error
        from kb.archive_agent import deepdyve
        deepdyve._state.update(last=0.0, calls=0)
        body = json.dumps({"results": [{"doi": "10.1/other", "url": "u0"},
                                       {"doi": "10.1038/S41564-018-0349-6", "dd_doc_id": "5Pc", "url": "https://www.deepdyve.com/lp/x",
                                        "access": "litstream", "title": "T"}]}).encode()
        calls, slept = [], []

        class Resp(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(req, timeout):
            calls.append(req)
            if len(calls) == 1:
                raise urllib.error.HTTPError(req.full_url, 429, "slow down", {"Retry-After": "7"}, None)
            return Resp(body)

        got = deepdyve.lookup("10.1038/s41564-018-0349-6", key="dd_test", opener=opener, sleep=slept.append)
        self.assertEqual((got["dd_doc_id"], got["url"]), ("5Pc", "https://www.deepdyve.com/lp/x"))
        self.assertIn(7.0, slept)
        self.assertEqual(calls[-1].get_header("X-api-key"), "dd_test")
        self.assertIsNone(deepdyve.lookup("10.1/x", key=None, opener=self.fail))


class TestCheck(unittest.TestCase):
    def test_verdicts(self):
        self.assertEqual(check.verdict(XML_ARTICLE, "article-pdf")[:2], (True, "article-xml"))
        self.assertFalse(check.verdict(LANDING, "article-pdf")[0])
        self.assertFalse(check.verdict(LANDING, "supplement")[0])
        self.assertFalse(check.verdict(LANDING, "other")[0])
        self.assertTrue(check.verdict(b"PK\x03\x04rest", "supplement")[0])
        self.assertFalse(check.verdict(b"<?xml version='1.0'?><error>none</error>", "supplement")[0])
        self.assertFalse(check.verdict(b"", "other")[0])

    def test_file_names(self):
        taken = set()
        self.assertEqual(check.file_name(b"PK\x03\x04", "supplement", "u", taken), "supplement.zip")
        self.assertEqual(check.file_name(b"PK\x03\x04", "supplement", "u", taken), "supplement-2.zip")
        self.assertEqual(check.file_name(b"a,b", "other", "https://z/t.CSV?download=1", taken), "file.csv")


class TestLLM(unittest.TestCase):
    def test_parse_json_object(self):
        self.assertEqual(llm.parse_json_object('Sure. ```json\n{"a": {"b": 1}}\n```'), {"a": {"b": 1}})
        self.assertEqual(llm.parse_json_object("no json {broken"), {})

    def test_spend_cap(self):
        replies = iter([{"choices": [{"message": {"content": '{"x": 1}'}}], "usage": {"cost": 0.6}},
                        {"choices": [{"message": {"content": '{"x": 2}'}}], "usage": {"prompt_tokens": 1000000}}])
        m = llm.LLM(cap_usd=1.0, api_key="k", post=lambda payload: next(replies))
        self.assertEqual(m.ask_json("s", "u"), {"x": 1})
        self.assertEqual(m.ask_json("s", "u"), {"x": 2})
        self.assertAlmostEqual(m.spent_usd, 1.2)
        with self.assertRaises(llm.SpendCapReached):
            m.ask_json("s", "u")
        self.assertFalse(llm.LLM(cap_usd=1, api_key="").available)

    def test_no_credit_turns_the_model_off(self):
        import urllib.error

        def refuse(payload):
            raise urllib.error.HTTPError("u", 402, "Payment Required", {}, None)
        m = llm.LLM(cap_usd=1.0, api_key="k", post=refuse)
        with self.assertRaises(llm.ModelUnavailable):
            m.ask_json("s", "u")
        self.assertFalse(m.available)
        self.assertIn("402", m.disabled_reason)
        close = [{"title": "Splicing models for genomes", "work_id": "doi:a"}, {"title": "Splicing models for genomes.", "work_id": "doi:b"}]
        rec, how = resolve.choose("Splicing models for genomes", close, llm.LLM(cap_usd=1.0, api_key="k", post=refuse))
        self.assertEqual(rec["work_id"], "doi:a")
        self.assertIn("model not used", how)
        bad = llm.LLM(cap_usd=1.0, api_key="k", post=lambda p: {"error": {"message": "x"}})
        with self.assertRaises(llm.ModelUnavailable):
            bad.ask_json("s", "u")


class FakeBrowser:
    def __init__(self, pages, files):
        self.pages, self.files, self.opened = pages, files, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def open(self, url):
        self.opened.append(url)
        return self.pages.get(url, {"url": url, "status": 404, "links": []})

    def fetch(self, url):
        raw = self.files.get(url, b"")
        return (200 if raw else 404), None, raw


class TestSupplementLinks(unittest.TestCase):
    def test_supplement_links(self):
        links = [{"text": "Supplementary Information", "href": "https://static-content.springer.com/esm/art%3A1/MediaObjects/1_MOESM1_ESM.pdf"},
                 {"text": "Download", "href": "https://ars.els-cdn.com/content/image/1-s2.0-S1-mmc2.xlsx"},
                 {"text": "Supplementary data", "href": "https://pub.example/file.pdf"},
                 {"text": "Article PDF", "href": "https://pub.example/article.pdf"},
                 {"text": "Cited paper", "href": "https://doi.org/10.1234/other"},
                 {"text": "media", "href": "https://www.biorxiv.org/content/biorxiv/early/2025/01/01/1/DC1/embed/media-1.pdf"}]
        self.assertEqual(browser.supplement_pages("https://www.biorxiv.org/content/10.1101/2025.01.01.1v2.full"),
                         ["https://www.biorxiv.org/content/10.1101/2025.01.01.1v2.supplementary-material"])
        self.assertEqual(browser.supplement_pages("https://www.nature.com/articles/x"), [])
        got = browser.supplement_links(links)
        self.assertEqual(len(got), 4)
        self.assertNotIn("https://pub.example/article.pdf", got)


class TestBrowserStart(unittest.TestCase):
    def test_retries_a_failed_open_and_takes_supplements_from_the_preprint(self):
        pre = "https://www.medrxiv.org/content/10.64898/2026.01.27.1v1"
        pages = {pre: {"url": pre, "status": 200, "links": []},
                 pre + ".supplementary-material": {"url": pre + ".supplementary-material", "status": 200, "links": [
                     {"text": "media-1", "href": "https://www.medrxiv.org/content/x/DC1/embed/media-1.xlsx"}]}}

        class Flaky(FakeBrowser):
            def open(self, url):
                self.opened.append(url)
                if url == "https://doi.org/10.21203/rs.3.rs-1" and self.opened.count(url) == 1:
                    return {"url": url, "status": None, "links": []}
                if url == "https://doi.org/10.64898/2026.01.27.1":
                    return pages[pre]
                return self.pages.get(url, {"url": url, "status": 200, "links": []})

        fb = Flaky(pages, {"https://www.medrxiv.org/content/x/DC1/embed/media-1.xlsx": b"PK\x03\x04" + b"z" * 2000})
        rec = {"work_id": "doi:10.21203/rs.3.rs-1", "aliases": ["doi:10.64898/2026.01.27.1"]}
        files, log = browser.run(rec, "https://doi.org/10.21203/rs.3.rs-1", {"article-pdf"}, FakeLLM([{"action": "done"}]), fb)
        self.assertEqual(fb.opened[:2], ["https://doi.org/10.21203/rs.3.rs-1"] * 2)
        self.assertIn(pre + ".supplementary-material", fb.opened)
        self.assertEqual([f["role"] for f in files], ["supplement"])


class TestArchiveOne(unittest.TestCase):
    def test_open_sources_then_browser_then_upload(self):
        def gj(url):
            if "europepmc" in url:
                return {"resultList": {"result": [{"title": "Gene models", "doi": "10.1234/x", "pmcid": "PMC1"}]}}
            return None

        def get(url, **kw):
            if url.endswith("fullTextXML"):
                return 200, "text/xml", XML_ARTICLE, url
            return 200, "text/html", LANDING, url

        landing = {"url": "https://doi.org/10.1234/x", "status": 200, "title": "Gene models", "text": "Article",
                   "links": [{"text": "Download PDF", "href": "https://pub/x.pdf"},
                             {"text": "Supplementary data", "href": "https://pub/s1.zip"}]}
        fb = FakeBrowser({"https://doi.org/10.1234/x": landing}, {"https://pub/x.pdf": LANDING, "https://pub/s1.zip": b"PK\x03\x04zz"})
        model = FakeLLM([{"action": "download", "link": 0, "role": "article-pdf"},
                         {"action": "download", "link": 1, "role": "supplement"},
                         {"action": "follow", "link": 99}, {"action": "done", "why": "no free PDF"}])
        r = agent.archive_one("10.1234/X", llm=model, archived=set(), use_browser=True, paper_cap=1.0,
                              browser_factory=lambda: fb, get=get, get_json=gj)
        self.assertEqual(r["status"], "archived")
        self.assertEqual(sorted(f["role"] for f in r["files"]), ["article-xml", "supplement"])
        tier3 = [e for e in r["log"] if e.get("tier") == 3]
        self.assertEqual([e["action"] for e in tier3], ["open", "harvest", "download", "download", "follow", "done"])
        self.assertTrue(tier3[1]["ok"])  # the supplement link is taken by code, before the model asks
        self.assertFalse(tier3[2]["ok"])
        self.assertEqual(tier3[3]["error"], "already downloaded")
        with tempfile.TemporaryDirectory() as tmp:
            d = agent.write_upload(Path(tmp), "2026-12-17", "gha-1-1", r["rec"], "10.1234/X", r["files"], r["log"],
                                   "test", None, r["resolved_by"])
            up = json.loads((d / "upload.json").read_text())
            self.assertEqual(up["work_id"], "doi:10.1234/x")
            self.assertEqual(sorted(f["name"] for f in up["files"]), ["article.xml", "supplement.zip"])
            self.assertTrue((d / "article.xml").exists() and (d / "agent-log.json").exists())

    def test_skipped_and_not_found(self):
        gj = lambda url: None
        get = lambda url, **kw: (404, None, b"", url)
        r = agent.archive_one("10.1234/x", llm=FakeLLM([]), archived={"doi:10.1234/x"}, use_browser=False, paper_cap=0.1, get=get, get_json=gj)
        self.assertEqual(r["status"], "skipped")
        r = agent.archive_one("10.1234/y", llm=FakeLLM([]), archived=set(), use_browser=False, paper_cap=0.1, get=get, get_json=gj)
        self.assertEqual(r["status"], "not_found")

    def test_browser_stops_at_the_paper_cap(self):
        page = {"url": "https://doi.org/x", "status": 200, "links": [{"text": "next", "href": "https://doi.org/x"}]}
        fb = FakeBrowser({"https://doi.org/x": page}, {})
        model = FakeLLM([{"action": "follow", "link": 0}] * 50)
        files, log = browser.run({"work_id": "doi:x"}, "https://doi.org/x", set(), model, fb, max_steps=40, cap_usd=0.0035)
        self.assertEqual(files, [])
        self.assertEqual(log[-1]["why"], "paper spend cap")
        self.assertEqual(model.calls, 4)


class TestNotify(unittest.TestCase):
    def test_callback_and_dispatch(self):
        sent = []
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp) / "results.jsonl"
            res.write_text(json.dumps({"request": "x", "status": "archived", "upload": "inbox/d/u/"}) + "\n")
            import os
            os.environ.update({"GITHUB_TOKEN": "t", "GITHUB_REPOSITORY": "o/r"})
            try:
                rc = agent.main.__globals__["cmd_notify"](
                    type("A", (), {"results": str(res), "notify_url": "https://cb", "run_url": "u", "spend_usd": 0.1,
                                   "dispatch": "archive-inbox"})(),
                    post=lambda url, payload, headers: sent.append((url, payload)) or 204)
            finally:
                del os.environ["GITHUB_TOKEN"], os.environ["GITHUB_REPOSITORY"]
        self.assertEqual(rc, 0)
        self.assertEqual(sent[0][0], "https://cb")
        self.assertEqual(sent[1][1]["client_payload"]["uploads"], ["inbox/d/u/"])


class TestNet(unittest.TestCase):
    def test_a_host_that_keeps_failing_is_skipped(self):
        import urllib.request
        calls = []

        def boom(req, timeout):
            calls.append(req.full_url)
            raise TimeoutError("slow")
        orig, net.urllib.request.urlopen = net.urllib.request.urlopen, boom
        try:
            for i in range(5):
                self.assertEqual(net.get(f"https://dead.example/{i}", delay=0)[0], None)
        finally:
            net.urllib.request.urlopen = orig
            net._dead.clear()
        self.assertEqual(len(calls), net.DEAD_AFTER)


class TestCache(unittest.TestCase):
    def test_only_lasting_answers_are_cached(self):
        import os
        with tempfile.TemporaryDirectory() as d:
            os.environ["ARCHIVE_AGENT_HTTP_CACHE"] = d
            answers = iter([(503, None, b"", "u"), (200, "text/plain", b"ok", "u"), (500, None, b"", "u")])
            real, net._get = net._get, lambda url, **k: next(answers)
            try:
                self.assertEqual(net.get("https://x.org/a")[0], 503)
                self.assertEqual(net.get("https://x.org/a")[2], b"ok")
                self.assertEqual(net.get("https://x.org/a")[2], b"ok")  # from the cache, not the 500
            finally:
                net._get = real
                del os.environ["ARCHIVE_AGENT_HTTP_CACHE"]

    def test_figure_images_are_not_supplements(self):
        self.assertTrue(sources.FIGURE.search("41586_2026_11005_Fig10_ESM.webp"))
        self.assertFalse(sources.FIGURE.search("41586_2026_11005_MOESM1_ESM.pdf"))


class TestBench(unittest.TestCase):
    def test_score_counts_an_alias_as_the_same_work(self):
        work = {"work_id": "doi:10.1101/2025.04.15.649055", "files": [{"role": "article-pdf", "sha256": "a"}]}
        res = {"status": "archived", "files": [], "rec": {"work_id": "doi:10.52202/085713-1536",
                                                          "aliases": ["doi:10.1101/2025.04.15.649055"]}}
        row = bench.score(work, res)
        self.assertEqual((row["same_work"], row["same_id"]), (True, False))

    def test_sample_and_score(self):
        works = [{"work_id": f"doi:10.1234/{i}", "kind": "paper", "files": [{"role": "article-xml", "sha256": check.sha256(XML_ARTICLE)}]}
                 for i in range(5)] + [{"work_id": "doi:10.1234/none", "kind": "paper", "files": [{"role": "landing-page", "sha256": "x"}]}]
        works[1]["files"].append({"role": "supplement", "sha256": "s1"})
        picked = bench.sample(works, 3)
        self.assertEqual(len(picked), 3)
        self.assertEqual(picked[0]["work_id"], "doi:10.1234/1")
        row_s = bench.score(works[1], {"status": "archived", "rec": {"work_id": "doi:10.1234/1"},
                                       "files": [{"role": "supplement", "raw": b"PK"}], "log": []})
        self.assertEqual((row_s["archive_supplements"], row_s["agent_supplements"], row_s["identical_supplements"]), (1, 1, 0))
        self.assertEqual(picked, bench.sample(works, 3))
        self.assertNotIn("doi:10.1234/none", [w["work_id"] for w in picked])
        w = works[0]
        row = bench.score(w, {"status": "archived", "rec": {"work_id": "doi:10.1234/0"},
                              "files": [{"role": "article-xml", "raw": XML_ARTICLE}], "log": []})
        self.assertTrue(row["same_work"] and row["full_text"])
        self.assertEqual((row["roles_matched"], row["identical_files"]), (["article-xml"], 1))
        row2 = bench.score({"work_id": "pmc:PMC5", "files": []}, {"status": "archived", "rec": {"work_id": "doi:10.1/z", "pmcid": "PMC5"}})
        self.assertTrue(row2["same_work"])
        text = bench.summarise([row, row2], FakeLLM([]))
        self.assertIn("Found the same paper: 2 of 2", text)


if __name__ == "__main__":
    unittest.main()


class TestEval(unittest.TestCase):
    def works(self):
        ws = [{"work_id": f"doi:10.1234/{i}", "kind": "paper",
               "files": [{"role": "article-xml", "sha256": check.sha256(XML_ARTICLE)}]} for i in range(9)]
        for w in ws[:3]:
            w["files"].append({"role": "supplement", "sha256": "s"})
        return ws + [{"work_id": "doi:10.1234/thin", "kind": "paper", "files": [{"role": "article-pdf", "sha256": "t"}]}]

    def test_freeze_splits_and_excludes(self):
        ps = agent_eval.freeze(self.works(), {"doi:10.1234/thin"}, n_plain=3, title_for=lambda w: "T " + w["work_id"])
        self.assertEqual(len(ps), 6)
        self.assertEqual(sum(p["split"] == "test" for p in ps), 2)
        self.assertNotIn("doi:10.1234/thin", {p["work_id"] for p in ps})
        self.assertEqual(agent_eval.freeze(self.works(), set(), 0, title_for=lambda w: ""), [])

    def test_version_ignores_the_eval_code(self):
        v = agent_eval.agent_version()
        self.assertRegex(v, r"^[0-9a-f]{12}$")
        with tempfile.TemporaryDirectory() as tmp:
            for n in agent_eval.AGENT_CODE:
                (Path(tmp) / n).write_text(n)
            a = agent_eval.agent_version(Path(tmp))
            (Path(tmp) / "eval.py").write_text("changed")
            self.assertEqual(a, agent_eval.agent_version(Path(tmp)))
            (Path(tmp) / "net.py").write_text("changed")
            self.assertNotEqual(a, agent_eval.agent_version(Path(tmp)))

    def test_run_is_incremental_and_compares(self):
        ps = agent_eval.freeze(self.works(), set(), n_plain=6, title_for=lambda w: w["work_id"])
        calls = []

        def fake(title, **kw):
            calls.append(title)
            got = [] if title.endswith("/1") else [{"raw": XML_ARTICLE, "role": "article-xml"}]
            return {"status": "archived" if got else "no-full-text", "files": got, "log": [{"tier": 2, "url": "u"}],
                    "rec": {"work_id": title}}
        with tempfile.TemporaryDirectory() as tmp:
            res = Path(tmp) / "r.jsonl"
            rows = agent_eval.run(ps, res, "dev", 2, 0.1, 0.1, False, archive_one=fake, browser_factory=False)
            self.assertEqual(len(rows), 2)
            rows = agent_eval.run(ps, res, "all", 50, 0.1, 0.1, False, archive_one=fake, browser_factory=False)
            self.assertEqual(len(rows), 9)
            self.assertEqual(len(calls), 9)  # nothing scored twice
            m = agent_eval.by_split(rows)
            self.assertEqual(m["dev"]["papers"] + m["test"]["papers"], 9)
            self.assertIn("Misses (", agent_eval.report(rows, "v", {"dev": 6, "test": 3}))
            better = [dict(r, full_text=True, roles_matched=["article-xml"]) for r in rows]
            self.assertIn("2 papers changed", agent_eval.compare(better, rows))
            self.assertIn("No papers in common", agent_eval.compare(rows, []))


class TestZenodo(unittest.TestCase):
    def test_only_paper_sized_pdfs(self):
        record = {"metadata": {"license": {"id": "cc-by-4.0"}}, "files": [
            {"key": "paper.pdf", "size": 2_000_000, "links": {"self": "https://zenodo.org/f/paper.pdf"}},
            {"key": "weights.tar.gz", "size": 40_000_000_000, "links": {"self": "https://zenodo.org/f/w.tar.gz"}},
            {"key": "atlas.pdf", "size": 500_000_000, "links": {"self": "https://zenodo.org/f/atlas.pdf"}},
        ]}
        got = sources.zenodo({"doi": "10.5281/zenodo.123"}, get_json=lambda url: record)
        self.assertEqual([c["url"] for c in got], ["https://zenodo.org/f/paper.pdf"])


class TestBrowserLoop(unittest.TestCase):
    PAGE = {"url": "https://doi.org/x", "status": 200, "title": "x", "text": "x",
            "links": [{"text": "PDF", "href": "https://pub/x.pdf"}], "html": ""}

    def test_stops_when_steps_change_nothing(self):
        fb = FakeBrowser({"https://doi.org/x": self.PAGE}, {})
        model = FakeLLM([{"action": "download", "link": 0, "role": "article-pdf"}] * 20)
        files, log = browser.run({"work_id": "doi:x"}, "https://doi.org/x", set(), model, fb, max_steps=25)
        self.assertEqual(model.calls, 4)
        self.assertIn("changed nothing", log[-1]["why"])

    def test_waits_once_on_429(self):
        calls, waits = [], []

        class RateLimited(FakeBrowser):
            def fetch(self, url):
                calls.append(url)
                return (429 if len(calls) == 1 else 404), None, b""

        fb = RateLimited({"https://doi.org/x": self.PAGE}, {})
        model = FakeLLM([{"action": "download", "link": 0, "role": "article-pdf"}])
        browser.run({"work_id": "doi:x"}, "https://doi.org/x", set(), model, fb, sleep=waits.append)
        self.assertEqual(calls, ["https://pub/x.pdf", "https://pub/x.pdf"])
        self.assertEqual(waits, [browser.RATE_LIMIT_WAIT_S])


class TestDownloadList(unittest.TestCase):
    def test_blocked_links_and_deepdyve(self):
        log = [{"tier": 2, "url": "https://europepmc.org/render?x", "status": 403},
               {"tier": 2, "url": "https://www.ebi.ac.uk/europepmc/webservices/rest/PMC1/fullTextXML", "status": 403},
               {"tier": 2, "url": "https://ok.org/a.pdf", "status": 200},
               {"tier": 3, "url": "https://pub/x.pdf", "status": 429}]
        self.assertEqual(agent.blocked_links(log), ["https://europepmc.org/render?x"])
        md = agent.download_list([{"work_id": "doi:x", "blocked": ["https://europepmc.org/render?x"],
                                   "deepdyve": {"title": "X", "url": "https://www.deepdyve.com/lp/x"}}])
        self.assertIn("- X (doi:x)", md)
        self.assertIn("  - DeepDyve: https://www.deepdyve.com/lp/x", md)


class TestWebCopies(unittest.TestCase):
    def test_takes_the_first_pdf_that_names_the_title(self):
        model = FakeLLM([])
        model.found = ["https://lab.edu/page.html", "https://lab.edu/other.pdf", "https://lab.edu/paper.pdf"]
        got = {"https://lab.edu/other.pdf": b"%PDF other", "https://lab.edu/paper.pdf": b"%PDF paper"}
        get = lambda url, **kw: (200, "application/pdf", got.get(url, b""), url)
        orig_verdict, orig_names = agent.verdict, agent.names_paper
        agent.verdict = lambda raw, role: (bool(raw), "article-pdf", "pdf ok")
        agent.names_paper = lambda raw, rec: (raw == b"%PDF paper", None, "test")
        try:
            log = []
            files = agent.web_copies({"title": "A paper"}, model, log, get)
        finally:
            agent.verdict, agent.names_paper = orig_verdict, orig_names
        self.assertEqual([f["url"] for f in files], ["https://lab.edu/paper.pdf"])
        self.assertEqual([e["url"] for e in log], ["https://lab.edu/other.pdf", "https://lab.edu/paper.pdf"])
        self.assertEqual(files[0]["via"], "websearch")

    def test_web_search_reads_citations_and_text(self):
        reply = {"choices": [{"message": {"content": "1. https://a.org/x.pdf.\n2. see https://b.org/y",
                 "annotations": [{"url_citation": {"url": "https://a.org/x.pdf"}}]}}], "usage": {"cost": 0.008}}
        m = llm.LLM(cap_usd=1, api_key="k", post=lambda payload: reply)
        self.assertEqual(m.web_search("q"), ["https://a.org/x.pdf", "https://b.org/y"])
        self.assertAlmostEqual(m.spent_usd, 0.008)


class TestStage(unittest.TestCase):
    def test_manifest_lists_bucket_keys(self):
        import argparse
        pdf = b"%PDF-1.4 paper"
        rec = {"work_id": "doi:10.1/x", "doi": "10.1/x", "title": "X", "aliases": ["doi:10.1/x"]}
        fake = lambda paper, **kw: {"status": "archived", "rec": rec, "resolved_by": "id given", "log": [],
                                    "files": [{"raw": pdf, "role": "article-pdf", "url": "https://x/x.pdf", "via": "test"}]}
        sent = []
        with tempfile.TemporaryDirectory() as tmp:
            a = argparse.Namespace(paper="doi:10.1/x", out=tmp, works=None, cap_usd=0.1, no_browser=True, upload=True,
                                   upload_id="u1", requested_by="test")
            self.assertEqual(agent.cmd_stage(a, archive=fake, upload=lambda d, out: sent.append(d.name) or ["k"]), 0)
            m = json.loads((Path(tmp) / "manifest.json").read_text())
        self.assertEqual(m["status"], "archived")
        self.assertTrue(m["upload"].endswith("/u1/"))
        self.assertEqual([f["role"] for f in m["files"]], ["article-pdf"])
        self.assertTrue(m["files"][0]["key"].startswith("inbox/"))
        self.assertEqual(sent, ["u1"])
        self.assertEqual(m["keys"], ["k"])

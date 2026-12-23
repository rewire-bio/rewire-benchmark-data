"""Title and id resolution against stand-ins for Crossref, OpenAlex, Europe PMC, arXiv and NCBI."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from kb.archive_agent import resolve  # noqa: E402
from kb.archive_agent.llm import ModelUnavailable  # noqa: E402

TITLE = "Genome language models for splicing"
ATOM = """<feed xmlns="http://www.w3.org/2005/Atom" xmlns:arxiv="http://arxiv.org/schemas/atom">
<entry><id>http://arxiv.org/abs/2601.01234v2</id><title>Genome language models
 for splicing</title><published>2026-01-05T00:00:00Z</published><author><name>Ada Lovelace</name></author>
<arxiv:doi>10.1000/SPLICE</arxiv:doi></entry>
<entry><id>http://arxiv.org/abs/hep-th/9901001</id><title>Old style id</title></entry></feed>"""


class Web:
    """Answers by host. Every URL asked for is kept in `asked`."""

    def __init__(self, **answers):
        self.answers, self.asked = answers, []

    def get_json(self, url):
        self.asked.append(url)
        for host, answer in self.answers.items():
            if host in url:
                return answer(url) if callable(answer) else answer
        return None

    def get(self, url, accept=None, delay=0):
        self.asked.append(url)
        return self.answers.get("arxiv_atom", (200, {}, ATOM.encode(), url))


CROSSREF = {
    "message": {
        "items": [
            {
                "title": [TITLE],
                "DOI": "10.1000/SPLICE",
                "issued": {"date-parts": [[2026, 3, 9]]},
                "author": [{"family": "Lovelace"}],
                "container-title": ["Journal of Genomes"],
                "type": "journal-article",
            },
            {"title": [], "DOI": "10.1000/untitled"},
            {"title": ["No DOI"]},
        ]
    }
}
OPENALEX = {
    "results": [
        {
            "title": TITLE,
            "doi": "https://doi.org/10.1000/SPLICE",
            "ids": {"pmcid": "https://www.ncbi.nlm.nih.gov/pmc/articles/7654321"},
            "publication_year": 2026,
            "authorships": [{"author": {"display_name": "Ada Lovelace"}}, {"author": {}}],
            "primary_location": {"source": {"display_name": "Journal of Genomes"}},
            "type": "article",
        }
    ]
}
EUROPEPMC = {
    "resultList": {
        "result": [
            {
                "title": TITLE + ".",
                "doi": "10.1000/SPLICE",
                "pmcid": "PMC7654321",
                "pubYear": "2026",
                "authorString": "Lovelace A, Byron G.",
                "journalTitle": "Journal of Genomes",
            }
        ]
    }
}


class SearchesAndResolution(unittest.TestCase):
    def test_each_search_reads_its_service(self):
        web = Web(crossref=CROSSREF, openalex=OPENALEX, europepmc=EUROPEPMC)
        (hit,) = resolve.crossref_search(TITLE, web.get_json)
        self.assertEqual(
            (hit["doi"], hit["date"], hit["authors"], hit["venue"]),
            ("10.1000/splice", "2026-03-09", ["Lovelace"], "Journal of Genomes"),
        )
        (hit,) = resolve.openalex_search("", web.get_json, filters="publication_year:2026")
        self.assertEqual((hit["doi"], hit["pmcid"], hit["authors"]), ("10.1000/splice", "PMC7654321", ["Lovelace", ""]))
        self.assertIn("per-page=8&filter=publication_year:2026", web.asked[-1])
        (hit,) = resolve.europepmc_search("x", web.get_json)
        self.assertEqual((hit["pmcid"], hit["year"], hit["authors"]), ("PMC7654321", 2026, ["Lovelace", "Byron"]))
        (hit,) = resolve.arxiv_search("x", web.get)
        self.assertEqual(
            (hit["arxiv"], hit["doi"], hit["title"], hit["authors"]),
            ("2601.01234", "10.1000/splice", TITLE, ["Lovelace"]),
        )
        self.assertEqual(resolve.arxiv_search("x", Web(arxiv_atom=(503, {}, b"", "")).get), [])
        self.assertEqual(resolve.arxiv_search("x", Web(arxiv_atom=(200, {}, b"<broken", "")).get), [])
        self.assertEqual(resolve.crossref_search(TITLE, Web().get_json), [])
        self.assertIsNone(resolve.pmc_id("not an id"))

    def test_work_ids_prefer_a_journal_doi_then_arxiv_then_pmc(self):
        self.assertEqual(
            resolve.work_id({"arxiv": "2601.01234", "doi": "10.48550/arxiv.2601.01234"}), "arxiv:2601.01234"
        )
        self.assertEqual(resolve.work_id({"arxiv": "2601.01234"}), "arxiv:2601.01234")
        self.assertEqual(resolve.work_id({"pmcid": "PMC7654321"}), "pmc:PMC7654321")
        self.assertIsNone(resolve.work_id({}))

    def test_a_title_is_resolved_across_the_services_into_one_record(self):
        web = Web(crossref=CROSSREF, openalex=OPENALEX, europepmc=EUROPEPMC)
        record, how = resolve.resolve(TITLE, get_json=web.get_json, get=web.get)
        self.assertIn("title match", how)
        self.assertEqual(
            (record["doi"], record["pmcid"], record["arxiv"], record["year"]),
            ("10.1000/splice", "PMC7654321", "2601.01234", 2026),
        )
        self.assertEqual(sorted(set(record["via"])), ["arxiv", "crossref", "europepmc", "openalex"])
        self.assertFalse(any("idconv" in url for url in web.asked))

    def test_a_request_by_id_is_looked_up_and_given_its_pmc_id(self):
        idconv = {
            "records": [{"doi": "10.1000/OTHER", "pmcid": "PMC1"}, {"doi": "10.1000/SPLICE", "pmcid": "PMC7654321"}]
        }
        web = Web(europepmc={"resultList": {"result": []}}, crossref={"message": {"title": [TITLE]}}, idconv=idconv)
        record, how = resolve.resolve("10.1000/splice", get_json=web.get_json, get=web.get)
        self.assertEqual(how, "id given (doi)")
        self.assertEqual(
            (record["title"], record["pmcid"], record["aliases"]), (TITLE, "PMC7654321", ["pmc:PMC7654321"])
        )
        self.assertEqual(resolve.add_pmcid(dict(record), web.get_json)["aliases"], ["pmc:PMC7654321"])

        web = Web(europepmc=EUROPEPMC)
        record, how = resolve.resolve("PMC7654321", get_json=web.get_json, get=web.get)
        self.assertEqual((how, record["title"], record["doi"]), ("id given (pmc)", TITLE + ".", "10.1000/splice"))

        web = Web()
        record, how = resolve.resolve("arXiv:2601.01234", get_json=web.get_json, get=web.get)
        self.assertEqual((how, record["title"], record["arxiv"]), ("id given (arxiv)", TITLE, "2601.01234"))

    def test_a_research_square_doi_is_tried_with_its_version(self):
        asked = []

        def get_json(url):
            asked.append(url)
            return {"message": {"title": ["Versioned preprint"]}} if url.endswith("/v1") else None

        record = resolve.lookup_ids(
            {"kind": "doi", "value": "10.21203/rs.3.rs-1", "work_id": "doi:10.21203/rs.3.rs-1"}, get_json
        )
        self.assertEqual(record["title"], "Versioned preprint")
        self.assertEqual(sum("crossref" in url for url in asked), 2)


class ChoosingWithAModel(unittest.TestCase):
    def records(self):
        # The article and a later correction carry one title; only a model can tell them apart.
        title = "Splicing models of the genome"
        return [
            {"title": title, "titles": [title], "year": 2025, "type": "journal-article", "work_id": "doi:10.1/a"},
            {"title": title, "titles": [title], "year": 2026, "type": "correction", "work_id": "doi:10.1/b"},
        ]

    def llm(self, reply):
        class Model:
            available = True

            def ask_json(self, system, user):
                if isinstance(reply, Exception):
                    raise reply
                return reply

        return Model()

    def test_the_model_breaks_a_tie_declines_or_is_unavailable(self):
        request = "Splicing models of the genome"
        self.assertEqual(
            resolve.choose(request, self.records(), self.llm({"choice": 1, "why": "asked for the correction"})),
            (self.records()[1], "model: asked for the correction"),
        )
        record, how = resolve.choose(request, self.records(), self.llm({"choice": None, "why": "unsure"}))
        self.assertEqual((record, how), (self.records()[0], "title match 1.00, model declined (unsure)"))
        record, how = resolve.choose(request, self.records(), self.llm(ModelUnavailable("no key")))
        self.assertEqual(record, self.records()[0])
        self.assertIn("model not used (no key)", how)
        loose = "Splicing models of a genome"
        self.assertIn("none: model found no match", resolve.choose(loose, self.records(), self.llm({"choice": 9}))[1])
        self.assertIn(
            "none: best title match", resolve.choose(loose, self.records(), self.llm(ModelUnavailable("off")))[1]
        )
        self.assertIn("no model to decide", resolve.choose(loose, self.records())[1])
        record, how = resolve.choose(request, self.records())
        self.assertEqual(record, self.records()[0])
        self.assertRegex(how, r"title match 1\.00, runner-up \d\.\d\d, no model")

    def test_hits_keep_the_earliest_year_and_a_record_with_two_titles_joins_two_papers(self):
        hits = [
            {"doi": "10.1000/a", "title": "First title of the work", "via": "crossref", "year": 2026},
            {"doi": "10.1101/b", "title": "Second title of the work", "via": "openalex", "year": 2025},
            {"doi": "10.1000/c", "title": "First title of the work", "via": "europepmc", "year": 2024},
            {"doi": "10.1000/c", "title": "Second title of the work", "via": "crossref", "year": 2023},
        ]
        merged = resolve.merge(hits)
        # The two journal articles stay apart; the preprint goes with the one that shares its title.
        self.assertEqual([(r["doi"], r["aliases"]) for r in merged], [("10.1000/c", ["doi:10.1101/b"]), ("10.1000/a", [])])
        self.assertEqual(len(resolve.merge(hits[:2])), 2)
        self.assertEqual([r["year"] for r in resolve._records(hits)], [2026, 2025, 2023])


if __name__ == "__main__":
    unittest.main()

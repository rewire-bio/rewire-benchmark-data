from __future__ import annotations

import json
from pathlib import Path

from kb.pipeline.agent.archival import copies, identity, pages
from kb.pipeline.agent.archival.web import Web
from kb.pipeline.agent.archival.workspace import Workspace
from kb.pipeline.tests.archival_fixtures import (
    BOT_PAGE,
    article_pdf,
    as_json,
    fake_fetch,
    jats,
    landing_page,
    make_pdf,
)

TITLE = "Deep learning predicts splicing from primary sequence in many tissues"
DOI = "10.1016/j.cell.2019.01.001"
PAPER = identity.Paper(TITLE, DOI, aliases=["10.1101/2018.01.01.000001"])


# --- web: record and replay ---------------------------------------------------------------------


def test_web_records_lasting_answers_and_replays_them(tmp_path: Path) -> None:
    routes = {"https://a.org/x": (200, b"hello"), "https://a.org/busy": (429, b"slow down")}
    rec = Web(live=fake_fetch(routes), tape=tmp_path)
    assert rec.get("https://a.org/x").body == b"hello"
    assert rec.get("https://a.org/busy").status == 429
    assert rec.get("https://a.org/gone").status == 404
    replay = Web(tape=tmp_path)
    again = replay.get("https://a.org/x")
    assert (again.status, again.body, again.note) == (200, b"hello", "replayed")
    assert replay.get("https://a.org/gone").status == 404  # a lasting 404 is kept
    missing = replay.get("https://a.org/busy")  # a rate limit is not kept
    assert (missing.status, missing.note, missing.ok) == (None, "not recorded", False)
    assert [e["note"] for e in replay.log] == ["replayed", "replayed", "not recorded"]


def test_web_json_and_legacy_shape() -> None:
    web = Web(live=fake_fetch({"https://api/x": as_json({"a": 1}), "https://api/bad": (200, b"{no")}))
    assert web.get_json("https://api/x") == {"a": 1}
    assert web.get_json("https://api/bad") is None
    assert web.get_json("https://api/none") is None
    assert web.legacy_get("https://api/x")[0] == 200
    assert Web().get("https://nowhere").note == "not recorded"


# --- identity -----------------------------------------------------------------------------------


def test_identity_by_doi_preprint_and_other_doi() -> None:
    assert identity.check(f"{TITLE}\ndoi: {DOI}", PAPER)[:2] == (True, None)
    ok, role, why = identity.check("Preprint. https://doi.org/10.1101/2018.01.01.000001 words", PAPER)
    assert (ok, role) == (True, "preprint") and "10.1101" in why
    assert identity.check("A review. doi:10.1038/s41586-020-0000-0", PAPER)[0] is False
    # Another DOI on the page (a citation) does not refuse the full title.
    assert identity.check(f"{TITLE} cites 10.1038/nature1", PAPER)[0] is True


def test_identity_by_title_supplement_and_versions() -> None:
    assert identity.check(TITLE.upper(), identity.Paper(TITLE))[0] is True
    assert identity.check("Deep learning", identity.Paper(TITLE))[0] is False
    assert identity.check("Supplementary Information for " + TITLE, PAPER)[2] == "a supplement, not the article"
    assert identity.check("   ", PAPER)[2] == "no readable text"
    assert identity.check("Hi there", identity.Paper("Gene maps"))[2] == "title too short to match without the DOI"
    rs = identity.Paper("x", "10.21203/rs.3.rs-11210923")
    assert identity.check("DOI 10.21203/rs.3.rs-11210923/v1", rs)[0] is True
    assert identity.unversioned("10.26434/chemrxiv-2023-vsmpx-v2") == "10.26434/chemrxiv-2023-vsmpx"


def test_identity_front_text_of_each_kind() -> None:
    pdf = identity.front_text(article_pdf(TITLE, DOI), "pdf")
    assert "Deep learning" in pdf
    assert identity.check(pdf, PAPER)[2] == f"names {DOI}"  # the DOI is split over two lines
    assert identity.front_text(b"not a pdf", "pdf") == ""
    xml = identity.front_text(jats(TITLE, DOI), "xml")
    assert DOI in xml and "word word" not in xml
    page = identity.front_text(landing_page(TITLE, DOI, "https://x/p.pdf"), "html")
    assert DOI in page


# --- pages --------------------------------------------------------------------------------------


def test_page_reads_meta_links_headings_and_parts() -> None:
    extra = '<a href="https://x.org/suppl/mmc1.xlsx">Table S1</a><a href="https://x.org/data">Supplementary data</a>'
    page = pages.parse(landing_page(TITLE, DOI, "/content/p.pdf", extra), "https://x.org/article/1")
    assert page.title.startswith("Deep learning")
    assert page.meta["citation_pdf_url"] == ["/content/p.pdf"]
    assert page.headings == [TITLE]
    assert [ln.href for ln in page.file_links()] == [
        "https://x.org/content/p.pdf",
        "https://x.org/suppl/mmc1.xlsx",
        "https://x.org/data",
    ]
    assert page.link(4).href == "https://x.org/about" and page.link(99) is None
    text = page.summary()
    assert "meta citation_doi" in text and "[2] Table S1" in text and "Other links: 1" in text
    assert "var x" not in page.text and not page.bot_check
    assert page.parts() == 1 and "Links 1 to 2 of 4" in page.all_links(0, 2)


def test_page_bot_check_and_long_text() -> None:
    assert pages.parse(BOT_PAGE, "https://x").bot_check
    assert "bot check" in pages.parse(BOT_PAGE, "https://x").summary()
    long = pages.parse(b"<p>" + b"word " * 2000 + b"</p><br><a title='t' href='https://y'></a>", "https://x")
    assert long.parts() == 7 and long.part(7).strip()
    assert long.links[0].text == "t"


# --- copies -------------------------------------------------------------------------------------


def test_copies_from_new_sources() -> None:
    routes = {
        f"{copies.IDCONV}?ids=10.1016%2Fj.cell.2019.01.001&format=json": as_json({"records": [{"pmcid": "PMC9"}]}),
        f"https://api.crossref.org/works/{DOI}": as_json(
            {
                "message": {
                    "link": [
                        {"URL": "https://pub/x.pdf", "content-type": "application/pdf", "content-version": "vor"},
                        {"URL": "https://pub/x.xml", "content-type": "text/xml", "content-version": "am"},
                        {"URL": "https://pub/s", "intended-application": "similarity-checking"},
                        {"URL": "https://pub/h", "content-type": "unspecified"},
                    ]
                }
            }
        ),
        f"https://api.openalex.org/works/doi:{DOI}": as_json(
            {
                "locations": [
                    {
                        "is_oa": True,
                        "pdf_url": "https://repo/a.pdf",
                        "landing_page_url": "https://repo/a",
                        "source": {"display_name": "Repo"},
                        "version": "acceptedVersion",
                    },
                    {"is_oa": False, "pdf_url": "https://closed/a.pdf"},
                    {"is_oa": True, "landing_page_url": "https://pub/x.pdf"},
                ]
            }
        ),
        f"https://api.semanticscholar.org/graph/v1/paper/DOI:{DOI}?fields=openAccessPdf": as_json(
            {"openAccessPdf": {"url": "https://s2/a.pdf"}}
        ),
    }
    web = Web(live=fake_fetch(routes))
    rec = {"doi": DOI}

    def broken(rec: dict, web: Web) -> list:
        raise ValueError("down")

    found, notes = copies.find(
        rec,
        web,
        (
            broken,
            copies.pmc_page,
            copies.crossref_links,
            copies.openalex_locations,
            copies.semantic_scholar,
            copies.doi_page,
        ),
    )
    urls = [c.url for c in found]
    assert urls == [
        "https://pmc.ncbi.nlm.nih.gov/articles/PMC9/",
        "https://pub/x.pdf",
        "https://pub/x.xml",
        "https://pub/h",
        "https://repo/a.pdf",
        "https://repo/a",
        "https://s2/a.pdf",
        f"https://doi.org/{DOI}",
    ]
    assert rec["pmcid"] == "PMC9" and notes == ["broken failed: ValueError: down"]
    assert [c.role for c in found[1:4]] == ["article-pdf", "article-xml", "article-html"]
    assert found[0].line(1).startswith("[c1] page page via pmc")


def test_copies_without_a_doi_and_with_nothing_found() -> None:
    web = Web(live=fake_fetch({}))
    for fn in (
        copies.crossref_links,
        copies.openalex_locations,
        copies.semantic_scholar,
        copies.doi_page,
        copies.pmc_page,
    ):
        assert fn({}, web) == []
    assert copies.pmc_page({"doi": DOI}, web) == []
    assert copies.semantic_scholar({"doi": DOI}, web) == []
    assert copies.doi_page({"doi": "10.48550/arXiv.1"}, web) == []
    assert copies.pmcid_for({"pmcid": "PMC1"}, web) == "PMC1"


def test_copies_legacy_sources_and_records(monkeypatch) -> None:
    from kb.archive_agent import resolve, sources

    monkeypatch.setattr(
        sources,
        "candidates",
        lambda rec, get_json: [
            {
                "url": "https://pmc-oa/x.pdf",
                "role_hint": "article-pdf",
                "via": "pmc-oa",
                "licence": "CC BY",
                "licence_evidence": "PMC OA",
            }
        ],
    )
    got = copies.legacy_copies({"doi": DOI}, Web())
    assert (got[0].url, got[0].licence, got[0].note) == ("https://pmc-oa/x.pdf", "CC BY", "PMC OA")
    hit = {"titles": [TITLE], "title": TITLE}
    monkeypatch.setattr(resolve, "crossref_search", lambda t, g: [])
    monkeypatch.setattr(resolve, "openalex_search", lambda t, g: [])
    monkeypatch.setattr(resolve, "europepmc_search", lambda q, g: [])
    monkeypatch.setattr(resolve, "arxiv_search", lambda q, g: [])
    monkeypatch.setattr(resolve, "merge", lambda hits: [{"titles": ["Other"], "title": "Other"}, hit])
    assert copies.records_for(TITLE, Web())[0] is hit
    monkeypatch.setattr(
        resolve, "lookup_ids", lambda req, g, h: {"doi": req["value"], "title": "T" if "j.cell" in req["value"] else ""}
    )
    assert copies.record_for_id(f"doi:{DOI}", Web()) == {"doi": DOI, "title": "T"}
    assert copies.records_for(f"https://doi.org/{DOI}", Web()) == [{"doi": DOI, "title": "T"}]
    assert copies.records_for("doi:10.1234/unknown", Web()) == []
    assert copies.record_for_id(TITLE, Web()) is None


# --- workspace ----------------------------------------------------------------------------------

REC = {
    "title": TITLE,
    "doi": DOI,
    "work_id": f"doi:{DOI}",
    "aliases": ["doi:10.1101/2018.01.01.000001"],
    "authors": ["Jaganathan", "Kyriazopoulou"],
    "year": 2019,
    "type": "journal-article",
}


def workspace(routes: dict, found: list | None = None, max_actions: int = 40) -> Workspace:
    cs = (
        found
        if found is not None
        else [
            copies.Copy("https://pub/landing", "page", "page", "doi"),
            copies.Copy("https://repo/a.pdf", "file", "article-pdf", "openalex"),
        ]
    )
    return Workspace(
        TITLE,
        Web(live=fake_fetch(routes)),
        max_actions=max_actions,
        find_copies=lambda rec, web: (list(cs), ["semantic_scholar failed: 429"]),
        records_for=lambda q, web, **kw: [REC, {**REC, "title": "Other", "work_id": "doi:10.1/other"}],
    )


def test_workspace_finds_chooses_and_keeps_the_article() -> None:
    pdf = article_pdf(TITLE, DOI)
    ws = workspace(
        {
            "https://pub/landing": (
                200,
                landing_page(TITLE, DOI, "https://pub/p.pdf", '<a href="https://pub/mmc1.xlsx">Table S1</a>'),
            ),
            "https://pub/p.pdf": (200, pdf),
            "https://pub/mmc1.xlsx": (200, b"PK\x03\x04" + b"x" * 30000),
        }
    )
    assert "Choose the paper first" in ws.fetch("c1", "article-pdf")
    assert "Choose the paper first" in ws.list_copies()
    found = ws.find_paper(TITLE)
    assert "[p1] Deep learning" in found and "[p2] Other" in found
    assert "No record" in ws.choose_paper("p9")
    text = ws.choose_paper("p1")
    assert "[c1] page page via doi" in text and "note: semantic_scholar failed" in text
    assert "no page is open" in ws.fetch("L3", "article-pdf")
    page = ws.open_page("c1")
    assert "meta citation_pdf_url: https://pub/p.pdf" in page
    assert "Kept as article-pdf" in ws.fetch("L1", "article-pdf")
    assert "Already tried https://pub/p.pdf: kept as article-pdf" in ws.fetch("https://pub/p.pdf", "article-pdf")
    assert "Kept as supplement" in ws.fetch("L2", "supplement")
    assert ws.have() == ["article-pdf", "supplement"]
    assert "tried: kept as article-pdf" not in ws.list_copies()  # the copy list tracks copies, not page links
    assert "Accepted" in ws.submit("done")
    assert ws.outcome == {"status": "archived", "note": "done"}


def test_workspace_refuses_wrong_paper_bot_pages_and_bad_targets() -> None:
    other = article_pdf("A completely different paper about protein folding kinetics", "10.1038/other")
    ws = workspace(
        {
            "https://repo/a.pdf": (200, other),
            "https://pub/landing": (200, BOT_PAGE),
            "https://pub/thin.html": (200, b"<html><body>short</body></html>"),
            "https://pub/pdf-at-page": (200, make_pdf(["x"])),
        }
    )
    ws.set_record(REC)
    ws._known.update(["https://pub/thin.html", "https://pub/pdf-at-page", "https://pub/missing"])
    assert "not this paper (names another DOI" in ws.fetch("c2", "article-pdf")
    assert "bot check" in ws.open_page("c1")
    assert "open_page it" in ws.fetch("https://pub/thin.html", "article-html")
    assert "is a PDF" in ws.open_page("https://pub/pdf-at-page")
    assert "did not open" in ws.open_page("https://pub/missing")
    assert "status 404" in ws.fetch("https://pub/missing", "article-pdf")
    assert "role must be" in ws.fetch("c2", "figure")
    assert "no copy c9" in ws.fetch("c9", "article-pdf")
    assert "has no link L99" in ws.fetch("L99", "article-pdf")
    assert "cannot read" in ws.fetch("somewhere", "article-pdf")
    assert "Refused: no full text" in ws.submit()
    assert ws.outcome is None


def test_workspace_give_up_rules_and_limits() -> None:
    ws = workspace({})
    assert "Refused: no paper chosen" in ws.submit()
    assert "verdict must be" in ws.give_up("maybe", "x")
    ws.set_record(REC)
    refused = ws.give_up("closed", "paywalled")
    assert "2 copies are untried" in refused and "[c2]" in refused
    assert "not a deposit" in ws.give_up("not_a_paper", "x")
    ws.fetch("c2", "article-pdf")
    ws.open_page("c1")
    assert ws.give_up("closed", "paywalled") == "Accepted. Stop now."
    deposit = workspace({}, found=[])
    deposit.set_record({**REC, "doi": "10.5281/zenodo.123", "type": "dataset"})
    assert deposit.give_up("not_a_paper", "a data deposit") == "Accepted. Stop now."
    assert deposit.outcome == {"status": "not_a_paper", "note": "a data deposit"}
    limited = workspace({}, max_actions=1)
    limited.set_record(REC)
    limited.list_copies()
    assert "Action limit (1) reached" in limited.open_page("c1")
    assert limited.give_up("closed", "ran out") == "Accepted. Stop now."


def test_every_tool_stops_at_the_action_limit_and_the_same_bytes_are_kept_once() -> None:
    spent = workspace({}, max_actions=0)
    spent.set_record(REC)
    calls = (
        lambda: spent.find_paper(TITLE),
        lambda: spent.choose_paper("p1"),
        lambda: spent.list_copies(),
        lambda: spent.open_page("c1"),
        lambda: spent.read_page(),
        lambda: spent.fetch("c2", "article-pdf"),
    )
    assert all("Action limit (0) reached" in call() for call in calls)
    pdf = article_pdf(TITLE, DOI)
    ws = workspace({"https://repo/a.pdf": (200, pdf), "https://mirror/a.pdf": (200, pdf)})
    ws.set_record(REC)
    ws._known.add("https://mirror/a.pdf")
    assert "there is no copy c9" in ws.open_page("c9")
    assert "Kept as article-pdf" in ws.fetch("c2", "article-pdf")
    assert ws.fetch("https://mirror/a.pdf", "article-pdf").startswith("Not kept: the same bytes are already kept.")
    assert len(ws.kept) == 1


def test_workspace_reading_pages_and_supplement_limit() -> None:
    ws = workspace({"https://pub/landing": (200, b"<p>" + b"word " * 1300 + b"</p><a href='https://a'>A</a>")})
    assert "No page is open" in ws.read_page()
    ws.set_record(REC)
    ws.open_page("c1")
    assert ws.read_page().startswith("Text, part 2 of 5")
    assert ws.read_page(part=9).startswith("Text, part 5 of 5")
    assert "Links 1 to 1 of 1" in ws.read_page(links_from=1)
    assert "No records found" in Workspace(TITLE, Web(), records_for=lambda q, w: []).find_paper(TITLE)
    from kb.pipeline.agent.archival import workspace as wmod
    from kb.pipeline.agent.archival.workspace import Kept

    ws.kept = [Kept(b"x", "supplement", "u", "u", "") for _ in range(wmod.MAX_SUPPLEMENTS)]
    assert "that is the limit" in ws.fetch("c2", "supplement")


# --- the agent task, driven by a scripted model -------------------------------------------------

from kb.pipeline.agent.archival import task as archival_task  # noqa: E402
from kb.pipeline.agent.harness import Runner  # noqa: E402
from kb.pipeline.tests.test_agent import plain_server, result, scripted  # noqa: E402, F401


def agent_runner(tmp_path: Path, calls: list[tuple[str, dict]], end=None) -> Runner:
    return Runner(tmp_path / "cache", 1.0, "anthropic", "claude-haiku-5-5", query=scripted(calls, end or result()))


ROUTES = {
    "https://pub/landing": (200, landing_page(TITLE, DOI, "https://pub/p.pdf")),
    "https://pub/p.pdf": (200, article_pdf(TITLE, DOI)),
}


def test_agent_archives_a_paper_by_title(tmp_path: Path) -> None:
    calls = [
        ("find_paper", {"query": TITLE}),
        ("choose_paper", {"record": "p1"}),
        ("list_copies", {}),
        ("open_page", {"target": "c1"}),
        ("read_page", {"links_from": 1}),
        ("fetch", {"target": "L1", "role": "article-pdf"}),
        ("submit", {"note": "version of record"}),
    ]
    ws = workspace(ROUTES)
    got = archival_task.archive(TITLE, agent_runner(tmp_path, calls), ws.web, workspace=ws)
    assert got.status == "archived" and got.record["work_id"] == f"doi:{DOI}"
    assert [f["role"] for f in got.files] == ["article-pdf"] and got.files[0]["raw"].startswith(b"%PDF")
    assert [c["tool"] for c in got.calls] == [c[0] for c in calls]
    row = got.row()
    assert row["files"][0]["url"] == "https://pub/p.pdf" and "raw" not in row["files"][0]
    assert '"status": "archived"' in archival_task.dumps(got)
    # The same task again is replayed from the cache: the decision, not the bytes.
    again = archival_task.archive(TITLE, agent_runner(tmp_path, []), ws.web, workspace=workspace(ROUTES))
    assert again.status == "archived" and again.files[0]["sha256"] == got.files[0]["sha256"]


def test_agent_gives_up_only_after_trying_every_copy(tmp_path: Path) -> None:
    calls = [
        ("give_up", {"verdict": "closed", "reason": "paywall"}),  # refused: copies untried
        ("fetch", {"target": "c2", "role": "article-pdf"}),
        ("open_page", {"target": "c1"}),
        ("give_up", {"verdict": "closed", "reason": "paywall"}),
        ("submit", {}),  # after the outcome: ignored
    ]
    ws = workspace({})
    ws.set_record(REC)
    got = archival_task.archive(TITLE, agent_runner(tmp_path, calls), ws.web, workspace=ws)
    assert (got.status, got.note, got.files) == ("closed", "paywall", [])


def test_agent_that_never_finishes_is_unfinished(tmp_path: Path) -> None:
    ws = workspace({})
    got = archival_task.archive(TITLE, agent_runner(tmp_path, [("list_copies", {})]), ws.web, workspace=ws)
    assert got.status == "unfinished" and got.record is None


def test_agent_starts_from_the_record_of_an_id(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(archival_task.copies, "record_for_id", lambda request, web: dict(REC))
    seen: list = []
    ws = workspace(ROUTES)

    def runner_seeing_prompt() -> Runner:
        query = scripted([("fetch", {"target": "c2", "role": "article-pdf"})], result())

        async def wrapped(prompt: str, options):
            seen.append(prompt)
            async for m in query(prompt, options):
                yield m

        return Runner(tmp_path / "c", 1.0, "anthropic", "claude-haiku-5-5", query=wrapped)

    got = archival_task.archive(f"doi:{DOI}", runner_seeing_prompt(), ws.web, workspace=ws)
    assert "its record is chosen: doi:10.1016/j.cell.2019.01.001" in seen[0] and "[c1] page" in seen[0]
    assert got.status == "unfinished"


# --- cases, the fixed policy and the run command ------------------------------------------------

from kb.pipeline.agent.archival import cases as case_sets  # noqa: E402
from kb.pipeline.agent.archival import cli as archival_cli  # noqa: E402
from kb.pipeline.agent.archival import policy  # noqa: E402


def test_case_sets_load_and_split() -> None:
    hard = case_sets.cases(["hard"], "all")
    assert {c["group"] for c in hard} == {"closed-18dec", "deposit", "malformed-id"}
    assert len(hard) == 18 + 49 + 7
    reg = case_sets.cases(["regression"], "test")
    assert reg and all(c["split"] == "test" and c["expect"] == "archived" for c in reg)
    assert case_sets.cases(["nothing"]) == []


def test_scores_every_expectation() -> None:
    row = {
        "status": "archived",
        "files": [{"role": "article-pdf"}],
        "record": {"work_id": "doi:a", "aliases": ["doi:b"]},
    }
    archived = {"id": "x", "expect": "archived", "work_ids": ["doi:B"]}
    assert case_sets.score(archived, row)["right"] is True
    wrong = case_sets.score({**archived, "work_ids": ["doi:c"]}, row)
    assert (wrong["right"], wrong["wrong_files"]) == (False, 1)
    anyc = {"id": "y", "expect": "any", "work_ids": []}
    assert case_sets.score(anyc, {"status": "closed"})["right"] is True
    assert case_sets.score(anyc, {"status": "not_found"})["right"] is False
    assert case_sets.score({"id": "z", "expect": "not_a_paper"}, {"status": "not_a_paper"})["right"] is True
    supp_only = {**row, "files": [{"role": "supplement"}]}
    assert case_sets.score(archived, supp_only)["full_text"] is False
    s = case_sets.summary([case_sets.score(archived, row), wrong])
    assert s["right"] == 0.5 and s["wrong_files"] == 1 and s["by_group"]["None/archived"]["cases"] == 2
    assert case_sets.summary([])["mean_actions"] == 0


def test_policy_baseline(tmp_path: Path) -> None:
    ws = workspace(
        {
            "https://pub/landing": (
                200,
                landing_page(TITLE, DOI, "https://pub/p.pdf", '<a href="https://pub/mmc1.xlsx">Table S1</a>'),
            ),
            "https://pub/p.pdf": (200, article_pdf(TITLE, DOI)),
            "https://pub/mmc1.xlsx": (200, b"PK\x03\x04" + b"x" * 30000),
        },
        found=[
            copies.Copy("https://repo/supp.zip", "file", "supplement", "pmc-oa"),
            copies.Copy("https://repo/a.pdf", "file", "article-pdf", "openalex"),
            copies.Copy("https://pub/missing", "page", "page", "openalex"),
            copies.Copy("https://pub/landing", "page", "page", "doi"),
        ],
    )
    got = policy.run(TITLE, ws.web, workspace=ws)
    assert got.status == "archived" and sorted(f["role"] for f in got.files) == ["article-pdf", "supplement"]
    closed = policy.run(TITLE, Web(), workspace=workspace({}))
    assert closed.status == "closed" and closed.files == []
    none = policy.run(TITLE, Web(), workspace=Workspace(TITLE, Web(), records_for=lambda q, w: []))
    assert none.status == "not_found"
    deposit = workspace({}, found=[])
    deposit.set_record({**REC, "doi": "10.5281/zenodo.1"})
    assert policy.run("doi:10.5281/zenodo.1", Web(), workspace=deposit).status == "not_a_paper"


def test_run_command_scores_cases(tmp_path: Path, monkeypatch) -> None:
    hard = [
        {
            "id": "doi:a",
            "request": TITLE,
            "split": "dev",
            "set": "hard",
            "group": "g",
            "expect": "archived",
            "work_ids": [f"doi:{DOI}"],
        },
        {"id": "doi:b", "request": "boom", "split": "dev", "set": "hard", "group": "g", "expect": "closed"},
        {"id": "doi:c", "request": "other", "split": "dev", "set": "hard", "group": "h", "expect": "closed"},
    ]
    monkeypatch.setattr(case_sets, "cases", lambda sets, split: hard)
    calls = [
        ("find_paper", {"query": TITLE}),
        ("choose_paper", {"record": "p1"}),
        ("fetch", {"target": "c2", "role": "article-pdf"}),
        ("submit", {}),
    ]

    real_archive = archival_task.archive

    def fake_archive(request, runner, web, max_actions, system, fast):
        if request == "boom":
            raise RuntimeError("broken case")
        ws = workspace({"https://repo/a.pdf": (200, article_pdf(TITLE, DOI))})
        return real_archive(request, runner, ws.web, workspace=ws)

    monkeypatch.setattr(archival_cli.archival_task, "archive", fake_archive)
    made: list = []

    def runner_for(cache, cap, provider, model, max_turns):
        made.append((provider, model, max_turns))
        return agent_runner(tmp_path, calls)

    system = tmp_path / "variant.md"
    system.write_text("You archive papers.")
    out = tmp_path / "run"
    code = archival_cli.main(
        [
            "run",
            "--model",
            "m",
            "--tape",
            str(tmp_path / "tape"),
            "--out",
            str(out),
            "--group",
            "g",
            "--system",
            str(system),
        ],
        runner_for=runner_for,
    )
    assert code == 0 and made == [("local", "m", 40)]
    summary = json.loads((out / "summary.json").read_text())
    assert summary["cases"] == 2 and summary["right"] == 0.5
    rows = [json.loads(x) for x in (out / "results.jsonl").read_text().splitlines()]
    assert rows[1]["status"] == "error" and "broken case" in rows[1]["note"]


def test_run_command_stops_at_the_spend_cap(tmp_path: Path, monkeypatch) -> None:
    from kb.pipeline.agent.harness import BudgetExceeded

    def capped(*a, **k):
        raise BudgetExceeded("cap")

    monkeypatch.setattr(archival_cli.archival_task, "archive", capped)
    summary = archival_cli.run_cases([{"id": "a", "request": "x", "expect": "closed"}], object(), Web, tmp_path, 5)
    assert summary["cases"] == 0


def test_run_command_without_a_model_runs_the_policy(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(case_sets, "cases", lambda sets, split: [{"id": "a", "request": "x", "expect": "closed"}])
    monkeypatch.setattr(
        policy, "run", lambda request, web, max_actions: archival_task.Result(request, "closed", None, [], "", 3)
    )
    assert archival_cli.main(["run", "--tape", str(tmp_path / "t"), "--out", str(tmp_path / "o")]) == 0
    assert json.loads((tmp_path / "o" / "summary.json").read_text())["right"] == 1.0


def test_preprint_copies_html_supplements_and_same_page_links() -> None:
    preprint_url = "https://www.biorxiv.org/content/10.1101/2025.06.26.661135v1.full.pdf"
    ws = workspace(
        {
            preprint_url: (200, article_pdf(TITLE, None)),
            "https://pub/supp.html": (200, b"<html><body>" + b"word " * 9000 + b"</body></html>"),
        }
    )
    ws.set_record(REC)
    ws._known.update([preprint_url, "https://pub/supp.html"])
    assert "Kept as preprint" in ws.fetch(preprint_url, "article-pdf")
    assert "a web page, not a supplementary file" in ws.fetch("https://pub/supp.html", "supplement")
    on_server = workspace({preprint_url: (200, article_pdf(TITLE, None))})
    on_server.set_record({**REC, "doi": "10.1101/2025.06.26.661135"})
    on_server._known.add(preprint_url)
    assert "Kept as article-pdf" in on_server.fetch(preprint_url, "article-pdf")
    page = pages.parse(
        b'<a href="#SD2">Data S1</a><a href="https://x.org/a#top">Top</a><a href="https://x.org/b#f">B</a>',
        "https://x.org/a#here",
    )
    assert [ln.href for ln in page.links] == ["https://x.org/b"]


def test_data_deposits_are_looked_up_in_datacite(monkeypatch) -> None:
    from kb.archive_agent import resolve

    monkeypatch.setattr(resolve, "lookup_ids", lambda req, g, h: {"doi": req["value"], "title": ""})
    web = Web(
        live=fake_fetch(
            {
                "https://api.datacite.org/dois/10.7910/dvn/yup2g5": as_json(
                    {
                        "data": {
                            "attributes": {
                                "titles": [{"title": "eQTL data"}],
                                "types": {"resourceTypeGeneral": "Dataset"},
                                "publicationYear": 2025,
                            }
                        }
                    }
                )
            }
        )
    )
    rec = copies.record_for_id("doi:10.7910/dvn/yup2g5", web)
    assert (rec["title"], rec["type"], rec["year"]) == ("eQTL data", "dataset", 2025)
    assert copies.record_for_id("doi:10.7910/dvn/none", web) is None
    ws = Workspace("doi:10.7910/dvn/yup2g5", web, find_copies=lambda rec, web: ([], []))
    assert policy.run("doi:10.7910/dvn/yup2g5", web, workspace=ws).status == "not_a_paper"


def test_fast_path_settles_plain_cases_without_the_model(tmp_path: Path) -> None:
    never = Runner(tmp_path / "c", 1.0, "anthropic", "claude-haiku-5-5", query=None)  # would fail if called
    ws = workspace(ROUTES)
    got = archival_task.archive(TITLE, never, ws.web, workspace=ws, fast=True)
    assert got.status == "archived" and got.files[0]["role"] == "article-pdf" and got.calls == []
    none = Workspace(TITLE, Web(), records_for=lambda q, w: [])
    assert archival_task.archive(TITLE, never, Web(), workspace=none, fast=True).status == "not_found"


def test_fast_path_hands_the_rest_to_the_agent(tmp_path: Path) -> None:
    other = "https://elsewhere/a.pdf"
    ws = workspace({other: (200, article_pdf(TITLE, DOI))})
    ws._known.add(other)
    seen: list = []
    query = scripted([("fetch", {"target": other, "role": "article-pdf"}), ("submit", {})], result())

    async def wrapped(prompt: str, options):
        seen.append(prompt)
        async for m in query(prompt, options):
            yield m

    runner = Runner(tmp_path / "c", 1.0, "anthropic", "claude-haiku-5-5", query=wrapped)
    got = archival_task.archive(TITLE, runner, ws.web, workspace=ws, fast=True)
    assert got.status == "archived" and got.calls[0]["tool"] == "fetch"
    assert "tried: no file (status 404)" in seen[0] and "tried: page did not open" in seen[0]


def test_page_summary_leaves_out_reference_tags() -> None:
    refs = "".join(f'<meta name="citation_reference" content="ref {i}">' for i in range(200))
    page = pages.parse(
        f"<html><head>{refs}<meta name='citation_doi' content='{DOI}'></head></html>".encode(), "https://x"
    )
    assert list(page.meta) == ["citation_doi"]


# --- round 1: guards from the first local-model transcripts (21 Dec) ---------------------------


def test_a_tried_url_is_not_fetched_or_opened_again() -> None:
    ws = workspace({"https://pub/landing": (200, BOT_PAGE)})
    ws.set_record(REC)
    ws.fetch("c2", "article-pdf")
    calls = len(ws.web.log)
    again = ws.fetch("https://repo/a.pdf", "article-pdf")
    assert "Already tried https://repo/a.pdf: no file (status 404)" in again and len(ws.web.log) == calls
    ws.open_page("c1")
    assert "Already opened" in ws.open_page("c1")
    # A page that opened can still be kept as the full text itself.
    assert "Already tried" not in ws.fetch("c1", "article-html")


def test_urls_must_come_from_the_tools() -> None:
    ws = workspace(
        {
            "https://pub/landing": (200, landing_page(TITLE, DOI, "https://pub/p.pdf")),
            "https://pub/p.pdf": (200, article_pdf(TITLE, DOI)),
        }
    )
    ws.set_record(REC)
    assert "not a URL the tools have shown" in ws.fetch("https://science.sciencemag.org/made/up.pdf", "article-pdf")
    assert "not a URL the tools have shown" in ws.open_page("https://search.crossref.org/x")
    ws.open_page("c1")
    assert "Kept as article-pdf" in ws.fetch("https://pub/p.pdf", "article-pdf")  # from the page's meta tag


def test_searches_are_limited() -> None:
    ws = workspace({})
    for _ in range(3):
        assert "[p" in ws.find_paper(TITLE)
    assert "Search limit (3) reached" in ws.find_paper("another wording")


def test_an_id_request_stays_on_its_work() -> None:
    ws = workspace({})
    ws.request = f"doi:{DOI}"
    ws.set_record(REC)
    ws.find_paper(TITLE)
    assert "The request names doi:10.1016/j.cell.2019.01.001" in ws.choose_paper("p2")
    assert ws.rec["work_id"] == f"doi:{DOI}"
    assert "Chose" in ws.choose_paper("p1")
    loose = workspace({})  # a title request may choose any record
    loose.find_paper(TITLE)
    assert "Chose doi:10.1/other" in loose.choose_paper("p2")


def test_an_id_request_takes_the_copies_of_its_preprint() -> None:
    preprint = {**REC, "work_id": "doi:10.1101/2018.01.01.000002", "doi": "10.1101/2018.01.01.000002", "aliases": []}
    ws = Workspace(
        f"doi:{DOI}",
        Web(live=fake_fetch({"https://biorxiv/p.pdf": (200, article_pdf(TITLE, preprint["doi"]))})),
        records_for=lambda q, w: [preprint],
        find_copies=lambda rec, web: (
            [copies.Copy("https://biorxiv/p.pdf", "file", "preprint", "biorxiv")]
            if rec["work_id"] == preprint["work_id"]
            else [],
            [],
        ),
    )
    ws.set_record(REC)
    ws.find_paper(TITLE)
    text = ws.choose_paper("p1")
    assert "another version of the requested work: its 1 copies are added" in text
    assert ws.rec["work_id"] == f"doi:{DOI}" and "doi:10.1101/2018.01.01.000002" in ws.rec["aliases"]
    assert "Kept as preprint" in ws.fetch("c1", "preprint")


# --- round 2: from the round 1 transcripts (21 Dec) ---------------------------------------------


def test_calls_after_finishing_are_refused_and_every_call_is_logged() -> None:
    ws = workspace({})
    ws.set_record(REC)
    ws.call("fetch", {"target": "c2"}, lambda: ws.fetch("c2", "article-pdf"))
    ws.call("open_page", {"target": "c1"}, lambda: ws.open_page("c1"))
    assert "Accepted" in ws.call("give_up", {"verdict": "closed"}, lambda: ws.give_up("closed", "403"))
    assert "Finished already (closed)" in ws.call("submit", {}, lambda: ws.submit())
    assert [s["tool"] for s in ws.steps] == ["fetch", "open_page", "give_up", "submit"]
    assert ws.steps[0]["reply"].startswith("Not kept") and ws.steps[3]["reply"].startswith("Finished already")
    assert archival_task.finished(ws).row()["steps"] == ws.steps


def test_a_repeat_says_so_when_every_copy_is_tried() -> None:
    ws = workspace({})
    ws.set_record(REC)
    assert "Every listed copy" not in ws.fetch("c2", "article-pdf") + ws.fetch("c2", "article-pdf")
    ws.open_page("c1")
    assert "Every listed copy has been tried" in ws.fetch("c2", "article-pdf")
    assert "Every listed copy has been tried" in ws.open_page("c1")


def test_agent_steps_are_kept_with_the_answer(tmp_path: Path) -> None:
    calls = [("fetch", {"target": "c2", "role": "article-pdf"}), ("open_page", {"target": "c1"})]
    calls.append(("give_up", {"verdict": "closed", "reason": "403"}))
    ws = workspace({})
    ws.set_record(REC)
    got = archival_task.archive(TITLE, agent_runner(tmp_path, calls), ws.web, workspace=ws)
    assert [s["tool"] for s in got.steps] == ["fetch", "open_page", "give_up"]
    again = workspace({})
    again.set_record(REC)
    replayed = archival_task.archive(TITLE, agent_runner(tmp_path, calls), again.web, workspace=again)
    assert [s["tool"] for s in replayed.steps] == ["fetch", "open_page", "give_up"]


def test_ids_with_junk_are_repaired() -> None:
    assert copies.repaired_ids("doi:10.1038/s41592--024--02487--0-1f77b4.svg") == [
        "doi:10.1038/s41592-024-02487-0-1f77b4.svg",
        "doi:10.1038/s41592-024-02487-0-1f77b4",
        "doi:10.1038/s41592-024-02487-0",
    ]
    assert copies.repaired_ids("doi:10.3389/fmicb.2023.1331233/full") == ["doi:10.3389/fmicb.2023.1331233"]
    assert copies.repaired_ids("doi:10.1021/acs.jcim.5c02441.spr") == ["doi:10.1021/acs.jcim.5c02441"]
    assert copies.repaired_ids(f"doi:{DOI}") == [] and copies.repaired_ids(TITLE) == []


def test_a_repaired_id_finds_its_record(monkeypatch, tmp_path: Path) -> None:
    from kb.archive_agent import resolve

    good = "10.1021/acs.jcim.5c02441"
    monkeypatch.setattr(
        resolve, "lookup_ids", lambda req, g, h: {"doi": req["value"], "title": "CACHE" if req["value"] == good else ""}
    )
    web = Web(live=fake_fetch({}))
    rec = copies.record_for_id(f"doi:{good}.spr", web)
    assert (rec["doi"], rec["repaired_from"]) == (good, f"doi:{good}.spr")
    assert copies.record_for_id("doi:10.1234/mifst", web) is None
    seen: list = []
    query = scripted([("give_up", {"verdict": "closed", "reason": "403"})], result())

    async def wrapped(prompt: str, options):
        seen.append(prompt)
        async for m in query(prompt, options):
            yield m

    ws = Workspace(f"doi:{good}.spr", web, find_copies=lambda rec, web: ([], []))
    runner = Runner(tmp_path / "c", 1.0, "anthropic", "claude-haiku-5-5", query=wrapped)
    archival_task.archive(f"doi:{good}.spr", runner, web, workspace=ws)
    assert f"(the id repaired from doi:{good}.spr)" in seen[0]


def test_deposits_by_prefix_type_and_zenodo_api(monkeypatch) -> None:
    from kb.archive_agent import resolve

    assert copies.is_deposit({"doi": "10.57967/hf/2465"}) and copies.is_deposit({"type": "model"})
    assert not copies.is_deposit({"doi": DOI, "type": "journal-article"})
    monkeypatch.setattr(resolve, "lookup_ids", lambda req, g, h: {"doi": req["value"], "title": ""})
    zen = {"metadata": {"title": "LM-Design weights", "resource_type": {"type": "publication"}}}
    zen["metadata"]["publication_date"] = "2023-10-27"
    web = Web(live=fake_fetch({"https://zenodo.org/api/records/10046338": as_json(zen)}))
    rec = copies.record_for_id("doi:10.5281/zenodo.10046338", web)
    assert (rec["title"], rec["type"], rec["year"]) == ("LM-Design weights", "publication", "2023")
    assert copies.record_for_id("doi:10.5281/zenodo.1", web) is None
    ws = Workspace("doi:10.5281/zenodo.10046338", web, find_copies=lambda rec, web: ([], []))
    assert policy.run("doi:10.5281/zenodo.10046338", web, workspace=ws).status == "not_a_paper"


# --- evals: the vague set, the ledger and run diffs ---------------------------------------------


def test_vague_cases_and_same_title_versions() -> None:
    vague = case_sets.cases(["vague"], "all")
    assert {c["group"] for c in vague} == {"short-name", "typo", "plain", "truncated"}
    assert all(c["expect"] == "archived" and c["title"] and c["work_ids"] for c in vague)
    case = {"id": "v", "expect": "archived", "work_ids": ["doi:10.1/journal"], "title": TITLE}
    preprint = {"status": "archived", "files": [{"role": "preprint"}], "record": {"work_id": "doi:10.1101/x"}}
    assert case_sets.score(case, {**preprint, "record": {"work_id": "doi:10.1101/x", "title": TITLE}})["right"]
    other = case_sets.score(case, {**preprint, "record": {"work_id": "doi:10.1/o", "title": "Evaluating BindCraft"}})
    assert (other["right"], other["wrong_files"]) == (False, 1)


def test_rounds_are_kept_in_the_ledger_and_diffed(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(
        case_sets, "cases", lambda sets, split: [{"id": "a", "request": "x", "expect": "closed", "set": "hard"}]
    )
    monkeypatch.setattr(
        policy, "run", lambda request, web, max_actions: archival_task.Result(request, "closed", None, [], "", 3)
    )
    ledger = tmp_path / "ledger.jsonl"
    args = ["run", "--tape", str(tmp_path / "t"), "--out", str(tmp_path / "o"), "--ledger", str(ledger)]
    assert archival_cli.main(args) == 0 and not ledger.exists()  # no --round: no row
    assert archival_cli.main([*args, "--round", "r9", "--note", "try x", "--workers", "2"]) == 0
    row = json.loads(ledger.read_text())
    assert (row["round"], row["model"], row["right"], row["note"]) == ("r9", "none (fixed policy)", 1.0, "try x")
    assert row["by_group"] == {"hard/closed": 1.0} and len(row["code"]) == 12
    assert json.loads((tmp_path / "o" / "ledger-row.json").read_text()) == row
    assert archival_cli.code_version("a") != archival_cli.code_version("b")
    old, new = tmp_path / "old", tmp_path / "new"
    for d, rights in ((old, [True, False, True]), (new, [False, True, True])):
        d.mkdir()
        rows = [
            {"id": i, "right": r, "status": "archived" if r else "closed"} for i, r in zip("abc", rights, strict=True)
        ]
        (d / "scores.jsonl").write_text("\n".join(json.dumps(r) for r in rows) + "\n")
    assert archival_cli.diff(old, new) == ["LOSS a: archived -> closed", "WIN  b: closed -> archived"]
    assert archival_cli.main(["diff", str(old), str(new)]) == 0
    assert archival_cli.main(["diff", str(old), str(old)]) == 0


def test_policy_fetches_a_page_copy_that_is_a_pdf_and_always_ends() -> None:
    ws = workspace(
        {"https://pub/landing": (200, article_pdf(TITLE, DOI))},
        found=[copies.Copy("https://pub/landing", "page", "page", "doi")],
    )
    assert policy.run(TITLE, ws.web, workspace=ws).status == "archived"
    pdf_elsewhere = workspace(
        {"https://pub/landing": (200, article_pdf("Another paper entirely", "10.1/other"))},
        found=[copies.Copy("https://pub/landing", "page", "page", "doi")],
    )
    assert policy.run(TITLE, pdf_elsewhere.web, workspace=pdf_elsewhere).status == "closed"
    limited = workspace({}, max_actions=2)
    limited.set_record(REC)
    limited.actions = 1  # copies untried when the actions run out: closed all the same
    got = policy.run(TITLE, limited.web, workspace=limited)
    assert got.status == "closed"


def test_fast_path_leaves_a_vague_request_to_the_agent(tmp_path: Path) -> None:
    seen: list = []
    query = scripted(
        [("choose_paper", {"record": "p1"}), ("fetch", {"target": "c2", "role": "article-pdf"}), ("submit", {})],
        result(),
    )

    async def wrapped(prompt: str, options):
        seen.append(prompt)
        async for m in query(prompt, options):
            yield m

    ws = workspace({"https://repo/a.pdf": (200, article_pdf(TITLE, DOI))})
    ws.request = "the splicing paper, Jaganathan et al. 2019"
    runner = Runner(tmp_path / "c", 1.0, "anthropic", "claude-haiku-5-5", query=wrapped)
    got = archival_task.archive(ws.request, runner, ws.web, workspace=ws, fast=True)
    assert got.status == "archived" and got.calls[0]["tool"] == "choose_paper"
    assert "found no record with that exact title" in seen[0] and "[p1] Deep learning" in seen[0]
    assert ws.searches == 1
    # The fixed policy (no model) still takes the first hit.
    blind = workspace({"https://repo/a.pdf": (200, article_pdf(TITLE, DOI))})
    assert policy.run("the splicing paper", blind.web, workspace=blind).status == "archived"


# --- round 4: from the round 3 transcripts (21 Dec) ---------------------------------------------


def test_page_reads_are_limited_and_a_kept_full_text_says_submit() -> None:
    long_page = b"<p>" + b"word " * 3000 + b"</p><a href='https://pub/p.pdf'>PDF</a>"
    ws = workspace({"https://pub/landing": (200, long_page), "https://repo/a.pdf": (200, article_pdf(TITLE, DOI))})
    ws.set_record(REC)
    assert "You keep a full text" not in ws.open_page("c1")
    for _ in range(3):
        assert ws.read_page().startswith("Text, part")
    limited = ws.read_page()
    assert "Read limit reached" in limited and limited.endswith("try another copy.")
    assert "Links 1 to" in ws.read_page(links_from=1)  # links are not text: not limited
    kept = ws.fetch("c2", "article-pdf")
    assert "Kept as article-pdf" in kept and "then submit" in kept
    assert ws.read_page().endswith("submit.")
    fresh = workspace({"https://pub/landing": (200, long_page), "https://repo/a.pdf": (200, article_pdf(TITLE, DOI))})
    fresh.set_record(REC)
    fresh.fetch("c2", "article-pdf")
    assert fresh.open_page("c1").endswith("then submit.") and fresh.read_page().endswith("then submit.")


def test_a_long_round_can_be_split_into_shards(tmp_path: Path, monkeypatch) -> None:
    rows = [{"id": str(i), "request": "x", "expect": "closed", "set": "hard"} for i in range(5)]
    monkeypatch.setattr(case_sets, "cases", lambda sets, split: rows)
    seen: list = []

    def fake_run(request, web, max_actions):
        seen.append(request)
        return archival_task.Result(request, "closed", None, [], "", 1)

    monkeypatch.setattr(policy, "run", fake_run)
    ledger = tmp_path / "l.jsonl"
    args = ["run", "--tape", str(tmp_path / "t"), "--out", str(tmp_path / "o"), "--shard", "2/2"]
    assert archival_cli.main([*args, "--round", "r", "--ledger", str(ledger)]) == 0
    assert json.loads(ledger.read_text())["cases"] == 2 and json.loads(ledger.read_text())["shard"] == "2/2"


# --- round 5: searching by first author and year (21 Dec) ---------------------------------------


def test_citations_give_their_first_author_year_and_keywords() -> None:
    assert copies.cited("BEELINE (Pratapa et al. 2020), GRN inference benchmark") == (
        "Pratapa",
        2020,
        "BEELINE GRN inference benchmark",
    )
    assert copies.cited("GenePT, Chen and Zou, bioRxiv 2023") == ("Chen", 2023, "GenePT Zou")
    assert copies.cited("GEARS (Roohani, Huang, Leskovec), Nature Biotechnology")[:2] == ("Roohani", 0)
    assert copies.cited("the Evo 2 paper in Nature") == ("", 0, "Evo 2")
    assert copies.cited("SegmentNT, Nature Methods 2025") == ("", 2025, "SegmentNT")


def test_parts_of_works_are_not_records() -> None:
    assert copies.is_part({"doi": "10.7717/peerj.5692/table-3"}) and copies.is_part({"doi": "10.1017/x.sm001"})
    assert copies.is_part({"doi": "10.5194/acp-2018-376-rc1"}) and copies.is_part({"doi": "10.7554/elife.1.sa0"})
    assert copies.is_part({"doi": "10.1/x", "type": "component"})
    assert not copies.is_part({"doi": "10.1/x", "type": "component, journal-article"})
    assert not copies.is_part({"doi": DOI, "type": "journal-article"})


def test_records_by_author_and_year(monkeypatch) -> None:
    from kb.archive_agent import resolve

    urls: list = []
    beeline = {
        "title": "Benchmarking algorithms for gene regulatory network inference",
        "doi": "10.1038/s41592-019-0690-6",
    }

    def get_json(url, **_):
        urls.append(url)
        if "search=BEELINE+GRN" in url or "search=BEELINE%20GRN" in url:
            return {"results": []}
        return {"results": [{**beeline, "doi": "https://doi.org/" + beeline["doi"], "publication_year": 2020}]}

    web = Web()
    monkeypatch.setattr(web, "get_json", get_json)
    got = copies.records_for("BEELINE GRN", web, author="Pratapa", year=2020)
    assert got[0]["doi"] == beeline["doi"]
    assert "filter=raw_author_name.search:Pratapa,publication_year:2020" in urls[0] and len(urls) == 2
    assert "search=BEELINE&" in urls[1]  # the name-like word alone
    urls.clear()
    monkeypatch.setattr(web, "get_json", lambda url, **_: urls.append(url) or {"results": []})
    assert copies.records_for("gene networks", web, year=2020) == []
    assert urls[-1].endswith("filter=publication_year:2020") and "search=" not in urls[-1]
    assert resolve.openalex_search("x", lambda url: {"results": []}) == []


def test_code_searches_a_citation_by_author_and_year_before_the_agent(tmp_path: Path) -> None:
    seen: list = []
    query = scripted([("give_up", {"verdict": "not_found", "reason": "none"})], result())

    async def wrapped(prompt: str, options):
        seen.append(prompt)
        async for m in query(prompt, options):
            yield m

    asked: list = []

    def records_for(q, web, **kw):
        asked.append((q, kw))
        return [{**REC, "title": "Other", "work_id": "doi:10.1/other"}] if not kw else [REC]

    ws = Workspace(
        "SpliceAI, Jaganathan et al. 2019", Web(), records_for=records_for, find_copies=lambda r, w: ([], [])
    )
    runner = Runner(tmp_path / "c", 1.0, "anthropic", "claude-haiku-5-5", query=wrapped)
    archival_task.archive(ws.request, runner, ws.web, workspace=ws, fast=True)
    assert asked[1] == ("SpliceAI", {"author": "Jaganathan", "year": 2019})
    assert "records for SpliceAI author Jaganathan year 2019" in seen[0] and "[p2] Deep learning" in seen[0]
    assert ws.searches == 1
    tools = {t.name: t for t in archival_task.tools(ws)}
    assert tools["find_paper"].input_schema["required"] == ["query"]
    assert "No records found" in Workspace("x", Web(), records_for=lambda q, w, **kw: []).find_paper("x", "A", 2020)


def test_search_eval_counts_where_the_work_is_listed(tmp_path: Path, monkeypatch) -> None:
    cases_ = [
        {"id": "a", "request": "SpliceAI, Jaganathan et al. 2019", "work_ids": [f"doi:{DOI}"], "title": TITLE},
        {"id": "b", "request": TITLE, "work_ids": [f"doi:{DOI}"], "title": TITLE},
    ]
    other = {**REC, "title": "Other", "work_id": "doi:10.1/other", "aliases": []}
    monkeypatch.setattr(copies, "records_for", lambda q, web, **kw: [REC] if kw or q == TITLE else [other, other])
    got = archival_cli.search_eval(cases_, Web())
    assert got == {"cases": 2, "plain_found": 0.5, "plain_first": 0.5, "either_found": 1.0}
    monkeypatch.setattr(case_sets, "cases", lambda sets, split: cases_)
    assert archival_cli.main(["search-eval", "--tape", str(tmp_path)]) == 0


# --- round 6: from the round 5c transcripts (22 Dec) --------------------------------------------


def test_fast_path_settles_id_requests_in_code(tmp_path: Path, monkeypatch) -> None:
    never = Runner(tmp_path / "c", 1.0, "anthropic", "claude-haiku-5-5", query=None)  # would fail if called
    ws = workspace(ROUTES)
    ws.request = f"doi:{DOI}"
    got = archival_task.archive(ws.request, never, ws.web, workspace=ws, fast=True)
    assert got.status == "archived" and got.calls == []


def test_a_long_page_is_offered_as_the_full_text() -> None:
    article = b"<html><head><title>T</title></head><body><p>" + b"word " * 3000 + b"</p></body></html>"
    ws = workspace({"https://pub/landing": (200, article), "https://repo/a.pdf": (200, article_pdf(TITLE, DOI))})
    ws.set_record(REC)
    assert "keep it: fetch https://pub/landing as article-html" in ws.open_page("c1")
    short = workspace({"https://pub/landing": (200, landing_page(TITLE, DOI, "https://pub/p.pdf"))})
    short.set_record(REC)
    assert "as article-html" not in short.open_page("c1")


# --- round 7: from the round 6 transcripts (22 Dec) ---------------------------------------------


def test_a_chosen_paper_is_found_so_its_verdict_is_closed() -> None:
    ws = workspace({})
    for _ in range(3):
        ws.find_paper(TITLE)
    assert "give_up with not_found" in ws.find_paper("again")  # nothing chosen yet
    ws.choose_paper("p1")
    assert "searching again finds no new copies" in ws.find_paper("again")
    assert "so the paper was found" in ws.give_up("not_found", "no copy")
    ws.fetch("c2", "article-pdf")
    ws.open_page("c1")
    assert ws.give_up("closed", "403") == "Accepted. Stop now."
    nothing = Workspace("x", Web(), records_for=lambda q, w, **kw: [])
    assert nothing.give_up("not_found", "no record") == "Accepted. Stop now."


def test_policy_takes_the_page_itself_when_no_pdf_can_be_had() -> None:
    body = landing_page(TITLE, DOI, "https://pub/gone.pdf", "<p>" + "Full text of the article. " * 400 + "</p>")
    ws = workspace(
        {"https://pub/landing": (200, body)}, found=[copies.Copy("https://pub/landing", "page", "page", "doi")]
    )
    result = policy.run(TITLE, Web(), workspace=ws)
    assert result.status == "archived" and ws.have() == ["article-html"]


def test_a_case_without_work_ids_accepts_any_work_and_an_unresolved_id_is_said_so() -> None:
    assert case_sets.same_work({"record": {"work_id": "doi:a"}}, {"work_ids": []}) is True
    unresolved = Workspace("doi:10.1038/s41586-019-0000-0/full", Web(), records_for=lambda q, w: [])
    assert "an id that no service resolves" in archival_task.prompt_for(unresolved)


def test_each_package_runs_its_command_as_a_module(monkeypatch) -> None:
    import runpy

    import pytest

    for package, command in (
        ("kb.pipeline", "kb.pipeline.cli"),
        ("kb.pipeline.agent.archival", "kb.pipeline.agent.archival.cli"),
    ):
        monkeypatch.setattr(f"{command}.main", lambda: 7)
        with pytest.raises(SystemExit) as stop:
            runpy.run_module(package, run_name="__main__")
        assert stop.value.code == 7

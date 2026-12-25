import json
import random
import sys
import pytest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE))
import link_benchmark as benchmark  # noqa: E402
import link_match as match  # noqa: E402
import link_score as score  # noqa: E402
from link_catalogue import Catalogue  # noqa: E402
from link_store import Store, norm  # noqa: E402


def rec(id, kind, name, sources=(), links=(), **attributes):
    return {"id": id, "kind": kind, "name": name, "source_ids": list(sources), "attributes": attributes,
            "links": [{"relation": r, "target_id": t} for r, t in links]}


def write(path: Path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(r) + "\n" for r in records))


def make_store(tmp_path) -> Store:
    """Two papers. Both evaluate DNABERT-2 (held under two ids); paper A alone evaluates NewNet."""
    data = tmp_path / "data"
    write(data / "entities/sources.jsonl", [rec("src-a", "source", "Paper A on GUE"), rec("src-b", "source", "Paper B"),
                                            rec("src-a-supp", "source", "A supplement", links=[("companion_of", "src-a")])])
    write(data / "entities/models.jsonl", [
        rec("m-dnabert2", "model", "DNABERT-2", ["src-b"]), rec("m-dnabert2-dup", "model", "DNABERT-2 [4]", ["src-a"]),
        rec("m-newnet", "model", "NewNet", ["src-a"])])
    write(data / "entities/benchmarks.jsonl", [rec("b-gue", "benchmark", "GUE", ["src-page"])])
    write(data / "entities/datasets.jsonl", [rec("d-a", "dataset", "Promoters (Paper A)", ["src-a"])])
    write(data / "entities/protocols.jsonl", [rec("p-a", "protocol", "GUE promoters", ["src-a"], [("part_of", "b-gue")])])
    write(data / "entities/configurations.jsonl", [
        rec("c-a1", "configuration", "DNABERT-2 fine-tuned (Smith et al. 2025)", ["src-a"], [("configuration_of", "m-dnabert2-dup")]),
        rec("c-a2", "configuration", "NewNet", ["src-a"], [("configuration_of", "m-newnet")]),
        rec("c-b1", "configuration", "K562", ["src-b"], [("configuration_of", "m-dnabert2")]),
        rec("c-b2", "configuration", "DNABERT2 117M", ["src-b"], [("configuration_of", "m-dnabert2")])])
    evals = [rec("e-a1", "evaluation", "", ["src-a"], [("system", "c-a1"), ("assessment", "p-a"), ("data", "d-a")]),
             rec("e-a2", "evaluation", "", ["src-a"], [("system", "c-a2"), ("assessment", "p-a"), ("data", "d-a")]),
             rec("e-b1", "evaluation", "", ["src-b"], [("system", "c-b1")])]
    write(data / "evidence/evaluations/x.jsonl", evals)
    write(data / "evidence/results/x.jsonl", [
        rec("r-a1", "result", "", ["src-a", "src-a-supp"], [("evaluation", "e-a1")], source_locator="Table 1, row 'DNABERT-2', column 'MCC'"),
        rec("r-a1b", "result", "", ["src-a"], [("evaluation", "e-a1")], source_locator="Table 2, row 'DNABERT-2', column 'MCC'"),
        rec("r-a2", "result", "", ["src-a"], [("evaluation", "e-a2")], source_locator="Table 1, row 'NewNet', column 'MCC'"),
        rec("r-b1", "result", "", ["src-b"], [("evaluation", "e-b1")], source_locator="Table 3 row DNABERT2 117M")])
    return Store(tmp_path)


def test_norm_drops_citations():
    assert norm("Gena LM-base (Manzo et al. 2025) [19]") == "gena lm base"


def test_store_follows_links_and_merges_same_names(tmp_path):
    store = make_store(tmp_path)
    assert store.paper_of["src-a-supp"] == "src-a"
    truth = store.truth(store.results[0])
    assert truth == {"system": "m-dnabert2", "benchmark": "b-gue", "dataset": "d-a"}
    assert store.reach()["m-dnabert2"] == {"src-a", "src-b"}


def test_related_records(tmp_path):
    store = make_store(tmp_path)
    store.records["m-big"] = rec("m-big", "model", "NewNet-large 300M")
    store.records["m-fam"] = rec("m-fam", "model", "Other", links=[("family", "m-newnet")])
    assert store.related("m-newnet", "m-big") and store.related("m-fam", "m-newnet")
    assert not store.related("m-newnet", "m-dnabert2") and not store.related("m-newnet", "m-newnet")


def test_benchmark_items_status_and_dedup(tmp_path):
    store = make_store(tmp_path)
    sets = benchmark.build(store, tmp_path / "no-gold")
    items = {i["labels"][0]: i for s in ("dev", "test") for i in sets[s] if i["labels"]}
    assert len(sets["dev"]) + len(sets["test"]) == 3  # the two DNABERT-2 rows of paper A are one mention
    assert items["DNABERT-2"]["status"] == {"system": "existing", "benchmark": "existing", "dataset": "new"}
    assert items["NewNet"]["status"]["system"] == "new"
    assert benchmark.dump(sets["dev"]) == benchmark.dump(sets["dev"])


def test_catalogue_hides_the_papers_own_names(tmp_path):
    store = make_store(tmp_path)
    cat = Catalogue(store, store.reach())
    assert cat.lookup("system", "newnet", "src-a") == {}
    assert cat.lookup("system", "newnet", "src-b") == {"m-newnet": 1}
    assert cat.lookup("system", "dnabert 2", "src-a") == {"m-dnabert2": 1}
    assert cat.lookup("system", "k562", "src-a") == {}  # a configuration named after its data
    assert cat.lookup_squashed("system", "dnabert2 117m", "src-a") == {"m-dnabert2": 1}


def test_matchers_and_score(tmp_path):
    store = make_store(tmp_path)
    cat = Catalogue(store, store.reach())
    sets = benchmark.build(store, tmp_path / "no-gold")
    items = [i for s in ("dev", "test") for i in sets[s]]
    for name in ("exact-label", "phrase", "ranked", "whole-label", "label-start"):
        got = {i["labels"][0] if i["labels"] else "b": match.MATCHERS[name](i, cat) for i in items}
        assert got["DNABERT-2"]["system"] == "m-dnabert2", name
        assert got["NewNet"]["system"] is None, name
    assert match.ranked(next(i for i in items if i["labels"] == ["DNABERT-2", "MCC"]), cat)["benchmark"] == "b-gue"  # from the title
    assert match.always_new(items[0], cat) == {"system": None, "benchmark": None, "dataset": None}
    predictions = {i["id"]: match.ranked(i, cat) for i in items}
    papers = score.per_paper(items, predictions)
    assert papers["system"]["src-a"] == {"found": 1.0, "wrong": 0.0, "related": 0.0, "duplicate": 0.0, "merged": 0.0}
    swapped = {i["id"]: {"system": "m-newnet"} for i in items}
    assert score.per_paper(items, swapped, lambda a, b: True)["system"]["src-b"]["related"] == 1.0
    summary = score.summarise(papers)
    assert summary["system"]["found"]["mean"] == 1.0 and summary["system"]["found"]["papers"] == 2


def test_outcome_and_interval():
    assert score.outcome("existing", "a", "a") == "found"
    assert score.outcome("existing", "a", "b") == "wrong"
    assert score.outcome("existing", "a", None) == "duplicate"
    assert score.outcome("new", "a", "b") == "merged"
    assert score.outcome("new", "a", None) == "kept_new"
    assert score.outcome("unknown", None, "b") is None
    mean, low, high = score.interval([0.0, 1.0, 1.0, 1.0], random.Random(0))
    assert mean == 0.75 and low <= mean <= high


def test_committed_benchmark_is_readable():
    manifest = json.loads((benchmark.OUT / "manifest.json").read_text())
    for name, entry in manifest.items():
        assert len(benchmark.load(name)) == entry["items"]


class FakeSession:
    """Answers every question with its first candidate, except questions that show "Fresh"."""
    def __init__(self):
        self.asked = []

    def ask(self, model, system, content, schema, repeat, effort="high", max_tokens=0):
        text = content[0]["text"]
        self.asked.append(text)
        answers, number = [], None
        for line in text.splitlines():
            if line.startswith("Question "):
                number = int(line.split()[1])
                answers.append({"question": number, "choice": "c1"})
            elif "Fresh" in line and answers and answers[-1]["question"] == number:
                answers[-1]["choice"] = "new"
        return {"data": {"answers": answers}}


def test_model_matcher_asks_once_per_distinct_question(tmp_path):
    store = make_store(tmp_path)
    cat = Catalogue(store, store.reach())
    base = {"paper": "src-a", "paper_title": "Paper A on GUE", "locator": ""}
    items = [{**base, "id": "1", "labels": ["DNABERT-2", "MCC"]}, {**base, "id": "2", "labels": ["DNABERT-2", "F1"]},
             {**base, "id": "3", "labels": ["DNABERT-2 Fresh", "F1"]}, {**base, "id": "4", "labels": ["NewNet Fresh", "F1"]}]
    session = FakeSession()
    got = score.predict("model", [dict(i, truth={}, status={}) for i in items], cat, store, session)
    assert got["1"]["system"] == got["2"]["system"] == "m-dnabert2"
    assert got["3"]["system"] is None and got["4"]["system"] is None
    assert got["1"]["benchmark"] == "b-gue"
    assert len(session.asked) == 1 and session.asked[0].count("Question ") == 3  # the last offers the paper's other system
    assert "truth" not in session.asked[0]


def test_first_papers_and_errors(tmp_path):
    store = make_store(tmp_path)
    cat = Catalogue(store, store.reach())
    sets = benchmark.build(store, tmp_path / "no-gold")
    items = [i for s in ("dev", "test") for i in sets[s]]
    assert {i["paper"] for i in score.first_papers(items, 1)} in ({"src-a"}, {"src-b"})
    assert score.first_papers(items, None) == items
    lines = score.errors(items, {i["id"]: match.always_new(i, cat) for i in items}, store.records, "system", 5)
    assert any(l.startswith("duplicate") and "DNABERT-2" in l for l in lines)


def test_a_busy_key_is_waited_for_and_other_errors_are_not():
    import link_model

    class RateLimitError(Exception):
        pass

    class Busy:
        def __init__(self, refusals, error):
            self.refusals, self.error, self.calls = refusals, error, 0

        def ask(self, *args, **kwargs):
            self.calls += 1
            if self.calls <= self.refusals:
                raise self.error
            return {"data": {"answers": []}}

    naps = []
    session = Busy(2, RateLimitError("busy"))
    assert link_model.ask_patiently(session, "s", [], sleep=naps.append) == {"data": {"answers": []}}
    assert session.calls == 3 and naps == [30.0, 30.0]
    with pytest.raises(RateLimitError):
        link_model.ask_patiently(Busy(9, RateLimitError("busy")), "s", [], waits=2, sleep=naps.append)
    with pytest.raises(ValueError):
        link_model.ask_patiently(Busy(1, ValueError("bad")), "s", [], sleep=naps.append)


def test_the_benchmark_command_builds_and_checks_against_the_store(tmp_path, monkeypatch, capsys):
    """The committed sets are a pinned snapshot and may trail the store, so this builds its own."""
    monkeypatch.setattr(benchmark, "OUT", tmp_path / "out")
    assert benchmark.main(["--check"]) == 1
    assert benchmark.main([]) == 0
    built = json.loads((tmp_path / "out" / "manifest.json").read_text())
    assert set(built) == {"dev", "test", "gold"} and built["dev"]["items"] > built["test"]["items"] > 0
    assert benchmark.load("gold", tmp_path / "out")
    assert benchmark.main(["--check"]) == 0
    (tmp_path / "out" / "manifest.json").write_text("{}")
    assert benchmark.main(["--check"]) == 1
    assert "differs" in capsys.readouterr().out


def test_the_score_command_prints_a_table_mistakes_and_a_ledger_entry(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(score, "LEDGER", tmp_path / "ledger.jsonl")
    args = ["--matcher", "ranked", "--set", "gold", "--papers", "4", "--show-errors", "3", "--record", "a test"]
    assert score.main(args) == 0
    out = capsys.readouterr().out
    entry = json.loads((tmp_path / "ledger.jsonl").read_text())
    assert entry["matcher"] == "ranked" and entry["papers"] == 4 and entry["note"] == "a test"
    assert "LEDGER " in out and out.startswith("system")
    assert set(entry["summary"]) == {"system", "benchmark", "dataset"}
    items = benchmark.load("gold")
    assert score.first_papers(items, None) == items and len({i["paper"] for i in score.first_papers(items, 2)}) == 2


def test_short_forms_come_from_brackets_and_capitals():
    from link_catalogue import short_forms
    assert short_forms("Activity-by-Contact (ABC)") >= {"abc"}
    assert "af3" in short_forms("AlphaFold 3")
    assert short_forms("2024") == set() and short_forms("plain") == set()


def test_loose_candidates_cover_abbreviations_versions_and_the_title():
    store = Store()
    catalogue = Catalogue(store, store.reach())
    names = lambda found: {store.records[e]["name"] for _, e, _ in found}  # noqa: E731
    item = {"paper": "p-none", "paper_title": "A study of nothing in particular", "locator": "", "labels": ["AF3", "TM-score"]}
    assert "AlphaFold 3" in names(match.loose(item, catalogue, "system", limit=10))
    assert match.ranked(item, catalogue)["system"] is None or "AlphaFold 3" not in names(match.candidates(item, catalogue, "system")[:1])
    item = {**item, "labels": ["MetaPhlAn3", "F0.5"]}
    assert "MetaPhlAn" in names(match.loose(item, catalogue, "system", limit=10))
    item = {**item, "labels": ["51 mammals", "max"], "paper_title": "GPN-MSA: an alignment-based DNA language model"}
    found = match.loose(item, catalogue, "system", limit=10)
    assert "GPN-MSA" in names(found) and all(rank[0] == -4 for rank, _, _ in found)
    assert catalogue.lookup_short("system", "rf2na", "p-none")


def test_a_dataset_name_that_is_a_piece_of_another_name_is_not_the_data():
    store = Store()
    catalogue = Catalogue(store, store.reach())
    base = {"paper": "p-none", "paper_title": "", "locator": ""}

    def data(labels: list[str], locator: str = "") -> set[str]:
        found = match.candidates({**base, "labels": labels, "locator": locator}, catalogue, "dataset")
        return {store.records[e]["name"] for _, e, _ in found}

    assert "LipidBlast" in data(["LipidBlast"]) and "LipidBlast" in data(["LipidBlast truth set"])
    assert "LipidBlast" in data(["AUROC on LipidBlast (missense)"])
    # a model trained on the data, a feature made from it, a file called after it
    assert "LipidBlast" not in data(["ProtBERT-LipidBlast"]) and "LipidBlast" not in data(["lipidblast_popEVE"])
    assert "LipidBlast" not in data(["AUROC"], "results/x_Lipidblast_selection_level.csv; table 1")
    # printed apart once, the name stands
    assert "LipidBlast" in data(["ESM-LipidBlast, tested on LipidBlast"])
    assert match.part_of_a_name("ProtT5-BFD", "bfd") and not match.part_of_a_name("no such name", "bfd")
    assert match.part_of_a_name("(Smith et al. 2020) Pubchem-Sim", "pubchem")


def test_use_case_ties_are_built_scored_and_drafted_by_a_model(tmp_path, monkeypatch, capsys):
    import link_usecase as usecase
    store = Store()
    items = usecase.build(store)
    tied = [i for i in items if i["truth"]]
    assert len(tied) > 500 and {g for i in tied for g in i["truth"].values()} == {"direct", "proxy"}
    assert "truth" not in usecase.blind(tied[0]) and "refused" not in usecase.blind(tied[0])
    perfect = usecase.summarise(usecase.per_paper(items, {i["id"]: i["truth"] for i in items}))
    assert perfect["recall"]["mean"] == perfect["precision"]["mean"] == perfect["grade"]["mean"] == 1.0
    assert perfect["refused"]["mean"] == 0.0
    empty = usecase.summarise(usecase.per_paper(items, usecase.nothing(items, items)))
    assert empty["recall"]["mean"] == 0.0 and empty["precision"]["papers"] == 0
    assert perfect["precision_judged"]["mean"] == 1.0
    baseline = usecase.summarise(usecase.per_paper(items, usecase.siblings([usecase.blind(i) for i in items], items)))
    assert 0.2 < baseline["recall"]["mean"] < 0.9

    catalogue = usecase.use_case_catalogue(store)
    assert "u1: " in usecase.render_catalogue(catalogue)

    class Session:
        spent = answers_cost = 0.0
        calls = {"paid": 0}

        def ask(self, model, system, content, schema, repeat, effort, max_tokens):
            assert "Use cases:" in system and "Protocol 1:" in content[0]["text"]
            self.calls["paid"] += 1
            return {"data": {"answers": [{"protocol": 1, "ties": [{"use_case": "u1", "relevance": "proxy"},
                                                                    {"use_case": "u999", "relevance": "direct"}]},
                                         {"protocol": 99, "ties": []}]}}

    some = [i for i in items if i["paper"] == tied[0]["paper"]]
    session = Session()
    drafted = usecase.model([usecase.blind(i) for i in some], items, store, session)
    assert drafted[some[0]["id"]] == {catalogue[0]["id"]: "proxy"}
    assert session.calls["paid"] == -(-len(some) // usecase.PROTOCOLS_PER_CALL)

    monkeypatch.setattr(usecase, "LEDGER", tmp_path / "ledger.jsonl")
    assert usecase.main(["--matcher", "siblings", "--set", "test", "--papers", "5", "--record", "a test"]) == 0
    entry = json.loads((tmp_path / "ledger.jsonl").read_text())
    assert entry["papers"] == 5 and "LEDGER " in capsys.readouterr().out
    monkeypatch.setattr(usecase.link_model.llm, "Session", lambda cache, cap, fallback=None: session)
    assert usecase.main(["--matcher", "model", "--set", "test", "--papers", "1", "--record", "model"]) == 0
    assert "spend:" in capsys.readouterr().out
    assert "calls" in json.loads((tmp_path / "ledger.jsonl").read_text().splitlines()[-1])
    class Capped(Session):
        def ask(self, *args, **kwargs):
            if self.calls["paid"] >= 1:
                raise usecase.link_model.llm.BudgetExceeded("cap reached")
            return super().ask(*args, **kwargs)

    two = [dict(usecase.blind(tied[0]), paper="p-a", id="one"), dict(usecase.blind(tied[0]), paper="p-b", id="two")]
    capped = Capped()
    capped.calls = {"paid": 0}
    assert set(usecase.model(two, items, store, capped)) == {"one"}
    assert "stopped at the spend cap after 1 of 2 papers" in capsys.readouterr().out
    class Lost(Session):
        def ask(self, *args, **kwargs):
            return {"data": None, "stop_reason": "max_tokens"}

    three = two + [dict(two[0], paper="p-c", id="three")]
    assert usecase.model(two, items, store, Lost()) == {}
    assert "lost answer (max_tokens)" in capsys.readouterr().out

    class Refusing(Session):
        def ask(self, *args, **kwargs):
            return {"data": None, "stop_reason": "refusal"}

        def _client(self):
            reply = type("Reply", (), {"stop_reason": "refusal", "stop_details": {"category": "bio"}})()
            return type("Client", (), {"messages": type("Messages", (), {"create": staticmethod(lambda **kw: reply)})()})()

    assert usecase.model(two, items, store, Refusing()) == {}
    assert "why refused: refusal {'category': 'bio'}" in capsys.readouterr().out
    assert usecase.why_refused(Session(), "s", []).startswith("could not ask")

    class Stored(Session):
        def ask(self, *args, **kwargs):
            return {"data": None, "stop_reason": "refusal", "cached": True}

    assert usecase.model(three, items, store, Stored()) == {}
    with pytest.raises(RuntimeError, match="in a row"):
        usecase.model(three, items, store, Lost())
    voted = next(i for i in items if usecase.votes([i], items)[i["id"]])
    numbers = {u["id"]: f"u{n}" for n, u in enumerate(catalogue, 1)}
    text = usecase.render_protocols("A paper", [(1, voted), (2, {**voted, "id": "no-such", "groups": []})], usecase.votes([voted], items), numbers)
    assert "task: u" in text and text.rstrip().endswith("task: none")
    assert usecase.main(["--matcher", "model-hints", "--set", "test", "--papers", "1"]) == 0


def test_extractor_records_are_joined_to_stored_results_by_value(tmp_path, monkeypatch, capsys):
    import link_items
    store = Store()
    labelled: dict[str, list[dict]] = {}
    for r in store.results:
        if benchmark.labels(r["attributes"].get("source_locator") or "") and r["attributes"].get("printed_value"):
            labelled.setdefault(store.paper(r), []).append(r)
    source = next(r for r in sorted(store.records.values(), key=lambda r: r["id"]) if r["kind"] == "source"
                  and (r.get("attributes") or {}).get("doi") and len(labelled.get(store.paper_of.get(r["id"]), [])) >= 5)
    paper = store.paper_of[source["id"]]
    mine = labelled[paper][:40]
    records = [{"value": " " + r["attributes"]["printed_value"], "kind": "table", "table_ref": "T1",
                "labels": benchmark.labels(r["attributes"]["source_locator"])} for r in mine]
    records += [{"value": "no such value 123456789", "row_labels": ["a row"], "column_labels": ["a column"]}]
    doc = {"work_id": "doi:" + source["attributes"]["doi"], "extractor_version": "v-test", "records": records}
    items, stats = link_items.build(store, [doc, {"work_id": "doi:10.0/none", "records": []}])
    assert items and stats["results"]["joined"] >= len(items) and stats["results"]["paper not in store"] == 1
    assert all(i["paper"] == paper and i["labels"] and set(i["truth"]) == {"system", "benchmark", "dataset"} for i in items)
    assert link_items.labels_of(records[-1]) == ["a row", "a column"]

    folder = tmp_path / "derived" / "extractions" / "v-test"
    folder.mkdir(parents=True)
    (folder / "paper.json").write_text(json.dumps(doc))
    (folder / "not-an-extraction.json").write_text("[]")
    out = tmp_path / "v2.jsonl.gz"
    assert link_items.main(["--extractions", str(tmp_path / "derived"), "--out", str(out)]) == 0
    assert '"extractions": 1' in capsys.readouterr().out and benchmark.load("v2", tmp_path)
    monkeypatch.setattr(score, "LEDGER", tmp_path / "ledger.jsonl")
    split = items[0]["split"]
    assert score.main(["--matcher", "ranked", "--items", str(out), "--set", split, "--record", "v2 test"]) == 0
    assert json.loads((tmp_path / "ledger.jsonl").read_text())["set"] == "v2-" + split


def test_near_spellings_and_the_papers_other_rows_are_offered():
    import link_model
    store = Store()
    catalogue = Catalogue(store, store.reach())
    name = lambda e: store.records[e]["name"]  # noqa: E731
    near = catalogue.lookup_similar("system", norm("AlphaFold 3x"), "p-none")
    assert "AlphaFold 3" in {name(e) for e in near} and all(0.6 <= s <= 1 for s in near.values())
    assert catalogue.lookup_similar("system", "zq", "p-none") == {}
    assert catalogue.lookup_similar("system", norm("AlphaFold 3x"), "p-none", least=0.99) == {}
    base = {"paper": "p-none", "paper_title": "A study of nothing in particular", "locator": ""}
    item = {**base, "id": "1", "labels": ["AlphaFold 3x", "TM-score"]}
    assert "AlphaFold 3" in {name(e) for _, e, _ in match.loose(item, catalogue, "system", limit=10)}
    rows = [{**base, "id": str(n), "labels": ["AlphaFold 3", "score"]} for n in (2, 3)]
    rows += [{**base, "id": "4", "labels": ["qzxv wkjp"]}, {**base, "id": "5", "labels": ["wkjp qzxv hhg"]},
             {**base, "id": "6", "labels": [], "locator": "row 6, column 3"}]
    pool = match.paper_pool(rows, catalogue, "system")
    assert [name(e) for e in pool] == ["AlphaFold 3"]
    shown = link_model.offered(rows, catalogue)
    assert shown["4"] == [(pool[0], link_model.POOLED, "")] and shown["6"] == []
    asked, of_item = link_model.questions(rows, catalogue)
    assert of_item["6"] is None and of_item["4"] != of_item["5"] and of_item["2"] == of_item["3"]
    assert len(asked) == 3
    scored = [dict(r, truth={"system": pool[0] if r["id"] != "5" else "m-elsewhere", "benchmark": None, "dataset": None}) for r in rows]
    best = score.predict("ceiling", scored, catalogue)
    assert best["4"]["system"] == pool[0] and best["5"]["system"] is None and best["6"]["system"] is None


def test_one_article_is_one_paper_and_its_own_files_are_not_other_support():
    from link_store import work_keys
    assert work_keys({"attributes": {"doi": "10.1/AB", "url": "https://pmc.ncbi.nlm.nih.gov/articles/PMC13128491/"}}) == {"10.1/ab", "pmc13128491"}
    assert work_keys({"attributes": {"url": "https://arxiv.org/abs/2605.25388v1"}}) == {"arxiv:2605.25388"}
    assert work_keys({"attributes": {"url": "https://doi.org/10.1038/s41586-026-10176-5"}}) == {"10.1038/s41586-026-10176-5"}
    assert work_keys({}) == set()
    store = Store()
    by_doi = {}
    for rec in store.records.values():
        doi = str((rec.get("attributes") or {}).get("doi") or "").lower() if rec["kind"] == "source" else ""
        if doi and rec["id"] in store.paper_of:
            by_doi.setdefault(doi, set()).add(store.paper_of[rec["id"]])
    assert by_doi and all(len(papers) == 1 for papers in by_doi.values())
    joined = next(p for p in set(store.paper_of.values()) if len(store.parts(p)) > 1)
    assert benchmark.split_of(joined, store.parts(joined), store.parts(joined)) == "dev"
    assert store.parts("no-such-paper") == {"no-such-paper"}
    assert benchmark.split_of("x", set(), {"a", "b"}) == ("test" if {benchmark.split_of("a", set()), benchmark.split_of("b", set())} == {"test"} else "dev")
    busy = {store.paper(r) for r in store.results}
    paper = next(iter(busy))
    assert store.supporters({"source_ids": [paper, "a-readme-with-no-results"]}) == {paper}
    assert store.supporters({"source_ids": ["a-readme", "a-deposit"]}) == {"a-readme", "a-deposit"}


def test_a_model_run_stopped_at_its_cap_keeps_the_papers_it_finished(tmp_path, capsys):
    import link_model
    store = make_store(tmp_path)
    cat = Catalogue(store, store.reach())
    rows = [{"paper": p, "paper_title": "Paper on GUE", "locator": "", "id": p, "labels": ["DNABERT-2", "MCC"]} for p in ("src-a", "src-b")]

    class Capped(FakeSession):
        def ask(self, *args, **kwargs):
            if self.asked:
                raise link_model.llm.BudgetExceeded("cap reached")
            return super().ask(*args, **kwargs)

    got = link_model.match_all(rows, cat, store.records, Capped())
    assert set(got) == {"src-a"} and "stopped at the spend cap after 1 of 2 papers" in capsys.readouterr().out


def test_decisions_name_the_label_that_holds_the_system():
    store = Store()
    catalogue = Catalogue(store, store.reach())
    base = {"paper": "p-none", "paper_title": "A study of nothing in particular", "locator": ""}
    rows = [{**base, "id": "1", "labels": ["RNA-protein", "AlphaFold 3"]}, {**base, "id": "2", "labels": ["qzxv wkjp"]}]
    predictions = {r["id"]: match.ranked(r, catalogue) for r in rows}
    got = match.decisions(rows + [{**base, "id": "3", "labels": []}], predictions, catalogue)
    assert store.records[got["1"]["system"]]["name"] == "AlphaFold 3" and got["1"]["system_label"] == "AlphaFold 3"
    assert got["2"] == {"system": None, "system_label": None, "by": None} and "3" not in got
    assert got["1"]["by"] == "record" and got["1"]["whole"]
    for n, label in enumerate(("AlphaFold 3 rho", "AlphaFold 3 ρ"), 5):
        inside = {**base, "id": str(n), "labels": ["Net", label]}
        made = match.decisions([inside], {inside["id"]: match.ranked(inside, catalogue)}, catalogue)[inside["id"]]
        assert made["system_label"] == label and "whole" not in made
    table = [{**base, "id": str(n), "locator": "Table 2, row " + str(n), "labels": [setting, name]}
             for n, (setting, name) in enumerate([("RNA-protein", "AlphaFold 3"), ("RNA-protein", "Qzxv Wkjp"), ("DNA-protein", "AlphaFold 3")], 10)]
    table.append({**base, "id": "20", "locator": "Table 3, row 1", "labels": ["RNA-protein", "Qzxv Wkjp"]})
    placed = match.decisions(table, {r["id"]: match.ranked(r, catalogue) for r in table}, catalogue)
    assert placed["11"] == {"system": None, "system_label": "Qzxv Wkjp", "by": "position"}
    assert placed["20"]["system_label"] is None
    # the pipeline's locators name the row and the column after the table: one table all the same
    cells = [{**base, "id": str(n), "locator": f"file a.pdf; table Table 13; row Arabic; column {name}", "labels": ["Arabic", name]}
             for n, name in enumerate(["AlphaFold 3", "Qzxv Wkjp"], 30)]
    cells.append({**base, "id": "40", "locator": "file a.pdf; sentence \"x\"", "labels": ["Arabic", "Qzxv Wkjp"]})
    placed = match.decisions(cells, {r["id"]: match.ranked(r, catalogue) for r in cells}, catalogue)
    assert placed["31"]["system_label"] == "Qzxv Wkjp" and placed["31"]["by"] == "position" and placed["40"]["system_label"] is None
    assert match.system_label(rows[1], catalogue, got["1"]["system"]) is None


def test_cell_truth_joins_gold_cells_to_the_stores_system_by_place_and_by_name(tmp_path):
    store = make_store(tmp_path)
    results = {r["id"]: r for r in store.results}
    for rid, value in (("r-a1", "0.71"), ("r-a1b", "0.71"), ("r-a2", "0.80"), ("r-b1", "0.5")):
        results[rid]["attributes"]["printed_value"] = value
    support = benchmark.known_elsewhere(store, store.reach())
    paper = store.paper_of["src-a"]
    cells = [
        {"cell_id": "by-place", "printed_value": "0.71", "row_labels": ["DNABERT-2"], "column_headers": ["MCC"]},
        {"cell_id": "by-name", "printed_value": "0.80", "row_labels": ["NewNet (ours)"], "column_headers": ["F1"]},
        {"cell_id": "other-row", "printed_value": "0.80", "row_labels": ["Baseline"], "column_headers": ["F1"]},
        {"cell_id": "no-result", "printed_value": "0.33", "row_labels": ["NewNet"], "column_headers": ["MCC"]},
    ]
    got = benchmark.cell_truth(store, cells, paper, support)
    measure = {"metric": None, "direction": None, "unit": None}
    assert got["by-place"] == {"system": store.system(store.records["m-dnabert2"]), "status": "existing", **measure}
    assert got["by-name"] == {"system": "m-newnet", "status": "new", **measure}
    results["r-a2"]["attributes"].update(metric="mcc", metric_direction="higher", unit="unitless")
    assert benchmark.cell_truth(store, cells, paper, support)["by-name"]["metric"] == "mcc"
    # the gold gives the cell another metric concept: the result is not joined to it
    f1 = [{**cells[1], "semantic": {"metric_concept": "f1-score"}}]
    assert benchmark.cell_truth(store, f1, paper, support) == {}
    same = [{**cells[1], "semantic": {"metric_concept": "mcc"}}]
    assert benchmark.cell_truth(store, same, paper, support)["by-name"]["metric"] == "mcc"
    assert benchmark.other_metric({"semantic": {"metric_concept": "a"}}, "b", {"b": {"a"}}) is False
    # a result read in one sheet or file is not joined to an equal number somewhere else, unless that
    # place prints the result's own row and column
    results["r-a2"]["attributes"]["source_locator"] = "workbook sheet 'S1 counts', E4; tool 'NewNet'; column 'F1'"
    cell = {**cells[1], "locator": {"sheet": "S2", "file": "a.xlsx"}}
    sheets = [{**cell, "cell_id": "same", "locator": {"sheet": "S1 Counts"}},
              {**cell, "cell_id": "reprint", "column_headers": ["A caption that says F1 and is far too long to be a name", "Set_F1"]},
              {**cell, "cell_id": "chance", "column_headers": ["Rank", "A caption that says F1 and is far too long to be a name"]},
              {**cell, "cell_id": "other-tool", "row_labels": ["NewNet"], "column_headers": ["F1"]},
              {**cells[1], "cell_id": "no-place"}]
    got_places = benchmark.cell_truth(store, sheets, paper, support)
    assert set(got_places) == {"same", "reprint", "other-tool", "no-place"}
    assert benchmark.other_place({**cell, "row_labels": []}, "sheet 'S1'; column 'F1'") is False  # a value in the text
    results["r-a2"]["attributes"]["source_locator"] = "Zenodo tables/Table1.tsv, row 'Other', column 'F1'"
    files = [{**cell, "cell_id": "in-file", "locator": {"file": "tables/Table1.tsv"}},
             {**cell, "cell_id": "other-file", "locator": {"file": "tables/Table7.tsv"}}]
    assert set(benchmark.cell_truth(store, files, paper, support)) == {"in-file"}
    # nor is a result read in one numbered table joined to an equal number in another table or figure
    results["r-a2"]["attributes"]["source_locator"] = "Supplementary Table 2, row 'NewNet', column 'DO6144'"
    figure = {**cell, "row_labels": ["DO38547"], "column_headers": ["NewNet"], "locator": {"sheet": "Figure 3", "file": "a.xlsx"}}
    tables = [{**figure, "cell_id": "other-sample"}, {**figure, "cell_id": "plotted", "row_labels": ["DO6144"]},
              {**figure, "cell_id": "own-table", "locator": {"sheet": "Table S2", "file": "a.xlsx"}},
              {**figure, "cell_id": "by-caption", "locator": {"file": "a.pdf"}, "caption": "Fig. 3 | F1 per sample"},
              {**figure, "cell_id": "unnumbered", "locator": {"sheet": "results", "file": "a.xlsx"}},
              {**figure, "cell_id": "same-measure", "semantic": {"metric_concept": "mcc"}},
              {**figure, "cell_id": "worded", "semantic": {"metric_printed": "Matthews corr."}},
              {**figure, "cell_id": "unreported", "semantic": {"metric_printed": "Unreported"}}]  # fmt: skip
    kept = {"plotted", "own-table", "unnumbered", "same-measure", "worded"}
    assert set(benchmark.cell_truth(store, tables, paper, support)) == kept
    assert benchmark.numbered("Supp. Table 2, Table S2 and Extended Data Fig. 3") == {("table", "s2"), ("figure", "e3")}
    results["r-a2"]["attributes"]["source_locator"] = ""
    assert "no-result" not in got and "other-row" not in got
    # a cell two results place differently is left out, unless a name on the cell settles it
    results["r-a2"]["attributes"]["source_locator"] = "row 'DNABERT-2', column 'MCC'"
    results["r-a2"]["attributes"]["printed_value"] = "0.71"
    assert benchmark.cell_truth(store, cells, paper, support)["by-place"]["status"] == "existing"  # the name wins
    unnamed = [{"cell_id": "x", "printed_value": "0.71", "row_labels": ["row"], "column_headers": ["MCC"]}]
    assert benchmark.cell_truth(store, unnamed, paper, support) == {}
    printed = [{**unnamed[0], "semantic": {"system_printed": "NewNet"}}]
    assert benchmark.cell_truth(store, printed, paper, support)["x"]["system"] == "m-newnet"
    # the gold prints another system than the one the value was joined to: no truth for the cell
    other = [{**cells[0], "semantic": {"system_printed": "SomeOtherTool"}}]
    assert benchmark.cell_truth(store, other, paper, support) == {}
    assert benchmark.cell_truth(store, [{**cells[0], "semantic": {"system_printed": "X"}}], paper, support) != {}
    assert benchmark.system_names(store, None) == set()


def test_a_family_name_or_its_initials_finds_the_versioned_record(tmp_path):
    store = make_store(tmp_path)
    catalogue = Catalogue(store, store.reach())
    assert catalogue.lookup_stem("system", "dnabert", "p-none") == catalogue.lookup("system", "dnabert 2", "p-none") != {}
    assert catalogue.lookup_stem("system", "newnet", "p-none") == {}  # no version to leave out
    catalogue.name_of["m-newnet"] = "NewNet v3"
    del catalogue._stems
    assert catalogue.lookup_stem("system", "nn", "p-none") == {"m-newnet": 1}  # initials of the family name
    assert catalogue.lookup_stem("system", "newnet", "src-a") == {}  # a paper's own record is not offered to it


def test_dropped_links_are_sorted_by_what_the_written_label_names(tmp_path, capsys, monkeypatch):
    import link_dropped

    store = make_store(tmp_path)
    rows = [
        {"source_id": "src-x", "written_label": "DNABERT-2", "link_label": "Baselines", "system": "m-dnabert2-dup"},
        {"source_id": "src-x", "written_label": "NewNet", "link_label": "DNABERT-2", "system": "m-dnabert2"},
        {"source_id": "src-x", "written_label": "ours", "link_label": "DNABERT-2", "system": "m-dnabert2"},
    ]
    got = link_dropped.judge(rows, Catalogue(store, store.reach()), store)
    assert (got["links"], got["same"], got["other"], got["none"]) == (3, 1, 1, 1)
    assert got["examples"]["other"][0]["written_names"] == "NewNet"
    file = tmp_path / "dropped.jsonl"
    file.write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(link_dropped, "Store", lambda: store)
    assert link_dropped.main([str(file), "--show", "1"]) == 0
    out = capsys.readouterr().out
    assert out.startswith('DROPPED {"links": 3, "none": 1, "other": 1, "same": 1}') and "other x1" in out


def test_a_plain_word_from_the_middle_of_a_name_does_not_name_the_system(tmp_path):
    store = make_store(tmp_path)
    store.records["m-cov"] = rec("m-cov", "method", "Fragment coverage (FCV) counts", ["src-b"])
    for cid, name in (("c-cov", "Coverage"), ("c-fcv", "FCV"), ("c-frag", "Fragment")):
        store.records[cid] = rec(cid, "configuration", name, ["src-b"], [("configuration_of", "m-cov")])
    catalogue = Catalogue(store, store.reach())
    assert catalogue.lookup("system", "coverage", "p-none") == {}
    assert "m-cov" in catalogue.lookup("system", "fcv", "p-none")  # written as a name
    assert "m-cov" in catalogue.lookup("system", "fragment", "p-none")  # the word the name starts with


def test_systems_named_in_a_sentence_long_label_do_not_decide_the_link(tmp_path):
    store = make_store(tmp_path)
    catalogue = Catalogue(store, store.reach())
    caption = "Table S1. The performance comparisons for eight datasets, where we listed DNABERT-2 and GUE among several other approaches"
    item = {"labels": ["CLL", caption], "locator": "", "paper": "p-none", "paper_title": ""}
    assert match.MATCHERS["ranked"](item, catalogue)["system"] == store.system(store.records["m-dnabert2"])  # one system named
    store.records["m-other"] = rec("m-other", "model", "OtherNet", ["src-b"])
    catalogue = Catalogue(store, store.reach())
    item["labels"][1] = caption + " and OtherNet"
    assert match.MATCHERS["ranked"](item, catalogue)["system"] is None
    assert {c[0][0] for c in match.candidates(item, catalogue, "system")} == {match.PROSE}
    item["labels"].insert(0, "OtherNet")
    assert match.MATCHERS["ranked"](item, catalogue)["system"] == "m-other"


def test_close_metrics_reads_the_vocabularys_own_close_matches(tmp_path, monkeypatch):
    ttl = tmp_path / "metric.ttl"
    ttl.write_text(
        ":ef a skos:Concept ;\n    skos:closeMatch <http://example.org/x> ;\n    skos:closeMatch :hit-ef ;\n    rb:d :x .\n\n"
        ":hit-ef a skos:Concept ;\n    skos:closeMatch :ef .\n\n:mcc a skos:Concept .\n")
    assert benchmark.close_metrics(ttl) == {"ef": {"hit-ef"}, "hit-ef": {"ef"}}
    assert benchmark.close_metrics(tmp_path / "absent.ttl") == {}
    store = make_store(tmp_path)
    for r in store.results:
        if r["id"] == "r-a2":
            r["attributes"].update(printed_value="0.80", metric="ef", metric_direction="higher", unit="unitless")
    monkeypatch.setattr(benchmark, "VOCAB", ttl)
    monkeypatch.setattr(benchmark.close_metrics, "__defaults__", (ttl,))
    cells = [{"cell_id": "c", "printed_value": "0.80", "row_labels": ["NewNet (ours)"], "column_headers": ["EF"]}]
    got = benchmark.cell_truth(store, cells, store.paper_of["src-a"], benchmark.known_elsewhere(store, store.reach()))
    assert got["c"]["metric"] == "ef" and got["c"]["metric_close"] == ["hit-ef"]


def test_model_matcher_shows_a_caption_and_offers_the_systems_it_names(tmp_path):
    import link_model
    store = make_store(tmp_path)
    cat = Catalogue(store, store.reach())
    base = {"paper": "src-b", "paper_title": "Paper B", "locator": ""}
    plain = [{**base, "id": "1", "labels": ["0.5-1", "v2"]}]
    asked, of_item = link_model.questions(plain, cat)
    assert of_item == {"1": None} and asked == []  # no candidate, no caption: new without a call
    captioned = [{**plain[0], "caption": "Table 1. Precision of DNABERT-2 by length."}, {**base, "id": "2", "labels": []}]
    asked, of_item = link_model.questions(captioned, cat)
    assert of_item == {"1": 1, "2": None} and asked[0]["why"] == [link_model.CAPTIONED]
    text = link_model.render("Paper B", asked, store.records)
    assert link_model.CAPTION_NOTE in text and "  table caption: Table 1. Precision of DNABERT-2 by length." in text
    assert "c1 [named in the table's caption]: DNABERT-2" in text
    session = FakeSession()
    got = link_model.match_all(captioned, cat, store.records, session)
    assert got["1"]["system"] == "m-dnabert2" and got["2"]["system"] is None and len(session.asked) == 1
    assert link_model.CAPTION_NOTE not in link_model.render("Paper B", link_model.questions(
        [{**base, "id": "3", "labels": ["DNABERT-2", "MCC"]}], cat)[0], store.records)


def test_model_matcher_takes_the_majority_of_several_models(tmp_path, monkeypatch):
    import link_model

    store = make_store(tmp_path)
    cat = Catalogue(store, store.reach())
    base = {"paper": "src-a", "paper_title": "Paper A on GUE", "locator": ""}
    items = [{**base, "id": "1", "labels": ["DNABERT-2", "MCC"]}]

    class Voters(FakeSession):
        """Opus says new, the other two pick the first candidate."""
        def ask(self, model, system, content, schema, repeat, effort="high", max_tokens=0):
            out = super().ask(model, system, content, schema, repeat, effort, max_tokens)
            self.asked[-1] = model
            if model == "claude-opus-5-5":
                out["data"]["answers"] = [{**a, "choice": "new"} for a in out["data"]["answers"]]
            return out

    session = Voters()
    got = link_model.match_paper(items, cat, store.records, session,
                                 models=["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"])
    assert got["1"]["system"] == "m-dnabert2" and session.asked == ["claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5"]
    assert link_model.match_paper(items, cat, store.records, Voters(), models=["claude-opus-5-5", "claude-sonnet-5-5"])["1"]["system"] is None
    assert link_model.vote(["a", None, None, "a", "b"]) == "a" and link_model.vote([None]) is None
    monkeypatch.setenv("PIPELINE_LINK_VOTERS", "claude-sonnet-5-5, claude-haiku-5-5")
    assert link_model.voters() == ["claude-sonnet-5-5", "claude-haiku-5-5"]
    monkeypatch.delenv("PIPELINE_LINK_VOTERS")
    assert link_model.voters() == [link_model.MODEL]


def test_a_name_that_cuts_a_version_number_is_no_match(tmp_path):
    store = make_store(tmp_path)
    cat = Catalogue(store, store.reach())
    base = {"paper": "src-x", "paper_title": "Paper X", "locator": ""}
    assert match.ranked({**base, "id": "1", "labels": ["DNABERT-2.1", "MCC"]}, cat)["system"] is None
    assert match.ranked({**base, "id": "2", "labels": ["DNABERT-2 large", "MCC"]}, cat)["system"] == "m-dnabert2"
    assert match.cut_version(["v", "1", "2"], 2, 3) and not match.cut_version(["a", "2"], 0, 2)


def test_the_store_walks_end_on_a_missing_record_a_loop_or_another_kind():
    store = Store.__new__(Store)
    records = [
        rec("m-a", "model", "A", links=[("alias_of", "m-b")]),
        rec("m-b", "model", "B", links=[("alias_of", "m-a")]),
        rec("t-1", "task", "Task", links=[("part_of", "t-1")]),
        rec("d-a", "dataset", "A", links=[("same_data_as", "d-b")]),
        rec("d-b", "dataset", "B", links=[("same_data_as", "d-a")]),
        rec("r-1", "result", "no evaluation"),
    ]
    store.records = {r["id"]: r for r in records}
    store.same = {}
    assert store.system(None) is None and store.system(store.records["m-a"]) is None  # aliases in a ring
    assert store.system(store.records["t-1"]) is None  # a task is no system
    assert store.benchmark(store.records["t-1"]) is None  # its own parent, for ever
    assert store.dataset(store.records["d-a"]) is None  # the same data in a ring
    assert store.truth(store.records["r-1"]) == {"system": None, "benchmark": None, "dataset": None}


def test_the_score_command_reports_what_a_model_run_spent(tmp_path, monkeypatch, capsys):
    from types import SimpleNamespace

    made = []

    def session(cache, cap, fallback):
        made.append((cap, fallback))
        return SimpleNamespace(spent=0.25, answers_cost=0.5, calls=3)

    fake = SimpleNamespace(
        llm=SimpleNamespace(Session=session, FALLBACK="fallback-model"),
        match_all=lambda items, catalogue, records, session: {
            i["id"]: {"system": None, "benchmark": None, "dataset": None} for i in items
        },
    )
    monkeypatch.setitem(sys.modules, "link_model", fake)
    monkeypatch.setattr(score, "LEDGER", tmp_path / "ledger.jsonl")
    assert score.main(["--matcher", "model", "--set", "gold", "--papers", "2", "--cap-usd", "1", "--record", "m"]) == 0
    entry = json.loads((tmp_path / "ledger.jsonl").read_text())
    assert (entry["cost_usd"], entry["calls"], entry["papers"]) == (0.5, 3, 2) and made == [(1.0, "fallback-model")]
    assert "spend: paid $0.25 this run, answers worth $0.50, calls 3" in capsys.readouterr().out
    items = score.first_papers(benchmark.load("gold"), 1)
    store = Store()
    assert set(score.run("ranked", items, Catalogue(store, store.reach()))) == {"system", "benchmark", "dataset"}


def test_results_without_a_place_a_system_or_any_answer_are_left_out(tmp_path):
    import link_items
    import link_usecase as usecase
    make_store(tmp_path)
    data = tmp_path / "data"
    with (data / "evidence/evaluations/x.jsonl").open("a") as fh:
        fh.write(json.dumps(rec("e-a3", "evaluation", "", ["src-a"])) + "\n")
    with (data / "evidence/results/x.jsonl").open("a") as fh:
        fh.write(json.dumps(rec("r-a3", "result", "", ["src-a"], [("evaluation", "e-a3")], printed_value="0.42",
                                source_locator="Table 4, row 'Unnamed', column 'MCC'")) + "\n")
        fh.write(json.dumps(rec("r-a4", "result", "", ["src-a"], [("evaluation", "e-a1")])) + "\n")
    store = Store(tmp_path)
    support = benchmark.known_elsewhere(store, store.reach())
    assert "r-a4" not in {i["id"] for i in benchmark.store_items(store, support, set())}
    assert benchmark.cell_truth(store, [], "src-a", support) == {}
    doc = {"work_id": "src-a", "records": [{"value": "0.42", "labels": ["Unnamed", "MCC"]}]}
    items, counts = link_items.items_of(store, doc, support)
    assert items == [] and counts["no answer in store"] == 1
    write(data / "evidence/claims/x.jsonl", [
        rec("cl-1", "claim", "", field="links:assessed_by:p-a", value="p-a", relevance="direct"),
        rec("cl-2", "claim", "", links=[("subject", "uc-1")], field="links:assessed_by:p-a"),
        rec("cl-3", "claim", "", links=[("subject", "uc-1")], field="links:assessed_by:p-a", value="p-a", relevance="outside_scope")])
    assert usecase.judgements(tmp_path) == ({}, {"p-a": {"uc-1"}})


def test_a_label_joining_several_known_systems_matches_none_of_them(tmp_path):
    store = make_store(tmp_path)
    catalogue = Catalogue(store, store.reach())
    item = {"labels": ["NewNet-DNABERT-2", "F1"], "locator": "", "paper": "p-none", "paper_title": ""}
    assert match.combined("NewNet-DNABERT-2", catalogue, "p-none") and match.combined("NewNet + DNABERT-2", catalogue, "p-none")
    assert match.MATCHERS["ranked"](item, catalogue)["system"] is None
    # one known system with other words, and a name with a hyphen of its own, match as before
    for label in ("NewNet-large", "DNABERT-2", "DNABERT-2 [4]-DNABERT-2"):
        assert not match.combined(label, catalogue, "p-none")
    assert match.MATCHERS["ranked"]({**item, "labels": ["NewNet-large"]}, catalogue)["system"] is not None
    store.records["m-both"] = rec("m-both", "model", "NewNet-DNABERT-2", ["src-b"])
    catalogue = Catalogue(store, store.reach())
    assert match.MATCHERS["ranked"](item, catalogue)["system"] == "m-both"  # the ensemble's own record

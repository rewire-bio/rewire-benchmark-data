from __future__ import annotations

import json

from kb.pipeline import cli, corpus, mentions
from kb.pipeline.agent import harness
from kb.pipeline.contracts import Envelope, Mention, Mentions
from kb.pipeline.store import Store

from .test_agent import plain_server, result, scripted  # noqa: F401 (plain_server is an autouse fixture)

NAMES = mentions.names(
    [
        {"id": "m-nt", "kind": "model", "name": "Nucleotide Transformer"},
        {"id": "m-evo", "kind": "model", "name": "Evo"},
        {"id": "d-clinvar-set", "kind": "dataset", "name": "ClinVar missense set"},
    ],
    [("auroc", "AUROC")],
)


def tagged(text, kind="system", place="p1", role="body", start=0):
    return Mention(
        by="tagger", place=place, role=role, start=start, end=start + len(text), text=text, kind=kind, score=0.9
    )


def record(text, record_id, kind="system", role="body"):
    return Mention(
        by="record", place="p1", role=role, start=0, end=len(text), text=text, kind=kind, records=[record_id]
    )


def short(text, long):
    return Mention(by="abbreviation", place="p1", role="body", text=text, long=long)


PAPERS = [
    (
        "a",
        Mentions(
            work_id="doi:10.1/a",
            mentions=[
                record("Evo", "m-evo"),
                record("AUROC", "metric:auroc", "metric"),
                record("Evo", "m-evo", role="references"),
                short("NT", "Nucleotide Transformer"),
                short("PDB", "Protein Data Bank"),
                short("CI", "confidence interval"),
                tagged("NT"),
                tagged("the Protein Data Bank (PDB)", "dataset", start=200),
                tagged("ClinVar", "dataset"),
                tagged("deep learning models"),
                tagged("Nature", "dataset", role="references"),
            ],
        ),
    ),
    (
        "b",
        Mentions(
            work_id="doi:10.1/b",
            mentions=[
                record("Evo", "m-evo"),
                short("CI", "concordance index"),
                tagged("PDB", "dataset"),
                tagged("PDB", "benchmark", role="caption"),
                tagged("ClinVar", "dataset"),
                tagged("CI", "metric"),
                tagged("deep learning models"),
                tagged("()"),
            ],
        ),
    ),
]


def test_count_joins_spellings_and_leaves_out_reference_lists():
    counted = corpus.count(PAPERS, NAMES)
    by_key = {r["key"]: r for r in counted["names"]}
    assert "nature" not in by_key and "" not in by_key
    pdb = by_key["proteindatabank"]  # the short form is joined to its one long form
    assert pdb["papers"] == 2 and pdb["mentions"] == 3 and pdb["kind"] == "dataset" and pdb["name"] == "PDB"
    assert pdb["at"][0] == {"work_id": "doi:10.1/a", "place": "p1", "start": 200, "end": 227}
    assert by_key["nucleotidetransformer"]["records"] == ["m-nt"]  # found through the paper's abbreviation
    assert by_key["ci"]["papers"] == 1  # two long forms: joined to neither
    assert not by_key["deeplearningmodels"]["proper"] and by_key["clinvar"]["proper"]
    assert [r["key"] for r in counted["names"]][:2] == ["proteindatabank", "clinvar"]
    assert counted["records"][0] == {
        "record": "m-evo",
        "name": "Evo",
        "kind": "system",
        "papers": 2,
        "mentions": 2,
        "printed": ["Evo"],
    }
    assert counted["records"][1]["kind"] == "metric"
    assert counted["summary"] == {
        "papers": 2,
        "mentions": {"abbreviation": 4, "record": 4, "tagger": 11},
        "records_nameable": 4,
        "records_printed": 2,
        "tagged_names": 5,
        "tagged_names_in_2_or_more_papers": 3,
        "of_those_with_a_record": 0,
        "of_those_proper_with_no_record": 2,
        "abbreviations": 3,
        "abbreviations_with_two_meanings": 1,
    }


def passage(work_id, place):
    return "x" * 200 + "the Protein Data Bank (PDB) holds structures" if work_id == "doi:10.1/a" else None


def test_candidates_are_the_frequent_proper_names_with_no_record():
    items = corpus.candidates(corpus.count(PAPERS, NAMES), NAMES, 5, passage)
    assert [i["name"] for i in items] == ["PDB", "ClinVar"] and [i["id"] for i in items] == [0, 1]
    assert items[0]["printed_in"] == ["x" * 160 + "the Protein Data Bank (PDB) holds structures"]
    assert items[0]["also_printed_as"] == ["the Protein Data Bank (PDB)"] and items[0]["tagger_kind"] == "dataset"
    assert items[1]["nearest_records"] == ["ClinVar missense set <d-clinvar-set>"]
    assert corpus.candidates(corpus.count(PAPERS, NAMES), NAMES, 1, lambda w, p: None)[0]["printed_in"] == []
    assert corpus.nearest("pdb", NAMES) == []  # too short to compare by containment


def runner_with(tmp_path, verdicts):
    calls = [("submit", {"verdicts": batch}) for batch in verdicts]
    return harness.Runner(tmp_path / "cache", 1.0, "local", "m", query=scripted(calls, result()))


def test_curate_keeps_only_what_the_agent_could_know(tmp_path):
    items = corpus.candidates(corpus.count(PAPERS, NAMES), NAMES, 5, passage)
    verdicts = [
        {
            "id": 0,
            "verdict": "entity",
            "kind": "dataset",
            "canonical": "Protein Data Bank",
            "same_as_record": "m-made-up",
        },
        {
            "id": 1,
            "verdict": "entity",
            "kind": "gene",
            "canonical": "",
            "same_as_record": "d-clinvar-set",
            "same_as": 0,
        },
        {"id": 7, "verdict": "entity", "canonical": "not asked"},
        {"id": 0, "verdict": "maybe", "canonical": "not a verdict"},
    ]
    judged = corpus.curate(items, runner_with(tmp_path, [verdicts]))
    assert [(j["verdict"], j["kind"], j["canonical"], j["same_as_record"], j["same_as"]) for j in judged] == [
        ("entity", "dataset", "Protein Data Bank", None, None),
        ("entity", None, "ClinVar", "d-clinvar-set", 0),
    ]
    # an item the agent left out has no verdict; batches are asked one session each
    left_out = corpus.curate(
        items, runner_with(tmp_path / "b", [[{"id": 0, "verdict": "generic", "canonical": "PDB"}]]), 1
    )
    assert [j["verdict"] for j in left_out] == ["generic", None]


def envelope(work_id, payload, stage="mentions", version="v1", at="2026-12-24T00:00:00Z", status="ok"):
    return Envelope(
        stage=stage,
        version=version,
        work_id=work_id,
        input_sha256="0" * 64,
        status=status,
        created_at=at,
        payload=payload,
    )


def test_entities_command_counts_the_stored_mentions(tmp_path, capsys, monkeypatch):
    store = Store(tmp_path)
    (_, a), (_, b) = PAPERS
    store.write(
        "mentions", envelope("doi:10.1/a", Mentions(work_id="doi:10.1/a").model_dump(), at="2026-12-23T00:00:00Z")
    )
    store.write("mentions", envelope("doi:10.1/a", a.model_dump(), version="v2"))
    store.write("mentions", envelope("doi:10.1/b", b.model_dump()))
    store.write("mentions", envelope("doi:10.1/c", {}, status="error"))
    store.describe("mentions", "v1", {"stage": "mentions"})
    text = "x" * 200 + "the Protein Data Bank (PDB) holds structures"
    document = {"passages": [{"id": "p1", "text": text}]}
    store.write("structure", envelope("doi:10.1/a", {"document": document}, stage="structure"))
    assert [w for w, _ in cli.stored_mentions(tmp_path)] == ["doi:10.1/a", "doi:10.1/b"]
    assert len(cli.stored_mentions(tmp_path)[0][1].mentions) == len(a.mentions)  # the newer version's output

    out = tmp_path / "out"
    summary = cli.entities(tmp_path, out, names=lambda: NAMES)
    assert summary["papers"] == 2 and "curated" not in summary and not (out / "curation.jsonl").exists()
    assert json.loads((out / "summary.json").read_text()) == summary
    assert [json.loads(line)["record"] for line in (out / "records.jsonl").read_text().splitlines()] == [
        "m-evo",
        "metric:auroc",
    ]
    assert (out / "doubled.jsonl").read_text() == "" and len((out / "names.jsonl").read_text().splitlines()) == 5

    verdicts = [{"id": 0, "verdict": "entity", "kind": "dataset", "canonical": "PDB"}]
    made = []

    def runner(cache, cap, provider, model, max_turns):
        made.append((cap, provider, model, max_turns))
        return harness.Runner(
            tmp_path / "cache", cap, provider, model, query=scripted([("submit", {"verdicts": verdicts})], result())
        )

    summary = cli.entities(tmp_path, out, 5, "local:m", 0.5, names=lambda: NAMES, runner=runner)
    assert made == [(0.5, "local", "m", 6)] and summary["curated"] == {"entity": 1, "unanswered": 1}
    judged = [json.loads(line) for line in (out / "curation.jsonl").read_text().splitlines()]
    assert (
        judged[0]["printed_in"] == [text[40:]]
        and judged[1]["printed_in"] == [text[:127]]
        and judged[1]["verdict"] is None
    )

    monkeypatch.setattr(cli, "entities", lambda *args: {"papers": 2, "args": [str(a) for a in args[2:]]})
    assert cli.main(["entities", "--root", str(tmp_path), "--out", str(out), "--top", "3", "--curator", "local:m"]) == 0
    assert json.loads(capsys.readouterr().out) == {"papers": 2, "args": ["3", "local:m", "0.0"]}

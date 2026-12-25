from __future__ import annotations

import json
import sqlite3

import pytest

from kb.pipeline import cli, corpus_pass, name_groups

from .test_corpus_pass import put

RECORDS = {
    "clinvar": {("d-clinvar", "dataset"): "ClinVar"},
    "nucleotidetransformer": {("m-nt", "system"): "Nucleotide Transformer"},
    "genomicbenchmarks": {("b-gb", "benchmark"): "Genomic Benchmarks"},
    "f1": {("metric:f1", "metric"): "F1"},
    "esm2": {("m-esm2", "system"): "ESM-2", ("m-esm2-650", "system"): "ESM2"},
}
PRINTED = [
    "ClinVar", "ClinVar database", "ClinVar variants", "Nucleotide Transformer model",
    "Nucleotide Transformer benchmark", "Genomic Benchmarks", "F1 scores", "ESM-2 models",
    "training data", "language models", "Unknown Thing dataset", "Mixed", "Mixed model",
]  # fmt: skip


def test_head_drops_the_last_noun_of_a_proper_name_only():
    assert name_groups.head("ClinVar database") == ("ClinVar", "database", False)
    assert name_groups.head("ClinVar variants") == ("ClinVar", "variants", True)
    assert name_groups.head("ESM-2 Models") == ("ESM-2", "models", False)
    assert name_groups.head("training data") == ("training data", "", False)
    assert name_groups.head("language models") == ("language models", "", False)
    assert name_groups.head("models") == ("models", "", False) and name_groups.head("ClinVar") == ("ClinVar", "", False)


@pytest.fixture
def groups(tmp_path):
    put(tmp_path, "doi:10.1/a", PRINTED)
    put(tmp_path, "doi:10.1/b", ["ClinVar database", "F1 scores"])
    names = corpus_pass.names(tmp_path, lambda: RECORDS)
    held = sqlite3.connect(":memory:")
    held.deserialize(corpus_pass.read(tmp_path / names["folder"], "names.sqlite"))
    return name_groups.build(held)


def test_a_name_joins_the_record_of_its_head_when_the_noun_allows_the_kind(groups):
    links = {(key, record, how) for key, record, _, _, how in groups.execute("select * from link")}
    assert ("clinvar", "d-clinvar", "spelling") in links and ("clinvardatabase", "d-clinvar", "noun") in links
    assert ("nucleotidetransformermodel", "m-nt", "noun") in links
    # a benchmark of that name is not the model, and a part is not the thing
    assert not [link for link in links if link[0] in ("nucleotidetransformerbenchmark", "clinvarvariants")]
    assert ("f1scores", "metric:f1", "noun") in links
    # a name with two records keeps both: which one is meant is not the rule's to say
    assert {r for k, r, _ in links if k == "esm2models"} == {"m-esm2", "m-esm2-650"}
    members = {key: (grp, noun) for grp, key, _, _, _, noun in groups.execute("select * from member")}
    assert members["clinvardatabase"] == ("clinvar", "database") and members["clinvar"] == ("clinvar", "")
    # a record's own spelling is not cut, a common phrase is left whole, and a head nobody writes is no group
    assert members["genomicbenchmarks"] == ("genomicbenchmarks", "")
    assert (
        members["trainingdata"] == ("trainingdata", "") and members["unknownthingdataset"][0] == "unknownthingdataset"
    )
    # a group with no record still joins its spellings
    assert members["mixedmodel"] == ("mixed", "model")
    assert groups.execute("select key, grp, noun from part").fetchall() == [("clinvarvariants", "clinvar", "variants")]
    assert members["clinvarvariants"] == ("clinvarvariants", "")


def test_a_record_that_holds_only_the_short_form_is_reached_from_the_long_form():
    names = sqlite3.connect(":memory:")
    names.executescript(
        "create table name(key text primary key, name text, kind text, papers int, mentions int, proper int, held int);"
        "create table holds(key text, record text, kind text, name text); create table short(short text, key text);"
        "insert into name values('nucleotidetransformer', 'Nucleotide Transformer', 'system', 3, 9, 1, 1);"
        "insert into name values('nucleotidetransformermodels', 'Nucleotide Transformer models', 'system', 2, 2, 1, 0);"
        "insert into holds values('nt', 'm-nt', 'system', 'NT');"
        "insert into short values('nt', 'nucleotidetransformer');"
    )
    links = name_groups.build(names).execute("select key, record, how from link order by key").fetchall()
    assert links == [
        ("nucleotidetransformer", "m-nt", "spelling"),
        ("nucleotidetransformermodels", "m-nt", "noun"),
    ]


def test_the_summary_counts_what_the_groups_add(groups):
    said = name_groups.summary(groups)
    assert said["names"] == len(PRINTED) and said["parts"] == 1
    assert said["names_in_2_or_more_papers"] == 2
    assert said["of_those_with_a_record_by_spelling"] == 0 and said["of_those_with_a_record_by_spelling_or_noun"] == 2
    assert said["names_with_two_or_more_records"] == 1
    assert name_groups.summary(groups, least=1)["of_those_with_a_record_by_spelling"] == 2


def test_the_pass_is_built_from_the_current_names_and_written_once(tmp_path, capsys, monkeypatch):
    with pytest.raises(ValueError, match="build it first"):
        corpus_pass.groups(tmp_path)
    put(tmp_path, "doi:10.1/a", PRINTED)
    monkeypatch.setattr(cli.mentions_stage, "record_names", lambda: RECORDS)
    assert cli.main(["corpus", "names", "--root", str(tmp_path)]) == 0
    capsys.readouterr()
    assert cli.main(["corpus", "groups", "--root", str(tmp_path)]) == 0
    said = json.loads(capsys.readouterr().out)
    out = tmp_path / said["folder"]
    manifest = json.loads((out / "manifest.json").read_text())
    assert [i["stage"] for i in manifest["inputs"]] == ["names"] and sorted(manifest["files"]) == [
        "groups.sqlite",
        "summary.json",
    ]
    assert said["names"] == len(PRINTED) and corpus_pass.current(tmp_path, "groups") == out
    assert corpus_pass.groups(tmp_path) == said  # there already: read, not built

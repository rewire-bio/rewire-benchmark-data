from __future__ import annotations

import types

from kb.pipeline import data_records
from kb.pipeline.contracts import DataSource

STORE = {
    "ds-davis": {"id": "ds-davis", "kind": "dataset", "name": "Davis"},
    "bm-tape": {"id": "bm-tape", "kind": "benchmark", "name": "TAPE"},
    "ds-kiba-long": {"id": "ds-kiba-long", "kind": "dataset", "name": "KIBA, 229 kinases (Tang 2014)"},
    "ds-held": {"id": "ds-held", "kind": "dataset_subset", "name": "HeldOutSet v2"},
    "bm-other": {"id": "bm-other", "kind": "benchmark", "name": "Held-out set"},
    "m": {"id": "m", "kind": "model", "name": "KIBA"},
    "ds-own": {
        "id": "ds-own",
        "kind": "dataset_subset",
        "name": "BindingDB, cold split (this paper)",
        "source_ids": ["src-x"],
        "attributes": {"source_dataset_label": "BindingDB cold"},
    },
    "ds-theirs": {
        "id": "ds-theirs",
        "kind": "dataset",
        "name": "PDBbind, scaffold split (Khoo 2026)",
        "source_ids": ["src-k"],
        "attributes": {"reported_name": "PDBbind", "printed_names": ["PDBbind v2020"]},
    },
    "bm-own": {
        "id": "bm-own",
        "kind": "benchmark",
        "name": "x",
        "source_ids": ["src-x"],
        "attributes": {"printed_names": ["PDBbind"]},
    },
}


def candidates(item, catalogue, slot):
    """The store knows "Davis" as a dataset and "TAPE" as a benchmark, by whole name or inside a longer one."""
    assert item["paper"] == ""  # the paper's own records are not hidden
    names = {"dataset": {"davis": "ds-davis", "stability": "ds-other"}, "benchmark": {"tape": "bm-tape"}}[slot]
    out = []
    for label in item["labels"]:
        for name, entity in names.items():
            if name in label.casefold():
                out.append(((3 if label.casefold() == name else 1, 1, 1), entity, label))
    return sorted(out, reverse=True)


def named(data, on, known=None):
    catalogue = types.SimpleNamespace(store=types.SimpleNamespace(records=STORE))
    return data_records.Named(data, on, catalogue, candidates, "src-x", STORE if known is None else known)


LISTED = [
    DataSource(name="DAVIS", printed=["Davis"], kind="dataset"),
    DataSource(name="Davis cold-target split", kind="part", part_of="DAVIS"),
    DataSource(
        name="KIBA",
        printed=["KIBA set"],
        kind="dataset",
        citation="Tang et al. 2014",
        what="Kinase bioactivities.",
        own=False,
    ),
    DataSource(name="KIBA unseen drugs", kind="part", part_of="KIBA"),
    DataSource(name="unseen drugs, fold 1", kind="part", part_of="KIBA unseen drugs"),
    DataSource(name="TAPE", kind="benchmark"),
    DataSource(name="TAPE stability", printed=["Stability"], kind="part", part_of="TAPE"),
    DataSource(name="NewBench", kind="benchmark", own=True),
    DataSource(name="NewBench hard", kind="part", part_of="NewBench"),
    DataSource(name="Held-out set", kind="part"),
    DataSource(name="Loop A", kind="part", part_of="Loop B"),
    DataSource(name="Loop B", kind="part", part_of="Loop A"),
    DataSource(name="External part", kind="part", part_of="ChEMBL 33"),
]


def test_the_id_of_a_made_record_comes_from_what_it_is_not_from_how_a_paper_prints_it():
    assert data_records.entry_id("dataset", "CAMEO-2022 ") == data_records.entry_id("dataset", "cameo 2022")
    assert data_records.entry_id("dataset", "KIBA") != data_records.entry_id("benchmark", "KIBA")
    assert data_records.entry_id("dataset", "KIBA", "v2") != data_records.entry_id("dataset", "KIBA")
    assert data_records.entry_id("dataset", "KIBA").startswith("intake-dataset-")
    assert data_records.part_id("ds-davis", "Cold Target") == data_records.part_id("ds-davis", "cold-target")
    assert data_records.part_id("ds-davis", "test") != data_records.part_id("ds-kiba", "test")
    # two papers that name the same dataset, and the same part of it, write the same records
    one = named(LISTED, {"a": ["KIBA unseen drugs", "KIBA"]})
    two = named(
        [DataSource(name="kiba"), DataSource(name="KIBA: unseen drugs", kind="part", part_of="kiba")],
        {"a": ["KIBA: unseen drugs"]},
    )
    assert one.of({"pred_id": "a"})["data"] == two.of({"pred_id": "a"})["data"] and set(one.records) == set(two.records)


def test_a_listed_entry_is_matched_in_the_store_before_a_record_is_made():
    data = named(
        LISTED,
        {
            "a": ["Davis cold-target split", "DAVIS"],
            "b": ["unseen drugs, fold 1", "KIBA unseen drugs", "KIBA"],
            "c": ["TAPE"],
            "d": ["TAPE stability", "TAPE"],
            "e": ["NewBench hard", "NewBench"],
            "f": ["Held-out set"],
            "g": ["Loop A"],
            "h": ["External part"],
        },
    )
    kiba = data_records.entry_id("dataset", "KIBA")
    unseen = data_records.part_id(kiba, "KIBA unseen drugs")
    fold = data_records.part_id(unseen, "unseen drugs, fold 1")
    # a part of a dataset the store holds: the part is made under the store's record, which is not written again
    cold = data_records.part_id("ds-davis", "Davis cold-target split")
    assert data.of({"pred_id": "a"}) == {
        "data": cold,
        "benchmark": None,
        "subset": "Davis cold-target split",
        "within": ["ds-davis"],
    }
    assert (
        data.records[cold]["links"] == [{"relation": "part_of", "target_id": "ds-davis"}]
        and "ds-davis" not in data.records
    )
    assert data.records[cold]["kind"] == "dataset_subset" and data.records[cold]["status"] == "needs_review"
    # a part of a part of a new dataset: three records, each part of the one above
    assert data.of({"pred_id": "b"}) == {
        "data": fold,
        "benchmark": None,
        "subset": "unseen drugs, fold 1",
        "within": [unseen, kiba],
    }
    assert data.records[fold]["links"] == [{"relation": "part_of", "target_id": unseen}]
    assert data.records[unseen]["links"] == [{"relation": "part_of", "target_id": kiba}]
    made = data.records[kiba]
    assert made["kind"] == "dataset" and made["links"] == [] and made["source_ids"] == ["src-x"]
    assert made["attributes"] == {
        "printed_names": ["KIBA set"],
        "citation": "Tang et al. 2014",
        "introduced_by_source": False,
        "missing_metadata": {"accession": {"reason": "unextracted"}},
    }
    assert made["description"] == "Kinase bioactivities."
    assert data.records[unseen]["attributes"]["missing_metadata"] == {"citation": {"reason": "unreported"}}
    # a benchmark alone is no data; a part of a benchmark the store holds is data used in it
    assert data.of({"pred_id": "c"}) == {"data": None, "benchmark": "bm-tape", "subset": None, "within": []}
    stability = data_records.part_id("bm-tape", "TAPE stability")
    assert data.of({"pred_id": "d"}) == {
        "data": stability,
        "benchmark": "bm-tape",
        "subset": "TAPE stability",
        "within": [],
    }
    assert data.records[stability]["links"] == [{"relation": "used_in", "target_id": "bm-tape"}]
    # so is a part of a benchmark made here, which stays public as long as the part does (rule R11)
    bench = data_records.entry_id("benchmark", "NewBench")
    hard = data_records.part_id(bench, "NewBench hard")
    assert data.of({"pred_id": "e"}) == {"data": hard, "benchmark": bench, "subset": "NewBench hard", "within": []}
    assert (
        data.records[hard]["links"] == [{"relation": "used_in", "target_id": bench}]
        and data.records[bench]["attributes"]["introduced_by_source"] is True
    )
    assert "accession" not in data.records[bench]["attributes"]["missing_metadata"]
    # a part with no whole is a dataset of its own; a whole the list does not hold is a dataset of that name
    alone = data_records.entry_id("dataset", "Held-out set")
    assert data.of({"pred_id": "f"}) == {"data": alone, "benchmark": None, "subset": None, "within": []}
    assert data.of({"pred_id": "g"})["data"] and data.of({"pred_id": "g"}) == data.of({"pred_id": "g"})
    outside = data_records.entry_id("dataset", "ChEMBL 33")
    assert data.records[data.of({"pred_id": "h"})["data"]]["links"] == [{"relation": "part_of", "target_id": outside}]
    assert data.records[outside]["description"].startswith("Named in src-x")
    assert data.of({"pred_id": "z"}) is None
    assert data.summary() == {
        "data_entries": 13,
        "data_linked": 2,
        "data_made": len(data.records),
        "data_made_named_as_stored": 2,
        "values_on_named_data": 9,
        "values_on_a_benchmark_only": 1,
        "values_unnamed": 1,
    }
    assert set(data_records.REPORTED) == set(data.summary())
    copies = data.second_copies(list(data.records.values()), limit=1)
    assert [(c["name"], c["stored"]) for c in copies] == [
        ("KIBA", [{"id": "ds-kiba-long", "name": "KIBA, 229 kinases (Tang 2014)"}]),
        ("Held-out set", [{"id": "ds-held", "name": "HeldOutSet v2"}]),
    ]


def test_a_stored_record_matches_by_its_printed_name_only_for_its_own_paper():
    listed = [DataSource(name="BindingDB-cold", kind="part", part_of="BindingDB"), DataSource(name="PDBbind")]
    data = named(listed, {"a": ["BindingDB-cold"], "b": ["PDBbind"]})
    assert data.of({"pred_id": "a"})["data"] == "ds-own" and data.of({"pred_id": "a"})["subset"] == "BindingDB-cold"
    # another paper's cut of PDBbind is not the PDBbind this paper names, nor is a benchmark of that name
    assert data.of({"pred_id": "b"})["data"] == data_records.entry_id("dataset", "PDBbind")
    assert data.linked == {"BindingDB-cold"}


def test_a_record_another_paper_wrote_gains_this_paper_and_its_spellings():
    kiba = data_records.entry_id("dataset", "KIBA")
    before = {
        kiba: {
            "id": kiba,
            "kind": "dataset",
            "name": "Kiba",
            "status": "needs_review",
            "source_ids": ["src-a"],
            "links": [],
            "attributes": {"printed_names": ["KIBA dataset"], "introduced_by_source": True},
        },
        data_records.entry_id("benchmark", "NewBench"): {
            "id": "x",
            "kind": "benchmark",
            "name": "NewBench",
            "source_ids": ["src-x"],
        },
    }
    data = named(LISTED, {"a": ["KIBA"], "b": ["NewBench"]}, before)
    data.of({"pred_id": "a"}), data.of({"pred_id": "b"})
    assert data.records[kiba]["source_ids"] == ["src-a", "src-x"] and data.records[kiba]["name"] == "Kiba"
    assert data.records[kiba]["attributes"] == {
        "printed_names": ["KIBA dataset", "KIBA set"],
        "introduced_by_source": True,
    }
    assert data.records[data_records.entry_id("benchmark", "NewBench")]["source_ids"] == ["src-x"]
    assert "printed_names" not in data.records[data_records.entry_id("benchmark", "NewBench")]["attributes"]


def evaluation(rid, data):
    return {
        "id": rid,
        "kind": "evaluation",
        "links": [{"relation": "system", "target_id": "c"}, {"relation": "data", "target_id": data}],
    }


def test_a_batch_brings_the_wholes_its_evaluations_rest_on():
    made = {
        "whole": {"id": "whole", "kind": "dataset", "links": [], "attributes": {"citation": "x"}},
        "part": {
            "id": "part",
            "kind": "dataset_subset",
            "links": [{"relation": "part_of", "target_id": "whole"}],
            "attributes": {},
        },
        "idle": {"id": "idle", "kind": "dataset", "links": [], "attributes": {}},
    }
    batch = [evaluation("e1", "part"), evaluation("e2", "ds-davis"), {"id": "r", "kind": "result", "links": []}]
    brought = data_records.used(batch, made, "writer.py")
    assert [r["id"] for r in brought] == ["part", "whole"]
    assert brought[1]["attributes"] == {"promoted_by": "writer.py from the paper's list of its data", "citation": "x"}
    assert data_records.without_whole([*batch, *brought], STORE) == []
    # without the whole, the part's evaluation would leave the public set with it; so would one on data nobody holds
    assert data_records.without_whole([*batch, brought[0]], STORE) == ["e1"]
    assert data_records.without_whole([evaluation("e3", "gone"), *batch, *brought], STORE) == ["e3"]
    looped = {"id": "p2", "kind": "dataset_subset", "links": [{"relation": "part_of", "target_id": "p2"}]}
    assert data_records.without_whole([evaluation("e4", "p2"), looped], STORE) == []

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
    "ds-other": {"id": "ds-other", "kind": "dataset", "name": "Stability (TAPE report)"},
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
        version="v2",
    ),
    DataSource(name="KIBA unseen drugs", kind="part", part_of="KIBA"),
    DataSource(name="unseen drugs, fold 1", kind="part", part_of="KIBA unseen drugs", split=True),
    DataSource(name="TAPE", kind="benchmark"),
    DataSource(name="TAPE stability", printed=["Stability"], kind="part", part_of="TAPE"),
    DataSource(name="NewBench", kind="benchmark", own=True),
    DataSource(name="NewBench hard", kind="part", part_of="NewBench"),
    DataSource(name="Held-out set", kind="part"),
    DataSource(name="Loop A", kind="part", part_of="Loop B"),
    DataSource(name="Loop B", kind="part", part_of="Loop A"),
    DataSource(name="External part", kind="part", part_of="ChEMBL 33"),
    DataSource(name="Davis", kind="benchmark"),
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
        [DataSource(name="kiba", version="V2"), DataSource(name="KIBA: unseen drugs", kind="part", part_of="kiba")],
        {"a": ["KIBA: unseen drugs"]},
    )
    assert one.of({"pred_id": "a"})["data"] == two.of({"pred_id": "a"})["data"] and set(one.records) == set(two.records)


def test_a_value_on_a_division_and_on_other_data_links_the_data_and_keeps_the_division_as_its_split():
    names = {"a": ["unseen drugs, fold 1", "Davis cold-target split", "KIBA unseen drugs", "KIBA", "DAVIS"]}
    on = named(LISTED, names).of({"pred_id": "a"})
    assert on["data"] == data_records.part_id("ds-davis", "Davis cold-target split")
    assert (on["subset"], on["split"]) == ("Davis cold-target split", "unseen drugs, fold 1")
    # the wholes of the division itself are not that other data
    alone = named(LISTED, {"a": names["a"][:1] + names["a"][2:4]}).of({"pred_id": "a"})
    assert (alone["subset"], alone["split"]) == (None, "unseen drugs, fold 1") and alone["data"] != on["data"]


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
            "i": ["Davis"],
        },
    )
    kiba = data_records.entry_id("dataset", "KIBA", "v2")
    unseen = data_records.part_id(kiba, "KIBA unseen drugs")
    fold = data_records.part_id(unseen, "unseen drugs, fold 1")
    # a part of a dataset the store holds: the part is made under the store's record, which is not written again
    cold = data_records.part_id("ds-davis", "Davis cold-target split")
    assert data.of({"pred_id": "a"}) == {
        "data": cold,
        "benchmark": None,
        "subset": "Davis cold-target split",
        "split": None,
        "version": None,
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
        "subset": None,
        "split": "unseen drugs, fold 1",
        "version": "v2",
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
        "version": "v2",
        "missing_metadata": {"accession": {"reason": "unextracted"}},
    }
    assert made["description"] == "Kinase bioactivities."
    assert data.records[unseen]["attributes"]["missing_metadata"] == {"citation": {"reason": "unreported"}}
    # a benchmark alone is no data; a part of a benchmark the store holds is data used in it
    assert data.of({"pred_id": "c"}) == {
        "data": None,
        "benchmark": "bm-tape",
        "subset": None,
        "within": [],
        "split": None,
        "version": None,
    }
    stability = data_records.part_id("bm-tape", "TAPE stability")
    assert data.of({"pred_id": "d"}) == {
        "data": stability,
        "benchmark": "bm-tape",
        "subset": "TAPE stability",
        "split": None,
        "version": None,
        "within": [],
    }
    assert data.records[stability]["links"] == [{"relation": "used_in", "target_id": "bm-tape"}]
    # so is a part of a benchmark made here, which stays public as long as the part does (rule R11)
    bench = data_records.entry_id("benchmark", "NewBench")
    hard = data_records.part_id(bench, "NewBench hard")
    assert data.of({"pred_id": "e"}) == {
        "data": hard,
        "benchmark": bench,
        "subset": "NewBench hard",
        "within": [],
        "split": None,
        "version": None,
    }
    assert (
        data.records[hard]["links"] == [{"relation": "used_in", "target_id": bench}]
        and data.records[bench]["attributes"]["introduced_by_source"] is True
    )
    assert "accession" not in data.records[bench]["attributes"]["missing_metadata"]
    # a part with no whole is a dataset of its own; a whole the list does not hold is a dataset of that name
    alone = data_records.entry_id("dataset", "Held-out set")
    assert data.of({"pred_id": "f"}) == {
        "data": alone,
        "benchmark": None,
        "subset": None,
        "within": [],
        "split": None,
        "version": None,
    }
    assert data.of({"pred_id": "g"})["data"] and data.of({"pred_id": "g"}) == data.of({"pred_id": "g"})
    outside = data_records.entry_id("dataset", "ChEMBL 33")
    assert data.records[data.of({"pred_id": "h"})["data"]]["links"] == [{"relation": "part_of", "target_id": outside}]
    assert data.records[outside]["description"].startswith("Named in src-x")
    # the list calls a stored dataset a benchmark: the store's record and its kind stand
    assert data.of({"pred_id": "i"})["data"] == "ds-davis" and data.of({"pred_id": "i"})["benchmark"] is None
    assert data.of({"pred_id": "z"}) is None
    assert data.summary() == {
        "data_entries": 14,
        "data_linked": 3,
        "data_made": len(data.records),
        "data_made_named_as_stored": 2,
        "values_on_named_data": 11,
        "values_on_a_benchmark_only": 1,
        "values_unnamed": 1,
    }
    assert set(data_records.REPORTED) == set(data.summary())
    copies = data.second_copies(list(data.records.values()), limit=1)
    assert [(c["name"], c["stored"]) for c in copies] == [
        ("KIBA", [{"id": "ds-kiba-long", "name": "KIBA, 229 kinases (Tang 2014)"}]),
        ("Held-out set", [{"id": "ds-held", "name": "HeldOutSet v2"}]),
    ]


R12 = {
    "bm-atom": {
        "id": "bm-atom",
        "kind": "benchmark",
        "name": "ATOM3D",
        "attributes": {"printed_names": ["ATOM3D tasks"]},
    },
    "bm-else": {
        "id": "bm-else",
        "kind": "benchmark",
        "name": "OtherBench",
        "attributes": {"reported_name": "Other tasks"},
    },
    "pr-msp": {
        "id": "pr-msp",
        "kind": "protocol",
        "name": "MSP task",
        "links": [{"relation": "part_of", "target_id": "bm-atom"}],
    },
    "ds-msp": {
        "id": "ds-msp",
        "kind": "dataset",
        "name": "ATOM3D MSP (ATOM3D split)",
        "source_ids": ["src-a"],
        "attributes": {"printed_names": ["MSP"]},
    },
    "ev-msp": {
        "id": "ev-msp",
        "kind": "evaluation",
        "links": [{"relation": "assessment", "target_id": "pr-msp"}, {"relation": "data", "target_id": "ds-msp"}],
    },
    "ev-bare": {"id": "ev-bare", "kind": "evaluation", "links": [{"relation": "data", "target_id": "ds-msp"}]},
    "ds-lba": {
        "id": "ds-lba",
        "kind": "dataset_subset",
        "name": "ATOM3D LBA (ATOM3D split)",
        "source_ids": ["src-a"],
        "attributes": {"source_dataset_label": "LBA"},
        "links": [{"relation": "used_in", "target_id": "bm-atom"}],
    },
    "ds-pdb": {
        "id": "ds-pdb",
        "kind": "dataset",
        "name": "Protein Data Bank",
        "source_ids": ["src-p"],
        "attributes": {"whole_resource": True, "printed_names": ["PDB"]},
    },
    "ds-pdb-cut": {
        "id": "ds-pdb-cut",
        "kind": "dataset",
        "name": "PDB cold split (Khoo)",
        "source_ids": ["src-p"],
        "attributes": {"printed_names": ["Cold PDB"]},
    },
    "ds-kiba-cut": {
        "id": "ds-kiba-cut",
        "kind": "dataset",
        "name": "KIBA cold-drug test set (PLABench)",
        "source_ids": ["src-p"],
        "attributes": {"reported_name": "Kiba"},
    },
}


def r12_candidates(item, catalogue, slot):
    """The catalogue knows the two benchmarks by name, and the PLABench cut by its reported name."""
    names = {"benchmark": {"atom3d": "bm-atom", "otherbench": "bm-else"}, "dataset": {"kiba": "ds-kiba-cut"}}[slot]
    return [((3, 1, 1), names[label.casefold()], label) for label in item["labels"] if label.casefold() in names]


def test_a_printed_name_on_a_stored_record_matches_only_within_what_the_record_belongs_to():
    """Rule R12."""

    def of(listed, *names):
        catalogue = types.SimpleNamespace(store=types.SimpleNamespace(records=R12))
        on = {name: [name] for name in names}
        data = data_records.Named(listed, on, catalogue, r12_candidates, "src-x", R12)
        return [data.of({"pred_id": name})["data"] for name in names]

    def under(whole):
        parts = [DataSource(name=name, kind="part", part_of=whole) for name in ("MSP", "LBA")]
        return [DataSource(name=whole, kind="benchmark"), *parts]

    # listed under ATOM3D: the stored ATOM3D records, by their evaluations' benchmark or their own link
    assert of(under("ATOM3D"), "MSP", "LBA") == ["ds-msp", "ds-lba"]
    # under another benchmark, or under none: not that record
    assert of(under("OtherBench"), "MSP") == [data_records.part_id("bm-else", "MSP")]
    assert of([DataSource(name="MSP")], "MSP") == [data_records.entry_id("dataset", "MSP")]
    # a benchmark's reviewed spellings stand for the benchmark in any paper's list, and its parts follow;
    # the name one paper reported it under does not
    assert of(under("ATOM3D tasks"), "MSP") == ["ds-msp"]
    assert of(
        [DataSource(name="Other tasks", kind="benchmark"), DataSource(name="MSP", kind="part", part_of="Other tasks")],
        "MSP",
    ) == [data_records.part_id(data_records.entry_id("benchmark", "Other tasks"), "MSP")]
    # a dataset marked as a whole resource is not a cut: its reviewed spellings stand in any list that
    # calls it a dataset, and a part listed under it is made as a part of it
    assert of([DataSource(name="PDB")], "PDB") == ["ds-pdb"]
    listed = [DataSource(name="PDB"), DataSource(name="PDB 2020 set", kind="part", part_of="PDB")]
    assert of(listed, "PDB 2020 set") == [data_records.part_id("ds-pdb", "PDB 2020 set")]
    assert of([DataSource(name="PDB", kind="benchmark")], "PDB") == [None]  # a benchmark of that name is another thing
    assert of([DataSource(name="Cold PDB")], "Cold PDB") == [data_records.entry_id("dataset", "Cold PDB")]
    # "Kiba" under no benchmark never lands on another paper's cut, though the catalogue knows the cut by that name
    assert of([DataSource(name="Kiba")], "Kiba") == [data_records.entry_id("dataset", "Kiba")]


def test_a_stored_record_matches_by_its_printed_name_only_for_its_own_paper():
    listed = [DataSource(name="BindingDB-cold", kind="part", part_of="BindingDB"), DataSource(name="PDBbind")]
    data = named(listed, {"a": ["BindingDB-cold"], "b": ["PDBbind"]})
    assert data.of({"pred_id": "a"})["data"] == "ds-own" and data.of({"pred_id": "a"})["subset"] == "BindingDB-cold"
    # another paper's cut of PDBbind is not the PDBbind this paper names, nor is a benchmark of that name
    assert data.of({"pred_id": "b"})["data"] == data_records.entry_id("dataset", "PDBbind")
    assert data.linked == {"BindingDB-cold"}


def test_a_record_another_paper_wrote_gains_this_paper_and_its_spellings():
    kiba = data_records.entry_id("dataset", "KIBA", "v2")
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


def rebuilt(rid, evaluation):
    return {"id": rid, "kind": "result", "links": [{"relation": "evaluation", "target_id": evaluation}]}


def on_data(rid, data, system="c", assessment="p", subset=None):
    comparison = {"protocol_id": assessment, "split": None, **({"subset": subset} if subset else {})}
    links = [
        {"relation": "system", "target_id": system},
        {"relation": "assessment", "target_id": assessment},
        {"relation": "data", "target_id": data},
    ]
    return {"id": rid, "kind": "evaluation", "links": links, "attributes": {"comparison": comparison}}


def test_a_pinned_evaluation_whose_values_the_list_splits_keeps_one_target_and_is_reported():
    stored = {
        "old-1": on_data("old-1", "ds-old"),
        "old-2": on_data("old-2", "ds-old"),
        "old-4": {"id": "old-4", "links": []},
    }
    batch = [
        on_data("intake-w-eval-a", "part-1", subset="fold 1"),
        on_data("intake-w-eval-b", "part-2", subset="fold 2"),
        on_data("intake-w-eval-c", "part-1", system="c2"),
        on_data("intake-w-eval-d", "part-3", system="c3"),
        on_data("intake-w-eval-e", "part-4", system="c3"),
        rebuilt("r1", "intake-w-eval-a"),
        rebuilt("r2", "intake-w-eval-b"),
        rebuilt("r3", "intake-w-eval-b"),
        rebuilt("r4", "intake-w-eval-c"),
        rebuilt("r5", "intake-w-eval-a"),
        rebuilt("r6", "intake-w-eval-d"),
        rebuilt("r7", "intake-w-eval-e"),
        rebuilt("r8", "gone"),
        {"id": "part-1", "kind": "dataset_subset", "links": []},
    ]
    # old-1's results sit on two parts: one evaluation again, on the stored data; old-2 has one target;
    # old-3 spans two systems, which is not the list's doing; old-4 has no stored data link to keep
    moved = {
        "old-1": ["r1", "r2", "r3", "r1", "lost"],
        "old-2": ["r4"],
        "old-3": ["r4", "r1"],
        "old-4": ["r6", "r7"],
        "old-5": ["r8"],
    }
    out, mixes = data_records.kept_whole(batch, moved, stored)
    assert mixes == [{"evaluation": "old-1", "data": {"part-1": 1, "part-2": 2}}]
    by_id = {r["id"]: r for r in out}
    whole = by_id[data_records.target(by_id["r1"], "evaluation")]
    assert {data_records.target(by_id[r], "evaluation") for r in ("r1", "r2", "r3")} == {whole["id"]}
    assert whole["id"].startswith("intake-w-eval-") and whole["id"] not in {"intake-w-eval-a", "intake-w-eval-b"}
    assert data_records.target(whole, "data") == "ds-old" and data_records.target(whole, "system") == "c"
    assert whole["attributes"]["comparison"] == {"protocol_id": "p", "split": None}
    # a result of the same new evaluation that the pin does not hold stays where it was; an emptied evaluation goes
    assert data_records.target(by_id["r5"], "evaluation") == "intake-w-eval-a" and "intake-w-eval-b" not in by_id
    assert data_records.target(by_id["r6"], "evaluation") == "intake-w-eval-d" and "part-1" in by_id
    # the same subset on every one of them is kept; nothing to keep whole leaves the batch as it is
    same = [
        on_data("intake-w-eval-a", "part-1", subset="test"),
        on_data("intake-w-eval-b", "part-2", subset="test"),
        rebuilt("r1", "intake-w-eval-a"),
        rebuilt("r2", "intake-w-eval-b"),
    ]
    out, mixes = data_records.kept_whole(same, {"old-1": ["r1", "r2"]}, stored)
    assert (
        next(r for r in out if r["kind"] == "evaluation")["attributes"]["comparison"]["subset"] == "test"
        and len(mixes) == 1
    )
    apart = [
        dict(e, attributes={"comparison": {"protocol_id": "p", "split": s, "dataset_version": "v1"}})
        for e, s in zip(same[:2], ("f1", "f2"), strict=True)
    ]
    out, _ = data_records.kept_whole([*apart, *same[2:]], {"old-1": ["r1", "r2"]}, stored)
    assert next(r for r in out if r["kind"] == "evaluation")["attributes"]["comparison"] == {
        "protocol_id": "p",
        "split": None,
        "dataset_version": "v1",
    }
    assert data_records.kept_whole(batch, {"old-2": ["r4"]}, stored) == (batch, [])

"""Refusals and reports of the object store, and small rules of the metadata writer."""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import crate  # noqa: E402
import migrate  # noqa: E402
import ocfl_store as ocfl  # noqa: E402
import validate  # noqa: E402

CREATED = "2026-12-23T00:00:00Z"


def test_a_version_is_refused_for_another_object_or_for_bytes_nobody_holds():
    inventory, _ = ocfl.plan_version("doi:1", {"a.txt": b"one"}, None, CREATED, "first", migrate.USER)
    with pytest.raises(ValueError, match="inventory for doi:1 does not match doi:2"):
        ocfl.plan_version("doi:2", {"a.txt": b"one"}, inventory, CREATED, "second", migrate.USER)
    with pytest.raises(ValueError, match="doi:1: no bytes for b.txt, which the object does not hold yet"):
        ocfl.plan_version(
            "doi:1",
            {"a.txt": ocfl.sha256(b"one"), "b.txt": ocfl.sha256(b"two")},
            inventory,
            CREATED,
            "second",
            migrate.USER,
        )


def test_an_object_reports_a_changed_inventory_and_missing_or_extra_files(tmp_path):
    obj = tmp_path / "o"
    inventory, writes = ocfl.plan_version(
        "doi:1", {"a.txt": b"one", "b.txt": b"two"}, None, CREATED, "first", migrate.USER
    )
    ocfl.write_version(obj, inventory, writes)
    (obj / "v1/content/a.txt").unlink()
    (obj / "v1/content/extra.txt").write_bytes(b"not listed")
    (obj / "inventory.json").write_bytes((obj / "inventory.json").read_bytes() + b"\n")
    assert sorted(ocfl.check_object(obj)) == [
        "inventory sidecar does not match inventory.json",
        "missing v1/content/a.txt",
        "unlisted v1/content/extra.txt",
    ]


def test_the_command_counts_valid_objects(tmp_path, capsys):
    root = tmp_path / "root"
    ocfl.init_root(root, "A test storage root.\n")
    assert validate.main(["validate.py", str(root)]) == 0
    assert capsys.readouterr().out == "0 of 0 objects valid; storage root valid\n"
    (root / ocfl.ROOT_DECLARATION).unlink()
    assert validate.main(["validate.py", str(root)]) == 1
    assert "storage root INVALID" in capsys.readouterr().out


def test_names_licences_and_dates_fall_back_in_order():
    assert crate.origin_name("https://github.com/org/repo/blob/main/data/Table 1.csv") == "data/" + crate.slug(
        "Table 1.csv"
    )
    assert crate.origin_name("https://github.com/org/repo/blob/main") == "index"
    assert (
        crate.licence_url("arXiv licence, see https://arxiv.org/licenses/nonexclusive-distrib/1.0/")
        == "http://arxiv.org/licenses/nonexclusive-distrib/1.0/"
    )
    assert crate.published({"files": [{}], "versions": [{}]}) == (None, None)
    assert crate.published({"files": [{"first_seen_at": "2026-05-04T10:00:00Z"}, {}]}) == ("2026-05-04", "retrieval")

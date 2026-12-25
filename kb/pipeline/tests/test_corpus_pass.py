from __future__ import annotations

import json
import sqlite3

import pytest

from kb.pipeline import cli, corpus_pass
from kb.pipeline.contracts import Envelope
from kb.pipeline.store import Store

NAMES = {"pdb": {("d-pdb", "dataset"): "PDB"}}


def put(root, work_id, texts, version="v1", created_at="2026-01-01T00:00:00Z", status="ok"):
    rows = [{"by": "tagger", "place": "p1", "role": "body", "text": t, "kind": "dataset", "score": 0.9} for t in texts]
    env = Envelope(
        stage="mentions",
        version=version,
        contract="c",
        work_id=work_id,
        inputs=[],
        input_sha256="0" * 64,
        status=status,
        created_at=created_at,
        payload={"work_id": work_id, "mentions": rows},
    )
    Store(root).write("mentions", env)


def test_rule_a_whole_corpus_output_is_written_under_its_inputs_and_never_changed(tmp_path):
    put(tmp_path, "doi:10.1/a", ["PDB", "UniRef50"])
    put(tmp_path, "doi:10.1/b", ["UniRef50"])
    first = corpus_pass.names(tmp_path, lambda: NAMES)
    out = tmp_path / first["folder"]
    assert out.parent.parent == tmp_path / "derived" / "corpus" / "names" and first["papers"] == 2
    manifest = json.loads((out / "manifest.json").read_text())
    # the manifest lists every input: each paper's mentions and the records' names
    assert [(i["stage"], i["work_id"]) for i in manifest["inputs"]] == [
        ("mentions", "doi:10.1/a"),
        ("mentions", "doi:10.1/b"),
        ("records", ""),
    ]
    assert manifest["input_hash"] == out.name and manifest["version"] == corpus_pass.names_version()
    assert corpus_pass.current(tmp_path, "names") == out
    data = corpus_pass.read(out, "names.sqlite")
    (tmp_path / "names.sqlite").write_bytes(data)
    db = sqlite3.connect(tmp_path / "names.sqlite")
    assert db.execute("select name, papers, held from name order by key").fetchall() == [
        ("PDB", 1, 1),
        ("UniRef50", 2, 0),
    ]
    # the same inputs give the same folder, and what is there is not written again
    stamp = (out / "manifest.json").stat().st_mtime_ns
    assert corpus_pass.names(tmp_path, lambda: NAMES)["folder"] == first["folder"]
    assert (out / "manifest.json").stat().st_mtime_ns == stamp
    # a new paper, or a change to the records, is a new folder beside the old one
    put(tmp_path, "doi:10.1/c", ["PDB"])
    second = corpus_pass.names(tmp_path, lambda: NAMES)
    assert second["folder"] != first["folder"] and second["papers"] == 3 and out.is_dir()
    assert corpus_pass.current(tmp_path, "names") == tmp_path / second["folder"]
    assert corpus_pass.names(tmp_path, dict)["folder"] not in (first["folder"], second["folder"])


def test_the_same_inputs_give_the_same_files(tmp_path):
    for root in (tmp_path / "one", tmp_path / "two"):
        put(root, "doi:10.1/a", ["PDB", "UniRef50"])
        put(root, "doi:10.1/b", ["UniRef50"])
    one, two = (corpus_pass.names(tmp_path / n, lambda: NAMES) for n in ("one", "two"))
    assert one["files"] == two["files"] and one["folder"] == two["folder"]


def test_the_newest_output_of_each_paper_is_read_and_a_changed_file_is_refused(tmp_path, capsys, monkeypatch):
    put(tmp_path, "doi:10.1/a", ["Old Name"], version="v1")
    put(tmp_path, "doi:10.1/a", ["PDB"], version="v2", created_at="2026-02-01T00:00:00Z")
    put(tmp_path, "doi:10.1/b", ["Lost"], status="error")
    (tmp_path / "derived" / "mentions" / "v2" / "_version.json").write_text("{}")  # not an output
    assert [(e.work_id, e.version) for e in corpus_pass.newest_mentions(tmp_path)] == [("doi:10.1/a", "v2")]
    assert corpus_pass.current(tmp_path, "names") is None
    monkeypatch.setattr(cli.mentions_stage, "record_names", lambda: NAMES)
    assert cli.main(["corpus", "names", "--root", str(tmp_path)]) == 0
    said = json.loads(capsys.readouterr().out)
    out = tmp_path / said["folder"]
    assert said["papers"] == 1 and list(said["files"]) == ["names.sqlite"]
    (out / "names.sqlite").write_bytes(b"changed")
    with pytest.raises(ValueError, match="not the file its manifest names"):
        corpus_pass.read(out, "names.sqlite")
    # an output with no manifest was not finished: it is not current
    (out / "manifest.json").unlink()
    assert corpus_pass.current(tmp_path, "names") is None

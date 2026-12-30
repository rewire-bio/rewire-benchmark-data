"""Tests for whole-corpus same_names pass, lowercase tool retention, export indexes, and corpus_same."""

from __future__ import annotations

import json
import sqlite3
from pathlib import Path

import numpy as np
import pytest

from kb.pipeline import cli, corpus_db, corpus_pass, export, same_names
from kb.pipeline.contracts import Envelope, Mention, Mentions
from kb.pipeline.store import Store


def _put_mentions(root: Path, work_id: str, items: list[tuple[str, str]], by: str = "tagger") -> None:
    rows = [
        Mention(by=by, place="p1", role="body", text=text, kind=kind, score=0.9).model_dump() for text, kind in items
    ]
    env = Envelope(
        stage="mentions",
        version="v1",
        contract="c",
        work_id=work_id,
        inputs=[],
        input_sha256="0" * 64,
        status="ok",
        created_at="2026-01-01T00:00:00Z",
        payload={"work_id": work_id, "mentions": rows},
    )
    Store(root).write("mentions", env)


def _fake_embed(texts: list[str]) -> np.ndarray:
    """Deterministic unit vectors grouping related test names together."""
    out = []
    for t in texts:
        low = t.lower()
        if "clinvar" in low:
            vec = [1.0, 0.05 if "db" in low or "database" in low else 0.0, 0.0]
        elif "gencode" in low:
            vec = [0.0, 1.0, 0.0]
        elif "alpha" in low and "tool" in low:
            vec = [0.0, 0.0, 1.0]
        elif "alpha" in low:
            vec = [0.0, 1.0, 0.0]
        else:
            vec = [0.0, 0.0, 1.0]
        out.append(vec)
    return np.asarray(out, dtype="float32")


def test_numbers_strips_thousand_commas_and_lowercases_suffixes() -> None:
    assert same_names.numbers("1,000 genomes") == ("1000",)
    assert same_names.numbers("GENCODE v24A") == ("24a",)
    assert same_names.numbers("GENCODE v24a") == same_names.numbers("GENCODE v24A")
    assert same_names.numbers("ICML'17") != same_names.numbers("ICML'20")


def test_same_names_build_summary_and_lowercase_tools(tmp_path: Path, monkeypatch, capsys) -> None:
    _put_mentions(
        tmp_path,
        "doi:10.1/a",
        [("ClinVar", "dataset"), ("ClinVar database", "dataset"), ("GENCODE v24", "dataset"), ("kallisto", "system")],
    )
    _put_mentions(
        tmp_path,
        "doi:10.1/b",
        [
            ("ClinVar", "dataset"),
            ("ClinVar db", "dataset"),
            ("GENCODE v46", "dataset"),
            ("kallisto", "system"),
            ("salmon", "system"),
        ],
    )
    # Lowercase tools and systems seen in >= 2 papers stay proper
    built = corpus_db.build(
        [(e.work_id, Mentions.model_validate(e.payload)) for e in corpus_pass.newest_mentions(tmp_path)], {}
    )
    proper = {row[0]: row[1] for row in built.execute("select name, proper from name").fetchall()}
    assert proper["kallisto"] == 1 and proper["salmon"] == 1

    # Missing names/groups refused cleanly
    with pytest.raises(ValueError, match="build them first"):
        corpus_pass.same(tmp_path, _fake_embed)

    corpus_pass.names(tmp_path, lambda: {})
    corpus_pass.groups(tmp_path)
    out = corpus_pass.same(tmp_path, _fake_embed, "fake")
    assert out["pairs"] >= 2 and out["same"] >= 1 and out["kept_apart_by_numbers"] >= 1

    # Direct same_names.same_as check
    same_dir = corpus_pass.current(tmp_path, corpus_pass.SAME)
    assert same_dir is not None
    db = sqlite3.connect(":memory:")
    db.deserialize(corpus_pass.read(same_dir, corpus_pass.SAME_FILE))
    hits = same_names.same_as(db, "clinvar")
    assert any(h["name"] == "ClinVar database" and h["same"] for h in hits)
    assert same_names.same_as(db, "gencodev24") == []
    assert any(not h["numbers_agree"] for h in same_names.same_as(db, "gencodev24", every=True))
    # Noun-rule pair with orthogonal vectors still enters pair table (covers same_names.py:79-80)
    names_orth = sqlite3.connect(":memory:")
    names_orth.executescript(corpus_db.SCHEMA)
    names_orth.execute("insert into name values('alpha','Alpha','dataset',2,2,1,0)")
    names_orth.execute("insert into name values('alphatool','Alpha tool','dataset',2,2,1,0)")
    groups_orth = sqlite3.connect(":memory:")
    groups_orth.execute("create table member(key text, kind text, grp text, noun text)")
    groups_orth.execute("insert into member values('alphatool','dataset','alpha','tool')")
    orth_db = same_names.build(names_orth, groups_orth, _fake_embed)
    assert orth_db.execute("select noun, same from pair").fetchall() == [(1, 1)]
    orth_db.close()
    names_orth.close()
    groups_orth.close()
    db.close()

    # Verify judged rules directly
    assert same_names.judged(0.96, 50.0, False, True)
    assert same_names.judged(0.94, 92.0, False, True)
    assert not same_names.judged(0.99, 99.0, True, False)
    assert same_names.judged(0.50, 10.0, True, True)

    # CLI refuses without PIPELINE_EMBEDDER
    monkeypatch.delenv("PIPELINE_EMBEDDER", raising=False)
    with pytest.raises(SystemExit, match="PIPELINE_EMBEDDER"):
        cli.main(["corpus", "same", "--root", str(tmp_path)])
    monkeypatch.setenv("PIPELINE_EMBEDDER", "fastembed:test-model")
    monkeypatch.setattr("kb.pipeline.stages.embed.fastembed", lambda m: (_fake_embed, m))
    assert cli.main(["corpus", "same", "--root", str(tmp_path)]) == 0
    assert json.loads(capsys.readouterr().out)["same"] >= 1

    # Export writes corpus_same and lower(work_id) + same_name_lookup indexes
    sqlite_out = tmp_path / "extracted.sqlite"
    res = export.export(tmp_path, sqlite_out, "deadbeef", record_names=lambda: {})
    assert res["rows"]["corpus_same"] >= 1
    conn = sqlite3.connect(sqlite_out)
    indexes = {row[0] for row in conn.execute("select name from sqlite_master where type='index'").fetchall()}
    assert "value_work_lower" in indexes
    assert "archive_work_work_lower" in indexes
    assert "same_name_lookup" in indexes
    assert conn.execute("select count(*) from corpus_same").fetchone()[0] >= 1
    conn.close()

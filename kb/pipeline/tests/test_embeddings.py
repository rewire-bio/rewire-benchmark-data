from __future__ import annotations

import hashlib

import numpy as np
import pytest

from kb.pipeline import cli, embeddings, runner, stages
from kb.pipeline.contracts import Embedded, EvalResult, Structured
from kb.pipeline.stage import Skip
from kb.pipeline.stages import embed as stage_module
from kb.pipeline.store import Store

from .conftest import Fake, make_work
from .test_mentions import DOCUMENT, PAPER
from .test_stages import stored


def embed(texts):
    """Two numbers for a text: how many words, and whether it names Evo."""
    return np.array([[len(t.split()), 10.0 * ("Evo" in t)] for t in texts])


def test_each_passage_has_one_row_of_length_one_and_reference_lists_have_none():
    ids, rows, left_out = embeddings.vectors(DOCUMENT, embed)
    body, reference, caption = (p.id for p in DOCUMENT.passages)
    assert ids == [body, caption] and reference not in ids and left_out == 0  # rule C4: each row names its passage
    assert rows.shape == (2, 2) and rows.dtype == np.float16
    assert np.allclose(np.linalg.norm(rows.astype(float), axis=1), 1, atol=1e-3)
    assert rows[0][1] > 0 and rows[1][1] == 0  # only the body names Evo


def test_a_passage_of_several_pieces_is_their_mean_and_the_limit_is_counted():
    # with a limit of one piece, only the first passage is embedded and the rest are counted (rule C3)
    ids, rows, left_out = embeddings.vectors(DOCUMENT, embed, most=1)
    assert ids == [DOCUMENT.passages[0].id] and len(rows) == 1 and left_out == 1
    assert embeddings.vectors(DOCUMENT, embed, most=0) == ([], pytest.approx(np.zeros((0, 0))), 2)
    # one batch at a time gives the same rows
    assert np.array_equal(embeddings.vectors(DOCUMENT, embed, batch=1)[1], embeddings.vectors(DOCUMENT, embed)[1])
    long = DOCUMENT.model_copy(
        update={"passages": [DOCUMENT.passages[0].model_copy(update={"text": "Evo " + "word " * 400})], "tables": []}
    )
    ids, rows, _ = embeddings.vectors(long, embed)
    assert len(embeddings.pieces(long)[0]) == 3 and len(ids) == 1 and rows.shape == (1, 2)


def test_rule_a_vector_file_is_named_in_the_payload_and_read_only_with_its_hash():
    ids, rows, _ = embeddings.vectors(DOCUMENT, embed)
    entry, data = embeddings.beside(ids, rows, "some/model", "lib==1")
    assert entry.sha256 == hashlib.sha256(data).hexdigest() and entry.bytes == len(data) and entry.format == "npy"
    assert (entry.model, entry.revision, entry.dimension, entry.number) == ("some/model", "lib==1", 2, "float16")
    assert entry.rows == ids
    assert np.array_equal(embeddings.read(entry, data), rows)
    with pytest.raises(ValueError, match="not the file its envelope names"):
        embeddings.read(entry, data + b"x")
    assert embeddings.beside([], np.zeros((0, 0)), "m", "r")[0].dimension == 0


def structure() -> dict[str, Structured]:
    return {"structure": stored((hashlib.sha256(PAPER).hexdigest(), PAPER))["structure"]}


def test_stage_embeds_with_the_named_model_and_holds_the_file_for_the_store(ctx, monkeypatch):
    monkeypatch.setenv(stage_module.ENV, "fastembed:some/model")
    stage = stage_module.EmbedStage()
    asked = []
    ctx.settings["embedder"] = lambda model: asked.append(model) or (embed, "lib==1")
    out = stage.run(make_work(), structure(), ctx)
    assert asked == ["some/model"] and isinstance(out, Embedded) and out.left_out == 0
    entry = out.files[0]
    assert (entry.name, entry.model, len(entry.rows)) == ("passages", "some/model", 2)
    assert list(out.beside()) == ["passages.npy"]
    assert "_held" not in out.model_dump() and Embedded.model_validate(out.model_dump()).beside() == {}
    assert stage.settings() == {"embedder": "fastembed:some/model", "number": "float16"}
    assert {f.name for f in stage.code_files()} == {"embed.py", "embeddings.py", "mentions.py"}
    ev = stage.evaluate(make_work(), out, {}, ctx)
    assert ev.metrics == {"passages": 2, "dimension": 2, "pieces_left_out": 0}


def test_stage_is_skipped_with_no_embedder_and_refuses_an_unknown_library(ctx, monkeypatch):
    monkeypatch.delenv(stage_module.ENV, raising=False)
    stage = stage_module.EmbedStage()
    assert stage.settings() == {}
    with pytest.raises(Skip, match="no embedder"):
        stage.run(make_work(), structure(), ctx)
    monkeypatch.setenv(stage_module.ENV, "other:model")
    with pytest.raises(ValueError, match="must be <library>:<model>"):
        stage_module.chosen()


def test_embed_is_a_pass_and_not_a_stage_that_makes_records(capsys):
    assert [s.name for s in stages.passes()] == ["archive", "structure", "mentions", "embed"]
    assert "embed" not in [s.name for s in stages.default()]
    assert cli.main(["--passes", "stages"]) == 0
    assert [line.split()[0] for line in capsys.readouterr().out.splitlines()] == [s.name for s in stages.passes()]


class Vectors(Fake):
    output = Embedded

    def run(self, work, inputs, ctx):
        ids, rows, left_out = embeddings.vectors(DOCUMENT, embed)
        entry, data = embeddings.beside(ids, rows, "some/model", "lib==1")
        out = Embedded(work_id=work.work_id, files=[entry], left_out=left_out)
        out.keep(entry.name, data)
        return out

    def evaluate(self, work, output, inputs, ctx):
        return EvalResult(status="measured")


def test_rule_the_runner_writes_the_file_beside_its_envelope(tmp_path, ctx):
    store = Store(tmp_path)
    work = make_work()
    runner.run([work], [Vectors("embed")], store, ctx)
    env = store.read("embed", "v1", work.work_id)
    entry = Embedded.model_validate(env.payload).files[0]
    path = store.beside("embed", "v1", work.work_id, "passages.npy")
    assert path.name == store.path("embed", "v1", work.work_id).name.removesuffix(".json") + ".passages.npy"
    assert embeddings.read(entry, path.read_bytes()).shape == (2, 2)
    # the folder's index lists the envelope and not the file beside it
    assert store.reindex("embed") == (1, [])

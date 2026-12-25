"""Stage embed: one vector for each passage of a paper (kb/pipeline/embeddings.py).

A corpus pass (specification, section 6.3), not part of the chain that makes records: it is in
`stages.passes()` and runs when PIPELINE_EMBEDDER=<library>:<model id> names an embedder. The
model runs on this machine and needs the `fastembed` package, which the project does not install.
The vectors are a file beside the envelope (rule P15).
"""

from __future__ import annotations

import functools
import os
import threading
from pathlib import Path
from typing import Any

from pydantic import BaseModel

from kb.pipeline import embeddings, mentions
from kb.pipeline.contracts import Embedded, EvalResult, Structured, Work
from kb.pipeline.stage import Context, Skip, Stage

ENV = "PIPELINE_EMBEDDER"
LIBRARIES = ("fastembed",)
LOADING = threading.Lock()


def chosen(environ: dict[str, str] | None = None) -> tuple[str, str] | None:
    """The embedder, from PIPELINE_EMBEDDER=<library>:<model>; None when unset."""
    value = ((os.environ if environ is None else environ).get(ENV) or "").strip()
    if not value:
        return None
    library, _, model = value.partition(":")
    if library not in LIBRARIES or not model:
        raise ValueError(f"{ENV} must be <library>:<model> with library one of {LIBRARIES}, not {value!r}")
    return library, model


def fastembed(model_id: str) -> tuple[embeddings.Embedder, str]:  # pragma: no cover - loads model weights
    """The embedder and the revision its vectors are stored under, loaded once for the run."""
    with LOADING:
        return _fastembed(model_id)


@functools.cache
def _fastembed(model_id: str) -> tuple[embeddings.Embedder, str]:  # pragma: no cover - loads model weights
    import fastembed as library  # type: ignore[import-not-found]
    import numpy as np

    model = library.TextEmbedding(model_id)
    one_at_a_time = threading.Lock()

    def embed(texts: list[str]) -> np.ndarray:
        with one_at_a_time:
            return np.stack(list(model.embed(texts)))

    return embed, f"fastembed=={library.__version__}"


class EmbedStage(Stage):
    name = "embed"
    folder = "embeddings"
    output = Embedded
    needs = ("structure",)

    def settings(self) -> dict[str, Any]:
        embedder = chosen()
        return {"embedder": ":".join(embedder), "number": embeddings.NUMBER} if embedder else {}

    def code_files(self) -> list[Path]:
        return [Path(__file__), Path(embeddings.__file__), Path(mentions.__file__)]

    def run(self, work: Work, inputs: dict[str, BaseModel], ctx: Context) -> Embedded:
        structured = inputs["structure"]
        assert isinstance(structured, Structured)
        embedder = chosen()
        if embedder is None:
            raise Skip(f"no embedder is named in {ENV}")
        embed, revision = ctx.settings.get("embedder", fastembed)(embedder[1])
        ids, array, left_out = embeddings.vectors(structured.document, embed)
        entry, data = embeddings.beside(ids, array, embedder[1], revision)
        out = Embedded(work_id=work.work_id, files=[entry], left_out=left_out)
        out.keep(entry.name, data)
        return out

    def evaluate(self, work: Work, output: BaseModel, inputs: dict[str, BaseModel], ctx: Context) -> EvalResult:
        assert isinstance(output, Embedded)
        entry = output.files[0]
        return EvalResult(
            status="measured",
            metrics={"passages": len(entry.rows), "dimension": entry.dimension, "pieces_left_out": output.left_out},
        )

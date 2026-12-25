"""One vector for each passage of a document, for finding passages and names that say the same thing.

A passage is cut into the pieces the tagger is given (mentions.chunks), each piece is embedded, and
the passage's vector is the mean of its pieces' vectors, scaled to length 1. Reference lists are
left out. The vectors are private like the text they were made from (rule C6).
"""

from __future__ import annotations

import hashlib
import io
from collections.abc import Callable

import numpy as np

from kb.pipeline import mentions
from kb.pipeline.contracts import Beside
from kb.pipeline.structure.model import Document

# An embedder takes texts and returns one row of numbers for each.
Embedder = Callable[[list[str]], np.ndarray]
NAME = "passages"
NUMBER = "float16"


def pieces(doc: Document, most: int = mentions.TAG_PIECES) -> tuple[list[tuple[str, str]], int]:
    """(passage or table id, piece of its prose) in reading order, at most `most`, and how many
    pieces were past that limit."""
    found = [
        (place, piece)
        for place, _, _, role, text in mentions.places(doc)
        if role in ("body", "caption")
        for _, piece in mentions.chunks(text)
    ]
    return found[:most], max(0, len(found) - most)


def vectors(
    doc: Document, embed: Embedder, most: int = mentions.TAG_PIECES, batch: int = 32
) -> tuple[list[str], np.ndarray, int]:
    """(ids, one row for each id, pieces left out). An id is a passage's, or a table's for its caption."""
    found, left_out = pieces(doc, most)
    rows = [embed([piece for _, piece in found[i : i + batch]]) for i in range(0, len(found), batch)]
    made = np.concatenate(rows).astype(np.float32) if rows else np.zeros((0, 0), np.float32)
    ids: list[str] = []
    sums: list[np.ndarray] = []
    for (place, _), row in zip(found, made, strict=True):
        if ids and ids[-1] == place:
            sums[-1] = sums[-1] + row
        else:
            ids.append(place)
            sums.append(row)
    out = np.stack(sums) if sums else np.zeros((0, 0), np.float32)
    if len(out):
        out = out / np.maximum(np.linalg.norm(out, axis=1, keepdims=True), 1e-12)
    return ids, out.astype(NUMBER), left_out


def npy(array: np.ndarray) -> bytes:
    held = io.BytesIO()
    np.save(held, array, allow_pickle=False)
    return held.getvalue()


def beside(ids: list[str], array: np.ndarray, model: str, revision: str) -> tuple[Beside, bytes]:
    """The entry an envelope's payload holds for the vector file (rule P15), and the file's bytes."""
    data = npy(array)
    entry = Beside(
        name=NAME,
        format="npy",
        sha256=hashlib.sha256(data).hexdigest(),
        bytes=len(data),
        model=model,
        revision=revision,
        dimension=int(array.shape[1]) if array.ndim == 2 else 0,
        number=NUMBER,
        rows=ids,
    )
    return entry, data


def read(entry: Beside, data: bytes) -> np.ndarray:
    """The rows of a vector file, after checking it is the file its envelope names."""
    if hashlib.sha256(data).hexdigest() != entry.sha256:
        raise ValueError(f"{entry.name}.{entry.format} is not the file its envelope names")
    return np.load(io.BytesIO(data), allow_pickle=False)

"""Whole-corpus passes: one output over the stored per-work outputs of every work.

    derived/corpus/<pass>/<version>/<input hash>/
      manifest.json     pass, version, each input (stage, version, work id, sha256), input hash, created_at,
                        each file with its sha256 and bytes
      ...               the pass's files
    derived/corpus/<pass>/current.json     the version and input hash to read

An output is written whole under the hash of its inputs and never changed in place (specification,
section 6.3, rule C5): the same inputs and code give the same folder, and a build that finds it
there writes nothing but the pointer.

The pass `groups` is read from the current `names` output: which counted names are one thing and
which record each is (kb/pipeline/name_groups.py).

The pass `names` is the tables kb/pipeline/corpus_db.py builds from every paper's mentions: each
name as it is counted, the places it is printed, the spellings the records hold and the short forms
papers define. It holds names and their places, not the papers' text.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from kb.pipeline import corpus, corpus_db, mentions, name_groups, same_names
from kb.pipeline.contracts import Envelope, Mentions
from kb.pipeline.stage import fingerprint

NAMES = "names"
NAMES_FILE = "names.sqlite"
GROUPS = "groups"
GROUPS_FILE = "groups.sqlite"
SAME = "same"
SAME_FILE = "same.sqlite"


def folder(root: Path, name: str) -> Path:
    return root / "derived" / "corpus" / name


def input_hash(inputs: list[dict[str, str]]) -> str:
    return hashlib.sha256(json.dumps(inputs, sort_keys=True).encode()).hexdigest()[:16]


def write(
    root: Path, name: str, version: str, inputs: list[dict[str, str]], make: Callable[[], dict[str, bytes]]
) -> Path:
    """Write a pass's output for these inputs unless it is there, point `current.json` at it, and
    return its folder. `make` gives the files and is called only when the output must be built."""
    inputs = sorted(inputs, key=lambda i: (i["stage"], i["work_id"], i["version"]))
    hashed = input_hash(inputs)
    out = folder(root, name) / version / hashed
    if not (out / "manifest.json").is_file():
        out.mkdir(parents=True, exist_ok=True)
        files = make()
        for file, data in files.items():
            (out / file).write_bytes(data)
        manifest = {
            "pass": name,
            "version": version,
            "input_hash": hashed,
            "inputs": inputs,
            "files": {f: {"sha256": hashlib.sha256(d).hexdigest(), "bytes": len(d)} for f, d in sorted(files.items())},
            "created_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }
        # The manifest last: a folder without one is an output that was not finished.
        (out / "manifest.json").write_text(json.dumps(manifest, indent=1) + "\n")
    pointer = folder(root, name) / "current.json"
    tmp = pointer.with_suffix(".tmp")
    tmp.write_text(json.dumps({"version": version, "input_hash": hashed}) + "\n")
    tmp.replace(pointer)
    return out


def current(root: Path, name: str) -> Path | None:
    """The folder `current.json` points at, when its output is whole."""
    pointer = folder(root, name) / "current.json"
    if not pointer.is_file():
        return None
    at = json.loads(pointer.read_text())
    out = folder(root, name) / at["version"] / at["input_hash"]
    return out if (out / "manifest.json").is_file() else None


def read(out: Path, file: str) -> bytes:
    """A file of an output, after checking it is the one the manifest names."""
    data = (out / file).read_bytes()
    named = json.loads((out / "manifest.json").read_text())["files"][file]
    if hashlib.sha256(data).hexdigest() != named["sha256"]:
        raise ValueError(f"{file} is not the file its manifest names")
    return data


def newest_mentions(root: Path) -> list[Envelope]:
    """Each work's newest stored mentions that ended ok, whatever the stage version."""
    newest: dict[str, Envelope] = {}
    for path in sorted((root / "derived" / "mentions").glob("*/*.json")):
        if path.name.startswith("_"):
            continue
        env = Envelope.model_validate_json(path.read_text())
        if env.status == "ok" and (env.work_id not in newest or env.created_at > newest[env.work_id].created_at):
            newest[env.work_id] = env
    return [env for _, env in sorted(newest.items())]


def names_version() -> str:
    return fingerprint([Path(__file__), Path(corpus_db.__file__), Path(corpus.__file__), Path(mentions.__file__)])


def names(root: Path, record_names: Callable[[], mentions.Names]) -> dict[str, Any]:
    """Build the pass `names` from every stored paper's mentions and the records' names."""
    found = record_names()
    held = sorted([key, record, kind, name] for key, by in found.items() for (record, kind), name in by.items())
    stored = newest_mentions(root)
    inputs = [
        {
            "stage": "mentions",
            "version": env.version,
            "work_id": env.work_id,
            "sha256": hashlib.sha256(json.dumps(env.payload, sort_keys=True).encode()).hexdigest(),
        }
        for env in stored
    ]
    inputs.append(
        {
            "stage": "records",
            "version": "",
            "work_id": "",
            "sha256": hashlib.sha256(json.dumps(held).encode()).hexdigest(),
        }
    )

    def make() -> dict[str, bytes]:
        db = corpus_db.build([(env.work_id, Mentions.model_validate(env.payload)) for env in stored], found)
        return {NAMES_FILE: bytes(db.serialize())}

    out = write(root, NAMES, names_version(), inputs, make)
    manifest = json.loads((out / "manifest.json").read_text())
    return {"folder": str(out.relative_to(root)), "papers": len(stored), "files": manifest["files"]}


def groups_version() -> str:
    return fingerprint([Path(__file__), Path(name_groups.__file__), Path(mentions.__file__)])


def groups(root: Path) -> dict[str, Any]:
    """Build the pass `groups` from the current output of the pass `names`."""
    source = current(root, NAMES)
    if source is None:
        raise ValueError("the pass names has no current output: build it first")
    manifest = json.loads((source / "manifest.json").read_text())
    inputs = [
        {
            "stage": NAMES,
            "version": manifest["version"],
            "work_id": "",
            "sha256": manifest["files"][NAMES_FILE]["sha256"],
        }
    ]
    made: dict[str, Any] = {}

    def make() -> dict[str, bytes]:
        held = sqlite3.connect(":memory:")
        held.deserialize(read(source, NAMES_FILE))
        db = name_groups.build(held)
        made.update(name_groups.summary(db))
        return {GROUPS_FILE: bytes(db.serialize()), "summary.json": (json.dumps(made, indent=1) + "\n").encode()}

    out = write(root, GROUPS, groups_version(), inputs, make)
    summary = json.loads((out / "summary.json").read_text())
    return {"folder": str(out.relative_to(root)), **summary}


def same_version() -> str:
    return fingerprint([Path(__file__), Path(same_names.__file__)])


def same(root: Path, embed: same_names.Embedder, embedder_name: str = "") -> dict[str, Any]:
    """Build the pass `same` from the current `names` and `groups` outputs."""
    names_dir = current(root, NAMES)
    groups_dir = current(root, GROUPS)
    if names_dir is None or groups_dir is None:
        raise ValueError("the passes names and groups must have current outputs: build them first")
    nm = json.loads((names_dir / "manifest.json").read_text())
    gm = json.loads((groups_dir / "manifest.json").read_text())
    inputs = [
        {"stage": NAMES, "version": nm["version"], "work_id": "", "sha256": nm["files"][NAMES_FILE]["sha256"]},
        {"stage": GROUPS, "version": gm["version"], "work_id": "", "sha256": gm["files"][GROUPS_FILE]["sha256"]},
        {"stage": "embedder", "version": embedder_name, "work_id": "", "sha256": ""},
    ]
    made: dict[str, Any] = {}

    def make() -> dict[str, bytes]:
        names_db = sqlite3.connect(":memory:")
        names_db.deserialize(read(names_dir, NAMES_FILE))
        groups_db = sqlite3.connect(":memory:")
        groups_db.deserialize(read(groups_dir, GROUPS_FILE))
        db = same_names.build(names_db, groups_db, embed)
        made.update(same_names.summary(db))
        return {SAME_FILE: bytes(db.serialize()), "summary.json": (json.dumps(made, indent=1) + "\n").encode()}

    out = write(root, SAME, same_version(), inputs, make)
    summary = json.loads((out / "summary.json").read_text())
    return {"folder": str(out.relative_to(root)), **summary}
